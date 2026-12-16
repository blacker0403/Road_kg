"""Engineering tool integration contracts. All mutable projects and plans use pytest's own root."""
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import EMPTY, MOUNT, ROAD, ROOT, WORKSPACE, domain_search
from pavement_knowledge.agent_v5.capability_gate import CAPABILITIES, CapabilityGate, CapabilityViolationError
from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, profile_dataset, propose_schema_mapping
from pavement_knowledge.agent_v5.model_bundle import CUTOFF, load_frozen_bundle, verify_parity
from pavement_knowledge.agent_v5.registry import ToolRegistryV5, export_capability_matrix
from pavement_knowledge.agent_v5.schemas import InfeasibilityReport, PlanSnapshot, ToolReceipt
from pavement_knowledge.agent_v5.tools_decision import (
    analyze_treatment_lcca, compare_portfolio_plans, compute_smaa_ranking, inspect_engineering_ledger,
    solve_sectional_portfolio,
)
from pavement_knowledge.agent_v5.tools_knowledge import (
    optimize_combinatorial_voi, query_engineering_facts, read_matrix, run_deontic_screening,
)
from pavement_knowledge.agent_v5.tools_prediction import (
    ForecastUnavailable, predict_pavement_performance, query_archived_forecast,
)
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span
from pavement_knowledge.prediction_v3_1.forecast import ForecastBundle
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter

HIR = "TRT_HOT_IN_PLACE_RECYCLING"


@pytest.fixture(scope="module")
def frozen():
    return load_frozen_bundle()


@pytest.fixture
def isolated(monkeypatch):
    """Fail on access, even if the tool would later discard the foreign rows."""
    blocked = [ROOT / p for p in ("data/prediction_v2",
               "data/prediction_v3_1", "results/research/knowledge_v4_1", "results/research/decision_v3",
               "data/operational_inputs/h1", "data/operational_inputs/h2",
               "data/operational_inputs/pcst_candidate_pools.json.gz", "archive")]
    def guard(fn):
        def checked(path, *args, **kwargs):
            if isinstance(path, (str, Path)):
                assert not any(Path(path).resolve().is_relative_to(p) for p in blocked), path
            return fn(path, *args, **kwargs)
        return checked

    monkeypatch.setattr(duckdb, "connect", lambda *a, **kw: pytest.fail("Unexpected database connection"))
    monkeypatch.setattr(Path, "open", guard(Path.open))
    for method in ("read_parquet", "read_csv", "read_excel"):
        monkeypatch.setattr(pd, method, guard(getattr(pd, method)))


def external_frame(years=(2026,), n=8):
    return pd.DataFrame([dict(route_id="NORTH-17", segment_id=f"U{i}", direction_code="E", lane_code="01",
        start_m=150*i, end_m=150*(i+1), as_of_year=y, highway_grade="expressway", pavement_type="asphalt",
        structure_category="subgrade", width_m=3.75, pci_standard_t=87.5+.1*i+.15*(max(years)-y),
        rqi_t=88.8, rdi_t=91.8, sri_t=72.+i, pbi_t=99., service_age_years=i+5,
        natural_traffic_veh_per_day=9800.) for y in years for i in range(n)])


def ingest(tmp_path, df, project="region", ext="csv", overrides=None):
    path = tmp_path / f"{project}.{ext}"
    getattr(df, "to_" + ("excel" if ext == "xlsx" else ext))(path, index=False)
    proposal = propose_schema_mapping(path)
    return confirm_and_ingest(project, path, proposal.mapping, overrides, tmp_path/"projects")


def test_empty_local_search_and_verbatim_graph(isolated, tmp_path):
    assert WorkspaceManager(tmp_path).get_project(EMPTY).completeness_tier == "empty"
    registry = ToolRegistryV5(tmp_path)
    receipt = registry.execute("search_domain_knowledge", dict(query="微表处的适用条件、抗滑、车辙与施工温度",
                                                               char_budget=3000))
    assert ToolReceipt.model_validate_json(receipt.model_dump_json()) == receipt
    assert receipt.project_id == EMPTY and receipt.execution_mode == "live_inference"
    assert receipt.result["verified_anchors"] and receipt.result["evidence_status"] == "relevant_verified"
    result = domain_search.search(receipt.params["query"], 5, 3000, False)
    assert result["graph_edges"] and result["verified_anchors"] and result["selected_edges"]
    assert 0 < result["used_chars"] == sum(len(c["text"]) for c in result["cards"]) <= 3000
    assert not result["case_chars"] and "pack_pcst" in receipt.upstream_dependencies
    assert any(c["kind"] == "rule" for c in result["cards"])
    for c in result["cards"]:
        if c["kind"] in ("normative_clause", "rule", "source_excerpt"):
            assert c["anchor_verified"] and check_span(c["source_locator"], c["text"])
    with pytest.raises(CapabilityViolationError):
        registry.execute("query_engineering_facts", {"project_id": EMPTY})
    assert not list(tmp_path.iterdir())


def test_column_audit_stakes_ambiguity_and_conflicts(tmp_path, isolated):
    path = tmp_path/"regional.csv"
    path.write_text("路线编号,单元ID,年份,起点桩号(km),终点桩号(km),PCI,修补PCI,备注\n"
                    "001,s,2025,2.1,2.25,90,91,\n001,s,2025,2.1,2.25,90,91,\n001,s,2025,2.1,2.25,82,88,\n")
    p = propose_schema_mapping(path)
    assert p.profile == profile_dataset(path)
    assert p.profile["duplicate_rows"] == 1 and p.profile["conflicting_rows"] == 2
    assert p.profile["missingness"]["备注"] == 3 and p.profile["year_columns"] == ["年份"]
    assert p.unit_hints["起点桩号(km)"] == "km" and "修补PCI" not in p.mapping and p.ambiguities
    with pytest.raises(ValueError, match="单元编号与年份重复"):
        confirm_and_ingest("conflict", path, p, projects_root=tmp_path)
    path.write_text("\n".join(path.read_text().splitlines()[:2]))
    meta = confirm_and_ingest("local", path, p, projects_root=tmp_path)
    row = WorkspaceManager(tmp_path).units("local").iloc[0]
    assert meta.route_ids == ["001"] and (row.start_m, row.end_m) == (2100., 2250.)
    for pid in ("../escape", ".", "/tmp", EMPTY, ROAD, "local"):
        with pytest.raises(ValueError):
            confirm_and_ingest(pid, path, p.mapping, projects_root=tmp_path)


