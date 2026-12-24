"""Typed public fields shared by the regional adapter and the wire allowlist."""
from math import isfinite
import re


def number(value):
    return value is None or type(value) in (float, int) and isfinite(value)


def numbers(names):
    return dict.fromkeys(names.split(), number)


def label(pattern):
    return lambda v: v is None or isinstance(v, str) and re.fullmatch(pattern, v) is not None


YEAR = numbers("year cap_yuan spend_yuan pv_yuan carbon_t sections funded_units new_demands "
               "reserve pending open_reserve open_pending")
# V5 constructs group from a grade, optional road class, direction and lane. The latter
# two are free text in imports. Only engineering labels may leave the workstation.
GROUP = label(r"(?:高速公路|[一二三四]级公路|技术等级待核|分组待核)"
              r"(?: · (?:普通[国省]道|农村公路|[上下]行|方向待核|[东西南北]向|行车道|超车道|"
              r"应急车道|第?[0-9一二三四五六七八]{1,2}车道|[A-Z]?[0-9]{1,2})){0,3}")
ASSESSMENT = numbers("year cutoff target_percent percent target_mean mean gap_pp mean_gap "
                     "baseline_percent baseline_mean evaluated_m total_m coverage_percent") | dict(
    group=GROUP, metric=label("PQI|MQI"))
PENDING = numbers("安全专项复核 修复养护复核 预防养护 指标待核 养护调查")
COMPARISON = numbers("paired_units shortfall_units estimated_funded preparation_review technical_pairs single_units")
TOTALS = numbers("pv_yuan carbon_t improvement net_benefit_yuan")
ROW = numbers("basis_year setup_yuan pv_yuan carbon_t improvement unit_price life_years before after") | dict(
    estimate_level=label("网级估算|原表计量"))
SNAPSHOT = dict(origin=number, route_id=label(r"[A-Za-z]{1,6}[0-9]{1,8}(?:-[A-Za-z0-9]{1,6})?"),
                data_version=label("[a-f0-9]{32}"), parameter_version=label("[a-f0-9]{64}"))
PUBLIC = SNAPSHOT | TOTALS | dict(decay_model=label("markov|modified_s|exponential|piecewise"),
                                  years=(YEAR,), yearly_assessments=(ASSESSMENT,),
                                  comparison_summary=COMPARISON | dict(pending_categories=PENDING))


def fields(row, schema):
    return {k: row[k] for k, valid in schema.items() if k in row and valid(row[k])}


def summary(data):
    selected = next((a for a in data.get("alternatives", []) if a.get("available")
                     and a["strategy"] == data.get("strategy")), {})
    totals = fields(selected, TOTALS)
    if "score_km_year" in selected:
        totals["improvement"] = selected["score_km_year"]
    totals.update(fields(data, TOTALS))
    comparison = data.get("comparison") or {}
    assessments = []
    for row in data.get("assessments") or []:
        item = fields(row | {"metric": data.get("metric")}, ASSESSMENT)
        if not item.get("group"):
            item["group"] = "分组待核"
        assessments.append(item)
    return fields(data, SNAPSHOT) | fields(totals, TOTALS) | dict(
        years=[fields(y, YEAR) for y in data.get("years") or []],
        yearly_assessments=assessments,
        comparison_summary=fields(comparison, COMPARISON) | dict(
            pending_categories=fields(comparison.get("pending_categories", {}), PENDING)))
