"""Project the H2 audit without exposing withheld scores. Forecast evidence is a separate join."""

from collections import Counter, defaultdict
import json
from math import isclose

import duckdb
import pandas as pd

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction_v2.decision_service import DecisionService
from pavement_knowledge.prediction_v2.service_v2 import ArtifactUnavailable

from .inventory import ACTIVE, records
from .s1 import authorize
from .tools import Rejected

ACTIONS = {"safety_recheck": "立即转现场核查安全现况", "rehab_review": "转修复或专项核查",
           "decline_review": "核衰减与跨年可比性", "repair_inspection": "复核局部维修及原工单",
           "rule_review": "区间端点或口径会审", "preventive_review": "预防候选待核",
           "timing_review": "核实时间触发条件"}
HELD = {"quality_blocked": "隔离复测", "other_pavement": "转水泥路面专业复核",
        "historical_variant": "历史变体，仅回查，不计入主网格"}


def read_rows(path):
    with path.open(encoding="utf-8") as stream:
        yield from map(json.loads, stream)


def scope_rows(directory, ctx):
    lookup = defaultdict(list)
    for task in json.loads((directory / "tasks.json").read_text()):
        for sid in task["members"]:
            lookup[task["route_id"], sid].append(task["task_id"])
    units, variants, repairs = [], [], []
    for row in read_rows(directory / "assessments.jsonl"):
        route, sid, status = row["route_id"], row["segment_id"], row["status"]
        authorize(ctx, "A4", "read_plan", route)
        unit = dict(route_id=route, segment_id=sid, status=status, direction=row["direction_code"],
                    lane=row["lane_code"], start_m=row["start_stake_m"], end_m=row["end_stake_m"],
                    length_m=row["segment_length_m"], source=row["source_record_id"], locator=row["source_locator"],
                    h1=row["h1_tasks"], h2=lookup[route, sid], actions=[], reference=None, project_id=None)
        if status not in ACTIVE:
            unit["follow_up"] = HELD.get(status, "查原表、映射及应评范围")
        else:
            n, detail = row["need"], row["detail"]
            ref = n["preventive_reference"]
            actions = [key for key in ACTIONS if key in n["actions"]]
            follow = [ACTIONS[k] for k in actions]
            if ref["status"] == "unknown":
                follow.append("补齐需求判别项")
            if status == "pci_fallback":
                follow.append("核分项委托与缺测范围")
            follow.append("核最新检测日期、分项覆盖和日常记录")
            unit.update(actions=actions, reference=ref["status"], missing=ref["missing"],
                        evidence_rows=dict(half_open=ref["half_open"], closed=ref["closed"]),
                        scores=n["observed"], follow_up="，".join(follow), decision_age=n["decision_age"],
                        design_age=n["design_age"], trend=(n["decline"] or {}).get("annual_drop", {}),
                        history_count=len(row["history"]), distress=[], detail_locator=detail["source_locator"])
            for d in detail["items"]:
                if d["is_patch_trace"] or d["measured_value"] <= 0:
                    continue
                item = dict(work_id=d["distress_record_id"], name=d["distress_name_cn"], severity=d["severity"],
                            measured=d["measured_value"], unit=d["unit"], locator=d["source_locator"])
                unit["distress"].append(item)
                repairs.append(dict(route_id=route, segment_id=sid, **item))
        (variants if status == "historical_variant" else units).append(unit)
    return units, variants, repairs


def target_review(rows, route, targets):
    """Direction-km proxy only. Do not infer official denominators or average lane scores."""
    valid = [r for r in rows if not r["hold"]]
    by_direction = defaultdict(list)
    for r in valid:
        lo, hi = r["start_stake_m"], r["end_stake_m"]
        if (r["route_id"] != route["route_id"] or r["direction_code"] not in ("UP", "DOWN")
                or not route["start_stake_m"] <= lo < hi <= route["end_stake_m"]
                or not isclose(hi-lo, r["segment_length_m"])):
            raise Rejected("direction_out_of_scope")
        by_direction[r["direction_code"]].append((lo, hi))
    for ranges in by_direction.values():
        ranges.sort()
        if any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
            raise Rejected("overlapping_direction_denominator")
    length = sum(r["segment_length_m"] for r in valid)
    base = 2 * (route["end_stake_m"]-route["start_stake_m"])
    values = {}
    for metric, grade in (("mqi", "raw_mqi_grade"), ("pqi", "pqi_comparison")):
        values[metric] = sum(r[metric]*r["segment_length_m"] for r in valid)/length if length else None
        excellent = sum(r["segment_length_m"] for r in valid if r[grade] == "优")
        values[metric+"_excellent_pct"] = 100*excellent/length if length else None
    exceptions = [r["inspection_id"] for r in valid if r["result"] == "below_good"]
    values["below_good"] = len(exceptions) if valid else None
    return dict(valid_m=length, register_m=base, unavailable_m=base-length, official_m=None,
                valid_rows=len(valid), held_rows=len(rows)-len(valid), exceptions=exceptions,
                official_status="known_exception" if exceptions else "unverified", values=values,
                gap={k: None if v is None else max(0, v-targets[k] if k == "below_good" else targets[k]-v)
                     for k, v in values.items()})


def forecast_source(root):
    service = DecisionService(root)
    try:
        return {k: sha256(service.artifact(k)) for k in ("planning_units", "planning_envelope")}
    except (ArtifactUnavailable, OSError):
        return None


