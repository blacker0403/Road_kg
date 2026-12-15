"""H2 research comparisons on observations only. No output is an engineering approval."""

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import yaml

from .s1 import OBSERVED
from .tools import Rejected

REFERENCE = Path("configs/agent/h2_reference.yaml")
REVIEW = "pending_engineering_review"


def reference(root):
    p = yaml.safe_load((root / REFERENCE).read_text())
    if p["status"] != REVIEW or p["scope"] != "expressway_asphalt" or not p["rows"]:
        raise Rejected("invalid_reference_scope")
    return p


def freshness(year, inspected, as_of, months):
    """Classify the entire possible observation window against a calendar-month cutoff."""
    if inspected is not None:
        start = end = date.fromisoformat(inspected)
        if start.year != year or start > as_of:
            raise Rejected("inspection_time_conflict")
    else:
        start, end = date(year, 1, 1), date(year, 12, 31)
        if start > as_of:
            raise Rejected("future_measurement")
    y, m = divmod(as_of.year * 12 + as_of.month - 1 - months, 12)
    cutoff = date(y, m + 1, min(as_of.day, monthrange(y, m + 1)[1]))
    if end < cutoff:
        return "expired"
    return "within_window" if cutoff <= start and end <= as_of else "date_needed"


def grade(metric, value):
    """5210 table 4.0.2, including expressway PCI note. Asphalt only."""
    if value is None:
        return None
    if type(value) not in (int, float) or not 0 <= value <= 100:
        raise Rejected("invalid_observation")
    if value >= (92 if metric == "pci_standard" else 90):
        return "优"
    return "良" if value >= 80 else "中" if value >= 70 else "次" if value >= 60 else "差"


def _compare(row, obs, closed):
    missing = []
    for k, bounds in row.items():
        if k == "skid_lt":
            continue
        v = obs[k]
        if v is None:
            missing.append(k)
        elif v < bounds[0] or (len(bounds) == 2 and (v > bounds[1] if closed else v >= bounds[1])):
            return "no", []
    if "skid_lt" in row:
        passed = {obs[k] < row["skid_lt"] for k in ("sri", "pwi") if obs[k] is not None}
        if passed == {False}:
            return "no", []
        if len(passed) > 1:
            return "conflict", ["skid_basis", *missing]
        if not passed:
            missing.append("sri_or_pwi")
    return ("unknown" if missing else "yes"), missing


def demand_reference(obs, policy):
    """Compare both upper-end conventions. A missing field in a disproved row is irrelevant."""
    skid = [k for k in ("sri", "pwi") if obs[k] is not None]
    scenarios = []
    gaps = set()
    for closed in (False, True):
        results = [_compare(row, obs, closed) for row in policy["rows"]]
        states = [s for s, _ in results]
        status = next(s for s in ("yes", "conflict", "unknown", "no") if s in states)
        if status != "yes":
            gaps.update(k for _, missed in results for k in missed)
        scenarios.append(dict(status=status, rows=states))
    left, right = scenarios
    status = left["status"] if left["status"] == right["status"] else "endpoint_review"
    return dict(status=status, half_open=left["rows"], closed=right["rows"],
                skid_sources=skid, missing=sorted(gaps), endpoint_changes_rows=left != right)


def decline(history, current):
    """Two annual differences require three consecutive, exactly co-located observations."""
    years = list(range(current["evaluation_year"] - 2, current["evaluation_year"] + 1))
    series = [history.get(y) for y in years[:-1]] + [current]
    rates, flags = {}, []
    for metric, limit in (("pci_standard", 4), ("rqi", 2)):
        v = [r.get(metric) if r else None for r in series]
        if None in v:
            continue
        drop = (Decimal(str(v[0])) - Decimal(str(v[-1]))) / 2
        rates[metric] = float(drop)
        if drop > limit:
            flags.append(metric)
    return dict(years=years, sources=[r["source_record_id"] if r else None for r in series],
                annual_drop=rates, above_reference=flags, comparability="unverified")


def time_reference(event, as_of, cutoff, policy):
    """A road opening year, patch or annotation is not a dated, verified restart of operation."""
    if (not event or event.get("type") not in {"construction", "reconstruction", "major_or_medium_repair"}
            or event.get("verified_latest") is not True or not event.get("source_record_id")
            or not event.get("operating_from") or not event.get("available_on")):
        return {"status": "verified_event_needed"}
    start, available = map(date.fromisoformat, (event["operating_from"], event["available_on"]))
    if start > cutoff or available > cutoff or cutoff > as_of:
        return {"status": "outside_cutoff"}

    def anniversary(n):
        y = start.year + n
        return start.replace(year=y, day=min(start.day, monthrange(y, start.month)[1]))

    windows = [k for k, (lo, hi) in policy["time_windows"].items() if anniversary(lo) <= as_of <= anniversary(hi)]
    return dict(status="timing_only", source=event["source_record_id"], windows=windows)


