"""Partial data must affect the relevant unit and task without relaxing hard boundaries."""
from collections import Counter
import json

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import MOUNT, ROAD
from pavement_knowledge.agent_v5.data_onboarding import propose_schema_mapping
from pavement_knowledge.agent_v5.decision_inputs import decision_pool, settings
from pavement_knowledge.agent_v5.planning_inputs import INSPECT, LCCA, PREDICT, SCREEN, SMAA, SOLVE, VOI
from pavement_knowledge.agent_v5.registry import parameter_model
from pavement_knowledge.agent_v5.regional_ranking import batched_ranks
from pavement_knowledge.agent_v5.tools_prediction import _external_panel, forecast_frame
from pavement_knowledge.agent_v5.llm_client_v5 import compact_tool_contracts
from pavement_knowledge.agent_v5.server_v5 import API as API5, create_agent_v5_app
from pavement_knowledge.agent_v5.workbench import Workbench
from pavement_knowledge.agent_v5.workspace_v5 import confirm_and_ingest
from pavement_knowledge.decision_v3.smaa_full_archive import FACTORS, run_smaa, sample_weights
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from scripts.agent_v5.evaluation_support import prepare_project


def ingest(tmp_path, frame, name="mixed"):
    source = tmp_path/f"{name}.csv"
    frame.to_csv(source, index=False)
    # These fixtures specifically exercise the opt-out from project width estimates.
    return confirm_and_ingest(name, source, propose_schema_mapping(source).mapping,
                              projects_root=tmp_path/"projects", parameters={"width_m": None})


@pytest.fixture
def network(tmp_path):
    prepare_project(tmp_path, "basin_short")
    return pd.read_csv(tmp_path/"basin_short.csv")


def call(agent, name, project="mixed", **params):
    return agent.registry.execute(name, dict(project_id=project, **params))


@pytest.mark.parametrize(("column", "gap", "ranked"), [
    ("width_m", "area_m2", 8), ("structure_category", "structure_category", 8),
    ("lane_code", "lane_code", 8),
    ("start_m", "start_m", 7), ("direction_code", "direction_code", 7),
    ("highway_grade", "highway_grade", 7),
])
def test_one_gap_never_disables_unrelated_units(agent, tmp_path, network, column, gap, ranked):
    network.loc[3, column] = None
    meta = ingest(tmp_path, network)
    assert meta.input_coverage["pricing"] == 7
    assert {SMAA, LCCA, SOLVE} <= compact_tool_contracts(agent.registry, meta).keys()
    assert len(call(agent, SMAA).result["rankings"]) == ranked
    prices = call(agent, LCCA).result
    assert prices["scope_unit_count"] == 8 and prices["priced_unit_count"] == 7
    assert prices["option_count"] == 49 and prices["input_gaps"][gap] == ["BS03"]
    assert call(agent, LCCA, segment_id="BS00").result["option_count"] == 7
    assert call(agent, LCCA, segment_id="BS03").result["solver_status"] == "missing_inputs"
    solve = call(agent, SOLVE, budget_yuan=420000).result
    assert solve["solver_status"] == "optimal" and solve["recomputed_spend_error"] == 0
    assert solve["input_gaps"][gap] == ["BS03"] and solve["spend_yuan"] <= 420000
    sections = call(agent, INSPECT, plan_id=solve["plan_id"], ledger_id="01").result["rows"]
    assert sections
    for section in sections:
        ids = json.loads(section["segment_ids"])
        assert "BS03" not in ids and not {"BS02", "BS04"} <= set(ids)


def test_direction_level_ranking_without_lane_or_structure(agent, tmp_path, network):
    meta = ingest(tmp_path, network.drop(columns=["lane_code", "structure_category", "segment_id"]))
    assert meta.input_coverage == {"l1":8, "ranking":8, "pricing":0}
    tools = compact_tool_contracts(agent.registry, meta)
    assert SMAA in tools and not {LCCA, SOLVE}.intersection(tools)
    pool = decision_pool(agent.manager, meta, settings(meta)[0], require_area=False, gap_mode="allow_gap_bridging")
    assert pool.units.lane.isna().all() and pool.units.structure.isna().all()
    assert pool.units.is_special.all() and pool.units.corridor_id.is_unique
    assert pool.units[["predecessor_id", "successor_id", "lane_position"]].isna().all().all()
    ranked = call(agent, SMAA).result
    assert len(ranked["rankings"]) == 8 and set(ranked["input_gaps"]) == {"lane_code", "structure_category"}
    view = Workbench(agent.manager).smaa(meta)
    assert view["candidate_pool_size"] == 8
    assert all(r["lane"] is None and r["structure"] is None and r["direction"] for r in view["rankings"])
    assert call(agent, LCCA).result["priced_unit_count"] == 0


