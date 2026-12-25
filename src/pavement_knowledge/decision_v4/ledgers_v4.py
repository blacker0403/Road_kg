"""Local review schedules from D2 commitments and the pinned standards."""
from collections import defaultdict
import json

import duckdb
import numpy as np
import pandas as pd

from pavement_knowledge.decision_v3 import load_catalog as quality_catalog
from pavement_knowledge.decision_v3.engineering_ledger_exporter import quality_items, verify_standards

from . import KEY, OUT, ROOT, UNIT, load_config
from .dynamic_sectional_milp import D2, DynamicMILP, Plan, kpi_rows, read_network
from .upstream_v4_adapter import PATHS

LEDGERS = ("01_design_section_schedule_v4.csv", "02_safety_preemption_ledger_v4.csv",
           "03_bridge_tunnel_special_ledger_v4.csv", "04_cement_audit_queue_v4.csv",
           "05_decision_theoretic_voi_workorder_v4.csv", "06_acceptance_quality_checklist_v4.csv")
TAGS = dict(advisory_only=True, is_reference_cost_only=True, not_administrative_approval=True,
            knowledge_kind="decision_analysis", not_causal_lift=True)


def reference_plans(cfg):
    return {1: f"1y_{cfg['ledger_gap_mode']}_{cfg['ledger_budget_yuan']}",
            cfg["planning_horizon"]: f"{cfg['planning_horizon']}y_allow_gap_bridging_{cfg['d2']['robust_budget_yuan']}"}


def _sections(cfg, options):
    frontier = pd.read_csv(D2/"dynamic_frontier.csv").set_index("plan_id")
    chosen = pd.read_parquet(D2/"selected_sections_d2.parquet")
    table = quality_catalog()["treatments"]
    for horizon, plan_id in reference_plans(cfg).items():
        model = DynamicMILP(options, horizon, cfg)
        frame = model.o
        by_key = {tuple(row): i for i, row in enumerate(frame[KEY].to_numpy())}
        alternatives = defaultdict(set)
        for (sid, method), i in by_key.items():
            if frame.at[i, "region"] in cfg["epistemic"]["eligible_regions"]:
                alternatives[sid].add(method)
        subset = chosen[chosen.plan_id == plan_id].sort_values(["year", "route_id", "direction", "lane", "start_m"])
        ref = frontier.loc[plan_id]
        cols, rows = [], []
        for number, r in enumerate(subset.itertuples(), 1):
            ids = json.loads(r.segment_ids)
            run = tuple(by_key[sid, r.treatment_id] for sid in ids)
            col = (r.year-cfg["d2"]["start_year"])*model.nr+model.run_index[run]
            cols.append(col)
            g = frame.iloc[list(run)]
            candidates = set.intersection(*(alternatives[sid] for sid in ids)) - {r.treatment_id}
            choices = []
            for method in sorted(candidates):
                other = tuple(by_key[sid, method] for sid in ids)
                if g.safety_recheck.any() and not frame.loc[list(other), "restores_skid"].all():
                    continue
                cost = frame.loc[list(other), "var_cost_yuan"].sum()+frame.at[other[0], "setup_yuan"]
                choices.append((other not in model.run_index, cost, method))
            short, price, backup = min(choices) if choices else (False, None, None)
            rows.append(dict(plan_id=plan_id, section_id=f"{plan_id}_{number:03d}", horizon_years=horizon,
                budget_yuan=ref.budget_yuan, year=r.year, route_id=r.route_id, direction=r.direction, lane=r.lane,
                start_m=r.start_m, end_m=r.end_m, length_m=r.length_m, area_m2=g.area_m2.sum(),
                primary_treatment_id=r.treatment_id, backup_l1_treatment_id=backup, backup_estimate_yuan=price,
                backup_status="split_review" if not backup else "length_review" if short else "same_section_l1",
                lane_coordination=model.coordinated, adjacent_lane_pairs=len(model.edges),
                min_length_m=r.min_length_m, length_exempt=r.length_exempt, n_connectors=r.n_connectors,
                var_cost_yuan=g.var_cost_yuan.sum(), setup_yuan=r.setup_yuan, total_cost_yuan=r.gross_spend_yuan,
                agency_pvc_yuan=model.metrics["agency_pvc"][col], carbon_t=model.metrics["carbon"][col]/1000,
                carbon_lo_t=model.metrics["carbon_lo"][col]/1000, ruc_pv_yuan=model.metrics["ruc"][col],
                gain_m2_year=r.gain_m2_year, quality_table=table[r.treatment_id]["quality_table"],
                l2_missing=json.dumps(sorted({k for keys in g.l2_missing for k in json.loads(keys)})),
                segment_ids=r.segment_ids))
        vector = model.check(model.vector(cols), json.loads(ref.annual_caps))
        if (len(rows) != ref.sections or ref.shared_tc_yuan != 0 or
                any(not np.isclose(total, ref[key], rtol=1e-10, atol=1e-5)
                    for key, total in model.totals(vector).items())):
            raise ValueError("Section ledger does not reconcile with the D2 plan")
        yield from rows


