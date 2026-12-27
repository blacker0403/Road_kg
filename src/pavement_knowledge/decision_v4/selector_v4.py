"""Read-only D3 policy view. The manifest is a local integrity boundary, not a release signature."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path

import pandas as pd

from . import OUT

RELEASE = OUT.parent
SCHEDULE = "ledgers/01_design_section_schedule_v4.csv"
LCCA = "d1/lcca_v4_options.parquet"
FORECAST = "data/prediction_v3_3/operational_5yr_multi_index_v3_3.parquet"
REQUIRED = {SCHEDULE, LCCA, "d1/provenance.json", "d2/dynamic_frontier.csv", "d2/selected_sections_d2.parquet",
            "d2/jtg5110_kpi_2026_2030.csv", "d2/robust_comparison.csv", "d2/evpi_evsi_summary.json"}


@dataclass(frozen=True)
class Snapshot:
    metrics: dict
    rows: list[dict]


def _verified(root):
    raw = (root/"manifest.json").read_bytes()
    doc = json.loads(raw)
    if (doc["decision_release_version"] != "v4" or doc["advisory_only"] is not True
            or doc["not_administrative_approval"] is not True or doc["is_reference_cost_only"] is not True
            or doc["normative_review_status"] != "pending_review" or not REQUIRED <= doc["outputs_sha256"].keys()):
        raise ValueError("Invalid decision v4 snapshot")
    files = {}
    for name, expected in doc["outputs_sha256"].items():
        path = (root/name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"Missing snapshot member: {name}")
        content = path.read_bytes()
        if sha256(content).hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch: {name}")
        if name in REQUIRED:
            files[name] = content
    return doc, sha256(raw).hexdigest(), files


def _review(units):
    return dict(l2_verified=all(u.l2_verified for u in units),
                l2_missing=sorted({k for u in units for k in json.loads(u.l2_missing)}),
                normative_review_status="pending_review")


def _has_forecast(unit, origin, horizon):
    pqi = json.loads(unit.baseline_curves).get("pqi", [])
    return (unit.as_of_year == origin and unit.input_mode == "full_5" and len(pqi) > horizon
            and all(type(v) in (int, float) and isfinite(v) for v in pqi[1:horizon+1]))


def _section_rows(doc, files, plan, sections, backup):
    d1 = json.loads(files["d1/provenance.json"])
    if (d1["default_path"] != ["appendix_c_modified_s_age", "baseline"]
            or d1["outputs_sha256"]["lcca_v4_options.parquet"] != doc["outputs_sha256"][LCCA]):
        raise ValueError("Unmatched D1 decision path")
    model, scenario = d1["default_path"]
    frame = pd.read_parquet(BytesIO(files[LCCA]),
        columns=["segment_id", "treatment_id", "route_id", "direction", "lane", "start_m", "end_m",
                 "var_cost_yuan", "l2_verified", "l2_missing", "input_mode", "as_of_year", "baseline_curves"],
        filters=[("model", "=", model), ("scenario", "=", scenario), ("retention_mode", "=", "nonlinear")])
    by_key = {(u.segment_id, u.treatment_id): u for u in frame.itertuples()}
    if len(by_key) != len(frame) or len(frame) != d1["primary_options"]:
        raise ValueError("Ambiguous D1 unit options")
    supported = (plan.horizon <= d1["planning_horizon"] and FORECAST in d1["inputs_sha256"]
                 and d1["inputs_sha256"][FORECAST] == doc["inputs_sha256"].get(FORECAST))
    rows, seen = [], set()
    for i, r in enumerate(sections.sort_values(["year", "route_id", "direction", "lane", "start_m"]).itertuples(), 1):
        ids = json.loads(r.segment_ids)
        units = [by_key[sid, r.treatment_id] for sid in ids]
        if (len(set(ids)) != r.n_units or len(ids) != r.n_units or seen.intersection(ids)
                or units[0].start_m != r.start_m or units[-1].end_m != r.end_m
                or any((u.route_id, u.direction, u.lane) != (r.route_id, r.direction, r.lane)
                       or u.start_m >= u.end_m for u in units)
                or any(a.end_m != b.start_m for a, b in zip(units, units[1:]))):
            raise ValueError("Inconsistent section membership")
        seen.update(ids)
        supported &= all(_has_forecast(u, doc["as_of_year"], plan.horizon) for u in units)
        scope = dict(route=r.route_id, section=doc["route_sections"][r.route_id], direction=r.direction,
                     lane=r.lane, year=r.year, method_id=r.treatment_id)
        # D2 charges mobilisation once at the start of the run.
        allocations = [dict(**scope, segment_id=u.segment_id, start_m=u.start_m, end_m=u.end_m,
                            allocated_yuan=u.var_cost_yuan + (r.setup_yuan if j == 0 else 0))
                       for j, u in enumerate(units)]
        if abs(sum(u["allocated_yuan"] for u in allocations) - r.gross_spend_yuan) > 1e-5:
            raise ValueError("Unreconciled section allocations")
        review = _review(units)
        options = [dict(year=r.year, method_id=r.treatment_id, cost_yuan=r.gross_spend_yuan, level="L2", **review)]
        if alt := backup.get(r.segment_ids):
            method = alt.backup_l1_treatment_id
            options.append(dict(year=r.year, method_id=method, cost_yuan=alt.backup_estimate_yuan,
                                level="L1", **_review([by_key[sid, method] for sid in ids])))
        rows.append(dict(**scope, section_index=i, start_m=r.start_m, end_m=r.end_m, segment_ids=ids,
                         unit_allocations=allocations, allocated_yuan=r.gross_spend_yuan,
                         pricing_level="L2", **review, options=options))
    if len(seen) != plan.n_units:
        raise ValueError("Unreconciled unit count")
    return rows, bool(supported)


def load_snapshot(horizon_years=5, budget_yuan=None, *, root=None):
    """Select only an exact D2 budget point. No reoptimization or interpolation."""
    if type(horizon_years) is not int or horizon_years not in (1, 5):
        raise ValueError("Invalid decision horizon")
    if budget_yuan is not None and (type(budget_yuan) not in (float, int) or not isfinite(budget_yuan) or budget_yuan <= 0):
        raise ValueError("Invalid planning budget")
    doc, digest, files = _verified(Path(root or RELEASE).resolve())
    frontier = pd.read_csv(BytesIO(files["d2/dynamic_frontier.csv"]))
    candidates = frontier[(frontier.horizon == horizon_years) & frontier.gap_mode.eq("allow_gap_bridging")]
    match = candidates[candidates.plan_id == doc["reference_plans"][str(horizon_years)]] if budget_yuan is None else (
        candidates[candidates.budget_yuan == budget_yuan])
    if len(match) != 1:
        points = "、".join(str(value).removesuffix(".0") for value in sorted(candidates.budget_yuan.unique()))
        raise ValueError(f"预算不在所选年限的决策快照内。{horizon_years} 年期支持的预算为 {points} 元。")
    plan = match.iloc[0]
    schedule = pd.read_csv(BytesIO(files[SCHEDULE]))
    backup = {r.segment_ids: r for r in schedule.itertuples()
              if r.plan_id == plan.plan_id and r.backup_status == "same_section_l1"}
    sections = pd.read_parquet(BytesIO(files["d2/selected_sections_d2.parquet"]),
                               filters=[("plan_id", "=", plan.plan_id)])
    rows, supported = _section_rows(doc, files, plan, sections, backup)
    if len(rows) != plan.sections or abs(sum(r["allocated_yuan"] for r in rows)-plan.spend) > 1e-5:
        raise ValueError("Unreconciled snapshot commitments")
    kpi = (pd.DataFrame(doc["annual_kpi"]) if horizon_years == 1 else
           pd.read_csv(BytesIO(files["d2/jtg5110_kpi_2026_2030.csv"])))
    full = kpi[(kpi.plan_id == plan.plan_id) & (kpi.scope == "full_network")]
    if len(full) != horizon_years or set(full.year) != set(range(doc["as_of_year"]+1, doc["as_of_year"]+1+horizon_years)):
        raise ValueError("Incomplete full-network KPI")
    states = set(full.excellent_pct_status) | set(full.mean_pqi_status)
    status = "fail" if "fail" in states else "pass" if states == {"pass"} else "undetermined"
    risk = pd.read_csv(BytesIO(files["d2/robust_comparison.csv"]))
    reference = risk.loc[risk.worst_regret_yuan.idxmin()]
    info = json.loads(files["d2/evpi_evsi_summary.json"])
    # Robustness and inspection value belong to the five-year reference, even on the annual view.
    metrics = dict(decision_version="v4", decision_release_version="v4", decision_snapshot_sha256=digest,
                   advisory_only=True, is_reference_cost_only=True, not_administrative_approval=True,
                   normative_review_status=doc["normative_review_status"], plan_level="L2", pricing_level="L2",
                   l2_verified=all(r["l2_verified"] for r in rows),
                   l2_missing=sorted({k for r in rows for k in r["l2_missing"]}),
                   forecast_backed=supported, decay_model="modified_s", effective_budget_yuan=float(plan.budget_yuan),
                   as_of_year=doc["as_of_year"], horizon_years=horizon_years, library_years=horizon_years,
                   metric="PQI", strategy="performance", budget_yuan=float(plan.budget_yuan),
                   total_cost_yuan=float(plan.spend), spend_yuan=float(plan.spend), scheduled_sections=len(rows),
                   mip_gap=float(plan.mip_gap), solver_status=plan.status, jtg5110_kpi_status=status,
                   robust_policy=reference.strategy, risk_reference_horizon_years=5,
                   risk_reference_budget_yuan=float(doc["risk_reference_budget_yuan"]), evpi_yuan=info["evpi_yuan"])
    return Snapshot(metrics, rows)


def policy_summary(horizon_years=5, budget_yuan=None, *, root=None):
    return load_snapshot(horizon_years, budget_yuan, root=root).metrics
