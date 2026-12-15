"""Deterministic parsers for stake numbers, intervals, structure layers, and maintenance annotations."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

CHAINAGE_KEYWORDS = ("长链", "短链", "断链")


@dataclass(frozen=True)
class StakeParseResult:
    meters: float | None
    raw_value: str | None
    prefix: str | None
    has_chainage_flag: bool
    chainage_note: str | None
    parse_error: str | None


@dataclass(frozen=True)
class IntervalParseResult:
    start_m: float | None
    end_m: float | None
    raw_start: str | None
    raw_end: str | None
    computed_length_m: float | None
    reported_length_m: float | None
    is_reversed_raw: bool
    is_zero_length: bool
    has_length_mismatch: bool
    has_chainage_flag: bool
    anomaly_flags: tuple[str, ...]


@dataclass(frozen=True)
class ParsedSubLayer:
    sublayer_index: int
    raw_text: str
    thickness_cm: float | None
    material_code: str
    standard_material_name: str
    material_family: str
    gradation: str | None
    is_modified_binder: bool
    modifier_or_binder_detail: str | None
    review_status: str


@dataclass(frozen=True)
class ParsedMaintenanceItem:
    token_index: int
    raw_full_text: str
    raw_token: str
    reported_year: int | None
    raw_measure_name: str
    treatment_id: str
    standard_treatment_name: str
    preliminary_category: str
    process_type: str
    thickness_cm: float | None
    material_family: str | None
    gradation_code: str | None
    nominal_max_aggregate_mm: int | None
    variant_code: str | None
    aggregate_special: str | None
    review_status: str
    parse_note: str | None


def parse_stake_to_meters(raw_val: Any) -> StakeParseResult:
    """Parse highway stake notation (e.g. 'K52+373', 'ZK10+050.5', 52373, '52373.0') into meters."""
    if raw_val is None or isinstance(raw_val, bool):
        return StakeParseResult(None, None, None, False, None, None)

    raw_str = str(raw_val).strip()
    if raw_str == "":
        return StakeParseResult(None, raw_str, None, False, None, None)

    has_chain = any(kw in raw_str for kw in CHAINAGE_KEYWORDS)
    chain_note: str | None = None
    cleaned = raw_str
    if has_chain:
        m_ch = re.search(r"[（(]([^）)]*(?:长链|短链|断链)[^）)]*)[）)]", raw_str)
        chain_note = m_ch.group(1) if m_ch else "chainage_marker_present"
        cleaned = re.sub(r"[（(][^）)]*[）)]", "", cleaned).strip()

    # Pure numeric (int/float or numeric string with optional commas)
    if isinstance(raw_val, (int, float)):
        return StakeParseResult(float(raw_val), raw_str, None, has_chain, chain_note, None)

    num_candidate = cleaned.replace(",", "")
    try:
        val_m = float(num_candidate)
        return StakeParseResult(val_m, raw_str, None, has_chain, chain_note, None)
    except ValueError:
        pass

    # Standard K/ZK/YK km+m pattern: e.g. K52+373, ZK307+683.5, K0+000
    m = re.fullmatch(r"([A-Za-z]*K)\s*(\d+)\s*\+\s*(\d+(?:\.\d+)?)", cleaned, flags=re.IGNORECASE)
    if m:
        prefix = m.group(1).upper()
        km = int(m.group(2))
        offset_m = float(m.group(3))
        meters = km * 1000.0 + offset_m
        err = "offset_ge_1000m_possible_chainage" if offset_m >= 1000.0 else None
        return StakeParseResult(meters, raw_str, prefix, has_chain or (offset_m >= 1000.0), chain_note, err)

    return StakeParseResult(None, raw_str, None, has_chain, chain_note, f"unparseable_stake:{raw_str}")


def normalize_stake_interval(
    raw_start: Any,
    raw_end: Any,
    reported_length_m: float | None = None,
    length_tol_m: float = 1.0,
) -> IntervalParseResult:
    """Parse start/end stakes, enforce ascending numeric [start_m, end_m) bounds, and flag anomalies."""
    p_s = parse_stake_to_meters(raw_start)
    p_e = parse_stake_to_meters(raw_end)

    flags: list[str] = []
    if p_s.parse_error:
        flags.append(p_s.parse_error)
    if p_e.parse_error:
        flags.append(p_e.parse_error)
    if p_s.has_chainage_flag or p_e.has_chainage_flag:
        flags.append("chainage_flag")

    if p_s.meters is None or p_e.meters is None:
        return IntervalParseResult(
            start_m=p_s.meters,
            end_m=p_e.meters,
            raw_start=p_s.raw_value,
            raw_end=p_e.raw_value,
            computed_length_m=None,
            reported_length_m=reported_length_m,
            is_reversed_raw=False,
            is_zero_length=False,
            has_length_mismatch=False,
            has_chainage_flag=p_s.has_chainage_flag or p_e.has_chainage_flag,
            anomaly_flags=tuple(flags),
        )

    is_rev = p_e.meters < p_s.meters
    is_zero = abs(p_e.meters - p_s.meters) < 1e-9
    if is_rev:
        flags.append("reversed_stake_bounds_normalized")
    if is_zero:
        flags.append("zero_length_interval")

    s_norm = min(p_s.meters, p_e.meters)
    e_norm = max(p_s.meters, p_e.meters)
    comp_len = round(e_norm - s_norm, 6)

    has_mismatch = False
    if reported_length_m is not None and abs(comp_len - reported_length_m) > length_tol_m:
        has_mismatch = True
        flags.append(f"length_mismatch:computed={comp_len},reported={reported_length_m}")

    return IntervalParseResult(
        start_m=s_norm,
        end_m=e_norm,
        raw_start=p_s.raw_value,
        raw_end=p_e.raw_value,
        computed_length_m=comp_len,
        reported_length_m=reported_length_m,
        is_reversed_raw=is_rev,
        is_zero_length=is_zero,
        has_length_mismatch=has_mismatch,
        has_chainage_flag=p_s.has_chainage_flag or p_e.has_chainage_flag,
        anomaly_flags=tuple(flags),
    )


def parse_layer_spec(raw_text: Any, material_patterns: list[dict[str, Any]]) -> list[ParsedSubLayer]:
    """Parse structural layer description (handling comma-separated compound sub-layers) into structured records."""
    if raw_text is None:
        return []
    full_str = str(raw_text).strip()
    if full_str == "":
        return []

    # Split compound sub-layers like '10cm级配碎石,36cm4~5%水泥稳定级配碎石' only when comma precedes a thickness/material
    parts = [p.strip() for p in re.split(r"[,，;；]+(?=\s*\d+(?:\.\d+)?\s*cm)", full_str, flags=re.IGNORECASE) if p.strip()]
    if not parts:
        parts = [full_str]

    results: list[ParsedSubLayer] = []
    for idx, part in enumerate(parts, 1):
        m_th = re.search(r"(\d+(?:\.\d+)?)\s*cm", part, flags=re.IGNORECASE)
        thickness_cm = float(m_th.group(1)) if m_th else None

        # Extract binder / modifier / cement dosage details
        mod_details: list[str] = []
        if "PG76-22" in part:
            mod_details.append("PG76-22")
        if "SBS" in part.upper():
            mod_details.append("SBS")
        if "改性" in part and "SBS" not in part.upper() and "PG76-22" not in part:
            mod_details.append("改性沥青")
        if "70#" in part:
            mod_details.append("70#普通沥青")
        m_cem = re.search(r"(\d+(?:\.\d+)?\s*[%~～\-—]+\s*\d+(?:\.\d+)?\s*%)", part)
        if m_cem:
            mod_details.append(f"水泥剂量:{m_cem.group(1).replace(' ', '')}")

        matched_rule: dict[str, Any] | None = None
        for pat in material_patterns:
            if re.search(pat["match_regex"], part, flags=re.IGNORECASE):
                matched_rule = pat
                break

        if matched_rule is not None:
            is_mod = bool(matched_rule.get("is_modified", False) or ("改性" in part) or ("SBS" in part.upper()) or ("PG76" in part.upper()))
            results.append(
                ParsedSubLayer(
                    sublayer_index=idx,
                    raw_text=part,
                    thickness_cm=thickness_cm,
                    material_code=matched_rule["code"],
                    standard_material_name=matched_rule["standard_name"],
                    material_family=matched_rule["material_family"],
                    gradation=matched_rule.get("gradation"),
                    is_modified_binder=is_mod,
                    modifier_or_binder_detail="|".join(mod_details) if mod_details else None,
                    review_status="approved",
                )
            )
        else:
            results.append(
                ParsedSubLayer(
                    sublayer_index=idx,
                    raw_text=part,
                    thickness_cm=thickness_cm,
                    material_code="MAT_PENDING_REVIEW",
                    standard_material_name=part,
                    material_family="unclassified",
                    gradation=None,
                    is_modified_binder=("改性" in part or "SBS" in part.upper()),
                    modifier_or_binder_detail="|".join(mod_details) if mod_details else None,
                    review_status="pending_review",
                )
            )

    return results


def build_treatment_alias_index(treatments_cfg: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build exact normalized alias lookup dictionary from standardization.yaml."""
    lookup: dict[str, dict[str, Any]] = {}
    for trt in treatments_cfg:
        for al in trt.get("aliases", []):
            raw_al = str(al["raw_alias"]).strip()
            norm_key = raw_al.replace("（", "(").replace("）", ")").replace(" ", "")
            entry = {
                "treatment_id": trt["treatment_id"],
                "standard_name": trt["standard_name"],
                "preliminary_category": trt["preliminary_category"],
                "process_type": trt["process_type"],
                "material_family": trt.get("material_family"),
                "variant_code": trt.get("variant_code"),
                "aggregate_special": trt.get("aggregate_special"),
                "review_status": trt.get("review_status", "pending_review"),
                "thickness_cm": al.get("thickness_cm"),
                "gradation_code": al.get("gradation_code", trt.get("gradation_code")),
                "nominal_max_aggregate_mm": al.get(
                    "nominal_max_aggregate_mm", trt.get("nominal_max_aggregate_mm")
                ),
                "note": trt.get("note"),
            }
            lookup[raw_al] = entry
            lookup[norm_key] = entry
    return lookup