def test_temporal_parity_and_live_change(frozen):
    from pavement_knowledge.core.forecast_primitives import Features

    assert type(frozen.model.features) is Features
    parity = verify_parity(frozen)
    assert parity["units"] == len(pd.read_parquet(MOUNT["forecasts"], columns=["segment_id"]))
    assert frozen.model.cfg["copula"]["primary"] == "gaussian"
    assert set(parity["max_abs_diff"]) == {"pci_standard_q50", "pci_standard_conformal_lo", "pci_standard_conformal_hi",
                                          "pci_standard_prob_lt_threshold_cdf", "pqi_q50",
                                          "pqi_conformal_lo", "pqi_conformal_hi"}
    assert max(parity["max_abs_diff"].values()) < 1e-5
    sid = read_matrix(candidate_field="candidate").segment_id.iloc[0]
    before = predict_pavement_performance(ROAD, segment_id=sid)
    changed = predict_pavement_performance(ROAD, segment_id=sid, overrides={"pci_standard_t": 67., "rqi_t": None})
    a, b = (r.result["forecasts"][0] for r in (before, changed))
    assert b["pci_standard_q50"] != a["pci_standard_q50"] and b["pci_standard_t"] == 67
    assert b["input_mode"] == "pci_fallback" and b["pqi"] is None
    assert b["engineering_role"] == "coarse_screening_and_inspection_trigger"
    assert b["knowledge_kind"] == "model_prediction" and b["trained_through"] <= b["as_of_year"]
    assert changed.is_counterfactual and changed.execution_mode == "live_inference"
    with pytest.raises(ForecastUnavailable, match="trained_through"):
        predict_pavement_performance(ROAD, as_of_year=CUTOFF-1)


def test_external_pci_only_and_temporal_refusal(tmp_path, frozen, isolated):
    root = tmp_path/"projects"
    df = external_frame()[["route_id", "segment_id", "as_of_year", "pci_standard_t"]]
    meta = ingest(tmp_path, df)
    assert meta.completeness_tier == "pci_only" and not (root/"region"/"panel.parquet").exists()
    pred = predict_pavement_performance("region", projects_root=root)
    assert pred.result["model_source"] == "frozen_transfer"
    assert all(row["pqi"] is None and row["ood_warning_level"] == "HIGH_UNSEEN_ROUTE_MODE"
               and row["input_mode"] == "pci_fallback" for row in pred.result["forecasts"])
    basic = run_deontic_screening("region", segment_id="U0", projects_root=root)
    assert basic.result["partial_l1"] and any(d["region"] == "BND_L1_MISSING" for d in basic.result["decisions"])
    failed = solve_sectional_portfolio("region", 315023., projects_root=root)
    report = InfeasibilityReport.model_validate(failed.result)
    assert {"area_m2", "lane_code"} <= set(report.missing_fields)
    assert "predict_pavement_performance" in report.fallback_tools
    ingest(tmp_path, df.assign(as_of_year=CUTOFF-1), "past")
    with pytest.raises(ForecastUnavailable, match="trained_through"):
        predict_pavement_performance("past", projects_root=root)
    with pytest.raises(CapabilityViolationError):
        query_archived_forecast("region", projects_root=root)
    with pytest.raises(ValueError):
        inspect_engineering_ledger("region", projects_root=root)


@pytest.mark.parametrize("years,ext,tier,source", [
    ((2026,), "xlsx", "no_history", "frozen_transfer"),
    ((2021, 2022, 2023), "parquet", "no_fwd", "local_fit"),
])
def test_external_end_to_end_no_mounted_data(tmp_path, frozen, isolated, years, ext, tier, source):
    root = tmp_path/"projects"
    df = external_frame(years)
    meta = ingest(tmp_path, df, ext=ext, overrides={
        "cost_overrides": {HIR: 95.}, "threshold_overrides": {"tau_crit": 89.}})
    assert meta.completeness_tier == tier and meta.years == list(years)
    assert (root/"region"/"panel.parquet").exists() == (len(years) > 1)
    reg = ToolRegistryV5(root)
    facts = reg.execute("query_engineering_facts", dict(project_id="region", segment_id="U0")).result
    assert len(facts["historical_metrics"]) == len(years)
    assert facts["units"][0]["area_m2"] == 562.5
    if ext == "xlsx":
        assert facts["units"][0]["source_sheet"] == "Sheet1"
    screen = run_deontic_screening("region", segment_id="U0", projects_root=root)
    assert screen.result["min_verification_set"] and screen.execution_mode == "live_inference"
    assert any(d["Pl_hard"] > d["Bel_hard"] for d in screen.result["decisions"])
    forecast = predict_pavement_performance("region", projects_root=root).result
    assert forecast["model_source"] == source and forecast["trained_through"] <= max(years)
    assert all(f["tau_crit"] == 89 and f["pqi"] is not None for f in forecast["forecasts"])
    ranks = compute_smaa_ranking("region", projects_root=root)
    assert ranks.execution_mode == "live_optimization" and ranks.result["candidate_pool_size"] == len(df.segment_id.unique())
    lcca = analyze_treatment_lcca("region", discount_rate=.03, projects_root=root)
    assert lcca.execution_mode == "live_inference" and lcca.is_counterfactual
    assert any(o["main_cost_yuan"] == 95*562.5 for o in lcca.result["options"] if o["treatment_id"] == HIR)
    plan = solve_sectional_portfolio("region", 375999.12, projects_root=root, voi_budget_yuan=38000)
    assert plan.result["solver_status"] == "optimal" and plan.result["recomputed_spend_error"] == 0.
    assert plan.result["voi_cost_yuan"] <= 38000 and len(plan.result["ledgers"]) == 6
    orders = inspect_engineering_ledger("region", plan.result["plan_id"], "04", projects_root=root)
    assert {r["route_id"] for r in orders.result["rows"]} == set(meta.route_ids)
    assert all(r["source_record_id"].startswith(meta.source_file) for r in orders.result["rows"])
    with pytest.raises(CapabilityViolationError):
        query_engineering_facts("region", route_id="not-this-region", projects_root=root)


def test_registry_gate_and_non_grid_budget(tmp_path, monkeypatch):
    monkeypatch.setitem(WORKSPACE, "results", tmp_path)
    gate = CapabilityGate()
    for action in ("administrative_approval", "sign_off", "field_dispatch", "external_submission", "db_mutation"):
        with pytest.raises(CapabilityViolationError):
            gate.validate(action, {"project_id": ROAD})
    for invalid in (True, 0, -1, np.nan, np.inf):
        with pytest.raises(CapabilityViolationError):
            gate.validate("solve_sectional_portfolio", dict(project_id=ROAD, budget_yuan=invalid))
    for valid in (0.1, 3192874.23, 1.1e8):
        assert gate.validate("solve_sectional_portfolio", dict(project_id=ROAD, budget_yuan=valid))
    with pytest.raises(CapabilityViolationError):
        ToolRegistryV5().execute("query_engineering_facts", dict(project_id=ROAD, sql="arbitrary"))
    matrix = pd.read_csv(export_capability_matrix())
    assert set(matrix.tool_name) == set(CAPABILITIES) == set(ToolRegistryV5().tools)
    assert set(matrix.group) == {"A1", "A2", "A3", "A4", "A5"}
    assert "live_inference" in matrix.set_index("tool_name").at["compute_smaa_ranking", "execution_modes"]


