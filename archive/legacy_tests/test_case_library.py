"""P6 acceptance checks on the persisted cases, P2 facts and P5 import package."""
import json
import random

import duckdb
import pytest

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.ingestion.locator import fetch_excel_cell


@pytest.fixture(scope="module")
def facts():
    root = find_project_root()
    cfg = load_config(root=root)
    with duckdb.connect(str(root / cfg.paths.duckdb_path), read_only=True) as db:
        yield db, root / cfg.paths.processed_dir


def test_case_outputs_agree(facts):
    db, processed = facts
    for name in ("maintenance_cases", "case_segment_mapping"):
        signature = "select count(*), bit_xor(hash(t)) from "
        assert db.execute(signature + name + " t").fetchone() == db.execute(
            signature + "read_parquet(?) t", [str(processed / (name + ".parquet"))]).fetchone()
    ids = {r[0] for r in db.execute("select case_id from maintenance_cases").fetchall()}
    for file in ("maintenance_cases.jsonl", "case_summaries.jsonl"):
        with (processed / file).open(encoding="utf8") as stream:
            serialized = [json.loads(line)["case_id"] for line in stream]
        assert len(serialized) == len(ids) and set(serialized) == ids


def test_parent_unit_and_extent(facts):
    db, _ = facts
    missing = db.execute("""
        select event_id from maintenance_events
        except all select event_id from maintenance_cases where parent_case_id is null
    """).fetchall()
    assert not missing
    assert db.execute("""select event_id, segment_id from segment_maintenance_mapping where source_granularity='lane_segment'
        except all select event_id,segment_id from maintenance_cases where parent_case_id is not null""").fetchall() == []
    assert db.execute("""select count(*) from maintenance_cases c left join maintenance_cases p on c.parent_case_id=p.case_id
        where c.parent_case_id is not null and (p.case_id is null or p.parent_case_id is not null
        or p.event_id!=c.event_id or p.case_group_id!=c.case_group_id or p.spatial_eval_block_id!=c.spatial_eval_block_id
        or c.lane_code is null or p.lane_code!=c.lane_code
        or (c.case_quality_grade in ('C','D') and p.can_compute_observational_delta))""").fetchone()[0] == 0
    assert db.execute("""select count(*) from case_segment_mapping c
        left join segment_maintenance_mapping m using(event_id,segment_id)
        where m.event_id is null or m.coverage_ratio!=c.coverage_ratio or m.overlap_length_m!=c.overlap_length_m""").fetchone()[0] == 0


def test_trajectory_grades_and_paired_measurements(facts):
    db, _ = facts
    assert not db.execute("""select case_id from maintenance_cases where
        (before_eval_year is not null and before_eval_year>=reported_year)
        or (after_eval_year is not null and after_eval_year<=reported_year)
        or (case_quality_grade in ('C','D') and (eligible_for_formal_recommendation_retrieval
            or can_compute_observational_delta or eligible_for_pre_state_similarity_pool))
        or (event_status='conflict' and (before_eval_year is not null or after_eval_year is not null))
        or is_confirmed_contract or is_causal_effect_claimed""").fetchall()
    for metric, column, channel in (("pci", "pci_standard", "pci"), ("rqi", "rqi", "pqi"),
                                    ("rdi", "rdi", "pqi"), ("sri", "sri", "pqi"), ("pqi", "pqi", "pqi")):
        rows = db.execute(f"""select c.case_id from maintenance_cases c
            left join inspections b on c.before_{channel}_inspection_id=b.inspection_id
            left join inspections a on c.after_{channel}_inspection_id=a.inspection_id
            where c.parent_case_id is not null and c.observed_{metric}_delta is distinct from
            (case when c.can_compute_observational_delta then round(a.{column}-b.{column},4) end)""").fetchall()
        assert not rows
    for year, next_year, trajectory in db.execute(
            "select reported_year,re_maintenance_year,subsequent_trajectory_json from maintenance_cases").fetchall():
        years = [obs["year"] for obs in json.loads(trajectory)]
        assert years == sorted(set(years))
        assert all(y > year and (next_year is None or y < next_year) for y in years)


def test_historical_availability_and_evidence(facts):
    db, processed = facts
    with (processed / "maintenance_cases.jsonl").open(encoding="utf8") as stream:
        cases = [json.loads(line) for line in stream]
    unknown_only = not db.execute("""select count(*) from inspections
        where available_time_status='verified_contemporary'""").fetchone()[0]
    for case in cases:
        strict = case["decision_time_retrieval_features"]
        if unknown_only:
            assert strict == {}
        prior = case["retrospective_pre_state_features"]
        for key in ("before_eval_year", "pre_traffic_year", "pre_latest_prior_year"):
            assert prior[key] is None or prior[key] <= prior["decision_cutoff_year"]
        assert {"reported_year", "post_rqi", "treatment_id"}.isdisjoint(prior)
    root = find_project_root()
    chosen = random.Random(20261130).choice([c for c in cases if c["parent_case_id"]])
    parent = next(c for c in cases if c["case_id"] == chosen["parent_case_id"])
    for case in (chosen, parent):
        act = case["historical_action_and_post_observations"]
        location = case["provenance"]["primary_source_locator"]
        source = db.execute("""select x.raw_full_cell_text from maintenance_event_observations j
            join maintenance_observation_sources x using(observation_id)
            where j.event_id=? and x.source_record_id=? and x.source_locator=?""",
            [act["event_id"], case["provenance"]["primary_source_record_id"], location]).fetchone()
        assert str(fetch_excel_cell(root, location).value).strip() == source[0].strip()


def test_graph_backfill_sets(facts):
    db, processed = facts
    package = processed / "graph_import"
    for target, projection, source in (
            ("nodes/MaintenanceCase", "id,segment_id", "select case_id,segment_id from maintenance_cases"),
            ("edges/BASED_ON_EVENT", "head,tail", "select case_id,event_id from maintenance_cases"),
            ("edges/PART_OF_CASE", "head,tail", "select case_id,parent_case_id from maintenance_cases where parent_case_id is not null")):
        path = str(package / (target + ".parquet"))
        query = f"select {projection} from read_parquet(?)"
        assert not db.execute(query + " except all " + source, [path]).fetchall()
        assert not db.execute(source + " except all " + query, [path]).fetchall()