@pytest.mark.parametrize("regime", ["W_ordinal", "W_uniform", "W_interval"])
def test_batched_ranking_preserves_draws_and_tied_candidates(agent, tmp_path, network, regime):
    meta = ingest(tmp_path, network.drop(columns=["lane_code"]))
    cfg = settings(meta, weight_regime=regime)[0] | {"smaa_samples":137, "top_k":3}
    units = decision_pool(agent.manager, meta, cfg, require_area=False).candidates
    units.loc[1, units.columns != "segment_id"] = units.loc[0, units.columns != "segment_id"]
    original = run_smaa(units, cfg)
    ranks, draws = batched_ranks(units, cfg, batch_cells=73)
    pd.testing.assert_frame_equal(ranks, original.primary(cfg), check_like=True, rtol=1e-12, atol=1e-12)
    for sid in ranks.index:
        np.testing.assert_array_equal(draws.distribution(sid), original.matrices[regime].loc[sid])


def test_row_audit_keeps_source_and_valid_data(agent, tmp_path, network):
    network.loc[0, "sri_t"] = 101
    network.loc[1, "service_age_years"] = -1
    network.loc[2, "pci_standard_t"] = None
    network.loc[3, "highway_grade"] = "未识别等级"
    network["rdi_t"] = network.rdi_t.astype(object)
    network.loc[4, "rdi_t"] = "未检测"
    with pytest.raises(ValueError, match="标准 PCI.*mixed.csv!R4"):
        ingest(tmp_path, network)
    assert not (tmp_path/"projects/mixed").exists()
    network.loc[2, "pci_standard_t"] = 83
    meta = ingest(tmp_path, network)
    assert meta.unit_count == 8 and meta.import_issues == {"count": 4, "excluded_observations": 0}
    units = agent.manager.units("mixed").set_index("segment_id")
    assert pd.isna(units.at["BS00", "sri_t"]) and pd.isna(units.at["BS01", "service_age_years"])
    assert units.at["BS02", "pci_standard_t"] == 83 and pd.isna(units.at["BS04", "rdi_t"])
    path = tmp_path/"projects/mixed/import_issues.jsonl"
    issues = {i["field"]: i for i in map(json.loads, path.read_text().splitlines())}
    assert issues["sri_t"]["source_locator"] == "mixed.csv!R2" and float(issues["sri_t"]["original_value"]) == 101
    assert "pci_standard_t" not in issues
    assert issues["rdi_t"]["original_value"] == "未检测" and "未检测" not in meta.model_dump_json()
    assert call(agent, PREDICT).result["unit_count"] == 8
    assert call(agent, SCREEN).result["partial_l1"]
    assert call(agent, LCCA).result["priced_unit_count"] > 0


def test_invalid_safety_flag_preserves_unit_for_review(agent, tmp_path, network):
    network["safety_recheck"] = "否"
    network.loc[7, "safety_recheck"] = "待核"
    meta = ingest(tmp_path, network)
    assert meta.import_issues == {"count": 1, "excluded_observations": 0}
    assert pd.isna(agent.manager.units("mixed").iloc[7].safety_recheck)
    cfg, _ = settings(meta)
    pool = decision_pool(agent.manager, meta, cfg)
    unit = pool.candidates.set_index("segment_id").loc["BS07"]
    assert unit.is_special and unit.safety_recheck and "待核实" in unit.verification_reason
    strip = Workbench(agent.manager).strip(meta, None, None, None, None)
    assert next(u for u in strip["units"] if u["segment_id"] == "BS07")["safety_recheck"] is True
    assert call(agent, LCCA).result["priced_unit_count"] == 7


