"""Engineering forecast contracts, local fits only."""
import pytest

from pavement_knowledge.agent_v6.domain_adapter import _forecast_cohort
from pavement_knowledge.prediction_v3_4 import universal_selector
from tests.prediction_v3_4.test_v3_4_v6_integration import adapter, regional, TOOL


def test_cohort_uses_segment_metres_and_one_pairing():
    rows = [dict(start_m=0, end_m=length, baseline_pci=v, reason=None,
                 historical=[{"year": 2025, "pci": v}], yearly=[{"year": 2026, "pci": v-1}])
            for length, v in ((100, 90), (300, 70))]
    cohort = _forecast_cohort(rows, "pci", 1)
    assert cohort["baseline_mean"] == cohort["historical"][0]["mean"] == 75
    assert cohort["yearly"][0]["mean"] == 74


def test_components_and_unscoped_fit_are_shared_by_the_plan(tmp_path, monkeypatch):
    manager = regional(tmp_path, years=4)
    a = adapter(manager, decision_version="v4_1")
    weights = {"PCI": .35, "RQI": .30, "RDI": .15, "PBI": .10, "SRI": .10}
    for h in (1, 5):
        outputs = {}
        for metric in [*weights, "PQI"]:
            result = a.execute(TOOL, {"horizon_years": h}, {"metric": metric})
            outputs[metric] = {r["segment_id"]: r["yearly"] for r in result.rows}
        for sid, curve in outputs["PQI"].items():
            for j, point in enumerate(curve):
                expected = sum(w*outputs[k][sid][j][k.lower()] for k, w in weights.items())
                assert point["pqi"] == pytest.approx(expected, abs=1e-7)
    def forbidden(*args, **kwargs):
        pytest.fail("a route slice or a plan refitted an already cached project")
    monkeypatch.setattr(universal_selector, "fit_and_predict_long_term", forbidden)
    from pavement_knowledge.prediction_v3_4 import adaptive_long_term
    monkeypatch.setattr(adaptive_long_term, "fit_and_predict_long_term", forbidden)
    one = a.execute(TOOL, {"horizon_years": 5}, {"metric": "PCI", "route": "R0"})
    assert len(one.rows) == 18
    plan = a.execute("generate_maintenance_plan", {"library_years": 5, "budget_yuan": 0}, {"route": "R0"})
    assert len(plan.rows) == 18
    for row in plan.rows:
        sid = row["segment_id"]
        assert outputs["PCI"][sid] == next(r["yearly"] for r in one.rows if r["segment_id"] == sid)
        for j, point in enumerate(row["yearly"]):
            for name in ("pci", "pqi"):
                assert point["natural_" + name] == pytest.approx(outputs[name.upper()][sid][j][name], abs=1e-7)


def test_partial_support_produces_identification_interval_without_imputing(tmp_path):
    from pavement_knowledge.decision_v4_1 import load_config
    from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
    assert planner.compute_pqi({"pci": 60}, "asphalt", "expressway", load_config()) is None
    assert planner.pqi_bounds({"pci": 60}, "asphalt", "expressway", load_config()) == pytest.approx((21, 86))
    assert planner.pqi_bounds({"pci": 0, "rqi": 100}, "asphalt", "class_2", load_config()) == (40, 40)
    assert planner.pqi_bounds({}, "asphalt", "unknown", load_config()) == (None, None)


def test_frozen_annual_point_matches_components_and_bounds_survive(tmp_path):
    from pavement_knowledge.agent_v5 import ROAD
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager
    from tests.prediction_v3_4.test_v3_4_v6_integration import full_segment
    a = adapter(UnifiedProjectManager(tmp_path / "registered"), ROAD)
    scope = {"segment_id": full_segment()}
    means = {k: a.execute(TOOL, {"horizon_years": 1}, scope | {"metric": k}).rows[0]["yearly"][0][k.lower()]
             for k in ("PCI", "PQI", "SRI", "PBI", "RDI", "RQI")}
    assert means["PQI"] == pytest.approx(sum(means[k]*w for k, w in
        {"PCI": .35, "RQI": .30, "RDI": .15, "PBI": .10, "SRI": .10}.items()), abs=1e-7)
    assert not a.manager.project_dir(ROAD).exists()


