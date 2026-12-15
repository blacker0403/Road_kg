"""Offline screening of reviewed rule predicates. A trigger means a potential obstacle."""
from decimal import Decimal
import operator
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pavement_knowledge.knowledge_v3.rule_registry_v3 import load_registry_v3
from pavement_knowledge.reasoning.rule_engine import _read_input
from . import META, ROOT

VERDICTS = ("rule_conflict", "certain_trigger", "insufficient_data", "boundary_uncertain", "certain_pass")
OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
       "=": operator.eq, "in": lambda value, choices: value in choices}
Score = float | None


class ForecastBand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    point: Score = None
    raw_p10: Score = None
    raw_p90: Score = None
    conformal_lo: Score = None
    conformal_hi: Score = None


class ModelPredictions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pci_standard: ForecastBand | None = None
    rqi: ForecastBand | None = None
    rdi: ForecastBand | None = None
    pbi: ForecastBand | None = None
    sri: ForecastBand | None = None
    pqi: ForecastBand | None = None
    pqi_risk_status: Literal["available", "unavailable_pci_only", "not_estimated"] = "not_estimated"


class TypedRuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_facts: dict = Field(default_factory=dict)
    model_predictions: ModelPredictions = Field(default_factory=ModelPredictions)
    structural_maintenance_context: dict = Field(default_factory=dict)
    missing_unknown_fields: list[str] = Field(default_factory=list)


def load_rules(root=ROOT):
    registry = load_registry_v3(root)
    if not all(r["active"] and r["approved"] and r["compiled"] and r["review_status"] == "active"
               and not r.get("synthetic") for r in registry["rules"]):
        raise ValueError("Inactive or unreviewed rule in active registry")
    return registry


def _combine(states, logic):
    decisive = "false" if logic == "all" else "true"
    for status in ("conflict", decisive, "unknown", "boundary"):
        if status in states:
            return status
    return "true" if logic == "all" else "false"


LENGTH_MM = {"mm": 1, "cm": 10, "m": 1000}


def _readings(raw, unit):
    if isinstance(raw, dict):
        unit = raw.get("unit", unit)
        raw = raw.get("values", raw.get("value"))
    for item in raw if isinstance(raw, list) else [raw]:
        if isinstance(item, dict):
            yield item.get("value"), item.get("unit", unit)
        else:
            yield item, unit


def _value(data, field, registry):
    key = "pci_standard" if field == "pci" else field
    spec = registry["fields"].get(field, {}) | registry["qualification"]["fields"].get(field, {})
    names = {field, key, spec.get("input_alias")} - {None}
    if names.intersection(data.missing_unknown_fields):
        return "unknown"
    if key in ModelPredictions.model_fields and key != "pqi_risk_status":
        band = getattr(data.model_predictions, key)
        if data.model_predictions.pqi_risk_status == "unavailable_pci_only" and key != "pci_standard":
            return "unknown"
        if band is not None:
            lo, hi = band.conformal_lo, band.conformal_hi
            if lo is None or hi is None:
                return "unknown"
            if not 0 <= lo <= hi <= 100 or (band.point is not None and not lo <= band.point <= hi):
                return "conflict"
            return lo, hi
    values = []
    invalid = False
    canonical = spec.get("unit")
    for layer in (data.observed_facts, data.structural_maintenance_context):
        for name in names:
            for v, unit in _readings(layer.get(name), canonical):
                if v is None:
                    continue
                if (type(v) in (int, float) and isinstance(unit, str) and unit in LENGTH_MM
                        and canonical in LENGTH_MM and unit != canonical):
                    v = float(Decimal(str(v))*LENGTH_MM[unit]/LENGTH_MM[canonical])
                    unit = canonical
                reading = {"value": v, "unit": unit}
                check, normalized = _read_input({field: reading}, field, spec, canonical)
                if check["reason"]:
                    invalid = True
                else:
                    values.append(normalized)
    if len(values) > 1 and any(v != values[0] for v in values):
        return "conflict"
    if invalid or not values:
        return "unknown"
    return values[0], values[0]


CHECKS = {
    "pci": "复测标准 PCI，逐项核对裂缝、坑槽及修补痕迹",
    "rdi": "复测 RDI 和最大车辙深度（mm）", "rqi": "复测 RQI 与平整度",
    "sri": "复测 SRI，核查抗滑性能", "rut_depth_mm": "实测最大车辙深度（mm）",
    "untreated_severe_crack_or_pothole": "核查严重裂缝、坑槽及预处理记录",
    "untreated_heavy_deformation": "复核未处治的重度变形", "base_intact": "检查基层完整性",
    "structural_strength_adequate": "复核结构承载能力及弯沉检测记录",
    "aggregate_type": "核查集料岩性和材料记录", "maintenance_stage": "核对养护阶段、既往工单与施工日期",
    "treatment_thickness_cm": "核对拟处治厚度（cm）与设计图", "pothole_maximum_depth_cm": "量测坑槽最大深度（cm）",
    "proposed_overlay_thickness_cm": "核对拟加铺厚度（cm）", "original_asphalt_paving_thickness_cm": "钻芯核实原沥青铺装厚度（cm）",
    "ambient_temperature_c": "实测作业气温（℃）", "surface_dry": "检查作业面是否干燥",
    "rut_filled_before_sealing": "核对封层前车辙填补记录", "bridge_load_check_passed": "核验桥梁荷载验算结果",
    "dedicated_hot_patch_equipment": "核查专用热修补设备", "structure_category": "核实桥面及结构类型",
    "distress_within_recycling_depth": "核查病害是否位于再生深度内",
    "original_asphalt_thickness_mm": "钻芯核实原沥青层厚度（mm）", "recycling_depth_mm": "核对再生深度（mm）",
    "aged_asphalt_content_pct": "检测旧沥青含量（%）", "aged_asphalt_penetration_01mm": "检测旧沥青针入度（0.1 mm）",
    "elevation_constrained": "复核标高限制", "layer_count": "核实铺装层数",
    "structural_design_verified": "复核结构设计验算资料",
}
FALLBACK_CHECK = "仅有 PCI，补测同一车道区间的 RQI、RDI、PBI、SRI 后再评估 PQI"