def test_coverage_in_infeasible_and_ranked_answers(agent, tmp_path, network):
    network.loc[3, "width_m"] = None
    ingest(tmp_path, network)
    result = call(agent, SOLVE, budget_yuan=1).result
    assert result["solver_status"] == "infeasible" and result["input_gaps"] == {"area_m2": ["BS03"]}
    assert result["scope_unit_count"] == 8 and result["priced_unit_count"] == 7
    ranked = agent.chat("只做 SMAA 排序", project_id="mixed")
    assert ranked.verification.ok and "area_m2" not in ranked.answer
    both = agent.chat("请同时做 SMAA 排序和 LCCA 计价", project_id="mixed")
    assert both.verification.ok and both.answer.count("area_m2") == 1


def test_no_silent_backdating_or_masked_key_conflicts(tmp_path, network):
    invalid = network.assign(as_of_year=2027, pci_standard_t=None)
    with pytest.raises(ValueError, match="标准 PCI.*8 条.*mixed.csv!R10"):
        ingest(tmp_path, pd.concat([network, invalid]))
    with pytest.raises(ValueError, match="单元编号与年份重复"):
        ingest(tmp_path, pd.concat([network, network.iloc[:1].assign(pci_standard_t=None)]))
    with pytest.raises(ValueError, match="交通量年份不能晚于检测年份"):
        ingest(tmp_path, network.assign(traffic_year=2027))
    assert not (tmp_path/"projects/mixed").exists()


def test_incomplete_history_preserves_spatial_calibration(agent, tmp_path):
    prepare_project(tmp_path, "basin_no_fwd")
    frame = pd.read_csv(tmp_path/"basin_no_fwd.csv")
    frame.loc[0, "start_m"] = None
    meta = ingest(tmp_path, frame)
    raw, _, source = _external_panel(agent.manager, meta, 2026)
    adapter = PanelForecastAdapter()
    prior = adapter.adapt(raw, origin=2024)
    assert prior.loc[prior.segment_id.eq("BS00"), "spatial_block_id"].item().endswith("_unlocated")
    assert source == "local_fit" and sorted(adapter.adapt(raw, origin=2026).spatial_block_id.value_counts()) == [1, 7]
    history = adapter.adapt(raw.assign(target_pci_standard_t1=raw.pci_standard_t), cutoff=2026)
    assert len(history) == 15 and not history.spatial_block_id.str.endswith("_unlocated").any()
    assert history.groupby("segment_id").partition.nunique().max() == 1
    pred, _ = forecast_frame("mixed", agent.manager)
    assert len(pred) == 8 and pred.calibration.eq("clustered_kernel_nex_cqr").all()
    ingest(tmp_path, frame.assign(start_m=None), "unlocated")
    temporal, _ = forecast_frame("unlocated", agent.manager)
    assert temporal.calibration.eq("temporal_only_nex_cqr").all()


@pytest.mark.parametrize("bounds", [
    [(.2, .2)]*5, [(.2, .2)]+[(.1, .3)]*4, [(.2, .4)]*5, [(.1, .2)]*5,
    [(.1, .1)]*4+[(.1, .8)], [(0, 0), (.15, .35), (.15, .35), (.2, .3), (.25, .4)],
])
def test_bounded_weights_cover_faces_and_singletons(bounds):
    spec = dict(zip(FACTORS, bounds, strict=True))
    draws = sample_weights("W_interval", spec, np.random.default_rng(42), 256)
    lo, hi = np.array(bounds).T
    assert draws.shape == (256, 5) and (draws >= lo).all() and (draws <= hi).all()
    np.testing.assert_allclose(draws.sum(axis=1), 1, atol=1e-14, rtol=0)
    if sum(lo) < 1 < sum(hi) and (lo < hi).sum() > 1:
        assert np.ptp(draws[:, lo < hi], axis=0).min() > 0


@pytest.mark.parametrize("bounds", [[(.3, .4)]*5, [(0, .1)]*5, [(.3, .2)]+[(0, .4)]*4])
def test_empty_weight_sets_still_fail(bounds):
    with pytest.raises(ValueError, match="Empty weight simplex"):
        sample_weights("W_interval", dict(zip(FACTORS, bounds, strict=True)), np.random.default_rng(42), 16)


