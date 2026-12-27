"""Independent cohort arithmetic, cutoff and public projection checks."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import numpy as np
import pytest

from pavement_knowledge.agent_v6 import domain_adapter
from pavement_knowledge.agent_v6.schemas import ToolReceipt
from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress


@pytest.fixture
def cases(tmp_path):
    path = tmp_path / "historical.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute("""CREATE TABLE maintenance_cases(
            case_id VARCHAR, case_level VARCHAR, case_quality_grade VARCHAR,
            eligible_for_formal_recommendation_retrieval BOOLEAN, pre_pavement_type VARCHAR,
            treatment_id VARCHAR, pre_structure_category VARCHAR, route_id VARCHAR,
            spatial_eval_block_id VARCHAR, decision_cutoff_year INT, after_eval_year INT,
            pre_pci_standard DOUBLE, observed_pci_delta DOUBLE, observed_pqi_delta DOUBLE,
            truncation_status VARCHAR, route_display_name VARCHAR, start_stake_m DOUBLE,
            primary_source_locator VARCHAR, summary_text VARCHAR)""")
        for i, (decision, after) in enumerate([(2021, 2023), (2022, 2024), (2022, 2023), (2022, 2023),
                                                (2022, None), (2025, 2024), (2022, 2025), (2021, 2024),
                                                (2021, 2024), (2021, 2024)]):
            db.execute("INSERT INTO maintenance_cases VALUES (" + ",".join(["?"]*19) + ")", [
                f"敏感路线-{i}", "unit_subcase" if i == 7 else "parent_corridor_case",
                "C" if i == 8 else "B", i < 8, "asphalt", "TRT_T", "bridge",
                "R0" if i == 0 else "R1", "X" if i in (0, 1) else "Y",
                decision, after, 70 + 2*i, None if i == 3 else i, 2*i,
                "right_censored_at_last_survey" if i < 2 else "truncated_by_subsequent_maintenance",
                "保密路线", 12345, "/private/tmp/test.xlsx", "仅供本地的摘要"])
    before = sha256(path.read_bytes()).hexdigest()
    yield path
    assert sha256(path.read_bytes()).hexdigest() == before
    assert list(tmp_path.iterdir()) == [path]


def search(path=None, **args):
    from pavement_knowledge.agent_v6.case_prototypes import search_historical_cases
    return search_historical_cases(duckdb_path=path, **args)


def test_cohort_precedes_preview_and_spatial_exclusions_are_disjoint(cases):
    result = search(cases, top_k=1, as_of_year=2024)
    assert isinstance(result, domain_adapter.DomainResult)
    assert len(result.rows) == 1 and result.knowledge_kind == "descriptive_case"
    m = result.metrics
    assert m["cohort_total"] == m["parent_corridor_count"] == 4 and m["unit_subcase_count"] == 0
    assert m["grade_counts"] == {"B": 4} and m["delta_available_count"] == 3
    assert m["pre_pci_quantiles"] == dict(p25=71.5, p50=73, p75=74.5)
    assert m["observed_pci_delta_quantiles"] == dict(p25=.5, p50=1, p75=1.5)
    assert m["observed_pqi_delta_quantiles"]["p50"] == 3 and m["right_censored_ratio"] == .5
    assert {i["code"] for i in result.issues} == {"small_sample_cohort"}
    assert search(cases, as_of_year=2024, top_k=4).rows[:1] == result.rows
    filtered = search(cases, as_of_year=2024, exclude_route_id="R0", exclude_spatial_block_id="X")
    assert [filtered.metrics[k] for k in ("excluded_route_count", "excluded_block_count", "cohort_total")] == [1, 1, 2]
    assert all(r["route_id"] == "R1" and r["spatial_eval_block_id"] == "Y" for r in filtered.rows)


def test_lower_grades_cutoff_both_dates_and_no_user_sql(cases):
    assert search(cases, case_level="all", as_of_year=2024).metrics["cohort_total"] == 5
    assert search(cases, case_level="all", as_of_year=2024, include_lower_grade=True).metrics["grade_counts"] == {"B": 6, "C": 1}
    assert search(cases, as_of_year=2024, pre_pci_min=72, pre_pci_max=74, structure_category="bridge").metrics["cohort_total"] == 2
    assert search(cases, treatment_id="TRT_T' OR 1=1 --").status == "empty"
    assert search(cases, as_of_year=2020).metrics["right_censored_ratio"] is None
    assert search(cases, as_of_year=2020).issues == []
    assert search(cases, as_of_year=2020).metrics["pre_pci_quantiles"] == dict(p25=None, p50=None, p75=None)


def test_case_egress_strips_raw_sources_even_on_inspection(cases):
    result = search(cases, as_of_year=2024)
    receipt = ToolReceipt(ok=True, tool_name="inspect_artifact", artifact_kind="historical_cases",
                          summary="群体", status="complete", metrics=result.metrics, preview=result.rows)
    public = sanitize_receipt_for_egress(receipt)
    assert public.metrics == result.metrics and public.preview[0]["case_id"]
    assert public.metrics["historical_adoption_not_normative_applicability"] is True
    assert public.metrics["is_causal_effect_claimed"] is public.metrics["is_confirmed_contract_assumed"] is False
    encoded = json.dumps(public.preview, ensure_ascii=False)
    for term in ("路线", "stake", "R1", "route", "locator", "xlsx", "12345", "摘要", "source", "summary"):
        assert term not in encoded
    assert "保密路线" in str(result.rows) and "仅供本地的摘要" in str(result.rows)


def test_real_case_pool_is_the_formal_grade_b_population():
    result = search(case_level="all", top_k=3)
    m = result.metrics
    assert (m["cohort_total"], m["parent_corridor_count"], m["unit_subcase_count"]) == (1694, 286, 1408)
    assert m["grade_counts"] == {"B": 1694}
    assert m["pre_pci_quantiles"]["p50"] == pytest.approx(95.865)
    assert search().metrics["pre_pci_quantiles"]["p50"] == pytest.approx(96.3975)


def test_real_h1_units_and_parents_are_absent_from_previews_and_full_quantiles():
    from pavement_knowledge.agent_v5 import mounted_database
    from pavement_knowledge.agent_v6.unified_project import seed_quality_keys

    with duckdb.connect(str(mounted_database()), read_only=True) as db:
        rows = db.execute("""
            SELECT case_id, route_id, after_pqi_inspection_id, after_eval_year, treatment_id,
                   pre_structure_category, pre_pci_standard, observed_pci_delta, observed_pqi_delta,
                   after_pci_inspection_id, parent_case_id, case_level
            FROM maintenance_cases WHERE pre_pavement_type='asphalt'
              AND case_quality_grade='B' AND eligible_for_formal_recommendation_retrieval
        """).fetchall()
        links = db.execute("""
            SELECT inspection_id, paired_pqi_inspection_id, evaluation_year
            FROM inspections WHERE paired_pqi_inspection_id IS NOT NULL
        """).fetchall()
    keys = seed_quality_keys()
    paired = {(pci, year) for pci, pqi, year in links if (pqi, year) in keys}
    direct = {r[0] for r in rows if r[2:4] in keys}
    indirect = {r[0] for r in rows if r[0] not in direct and (r[9], r[3]) in paired}
    parents = {r[10] for r in rows if r[0] in direct | indirect}
    assert len(direct) == 9 and "CASE_SUB_MEVT_00425_G80_GUANGYUN_DOWN_B_78000_78100" in direct
    assert len(indirect) == 10 and "CASE_SUB_MEVT_00467_G80_GUANGYUN_DOWN_D_63300_63400" in indirect
    assert len(parents) == 17 and "CASE_PAR_MEVT_00425" in parents
    assert parents <= {r[0] for r in rows if r[11] == "parent_corridor_case"}
    blocked = direct | indirect | parents
    assert all(r[1] == "G80_GUANGYUN" and r[3] == 2025 for r in rows if r[0] in blocked)

    def check(level, expected, **scope):
        result = search(case_source="reference_cohort", case_level=level, as_of_year=2025, **scope, top_k=15)
        assert blocked.isdisjoint(r["source_case_id"] for r in result.rows)
        assert result.metrics["cohort_total"] == len(expected)
        for i, metric in enumerate(("pre_pci", "observed_pci_delta", "observed_pqi_delta"), 6):
            values = [r[i] for r in expected if r[i] is not None]
            actual = result.metrics[metric + "_quantiles"]
            assert [actual[k] for k in ("p25", "p50", "p75")] == (
                pytest.approx(np.quantile(values, [.25, .5, .75])) if values else [None] * 3)
        return result.metrics

    for level, median in (("unit_subcase", 95.64), ("parent_corridor_case", 96.3975)):
        subset = [r for r in rows if r[11] == level]
        clean = [r for r in subset if r[0] not in blocked]
        assert check(level, clean)["pre_pci_quantiles"]["p50"] == pytest.approx(median)
        for treatment, structure, pci in {r[4:7] for r in subset if r[0] in blocked}:
            check(level, [r for r in clean if r[4:7] == (treatment, structure, pci)],
                  treatment_id=treatment, structure_category=structure, pre_pci_min=pci, pre_pci_max=pci)
        outside = [r for r in clean if r[1] != "G80_GUANGYUN"]
        assert check(level, outside, exclude_route_id="G80_GUANGYUN")["excluded_route_count"] == len(clean)-len(outside)


@pytest.mark.parametrize("phase,metric", [("before", "pqi"), ("before", "pci"), ("after", "pqi"), ("after", "pci")])
def test_h1_matches_both_id_and_year_with_partial_schema(cases, monkeypatch, phase, metric):
    from pavement_knowledge.agent_v6 import unified_project

    monkeypatch.setattr(unified_project, "seed_quality_keys", lambda: {("blocked", 2023)})
    column = f"{phase}_{metric}_inspection_id"
    with TemporaryDirectory() as tmp:
        partial = Path(tmp) / "partial.duckdb"
        partial.write_bytes(cases.read_bytes())
        with duckdb.connect(str(partial)) as db:
            db.execute(f"ALTER TABLE maintenance_cases ADD COLUMN {column} VARCHAR")
            if phase == "before":
                db.execute("CREATE TABLE inspections(inspection_id VARCHAR, evaluation_year INT)")
                db.execute("ALTER TABLE maintenance_cases ADD COLUMN before_eval_year INT")
                db.execute("UPDATE maintenance_cases SET before_eval_year = after_eval_year")
            db.execute(f"UPDATE maintenance_cases SET {column}='blocked' WHERE spatial_eval_block_id='X'")
        # Two rows have the same ID, only the 2023 row must disappear, even with lower grades enabled.
        result = search(partial, as_of_year=2024, include_lower_grade=True, top_k=15)
        ids = {r["source_case_id"] for r in result.rows}
        assert "敏感路线-0" not in ids and "敏感路线-1" in ids
        assert search(partial, as_of_year=2024, exclude_spatial_block_id="X").metrics["excluded_block_count"] == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_h1_pair_is_year_bound_and_ineligible_child_blocks_parent(cases, monkeypatch, reverse):
    from pavement_knowledge.agent_v6 import unified_project

    monkeypatch.setattr(unified_project, "seed_quality_keys", lambda: {("blocked", 2024)})
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "pairs.duckdb"
        path.write_bytes(cases.read_bytes())
        with duckdb.connect(str(path)) as db:
            db.execute("CREATE TABLE inspections(inspection_id VARCHAR, paired_pqi_inspection_id VARCHAR, evaluation_year INT)")
            db.execute("INSERT INTO inspections VALUES (?, ?, 2024), ('other', 'blocked', 2023)",
                       ["blocked", "paired"] if reverse else ["paired", "blocked"])
            db.execute("ALTER TABLE maintenance_cases ADD COLUMN after_pci_inspection_id VARCHAR")
            db.execute("ALTER TABLE maintenance_cases ADD COLUMN parent_case_id VARCHAR")
            db.execute("""UPDATE maintenance_cases SET case_quality_grade='C', parent_case_id='敏感路线-0',
                          after_pci_inspection_id='paired' WHERE case_id='敏感路线-7'""")
            db.execute("UPDATE maintenance_cases SET after_pci_inspection_id='paired' WHERE case_id='敏感路线-2'")
            db.execute("UPDATE maintenance_cases SET after_pci_inspection_id='other' WHERE case_id='敏感路线-1'")
        monkeypatch.setenv("PK_DUCKDB_PATH", str(path))
        result = search(as_of_year=2024)
        assert {r["source_case_id"] for r in result.rows} == {"敏感路线-1", "敏感路线-2", "敏感路线-3"}
        assert not search(path, as_of_year=2024, case_level="unit_subcase", include_lower_grade=True).rows