def forecast(root, ctx, units, years, expected):
    if not expected:
        return dict(status="unavailable", scenarios=[], years=[], records=0)
    service = DecisionService(root)
    active = [u for u in units if u["status"] in ACTIVE]
    for rid in {u["route_id"] for u in active}:
        authorize(ctx, "A4", "read_plan", rid)
    if not active:
        return dict(status="no_active_units", scenarios=[], years=[], records=0)
    frame = pd.DataFrame([{k: u[k] for k in ("segment_id", "route_id", "status", "length_m")} for u in active])
    if frame.segment_id.duplicated().any() or set(frame.segment_id) & service.excluded:
        raise Rejected("unsafe_prediction_scope")
    path = service.artifact("planning_units")
    with duckdb.connect() as db:
        db.register("scope", frame)
        db.execute("""
            CREATE TEMP TABLE scoped AS
            SELECT p.segment_id, p.route_id, p.input_mode, s.status, s.length_m, p.target_year, p.horizon,
                   p.model, p.scenario, p.traffic_growth, p.pci_standard, p.prob_pci_lt90, p.pqi,
                   p.knowledge_kind, p.advisory_only, p.regime_tag,
                   p.cold_start_unit, p.age_extrapolation, p.traffic_extrapolation, p.traffic_missing
            FROM read_parquet(?) p JOIN scope s USING (route_id,segment_id)
            WHERE p.target_year IN (SELECT unnest(?))
        """, [str(path), list(years)])
        bad = db.execute("""
            SELECT count(*) FROM scoped WHERE NOT coalesce(
                status=input_mode AND knowledge_kind='model_prediction' AND advisory_only
                AND regime_tag='operational_forecast' AND target_year-horizon=?
                AND pci_standard BETWEEN 0 AND 100 AND prob_pci_lt90 BETWEEN 0 AND 1.0000000001
                AND ((status='pci_fallback' AND pqi IS NULL) OR (status='full_5' AND pqi BETWEEN 0 AND 100)),
                false)
        """, [ctx.fact_cutoff.year]).fetchone()[0]
        if bad:
            raise Rejected("unsafe_prediction_evidence")
        scenarios = records(db.execute("""
            SELECT route_id,target_year,model,scenario,traffic_growth,count(*) AS units,
                   count(DISTINCT segment_id) AS unique_units,count(pqi) AS full_5,
                   round(avg(pci_standard),5) AS pci_mean,round(avg(pqi),5) AS full_5_pqi_mean,
                   round(sum(length_m*prob_pci_lt90)/1000,6) AS warning_lane_km,
                   sum(cold_start_unit::int) AS cold_start, sum(age_extrapolation::int) AS age_extrapolation,
                   sum(traffic_extrapolation::int) AS traffic_extrapolation, sum(traffic_missing::int) AS traffic_missing
            FROM scoped GROUP BY ALL ORDER BY route_id,target_year,model,scenario
        """))
        counts = Counter(u["route_id"] for u in active)
        keys = {(r["target_year"], r["model"], r["scenario"], r["traffic_growth"]) for r in scenarios}
        if (len(scenarios) != len(keys)*len(counts)
                or any(r["units"] != counts[r["route_id"]] or r["units"] != r["unique_units"] for r in scenarios)):
            raise Rejected("incomplete_prediction_membership")
        # Audit against S1's network projection only when the entire release is within this grant.
        with service.connect() as source:
            full_scope = {r[0] for r in source.execute("SELECT route_id FROM routes").fetchall()}
        if set(ctx.allowed_routes) == full_scope:
            envelope = service.envelope(as_of_date=ctx.fact_cutoff)
            check_network(envelope, scenarios, years, ctx)
        by_sid = {u["segment_id"]: u for u in active}
        for sid, year, lo, hi in db.execute("""
            SELECT segment_id,target_year,round(min(prob_pci_lt90),6),round(max(prob_pci_lt90),6)
            FROM scoped GROUP BY ALL ORDER BY segment_id,target_year
        """).fetchall():
            by_sid[sid].setdefault("risk", {})[str(year)] = [lo, hi]
    return dict(status="ok" if scenarios else "outside_horizon", knowledge_kind="model_prediction",
                scenarios=scenarios, years=sorted({r["target_year"] for r in scenarios}),
                records=sum(r["units"] for r in scenarios))


def check_network(envelope, scenarios, years, ctx):
    temporal = envelope["temporal_context"]
    if (envelope["status"] != "ok" or envelope["knowledge_kind"] != "model_prediction"
            or envelope["scope"] != "network" or envelope["advisory_only"] is not True
            or temporal["knowledge_time_mode"] != ctx.time_mode or temporal["annual_cutoff_year"] != ctx.fact_cutoff.year
            or temporal["effective_as_of_date"] != ctx.fact_cutoff.isoformat()
            or envelope["data_quality"]["status"] != "not_flagged"):
        raise Rejected("unsafe_network_projection")
    def key(r):
        return r["target_year"], r["model"], r["scenario"], r["traffic_growth"]
    grouped = defaultdict(list)
    for r in scenarios:
        grouped[key(r)].append(r)
    for row in envelope["items"]:
        if row["target_year"] not in years:
            continue
        sub = grouped.pop(key(row), [])
        if (not sub or row["knowledge_kind"] != "model_prediction" or row["advisory_only"] is not True
                or row["regime_tag"] != ctx.time_mode or row["horizon"] != row["target_year"]-ctx.fact_cutoff.year
                or any(sum(r[k] for r in sub) != row[k] for k in ("units", "full_5"))
                or not isclose(sum(r["warning_lane_km"] for r in sub), row["warning_lane_km"], abs_tol=1e-5)):
            raise Rejected("network_prediction_mismatch")
    if grouped:
        raise Rejected("missing_network_projection")
