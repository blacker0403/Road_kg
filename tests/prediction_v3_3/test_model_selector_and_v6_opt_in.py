"""Opt-in routing, scoped data support and the existing Agent V6 receipt boundary."""
import json

import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import MOUNT, ROAD, data_onboarding
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import InferenceError, _check_egress, sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.verifiers import ArtifactEvidenceVerifier, VerificationContext, _unsafe_message
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.prediction_v3_3 import META, model_selector as policy

TOOL = "run_performance_forecast"
PREFIX = "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


def test_selection_evidence_and_boundaries():
    select = policy.select_model
    assert select(1)["selected_model"] == policy.ANNUAL
    assert "全局高斯" in select(1)["selection_rationale"]
    for h in range(2, 6):
        assert select(h, traffic_growth="low")["selected_model"] == policy.AGE
        assert "C.2.5-1" in select(h)["normative_basis"]
        for kwargs in (dict(ipcw=True), dict(stress_test=True), dict(traffic_growth="medium"),
                       dict(traffic_growth="high")):
            assert select(h, **kwargs)["selected_model"] == policy.MECHANISTIC
    for intent in ("latent_noise", "counterfactual_treatment"):
        d = select(1, diagnostic=intent)
        assert (d["selected_model"], d["status"]) == ("prediction_v3_2", "advisory_diagnostic_only")
    assert "M3-KG-STMTN" not in policy.ROUTES
    for h in (0, True, 6):
        with pytest.raises(ValueError):
            select(h)
    with pytest.raises(ValueError):
        select(3, ipcw="false")


@pytest.fixture
def snapshots(tmp_path, monkeypatch):
    # Real, scope-bound IDs. Tiny isolated score fixtures do not require a prior P3 publication.
    monkeypatch.setattr(policy, "DATA", tmp_path)
    base = pd.read_parquet(MOUNT["observations"], columns=["segment_id", "input_mode", "route_id", "inspection_id"])
    base = base.rename(columns={"inspection_id": "panel_row_id"})
    base = base.drop_duplicates("input_mode").assign(as_of_year=2025, trained_through=2024, **META)
    full = base.input_mode.eq("full_5")
    annual = base.assign(model=policy.ANNUAL, target_year=2026, horizon=1, prob_lt_threshold=.2,
                         joint_any_exceed_prob=full.map({True: .375, False: None}))
    scores = {}
    for j, i in enumerate([*policy.METRICS.values(), "pbi"]):
        scores[i] = pd.Series(97.0-j, index=base.index).where(full | (i == "pci_standard"))
        for suffix, delta in (("_mean_forecast", 0.), ("_q50", .5), ("_conformal_lo", -3.), ("_conformal_hi", 2.)):
            annual[i+suffix] = scores[i]+delta
    multi = []
    for model, scenario in [(policy.AGE, "baseline"), (policy.MECHANISTIC, "high"), (policy.MECHANISTIC, "baseline")]:
        for h in range(1, 6):
            path = base.assign(model=model, scenario=scenario, horizon=h, target_year=2025+h)
            for i, score in scores.items():
                path[i] = score-h-(scenario == "high")
                path[i+"_min"], path[i+"_max"] = path[i]-1, path[i]+1
            multi.append(path)
    multi = pd.concat(multi, ignore_index=True)
    annual.to_parquet(tmp_path / policy.ANNUAL_FILE, index=False)
    multi.to_parquet(tmp_path / policy.MULTI_FILE, index=False)
    monkeypatch.setattr(policy, "MANIFEST", tmp_path/"manifest.json")
    outputs = {"data/prediction_v3_3/"+name: sha256(tmp_path/name)
               for name in (policy.ANNUAL_FILE, policy.MULTI_FILE)}
    policy.MANIFEST.write_text(json.dumps(dict(version="prediction_v3_3", as_of_year=2025,
                                                trained_through=2024, outputs_sha256=outputs)))
    return base.set_index("input_mode").segment_id, annual, multi