def _annual_kpi(cfg, grid, options):
    """Apply the D2 assessment function to the selected year-one columns, without solving again."""
    model = DynamicMILP(options, 1, cfg)
    source = pd.read_parquet(ROOT/PATHS, columns=[UNIT, "pqi"], filters=[
        ("model", "=", cfg["default_path"][0]), ("scenario", "=", cfg["default_path"][1]), ("horizon", "=", 1)])
    natural = source.set_index(UNIT).loc[grid.index, ["pqi"]].to_numpy()
    by_key = {tuple(row): i for i, row in enumerate(model.o[KEY].to_numpy())}
    sections = pd.read_parquet(D2/"selected_sections_d2.parquet")
    for ref in pd.read_csv(D2/"dynamic_frontier.csv").itertuples():
        if ref.horizon != 1 or ref.gap_mode != cfg["ledger_gap_mode"]:
            continue
        ids = {by_key[sid, r.treatment_id] for r in sections[sections.plan_id == ref.plan_id].itertuples()
               for sid in json.loads(r.segment_ids)}
        v = model.check(model.from_x([ids]), [ref.budget_yuan])
        if abs(model.metrics["spend"] @ v-ref.spend) > 1e-5:
            raise ValueError("Unreconciled annual KPI schedule")
        yield from kpi_rows(model, Plan(v, ref.mip_gap, ref.seconds, ref.status), grid, natural, ref.plan_id)


def _cement(cfg):
    audit = json.loads((OUT/"cement_audit.json").read_text())
    with duckdb.connect(str(ROOT/cfg["local"]["database"]), read_only=True) as db:
        data = db.execute("""
            SELECT i.source_record_id, i.inspection_id, i.evaluation_year, i.route_id, i.direction_code,
                   i.lane_code, i.start_stake_m, i.end_stake_m, i.pavement_type, i.pci_domain,
                   i.source_locator, i.transform_version,
                   to_json(list(DISTINCT m.segment_id ORDER BY m.segment_id)
                           FILTER (WHERE m.segment_id IS NOT NULL)) AS segment_ids
            FROM inspections i LEFT JOIN segment_inspection_mapping m USING(inspection_id)
            WHERE i.evaluation_year=? AND i.pavement_type='cement' AND i.source_table_type='cement_PCI'
            GROUP BY ALL ORDER BY i.direction_code, i.lane_code, i.start_stake_m, i.source_record_id
        """, [audit["year"]]).df()
    ids = {sid for raw in data.segment_ids.dropna() for sid in json.loads(raw)}
    if (len(data) != audit["pci_records"] or not data.source_record_id.is_unique or
            ids != set(audit["segment_ids"]) or audit["forecast_overlap"] or audit["asphalt_model_applied"]):
        raise ValueError("Cement audit changed")
    return data.assign(asphalt_model_applied=False, queue="cement_PCI", status="separate_review")


def _quality(cfg, schedule):
    anchors = {a["verbatim"].split()[1]: a for a in verify_standards(cfg)
               if a["source"] == (ROOT/cfg["local"]["standards"]["quality"]).name and a["verbatim"].startswith("表 ")}
    lines = (ROOT/cfg["local"]["standards"]["quality"]).read_text().splitlines()
    for table in ("5.2.2", "5.3.2", "5.4.2", "5.5.2"):
        anchor = anchors[table]
        sections = schedule.loc[schedule.quality_table == table, "section_id"].tolist()
        for item in quality_items(cfg, table):
            if lines[item["source_line"]-1] != item["verbatim"] or lines[anchor["line"]-1] != anchor["verbatim"]:
                raise ValueError("Quality anchor changed")
            yield dict(**item, anchor_line=anchor["line"], table_anchor=anchor["verbatim"],
                       source_sha256=anchor["sha256"], section_ids=json.dumps(sections),
                       review_scope="design_review" if sections else "reference_only")


def export_ledgers(target):
    cfg = load_config()
    _, grid, options = read_network(cfg)
    schedule = pd.DataFrame(_sections(cfg, options))
    safety = pd.read_csv(D2/"safety_preemption_queue.csv")
    safety = safety[safety.plan_id.isin(schedule.plan_id)].merge(
        grid[["route_id", "direction", "lane", "start_m", "end_m"]], left_on=UNIT, right_index=True, validate="m:1")
    special = pd.read_csv(D2/"structure_special_queue.csv").drop(columns=["pci_standard_t", "sri_t"])
    voi = pd.read_csv(D2/"evpi_evsi_packages.csv").assign(
        signal_kind="research_prior_or_scenario", horizon_years=cfg["planning_horizon"],
        budget_yuan=cfg["d2"]["robust_budget_yuan"])
    tables = [schedule, safety, special, _cement(cfg), voi, pd.DataFrame(_quality(cfg, schedule))]
    target.mkdir(parents=True, exist_ok=True)
    for name, df in zip(LEDGERS, tables, strict=True):
        df.assign(**TAGS).to_csv(target/name, index=False)
    counts = dict(zip(LEDGERS, map(len, tables), strict=True))
    return counts, pd.DataFrame(_annual_kpi(cfg, grid, options))
