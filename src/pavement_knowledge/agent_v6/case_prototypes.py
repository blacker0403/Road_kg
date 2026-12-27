"""Read-only, descriptive prototypes. Quantiles are over the cohort, never its preview."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from typing import Literal

import duckdb

from ..agent_v5 import mounted_database
from .domain_adapter import DomainResult
from .guardrails import untrusted_source

_QUANTILES = ("pre_pci_standard", "observed_pci_delta", "observed_pqi_delta")
_LOCAL = ("route_display_name", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
          "primary_source_record_id", "primary_source_locator", "source_record_ids_json", "summary_text")
_KM_BLOCK = re.compile(r"^(.+)_KM(\d+)$")


def segment_exclusions(rows, route=None):
    """Bind both cohorts to the surveyed route and the local case library's kilometre key."""
    routes = {r["route"] for r in rows if r.get("route")}
    if len(routes) != 1 or route is not None and route not in routes:
        raise ValueError("无法唯一核实宿主路段的路线，不能解除历史案例排除范围")
    route = routes.pop()
    kilometres = {int(r["start_m"] // 1000) for r in rows if r.get("start_m") is not None}
    if len(kilometres) > 1:
        raise ValueError("宿主路段存在多个起点空间块，请核对路段位置")
    # The entire route is excluded even if this import has no chainage.
    return route, f"{route}_KM{kilometres.pop()}" if kilometres else None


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


def search_historical_cases(*, duckdb_path=None, treatment_id=None, pavement_type="asphalt",
                            structure_category=None, pre_pci_min=None, pre_pci_max=None,
                            case_level=None, as_of_year=None, exclude_route_id=None,
                            exclude_spatial_block_id=None, include_lower_grade=False, top_k=5,
                            local_cases_path: Path | None = None,
                            case_source: Literal["auto", "project_local", "reference_cohort"] = "auto"):
    """Prefer matching local pairs in auto mode. Never pool local observations with reviewed cases.

    The default grain is a local unit or, as before, a reference corridor.
    An explicit case_level is a filter in both sources.
    """
    if case_source not in ("auto", "project_local", "reference_cohort"):
        raise ValueError("未知的历史案例来源")
    if not 1 <= top_k <= 15 or (pre_pci_min is not None and pre_pci_max is not None and pre_pci_min > pre_pci_max):
        raise ValueError("请核对样本数与 PCI 范围")
    filters = dict(treatment_id=treatment_id, pavement_type=pavement_type, structure_category=structure_category,
                   pre_pci_min=pre_pci_min, pre_pci_max=pre_pci_max, case_level=case_level, as_of_year=as_of_year,
                   exclude_route_id=exclude_route_id, exclude_spatial_block_id=exclude_spatial_block_id,
                   include_lower_grade=include_lower_grade, top_k=top_k)
    local = None
    if case_source != "reference_cohort" and local_cases_path is not None:
        from pyarrow.parquet import read_table
        from .supplemental_tables import _bytes, _local

        # Read one regular file, never a user-supplied SQL expression, glob, or directory dataset.
        path = _local(Path(local_cases_path))
        if path.exists():
            try:
                local = read_table(BytesIO(_bytes(path)), use_threads=False)
            except (OSError, KeyError, ValueError) as exc:
                raise ValueError("项目案例文件不可用或格式错误") from exc
    if local is not None and local.num_rows:
        result = _cohort(duckdb_path=None, local=local, **filters)
        if result.rows or case_source == "project_local":
            result.metrics["case_source"] = "project_local"
            return result
    elif case_source == "project_local":
        result = _summary([], as_of_year, {}, dict(excluded_route_count=0, excluded_block_count=0))
        result.metrics["case_source"] = "project_local"
        return result
    result = _cohort(duckdb_path=duckdb_path, local=None, **filters)
    if local is not None or case_source == "reference_cohort":
        result.metrics["case_source"] = "reference_cohort"
    return result


def _reference_quality_filters(db, columns):
    """Apply H1 to each available survey endpoint at its own inspection-year grain."""
    pairs = [(f"{phase}_{metric}_inspection_id", f"{phase}_eval_year")
             for phase in ("before", "after") for metric in ("pqi", "pci")]
    pairs = [(key, year) for key, year in pairs if {key, year} <= columns]
    if not pairs:
        return []
    import pyarrow as pa
    from .unified_project import seed_quality_keys

    blocked = sorted(seed_quality_keys())
    keys = pa.table({
        "inspection_id": pa.array([key for key, _ in blocked], type=pa.string()),
        "evaluation_year": pa.array([year for _, year in blocked], type=pa.int32()),
    })
    inspection_columns = {r[0] for r in db.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema=current_schema() AND table_name='inspections'
    """).fetchall()}
    if {"inspection_id", "paired_pqi_inspection_id", "evaluation_year"} <= inspection_columns:
        db.register("_h1_seed", keys)
        keys = db.sql("""
            SELECT * FROM _h1_seed
            UNION
            SELECT i.inspection_id, i.evaluation_year FROM inspections i JOIN _h1_seed h
              ON i.paired_pqi_inspection_id = h.inspection_id AND i.evaluation_year = h.evaluation_year
            UNION
            SELECT i.paired_pqi_inspection_id, i.evaluation_year FROM inspections i JOIN _h1_seed h
              USING (inspection_id, evaluation_year) WHERE i.paired_pqi_inspection_id IS NOT NULL
        """).to_arrow_table()
    db.register("_h1_blocked", keys)

    # Materialize once, before filtering by grade, level or scope. Even an ineligible
    # child may contribute to a parent's precomputed aggregate.
    ids = "m.case_id, m.parent_case_id" if "parent_case_id" in columns else "m.case_id"
    hits = " UNION ALL ".join(
        f"SELECT unnest([{ids}]) AS case_id FROM maintenance_cases m JOIN _h1_blocked h "
        f"ON m.{key} = h.inspection_id AND m.{year} = h.evaluation_year" for key, year in pairs)
    excluded = db.sql(f"SELECT DISTINCT case_id FROM ({hits}) WHERE case_id IS NOT NULL").to_arrow_table()
    db.register("_h1_excluded_cases", excluded)
    return ["NOT EXISTS (SELECT 1 FROM _h1_excluded_cases b WHERE b.case_id = maintenance_cases.case_id)"]


def _cohort(*, duckdb_path, local, treatment_id, pavement_type, structure_category, pre_pci_min, pre_pci_max,
            case_level, as_of_year, exclude_route_id, exclude_spatial_block_id, include_lower_grade, top_k):
    """Exclude routes first, then blocks, so their reported counts never double count a case."""
    if case_level is None:
        case_level = "unit_subcase" if local is not None else "parent_corridor_case"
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
    try:
        connection = (duckdb.connect(":memory:", config={"enable_external_access": False}) if local is not None
                      else duckdb.connect(str(duckdb_path or mounted_database()), read_only=True))
        with closing(connection) as db:
            if local is not None:
                db.register("maintenance_cases", local)
            columns = {r[0] for r in db.execute("DESCRIBE maintenance_cases").fetchall()}
            if local is not None:
                conditions.extend(["case_origin = 'project_local'", "case_level = 'unit_subcase'",
                                   "before_eval_year < reported_year AND reported_year < after_eval_year",
                                   "is_causal_effect_claimed IS FALSE",
                                   "case_quality_grade IN ('C','D')" if include_lower_grade else "case_quality_grade = 'C'"])
                if "re_maintenance_year" in columns:
                    conditions.append("(re_maintenance_year IS NULL OR re_maintenance_year > after_eval_year)")
            else:
                conditions.extend(_reference_quality_filters(db, columns))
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
            stats = db.execute(f"""
                SELECT count(*), count(*) FILTER (WHERE case_level='parent_corridor_case'),
                       count(*) FILTER (WHERE case_level='unit_subcase'), count(observed_pci_delta),
                       count(*) FILTER (WHERE starts_with({trunc_expr},'right_censored')), """
                + quantiles + cohort, [*trunc_params, *params]).fetchone()
            # Closest to the cohort's median pre-state; outcome is not a ranking criterion.
            fields = ["case_id AS source_case_id", "case_level", "treatment_id", "decision_cutoff_year",
                      "after_eval_year", "pre_structure_category", "pre_pci_standard", "observed_pci_delta",
                      "observed_pqi_delta", "case_quality_grade", f"{trunc_expr} AS truncation_status", "route_id",
                      "spatial_eval_block_id", *(k for k in _LOCAL if k in columns)]
            if local is not None:
                fields.extend(["case_origin", "before_eval_year", "reported_year", "is_causal_effect_claimed",
                               *(k for k in ("segment_id", "cost_yuan", "cost_basis") if k in columns)])
            pre_pci = stats[5]
            result = db.execute("SELECT " + ", ".join(fields) + cohort +
                                " ORDER BY abs(pre_pci_standard - ?) NULLS LAST, case_id LIMIT ?",
                                [*trunc_params, *params, pre_pci[1] if pre_pci else None, top_k])
            keys = [col[0] for col in result.description]
            rows = [_representative(dict(zip(keys, r, strict=True))) for r in result.fetchall()]
    except duckdb.Error as exc:
        raise ValueError("历史案例只读库不可用或字段不完整") from exc
    return _summary(rows, as_of_year, grades, excluded, stats)


def _summary(rows, as_of_year, grades, excluded, stats=(0, 0, 0, 0, 0, None, None, None)):
    n, parents, units, available, censored, *qs = stats
    metrics = dict(cohort_total=n, parent_corridor_count=parents, unit_subcase_count=units, grade_counts=grades,
                   delta_available_count=available, right_censored_ratio=censored/n if n else None,
                   as_of_year=as_of_year, **excluded, is_causal_effect_claimed=False,
                   is_confirmed_contract_assumed=False, historical_adoption_not_normative_applicability=True)
    for key, values in zip(("pre_pci", "observed_pci_delta", "observed_pqi_delta"), qs, strict=True):
        metrics[key + "_quantiles"] = dict(zip(("p25", "p50", "p75"), values or [None]*3, strict=True))
    issues = [dict(code="small_sample_cohort", message=f"仅 {n} 个匹配样本，请结合分布复核。")] if 0 < n < 5 else []
    return DomainResult(rows, metrics, knowledge_kind="descriptive_case", issues=issues)