def assess(unit, detail, history, policy, as_of):
    """Missing local thresholds and field evidence are never inferred from a passing score."""
    obs = {k: unit[k] for k in OBSERVED}
    grades = {k: grade(k, v) for k, v in obs.items()}
    ref = demand_reference(obs, policy)
    low = [k for k, g in grades.items() if g in ("中", "次", "差")]
    design = as_of >= date.fromisoformat(policy["design_from"])
    trend = decline(history, unit) if design else None
    positive = [d for d in detail["items"] if not d["is_patch_trace"] and d["measured_value"] > 0]
    signals = {d["distress_code"] for d in positive}
    if obs["rdi"] is not None and obs["rdi"] < 90:
        signals.add("rut")
    if any(obs[k] is not None and obs[k] < 75 for k in ("sri", "pwi")):
        signals.add("skid")
    if grades["pbi"] in ("中", "次", "差") or (obs["rqi"] is not None and obs["rqi"] < 90):
        signals.add("ride")
    actions = ["routine", "evidence"]
    if positive:
        actions.append("repair_inspection")
    if "ASPHALT_POTHOLE" in signals or "skid" in signals:
        actions.append("safety_recheck")
    if low or any(d["severity"] == "heavy" for d in positive):
        actions.append("rehab_review")
    if trend and trend["above_reference"]:
        actions.append("decline_review")
    timing = time_reference(unit.get("verified_event"), as_of, date(unit["evaluation_year"], 12, 31), policy)
    if timing.get("windows"):
        actions.append("timing_review")
    if ref["status"] == "yes":
        actions.append("preventive_review")
    if ref["status"] in ("conflict", "endpoint_review"):
        actions.append("rule_review")
    dates = (unit["evaluation_year"], unit["inspection_date"], as_of)
    return dict(knowledge_kind="observed_comparison", observed=obs, grades=grades,
                decision_age=freshness(*dates, 12), design_age=freshness(*dates, 6),
                preventive_reference=ref, low_components=low, decline=trend,
                time_trigger=timing,
                missing_history_years=sorted(set(range(unit["evaluation_year"]-5, unit["evaluation_year"])) - history.keys()),
                local_thresholds="not_supplied",
                design_note="5410_92_review" if design else "not_effective",
                diagnosis_keys=sorted(signals), actions=actions, released=False)


def calendar(routes, year):
    """Level I scenario, natural periods only. No assignment, deadline or completion is inferred."""
    for r in routes:
        def window(kind, start, end, basis, coverage):
            return dict(route_id=r["route_id"], owner=r["management_unit"], task=kind,
                        window_start=start.isoformat(), window_end=end.isoformat(), scope=coverage,
                        basis=basis, status="Ⅰ级假设待确认，执行记录待查")
        day = date(year, 1, 1)
        last = date(year, 12, 31)
        while day <= last:
            yield window("日间巡查", day, day, "5110 4.3", "双向全程，异常和安全隐患")
            day += timedelta(days=1)
        for m in range(1, 13):
            start = date(year, m, 1)
            end = date(year, m, monthrange(year, m)[1])
            yield window("夜间巡查", start, end, "5110 4.3", "双向全程，夜间视认与照明")
            yield window("经常检查", start, end, "5110 4.4", "抵近核查病害类型、范围及变化")
            yield window("编制月度维修计划", start, end, "5142 5.4", "结合巡查、调查和已处治清单")
            if m in (3, 6, 9, 12):
                yield window("季度损坏调查", date(year, m-2, 1), end, "5142 4.1.2、4.3", "沥青行车道损坏调查与评价")
        yield window("路面定期检查", date(year, 1, 1), last, "5110 4.5", "核查年度检测与评定单元")
        yield window("抗滑检测周期核查", date(year, 1, 1), last, "5110 4.5.2、4.5.4",
                     "核对选用指标和上次检测。横向力系数如按规定降频，仍至少每两年一次")
        yield window("异常事件响应", date(year, 1, 1), last, "5110 4.3～4.5、广东办法第二十条",
                     "按事件触发，灾害天气或汛期加密。涉及安全立即转责任人并跟踪复查")