def test_section_ledger_is_local_even_when_a_forecast_tool_returns_weighted_aggregates(tmp_path):
    from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
    from pavement_knowledge.agent_v6.tools import ToolRegistry
    from tests.prediction_v3_4.test_v3_4_v6_integration import FLAGS, assert_public

    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(adapter(regional(tmp_path, years=4)), store, "offline", flags=FLAGS)
    with registry.jobs:
        receipt = assert_public(registry.call(TOOL, {"horizon_years": 5, "scope": {"metric": "PCI"}}))
        local_metrics = store.meta("offline", receipt.artifact_id).key_metrics
        assert len(local_metrics["section_forecasts"]) > 1
        assert "section_forecasts" not in receipt.metrics
        assert "route_mapping" not in receipt.metrics
        assert "source_locator" not in receipt.model_dump_json()


def test_row_permutation_reuses_forecast_and_cannot_reorder_the_milp(tmp_path, monkeypatch):
    """Two import orders of one panel have one fit and one ordering of the optimization variables."""
    manager = regional(tmp_path, years=4)
    a = adapter(manager, decision_version="v4_1")
    plan_args = {"library_years": 5, "budget_yuan": 200000, "policy_mode": "unified_milp"}
    forecast_args = {"horizon_years": 5}
    original = manager.units
    fit = a.execute(TOOL, forecast_args, {"metric": "PCI"})
    first = a.execute("generate_maintenance_plan", plan_args, {})
    def shuffled(*args, **kwargs):
        return original(*args, **kwargs).sample(frac=1, random_state=81).reset_index(drop=True)
    monkeypatch.setattr(manager, "units", shuffled)
    b = adapter(manager, decision_version="v4_1")
    again = b.execute(TOOL, forecast_args, {"metric": "PCI"})
    second = b.execute("generate_maintenance_plan", plan_args, {})
    assert again.metrics["cache_hit"]
    assert fit.metrics["model_cache_sha256"] == again.metrics["model_cache_sha256"]
    assert fit.rows == again.rows
    assert first.rows == second.rows
    assert first.metrics["yearly_panel"] == second.metrics["yearly_panel"]


def test_interactive_cache_is_visible_to_profile_and_manual_training_after_reorder(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager
    from tests.agent_v6.test_server_v6 import PROJECTS, ok, workbench
    from tests.prediction_v3_4.test_v3_4_v6_integration import HEADERS, REGION, authorize

    manager = regional(tmp_path)
    first = adapter(manager).execute(TOOL, {"horizon_years": 5}, {"route": "R1"})
    digest = first.metrics["model_cache_sha256"]
    original = UnifiedProjectManager.units

    def shuffled(self, *args, **kwargs):
        frame = original(self, *args, **kwargs)
        if kwargs.get("history"):
            return frame.sample(frac=1, random_state=127).reset_index(drop=True)
        return frame

    def forbidden(*args, **kwargs):
        pytest.fail("a full-project cache must remain usable after reordering the input rows")

    monkeypatch.setattr(UnifiedProjectManager, "units", shuffled)
    monkeypatch.setattr(universal_selector, "fit_and_predict_short_term", forbidden)
    monkeypatch.setattr(universal_selector, "fit_and_predict_long_term", forbidden)
    url = f"{PROJECTS}/{REGION}/forecast_model"
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        profile = ok(client.get(url))
        assert profile["cached_ready"] and profile["model_cache_sha256"] == digest
        body = {"expected_version": profile["data_version"]}
        result = ok(client.post(url + "/train", json=body, headers=HEADERS))
        assert result["cache_hit"] and result["model_cache_sha256"] == digest
    back = adapter(manager).execute(TOOL, {"horizon_years": 1}, {"metric": "PQI"})
    assert back.metrics["cache_hit"] and back.metrics["model_cache_sha256"] == digest
