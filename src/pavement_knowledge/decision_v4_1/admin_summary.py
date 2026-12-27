"""Administrative reporting summary matching the engineering decision template (CK:DB)."""
from collections import defaultdict
import re

from . import validate_horizon

GRADE_ORDER = ("高速公路", "一级公路", "二级公路", "三级公路", "四级公路", "等外公路", "等级待核")
GRADE_LABELS = {
    "expressway": "高速公路",
    "class_1": "一级公路",
    "class_2": "二级公路",
    "class_3": "三级公路",
    "class_4": "四级公路",
    "substandard": "等外公路",
    "高速公路": "高速公路",
    "一级公路": "一级公路",
    "二级公路": "二级公路",
    "三级公路": "三级公路",
    "四级公路": "四级公路",
    "等外公路": "等外公路",
}
ADMIN_CLASS_ORDER = ("高速公路", "国道", "省道", "县乡及其他")


def normalize_grade_label(grade: str | None) -> str:
    if not grade:
        return "等级待核"
    text = str(grade).strip()
    if text in GRADE_LABELS:
        return GRADE_LABELS[text]
    for key, label in GRADE_LABELS.items():
        if key in text:
            return label
    return "等级待核"


def classify_admin_road_class(route_id: str | None, grade: str | None) -> str:
    grade_label = normalize_grade_label(grade)
    if grade_label == "高速公路":
        return "高速公路"
    code = re.sub(r"[^A-Za-z0-9]", "", str(route_id or "")).upper()
    if code.startswith("G"):
        return "国道"
    if code.startswith("S"):
        return "省道"
    return "县乡及其他"


def _empty_bucket() -> dict:
    return {
        "total_length_m": 0.0,
        "treated_length_m": 0.0,
        "preventive_length_m": 0.0,
        "rehab_length_m": 0.0,
        "spend_yuan": 0.0,
        "preventive_yuan": 0.0,
        "rehab_yuan": 0.0,
        "treated_units": 0,
        "total_units": 0,
    }


def _add_bucket(target: dict, source: dict) -> None:
    for key in target:
        target[key] += source[key]


def _finalize_bucket(bucket: dict) -> dict:
    total_km = bucket["total_length_m"] / 1000.0
    treated_km = bucket["treated_length_m"] / 1000.0
    coverage = (100.0 * treated_km / total_km) if total_km > 0 else 0.0
    return {
        "total_units": int(bucket["total_units"]),
        "treated_units": int(bucket["treated_units"]),
        "total_km": round(total_km, 3),
        "treated_km": round(treated_km, 3),
        "coverage_pct": round(coverage, 2),
        "preventive_km": round(bucket["preventive_length_m"] / 1000.0, 3),
        "rehab_km": round(bucket["rehab_length_m"] / 1000.0, 3),
        "spend_wan_yuan": round(bucket["spend_yuan"] / 10000.0, 4),
        "preventive_wan_yuan": round(bucket["preventive_yuan"] / 10000.0, 4),
        "rehab_wan_yuan": round(bucket["rehab_yuan"] / 10000.0, 4),
        "spend_yuan": round(bucket["spend_yuan"], 2),
    }


def build_admin_summary(unit_rows: list[dict], horizon_years: int) -> dict:
    """Aggregate a planning horizon by 管养单位 × 行政类别 × 公路等级."""
    horizon_years = validate_horizon(horizon_years)
    cells: dict[tuple[str, str, str], dict] = defaultdict(_empty_bucket)
    units_seen: set[str] = set()
    for row in unit_rows:
        unit_name = str(row.get("management_unit") or "未填管养单位")
        units_seen.add(unit_name)
        grade_label = normalize_grade_label(row.get("highway_grade"))
        admin_class = classify_admin_road_class(row.get("route_id"), grade_label)
        bucket = cells[(unit_name, admin_class, grade_label)]
        length_m = float(row.get("length_m") or 0.0)
        bucket["total_length_m"] += max(0.0, length_m)
        bucket["total_units"] += 1

        treated_m = float(row.get("total_treated_m") or 0.0)
        spend_yuan = float(row.get("total_spend_yuan") or 0.0)
        prev_m = float(row.get("preventive_treated_m") or 0.0)
        rehab_m = float(row.get("rehab_treated_m") or 0.0)
        prev_yuan = float(row.get("preventive_spend_yuan") or 0.0)
        rehab_yuan = float(row.get("rehab_spend_yuan") or 0.0)
        if treated_m > 0 or spend_yuan > 0:
            bucket["treated_units"] += 1
            bucket["treated_length_m"] += treated_m
            bucket["spend_yuan"] += spend_yuan
            bucket["preventive_length_m"] += prev_m
            bucket["rehab_length_m"] += rehab_m
            bucket["preventive_yuan"] += prev_yuan
            bucket["rehab_yuan"] += rehab_yuan

    sorted_units = sorted(units_seen)
    detail_rows: list[dict] = []
    pivot_rows: list[dict] = []
    class_totals: dict[str, dict] = defaultdict(_empty_bucket)
    grand_bucket = _empty_bucket()

    for unit_name in sorted_units:
        unit_total = _empty_bucket()
        unit_grade_totals: dict[str, dict] = defaultdict(_empty_bucket)
        present_classes = [
            cls for cls in ADMIN_CLASS_ORDER
            if any((unit_name, cls, g) in cells for g in GRADE_ORDER)
        ]
        for admin_class in present_classes:
            cls_total = _empty_bucket()
            by_grade = {}
            for grade_label in GRADE_ORDER:
                key = (unit_name, admin_class, grade_label)
                if key not in cells:
                    continue
                bucket = cells[key]
                fin = _finalize_bucket(bucket)
                detail_rows.append({
                    "management_unit": unit_name,
                    "admin_class": admin_class,
                    "highway_grade": grade_label,
                    **fin,
                })
                by_grade[grade_label] = fin
                _add_bucket(cls_total, bucket)
                _add_bucket(unit_grade_totals[grade_label], bucket)
            _add_bucket(unit_total, cls_total)
            _add_bucket(class_totals[admin_class], cls_total)
            pivot_rows.append({
                "row_type": "admin_class",
                "management_unit": unit_name,
                "admin_class": admin_class,
                "by_grade": by_grade,
                **_finalize_bucket(cls_total),
            })
        pivot_rows.append({
            "row_type": "unit_subtotal",
            "management_unit": unit_name,
            "admin_class": "合计",
            "by_grade": {g: _finalize_bucket(unit_grade_totals[g]) for g in GRADE_ORDER if g in unit_grade_totals},
            **_finalize_bucket(unit_total),
        })
        _add_bucket(grand_bucket, unit_total)

    class_summary = {
        cls: _finalize_bucket(class_totals[cls])
        for cls in ADMIN_CLASS_ORDER
        if cls in class_totals
    }
    return {
        "horizon_years": int(horizon_years),
        "horizon_label": f"{horizon_years}年总计",
        "grade_columns": [g for g in GRADE_ORDER if any(r["highway_grade"] == g for r in detail_rows)],
        "rows": detail_rows,
        "pivot_rows": pivot_rows,
        "by_admin_class": class_summary,
        "grand_total": _finalize_bucket(grand_bucket),
    }
