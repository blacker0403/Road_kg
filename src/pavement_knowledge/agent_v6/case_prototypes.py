"""Read-only, descriptive prototypes. Quantiles are over the cohort, never its preview."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re

import duckdb

from .domain_adapter import DomainResult
from .guardrails import untrusted_source

_DATABASE = Path(__file__).resolve().parents[3] / "databases/pavement_knowledge.duckdb"
_CASE_SNAPSHOT = Path(__file__).resolve().parents[3] / "data/processed/maintenance_cases.parquet"
_QUANTILES = ("pre_pci_standard", "observed_pci_delta", "observed_pqi_delta")
_LOCAL = ("route_display_name", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
          "primary_source_record_id", "primary_source_locator", "source_record_ids_json", "summary_text")
_KM_BLOCK = re.compile(r"^([A-Z0-9_]+)_KM(\d{1,5})$")


def _representative(row):
    original = row["source_case_id"]
    row["case_id"] = "case_" + sha256(original.encode()).hexdigest()[:16]
    pci = row["pre_pci_standard"]
    if pci is None:
        row["pre_pci_band"] = None
    else:
        lo = min(90, int(pci // 10) * 10)
        row["pre_pci_band"] = f"[{lo},{lo+10}" + ("]" if lo == 90 else ")")
    if row.get("summary_text"):
        row["summary_text"] = untrusted_source(row["summary_text"], row["case_id"], "descriptive_case")
    return row


def search_historical_cases(*, duckdb_path=None, case_snapshot=False, treatment_id=None, pavement_type="asphalt",
                            structure_category=None, pre_pci_min=None, pre_pci_max=None,
                            case_level="parent_corridor_case", as_of_year=None, exclude_route_id=None,
                            exclude_spatial_block_id=None, include_lower_grade=False, top_k=5):
    """Exclude routes first, then blocks, so their reported counts never double count a case."""
    conditions, params = ["pre_pavement_type = ?"], [pavement_type]
    for predicate, value in (("case_level = ?", None if case_level == "all" else case_level),
                             ("treatment_id = ?", treatment_id), ("pre_structure_category = ?", structure_category),
                             ("pre_pci_standard >= ?", pre_pci_min), ("pre_pci_standard <= ?", pre_pci_max)):
        if value is not None:
            conditions.append(predicate)
            params.append(value)
    if as_of_year is not None:
        conditions.append("after_eval_year IS NOT NULL AND after_eval_year <= ? AND decision_cutoff_year <= ?")
        params.extend([as_of_year, as_of_year])
    if not 1 <= top_k <= 15 or (pre_pci_min is not None and pre_pci_max is not None and pre_pci_min > pre_pci_max):
        raise ValueError("请核对样本数与 PCI 范围")
    try:
        # The closed scenario has no connection to the inspection database.
        # Its sole relation is the standalone, read-only historical case snapshot.
        with closing(duckdb.connect(":memory:") if case_snapshot else
                     duckdb.connect(str(duckdb_path or _DATABASE), read_only=True)) as db:
            if case_snapshot:
                db.read_parquet(str(_CASE_SNAPSHOT)).create_view("maintenance_cases")
            columns = {r[0] for r in db.execute("DESCRIBE maintenance_cases").fetchall()}
            if not include_lower_grade:
                conditions.append("case_quality_grade = 'B'")
                if "eligible_for_formal_recommendation_retrieval" in columns:
                    conditions.append("eligible_for_formal_recommendation_retrieval IS TRUE")
            excluded = {}
            for label, column, value in (("route", "route_id", exclude_route_id),
                                         ("block", "spatial_eval_block_id", exclude_spatial_block_id)):
                key = f"excluded_{label}_count"
                excluded[key] = 0
                if value is not None:
                    where = " AND ".join(conditions)
                    km_match = _KM_BLOCK.fullmatch(value) if label == "block" else None
                    if km_match and {"route_id", "start_stake_m", "end_stake_m"} <= columns:
                        rid, km = km_match[1], int(km_match[2])
                        lo, hi = km * 1000.0, (km + 1) * 1000.0
                        excluded[key] = db.execute(
                            f"SELECT count(*) FROM maintenance_cases WHERE {where} "
                            f"AND ({column} IS NULL OR {column} = ? OR (route_id = ? AND start_stake_m < ? AND end_stake_m > ?))",
                            [*params, value, rid, hi, lo]).fetchone()[0]
                        conditions.append(
                            f"({column} IS NOT NULL AND {column} <> ? AND NOT (route_id = ? AND start_stake_m < ? AND end_stake_m > ?))")
                        params.extend([value, rid, hi, lo])
                    else:
                        excluded[key] = db.execute(f"SELECT count(*) FROM maintenance_cases WHERE {where} "
                                                   f"AND ({column} IS NULL OR {column} = ?)", [*params, value]).fetchone()[0]
                        conditions.append(f"({column} IS NOT NULL AND {column} <> ?)")
                        params.append(value)
            cohort = " FROM maintenance_cases WHERE " + " AND ".join(conditions)
            grades = dict(db.execute("SELECT case_quality_grade, count(*)" + cohort +
                                     " GROUP BY 1 ORDER BY 1", params).fetchall())
            causal_trunc = as_of_year is not None and "re_maintenance_year" in columns
            trunc_expr = ("CASE WHEN re_maintenance_year IS NOT NULL AND re_maintenance_year > ? "
                          "THEN 'right_censored_at_as_of_year' ELSE truncation_status END"
                          if causal_trunc else "truncation_status")
            trunc_params = [as_of_year] if causal_trunc else []
            quantiles = ", ".join(f"quantile_cont({c}, [0.25,0.5,0.75])" for c in _QUANTILES)
            n, parents, units, available, censored, *qs = db.execute(f"""
                SELECT count(*), count(*) FILTER (WHERE case_level='parent_corridor_case'),
                       count(*) FILTER (WHERE case_level='unit_subcase'), count(observed_pci_delta),
                       count(*) FILTER (WHERE starts_with({trunc_expr},'right_censored')), """
                + quantiles + cohort, [*trunc_params, *params]).fetchone()
            # Closest to the cohort's median pre-state; outcome is not a ranking criterion.
            fields = ["case_id AS source_case_id", "case_level", "treatment_id", "decision_cutoff_year",
                      "after_eval_year", "pre_structure_category", "pre_pci_standard", "observed_pci_delta",
                      "observed_pqi_delta", "case_quality_grade", f"{trunc_expr} AS truncation_status", "route_id",
                      "spatial_eval_block_id", *(k for k in _LOCAL if k in columns)]
            result = db.execute("SELECT " + ", ".join(fields) + cohort +
                                " ORDER BY abs(pre_pci_standard - ?) NULLS LAST, case_id LIMIT ?",
                                [*trunc_params, *params, qs[0][1] if qs[0] else None, top_k])
            keys = [col[0] for col in result.description]
            rows = [_representative(dict(zip(keys, r, strict=True))) for r in result.fetchall()]
            if case_snapshot:
                for row in rows:
                    for key in (*_LOCAL, "route_id", "spatial_eval_block_id", "source_case_id"):
                        row.pop(key, None)
    except duckdb.Error as exc:
        raise ValueError("历史案例只读库不可用或字段不完整") from exc

    metrics = dict(cohort_total=n, parent_corridor_count=parents, unit_subcase_count=units, grade_counts=grades,
                   delta_available_count=available, right_censored_ratio=censored/n if n else None,
                   as_of_year=as_of_year, **excluded, is_causal_effect_claimed=False,
                   is_confirmed_contract_assumed=False, historical_adoption_not_normative_applicability=True)
    for key, values in zip(("pre_pci", "observed_pci_delta", "observed_pqi_delta"), qs, strict=True):
        metrics[key + "_quantiles"] = dict(zip(("p25", "p50", "p75"), values or [None]*3, strict=True))
    issues = [dict(code="small_sample_cohort", message=f"仅 {n} 个匹配样本，请结合分布复核。")] if 0 < n < 5 else []
    return DomainResult(rows, metrics, knowledge_kind="descriptive_case", issues=issues)
