"""Regression tests for the post-P3 review."""
import pytest

from pavement_knowledge.agent_v6.schemas import ToolReceipt
from pavement_knowledge.agent_v6.transport import InferenceError, _check_egress, sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.verifiers import _unsafe_message
from pavement_knowledge.prediction_v3_3 import model_selector as policy


def _message(receipt):
    return {"role": "tool", "content": receipt.model_dump_json()}


@pytest.mark.parametrize("sliced", [False, True])
def test_persistence_measurements_stay_local(sliced):
    from pavement_knowledge.agent_v6.context_manager import bounded_receipt

    selection = policy.select_model(2, source="project_parquet", years_available=1)
    metrics = dict(**selection, model="regional_persistence", metric="PCI", forecastable_segments=1,
                   valid_values=2, total_segments=1)
    path = [dict(year=year, pci=87.123456) for year in (2026, 2027)]
    field = dict(field_slice=dict(field="yearly", offset=0, total=2, items=path)) if sliced else dict(yearly=path)
    local = ToolReceipt(ok=True, tool_name="inspect_artifact" if sliced else "run_performance_forecast",
                        artifact_kind="forecast", status="partial", summary="L1", metrics=metrics,
                        preview=[dict(segment_id="S", route="R", lane="1", start_m=100, baseline_pci=87.123456, **field)])
    public = sanitize_receipt_for_egress(local)
    assert "87.123456" in local.model_dump_json() and "87.123456" not in public.model_dump_json()
    assert public.status == "partial" and public.metrics == metrics
    _check_egress([_message(public)])
    if not sliced:
        page = bounded_receipt(local, total=1, field_offset=0)
        assert page.preview[0]["field_slice"]["items"] == [{"redacted": "regional_persistence"}]*2
        assert page.status == "partial" and page.metrics == metrics
        assert "87.123456" not in page.model_dump_json()
        _check_egress([_message(page)])
        assert not _unsafe_message(_message(page), ())
    public.preview[0].update(field)
    assert _unsafe_message(_message(public), ())
    with pytest.raises(InferenceError):
        _check_egress([_message(public)])