def evaluate_rule(rule, data, registry):
    checks = []

    def test(c):
        field, op = c["field"], c["operator"]
        value, ref = _value(data, field, registry), c.get("value")
        if source := c.get("value_from"):
            other = _value(data, source["field"], registry)
            checks.append(dict(field=source["field"], role="reference",
                               state=other if isinstance(other, str) else "known",
                               bounds=other if isinstance(other, tuple) else None))
            if isinstance(other, str):
                checks.append(dict(field=field, operator=op, state=value if isinstance(value, str) else "known",
                                   bounds=value if isinstance(value, tuple) else None))
                return "conflict" if "conflict" in (value, other) else "unknown"
            ref = other[0]+source.get("offset", 0)
        if isinstance(value, str):
            state = value
        else:
            a, b = (OPS[op](v, ref) for v in value)
            state = "boundary" if a != b else "true" if a else "false"
        checks.append(dict(field=field, operator=op, threshold=ref, state=state,
                           bounds=value if isinstance(value, tuple) else None))
        return state

    scope = rule["applicable_scope"]
    if isinstance(scope, str):
        scope = {k:[v] for k,v in (part.split("=", 1) for part in scope.split(";"))}
    if rule["treatment_id"].startswith("TRT_BRIDGE_"):
        scope = {**scope, "structure_category":["bridge"]}
    scoped = [test(dict(field=k, operator="in", value=v)) for k,v in scope.items()]
    if "false" in scoped:
        return None
    ast = rule["conditions_ast"]
    result = _combine([test(c) for c in ast["conditions"]], ast["logic"])
    extra = registry["qualification"]["conditions"].get(rule["rule_id"])
    if extra:
        result = _combine([result, _combine([test(c) for c in extra["conditions"]], extra["logic"])], "all")
    advisory = rule["rule_modality"] == "recommendation"
    recommendation = "insufficient_data" if advisory else "not_applicable"
    if "conflict" in scoped or result == "conflict":
        verdict = "rule_conflict"
    elif "unknown" in scoped or result == "unknown":
        verdict = "insufficient_data"
    elif advisory:
        recommendation = {"true": "met", "false": "not_met", "boundary": "boundary_uncertain"}[result]
        verdict = None
    elif result == "boundary":
        verdict = "boundary_uncertain"
    else:
        obstacle = (result == "true") == (rule["rule_modality"] == "exclusion_condition")
        verdict = "certain_trigger" if obstacle else "certain_pass"
    return dict(rule_id=rule["rule_id"], treatment_id=rule["treatment_id"], verdict=verdict,
                standard_code=rule["standard_version"], clause=rule.get("source_clause_number", rule.get("clause")),
                source_clause_id=rule["source_clause_id"], source_locator=rule["source_locator"],
                review_status=rule["review_status"], applicable_scope=rule["applicable_scope"],
                modality=rule["rule_modality"], recommendation_status=recommendation, checks=checks)


def prescreen(data: TypedRuleInput, registry=None, treatment_id=None):
    registry = registry or load_rules()
    target = registry["aliases"].get(treatment_id, treatment_id)
    results = [v for rule in registry["rules"] if (not target or rule["treatment_id"] == target)
               and (v := evaluate_rule(rule, data, registry))]
    mandatory = [r for r in results if r["modality"] != "recommendation"]
    statuses = [r["verdict"] for r in mandatory]
    qualified = {r["treatment_id"] for r in mandatory if r["modality"] in ("required_condition", "eligibility")}
    unqualified = {r["treatment_id"] for r in results} - qualified
    if unqualified:
        statuses.append("insufficient_data")
    if any(r["verdict"] == "rule_conflict" for r in results):
        statuses.append("rule_conflict")
    verdict = min(statuses, key=VERDICTS.index, default="insufficient_data")
    advice = {r["recommendation_status"] for r in results}
    recommendation = next((s for s in ("not_met", "boundary_uncertain", "insufficient_data", "met")
                           if s in advice), "not_applicable")
    fields = {c["field"] for r in results
              if r["verdict"] in ("boundary_uncertain", "insufficient_data", "rule_conflict")
              or r["recommendation_status"] == "boundary_uncertain"
              for c in r["checks"] if c["state"] in ("unknown", "boundary", "conflict")}
    actions = [CHECKS.get(k, "现场核验 "+k) for k in sorted(fields)]
    if not results or (unqualified and verdict == "insufficient_data"):
        actions.append("核查工法、道路等级、路面类型与养护阶段，当前范围缺少适用的必要条件规则")
    if recommendation == "not_met":
        actions.append("复核拟加铺厚度与原铺装厚度，记录偏离建议的设计依据")
    if data.model_predictions.pqi_risk_status == "unavailable_pci_only":
        actions.append(FALLBACK_CHECK)
    return dict(**META, registry_id=registry["registry_id"], rules=results, normative_status=verdict,
                recommendation_status=recommendation, field_inspection_checklist=list(dict.fromkeys(actions)))
