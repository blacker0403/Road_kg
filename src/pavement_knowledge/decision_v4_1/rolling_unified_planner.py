"""Unified preventive + structural rehab multi-year rolling planner & target inversion."""
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from math import ceil, exp, fsum, isfinite
from pathlib import Path
import re
from typing import Literal

import numpy as np
import openpyxl

from . import load_config, validate_horizon
from ..knowledge_v4_1 import load_config as load_screening_config
from ._section_milp import SectionModel
from . import assessment_v1
from .engineering import attach_evidence, financial_summary, mark_overlapping_intervals, network_scope, rate_pair
from .admin_summary import build_admin_summary, classify_admin_road_class, normalize_grade_label
from .grade_assumptions import (
    INFERRED_GRADE_GAP, INFERRED_GRADE_NOTE, INFERRED_GRADE_SOURCE, MISSING_GRADE_LABELS,
    infer_highway_grade,
)

PlanMode = Literal["target_inversion", "gradient_remediation", "unified_milp"]
DecayMode = Literal["modified_s", "weibull_template", "exponential"]
PostDecayMode = Literal["nonlinear_retention", "reset_redecay"]

GRADE_CODE_MAP = {
    "expressway": "expressway",
    "高速公路": "expressway",
    "高速": "expressway",
    "class_1": "class_1",
    "一级公路": "class_1",
    "一级": "class_1",
    "class_2": "class_2",
    "二级公路": "class_2",
    "二级": "class_2",
    "class_3": "class_3",
    "三级公路": "class_3",
    "三级": "class_3",
    "class_4": "class_4",
    "四级公路": "class_4",
    "四级": "class_4",
    "substandard": "substandard",
    "等外公路": "substandard",
    "等外": "substandard",
}


def normalize_grade_code(raw: str | None) -> str:
    return GRADE_CODE_MAP.get(str(raw).strip().lower(), "unknown")


def normalize_pavement_type(raw: str | None) -> str:
    """Only an affirmative, unambiguous surface label may enter the asphalt pool."""
    text = str(raw).strip().casefold()
    if re.search(r"非|不是|不属于|待核|待定|冲突|未知|不明|或|[/／?？]|\b(?:non|not|unknown|or|mixed)\b", text):
        return "unknown"
    text = re.sub(r"\s+", "", text)
    if re.fullmatch(r"(?:改性|普通|彩色|橡胶|温拌|热拌|细粒式|中粒式|粗粒式|sbs改性)?沥青"
                    r"(?:混凝土|砼|玛蹄脂(?:碎石)?|碎石|表面处治|贯入式碎、砾石)?(?:路面)?"
                    r"|(?:modified)?asphalt(?:concrete|pavement)?"
                    r"|(?:ac|sma|ogfc)(?:-?\d+[a-z]?)?", text):
        return "asphalt"
    if re.fullmatch(r"(?:水泥(?:混凝土|砼)?|砼|混凝土)(?:路面)?|cement(?:concrete|pavement)?|pcc", text):
        return "cement"
    return "unknown"


def grade_group_name(grade_code: str, cfg: dict) -> str:
    for group, spec in cfg["kpi_targets"].items():
        if grade_code in spec["grades"]:
            return group
    return "等级待核"


def pqi_grade_label(score: float | None) -> str:
    if score is None or not isfinite(score):
        return "待核"
    if score >= 90.0:
        return "优"
    if score >= 80.0:
        return "良"
    if score >= 70.0:
        return "中"
    if score >= 60.0:
        return "次"
    return "差"


def compute_pqi(components: dict[str, float | None], pavement_type: str, grade_code: str, cfg: dict) -> float | None:
    """Strictly follow JTG 5210-2018 Table 7.4.3 by pavement type and technical grade."""
    weights = cfg["pqi_weights"].get(pavement_type, {}).get(grade_code)
    if not weights:
        return None
    total = 0.0
    precise = [] if cfg.get("assessment") else None
    for key, w in weights.items():
        val = components.get(key)
        if key == "sri" and (val is None or not isfinite(val)):
            # Table 7.4.3 note: SRI and PWI are mutually interchangeable when one is provided.
            val = components.get("pwi")
        if val is None or not isfinite(val):
            return None
        total += float(w) * float(val)
        if precise is not None:
            precise.append((w, val))
    if precise is not None and abs(total - cfg["assessment"].cutoff) < 1e-10:
        # Re-evaluate close values from the source decimals, without moving the threshold.
        from decimal import Decimal
        total = float(sum(Decimal(str(w)) * Decimal(str(v)) for w, v in precise))
    return float(np.clip(total, 0.0, 100.0))


def pqi_bounds(components, pavement_type, grade_code, cfg):
    """Sharp identification interval, allowing each missing positively weighted score to vary over [0, 100]."""
    weights = cfg["pqi_weights"].get(pavement_type, {}).get(grade_code)
    if not weights:
        return None, None
    lower = missing = 0.
    for key, weight in weights.items():
        value = components.get(key)
        if key == "sri" and (value is None or not isfinite(value)):
            value = components.get("pwi")
        if value is None or not isfinite(value) or not 0 <= value <= 100:
            missing += weight
        else:
            lower += weight * value
    return lower, min(100., lower + 100*missing)


def compute_mqi(
    pqi: float | None,
    sci: float | None,
    bci: float | None,
    tci: float | None,
    cfg: dict,
    *,
    baseline_mqi: float | None = None,
    baseline_pqi: float | None = None,
) -> float | None:
    if pqi is None or not isfinite(pqi):
        return None
    mw = cfg["mqi_weights"]
    if all(v is not None and isfinite(v) for v in (sci, bci, tci)):
        val = mw["sci"] * sci + mw["pqi"] * pqi + mw["bci"] * bci + mw["tci"] * tci
        return float(np.clip(val, 0.0, 100.0))
    if baseline_mqi is not None and isfinite(baseline_mqi) and baseline_pqi is not None and isfinite(baseline_pqi):
        return float(np.clip(baseline_mqi + mw["pqi"] * (pqi - baseline_pqi), 0.0, 100.0))
    return None


