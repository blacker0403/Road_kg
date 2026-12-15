"""Versioned schema and instance validation for the P3 mapping dry run."""
from datetime import date
from math import isfinite
from pathlib import Path

import yaml


class UniqueKeysLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        require(len(result) == len(node.value), f"duplicate YAML key at {node.start_mark}")
        return result


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_schema(directory: Path):
    parts = [yaml.load((directory / f"{name}.yaml").read_text("utf8"), Loader=UniqueKeysLoader)
             for name in ("entities", "relationships", "properties", "concept_dictionary",
                          "treatment_taxonomy", "mapping")]
    require(len({part["ontology_version"] for part in parts}) == 1, "ontology version mismatch")
    schema = {key: value for part in parts for key, value in part.items()}
    validate_schema(schema)
    return schema


TYPES = {"string": (str,), "float": (int, float), "integer": (int,), "boolean": (bool,),
         "string_list": (list,), "json_object": (dict,)}
CARDINALITIES = {"one_to_many", "one_to_one", "many_to_many", "many_to_one"}


def validate_schema(schema):
    entities = schema["entities"]
    require(not entities.keys() & schema["relationships"].keys(), "ambiguous schema name")
    for label, spec in (entities | schema["relationships"]).items():
        require(label.isidentifier(), f"invalid label {label}")
        require(spec["subgraph"] in schema["enums"]["subgraph"], label)
        if label in entities:
            require(spec["default_knowledge_kind"] in schema["enums"]["knowledge_kind"], label)
            require(spec["required_properties"].get("id", {}).get("type") == "string", label)
        else:
            for side in ("head_labels", "tail_labels"):
                require(spec[side] and set(spec[side]) <= entities.keys(), f"{label}.{side}")
            require(spec["cardinality"] in CARDINALITIES, label)
        required, optional = spec["required_properties"], spec["optional_properties"]
        require(not required.keys() & optional.keys(), label)
        for key, rule in (schema["common_properties"] | required | optional).items():
            require(rule["type"] in TYPES and rule["type"] in schema["data_types"], f"{label}.{key} type")
            for attribute, dictionary in (("unit", "units"), ("enum", "enums")):
                require(attribute not in rule or rule[attribute] in schema[dictionary], f"{label}.{key} {attribute}")
            if "unit_from" in rule:
                require(rule["unit_from"] in (required | optional), f"{label}.{key} unit_from")
            require(rule.get("min", -float("inf")) <= rule.get("max", float("inf")), key)
            if "const" in rule:
                require(type(rule["const"]) in TYPES[rule["type"]], f"{label}.{key} constant")
    require(set(schema["nodes"]) | set(schema["dictionary_nodes"]) <= entities.keys(), "node mapping")
    require(set(schema["edges"]) <= schema["relationships"].keys(), "edge mapping")


def fields(schema, spec, node):
    return ((schema["common_properties"] if node else {}) | spec["required_properties"]
            | spec["optional_properties"])


def validate_values(schema, spec, record, node=True):
    rules = fields(schema, spec, node)
    for key in spec["required_properties"]:
        require(record.get(key) is not None and record[key] != "", f"missing {key}")
    for key, value in record.items():
        require(key in rules, f"undefined property {key}")
        if value is None:
            continue
        rule = rules[key]
        kind = rule["type"]
        require(type(value) in TYPES[kind], f"{key} type: {value!r}")
        if "const" in rule:
            require(value == rule["const"], f"{key} must be {rule['const']}")
        if kind in ("integer", "float"):
            require(isfinite(value) and rule.get("min", value) <= value <= rule.get("max", value), f"{key} range")
            if "inspection_id" in record and rule.get("unit") in ("index_0_100", "pct") and not 0 <= value <= 100:
                flags = (record.get("quality_flags") or "").split(";")
                require(record.get("has_quality_flag") and any(f.startswith(f"out_of_range:{key.upper()}=")
                        for f in flags), f"unflagged outlier {key}")
        if kind == "string_list":
            require(all(isinstance(x, str) for x in value), key)
        if "enum" in rule:
            require(value in schema["enums"][rule["enum"]], f"{key} enum: {value}")
    if node:
        require(record["id"].startswith(tuple(spec.get("id_prefixes", [spec["id_prefix"]]))), f"ID prefix: {record['id']}")
        require(record["knowledge_kind"] == spec["default_knowledge_kind"], "knowledge kind")
        if "source_type" in record:
            require(record["source_type"] in schema["source_types"], "unknown source type")
        for key in ("unit", "measurement_unit"):
            if record.get(key):
                require(record[key] in schema["units"], f"undeclared {key}")
        if record.get("available_time_status") == "verified_contemporary":
            require(record.get("available_date"), "missing actual availability date")
        if record.get("review_status") == "active" and record.get("synthetic") is not None:
            require(not record["synthetic"] and record.get("raw_source_excerpt"), "rule evidence")
        if "start_stake_m" in record:
            require(record["start_stake_m"] < record["end_stake_m"], "empty/reversed interval")
        for key in ("available_date", "valid_from", "valid_to", "inspection_date", "start_date", "end_date"):
            if record.get(key):
                date.fromisoformat(record[key])
        for start, end in (("valid_from", "valid_to"), ("start_date", "end_date")):
            if record.get(start) and record.get(end):
                require(record[start] <= record[end], "reversed dates")