def split_and_parse_maintenance_text(
    raw_text: Any,
    alias_lookup: dict[str, dict[str, Any]],
) -> list[ParsedMaintenanceItem]:
    """Split multi-year maintenance cell text and resolve each item against treatment dictionary."""
    if raw_text is None:
        return []
    full_str = str(raw_text).strip()
    if full_str == "":
        return []

    tokens = [t.strip() for t in re.split(r"[,，;；\n]+", full_str) if t.strip()]
    parsed_items: list[ParsedMaintenanceItem] = []

    for idx, tok in enumerate(tokens, 1):
        m_yr = re.match(r"^(\d{4})\s*年\s*(.+)$", tok)
        if m_yr:
            rep_year: int | None = int(m_yr.group(1))
            raw_measure = m_yr.group(2).strip()
        else:
            rep_year = None
            raw_measure = tok

        norm_measure = raw_measure.replace("（", "(").replace("）", ")").replace(" ", "")
        matched = alias_lookup.get(raw_measure) or alias_lookup.get(norm_measure)

        if matched is not None:
            parsed_items.append(
                ParsedMaintenanceItem(
                    token_index=idx,
                    raw_full_text=full_str,
                    raw_token=tok,
                    reported_year=rep_year,
                    raw_measure_name=raw_measure,
                    treatment_id=matched["treatment_id"],
                    standard_treatment_name=matched["standard_name"],
                    preliminary_category=matched["preliminary_category"],
                    process_type=matched["process_type"],
                    thickness_cm=matched["thickness_cm"],
                    material_family=matched["material_family"],
                    gradation_code=matched["gradation_code"],
                    nominal_max_aggregate_mm=matched["nominal_max_aggregate_mm"],
                    variant_code=matched["variant_code"],
                    aggregate_special=matched["aggregate_special"],
                    review_status=matched["review_status"],
                    parse_note=matched.get("note") if rep_year is not None else "missing_year_in_token",
                )
            )
        else:
            # Fallback regex extraction without guessing unstated process types
            m_th = re.search(r"(\d+(?:\.\d+)?)\s*cm", raw_measure, flags=re.IGNORECASE)
            th_cm = float(m_th.group(1)) if m_th else None
            m_grad = re.search(r"(GAC-\d+|AC-\d+|SMA-\d+|OGFC-\d+)", raw_measure, flags=re.IGNORECASE)
            grad = m_grad.group(1).upper() if m_grad else None
            agg_mm = int(grad.split("-")[1]) if grad and "-" in grad and grad.split("-")[1].isdigit() else None
            slug = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "_", raw_measure).strip("_")[:24]
            parsed_items.append(
                ParsedMaintenanceItem(
                    token_index=idx,
                    raw_full_text=full_str,
                    raw_token=tok,
                    reported_year=rep_year,
                    raw_measure_name=raw_measure,
                    treatment_id=f"TRT_PENDING_{slug}",
                    standard_treatment_name=raw_measure,
                    preliminary_category="pending_review",
                    process_type="unknown_pending_review",
                    thickness_cm=th_cm,
                    material_family=None,
                    gradation_code=grad,
                    nominal_max_aggregate_mm=agg_mm,
                    variant_code=None,
                    aggregate_special=None,
                    review_status="pending_review",
                    parse_note="unrecognized_treatment_entered_pending_review",
                )
            )

    return parsed_items
