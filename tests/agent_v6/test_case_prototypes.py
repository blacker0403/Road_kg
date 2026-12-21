"""Independent cohort arithmetic, cutoff and public projection checks."""
from hashlib import sha256
import json

import duckdb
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
    assert (m["cohort_total"], m["parent_corridor_count"], m["unit_subcase_count"]) == (1730, 303, 1427)
    assert m["grade_counts"] == {"B": 1730}
    assert search().metrics["pre_pci_quantiles"]["p50"] == pytest.approx(96.2657)
