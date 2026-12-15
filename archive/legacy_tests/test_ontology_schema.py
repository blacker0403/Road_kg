from copy import deepcopy

import duckdb
import pytest

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.ontology.audit import evidence_sample
from pavement_knowledge.ontology.schema import load_schema, validate_edge, validate_schema, validate_values


@pytest.fixture(scope="module")
def schema():
    return load_schema(find_project_root() / "ontology")


def test_schema_extension(schema):
    updated = deepcopy(schema)
    spec = deepcopy(updated["entities"]["Material"])
    spec["optional_properties"]["test_temperature"] = {"type": "float"}
    updated["entities"]["MaterialSample"] = spec
    rel = deepcopy(updated["relationships"]["CONTAINS_MATERIAL"])
    rel["tail_labels"] = ["MaterialSample"]
    updated["relationships"]["HAS_SAMPLE"] = rel
    validate_schema(updated)
    rel["tail_labels"] = ["Missing"]
    with pytest.raises(ValueError, match="tail_labels"):
        validate_schema(updated)


@pytest.mark.parametrize("change", [{"type": "numberish"}, {"unit": "unspecified_mm"}, {"enum": "missing"}])
def test_bad_schema_property(schema, change):
    updated = deepcopy(schema)
    updated["entities"]["Inspection"]["optional_properties"]["pqi"].update(change)
    with pytest.raises(ValueError):
        validate_schema(updated)


@pytest.mark.parametrize("field,value", [("id", ""), ("rank_order", True), ("rank_order", 6),
                                          ("grade_code", "unknown"), ("nonexistent", 1)])
def test_invalid_properties(schema, field, value):
    row = dict(schema["condition_grades"][0], knowledge_kind="domain_concept")
    row[field] = value
    with pytest.raises(ValueError):
        validate_values(schema, schema["entities"]["ConditionGrade"], row)


@pytest.mark.parametrize("head,tail", [("absent", "s"), ("s", "r"), ("r", "absent")])
def test_relation_endpoints(schema, head, tail):
    with pytest.raises(ValueError):
        validate_edge(schema, "HAS_SEGMENT", {"r": ("Route", {}), "s": ("Segment", {})}, head, tail, {})


@pytest.mark.parametrize("event_year,status", [(2024, "reported"), (2025, "conflict")])
def test_block_ambiguous_time(schema, event_year, status):
    a = {"event_status": status, "reported_year": event_year, "lane_code": "A"}
    b = {"evaluation_year": 2024, "lane_code": "A"}
    with pytest.raises(ValueError, match="event order"):
        validate_edge(schema, "AFTER_INSPECTION", {"e": ("MaintenanceEvent", a), "i": ("Inspection", b)},
                      "e", "i", {"year_gap": 1, "temporal_order_basis": "strict_year_order", "segment_id": "s"})


def test_false_spatial_coverage(schema):
    a = {"start_stake_m": 10, "end_stake_m": 20}
    b = {"start_stake_m": 15, "end_stake_m": 25}
    props = {"source_coverage_ratio": .5, "coverage_ratio": 1., "overlap_length_m": 5.,
             "confidence_status": "verified_direction_interval"}
    with pytest.raises(ValueError, match="coverage_ratio"):
        validate_edge(schema, "HAS_STRUCTURE", {"a": ("Segment", a), "b": ("Structure", b)}, "a", "b", props)


def test_same_year_with_verified_dates(schema):
    extent = dict(route_id="route", start_stake_m=0., end_stake_m=100., lane_code="A", direction_code="UP")
    endpoints = {"s": ("Segment", extent),
                 "e": ("MaintenanceEvent", dict(extent, event_status="verified", reported_year=2024, end_date="2024-05-12")),
                 "i": ("Inspection", dict(extent, evaluation_year=2024, inspection_date="2024-05-13"))}
    props = {"segment_id": "s", "temporal_order_basis": "exact_date", "year_gap": 0}
    validate_edge(schema, "BEFORE_INSPECTION", endpoints, "e", "i", props)
    endpoints["i"][1]["inspection_date"] = "2024-05-12"
    with pytest.raises(ValueError, match="event order"):
        validate_edge(schema, "BEFORE_INSPECTION", endpoints, "e", "i", props)


def test_unit_mismatch(schema):
    endpoints = {"i": ("Inspection", {"pavement_type": "asphalt"}),
                 "d": ("DistressType", {"measurement_unit": "m", "is_patch_trace": False, "pavement_type": "asphalt"})}
    with pytest.raises(ValueError, match="unit"):
        validate_edge(schema, "HAS_DISTRESS", endpoints, "i", "d",
                      {"unit": "m2", "measured_value": 0., "severity": "light", "is_patch_trace": False})


def test_source_outlier_requires_its_quality_flag(schema):
    root = find_project_root()
    spec = schema["entities"]["Inspection"]
    with duckdb.connect(str(root / load_config(root=root).paths.duckdb_path), read_only=True) as db:
        cursor = db.execute("select * from inspections where tci < 0 order by inspection_id limit 1")
        row = dict(zip([col[0] for col in cursor.description], cursor.fetchone()))
    data = {k: row[k] for k in (spec["required_properties"] | spec["optional_properties"]) if k in row}
    data.update(id=row["inspection_id"], knowledge_kind=spec["default_knowledge_kind"])
    validate_values(schema, spec, data)
    data["quality_flags"] = ""
    with pytest.raises(ValueError, match="unflagged outlier"):
        validate_values(schema, spec, data)


def test_real_event_to_excel(schema):
    root = find_project_root()
    with duckdb.connect(str(root / load_config(root=root).paths.duckdb_path), read_only=True) as db:
        row = evidence_sample(db, root)
        for label in ("MaintenanceEvent", "MaintenanceObservation", "Segment", "Source", "Route"):
            spec = schema["entities"][label]
            id_field = {"MaintenanceEvent": "event_id", "MaintenanceObservation": "observation_id",
                        "Segment": "segment_id", "Source": "source_record_id", "Route": "route_id"}[label]
            cursor = db.execute(f"select * from ({schema['nodes'][label]}) where id=?", [row[id_field]])
            raw = dict(zip([col[0] for col in cursor.description], cursor.fetchone()))
            raw["knowledge_kind"] = spec["default_knowledge_kind"]
            data = {k: raw[k] for k in (spec["required_properties"] | spec["optional_properties"]) if k in raw}
            validate_values(schema, spec, data)
    assert row["raw_full_cell_text"] and row["source_locator"]
