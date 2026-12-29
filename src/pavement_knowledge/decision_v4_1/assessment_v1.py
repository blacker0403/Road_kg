"""Explicit lane-length assessment. Omitted on every pre-v1 request and stored replay."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from hashlib import sha256
import json
from math import fsum, isfinite

GROUP = "可评沥青路面"
OPERATORS = {"ge": "≥", "gt": ">"}


@dataclass(frozen=True)
class Assessment:
    score_op: str
    rate_op: str
    cutoff: float
    rate: float
    version: str = "lane_length_v1"

    @classmethod
    def compile(cls, rule, cutoff, target):
        if rule not in ("gt_gt", "gt_ge", "ge_gt", "ge_ge") or cutoff not in (80, 90):
            raise ValueError("请核对研究路率的比较符、等级和分界。")
        if type(target) not in (int, float) or not 0 <= target <= 100:
            raise ValueError("需明确指定 0 至 100 的路率目标。")
        return cls(*rule.split("_"), float(cutoff), float(target))

    @property
    def label(self):
        return f"PQI {OPERATORS[self.score_op]} {self.cutoff:g}，路率 {OPERATORS[self.rate_op]} {self.rate:g}%"

    def good(self, score):
        return score > self.cutoff if self.score_op == "gt" else score >= self.cutoff

    def minimum(self, length, scale):
        """Compute the successor in physical length units, never adjust the score or use epsilon."""
        if length <= 0:
            return None
        ticks = round(length * scale)
        exact = Decimal(ticks) * Decimal(str(self.rate)) / 100
        exclusive = self.rate_op == "gt"
        whole = exact.to_integral_value(rounding=ROUND_FLOOR if exclusive else ROUND_CEILING)
        return (int(whole) + int(exclusive)) / scale


def length_scale(units):
    """The chainage source may use whole metres, decimetres, cm or mm."""
    scale = 1
    for u in units:
        x = u.length_m
        if not isfinite(x) or x <= 0:
            raise ValueError("考核里程必须是正数。")
        while abs(x * scale - round(x * scale)) > 1e-7 * scale:
            if scale == 1000:
                raise ValueError("桩号精度细于毫米，请核对里程计量单位。")
            scale *= 10
    return scale


def category(u):
    if u.quarantined:
        return "quality"
    if u.pavement_type == "cement":
        return "cement"
    if u.pavement_type != "asphalt" or u.highway_grade == "unknown":
        return "unclassified"
    if u.input_mode == "pci_fallback":
        return "partial"
    return "evaluated"


def binding(cfg, rule, cutoff, target, mean):
    definition = Assessment.compile(rule, cutoff, target)
    cfg["assessment"] = definition
    cfg["kpi_targets"][GROUP] = dict(grades=[], cutoff=cutoff, PQI=target, PQI_mean=mean,
                                     rate_label="优等路率" if cutoff == 90 else "优良路率")


def rate_floors(definition, scale, measured):
    d = sum(round(length * scale) for length, _ in measured)
    g = sum(round(length * scale) for length, score in measured if definition.good(score))
    minimum = definition.minimum(d / scale, scale)
    return dict(required_m=minimum, baseline_good_m=g / scale,
                score_operator=OPERATORS[definition.score_op], rate_operator=OPERATORS[definition.rate_op],
                need=0. if minimum is None else (round(minimum*scale)-g)*100/scale)


def _interval(status, bill, lower):
    if status not in ("minimum_verified", "feasible_bound"):
        return None
    return [bill if status == "minimum_verified" else lower, bill]


def funding_breakdown(main, control, baseline_passes, *, same, single):
    """Use only certified minima or explicit bounds. Keep unassessed work off the score ledger."""
    original, relaxed = (_interval(*trial) for trial in (main, control))
    gap, limits = None, None
    if original and relaxed and None not in original + relaxed:
        lower = max(0., round(original[0] - relaxed[1], 2))
        upper = round(original[1] - relaxed[0], 2)
        if upper < lower:
            raise ValueError("基准和目标试算的优先条件或费用范围不一致。")
        limits = [lower, upper]
        gap = lower if lower == upper else None
    return dict(indicator_only_yuan=0. if baseline_passes and single else None,
                base_yuan=relaxed[0] if relaxed and relaxed[0] == relaxed[1] else None,
                base_bounds_yuan=relaxed, engineering_bounds_yuan=original,
                increment_yuan=gap, increment_bounds_yuan=limits,
                identical_assignment=same, reference_only=True)


def attach_receipt(units, rows, post_scores, cfg, req, panel, funding, *, length_exceptions=()):
    """Fixed support, conservative full-inventory bounds and auditable receipt, without raw data copies."""
    definition, scale = cfg["assessment"], cfg["length_scale"]
    categories = [category(u) for u in units]
    for i, k in enumerate(categories):
        if k == "evaluated" and rows[i]["yearly"][0]["natural_pqi"] is None:
            categories[i] = "partial"
    lengths = [round(u.length_m * scale) for u in units]
    coverage = {name + "_m": sum(n for n, k in zip(lengths, categories) if k == name)/scale
                for name in ("evaluated", "quality", "cement", "unclassified", "partial")}
    total = sum(lengths)
    d = round(coverage["evaluated_m"]*scale)
    unknown = total - d
    target = definition.minimum(d/scale, scale)
    target_all = definition.minimum(total/scale, scale)
    years = []
    for t, y in enumerate(panel):
        good = baseline = certain = impossible = 0
        route = defaultdict(lambda: [0, 0, 0, 0])
        for u, schedule, k, n, score in zip(units, rows, categories, lengths, post_scores[t], strict=True):
            item = schedule["yearly"][t]
            segment = route[(u.route_id, u.management_unit)]
            segment[0] += n
            if k == "evaluated":
                if score is None or item["natural_pqi"] is None:
                    raise ValueError("可评车道的年内预测断档，无法核验同口径达标。")
                g = n if definition.good(score) else 0
                good += g
                baseline += n if definition.good(item["natural_pqi"]) else 0
                item["assessment_good_m"] = g / scale
                item["pqi_scenario_gain"] = round(score - item["natural_pqi"], 9)
                segment[1] += n
                segment[2] += g
            else:
                item["assessment_good_m"] = None
                if k == "partial" and (limits := item.get("post_pqi_bounds")):
                    lo, hi = limits
                    if lo is not None and hi is not None:
                        certain += n if definition.good(lo) else 0
                        impossible += n if not definition.good(hi) else 0
            segment[3] += item["spend_yuan"]
        if round(y["evaluated_m"] * scale) != d:
            raise ValueError("可评车道里程在规划期发生变化，请先复核分母。")
        lo, hi = good + certain, good + unknown - impossible
        year = dict(year=y["year"], evaluated_m=d/scale, unknown_m=unknown/scale,
                    natural_good_m=baseline/scale, good_m=good/scale, required_m=target,
                    natural_rate_pct=100*baseline/d if d else None, rate_pct=100*good/d if d else None,
                    natural_gross_lo_pct=100*baseline/total, natural_gross_hi_pct=100*(baseline+unknown)/total,
                    gross_lo_pct=100*good/total, gross_hi_pct=100*(good+unknown)/total,
                    identified_lo_pct=100*lo/total, identified_hi_pct=100*hi/total,
                    unknown_required_good_m=max(0, round(target_all*scale)-good)/scale,
                    met=good >= round(target*scale) if d else None,
                    routes=[dict(route_id=rid, management_unit=manager, total_m=l/scale, evaluated_m=e/scale,
                                 good_m=g/scale, spend_yuan=round(b, 2))
                            for (rid, manager), (l, e, g, b) in sorted(route.items())])
        if req.target_mean_pqi is None:
            if year["met"] != y["evaluated_target_met"]:
                raise ValueError("路率独立复算与排程结果不一致。")
            y["kpi_status"] = ("pass" if lo >= round(target_all*scale) else "fail"
                               if hi < round(target_all*scale) else "undetermined")
        years.append(year)
    receipt = dict(**asdict(definition), rule=definition.score_op+"_"+definition.rate_op,
                   label=definition.label, as_of_year=req.as_of_year, length_scale=scale, coverage=coverage,
                   years=years, funding=funding.pop("_cost_comparison"),
                   pending_pretreatment=sum(1 for u, r in zip(units, rows)
                                            if r["scheduled_year"] and u.requires_pretreatment is not False),
                   reference_only=True, knowledge_kind="decision_analysis")
    from .corridors_v1 import annotate
    receipt["sections"] = annotate(units, rows, [[y["natural_pqi"] for y in row["yearly"]] for row in rows])
    if length_exceptions:
        receipt["length_exceptions"] = length_exceptions
    receipt["unpriced_methods"] = cfg["unpriced_methods"]
    receipt["search"] = dict(cfg.get("_search",{}))
    receipt["renewal_actions"] = sum(max(0,len(r.get("interventions",()))-1) for r in rows)
    receipt["locked_through"] = req.as_of_year + cfg["_locked"].count if cfg.get("_locked") else None
    receipt["methods"] = cfg["method_evidence"]
    setup = round(fsum(r["setup_yuan"] for r in rows),2)
    receipt["cost_components"] = dict(setup_yuan=setup,
        area_yuan=round(fsum(r["total_spend_yuan"] for r in rows)-setup,2), pretreatment_yuan=None)
    if getattr(req, "forecast_evidence", None):
        receipt["forecast"] = review_paths(rows, req, definition.good, lengths=[v/scale for v in lengths])
    receipt["digest"] = sha256(json.dumps(receipt, ensure_ascii=False, allow_nan=False, sort_keys=True,
                                          separators=(",", ":")).encode()).hexdigest()
    funding["assessment"] = receipt


def review_paths(rows, req, good, *, lengths=None):
    """Compare natural first knots on the committed scope. Never use the rounded display score."""
    evidence = dict(req.forecast_evidence)
    lengths = lengths if lengths is not None else [r["length_m"] for r in rows]
    comparisons = []
    for row, length in zip(rows, lengths, strict=True):
        first = row["yearly"][0]
        other = (req.forecast_comparison or {}).get(row["segment_id"])
        if other is None or first["assessment_good_m"] is None:
            continue
        point, risk = other
        primary = first["natural_pqi"]
        flag, alt = good(primary), good(point)
        row["first_year_review"] = dict(short_pqi=point, pqi_prob_le90_raw=risk,
                                        crossing_disagreement=flag != alt, knowledge_kind="model_prediction")
        comparisons.append((length, flag, alt, abs(primary-point)))
    matched = fsum(x[0] for x in comparisons)
    return dict(evidence, matched_m=matched,
                primary_good_m=fsum(d for d,g,_,_ in comparisons if g),
                short_good_m=fsum(d for d,_,g,_ in comparisons if g),
                disagreement_m=fsum(d for d,g,h,_ in comparisons if g != h),
                mean_abs_gap=fsum(d*gap for d,_,_,gap in comparisons)/matched if matched else None)


def evidence_bytes(summary, schedule_sha256):
    """Bind exact assessment, commission, project versions and the persisted schedule."""
    receipt = summary["template_metadata"]["assessment"]
    payload = dict(version="planning_evidence_v1", receipt=receipt, schedule_sha256=schedule_sha256,
                   **{k:summary.get(k) for k in ("project_id","data_version","parameter_version",
                       "decision_version","forecast_model","preview_scope","origin","horizon_years","funding_basis",
                       "funding_status","funding_lower_bound_yuan","minimum_required_yuan","funding_gap_yuan",
                       "total_budget_yuan","annual_caps_yuan","include_ancillary_cost","spend_yuan","assessment_rule",
                       "target_good_rate","target_pqi","rate_cutoff","revision_mode","parent_library_id")})
    return json.dumps(payload,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(",",":")).encode()


def save_evidence(path,summary):
    from hashlib import file_digest
    with (path/"units.parquet").open("rb") as stream:
        body = evidence_bytes(summary,file_digest(stream,"sha256").hexdigest())
    key = sha256(body).hexdigest()
    target = path / ("evidence-"+key+".json")
    with target.open("xb") as handle:
        handle.write(body)
    target.chmod(0o400)
    summary["planning_evidence_sha256"] = key


def verify_evidence(folder,stream,summary):
    from hashlib import file_digest
    import os
    import re
    import stat
    key = summary.get("planning_evidence_sha256")
    if not isinstance(key,str) or not re.fullmatch("[0-9a-f]{64}",key):
        raise ValueError("项目库核验文件摘要无效。")
    expected = evidence_bytes(summary,file_digest(stream,"sha256").hexdigest())
    stream.seek(0)
    fd = os.open("evidence-"+key+".json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder)
    with os.fdopen(fd,"rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size!=len(expected)
                or file.read()!=expected or sha256(expected).hexdigest()!=key):
            raise ValueError("项目库明细、口径或版本摘要不一致，无法核验。")


def route_watch(receipt):
    """Diagnose weak or unmeasured sections of a network plan without adding a constraint."""
    if not receipt or not receipt.get("years") or len(receipt["years"][0].get("routes", ())) < 2:
        return []
    goal = Assessment.compile(receipt["rule"], receipt["cutoff"], receipt["rate"])
    scale = receipt["length_scale"]
    flagged = []
    for year in receipt["years"]:
        for segment in year["routes"]:
            length, measured, good = (round(segment[k]*scale) for k in ("total_m","evaluated_m","good_m"))
            if measured and good >= round(goal.minimum(measured/scale,scale)*scale):
                continue
            upper = length-measured+good
            flagged.append(dict(route_id=segment["route_id"], management_unit=segment["management_unit"],
                year=year["year"], evaluated_m=measured/scale, unknown_m=(length-measured)/scale,
                rate_pct=100*good/measured if measured else None, gross_lo_pct=100*good/length,
                gross_hi_pct=100*upper/length, upper_can_reach=upper >= round(goal.minimum(length/scale,scale)*scale),
                diagnostic_only=True))
    return flagged