def validate_edge(schema, label, endpoints, head, tail, props):
    spec = schema["relationships"][label]
    for ident, side in ((head, "head_labels"), (tail, "tail_labels")):
        require(ident in endpoints and endpoints[ident][0] in spec[side], f"{label} invalid {side}: {ident}")
    validate_values(schema, spec, props, False)
    a, b = endpoints[head][1], endpoints[tail][1]
    if label == "ADJACENT_TO":
        require(a["end_stake_m"] == b["start_stake_m"] == props["shared_stake_m"], "adjacency")
    if label == "APPLICABLE_TO":
        evidence = endpoints.get(props["evidence_source_id"])
        require(evidence and evidence[0] in {"Clause", "Source"}, "unsupported applicability")
    if "overlap_length_m" in props:
        overlap = min(a["end_stake_m"], b["end_stake_m"]) - max(a["start_stake_m"], b["start_stake_m"])
        require(overlap > 0 and abs(overlap - props["overlap_length_m"]) < 1e-6, "intersection")
        for item, key in ((a, "coverage_ratio"), (b, "source_coverage_ratio")):
            expected = overlap / (item["end_stake_m"] - item["start_stake_m"])
            require(abs(props[key] - expected) <= 1e-6, key)
    if label == "AFFECTED_BY":
        if not b.get("lane_code"):
            require(props["confidence_status"] in {"candidate_unknown_lane", "conflict"}, "unknown lane")
        if b["event_status"] == "conflict":
            require(props["confidence_status"] == "conflict", "conflicting event")
    if label == "HAS_INSPECTION" and not b.get("lane_code"):
        require(props["confidence_status"] in {"candidate_direction_level", "conflict_unverified_direction"},
                "direction-level inspection")
    for key in ("route_id", "direction_code", "lane_code"):
        if a.get(key) and b.get(key):
            require(a[key] == b[key], f"{label} incompatible {key}")
    if label == "HAS_DISTRESS":
        require(props["unit"] == b["measurement_unit"] and props["is_patch_trace"] == b["is_patch_trace"]
                and a["pavement_type"] == b["pavement_type"], "distress domain/unit")
    if label == "NEXT_INSPECTION":
        require(b["evaluation_year"] - a["evaluation_year"] == props["year_gap"], "inspection order")
        require(a["start_stake_m"] == b["start_stake_m"] and a["end_stake_m"] == b["end_stake_m"], "inspection interval")
    if label in ("BEFORE_INSPECTION", "AFTER_INSPECTION"):
        gap = b["evaluation_year"] - a["reported_year"]
        signed_gap = gap if label == "BEFORE_INSPECTION" else -gap
        require(a["event_status"] != "conflict" and a.get("lane_code"), "event order")
        if props["temporal_order_basis"] == "exact_date":
            boundary = a.get("end_date" if label == "BEFORE_INSPECTION" else "start_date")
            inspected = b.get("inspection_date")
            require(boundary and inspected and
                    (boundary < inspected if label == "BEFORE_INSPECTION" else boundary > inspected), "event order")
            signed_gap = abs(date.fromisoformat(boundary).year - date.fromisoformat(inspected).year)
        else:
            require(props["temporal_order_basis"] == "strict_year_order" and signed_gap > 0, "event order")
        require(signed_gap == props["year_gap"], "event order")
        segment = endpoints.get(props.get("segment_id"))
        require(segment and segment[0] == "Segment", "time link segment")
        unit = segment[1]
        for item in (a, b):
            require(all(item[k] == unit[k] for k in ("route_id", "lane_code", "direction_code"))
                    and min(item["end_stake_m"], unit["end_stake_m"]) > max(item["start_stake_m"], unit["start_stake_m"]), "time link extent")