@pytest.mark.parametrize("horizon", [1, 5])
def test_snapshot_binding_rejects_tampering(snapshots, horizon):
    selection = policy.select_model(horizon)
    options = dict(metric="PCI", origin=2025, horizon_years=horizon)
    path = policy.DATA/(policy.ANNUAL_FILE if horizon == 1 else policy.MULTI_FILE)
    policy.operational_forecast(selection, **options)
    assert selection["forecast_snapshot_sha256"] == sha256(path)
    release = json.loads(policy.MANIFEST.read_text())
    for key in ("trained_through", "as_of_year"):
        policy.MANIFEST.write_text(json.dumps(release | {key: 2026}))
        with pytest.raises(ValueError, match="cutoff"):
            policy.operational_forecast(selection, **options)
    policy.MANIFEST.write_text(json.dumps(release))
    with path.open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(ValueError, match="SHA-256"):
        policy.operational_forecast(selection, **options)


def test_year1_coupling_requires_same_cohort(snapshots):
    _, annual, multi = snapshots
    audit = policy.year1_coupling_audit(annual, multi)
    assert set(audit.model) == {policy.AGE, policy.MECHANISTIC}
    assert set(audit.mean_gap) == {-1.} and set(audit.within_annual_cqr) == {1.}
    assert audit.loc[audit.indicator.eq("pqi"), "n"].tolist() == [1, 1]
    with pytest.raises(ValueError):
        policy.year1_coupling_audit(annual, multi.iloc[1:])


def test_v31_default_prefix_and_forecast_unchanged(tmp_path, snapshots):
    ids, _, _ = snapshots
    assert ContextManager().prefix_sha256 == PREFIX
    implicit = DomainAdapter("workspace", tmp_path, ROAD)
    explicit = DomainAdapter("workspace", tmp_path, ROAD, forecast_version="v3_1")
    args = (TOOL, {"horizon_years": 1}, {"segment_id": ids.full_5})
    result = implicit.execute(*args)
    assert result == explicit.execute(*args)
    assert result.metrics["model"] == "mounted_ipcw_envelope" and "selected_model" not in result.metrics
    with pytest.raises(ValueError):
        implicit.execute(TOOL, {}, {"metric": "PQI"})
    with pytest.raises(ValueError):
        DomainAdapter("workspace", tmp_path, ROAD, forecast_version="v3_2")


def test_v33_forecast_receipts_and_verifier(tmp_path, snapshots):
    ids, _, _ = snapshots
    adapter = DomainAdapter("workspace", tmp_path/"project", ROAD, forecast_version="v3_3")
    store = ArtifactStore(tmp_path/"state")
    reg = ToolRegistry(adapter, store, "test")
    for h, metric in enumerate(("PQI", "PCI", "RQI", "RDI", "SRI"), 1):
        scope = {"segment_id": ids.full_5, "metric": metric}
        receipt = reg.call(TOOL, {"scope": scope, "horizon_years": h})
        assert receipt.ok and receipt.metrics["valid_values"] == h
        public = sanitize_receipt_for_egress(receipt)
        message = dict(role="tool", content=public.model_dump_json())
        _check_egress([message])
        assert not _unsafe_message(message, ())
        assert not ({"baseline_" + metric.lower(), "fact_id", "row_key"} & public.preview[0].keys())
        assert public.metrics["selected_model"] == (policy.ANNUAL if h == 1 else policy.AGE)
        assert public.metrics["forecast_release_version"] == "v3_3"
        assert public.metrics["forecast_snapshot_sha256"] == sha256(policy.DATA/(
            policy.ANNUAL_FILE if h == 1 else policy.MULTI_FILE))
        assert public.metrics["selection_rationale"] and public.metrics["normative_basis"]
        row, = public.preview
        assert row["advisory_only"] and row["knowledge_kind"] == "model_prediction"
        assert row["yearly"][-1]["year"] == 2025+h and metric.lower() in row["yearly"][-1]
        page = reg.call("inspect_artifact", {"artifact_id": receipt.artifact_id, "limit": 1})
        assert page.ok and sanitize_receipt_for_egress(page).preview[0]["yearly"] == row["yearly"]
        if h == 1:
            assert public.metrics["normative_review_status"] == "pending_review"
            assert "表4.0.2 注1" in public.metrics["research_reference_basis"]
            assert "5210-2018" not in public.metrics["normative_basis"]
            assert public.metrics["joint_any_exceed_prob"] == row["yearly"][0]["joint_any_exceed_prob"] == .375
            assert row["yearly"][0]["pqi_q50"] == 93.5
            assert "traffic_growth" not in public.metrics
            public.metrics["selection_rationale"] = "untrusted-source"
            forged = dict(role="tool", content=public.model_dump_json())
            assert _unsafe_message(forged, ())
            with pytest.raises(InferenceError):
                _check_egress([forged])
    ctx = VerificationContext(store, dict(session_id="test", turns=[], wire=[]), {}, tmp_path, {}, {})
    assert not ArtifactEvidenceVerifier().verify(ctx)
    assert ContextManager().prefix_sha256 == PREFIX