def format_stake(meters: float | None) -> str:
    if meters is None or not isfinite(meters):
        return ""
    km = int(meters // 1000)
    rem = meters - km * 1000
    if abs(rem - round(rem)) < 1e-6:
        return f"K{km}+{int(round(rem)):03d}"
    return f"K{km}+{rem:07.3f}".rstrip("0").rstrip(".")


def parse_stake_m(raw, fallback: float | None = None) -> float | None:
    if raw is None:
        return fallback
    if isinstance(raw, (int, float)) and isfinite(raw):
        return float(raw)
    text = str(raw).strip().upper()
    m = re.match(r"^K?(\d+)\+(\d+(?:\.\d+)?)$", text)
    if m:
        return int(m.group(1)) * 1000.0 + float(m.group(2))
    try:
        return float(text)
    except ValueError:
        return fallback


@dataclass
class UnifiedUnit:
    segment_id: str
    route_id: str
    direction: str = "上行"
    lane: str = "1"
    highway_grade: str = "class_2"
    start_m: float = 0.0
    end_m: float = 1000.0
    length_m: float = 1000.0
    pavement_type: str = "asphalt"
    raw_pavement_label: str = "沥青混凝土"
    management_unit: str = "未填管养单位"
    pci_t: float | None = None
    pqi_t: float | None = None
    mqi_t: float | None = None
    rqi_t: float | None = None
    rdi_t: float | None = None
    sri_t: float | None = None
    pbi_t: float | None = None
    pwi_t: float | None = None
    sci_t: float | None = None
    bci_t: float | None = None
    tci_t: float | None = None
    area_m2: float | None = None
    area_estimated: bool = False
    is_special: bool = False
    special_kind: str = ""
    safety_recheck: bool = False
    quarantined: bool = False
    physical_pocket: bool = False
    corridor_length_m: float | None = None
    input_mode: str = "full_5"
    natural_paths: dict[str, list[float | None]] = field(default_factory=dict)
    eligible_methods: list[str] | None = None
    l2_missing: list[str] = field(default_factory=list)
    source_record_id: str | None = None
    mapped_segment_ids: tuple[str, ...] = ()
    forecast_model: str | None = None
    forecast_origin: int | None = None
    natural_paths_include_origin: bool = False
    l2_verified: bool = False
    rut_depth_mm: float | None = None
    asphalt_thickness_mm: float | None = None
    original_asphalt_thickness_mm: float | None = None
    deflection_001mm: float | None = None
    core_thickness_mm: float | None = None
    base_modulus_mpa: float | None = None
    recycling_depth_mm: float | None = None
    pssi: float | None = None
    distress_within_recycling_depth: bool | None = None
    base_intact: bool | None = None
    structural_strength_adequate: bool | None = None
    dual_point_coring_completed: bool | None = None
    grade_source: str | None = None
    grade_context: str = ""
    route_code: str | None = None
    route_name: str | None = None
    source_locator: str | None = None
    distress_source_locator: str | None = None
    structure_source_locator: str | None = None
    distress_summary: str | None = None
    surface_thickness_cm: float | None = None
    base_thickness_cm: float | None = None
    structure_thickness_conflict: bool = False
    requires_pretreatment: bool | None = None
    area_source: str | None = None
    interval_conflict: bool = False
    structure_category: str | None = None
    score_version: str | None = None

    def has_l2_evidence(self, key):
        # A measurement is evidence, not a favourable engineering verdict.
        # Do not infer strength, base integrity or paired coring from a single scalar.
        if key in ("asphalt_thickness_mm", "original_asphalt_thickness_mm"):
            return any(_valid_measurement(v) for v in (self.asphalt_thickness_mm, self.original_asphalt_thickness_mm))
        if key in L2_CHECKS:
            return getattr(self, key) is True
        return key in L2_MEASUREMENTS and _valid_measurement(getattr(self, key))


L2_MEASUREMENTS = ("rut_depth_mm", "asphalt_thickness_mm", "original_asphalt_thickness_mm",
                   "deflection_001mm", "core_thickness_mm", "base_modulus_mpa", "recycling_depth_mm", "pssi")
L2_CHECKS = ("distress_within_recycling_depth", "base_intact", "structural_strength_adequate",
             "dual_point_coring_completed")


def _valid_measurement(value):
    return value is not None and not isinstance(value, bool) and isfinite(value) and value >= 0


def _planning_grade(unit: UnifiedUnit) -> str:
    """Use a provisional technical grade only for absent, non-conflicting inputs."""
    if unit.grade_source in ("invalid", "conflict"):
        return "unknown"
    grade = normalize_grade_code(unit.highway_grade)
    if grade != "unknown":
        return grade
    if str(unit.highway_grade or "").strip().casefold() not in MISSING_GRADE_LABELS:
        return "unknown"
    if unit.grade_source in (INFERRED_GRADE_SOURCE, "project_default"):
        return "expressway"
    return infer_highway_grade(unit.route_id, f"{unit.grade_context} {unit.management_unit}") or "unknown"


SAFETY_STATUSES = ("需安全专项复核", "规划期抗滑待核", "正常", "缺抗滑指标待核")
_SPECIAL_REVIEW, _SKID_REVIEW, _NORMAL, _MISSING_SKID = SAFETY_STATUSES


@lru_cache(maxsize=1)
def _skid_limits() -> dict[tuple[str, str], float]:
    """Share the existing pavement/grade applicability and strict skid cutoffs with V5."""
    return {(spec["pavement_type"], grade): float(rule["skid_lt"])
            for spec in load_screening_config()["matrix"] for grade in spec["grades"]
            for rule in spec["rows"] if "skid_lt" in rule}


def _skid_observation(row: dict, keys: tuple[str, ...]) -> float | None:
    # As in safety_flags(), either measured skid indicator can trigger a review.
    return min((v for k in keys if (v := _num(row.get(k))) is not None and 0 <= v <= 100), default=None)


def _review_indications(row: dict) -> tuple[bool, bool]:
    missing = row.get("l2_missing") or ()
    if isinstance(missing, str):
        missing = (missing,)
    special = (row.get("safety_recheck") is True or row.get("safety_status") == _SPECIAL_REVIEW
               or row.get("demand_class") == "安全专项复核" or row.get("category") == "安全专项复核"
               or any("安全专项复核" in str(gap) for gap in missing))
    projected = (row.get("safety_status") == _SKID_REVIEW
                 or any("规划期抗滑" in str(gap) for gap in missing))
    return special, projected


def _safety_review(row: dict) -> tuple[str, list[int]]:
    grade = normalize_grade_code(row.get("highway_grade_code") or row.get("highway_grade"))
    surface = row.get("pavement_type")
    if surface not in ("asphalt", "cement"):
        surface = normalize_pavement_type(surface)
    threshold = _skid_limits().get((surface, grade))
    measured = _skid_observation(row, ("baseline_sri", "baseline_pwi", "sri_t", "pwi_t", "sri", "pwi"))
    special, projected = _review_indications(row)
    special |= threshold is not None and measured is not None and measured < threshold
    years = []
    for entry in row.get("yearly") or ():
        if not isinstance(entry, dict):
            continue
        current, future = _review_indications(entry)
        skid = _skid_observation(entry, ("natural_sri", "natural_pwi"))
        future |= threshold is not None and skid is not None and skid < threshold
        special |= current
        projected |= future
        if (current or future) and entry.get("year") is not None:
            years.append(entry["year"])
    status = (_SPECIAL_REVIEW if special else _SKID_REVIEW if projected else
              _MISSING_SKID if measured is None else _NORMAL)
    return status, list(dict.fromkeys(years))


def safety_status_for_row(row: dict) -> str:
    """Resolve native or archived rows without using funding as evidence of clearance."""
    return _safety_review(row)[0]


def safety_status_counts(rows) -> dict[str, int]:
    """Count each segment once, retaining the strongest warning across duplicated records."""
    priority = {_SPECIAL_REVIEW: 3, _SKID_REVIEW: 2, _MISSING_SKID: 1, _NORMAL: 0}
    unique = {}
    for pos, row in enumerate(rows):
        key = row.get("segment_id")
        if key is None or key == "":
            key = ("unidentified", pos)
        status = safety_status_for_row(row)
        if key not in unique or priority[status] > priority[unique[key]]:
            unique[key] = status
    counts = dict.fromkeys(SAFETY_STATUSES, 0)
    for status in unique.values():
        counts[status] += 1
    return counts


@dataclass
class RollingPlanRequest:
    as_of_year: int = 2025
    horizon_years: int = 5
    mode: PlanMode = "target_inversion"
    decay_model: DecayMode = "modified_s"
    post_decay_mode: PostDecayMode = "nonlinear_retention"
    total_budget_yuan: float | None = None
    annual_caps_yuan: list[float | None] | None = None
    target_rate_pct: float | None = None
    target_mean_pqi: float | None = None
    safety_budget_cap_ratio: float = 0.35
    enforce_min_length: bool = True
    include_setup_cost: bool = True
    include_ancillary_cost: bool = False
    freeze_non_pci: bool = False
    allow_rehab: bool = True
    prefer_template_methods: bool = True
    cost_basis: Literal["lo", "mid", "hi"] = "hi"
    life_case: Literal["lo", "hi"] = "lo"
    gradient_thresholds: list[dict] | None = None
    lane_width_m: float | None = None
    strategy_label: str | None = None


@dataclass(frozen=True)
class LockedYears:
    """A host-sourced prefix. Every unlisted choice in those years stays unassigned."""
    count: int
    choices: frozenset[tuple[str, int, str]]


@dataclass(frozen=True)
class IncumbentReplay:
    """A committed, time-limited choice of work, without prices or derived outcomes."""
    choices: frozenset[tuple[str, int, str]]
    original_gap: float


@dataclass
class RollingPlanResult:
    as_of_year: int
    horizon_years: int
    years: list[int]
    mode: PlanMode
    decay_model: DecayMode
    post_decay_mode: PostDecayMode
    solver_status: str
    mip_gap: float | None
    total_budget_yuan: float | None
    total_spend_yuan: float
    total_treated_km: float
    scheduled_sections: int
    yearly_panel: list[dict]
    group_assessments: list[dict]
    admin_summary: dict
    unit_schedule: list[dict]
    metadata: dict


def _decay_value(origin: float, step: int, decay_model: DecayMode, cfg: dict, index: str = "pci") -> float:
    if step <= 0:
        return float(origin)
    if index != "pci":
        loss = float(cfg["annual_non_pci_loss"].get(index, 0.0))
        return float(np.clip(origin - loss * step, 0.0, 100.0))
    if decay_model == "weibull_template":
        a = float(cfg["template_weibull_decay"]["a"])
        b = float(cfg["template_weibull_decay"]["b"])
        return float(np.clip(origin * (1.0 - exp(-((a / step) ** b))), 0.0, 100.0))
    if decay_model == "exponential":
        return float(np.clip(origin * exp(-0.04 * step), 0.0, 100.0))
    # Appendix C modified-S curve anchored at origin without ever lifting below 30.
    if origin <= 30.0:
        return float(max(0.0, origin - 0.6 * step))
    a0 = (100.0 - origin) / max(origin - 30.0, 1e-6)
    a1 = 0.18
    if origin >= 99.999:
        # Full-score origin uses a small positive offset so it still decays monotonically.
        f0 = 30.0 + 70.0 / (1.0 + 0.02)
        fh = 30.0 + 70.0 / (1.0 + 0.02 * exp(a1 * step))
        return float(np.clip(origin + (fh - f0), 0.0, 100.0))
    return float(np.clip(30.0 + 70.0 / (1.0 + a0 * exp(a1 * step)), 0.0, 100.0))


def build_natural_paths(unit: UnifiedUnit, horizon_years: int, decay_model: DecayMode,
                        cfg: dict, *, freeze_non_pci: bool = False,
                        metadata: dict | None = None) -> dict[str, list[float | None]]:
    """Use supplied future knots first. Beyond k use v(k)+(h-k)·min(0,(v(k)-v(0))/k)."""
    horizon_years = validate_horizon(horizon_years)
    if metadata is not None:
        metadata.setdefault("extrapolated_after_horizon", None)
    out: dict[str, list[float | None]] = {}
    base_map = {
        "pci": unit.pci_t,
        "rqi": unit.rqi_t,
        "rdi": unit.rdi_t,
        "sri": unit.sri_t,
        "pbi": unit.pbi_t,
        "pwi": unit.pwi_t,
    }
    for key, origin in base_map.items():
        if (unit.pavement_type != "asphalt" or unit.quarantined
                or (unit.input_mode == "pci_fallback" and key != "pci"
                    and (not cfg.get("assessment") or origin is None or not isfinite(origin)))):
            out[key] = [None] * horizon_years
            continue
        known = origin is not None and isfinite(origin)
        if key != "pci" and freeze_non_pci:
            out[key] = [float(origin) if known else None] * horizon_years
            continue
        supplied = unit.natural_paths.get(key)
        offset = 1 if unit.natural_paths_include_origin else 0
        if supplied is not None and len(supplied) > offset:
            seq = supplied[offset:offset + horizon_years]
            vals: list[float | None] = []
            prev = float(origin) if known else None
            for v in seq:
                if v is None or not isfinite(v):
                    vals.append(None)
                else:
                    cur = max(0.0, min(100.0, float(v)))
                    if prev is not None:
                        cur = min(prev, cur)
                    prev = cur
                    vals.append(cur)
            k = len(vals)
            if k < horizon_years:
                end = vals[-1]
                if known and end is not None:
                    slope = min(0.0, (end - origin) / k)
                    vals.extend(max(0.0, end + j*slope) for j in range(1, horizon_years-k+1))
                    if metadata is not None:
                        prior = metadata["extrapolated_after_horizon"]
                        metadata["extrapolated_after_horizon"] = k if prior is None else min(prior, k)
                else:
                    vals.extend([None] * (horizon_years-k))
            out[key] = vals
            continue
        if not known:
            out[key] = [None] * horizon_years
            continue
        out[key] = [_decay_value(float(origin), h, decay_model, cfg, index=key)
                    for h in range(1, horizon_years + 1)]
    return out


def treated_component_series(
    natural: dict[str, list[float | None]],
    treat_idx: int,
    method_spec: dict,
    horizon_years: int,
    decay_model: DecayMode,
    post_decay_mode: PostDecayMode,
    cfg: dict,
    life_case: str = "lo",
    freeze_non_pci: bool = False,
) -> dict[str, list[float | None]]:
    """Apply intervention at 0-based year index `treat_idx` and evolve subsequent years."""
    life = int(method_spec["life_years"][0 if life_case == "lo" else 1])
    alpha = float(method_spec.get("alpha_m", 1.5))
    recovery = method_spec["recovery"]
    cap_pci = float(method_spec.get("post_cap_pci", 97.0))
    out: dict[str, list[float | None]] = {}
    for key, nat in natural.items():
        series = list(nat)
        pre = nat[treat_idx]
        rho = float(recovery.get(key, 0.0))
        if pre is None or not isfinite(pre) or rho <= 0.0:
            out[key] = series
            continue
        post = pre + rho * (100.0 - pre)
        if key == "pci":
            post = min(max(pre, cap_pci), post)
        post = float(np.clip(post, 0.0, 100.0))
        gain_0 = post - pre
        series[treat_idx] = post
        for h in range(treat_idx + 1, horizon_years):
            dt = h - treat_idx
            if post_decay_mode == "nonlinear_retention" and dt >= life:
                break  # Remaining entries already equal the natural trajectory.
            if post_decay_mode == "reset_redecay":
                if key != "pci" and freeze_non_pci:
                    series[h] = post
                else:
                    series[h] = _decay_value(post, dt, decay_model, cfg, index=key)
            else:
                nat_h = nat[h]
                if nat_h is None or not isfinite(nat_h):
                    series[h] = None
                else:
                    slope = method_spec.get("post_loss", {}).get(key)
                    if slope is not None:
                        # A separately fitted after-treatment slope replaces the default retention loss.
                        series[h] = max(nat_h, min(nat_h + gain_0, post - float(slope)*dt))
                    else:
                        ret = 1.0 - min(dt / max(life, 1), 1.0) ** alpha
                        series[h] = float(np.clip(nat_h + gain_0 * ret, 0.0, 100.0))
        out[key] = series
    return out


def unit_area_m2(unit: UnifiedUnit, cfg: dict, lane_width_m: float | None = None) -> tuple[float, bool]:
    if unit.area_m2 is not None and isfinite(unit.area_m2) and unit.area_m2 > 0:
        return float(unit.area_m2), bool(unit.area_estimated)
    width = float(lane_width_m if lane_width_m is not None else cfg["default_lane_width_m"])
    return float(max(0.0, unit.length_m) * width), True


def unit_variable_cost(unit: UnifiedUnit, method_spec: dict, cfg: dict, req: RollingPlanRequest) -> float:
    area, _ = unit_area_m2(unit, cfg, req.lane_width_m)
    price = float(method_spec[f"price_{req.cost_basis}"])
    ancillary = sum(cfg["ancillary_per_m2"].values()) if req.include_ancillary_cost else 0.0
    return round(area * (price + ancillary), 2)


def classify_theoretical_demand(unit: UnifiedUnit, pci_val: float | None, rqi_val: float | None,
                                rdi_val: float | None, cfg: dict) -> str:
    if unit.quarantined:
        return "质量隔离待复测"
    if unit.pavement_type == "cement":
        return "水泥路面独立核查"
    if unit.pavement_type != "asphalt":
        return "路面类型待核"
    grade = _planning_grade(unit)
    if grade == "unknown":
        return "公路等级待核"
    if unit.is_special:
        return "桥隧专项核验"
    if pci_val is None or not isfinite(pci_val):
        return "指标待核"
    cuts = cfg["demand_cutoffs"]
    rehab_line = float(cuts["rehab_pci_max"])
    prev_line = float(cuts["expressway_preventive_pci_max"] if grade == "expressway"
                      else cuts["preventive_pci_max"])
    sub_min = float(cuts.get("repair_subindex_min", 75.0))
    if pci_val <= rehab_line or (rqi_val is not None and rqi_val < sub_min) or (rdi_val is not None and rdi_val < sub_min):
        return "结构性修复"
    if pci_val <= prev_line:
        return "预防性养护"
    return "无需养护"


def _allowed_methods(unit: UnifiedUnit, cfg: dict, req: RollingPlanRequest) -> list[str]:
    specs = cfg["treatments"]
    base = unit.eligible_methods if unit.eligible_methods is not None else specs
    return [m for m in dict.fromkeys(base) if m in specs
            and (req.allow_rehab or specs[m]["category"] != "rehabilitation")
            and (specs[m]["category"] != "preventive" or
                 (unit.base_intact is not False and unit.structural_strength_adequate is not False))
            and (not unit.safety_recheck or specs[m].get("restores_skid", False))]


def select_method_for_state(
    unit: UnifiedUnit,
    pci_val: float,
    rqi_val: float | None,
    rdi_val: float | None,
    cfg: dict,
    req: RollingPlanRequest,
    *,
    double_rehab_pci: float = 60.0,
    single_rehab_pci: float = 70.0,
) -> str | None:
    allowed = _allowed_methods(unit, cfg, req)
    if not allowed:
        return None
    specs = cfg["treatments"]
    if req.allow_rehab:
        if pci_val <= double_rehab_pci and "TRT_REHAB_DOUBLE_MILL_PATCH" in allowed:
            return "TRT_REHAB_DOUBLE_MILL_PATCH"
        if (pci_val <= single_rehab_pci
                or (rqi_val is not None and rqi_val < 70.0)
                or (rdi_val is not None and rdi_val < 70.0)):
            if "TRT_REHAB_SINGLE_MILL_PATCH" in allowed:
                return "TRT_REHAB_SINGLE_MILL_PATCH"
            if "TRT_REHAB_DOUBLE_MILL_PATCH" in allowed:
                return "TRT_REHAB_DOUBLE_MILL_PATCH"
    preventive = [m for m in allowed if specs[m]["category"] == "preventive"]
    if req.prefer_template_methods and "TRT_TEMPLATE_THIN_OVERLAY" in preventive:
        return "TRT_TEMPLATE_THIN_OVERLAY"
    if preventive:
        # Pick highest PCI-recovery per yuan among allowed preventive treatments.
        return max(
            preventive,
            key=lambda m: specs[m]["recovery"]["pci"] / max(float(specs[m][f"price_{req.cost_basis}"]), 1.0),
        )
    return allowed[0]


def _is_eligible_asphalt(unit: UnifiedUnit) -> bool:
    return (
        not unit.quarantined
        and unit.pavement_type == "asphalt"
        and _planning_grade(unit) != "unknown"
        and not unit.is_special
        and unit.pci_t is not None
        and isfinite(unit.pci_t)
        and unit.length_m > 0
    )


def _group_contiguous_runs(
    units: list[UnifiedUnit],
    indices: list[int],
    methods: dict[int, str],
    cfg: dict,
    *,
    enforce_min_length: bool,
) -> list[tuple[str, list[int], bool]]:
    """Group selected indices into physically contiguous same-lane same-method runs."""
    from .corridors_v1 import engineering_key
    by_lane_method: dict[tuple, list[int]] = defaultdict(list)
    for idx in indices:
        u = units[idx]
        m = methods[idx]
        # A direction-only observation cannot establish same-lane continuity.
        lane = u.lane if u.direction and u.lane and not u.interval_conflict else (idx,)
        by_lane_method[(u.management_unit, u.route_id, u.route_name, u.direction, lane, m)].append(idx)

    runs: list[tuple[str, list[int], bool]] = []
    for (*_, m), idxs in by_lane_method.items():
        idxs.sort(key=lambda i: (units[i].start_m, units[i].end_m, units[i].segment_id))
        cur: list[int] = []
        for i in idxs:
            if not cur:
                cur = [i]
                continue
            prev_u = units[cur[-1]]
            cur_u = units[i]
            if (abs(cur_u.start_m - prev_u.end_m) <= 1e-7
                    and (not cfg.get("assessment") or engineering_key(prev_u) == engineering_key(cur_u))):
                cur.append(i)
            else:
                runs.append((m, cur, _run_meets_length(units, cur, m, cfg, enforce_min_length)))
                cur = [i]
        if cur:
            runs.append((m, cur, _run_meets_length(units, cur, m, cfg, enforce_min_length)))
    return runs


def _run_meets_length(units: list[UnifiedUnit], run: list[int], method: str,
                      cfg: dict, enforce_min_length: bool) -> bool:
    if not enforce_min_length:
        return True
    min_len = float(cfg["treatments"][method]["min_length_m"])
    total_len = sum(units[i].length_m for i in run)
    if total_len + 1e-6 >= min_len:
        return True
    if all(units[i].physical_pocket for i in run):
        corr = units[run[0]].corridor_length_m
        if corr is not None and 0 < corr < min_len:
            return True
    return False


def _section_model(units, offers, cfg, req, *, relevant=None):
    """Group only touching offers for the same year, method, route, direction and lane."""
    def chains():
        for (year, method), indices in offers.items():
            for _, chain, legal in _group_contiguous_runs(
                units, indices, dict.fromkeys(indices, method), cfg,
                enforce_min_length=req.enforce_min_length,
            ):
                if legal and (relevant is None or not relevant.isdisjoint(chain)):
                    yield year, method, chain

    return SectionModel(units, chains(), cfg, req, unit_variable_cost)


def _minimum_cap(*caps):
    return min((c for c in caps if c is not None), default=None)


def _annual_choices(model, result):
    assigned = model.assignments(result)
    methods = {i: m for i, (_, m, _) in assigned.items()}
    costs = {i: c for i, (_, _, c) in assigned.items()}
    sections = sum(round(result.x[o.start]) for j, o in model.offers.items() if result.x[j] > .5)
    return methods, costs, sections


def _safety_spend(units, methods, costs, cfg):
    runs = _group_contiguous_runs(units, list(methods), methods, cfg, enforce_min_length=False)
    return fsum(costs[i] for _, run, _ in runs if any(units[j].safety_recheck for j in run) for i in run)


def _annual_budget_caps(req: RollingPlanRequest) -> tuple[float | None, list[float | None]]:
    """The shared envelope applies once. Only explicit annual ceilings constrain individual years."""
    h = validate_horizon(req.horizon_years)
    caps = list((req.annual_caps_yuan or [])[:h])
    return req.total_budget_yuan, caps + [None] * (h - len(caps))


def _gradient_schedule(req: RollingPlanRequest, cfg: dict) -> list[dict]:
    h = validate_horizon(req.horizon_years)
    if req.gradient_thresholds:
        sched = list(req.gradient_thresholds[:h])
        while len(sched) < h:
            sched.append(dict(sched[-1]))
        return sched
    presets = cfg["gradient_presets"]
    if h in presets:
        return [dict(item) for item in presets[h]]
    reference = presets[max(presets)]
    start, end = reference[0], reference[-1]
    out = []
    for t in range(h):
        frac = t / max(h - 1, 1)
        rule = dict(reference[round(frac * (len(reference)-1))])
        for key in ("trigger_pci", "double_rehab_pci", "single_rehab_pci"):
            rule[key] = round(start[key] + (end[key] - start[key]) * frac, 6)
        out.append(rule)
    return out


def _target_group(unit: UnifiedUnit, cfg: dict) -> str:
    """Resolve the same target group for optimisation and annual reporting."""
    if cfg.get("assessment"):
        return assessment_v1.GROUP
    grade = _planning_grade(unit)
    if unit.pavement_type == "unknown" or grade == "unknown":
        return "路面或等级待核"
    scoped = cfg.get("scoped_kpi_groups", {}).get(grade)
    if scoped:
        admin = classify_admin_road_class(unit.route_id, grade)
        if admin in scoped:
            return scoped[admin]
    return grade_group_name(grade, cfg)


def evaluate_year_kpis(
    units: list[UnifiedUnit],
    pqi_values: list[float | None],
    cfg: dict,
    *,
    custom_target_rate: float | None = None,
    custom_target_mean: float | None = None,
) -> tuple[dict, list[dict]]:
    """Length-weighted KPI with exact Manski [lo, hi] bounds for unknown-PQI units."""
    by_group: dict[str, list[tuple[UnifiedUnit, float | None]]] = defaultdict(list)
    definition = cfg.get("assessment")
    metre_digits = 3 if definition else 2
    for u, pqi in zip(units, pqi_values, strict=True):
        if definition and assessment_v1.category(u) != "evaluated":
            by_group[assessment_v1.GROUP].append((u, None))
            continue
        if u.quarantined:
            continue
        g = _target_group(u, cfg)
        known_group = g in cfg["kpi_targets"]
        by_group[g].append((u, pqi if known_group and u.input_mode != "pci_fallback" else None))

    group_rows: list[dict] = []
    total_len = 0.0
    eval_len = 0.0
    pass_len = 0.0
    weighted_pqi = 0.0
    weighted_target_rate_num = 0.0
    weighted_target_rate_den = 0.0
    weighted_target_mean_num = 0.0
    weighted_target_mean_den = 0.0
    shortfall_m = 0.0

    # Keep unidentified support in the uncertainty envelope, without importing
    # another grade's cutoffs, weights or project targets.
    for group in cfg["kpi_targets"] | by_group:
        items = by_group.get(group)
        if not items:
            continue
        spec = cfg["kpi_targets"].get(group)
        cutoff = float(spec["cutoff"]) if spec else None
        target_rate = target_mean = None
        if spec:
            target_rate = custom_target_rate if custom_target_rate is not None else spec.get("PQI")
            target_mean = custom_target_mean if custom_target_mean is not None else spec.get("PQI_mean")
        g_total = fsum(max(0.0, u.length_m) for u, _ in items)
        g_eval = fsum(max(0.0, u.length_m) for u, v in items if v is not None and isfinite(v))
        g_unknown = g_total - g_eval
        g_pass = fsum(max(0.0, u.length_m) for u, v in items if v is not None and isfinite(v)
                      and (definition.good(v) if definition else v >= cutoff))
        g_wsum = fsum(max(0.0, u.length_m) * float(v) for u, v in items if v is not None and isfinite(v))
        # Inversion constrains each grade group. Surplus passing metres in a different
        # group cannot offset its deficit. Defer rounding until after aggregation.
        gap_m = max(0., target_rate * g_eval / 100 - g_pass) if target_rate is not None else 0.
        if definition and g_eval:
            scale = cfg["length_scale"]
            required = definition.minimum(g_eval, scale)
            gap_m = max(0, round(required*scale)-round(g_pass*scale))/scale
        shortfall_m += gap_m

        rate_eval = (100.0 * g_pass / g_eval) if g_eval > 0 else None
        rate_lo = (100.0 * g_pass / g_total) if g_total > 0 else None
        rate_hi = (100.0 * (g_pass + g_unknown) / g_total) if g_total > 0 else None
        mean_eval = (g_wsum / g_eval) if g_eval > 0 else None
        mean_lo = (g_wsum / g_total) if g_total > 0 else None
        mean_hi = ((g_wsum + 100.0 * g_unknown) / g_total) if g_total > 0 else None

        if definition and g_total:
            minimum = definition.minimum(g_total, cfg["length_scale"])
            r_status = ("pass" if g_pass >= minimum else "fail"
                        if g_pass + g_unknown < minimum else "undetermined")
        elif target_rate is None or rate_lo is None:
            r_status = "undetermined"
        elif rate_lo + 1e-9 >= target_rate:
            r_status = "pass"
        elif rate_hi + 1e-9 < target_rate:
            r_status = "fail"
        else:
            r_status = "undetermined"

        if target_mean is None or mean_lo is None:
            m_status = "undetermined"
        elif mean_lo + 1e-9 >= target_mean:
            m_status = "pass"
        elif mean_hi + 1e-9 < target_mean:
            m_status = "fail"
        else:
            m_status = "undetermined"

        group_rows.append({
            "group": group,
            **rate_pair(items),
            "rate_label": spec["rate_label"] if spec else "待核",
            "cutoff": cutoff,
            "units": len(items),
            "evaluated_units": sum(1 for _, v in items if v is not None and isfinite(v)),
            "total_m": round(g_total, metre_digits),
            "evaluated_m": round(g_eval, metre_digits),
            "unknown_m": round(g_unknown, metre_digits),
            "coverage_pct": round(100.0 * g_eval / g_total, 2) if g_total > 0 else 0.0,
            "rate_pct": round(rate_eval, 2) if rate_eval is not None else None,
            "rate_lo_pct": round(rate_lo, 2) if rate_lo is not None else None,
            "rate_hi_pct": round(rate_hi, 2) if rate_hi is not None else None,
            "target_rate_pct": float(target_rate) if target_rate is not None else None,
            "rate_status": r_status,
            "mean_pqi_exact": mean_eval,
            "mean_pqi": round(mean_eval, 2) if mean_eval is not None else None,
            "mean_lo": round(mean_lo, 2) if mean_lo is not None else None,
            "mean_hi": round(mean_hi, 2) if mean_hi is not None else None,
            "target_mean_pqi": float(target_mean) if target_mean is not None else None,
            "mean_status": m_status,
            "gap_pp": round(100*gap_m/g_eval, 9) if target_rate is not None and g_eval else None,
            "shortfall_km": round(gap_m / 1000, 9),
        })
        total_len += g_total
        eval_len += g_eval
        pass_len += g_pass
        weighted_pqi += g_wsum
        if target_rate is not None and g_eval > 0:
            weighted_target_rate_num += float(target_rate) * g_eval
            weighted_target_rate_den += g_eval
        if target_mean is not None and g_eval > 0:
            weighted_target_mean_num += float(target_mean) * g_eval
            weighted_target_mean_den += g_eval

    unknown_len = total_len - eval_len
    net_rate_eval = (100.0 * pass_len / eval_len) if eval_len > 0 else None
    net_rate_lo = (100.0 * pass_len / total_len) if total_len > 0 else None
    net_rate_hi = (100.0 * (pass_len + unknown_len) / total_len) if total_len > 0 else None
    net_mean_eval = (weighted_pqi / eval_len) if eval_len > 0 else None
    net_mean_lo = (weighted_pqi / total_len) if total_len > 0 else None
    net_mean_hi = ((weighted_pqi + 100.0 * unknown_len) / total_len) if total_len > 0 else None
    net_target_rate = (
        custom_target_rate if custom_target_rate is not None and any(r["target_rate_pct"] is not None for r in group_rows)
        else (weighted_target_rate_num / weighted_target_rate_den if weighted_target_rate_den > 0 else None)
    )
    net_target_mean = (
        custom_target_mean if custom_target_mean is not None and any(r["target_mean_pqi"] is not None for r in group_rows)
        else (weighted_target_mean_num / weighted_target_mean_den if weighted_target_mean_den > 0 else None)
    )

    statuses = {r["rate_status"] for r in group_rows if r["target_rate_pct"] is not None} | {
        r["mean_status"] for r in group_rows if r["target_mean_pqi"] is not None
    }
    if not statuses:
        overall_status = "undetermined"
    elif "fail" in statuses:
        overall_status = "fail"
    elif statuses == {"pass"}:
        overall_status = "pass"
    else:
        overall_status = "undetermined"

    # Expressways check 优等路率 (>=90); ordinary highways check 优良路率 (>=80).
    rate_labels = {r["rate_label"] for r in group_rows}
    rate_title = next(iter(rate_labels)) if len(rate_labels) == 1 else "分组考核达标率"
    overall = {
        "metric": "PQI",
        "mean_pci": None,
        "target_mean_pci": None,
        "mean_mqi": None,
        "target_mean_mqi": None,
        "rate_label": rate_title,
        **rate_pair(item for values in by_group.values() for item in values),
        "total_m": round(total_len, metre_digits),
        "evaluated_m": round(eval_len, metre_digits),
        "unknown_m": round(unknown_len, metre_digits),
        "coverage_pct": round(100.0 * eval_len / total_len, 2) if total_len > 0 else 0.0,
        "rate_pct": round(net_rate_eval, 2) if net_rate_eval is not None else None,
        "rate_lo_pct": round(net_rate_lo, 2) if net_rate_lo is not None else None,
        "rate_hi_pct": round(net_rate_hi, 2) if net_rate_hi is not None else None,
        "target_rate_pct": round(net_target_rate, 2) if net_target_rate is not None else None,
        "mean_pqi_exact": net_mean_eval,
        "mean_pqi": round(net_mean_eval, 2) if net_mean_eval is not None else None,
        "mean_lo": round(net_mean_lo, 2) if net_mean_lo is not None else None,
        "mean_hi": round(net_mean_hi, 2) if net_mean_hi is not None else None,
        "target_mean_pqi": round(net_target_mean, 2) if net_target_mean is not None else None,
        "kpi_status": overall_status,
        "shortfall_pp": round(100*shortfall_m/weighted_target_rate_den, 9) if weighted_target_rate_den else 0.0,
        "shortfall_km": round(shortfall_m / 1000, 9),
    }
    return overall, group_rows


def _pack_year_selection(units, candidate_ids, chosen_methods, priorities, cfg, req,
                         year_cap, rem_total, safety_remaining=None):
    """On a capped gradient year, maximize urgency after serving the safety queue."""
    if not candidate_ids:
        return {}, {}, 0
    offers = defaultdict(list)
    for i in candidate_ids:
        for method in _allowed_methods(units[i], cfg, req):
            offers[0, method].append(i)
    model = _section_model(units, offers, cfg, req)
    if not model.offers:
        return {}, {}, 0
    limits = model.limits(rem_total, [year_cap], req.safety_budget_cap_ratio,
                          safety_remaining=safety_remaining)
    fixed = model.preempt(limits)
    urgency = {x: -(101 + priorities[o.unit][-1]) for x, o in model.offers.items()}
    constraints = limits + fixed
    urgent = model.solve(urgency, constraints)
    constraints.append((urgency, -np.inf, urgent.fun))
    result = model.solve(model.cost, constraints)
    preferred = {(i, 0): m for i, m in chosen_methods.items()}
    return _annual_choices(model, model.prefer(result, model.cost, constraints, preferred))


def _pqi_at(unit, series, t, cfg):
    return compute_pqi({k: v[t] for k, v in series.items()}, unit.pavement_type,
                       unit.highway_grade, cfg)


def _additional_budget(model, limits, targets, ratio, units, cfg):
    """Minimize the cap increase with safety priority at the *expanded* cap.

    A relaxed optimum is a lower bound. If that cap unlocks more safety units
    than the target portfolio covers, every larger cap must serve at least as
    many. Enforce that count and repeat until the same-cap replay is feasible.
    The annual model has zero delay, so the safety tier is an integer count.
    """
    extra = model.variable(upper=np.inf)
    rates = [ratio if terms is model.safety_cost else 1.0 for terms, _, _ in limits]
    relaxed = [(terms | {extra: -rate}, lo, hi) for (terms, lo, hi), rate in zip(limits, rates)]
    required = []
    cuts = []
    while True:
        shadow = model.solve({extra: 1}, relaxed + required + targets + cuts, infeasible_ok=True)
        if shadow is None:
            return "infeasible"
        # Small integrality residuals multiplied by six-figure prices can
        # understate the actual bill. Price the discrete starts and assignments,
        # including the whole contiguous run containing a safety flag.
        chosen = {x for x in model.offers if shadow.x[x] > .5}
        if any(fsum(v for x, v in terms.items() if x in chosen) < lo - 1e-7
               for terms, lo, _ in targets):
            # This particular integer portfolio cannot satisfy the KPIs at any cap.
            cuts.append(({x: -1 if x in chosen else 1 for x in model.offers}, 1-len(chosen), np.inf))
            continue
        methods, costs, _ = _annual_choices(model, shadow)
        delta = max(0., shadow.x[extra])
        for (terms, _, hi), rate in zip(limits, rates):
            if rate:
                bill = (_safety_spend(units, methods, costs, cfg) if terms is model.safety_cost
                        else fsum(c for j, c in terms.items() if round(shadow.x[j])))
                delta = max(delta, (bill - hi) / rate)
        delta = ceil(delta * 100 - 1e-6) / 100
        expanded = [(terms, lo, hi + rate * delta) for (terms, lo, hi), rate in zip(limits, rates)]
        priority = model.preempt(expanded)
        replay = model.solve(model.cost, expanded + priority + targets + cuts, infeasible_ok=True)
        if replay is not None:
            return delta
        if not priority or (required and priority[0][1] <= required[0][1]):
            raise RuntimeError("追加预算反演与同预算安全优先复核不一致。")
        required = priority


def _solve_target_inversion_year(
    units, untreated_eligible, natural_all, current_series, t, cfg, req, year_cap, rem_total,
    safety_remaining=None,
):
    """Minimize the bill for grade-specific rate and mean constraints on evaluated metres.

    When caps bind, minimize the remaining pass-length gap, then weighted PQI gap,
    then cost. A separate minimum cap increase uses the same physical constraints.
    """
    current = [_pqi_at(u, series, t, cfg) for u, series in zip(units, current_series)]
    groups = [_target_group(u, cfg) for u in units]
    deficits = defaultdict(list)
    for u, pqi, group in zip(units, current, groups):
        if u.quarantined or pqi is None or u.length_m <= 0:
            continue
        spec = cfg["kpi_targets"][group]
        rate = req.target_rate_pct if req.target_rate_pct is not None else spec.get("PQI")
        mean = req.target_mean_pqi if req.target_mean_pqi is not None else spec.get("PQI_mean")
        if rate is not None:
            deficits[group, "pass"].append(u.length_m * (rate / 100 - (pqi >= spec["cutoff"])))
        if mean is not None:
            deficits[group, "mean"].append(u.length_m * (mean - pqi))
    needs = {k: value for k, values in deficits.items() if (value := fsum(values)) > 1e-7}
    safety = {i for i in untreated_eligible if units[i].safety_recheck}
    if not needs and not safety:
        return {}, {}, 0, None, 0.0
    if not needs:
        # With no discretionary target gap, even neighbouring filler is ineligible.
        untreated_eligible = sorted(safety)

    offers = defaultdict(list)
    preferred = {}
    relevant = set(safety)
    for i in untreated_eligible:
        s = current_series[i]
        pci = s["pci"][t]
        if pci is None:
            continue
        preferred[i, 0] = select_method_for_state(units[i], pci, s["rqi"][t], s["rdi"][t], cfg, req)
        for method in _allowed_methods(units[i], cfg, req):
            offers[0, method].append(i)
        if current[i] is not None and any((groups[i], kind) in needs for kind in ("pass", "mean")):
            relevant.add(i)

    model = _section_model(units, offers, cfg, req, relevant=relevant)
    if not model.offers:
        return {}, {}, 0, None, "infeasible" if needs else 0.0

    # Coefficients belong to individual offers. Two methods on one unit can
    # cross different thresholds or deliver different weighted score gains.
    gains = {k: {} for k in needs}
    for x, offer in model.offers.items():
        i = offer.unit
        before, group = current[i], groups[i]
        if before is None or ((group, "pass") not in needs and (group, "mean") not in needs):
            continue
        post = treated_component_series(natural_all[i], t, cfg["treatments"][offer.method], t+1,
                                        req.decay_model, req.post_decay_mode, cfg, req.life_case, req.freeze_non_pci)
        after = _pqi_at(units[i], post, t, cfg)
        if after is None:
            continue
        if (group, "pass") in needs and before < cfg["kpi_targets"][group]["cutoff"] <= after:
            gains[group, "pass"][x] = units[i].length_m
        if (group, "mean") in needs and after > before:
            gains[group, "mean"][x] = units[i].length_m * (after-before)

    ratio = req.safety_budget_cap_ratio
    cap = _minimum_cap(rem_total, year_cap)
    safety_cap = _minimum_cap(safety_remaining, None if year_cap is None else year_cap * ratio)
    if safety_remaining is None and rem_total is not None:
        safety_cap = _minimum_cap(safety_cap, rem_total * ratio)
    limits = model.limits(cap, [], ratio, safety_remaining=safety_cap)
    fixed = model.preempt(limits)
    targets = [(gains[key], need, np.inf) for key, need in needs.items()]
    constraints = limits + fixed + targets
    result = model.solve(model.cost, constraints, infeasible_ok=True)
    additional = 0.0
    if result is None:
        additional = (_additional_budget(model, limits, targets, ratio, units, cfg)
                      if cap is not None else "infeasible")
        # No finite increase is claimed if the target is physically unattainable.
        constraints = limits + fixed
        slacks = {"pass": {}, "mean": {}}
        for (_, kind), (terms, need, _) in zip(needs, targets):
            slack = model.variable(upper=need)
            constraints.append((terms | {slack: 1}, need, np.inf))
            slacks[kind][slack] = 1
        for objective in slacks.values():
            if objective:
                tier = model.solve(objective, constraints)
                constraints.append((objective, -np.inf, tier.fun + 1e-7))
        result = model.solve(model.cost, constraints)
    result = model.prefer(result, model.cost, constraints, preferred)
    methods, costs, sections = _annual_choices(model, result)
    threshold = max((current_series[i]["pci"][t] for i in methods), default=None)
    return methods, costs, sections, round(threshold, 2) if threshold is not None else None, additional


def _solve_unified_milp(units, eligible_idx, natural_all, cfg, req, total_cap, annual_caps, *, incumbent=None, locked=None):
    """Optimize every year's newly eligible units with explicit same-method seam exclusion."""
    h = req.horizon_years
    # With no shared cap all constraints are local to a physical lane. Both
    # lexicographic tiers are additive, so each lane can be solved independently.
    coupled = total_cap is not None or any(cap is not None for cap in annual_caps)
    partitions = defaultdict(lambda: defaultdict(list))
    frozen = {sid: (t, method) for sid, t, method in locked.choices} if locked else {}
    if locked and (len(frozen) != len(locked.choices) or len({u.segment_id for u in units}) != len(units)
                   or any(t < 0 or t >= locked.count for t, _ in frozen.values())):
        raise ValueError("锁定范围或评定单元标识有冲突，请核对原版。")
    preferred = {}
    for i in eligible_idx:
        u, series = units[i], natural_all[i]
        lane = () if coupled else (u.management_unit, u.route_id, u.direction, u.lane)
        allowed = _allowed_methods(u, cfg, req)
        if not allowed:
            continue
        for t, pci in enumerate(series["pci"]):
            if pci is None:
                continue
            rqi, rdi = series["rqi"][t], series["rdi"][t]
            demand = classify_theoretical_demand(u, pci, rqi, rdi, cfg)
            if demand == "无需养护" and not u.safety_recheck:
                continue
            preferred[i, t] = select_method_for_state(u, pci, rqi, rdi, cfg, req)
            for method in allowed:
                if locked and (t < locked.count or u.segment_id in frozen):
                    if frozen.get(u.segment_id) != (t, method):
                        continue
                partitions[lane][t, method].append(i)

    assigned = {}
    status = "certified"
    primal = dual = 0.0
    for offers in partitions.values():
        model = _section_model(units, offers, cfg, req)
        if not model.offers:
            continue
        limits = model.limits(total_cap, annual_caps, req.safety_budget_cap_ratio)
        if locked:
            # Retain mobilization, length, annual and safety constraints in the
            # same model. Safety priority applies to the remaining feasible set.
            prefix = {x: 1. for x, o in model.offers.items() if o.year < locked.count}
            if prefix:
                limits.append((prefix, len(prefix), len(prefix)))
                if model.solve({}, limits, infeasible_ok=True) is None:
                    raise ValueError("锁定安排不满足新预算、安全额度或连续施工长度，请核对上限。")
        fixed = model.preempt(limits)
        if incumbent is not None:
            # A second wall-clock search can end at a different feasible plan.
            # Fix only the approved x variables. The model still derives starts,
            # contiguous lengths, safety zones, costs and all funding constraints.
            for x, offer in model.offers.items():
                choice = units[offer.unit].segment_id, offer.year, offer.method
                if choice in incumbent.choices:
                    fixed.append(({x: 1.0}, 1.0, 1.0))
                else:
                    model.upper[x] = 0.0
            result = model.solve({}, limits + fixed, infeasible_ok=True)
            if result is None:
                raise ValueError("原试编安排不再满足连片、资金或安全优先约束。")
            assigned.update(model.assignments(result))
            continue
        objective = _performance_objective(model, units, natural_all, cfg, req)
        solve_limit = max(30.0, min(180.0, 10.0 + len(model.upper) / 2500.0))
        result = model.solve(objective, limits + fixed, time_limit=solve_limit)
        if result.status:
            status = "time_limit_incumbent"
        result = model.prefer(result, objective, limits + fixed, preferred, time_limit=min(30.0, solve_limit))
        assigned.update(model.assignments(result))
        primal += result.fun
        dual += result.mip_dual_bound
    if locked:
        actual_prefix = {(units[i].segment_id, t, method) for i, (t, method, _) in assigned.items()
                         if t < locked.count}
        if actual_prefix != locked.choices:
            raise ValueError("锁定安排含已不适用的单元或工法，无法按原版续编。")
    if incumbent is not None:
        actual = {(units[i].segment_id, t, method) for i, (t, method, _) in assigned.items()}
        if actual != incumbent.choices:
            raise ValueError("原试编方案包含现已不适用的单元或工法。")
        # The feasibility replay does not certify a new optimum.
        return assigned, "time_limit_incumbent", incumbent.original_gap
    gap = abs(primal-dual) / max(1e-12, abs(primal))
    return assigned, status, float(gap)


def _performance_objective(model, units, natural_all, cfg, req):
    # Secondary objective in score-km-years. No benefit can buy away a safety commitment.
    h = req.horizon_years
    # Express the same trade-off in yuan so a one-cent cost difference is
    # larger than the solver's absolute objective tolerance.
    objective = model.cost.copy()
    base_pqi = {}
    for x, o in model.offers.items():
        i, t = o.unit, o.year
        u, natural = units[i], natural_all[i]
        spec = cfg["treatments"][o.method]
        cutoff = cfg["kpi_targets"][_target_group(u, cfg)]["cutoff"]
        post = treated_component_series(natural, t, spec, h, req.decay_model, req.post_decay_mode,
                                        cfg, req.life_case, req.freeze_non_pci)
        gain = 0.0
        end = h
        if req.post_decay_mode == "nonlinear_retention":
            end = min(h, t + spec["life_years"][0 if req.life_case == "lo" else 1])
        for year in range(t, end):
            if (i, year) not in base_pqi:
                base_pqi[i, year] = _pqi_at(u, natural, year, cfg)
            p0, p1 = base_pqi[i, year], _pqi_at(u, post, year, cfg)
            if p0 is not None and p1 is not None:
                gain += max(0.0, p1-p0) + 25.0 * (p0 < cutoff <= p1)
            else:
                a, b = natural["pci"][year], post["pci"][year]
                if a is not None and b is not None:
                    gain += 0.5 * max(0.0, b-a)
        objective[x] -= 1e6 * gain * (u.length_m / 1000)
    return objective


def run_unified_rolling_plan(
    units: list[UnifiedUnit],
    request: RollingPlanRequest | None = None,
    cfg: dict | None = None,
    *,
    incumbent: IncumbentReplay | None = None,
    locked: LockedYears | None = None,
) -> RollingPlanResult:
    """Run unified preventive+rehab rolling planning for 1–30 years."""
    cfg = cfg or load_config()
    req = request or RollingPlanRequest()
    if incumbent is not None and (req.mode != "unified_milp" or not isfinite(incumbent.original_gap)
                                  or incumbent.original_gap < 0):
        raise ValueError("仅限按原多期优化方案核验可行解。")
    h = validate_horizon(req.horizon_years)
    strict_inversion = req.mode == "target_inversion" and cfg.get("assessment")
    if locked and (type(locked.count) is not int or not 0 < locked.count < h
                   or (req.mode != "unified_milp" and not strict_inversion) or incumbent is not None):
        raise ValueError("锁定前期仅适用于仍有待编年份的多期预算优化。")
    for value, upper in ((req.safety_budget_cap_ratio, 1), (req.target_rate_pct, 100),
                         (req.target_mean_pqi, 100), (req.total_budget_yuan, np.inf),
                         *((v, np.inf) for v in (req.annual_caps_yuan or []))):
        if value is not None and (isinstance(value, bool) or not isfinite(value) or not 0 <= value <= upper):
            raise ValueError("预算、目标或安全预算比例超出允许范围。")
    if not units:
        raise ValueError("单元列表为空，无法生成养护项目库。")

    years = [req.as_of_year + k for k in range(1, h + 1)]
    total_cap, annual_caps = _annual_budget_caps(req)

    # Normalize grade & pavement codes defensively.
    norm_units = []
    for u in units:
        if u.forecast_origin is not None and u.forecast_origin != req.as_of_year:
            raise ValueError("预测起报年份与规划基期不一致。")
        u_copy = UnifiedUnit(**u.__dict__)
        u_copy.highway_grade = _planning_grade(u)
        if u_copy.highway_grade != "unknown" and (
                normalize_grade_code(u.highway_grade) == "unknown"
                or u.grade_source in (INFERRED_GRADE_SOURCE, "project_default")):
            u_copy.grade_source = INFERRED_GRADE_SOURCE
            u_copy.l2_missing = [*u.l2_missing, INFERRED_GRADE_GAP]
            u_copy.l2_verified = False
        elif (u_copy.highway_grade == "unknown" and u.grade_source != "conflict"
              and str(u.highway_grade or "").strip().casefold() not in MISSING_GRADE_LABELS):
            # Keep the rejection after normalisation, even for direct dataclass callers.
            u_copy.grade_source = "invalid"
        elif not u_copy.grade_source:
            u_copy.grade_source = "source_table" if u_copy.highway_grade != "unknown" else "unknown"
        u_copy.pavement_type = normalize_pavement_type(u.pavement_type)
        norm_units.append(u_copy)
    units = norm_units
    mark_overlapping_intervals(units)

    if cfg.get("assessment"):
        from .treatment_v1 import catalog
        prices = catalog(cfg, req.cost_basis)
        missing = {m for m, v in prices.items() if not v["priced"]}
        used_missing = sorted({m for u in units if _is_eligible_asphalt(u)
                               for m in _allowed_methods(u, cfg, req) if m in missing})
        cfg = dict(cfg, length_scale=assessment_v1.length_scale(units), method_evidence=prices, _locked=locked,
                   unpriced_methods=used_missing, treatments={m:v for m,v in cfg["treatments"].items() if m not in missing})
    path_metadata = {}
    natural_all = [
        build_natural_paths(u, h, req.decay_model, cfg, freeze_non_pci=req.freeze_non_pci, metadata=path_metadata)
        for u in units
    ]
    # Treatments return a fresh series. Untreated units share their read-only paths.
    current_series = natural_all.copy()
    eligible_idx = [i for i, u in enumerate(units) if _is_eligible_asphalt(u)]

    # Track per-unit intervention assignment: unit_idx -> (t, method_id, cost_yuan)
    assignments: dict[int, tuple[int, str, float]] = {}
    year_thresholds: list[dict] = []
    year_additional_budget: list[float | Literal["infeasible"] | None] = [None] * h
    year_sections_count: list[int] = [0] * h
    solver_status = "deterministic_rolling"
    mip_gap: float | None = 0.0
    safety_remaining = None if total_cap is None else total_cap * req.safety_budget_cap_ratio

    from .action_paths_v1 import actions, amount
    funding = {}
    timeline = {}
    joint = req.mode == "target_inversion" and getattr(req, "funding_basis", None) in ("minimum", "capped")
    if req.mode == "unified_milp" or joint:
        if joint:
            from . import inverse_funding
            assignments, funding = inverse_funding.solve(units, eligible_idx, natural_all, cfg, req, annual_caps)
            if funding["funding_status"] == "minimum_verified":
                solver_status = "certified"
            elif funding["funding_status"] == "feasible_bound":
                mip_gap = funding["funding_gap_yuan"] / max(1., amount(assignments))
        else:
            assignments, solver_status, mip_gap = _solve_unified_milp(
                units, eligible_idx, natural_all, cfg, req, total_cap, annual_caps, incumbent=incumbent, locked=locked,
            )
        for i,t,m,bill in actions(assignments):
            timeline.setdefault(i,{})[t] = (t,m,bill)
            current_series[i] = treated_component_series(
                current_series[i], t, cfg["treatments"][m], h,
                req.decay_model, req.post_decay_mode, cfg, req.life_case, req.freeze_non_pci,
            )
        for t in range(h):
            chosen_t = [i for i, calendar in timeline.items() if t in calendar]
            runs_t = _group_contiguous_runs(
                units, chosen_t, {i: timeline[i][t][1] for i in chosen_t}, cfg,
                enforce_min_length=False,
            )
            year_sections_count[t] = len(runs_t)
            year_thresholds.append({"mode": req.mode, "trigger_pci": None,
                                    "summary": "逐年可评里程目标联合反求" if joint else "多期连片优化"})
    elif req.mode == "gradient_remediation":
        sched = _gradient_schedule(req, cfg)
        from . import gradient
        cutoff = getattr(req, "gradient_pqi_cutoff", None)
        opening = gradient.opening_stock(units, cutoff) if cutoff is not None else set()
        spent_total = 0.0
        for t in range(h):
            rule = sched[t]
            trig_pci = float(rule["trigger_pci"])
            dbl_pci = float(rule["double_rehab_pci"])
            sng_pci = float(rule["single_rehab_pci"])
            cand_ids: list[int] = []
            cand_methods: dict[int, str] = {}
            cand_prios: dict[int, tuple] = {}
            for i in eligible_idx if cutoff is None else ():
                if i in assignments:
                    continue
                pci_v = current_series[i]["pci"][t]
                rqi_v = current_series[i]["rqi"][t]
                rdi_v = current_series[i]["rdi"][t]
                if pci_v is None or not isfinite(pci_v):
                    continue
                if pci_v <= trig_pci or units[i].safety_recheck:
                    m = select_method_for_state(
                        units[i], pci_v, rqi_v, rdi_v, cfg, req,
                        double_rehab_pci=dbl_pci, single_rehab_pci=sng_pci,
                    )
                    if m:
                        cand_ids.append(i)
                        cand_methods[i] = m
                        cand_prios[i] = (1 if units[i].safety_recheck else 0, -pci_v)
            rem_tot = (total_cap - spent_total) if total_cap is not None else None
            if cutoff is not None:
                sel_m, sel_c, n_sec, details = gradient.select(
                    units, eligible_idx, current_series, assignments, cfg, req, t, opening,
                    annual_caps[t], rem_tot, safety_remaining)
            else:
                sel_m, sel_c, n_sec = _pack_year_selection(
                    units, cand_ids, cand_methods, cand_prios, cfg, req, annual_caps[t], rem_tot,
                    safety_remaining,
                )
            if safety_remaining is not None:
                safety_remaining = max(0.0, safety_remaining - _safety_spend(units, sel_m, sel_c, cfg))
            year_sections_count[t] = n_sec
            for i, m in sel_m.items():
                assignments[i] = (t, m, sel_c[i])
                spent_total += sel_c[i]
                current_series[i] = treated_component_series(
                    natural_all[i], t, cfg["treatments"][m], h,
                    req.decay_model, req.post_decay_mode, cfg, req.life_case, req.freeze_non_pci,
                )
            if cutoff is not None:
                details["poor_remaining_m"] = fsum(
                    u.length_m for i, u in enumerate(units) if not u.quarantined and u.input_mode != "pci_fallback"
                    and (v := _pqi_at(u, current_series[i], t, cfg)) is not None and v < cutoff)
                year_thresholds.append(details)
                continue
            year_thresholds.append({
                "mode": "gradient_remediation",
                "trigger_pci": trig_pci,
                "double_rehab_pci": dbl_pci,
                "single_rehab_pci": sng_pci,
                "summary": f"PCI≤{trig_pci:g}（双层≤{dbl_pci:g}/单层≤{sng_pci:g}）",
            })
    elif req.mode == "target_inversion":
        spent_total = 0.0
        for t in range(h):
            untreated = [i for i in eligible_idx if i not in assignments]
            rem_tot = (total_cap - spent_total) if total_cap is not None else None
            sel_m, sel_c, n_sec, inv_pci, add_need = _solve_target_inversion_year(
                units, untreated, natural_all, current_series, t, cfg, req, annual_caps[t], rem_tot,
                safety_remaining,
            )
            if safety_remaining is not None:
                safety_remaining = max(0.0, safety_remaining - _safety_spend(units, sel_m, sel_c, cfg))
            year_sections_count[t] = n_sec
            year_additional_budget[t] = add_need
            for i, m in sel_m.items():
                assignments[i] = (t, m, sel_c[i])
                spent_total += sel_c[i]
                current_series[i] = treated_component_series(
                    natural_all[i], t, cfg["treatments"][m], h,
                    req.decay_model, req.post_decay_mode, cfg, req.life_case, req.freeze_non_pci,
                )
            year_thresholds.append({
                "mode": "target_inversion",
                "trigger_pci": inv_pci,
                "summary": (f"反演阈值 PCI≤{inv_pci:g}" if inv_pci is not None else
                            "现有工程条件下无法达标" if add_need == "infeasible" else
                            "预算不足" if add_need > 0 else "可评里程无需追加处治"),
            })
    else:
        raise ValueError(f"未知规划模式: {req.mode}")

    # Assemble one row per unit with an identical schema at every horizon.
    unit_schedule: list[dict] = []
    post_pqi_by_year: list[list[float | None]] = [[] for _ in range(h)]

    for i, u in enumerate(units):
        area_val, area_est = unit_area_m2(u, cfg, req.lane_width_m)
        assigned = assignments.get(i)
        year_records: list[dict] = []
        tot_treated_m = 0.0
        tot_spend = 0.0
        prev_m = 0.0
        rehab_m = 0.0
        prev_yuan = 0.0
        rehab_yuan = 0.0
        l2_gaps = [key for key in u.l2_missing if not u.has_l2_evidence(key)]

        for t, y in enumerate(years):
            # Initial PCI before year-t work is either natural (if never treated before t)
            # or decayed from prior intervention (< t).
            action = timeline[i].get(t) if i in timeline else (assigned if assigned and assigned[0] == t else None)
            if assigned is not None and assigned[0] < t and not action:
                init_pci = current_series[i]["pci"][t]
                init_rqi = current_series[i]["rqi"][t]
                init_rdi = current_series[i]["rdi"][t]
            else:
                init_pci = natural_all[i]["pci"][t]
                init_rqi = natural_all[i]["rqi"][t]
                init_rdi = natural_all[i]["rdi"][t]

            demand_class = classify_theoretical_demand(u, init_pci, init_rqi, init_rdi, cfg)
            if (u.safety_recheck and demand_class == "无需养护"
                    and (assigned is None or assigned[0] >= t)):
                demand_class = "安全专项复核"
            if action is not None:
                m_id = action[1]
                m_spec = cfg["treatments"][m_id]
                action_name = m_spec["name"]
                cat = m_spec["category"]
                treated_m = float(u.length_m)
                cost_yuan = float(action[2])
                post_pci = current_series[i]["pci"][t]
                tot_treated_m += treated_m
                tot_spend += cost_yuan
                if cat == "rehabilitation":
                    rehab_m += treated_m
                    rehab_yuan += cost_yuan
                else:
                    prev_m += treated_m
                    prev_yuan += cost_yuan
                if not u.l2_verified:
                    l2_gaps.extend(key for key in m_spec.get("l2_required", []) if not u.has_l2_evidence(key))
            else:
                m_id = None
                cat = None
                has_demand = demand_class in ("结构性修复", "预防性养护", "安全专项复核")
                action_name = "未获资金安排" if has_demand else demand_class
                treated_m = 0.0
                cost_yuan = 0.0
                post_pci = init_pci

            comp_post = {k: current_series[i][k][t] for k in current_series[i]}
            post_pqi = compute_pqi(comp_post, u.pavement_type, u.highway_grade, cfg)
            # After intervention initial_pci already follows the new baseline. Keep
            # the parallel untreated trajectory anchored to the original inspection.
            natural = {k: path[t] for k, path in natural_all[i].items()}
            natural_pci = natural["pci"]
            natural_pqi = compute_pqi(natural, u.pavement_type, u.highway_grade, cfg)
            post_mqi = compute_mqi(post_pqi, u.sci_t, u.bci_t, u.tci_t, cfg,
                                   baseline_mqi=u.mqi_t, baseline_pqi=u.pqi_t)
            post_pqi_by_year[t].append(post_pqi)
            year_records.append({
                "year": y,
                "natural_pci": natural_pci if natural_pci is not None and isfinite(natural_pci) else None,
                "natural_pqi": natural_pqi if natural_pqi is not None and isfinite(natural_pqi) else None,
                "natural_pqi_bounds": list(pqi_bounds(natural, u.pavement_type, u.highway_grade, cfg))
                                      if natural_pqi is None and not u.quarantined else None,
                "post_pqi_bounds": list(pqi_bounds(comp_post, u.pavement_type, u.highway_grade, cfg))
                                   if post_pqi is None and not u.quarantined else None,
                "natural_sri": natural["sri"],
                "natural_pwi": natural["pwi"],
                "initial_pci": round(init_pci, 2) if init_pci is not None else None,
                "demand_class": demand_class,
                "method_id": m_id,
                "action_name": action_name,
                "action_category": cat,
                "treated_length_m": round(treated_m, 3 if cfg.get("assessment") else 2),
                "spend_yuan": round(cost_yuan, 2),
                "post_pci": round(post_pci, 2) if post_pci is not None else None,
                "post_pqi": round(post_pqi, 2) if post_pqi is not None else None,
                "post_mqi": round(post_mqi, 2) if post_mqi is not None else None,
                # Export the actual state behind each grade-specific formula without
                # adding columns to the six-column annual template blocks.
                "post_components": comp_post if post_pqi is not None else None,
            })
            if cfg.get("assessment") and m_id:
                year_records[-1].update(
                    recovery_assumption=cfg["method_evidence"][m_id]["recovery_basis"],
                    immediate_gain={k:round(comp_post[k]-v, 9) for k,v in natural.items()
                                    if v is not None and comp_post.get(k) is not None},
                    post_decay_source="observed_scenario" if m_spec.get("post_loss") else req.post_decay_mode)

        end_pqi = post_pqi_by_year[-1][-1]
        unfunded = any(r["action_name"] == "未获资金安排" for r in year_records)
        row_out = {
            "segment_id": u.segment_id,
            "route_id": u.route_id,
            "direction": u.direction,
            "lane": u.lane,
            "highway_grade": normalize_grade_label(u.highway_grade),
            "highway_grade_code": u.highway_grade,
            "grade_source": u.grade_source,
            "grade_note": INFERRED_GRADE_NOTE if u.grade_source == INFERRED_GRADE_SOURCE else None,
            "admin_class": classify_admin_road_class(u.route_id, u.highway_grade),
            "start_m": round(u.start_m, 3),
            "end_m": round(u.end_m, 3),
            "start_stake": format_stake(u.start_m),
            "end_stake": format_stake(u.end_m),
            "length_m": round(u.length_m, 3 if cfg.get("assessment") else 2),
            # Preserve the pricing basis. Round only display values and monetary cash flows.
            "area_m2": area_val,
            "area_estimated": area_est,
            "pavement_type": u.pavement_type,
            "raw_pavement_label": u.raw_pavement_label,
            "management_unit": u.management_unit or "未填管养单位",
            "baseline_mqi": round(u.mqi_t, 2) if u.mqi_t is not None and isfinite(u.mqi_t) else None,
            "baseline_sci": round(u.sci_t, 2) if u.sci_t is not None and isfinite(u.sci_t) else None,
            "baseline_pqi": round(u.pqi_t, 2) if u.pqi_t is not None and isfinite(u.pqi_t) else None,
            "baseline_pci": round(u.pci_t, 2) if u.pci_t is not None and isfinite(u.pci_t) else None,
            "baseline_rqi": round(u.rqi_t, 2) if u.rqi_t is not None and isfinite(u.rqi_t) else None,
            "baseline_rdi": round(u.rdi_t, 2) if u.rdi_t is not None and isfinite(u.rdi_t) else None,
            "baseline_sri": round(u.sri_t, 2) if u.sri_t is not None and isfinite(u.sri_t) else None,
            "baseline_pbi": round(u.pbi_t, 2) if u.pbi_t is not None and isfinite(u.pbi_t) else None,
            "baseline_pwi": round(u.pwi_t, 2) if u.pwi_t is not None and isfinite(u.pwi_t) else None,
            "baseline_bci": round(u.bci_t, 2) if u.bci_t is not None and isfinite(u.bci_t) else None,
            "baseline_tci": round(u.tci_t, 2) if u.tci_t is not None and isfinite(u.tci_t) else None,
            "safety_recheck": u.safety_recheck,
            "is_special": u.is_special,
            "quarantined": u.quarantined,
            "excluded_reason": (
                "quality_blocked" if u.quarantined else
                "cement_separate_audit" if u.pavement_type == "cement" else
                "structure_special_review" if u.is_special else
                "pavement_type_unknown" if u.pavement_type == "unknown" else
                "highway_grade_unknown" if u.highway_grade == "unknown" else None
            ),
            "scheduled_year": years[assigned[0]] if assigned is not None else None,
            "scheduled_method_id": assigned[1] if assigned is not None else None,
            "scheduled_method_name": cfg["treatments"][assigned[1]]["name"] if assigned is not None
                                     else "未获资金安排" if unfunded else year_records[-1]["action_name"],
            "total_treated_m": round(tot_treated_m, 3 if cfg.get("assessment") else 2),
            "total_spend_yuan": round(tot_spend, 2),
            "preventive_treated_m": round(prev_m, 3 if cfg.get("assessment") else 2),
            "rehab_treated_m": round(rehab_m, 3 if cfg.get("assessment") else 2),
            "preventive_spend_yuan": round(prev_yuan, 2),
            "rehab_spend_yuan": round(rehab_yuan, 2),
            "end_pqi_grade": pqi_grade_label(end_pqi),
            "l2_verified": u.l2_verified and not l2_gaps,
            "l2_missing": list(dict.fromkeys(l2_gaps)),
            "yearly": year_records,
        }
        # Test the original precision. Rounding 74.999 to 75.00 must not clear the warning.
        status, review_years = _safety_review(row_out | {"baseline_sri": u.sri_t, "baseline_pwi": u.pwi_t})
        row_out.update(safety_status=status, safety_review_required=status in (_SPECIAL_REVIEW, _SKID_REVIEW),
                       safety_review_years=review_years,
                       skid_review_limit=_skid_limits().get((u.pavement_type, normalize_grade_code(u.highway_grade))))
        unit_schedule.append(row_out)

    runs_by_year = {}
    for t, year in enumerate(years):
        methods = {i:m for i,k,m,_ in actions(assignments) if k == t}
        runs = _group_contiguous_runs(units, list(methods), methods, cfg, enforce_min_length=False)
        if len(runs) != year_sections_count[t]:
            raise ValueError("施工段计数与求解结果不一致。")
        runs_by_year[year] = runs
    length_exceptions = attach_evidence(unit_schedule, units, cfg, req, runs_by_year)

    # Assemble yearly control panel and per-group assessments.
    yearly_panel: list[dict] = []
    group_assessments: list[dict] = []
    for t, y in enumerate(years):
        overall, grp_rows = evaluate_year_kpis(
            units, post_pqi_by_year[t], cfg,
            custom_target_rate=req.target_rate_pct, custom_target_mean=req.target_mean_pqi,
        )
        for gr in grp_rows:
            group_assessments.append({"year": y, **gr})
        t_km = sum(r["yearly"][t]["treated_length_m"] for r in unit_schedule) / 1000.0
        p_km = sum(r["yearly"][t]["treated_length_m"] for r in unit_schedule if r["yearly"][t]["action_category"] == "preventive") / 1000.0
        r_km = sum(r["yearly"][t]["treated_length_m"] for r in unit_schedule if r["yearly"][t]["action_category"] == "rehabilitation") / 1000.0
        t_yuan = sum(r["yearly"][t]["spend_yuan"] for r in unit_schedule)
        p_yuan = sum(r["yearly"][t]["spend_yuan"] for r in unit_schedule if r["yearly"][t]["action_category"] == "preventive")
        r_yuan = sum(r["yearly"][t]["spend_yuan"] for r in unit_schedule if r["yearly"][t]["action_category"] == "rehabilitation")
        yearly_panel.append({
            "year": y,
            "cap_yuan": annual_caps[t],
            "threshold_summary": year_thresholds[t]["summary"],
            **{k: v for k, v in year_thresholds[t].items() if k == "trigger_pqi" or k.startswith("poor_")},
            "trigger_pci": year_thresholds[t].get("trigger_pci"),
            "sections": year_sections_count[t],
            "treated_units": sum(1 for r in unit_schedule if r["yearly"][t]["treated_length_m"] > 0),
            "treated_km": round(t_km, 3),
            "preventive_km": round(p_km, 3),
            "rehab_km": round(r_km, 3),
            "spend_yuan": round(t_yuan, 2),
            "spend_wan_yuan": round(t_yuan / 10000.0, 4),
            "preventive_wan_yuan": round(p_yuan / 10000.0, 4),
            "rehab_wan_yuan": round(r_yuan / 10000.0, 4),
            "additional_budget_needed_yuan": year_additional_budget[t],
            **overall,
        })

    if joint:
        inverse_funding.verify_annual_floors(funding, units, post_pqi_by_year, cfg, req, yearly_panel)
    if cfg.get("assessment"):
        assessment_v1.attach_receipt(units, unit_schedule, post_pqi_by_year, cfg, req, yearly_panel, funding,
                                     length_exceptions=length_exceptions)
    admin_sum = build_admin_summary(unit_schedule, h)
    total_spend = round(sum(y["spend_yuan"] for y in yearly_panel), 2)
    total_km = round(fsum(r["total_treated_m"] for r in unit_schedule) / 1000, 3)
    total_sections = sum(y["sections"] for y in yearly_panel)

    forecast_models = sorted({u.forecast_model for u in units if u.forecast_model})
    safety_counts = safety_status_counts(unit_schedule)
    metadata = dict(cfg["metadata"]) | {
        **path_metadata,
        **funding,
        **network_scope(units),
        **financial_summary(yearly_panel, unit_schedule, cfg),
        "forecast_model": forecast_models[0] if len(forecast_models) == 1 else None,
        "pqi_weights": cfg["pqi_weights"],
        "mqi_weights": cfg["mqi_weights"],
        "grade_cutoffs": {normalize_grade_label(grade): float(spec["cutoff"])
                          for spec in cfg["kpi_targets"].values() for grade in spec["grades"]},
        "decision_version": "v4_1",
        "mode": req.mode,
        "decay_model": req.decay_model,
        "post_decay_mode": req.post_decay_mode,
        "allow_rehab": req.allow_rehab,
        "enforce_min_length": req.enforce_min_length,
        "include_setup_cost": req.include_setup_cost,
        "include_ancillary_cost": req.include_ancillary_cost,
        "annual_caps_yuan": annual_caps,
        "cost_basis": req.cost_basis,
        "total_units": len(units),
        "scope_inventory_units": sum(safety_counts.values()),
        "eligible_asphalt_units": len(eligible_idx),
        "cement_isolated_units": len({u.segment_id for u in units if u.pavement_type == "cement"}),
        "special_structure_units": len({u.segment_id for u in units if u.is_special}),
        "quarantined_units": len({u.segment_id for u in units if u.quarantined}),
        "safety_signal_units": len({u.segment_id for u in units if u.safety_recheck}),
        "safety_review_units": safety_counts[_SPECIAL_REVIEW] + safety_counts[_SKID_REVIEW],
        "safety_status_counts": safety_counts,
    }
    return RollingPlanResult(
        as_of_year=req.as_of_year,
        horizon_years=h,
        years=years,
        mode=req.mode,
        decay_model=req.decay_model,
        post_decay_mode=req.post_decay_mode,
        solver_status=solver_status,
        mip_gap=mip_gap,
        total_budget_yuan=total_cap,
        total_spend_yuan=total_spend,
        total_treated_km=total_km,
        scheduled_sections=total_sections,
        yearly_panel=yearly_panel,
        group_assessments=group_assessments,
        admin_summary=admin_sum,
        unit_schedule=unit_schedule,
        metadata=metadata,
    )


def _num(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if isfinite(val) else None
    text = str(val).strip()
    if not text or text == "-":
        return None
    try:
        v = float(text)
        return v if isfinite(v) else None
    except ValueError:
        return None


def load_template_workbook_units(xlsx_path: str | Path) -> list[UnifiedUnit]:
    """Read-only loader for workbooks matching /data/8、/决策设计模板.xlsx."""
    wb = openpyxl.load_workbook(str(xlsx_path), data_only=True, read_only=True)
    try:
        ws = wb.active
        mgmt_default = str(ws.title or "").strip() or "未填管养单位"
        rows_iter = ws.iter_rows(min_row=1, max_col=85, values_only=True)
        headers = next(rows_iter)
        col_idx = {}
        for idx, header in enumerate(headers):
            if header is not None:
                # The design area repeats MQI/SCI. The first occurrence is the measured baseline.
                col_idx.setdefault(str(header).strip(), idx)

        def get(row, name, fallback_idx=None):
            idx = col_idx.get(name, fallback_idx)
            if idx is None or idx >= len(row):
                return None
            return row[idx]

        # Fixed fallback column positions matching 决策设计模板.xlsx (0-based):
        # A=0, B=1, C=2, D=3, E=4, F=5, G=6, H=7(MQI), I=8(SCI), J=9(PQI), K=10(PCI)
        # BU=72(RQI), BV=73(RDI), BW=74(PBI), BX=75(PWI), BZ=77(SCI), CA=78(BCI), CB=79(TCI)
        units: list[UnifiedUnit] = []
        running_m: dict[tuple[str, str], float] = defaultdict(float)
        for row_num, row in enumerate(rows_iter, start=2):
            route = get(row, "路线编号", 0)
            if route is None or str(route).strip() == "":
                continue
            route_id = str(route).strip()
            direction = str(get(row, "路幅", 1) or "上行").strip()
            grade_cell = get(row, "公路等级", 2)
            grade_raw = str(grade_cell).strip() if grade_cell is not None else ""
            grade = normalize_grade_code(grade_raw)
            invalid_grade = grade == "unknown" and grade_raw.casefold() not in MISSING_GRADE_LABELS
            length_m = _num(get(row, "路段长度（m）", 5)) or 0.0
            if length_m <= 0:
                continue
            s_raw = get(row, "起点桩号", 3)
            e_raw = get(row, "终点桩号", 4)
            # In the reference workbook, K0+000..K0+001 stores km numbers in integer cells (0, 1, 2...).
            if isinstance(s_raw, (int, float)) and isinstance(e_raw, (int, float)) and e_raw - s_raw <= 5 and length_m >= 50:
                start_m = float(s_raw) * 1000.0
                end_m = start_m + length_m
            else:
                start_m = parse_stake_m(s_raw, running_m[(route_id, direction)])
                end_m = parse_stake_m(e_raw, (start_m or 0.0) + length_m)
                if start_m is None:
                    start_m = running_m[(route_id, direction)]
                if end_m is None or end_m <= start_m:
                    end_m = start_m + length_m
            running_m[(route_id, direction)] = end_m
            pave_raw = str(get(row, "路面类型", 6) or "unknown").strip()
            units.append(UnifiedUnit(
                segment_id=f"{route_id}_{direction}_R{row_num:04d}",
                route_id=route_id,
                direction=direction,
                lane="1",
                highway_grade=grade,
                grade_source="invalid" if invalid_grade else None,
                grade_context=Path(xlsx_path).name,
                start_m=float(start_m),
                end_m=float(end_m),
                length_m=float(length_m),
                pavement_type=normalize_pavement_type(pave_raw),
                raw_pavement_label=pave_raw,
                management_unit=mgmt_default,
                mqi_t=_num(get(row, "MQI", 7)),
                sci_t=_num(get(row, "SCI", 8)) if _num(get(row, "SCI", 8)) is not None else _num(row[77] if len(row) > 77 else None),
                pqi_t=_num(get(row, "PQI", 9)),
                pci_t=_num(get(row, "PCI", 10)),
                rqi_t=_num(row[72] if len(row) > 72 else None),
                rdi_t=_num(row[73] if len(row) > 73 else None),
                pbi_t=_num(row[74] if len(row) > 74 else None),
                sri_t=_num(get(row, "SRI")),
                pwi_t=_num(get(row, "PWI", None if col_idx.get("SRI") == 75 else 75)),
                bci_t=_num(row[78] if len(row) > 78 else None),
                tci_t=_num(row[79] if len(row) > 79 else None),
            ))
        return units
    finally:
        wb.close()