def test_missing_inputs_do_not_cancel_independent_reads(agent, tmp_path, network):
    meta = ingest(tmp_path, network.drop(columns="width_m"))
    available = compact_tool_contracts(agent.registry, meta)
    assert SMAA in available and LCCA not in available
    t = agent.chat("请同时做 SMAA 排序和 LCCA 计价", project_id="mixed")
    assert t.verification.ok and t.stop_reason == "partial_results" and "检测面积" in t.answer
    assert t.execution_issues[0].tool == LCCA and t.final_source == "partial_results"
    assert [r.tool_name for r in t.receipts] == [SMAA] and len(t.receipts[0].result["rankings"]) == 8
    only = agent.chat("只做 LCCA 计价", project_id="mixed")
    assert only.stop_reason == "missing_inputs" and not only.tool_calls and "检测面积" in only.answer
    failed = agent.chat("请按42万元试排", project_id="mixed")
    assert failed.stop_reason == "missing_inputs" and not failed.plan_events and "尚未判断可行性" in failed.answer
    assert not agent.get_session(failed.session_id).budget_yuan


def test_zero_testing_budget_does_not_erase_mandatory_tests(agent, tmp_path, network):
    ingest(tmp_path, network)
    parameter_model(agent.registry.tools[VOI]).model_validate({"budget_yuan": 0})
    t = agent.chat("路面预算42万元，补测预算0元，请试排方案并解释依据", project_id="mixed")
    assert t.verification.ok and t.plan_events
    by_name = {r.tool_name: r for r in t.receipts}
    assert by_name[VOI].result["spent_yuan"] == 0 and not by_name[VOI].result["workorders"]
    plan = by_name[SOLVE].result
    assert plan["voi_budget_yuan"] == plan["voi_cost_yuan"] == 0
    assert plan["spend_yuan"] <= plan["budget_yuan"] == 420000
    rows = call(agent, INSPECT, plan_id=plan["plan_id"], ledger_id="04").result["rows"]
    assert any(r["workorder_status"] == "必测缺口，待追加预算" for r in rows)
    assert all(not r["total_cost_yuan"] for r in rows)
    for tool, args in [(SOLVE, dict(budget_yuan=0)), (SOLVE, dict(budget_yuan=420000, voi_budget_yuan=-1)),
                       (VOI, dict(budget_yuan=-1)), (VOI, dict(cost_scale=0))]:
        with pytest.raises(ValueError):
            call(agent, tool, **args)


def test_zero_voi_on_workbench(tmp_path, network):
    ingest(tmp_path, network)
    with TestClient(create_agent_v5_app(db_dir=tmp_path, mode="offline")) as client:
        url = API5+"/projects/mixed/voi"
        result = client.get(url, params={"budget_yuan": 0}).raise_for_status().json()
        assert result["spent_yuan"] == result["tested_units"] == 0 and not result["workorders"]
        assert client.get(url, params={"budget_yuan": -1}).status_code == 422


def test_l1_inspections_are_not_l2_workorders(agent, tmp_path):
    triage = pd.read_csv(MOUNT["matrix"].with_name("network_triage_queues_v4_1.csv"))
    pending = triage.loc[triage.full_5_inspection_required]
    r = call(agent, VOI, ROAD, segment_ids=pending.segment_id.tolist())
    assert Counter(r.result["l1_inspections"].values()) == Counter(pending.maintenance_triage)
    assert r.result["l1_inspection_count"] == len(pending) == 314
    assert r.result["l1_queue_counts"] == dict(Counter(pending.maintenance_triage))
    fields = {"rqi_t", "rdi_t", "pbi_t", "sri_t"}
    assert set(r.missing_fields) == fields | {"full_5_inspection"}
    assert r.result["l1_inspection_cost_yuan"] is None
    assert set(r.result["l1_missing_by_field"]) == fields
    assert all(set(ids) == set(pending.segment_id) for ids in r.result["l1_missing_by_field"].values())
    assert not r.result["workorders"] and r.result["spent_yuan"] == 0 and "费用待核" in r.summary
    prepare_project(tmp_path, "basin_pci")
    t = agent.chat("做 L1 初筛并列出 VoI 补测", project_id="basin_pci")
    assert t.verification.ok and "五指标补检" in t.answer
    assert t.receipts[0].result["l1_inspection_count"] == 8 and not t.plan_events
    assert all(k in t.answer for k in ("RQI", "RDI", "PBI", "SRI", "费用待核"))
    sample = call(agent, SCREEN, "basin_pci", limit=1).result
    assert sample["scope_unit_count"] == sample["l1_inspection_count"] == 8
    assert len({d["segment_id"] for d in sample["decisions"]}) == 1