def test_stress_and_pci_fallback_are_not_mixed(tmp_path, snapshots):
    ids, _, _ = snapshots
    adapter = DomainAdapter("workspace", tmp_path, ROAD, forecast_version="v3_3")
    scope = dict(segment_id=ids.pci_fallback)
    stress = adapter.execute(TOOL, dict(horizon_years=3, traffic_growth="high"), scope)
    assert stress.metrics["selected_model"] == policy.MECHANISTIC
    assert stress.rows[0]["yearly"][-1] == dict(year=2028, pci=93., pci_min=92., pci_max=94.)
    annual = adapter.execute(TOOL, dict(horizon_years=1), scope)
    assert annual.rows[0]["yearly"][0]["prob_lt_threshold"] == .2
    assert "joint_any_exceed_prob" not in annual.metrics
    assert not adapter.execute(TOOL, dict(horizon_years=1), scope | dict(metric="PQI")).rows[0]["yearly"]
    with pytest.raises(ValueError):
        adapter.execute(TOOL, dict(horizon_years=1), scope | dict(year=2024))
    with pytest.raises(ValueError):
        adapter.execute(TOOL, dict(horizon_years=1), scope | dict(metric="PBI"))


def test_regional_gate_uses_only_bound_local_history(tmp_path):
    csv = tmp_path/"local.csv"
    csv.write_text("路线编码,方向,检测车道,起点桩号（米）,终点桩号（米）,年份,技术等级,路面类型,PCI,RQI\n" +
                   "\n".join(f"G1,上行,1,0,100,{y},高速公路,沥青路面,90,{v}" for y, v in
                             [(2023, 94), (2024, 92), (2025, 0)]))
    meta = data_onboarding.confirm_and_ingest("local", csv, data_onboarding.propose_schema_mapping(csv),
                                               projects_root=tmp_path)
    adapter = DomainAdapter("workspace", tmp_path, meta.project_id, forecast_version="v3_3")
    scope = {"metric": "RQI", "year": 2024}
    result = adapter.execute(TOOL, dict(horizon_years=2), scope)
    assert result.metrics["selected_model"] == "regional_markov"
    assert [p["rqi"] for p in result.rows[0]["yearly"]] == [90., 88.]
    exponential = adapter.execute(TOOL, dict(horizon_years=2, decay_model="exponential"), scope)
    assert exponential.metrics["selected_model"] == "appendix_c_exponential"
    sparse = adapter.execute(TOOL, dict(horizon_years=2), scope | {"year": 2023})
    assert sparse.status == "partial" and sparse.metrics["data_status"] == "insufficient_local_pairs"
    assert sparse.metrics["uncertainty"] == "HIGH_UNSEEN_ROUTE_MODE"
    assert [p["rqi"] for p in sparse.rows[0]["yearly"]] == [94., 94.]
    local = pd.DataFrame(dict(segment_id=["a", "a"], route_id="G1", as_of_year=[2023, 2024],
                              service_age_years=[5, 6], value=[94., 92.]))
    choice, curves = policy.regional_forecast(local, metric="RQI", origin=2024, horizon_years=2)
    assert choice["selected_model"] == policy.AGE and curves["a"][1]["rqi"] < curves["a"][0]["rqi"] < 92