@pytest.fixture
def regional(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v5 import data_onboarding
    from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter

    source = tmp_path/"local.csv"
    source.write_text("路线编码,方向,检测车道,起点桩号（米）,终点桩号（米）,年份,技术等级,路面类型,PCI\n"
                      "G1,上行,1,0,100,2025,高速公路,沥青路面,92\n")
    meta = data_onboarding.confirm_and_ingest("local", source, data_onboarding.propose_schema_mapping(source),
                                               projects_root=tmp_path)
    adapter = DomainAdapter("workspace", tmp_path, meta.project_id, forecast_version="v3_3")
    base = dict(segment_id="shared", route="R", section="A", direction="up", lane="1",
                start_m=0, end_m=100, score_version="v1", fact_id="F", row_key="K",
                year=2025, value=92., service_age_years=5)

    def forecast(rows, **options):
        monkeypatch.setattr(adapter, "_analysis_rows", lambda *a, **kw: (rows, set()))
        return adapter.execute("run_performance_forecast", dict(horizon_years=2, **options), {"as_of_year": 2025})
    return base, forecast


@pytest.mark.parametrize("change", [dict(section="B"), dict(direction="down"), dict(lane="2"),
                                    dict(start_m=1), dict(end_m=101), dict(score_version="v2"),
                                    dict(available_year=2026), dict(quality_blocked=True), dict(value=None)])
def test_no_pair_across_spatial_or_availability_boundaries(regional, change):
    base, forecast = regional
    result = forecast([dict(base, year=2024, value=95.) | change, base])
    assert all(row["adjacent_pairs"] == 0 for row in result.rows)
    assert result.metrics["selected_model"] == "regional_persistence"
    assert result.status == "partial" and result.metrics["forecastable_segments"] == 1


def test_unique_year_and_same_id_distinct_units(regional):
    base, forecast = regional
    prior = dict(base, year=2024, value=98.)
    result = forecast([prior, dict(prior, value=None), base, dict(base, section="B", value=81.)])
    assert [r["yearly"][0]["pci"] for r in result.rows] == [92., 81.]
    assert result.metrics["selected_model"] == "regional_persistence"


def test_coherent_joint_projects_only_subset_violations():
    import pandas as pd
    from scripts.prediction_v3_3.run_prediction_v3_3 import _coherent_joint

    frame = pd.DataFrame(dict(input_mode=["full_5", "full_5", "pci_fallback"],
                              joint_any_exceed_prob_raw=[.13, .8, None], prob_lt_threshold=[.1632, .5, .9]))
    joint = _coherent_joint(frame)
    assert joint[:2].tolist() == [.1632, .8] and pd.isna(joint[2])
    for bad in [None, -1., 1.001]:
        frame.loc[0, "joint_any_exceed_prob_raw"] = bad
        with pytest.raises(ValueError):
            _coherent_joint(frame)


@pytest.mark.parametrize("metric, item", [
    ("PCI", dict(pci=92., pci_q50=94., pci_min=70., pci_max=98., prob_lt_threshold=.1,
                 joint_any_exceed_prob=.4, selected_model=policy.ANNUAL)),
    ("PQI", dict(pqi=86., pqi_q50=86.1, pqi_min=83., pqi_max=91., joint_any_exceed_prob=.7)),
    (None, dict(pci=90., pci_min=80., pci_max=95.)),
])
def test_yearly_field_pagination(metric, item):
    from pavement_knowledge.agent_v6.context_manager import bounded_receipt

    metrics = dict(**policy.select_model(1), metric=metric) if metric else {"model": "mounted_ipcw_envelope"}
    point = dict(year=2026, **item)
    receipt = ToolReceipt(ok=True, status="complete", tool_name="inspect_artifact", artifact_kind="forecast",
                          summary="forecast", metrics=metrics, preview=[dict(yearly=[point])])
    sliced = bounded_receipt(receipt, total=1, field_offset=0)
    assert sliced.preview[0]["field_slice"]["items"] == [point]
    _check_egress([_message(sliced)])
    assert not _unsafe_message(_message(sliced), ())


def test_v33_strict_projection_does_not_relax_legacy():
    from pavement_knowledge.agent_v6.schemas import AnnualProjection, FieldSlice

    with pytest.raises(ValueError):
        AnnualProjection(year=2026, pci=92., pci_q50=94.)
    for item in [dict(pqi=90., comment="prose"), dict(pqi=90., pci=95.), dict(rqi=91., rdi_min=20.),
                 dict(pqi="90"), dict(sri=80., selected_model="untrusted"), dict(pci=80., prob_lt_threshold=2.)]:
        with pytest.raises(ValueError):
            FieldSlice(field="yearly", offset=0, total=1, items=[dict(year=2026, **item)])


@pytest.mark.parametrize("change", ["config_sha256", "code_sha256", "inputs_sha256", "artifact"])
def test_cache_provenance_mismatch(tmp_path, monkeypatch, change):
    from scripts.prediction_v3_3 import run_prediction_v3_3 as pipeline

    monkeypatch.setattr(pipeline, "OUT", tmp_path)
    monkeypatch.setattr(pipeline, "STAGE_FILES", {"p1": ["scores.csv"]})
    pins = {k: {"path": "a"*64} for k in ("config_sha256", "code_sha256", "inputs_sha256")}
    monkeypatch.setattr(pipeline, "_stage_sources", lambda stage: dict(stage=stage, **pins))
    monkeypatch.setattr(pipeline, "_recompute", lambda stage, folder: (folder/"scores.csv").write_text("test"))
    pipeline._evidence()
    assert len(pipeline._evidence()) == 2
    if change == "artifact":
        (tmp_path/"p1/scores.csv").write_text("changed")
    else:
        pins[change]["path"] = "b"*64
    with pytest.raises(ValueError, match="provenance mismatch.*isolated directory"):
        pipeline._evidence()


def test_explicit_modified_s_is_partial_for_mixed_age(regional):
    base, forecast = regional
    history = [dict(base, section=section, year=y, value=v,
                    service_age_years=y-2020 if section == "A" else None)
               for section in ("A", "B") for y, v in [(2024, 95.), (2025, 92.)]]
    result = forecast(history, decay_model="modified_s")
    assert result.status == "partial" and result.metrics["data_status"] == "stratified"
    assert result.metrics["requested_decay_model"] == "modified_s" and result.metrics["decay_model"] is None
    assert result.metrics["model_coverage_counts"] == {policy.AGE: 1, "regional_markov": 1}
    assert [r["yearly"][0]["selected_model"] for r in result.rows] == [policy.AGE, "regional_markov"]
    receipt = ToolReceipt(ok=True, status=result.status, tool_name="run_performance_forecast", artifact_kind="forecast",
                          summary="forecast", metrics=result.metrics, preview=result.rows)
    public = sanitize_receipt_for_egress(receipt)
    assert public.metrics["model_coverage_counts"] == result.metrics["model_coverage_counts"]
    assert public.metrics["data_status"] == "stratified"
    _check_egress([_message(public)])
    assert not _unsafe_message(_message(public), ())