@pytest.fixture(scope="module")
def plans(tmp_path_factory):
    """Record the live SMAA criterion and prohibit the two Phase C fallback loaders."""
    from pavement_knowledge.agent_v5 import decision_inputs
    from pavement_knowledge.decision_v3 import network_decision_adapter

    root = tmp_path_factory.mktemp("v5_plans")
    seen = []
    run, read = decision_inputs.run_smaa, pd.read_csv

    def rank(pool, cfg):
        seen.append(pool.set_index("segment_id").max_bel_eff.sort_index())
        return run(pool, cfg)

    def csv(path, *args, **kwargs):
        assert Path(path).name != "voi_workorder_preview.csv"
        return read(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(network_decision_adapter, "local_network", lambda *a: pytest.fail("Bound network"))
        patch.setattr(decision_inputs, "run_smaa", rank)
        patch.setattr(pd, "read_csv", csv)
        solved = [solve_sectional_portfolio(ROAD, budget, projects_root=root, **kw) for budget, kw in [
            (5000000, {}), (4730000, {}), (3500000, {"excluded_treatments": [HIR]})]]
    assert len(seen) == len(solved)
    return root, solved, seen


def test_organic_replay_and_off_grid_matched_ledgers(plans):
    root, solved, _ = plans
    for i, (receipt, expected) in enumerate(zip(solved[:2], [
            (191, 43, 61, 4987162.5), (187, 42, 60, 4722662.5)]), 1):
        d = receipt.result
        assert receipt.execution_mode == "live_optimization" and d["solver_status"] == "optimal"
        assert tuple(d[k] for k in ("n_candidates", "n_transitions", "n_sections", "spend_yuan")) == expected
        assert d["plan_id"] == f"plan_v{i}" and d["recomputed_spend_error"] == d["non_exempt_short_sections"] == 0
        assert d["mip_gap"] <= 1e-5 and d["spend_yuan"] <= d["budget_yuan"]
        assert d["net_benefit_m2"] >= d["best_greedy_score"]-1e-6 and d["safety_covered"] == 49
        assert len(d["ledgers"]) == 6
        for code in range(1, 7):
            ledger = inspect_engineering_ledger(ROAD, d["plan_id"], code, projects_root=root, limit=1500)
            assert ledger.execution_mode == "archived_query" and ledger.result["row_count"] > 0
            rows = ledger.result["rows"]
            if code == 1:
                assert sum(r["total_cost_yuan"] for r in rows) == d["spend_yuan"]
                assert all(r["length_exempt"] or r["length_m"] >= r["min_length_m"] for r in rows)
            if code == 4:
                assert sum(r["total_cost_yuan"] or 0 for r in rows) == d["voi_cost_yuan"]
            if code == 6:
                assert rows[0]["方案值"] == d["budget_yuan"] and rows[1]["方案值"] == d["spend_yuan"]
        row = inspect_engineering_ledger(ROAD, d["plan_id"], "06", sheet_name="预算对照",
                                        projects_root=root).result["rows"]
        assert len(row) == 1 and row[0]["预算（元）"] == d["budget_yuan"]
        assert row[0]["同预算增益"] == pytest.approx(d["gain_vs_best_greedy_pct"]/100)


def test_exclusion_recomputes_evidence_backups_and_differences(plans):
    root, solved, seen = plans
    a, _, b = [s.result for s in solved]
    assert b["budget_yuan"] == 3500000 and 0 < b["spend_yuan"] <= b["budget_yuan"]
    assert b["recomputed_spend_error"] == 0 and b["smaa_recomputed"] and solved[-1].is_counterfactual
    assert HIR not in b["evidence_treatments"] and HIR not in b["selected_treatments"]
    assert b["evidence_count"] < a["evidence_count"] and b["voi_cost_yuan"] != a["voi_cost_yuan"]
    matrix = read_matrix(candidate_field="candidate")
    valid = matrix[matrix.region.isin(["POS_FULL", "POS_L1", "BND_ADVISORY", "POS_PRETREAT"]) & matrix.treatment_id.ne(HIR)]
    expected = valid.groupby("segment_id").Bel_eff.max().reindex(seen[-1].index, fill_value=0.)
    np.testing.assert_allclose(seen[-1], expected)
    assert seen[0].equals(seen[1]) and not seen[-1].equals(seen[0])
    for i in range(1, 6):
        ledger = inspect_engineering_ledger(ROAD, b["plan_id"], i, limit=2000, projects_root=root)
        assert HIR not in ledger.model_dump_json()
    change = compare_portfolio_plans(ROAD, a["plan_id"], b["plan_id"], projects_root=root)
    diff = change.result
    assert change.execution_mode == "live_inference" and diff["removed_sections"] and diff["removed_units"]
    assert set(diff["removed_units"]) == set(diff["cancellation_reasons"])
    assert len(diff["added_units"])-len(diff["removed_units"]) == b["n_units"]-a["n_units"]
    assert diff["cost_delta_yuan"] == b["spend_yuan"]-a["spend_yuan"]
    assert diff["risk_delta_m2"] == pytest.approx(b["delta_risk_m2"]-a["delta_risk_m2"])
    assert diff["safety_delta"] == b["safety_covered"]-a["safety_covered"]
    replay = compare_portfolio_plans(ROAD, "archived", a["plan_id"], projects_root=root).result
    assert not any(replay[k] for k in ("added_units", "removed_units", "method_changed_units",
                                        "added_sections", "removed_sections", "method_changed_sections"))


def test_infeasibility_minimum_and_empty_windows(tmp_path):
    result = solve_sectional_portfolio(ROAD, 10000, projects_root=tmp_path)
    report = InfeasibilityReport.model_validate(result.result)
    assert report.solver_status == "infeasible" and report.minimum_feasible_budget_yuan > 10000
    assert report.minimum_length_m > 0 and report.relaxation_suggestions and "Budget" in report.conflict
    # A short corridor bounded by physical obstructions may legally be exempt.
    units = pd.read_csv(MOUNT["decision"]/"network_candidates.csv")
    ordinary = units[units.candidate & ~units.physical_pocket & units.special_kind.isna()]
    sid = ordinary.segment_id.iloc[0]
    result = solve_sectional_portfolio(ROAD, 100000, segment_ids=[sid], projects_root=tmp_path,
                                       min_length_override_m=500)
    assert result.result["solver_status"] == "infeasible" and "window" in result.result["conflict"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("error", [RuntimeError, ValueError])
def test_solver_failures_are_diagnostic(tmp_path, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error("test solver conflict")
    monkeypatch.setattr(SectionalMILP, "solve", fail)
    result = solve_sectional_portfolio(ROAD, 4754321, projects_root=tmp_path)
    d = InfeasibilityReport.model_validate(result.result)
    assert d.solver_status == "solver_failed"
    assert "test solver conflict" in d.conflict and d.minimum_feasible_budget_yuan > 0
    assert not list(tmp_path.iterdir())


def test_live_custom_weights_and_package_frontier():
    candidates = read_matrix(candidate_field="candidate").drop_duplicates("segment_id")
    route = candidates.route_id.value_counts().index[0]
    ids = candidates[candidates.route_id == route].head(9).segment_id.tolist()
    order = ["evid", "traffic", "cond", "age", "pred_risk"]
    ranking = compute_smaa_ranking(ROAD, route_ids=[route], segment_ids=ids, custom_weight_order=order, top_k=4)
    d = ranking.result
    assert ranking.execution_mode == "live_optimization" and d["weight_regime"] == "W_interval"
    assert d["candidate_pool_size"] == len(ids) and len(d["rankings"]) == 4
    assert {r["segment_id"] for r in d["rankings"]} <= set(ids)
    assert all(d["weight_spec"][a][0] >= d["weight_spec"][b][1]-1e-12 for a, b in zip(order, order[1:]))
    assert compute_smaa_ranking(ROAD).execution_mode == "archived_query"
    with pytest.raises(ValueError, match="permutation"):
        compute_smaa_ranking(ROAD, custom_weight_order=["cond"]*5)
    voi = optimize_combinatorial_voi(ROAD, [route], ids, 23456.78, allowed_packages=["PKG_FWD"],
                                    cost_scale=1.1, pass_prob_overrides={"pssi": .7})
    r = voi.result
    assert voi.execution_mode == "live_optimization" and voi.is_counterfactual
    assert {o["package_id"] for o in r["workorders"]} == {"PKG_FWD"}
    assert {o["segment_id"] for o in r["workorders"]} <= set(ids)
    assert r["mobilisations"] == 1 and r["unit_cost_yuan"] + r["mobilisation_yuan"] == r["spent_yuan"]
    assert r["spent_yuan"] <= 23456.78 and r["delta_U_hard"] > 0 and r["expected_dual_unlocks"] >= 0
    assert 3 <= len(r["marginal_curve"]) <= 5 and all(p["marginal_objective"] >= -1e-7 for p in r["marginal_curve"])


def test_one_unit_six_layers_and_causal_archive(plans):
    root, solved, _ = plans
    pid = solved[0].result["plan_id"]
    sections = inspect_engineering_ledger(ROAD, pid, projects_root=root).result["rows"]
    ids = [sid for row in sections for sid in json.loads(row["segment_ids"])]
    candidates = set(read_matrix(candidate_field="candidate").segment_id)
    with duckdb.connect(str(MOUNT["database"]), read_only=True) as db:
        sid = db.execute("""
            SELECT min(m.segment_id) FROM segment_inspection_mapping m JOIN distress_records USING(inspection_id)
            JOIN segment_maintenance_mapping USING(segment_id) WHERE m.segment_id IN (SELECT unnest(?))
        """, [sorted(candidates.intersection(ids))]).fetchone()[0]
    facts = query_engineering_facts(ROAD, segment_id=sid)
    assert facts.data_source == "duckdb_read_only" and len(facts.result["layer_counts"]) == 6
    assert all(facts.result["layer_counts"].values()) and facts.evidence_refs
    for key in ("historical_metrics", "traffic", "structures", "distress_items", "maintenance_records"):
        assert all(r["source_file"] and r["sheet_name"] and r["row_number"] for r in facts.result[key])
    base = run_deontic_screening(ROAD, segment_id=sid)
    live = run_deontic_screening(ROAD, segment_id=sid, execution_mode="live_inference")
    compare = lambda rec: {r["treatment_id"]: (r["region"], r["Bel_hard"], r["Pl_hard"])
                           for r in rec.result["decisions"]}
    assert compare(base) == compare(live) and base.execution_mode == "archived_query"
    scenario = run_deontic_screening(ROAD, segment_id=sid, overrides={"pci": 40.})
    assert scenario.is_counterfactual and compare(scenario) != compare(live)
    forecast = query_archived_forecast(ROAD, segment_id=sid, scenario="all")
    paths = forecast.result["envelope"]
    assert {p["target_year"] for p in paths} == set(range(2026, 2031))
    assert len({p["scenario"] for p in paths}) == 4 and all(p["units"] == 1 for p in paths)
    assert forecast.result["annual"][0]["segment_id"] == sid
    final_drops = [p["drop_points"] for p in paths if p["target_year"] == 2030 and p["drop_points"] > 0]
    assert [p["drop_points"] for p in forecast.result["rapid_decay"]] == sorted(final_drops, reverse=True)
    assert forecast.result["annual"][0]["source_record_id"] in facts.evidence_refs
    assert compute_smaa_ranking(ROAD, segment_ids=[sid]).result["rankings"][0]["expected_rank"] == 1.
    cost = analyze_treatment_lcca(ROAD, segment_id=sid, life_case="hi", discount_rate=.05, gamma_green=.3)
    assert cost.result["options"] and cost.execution_mode == "live_inference" and cost.is_counterfactual
    assert all(o["discount"] == .05 and o["segment_id"] == sid for o in cost.result["options"])
    ledger = inspect_engineering_ledger(ROAD, pid, segment_id=sid, projects_root=root)
    assert ledger.result["row_count"] == 1 and sid in json.loads(ledger.result["rows"][0]["segment_ids"])


def test_multi_event_conflicts_and_observation_cutoff():
    with duckdb.connect(str(MOUNT["database"]), read_only=True) as db:
        sid, year = db.execute("""
            SELECT m.segment_id, m.reported_year FROM segment_maintenance_mapping m
            JOIN data_conflicts c ON list_contains(string_split(c.record_id, '|'), m.event_id)
            WHERE category='maintenance_event_year_conflict' ORDER BY 2, 1 LIMIT 1
        """).fetchone()
    all_rows = query_engineering_facts(ROAD, segment_id=sid).result
    assert any(c["category"] == "maintenance_event_year_conflict" for c in all_rows["conflicts"])
    past = query_engineering_facts(ROAD, segment_id=sid, as_of_year=year).result
    assert past["maintenance_records"]
    assert not any(c["category"] == "maintenance_event_year_conflict" for c in past["conflicts"])
    assert all(not r["conflict_reason"] and r["event_status"] != "conflict"
               and r["confidence_status"] != "conflict" for r in past["maintenance_records"])
    later = query_engineering_facts(ROAD, segment_id=sid, as_of_year=year+1).result
    assert any(c["category"] == "maintenance_event_year_conflict" for c in later["conflicts"])
    assert all(r["reported_year"] <= year and r["source_eval_year"] <= year for r in past["maintenance_records"])
    assert all(r["evaluation_year"] <= year for r in past["historical_metrics"])
    assert all(r["traffic_year"] <= year for r in past["traffic"])


def test_transition_evidence_respects_first_observation_year():
    sid = "G2518_YUNLUO_DOWN_B_310800_310900"

    def transitions(year):
        result = query_engineering_facts(ROAD, segment_id=sid, as_of_year=year).result
        return result["v3_2_evidence"]["transitions"]

    past = transitions(2022)
    assert past and all(row["after_eval_year"] <= 2022 for row in past)
    assert "MEVT_00027" not in json.dumps(past)
    assert all(row[field] is None for row in past for field in (
        "dated_events", "first_lane_year", "first_direction_year", "conflict_year", "raw_history_t", "raw_history_t1"))
    later = next(row for row in transitions(2024) if row["after_eval_year"] == 2022)
    assert later["first_lane_year"] == 2024 and later["event_ids"] == "MEVT_00027"
    assert later["dated_events"].startswith("2024:MEVT_00027:")
    assert transitions(None)[0]["raw_history_t"] == "2022年2cmOGFC-10"


def test_route_direction_aggregation_and_case_share():
    r = query_archived_forecast(ROAD, aggregate_by="route", target_year=2030, rapid_decay_threshold=.2)
    assert all(row["target_year"] == 2030 and "direction_code" not in row for row in r.result["envelope"])
    assert sum(row["units"] for row in r.result["envelope"]) == r.result["unit_count"]
    assert r.result["rapid_decay"] and all(row["drop_points"] >= .2 for row in r.result["rapid_decay"])
    with pytest.raises(ValueError):
        query_archived_forecast(ROAD, aggregate_by="lane")
    packed = domain_search.search("就地热再生历史案例", 5, 6000, True)
    assert 0 < packed["case_chars"] <= packed["used_chars"]*.25 and packed["verified_anchors"]


def test_external_collision_and_cold_cache(tmp_path, frozen, monkeypatch):
    from pavement_knowledge.agent_v5 import tools_prediction

    same_code = next(iter(frozen.ood.support))[0]
    df = external_frame().assign(route_id=same_code)
    root = tmp_path/"projects"
    ingest(tmp_path, df)
    monkeypatch.setattr(duckdb, "connect", lambda *a, **kw: pytest.fail("Unexpected mounted read"))
    r = predict_pavement_performance("region", projects_root=root)
    assert all(f["route_id"] == same_code and f["route_mode_hist_support"] == 0 for f in r.result["forecasts"])
    monkeypatch.setattr(tools_prediction, "CACHE", tmp_path/"absent.pkl")
    assert not hasattr(tools_prediction, "ensure_frozen_bundle")
    with pytest.raises(ForecastUnavailable, match="No prepared transfer bundle"):
        predict_pavement_performance("region", projects_root=root)
    assert not (tmp_path/"absent.pkl").exists()


def test_wide_panel_and_local_catalog(tmp_path, isolated):
    root = tmp_path/"projects"
    df = external_frame().drop(columns=["as_of_year", "pci_standard_t"]).assign(
        PCI_2021=89.5, PCI_2022=89., PCI_2023=88.5, pssi=98., structural_strength_adequate=True, distress_items="已调查")
    meta = ingest(tmp_path, df, overrides={"treatment_overrides": {
        "LOCAL_WEAR": {"rule_treatment": "TRT_NOVACHIP", "name": "本地试算工法", "min_length_m": 150}},
        "cost_overrides": {"LOCAL_WEAR": 48.}})
    assert meta.years == [2021, 2022, 2023] and meta.completeness_tier == "full"
    panel = WorkspaceManager(root).units("region", history=True)
    assert len(panel) == len(df)*3
    assert panel.loc[panel.as_of_year < 2023, ["sri_t", "pssi", "service_age_years"]].isna().all().all()
    plan = solve_sectional_portfolio("region", 310000., projects_root=root,
                                     allowed_treatments=["LOCAL_WEAR"], voi_budget_yuan=1.)
    assert plan.result["selected_treatments"] == ["LOCAL_WEAR"] and plan.result["voi_cost_yuan"] == 0.
    rows = inspect_engineering_ledger("region", plan.result["plan_id"], projects_root=root).result["rows"]
    assert all(r["main_cost_yuan"] == r["area_m2"]*48 and r["backup_l1_treatment_id"] is None for r in rows)


def test_special_structures_and_live_scenario(tmp_path, frozen, isolated):
    df = external_frame(n=12)
    df.loc[[4, 8], "structure_category"] = ["culvert", "boundary"]
    root = tmp_path/"projects"
    ingest(tmp_path, df)
    hypothetical = run_deontic_screening("region", segment_id="U4", execution_mode="counterfactual",
                                        overrides={"rut_depth_mm": 18.}, projects_root=root)
    assert hypothetical.execution_mode == "counterfactual" and hypothetical.is_counterfactual
    assert hypothetical.result["decisions"]
    receipt = solve_sectional_portfolio("region", 415080.25, gap_mode="pure_candidates",
        cost_basis="mid", route_equity_cap=.7, safety_policy="unconstrained_tradeoff",
        min_length_override_m=150, skid_priority_tilt=.15, projects_root=root)
    data = receipt.result
    assert data["solver_status"] == "optimal" and data["max_route_spend_yuan"] <= .7*415080.25
    assert data["priority_commitment_yuan"] == data["n_transitions"] == data["recomputed_spend_error"] == 0
    rows = inspect_engineering_ledger("region", data["plan_id"], "03", projects_root=root).result["rows"]
    assert {r["structure"] for r in rows} == {"culvert", "boundary"}
    assert {r["special_kind"] for r in rows} == {"special", "boundary"}


def test_historical_mixed_maintenance_cell_and_unit_summaries():
    with duckdb.connect(str(MOUNT["database"]), read_only=True) as db:
        sid, inspection, year, raw, valid = db.execute("""
            SELECT m.segment_id, i.inspection_id, i.evaluation_year, i.maintenance_history_raw, os.raw_token
            FROM segment_inspection_mapping m JOIN inspections i USING (inspection_id)
            JOIN maintenance_observation_sources os ON os.source_inspection_id=i.inspection_id
            WHERE contains(i.quality_flags, 'maint_backfilled_future_year') AND NOT os.is_backfilled_into_earlier_table
            ORDER BY i.evaluation_year, m.segment_id, i.inspection_id LIMIT 1
        """).fetchone()
    result = query_engineering_facts(ROAD, segment_id=sid, as_of_year=year).result
    row = next(r for r in result["historical_metrics"] if r["inspection_id"] == inspection)
    assert raw != valid and row["maintenance_history_raw"] == valid
    assert "maint_backfilled_future_year" not in row["quality_flags"]
    for tag in ("pci", "pqi"):
        unit = result["units"][0]
        years = [int(y) for y in unit["years_observed_"+tag].split("|") if y]
        assert len(years) == unit[tag+"_years_count"] and max(years) <= year
    assert all(not r["is_backfilled_into_earlier_table"] and r["earliest_non_backfill_eval_year"] <= year
               and r["sample_source_locator"] == r["source_locator"] for r in result["maintenance_records"])
    original = query_engineering_facts(ROAD, segment_id=sid).result
    assert next(r for r in original["historical_metrics"] if r["inspection_id"] == inspection)["maintenance_history_raw"] == raw


def test_locked_origin_includes_observations_without_next_year_labels(frozen, monkeypatch):
    # Independent roster: previous transitions end at the origin, before the later exclusions.
    observed = pd.read_parquet(MOUNT["panel"], filters=[("after_eval_year", "=", CUTOFF)],
                               columns=["segment_id", "target_source_record_id", "target_pci_standard_t1"])
    paired = pd.read_parquet(MOUNT["panel"], filters=[("as_of_year", "=", CUTOFF)], columns=["segment_id"])
    unpaired = set(observed.segment_id) - set(paired.segment_id)
    assert len(unpaired) == 654
    read = pd.read_parquet

    def causal_read(path, **kwargs):
        if path == MOUNT["panel"]:
            assert ("after_eval_year", "<=", CUTOFF) in kwargs["filters"]
        return read(path, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", causal_read)
    receipt = predict_pavement_performance(ROAD, as_of_year=CUTOFF, limit=len(observed))
    result = receipt.result
    assert result["unit_count"] == len(observed) == 11706
    assert receipt.uncertainty["structure_effective_time_unknown"] == result["unit_count"]
    assert receipt.uncertainty["undated_thickness_used"] == 10719
    assert "2024" in receipt.uncertainty["causal_availability"]
    assert "生效时间未知" in receipt.summary and "当时已可用" in receipt.summary
    rows = {r["segment_id"]: r for r in result["forecasts"]}
    assert set(rows) == set(observed.segment_id)
    for r in observed[observed.segment_id.isin(unpaired)].itertuples():
        unit = rows[r.segment_id]
        assert unit["source_record_id"] == r.target_source_record_id and unit["pci_standard_t"] == r.target_pci_standard_t1
        assert unit["trained_through"] == CUTOFF and unit["target_year"] == CUTOFF+1
        assert unit["pci_standard_q50"] is not None


def test_mounted_thickness_disclosure_counts_requested_scope_not_display_limit(frozen):
    frame = pd.read_parquet(MOUNT["features"], columns=["segment_id", "structure_effective_time_unknown",
                                                      "surface_thickness_cm", "has_thickness_conflict"])
    rows = frame[frame.structure_effective_time_unknown & frame.surface_thickness_cm.notna()]
    ids = [*rows.loc[~rows.has_thickness_conflict, "segment_id"][:2],
           *rows.loc[rows.has_thickness_conflict, "segment_id"][:1]]
    receipt = predict_pavement_performance(ROAD, segment_ids=list(ids), limit=1)
    assert receipt.uncertainty["structure_effective_time_unknown"] == len(ids) == 3
    assert receipt.uncertainty["undated_thickness_used"] == 2
    assert len(receipt.result["forecasts"]) == 1
    assert "2025" in receipt.uncertainty["causal_availability"]


def test_ood_and_conformal_bounds_are_route_population_properties(frozen):
    data = pd.read_parquet(MOUNT["forecasts"], columns=["segment_id", "route_id", "pci_standard_t",
                                                       "ood_warning_level", "pci_standard_conformal_lo"])
    row = data[data.ood_warning_level.eq("NORMAL")].nsmallest(1, "pci_standard_t").iloc[0]
    solo = predict_pavement_performance(ROAD, segment_id=row.segment_id).result["forecasts"][0]
    route = predict_pavement_performance(ROAD, route_id=row.route_id, limit=len(data)).result["forecasts"]
    match = next(r for r in route if r["segment_id"] == row.segment_id)
    assert solo["ood_warning_level"] == row.ood_warning_level
    assert solo["pci_standard_conformal_lo"] == pytest.approx(row.pci_standard_conformal_lo)
    for k in ("ood_warning_level", "ood_widen_factor", "pci_standard_conformal_lo", "pci_standard_conformal_hi"):
        assert solo[k] == match[k]


def test_counterfactual_rebuilds_all_observed_history(frozen, monkeypatch):
    data = pd.read_parquet(MOUNT["features"])
    row = data[data.input_mode.eq("full_5") & data.history_length_years.ge(5) & data.pci_repaired_t.notna()].iloc[0]
    with duckdb.connect(str(MOUNT["database"]), read_only=True) as db:
        past = db.execute("""
            SELECT evaluation_year, pci_standard, rqi, rdi, sri, pbi FROM inspections
            WHERE source_record_id IN (SELECT unnest(?)) AND evaluation_year < ? ORDER BY evaluation_year
        """, [list(row.history_source_record_ids_le_t), int(row.as_of_year)]).df().set_index("evaluation_year")
    changes = dict(pci_standard_t=31., rqi_t=100., rdi_t=45., sri_t=25., pbi_t=None, pssi_t=81.,
                   service_age_years=15.5)
    predict = ForecastBundle.predict

    def audit(bundle, query):
        one = query[query.segment_id.eq(row.segment_id)].iloc[0]
        for name in past:
            values = past[name].copy()
            values.loc[row.as_of_year] = changes[name+"_t"]
            assert one[name+"_rolling_min_le_t"] == pytest.approx(values.min())
            assert one[name+"_rolling_max_le_t"] == pytest.approx(values.max())
            assert one[name+"_rolling_std_le_t"] == pytest.approx(values.std(ddof=0))
            for lag, stat in [(1, "delta_prev_1y"), (2, "slope_prev_2y")]:
                prior = values.loc[row.as_of_year-lag]
                np.testing.assert_allclose(one[f"{name}_t_minus_{lag}"], prior)
                np.testing.assert_allclose(one[name+"_"+stat], (values.iloc[-1]-prior)/lag)
        assert one.service_age_years == 15.5 and not one.mask_pbi_t and one.mask_pssi_t
        assert one.patch_gap_t == one.pci_repaired_t-31
        other = query[query.segment_id.ne(row.segment_id)]
        assert len(other) and other.pci_standard_t.eq(other.segment_id.map(data.set_index("segment_id").pci_standard_t)).all()
        return predict(bundle, query)

    monkeypatch.setattr(ForecastBundle, "predict", audit)
    result = predict_pavement_performance(ROAD, segment_id=row.segment_id, overrides=changes).result
    assert result["unit_count"] == 1 and result["forecasts"][0]["pqi"] is None


@pytest.mark.parametrize("key,value", [
    ("pci_standard_t", -1), ("rqi_t", 100.01), ("pssi_t", 101.), ("sri_t", True),
    ("service_age_years", -1.), ("natural_traffic_veh_per_day", -3.), ("heavy_vehicle_veh_per_day", -1.),
    ("tau_crit", 0.), ("rdi_t", np.inf),
])
def test_counterfactual_observation_domains(tmp_path, isolated, key, value):
    ingest(tmp_path, external_frame(n=1))
    with pytest.raises(ValueError, match=key):
        predict_pavement_performance("region", projects_root=tmp_path/"projects", overrides={key: value})


def test_missing_forward_interval_uses_only_valid_transfer(tmp_path, frozen, isolated, monkeypatch):
    from pavement_knowledge.agent_v5 import tools_prediction

    df = external_frame((2024, 2025, 2026), n=20)
    df["start_m"] = df.start_m // 150 * 1000
    df["end_m"] = df.start_m + 150
    folds = PanelForecastAdapter().adapt(df.assign(start_stake_m=df.start_m), origin=2026)
    ids = folds.drop_duplicates("partition").set_index("partition").segment_id
    # The interval block disappears after the first transition. No earlier fit can predict it.
    df = df[df.segment_id.eq(ids.fit) | (df.segment_id.eq(ids.interval) & df.as_of_year.lt(2026))]
    ingest(tmp_path, df)
    ingest(tmp_path, df.assign(as_of_year=df.as_of_year-3), "older")
    monkeypatch.setattr(tools_prediction, "fit_forecaster", lambda *a, **kw: pytest.fail("No forward CQR fold"))
    root = tmp_path/"projects"
    result = predict_pavement_performance("region", projects_root=root).result
    assert result["model_source"] == "frozen_transfer" and result["trained_through"] == CUTOFF
    with pytest.raises(ForecastUnavailable, match="trained_through.*forward CQR"):
        predict_pavement_performance("older", projects_root=root)
    monkeypatch.setattr(tools_prediction, "CACHE", tmp_path/"absent.pkl")
    with pytest.raises(ForecastUnavailable, match="No prepared transfer bundle"):
        predict_pavement_performance("region", projects_root=root)


def test_nested_parquet_profile_and_historical_receipts(tmp_path, isolated):
    df = external_frame(n=3)
    distress = [{"kind": "crack", "length_m": .5, "marks": [1, 2]}]
    earlier = {"year": 2025, "method": "survey"}
    df["distress_items"] = [distress, [], None]
    df["maintenance_records"] = [[earlier, {"year": 2027, "method": "future"}], None, []]
    path = tmp_path/"nested.parquet"
    pd.concat([df, df.iloc[[0]], df.iloc[[0]].assign(distress_items=[[dict(distress[0], length_m=2.)]])]
              ).to_parquet(path, index=False)
    profile = profile_dataset(path)
    assert profile["duplicate_rows"] == 1 and profile["conflicting_rows"] == 2
    ingest(tmp_path, df, ext="parquet")
    kw = dict(segment_id="U0", projects_root=tmp_path/"projects")
    original = query_engineering_facts("region", **kw)
    assert ToolReceipt.model_validate_json(original.model_dump_json()) == original
    assert original.result["distress_items"][0]["distress_items"] == distress
    assert len(original.result["maintenance_records"][0]["maintenance_records"]) == 2
    at_origin = query_engineering_facts("region", as_of_year=2026, **kw)
    assert "future" not in json.dumps(at_origin.result)
    assert at_origin.result["units"][0]["maintenance_records"] == [earlier]


def test_external_skid_sources_partial_flags_and_effective_threshold(tmp_path, frozen, isolated):
    from pavement_knowledge.agent_v5.decision_inputs import decision_pool, settings

    root = tmp_path/"projects"
    df = external_frame().assign(sri_t=[None, 92, 77, 74, 78, 75, 76, 95],
        pwi_t=[74, 72, 88, 98, 90, 75, None, None], safety_recheck=[None, None, True, False, None, None, False, True],
        tau_crit=[None, 92., 92., 90., None, 89., 91., 88.])
    meta = ingest(tmp_path, df, overrides={"threshold_overrides": {"tau_crit": 89.}})
    cfg, _ = settings(meta)
    units = decision_pool(WorkspaceManager(root), meta, cfg).units
    assert units.safety_recheck.dtype == bool and units.safety_recheck.tolist() == [True]*4 + [False]*3 + [True]
    assert units.tau_crit.eq(89.).all() and units.raw_tau_crit.iloc[1] == 92. and pd.isna(units.raw_tau_crit.iloc[0])
    plan = solve_sectional_portfolio("region", 650000, projects_root=root).result
    rows = inspect_engineering_ledger("region", plan["plan_id"], "02", projects_root=root).result["rows"]
    assert {r["segment_id"] for r in rows} == {"U0", "U1", "U2", "U3", "U7"}
    only = ingest(tmp_path, df.drop(columns=["sri_t", "safety_recheck"]).rename(columns={"pwi_t": "PWI"}),
                  project="pwi_only")
    skid = decision_pool(WorkspaceManager(root), only, cfg).units
    assert set(skid[skid.safety_recheck].segment_id) == {"U0", "U1"}
    assert skid.tau_crit.iloc[1] == 92. and skid.tau_crit.notna().all()


def test_empty_ranking_and_historical_only_route(tmp_path, frozen, isolated, monkeypatch):
    from pavement_knowledge.agent_v5 import decision_inputs

    root = tmp_path/"projects"
    past = external_frame((2025,)).assign(route_id="PAST", segment_id=lambda d: "old-"+d.segment_id)
    ingest(tmp_path, pd.concat([past, external_frame().assign(pci_standard_t=55.)]))
    monkeypatch.setattr(decision_inputs, "run_smaa", lambda *a: pytest.fail("Empty pool must not draw weights"))
    for routes in (None, ["PAST"]):
        r = compute_smaa_ranking("region", route_ids=routes, projects_root=root)
        assert r.execution_mode == "live_inference" and r.result["solver_status"] == "skipped_empty_pool"
        assert r.result["samples"] == r.result["candidate_pool_size"] == 0 and r.result["rankings"] == []
    assert "current_year_observations" in r.missing_fields and "2026" in r.result["diagnostic"]
    kw = dict(projects_root=root, route_ids=["PAST"])
    assert analyze_treatment_lcca("region", **kw).result["option_count"] == 0
    report = solve_sectional_portfolio("region", 500000., **kw)
    assert "current_year_observations" in report.missing_fields and "2026" in report.result["conflict"]
    assert query_engineering_facts("region", route_id="PAST", projects_root=root).result["units"]


def test_smaa_needs_no_pricing_quantity(tmp_path, frozen, isolated):
    root = tmp_path/"projects"
    df = external_frame().drop(columns="width_m")
    ingest(tmp_path, df, overrides={"width_m": None})
    ranking = compute_smaa_ranking("region", projects_root=root)
    assert ranking.execution_mode == "live_optimization" and len(ranking.result["rankings"]) == len(df)
    assert "area_m2" in analyze_treatment_lcca("region", projects_root=root).missing_fields
    report = solve_sectional_portfolio("region", 650000, projects_root=root)
    assert report.result["solver_status"] == "missing_inputs" and "area_m2" in report.missing_fields


def test_counterfactual_screening_requires_effective_change(tmp_path, isolated):
    root = tmp_path/"projects"
    df = external_frame()
    ingest(tmp_path, df)
    kw = dict(projects_root=root, segment_id="U0")
    for overrides in (None, {}, {"pci_standard_t": df.pci_standard_t.iloc[0].item()}, {"pssi": None},
                      {"maintenance_stage": "preventive"}, {"treatment_application_mode": None}):
        with pytest.raises(ValueError, match="changed observation"):
            run_deontic_screening("region", execution_mode="counterfactual", overrides=overrides, **kw)
        assert not run_deontic_screening("region", overrides=overrides, **kw).is_counterfactual
    assert run_deontic_screening("region", overrides={"pci": 65.}, **kw).is_counterfactual
    assert run_deontic_screening("region", boundary="inclusive_boundary", **kw).is_counterfactual


def test_fractional_quantity_and_partial_source_ids(tmp_path, frozen, isolated):
    root = tmp_path/"projects"
    df = external_frame().assign(area_m2=375.07, source_record_id=["M", None, "ID", "", None, "foo", "bar", " "])
    ingest(tmp_path, df, overrides={"cost_overrides": {HIR: 67.5}})
    result = solve_sectional_portfolio("region", 650000., allowed_treatments=[HIR], projects_root=root).result
    assert result["solver_status"] == "optimal" and result["recomputed_spend_error"] == 0.
    assert result["var_cost_yuan"] == pytest.approx(len(df)*round(375.07*(67.5+3.), 2))
    rows = inspect_engineering_ledger("region", result["plan_id"], projects_root=root).result["rows"]
    ids = [sid for r in rows for sid in json.loads(r["source_record_ids"])]
    assert ids == ["M", "region.csv!R3", "ID", "region.csv!R5", "region.csv!R6", "foo", "bar", "region.csv!R9"]
    assert sum(r["total_cost_yuan"] for r in rows) == pytest.approx(result["spend_yuan"])


def test_belief_threshold_applies_to_unpriced_ledger_backups(tmp_path, frozen, isolated):
    root = tmp_path/"projects"
    # Measured rut depth leaves micro-surfacing above .6 and both unpriced seals below it.
    ingest(tmp_path, external_frame().assign(rut_depth_mm=4.))
    sections = []
    for threshold in (0., .6):
        plan = solve_sectional_portfolio("region", 650000., bel_eff_threshold=threshold, projects_root=root).result
        assert plan["bel_eff_threshold"] == threshold
        rows = inspect_engineering_ledger("region", plan["plan_id"], projects_root=root).result["rows"]
        assert rows and all(r["Bel_eff"] >= threshold for r in rows)
        sections.append(rows)
    assert any(r["backup_l1_treatment_id"] and r["common_backup_count"] for r in sections[0])
    assert all(r["backup_l1_treatment_id"] is None and r["common_backup_count"] == 0 for r in sections[1])
    blocked = solve_sectional_portfolio("region", 650000., bel_eff_threshold=.65, projects_root=root)
    assert blocked.result["solver_status"] == "infeasible"


@pytest.mark.parametrize("safety", [False, True])
def test_nonpositive_greedy_is_json_safe_and_empty_optimum_is_feasible(tmp_path, frozen, isolated, safety):
    root = tmp_path/"projects"
    df = external_frame().assign(sri_t=62. if safety else 95.)
    method = "TRT_MICRO_SURFACING"
    ingest(tmp_path, df, overrides={"cost_overrides": {method: 5000., HIR: 5000.}})
    result = solve_sectional_portfolio("region", 90000000, allowed_treatments=[method], projects_root=root).result
    assert result["solver_status"] == ("optimal" if safety else "no_positive_gain_empty")
    assert result["feasible"] and result["empty_plan"] != safety
    assert result["recomputed_spend_error"] == 0. and result["best_greedy_score"] <= 0
    if safety:
        assert result["safety_covered"] == len(df) and result["net_benefit_m2"] < 0
        hir = solve_sectional_portfolio("region", 90000000, allowed_treatments=[HIR], projects_root=root).result
        assert hir["safety_covered"] == 0 and hir["empty_plan"]
    else:
        assert result["minimum_feasible_budget_yuan"] > 0
        assert result["n_sections"] == result["spend_yuan"] == result["net_benefit_m2"] == 0.
    snapshot = (root/"region"/"plans"/result["plan_id"]/"snapshot.json").read_text()
    assert "NaN" not in snapshot
    saved = PlanSnapshot.model_validate_json(snapshot)
    for k in ("gain_vs_best_greedy_pct", "gain_at_greedy_spend_pct"):
        assert saved.metrics[k] is result[k] is None
    row = inspect_engineering_ledger("region", result["plan_id"], "06", sheet_name="预算对照",
                                    projects_root=root).result["rows"][0]
    assert row["同预算增益"] is row["等支出增益"] is None
    assert row["支出（元）"] == result["spend_yuan"]


@pytest.mark.parametrize("missing_solution", [True, False])
def test_unavailable_or_contradicted_solver_result_is_not_infeasibility(tmp_path, frozen, isolated, monkeypatch,
                                                                        missing_solution):
    from pavement_knowledge.decision_v3.tiered_queues import SafetyPreemptionQueue

    root = tmp_path/"projects"
    ingest(tmp_path, external_frame())
    monkeypatch.setattr(SafetyPreemptionQueue, "solve", lambda q: None if missing_solution else q.reserve)
    result = solve_sectional_portfolio("region", 650000, safety_policy="unconstrained_tradeoff", projects_root=root)
    assert result.result["solver_status"] == "solver_failed"
    assert result.result["minimum_feasible_budget_yuan"] < 650000
    assert ("No certified solution" if missing_solution else "positive-gain plan") in result.result["conflict"]
    assert not (root/"region"/"plans").exists()
