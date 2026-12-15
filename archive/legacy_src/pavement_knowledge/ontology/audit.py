"""Read-only traversal of DuckDB projections. Only counts and evidence samples persist."""
import csv
import hashlib
import json
import unicodedata
from collections import Counter
from pathlib import Path

import duckdb

from pavement_knowledge.config import load_config
from pavement_knowledge.ingestion.locator import fetch_excel_cell
from .schema import fields, load_schema, require, validate_edge, validate_values


def records(db, sql):
    cursor = db.execute(sql)
    columns = [item[0] for item in cursor.description]
    while batch := cursor.fetchmany(2048):
        for row in batch:
            yield dict(zip(columns, row))


def evidence_sample(db, root):
    sql = """select e.route_id, m.segment_id, e.event_id, e.event_status, e.reported_year,
        e.treatment_id, o.observation_id, s.source_record_id, x.source_locator,
        x.raw_full_cell_text, s.file_sha256, s.transform_version
        from segment_maintenance_mapping m join maintenance_events e using(event_id)
        join maintenance_event_observations j using(event_id)
        join maintenance_observations o using(observation_id)
        join maintenance_observation_sources x using(observation_id)
        join source_records s using(source_record_id)
        join segment_master u on u.segment_id=m.segment_id and u.start_stake_m=o.start_stake_m
            and u.end_stake_m=o.end_stake_m
        where e.event_status='reported' and e.lane_code=u.lane_code
        order by m.segment_id,e.event_id,o.observation_id,s.source_record_id limit 1"""
    row = next(records(db, sql))
    cell = fetch_excel_cell(root, row["source_locator"])
    require(str(cell.value).strip() == row["raw_full_cell_text"].strip(), "source cell mismatch")
    require(hashlib.sha256((root / cell.relative_path).read_bytes()).hexdigest() == row["file_sha256"], "file hash")
    return row


def audit(root: Path):
    schema = load_schema(root / "ontology")
    cfg = load_config(root=root)
    endpoints = {}
    nodes, edges = Counter(), Counter()
    samples = {}
    context_keys = {"route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
                    "evaluation_year", "reported_year", "event_status", "measurement_unit",
                    "is_patch_trace", "pavement_type", "start_date", "end_date", "inspection_date"}
    with duckdb.connect(str(root / cfg.paths.duckdb_path), read_only=True) as db:
        manifest_path = root / cfg.paths.audit_output_dir / "source_manifest.csv"
        with manifest_path.open(encoding="utf-8-sig", newline="") as stream:
            manifest = {record["relative_path"]: record for record in csv.DictReader(stream)}
        treatments = {r["treatment_id"]: r for r in records(db, "select * from treatment_dictionary")}
        usage = dict(db.execute("select treatment_id,count(*) from maintenance_events group by all").fetchall())
        def node(label, raw):
            spec = schema["entities"][label]
            raw["knowledge_kind"] = spec["default_knowledge_kind"]
            allowed = fields(schema, spec, True)
            obj = {k: v for k, v in raw.items() if k in allowed and v is not None}
            validate_values(schema, spec, obj)
            ident = obj["id"]
            require(ident not in endpoints, f"duplicate ID {ident}")
            endpoints[ident] = label, {k: obj[k] for k in context_keys & obj.keys()}
            nodes[label] += 1
            samples.setdefault(label, obj)

        def edge(label, head, tail, props):
            validate_edge(schema, label, endpoints, head, tail, props)
            edges[label] += 1
            samples.setdefault(label, {"head": head, "tail": tail, **props})

        for label, path in schema["dictionary_nodes"].items():
            items = schema
            for part in path.split("."):
                items = items[part]
            for item in items:
                raw = dict(item)
                if label in ("ConditionGrade", "PerformanceIndicator", "DistressType"):
                    raw["review_status"] = "pending_review"
                if label == "Standard":
                    path = raw["relative_path"]
                    src = manifest[path]
                    content = (root / path).read_bytes()
                    digest = hashlib.sha256(content).hexdigest()
                    require(content and digest == src["sha256"], path)
                    node("Source", dict(id=src["source_id"], source_type="standard_text", relative_path=path,
                                        source_locator=path, file_sha256=digest))
                    raw.update(validity_status="unverified", review_status="pending_review", file_sha256=digest)
                if label == "Treatment":
                    raw["treatment_id"] = raw["id"]
                    entry = treatments.get(raw["id"], {})
                    raw.update({k: v for k, v in entry.items() if v is not None})
                    require(raw["in_historical_data"] == (raw["id"] in usage), f"historical flag {raw['id']}")
                node(label, raw)
                if label == "Standard":
                    edge("DERIVED_FROM", raw["id"], src["source_id"], {"source_locator": path})

        for label, sql in schema["nodes"].items():
            for row in records(db, sql):
                node(label, row)

        for label, sql in schema["edges"].items():
            spec = schema["relationships"][label]
            allowed = fields(schema, spec, False)
            cardinality = spec["cardinality"]
            paired = {}
            for row in records(db, sql):
                h, t = row["head"], row["tail"]
                for key, val, unique in ((("head", h), t, cardinality in ("many_to_one", "one_to_one")),
                                         (("tail", t), h, cardinality in ("one_to_many", "one_to_one"))):
                    if unique:
                        require(paired.setdefault(key, val) == val, f"{label} cardinality {key}")
                edge(label, h, t, {k: row[k] for k in allowed.keys() & row.keys() if row[k] is not None})

        taxonomy = {item["id"]: item for item in schema["treatments"]}
        for item in taxonomy.values():
            edge("BELONGS_TO_CATEGORY", item["id"], item["category_id"], {})
            if item.get("parent_treatment_id"):
                edge("VARIANT_OF", item["id"], item["parent_treatment_id"], {})
        aliases = {}
        for item in taxonomy.values():
            for term in [item["standard_name"], *item["aliases"]]:
                key = unicodedata.normalize("NFKC", term).strip().casefold()
                require(aliases.setdefault(key, item["id"]) == item["id"], f"ambiguous alias {term}")
        for row in treatments.values():
            item = taxonomy[row["treatment_id"]]
            require(row["review_status"] == item["review_status"] and item["standard_name"] == row["standard_name"], row["treatment_id"])
            for term in json.loads(row["aliases_json"]):
                key = unicodedata.normalize("NFKC", term["raw_alias"]).strip().casefold()
                require(aliases.get(key) == row["treatment_id"], key)
        for table, column, dictionary in (("structure_layers", "material_family", "material_families"),
                                          ("structure_layers", "horizon_group", "layer_groups"),
                                          ("pavement_structures", "structure_category", "facility_classes")):
            observed = {r[0] for r in db.execute(f"select distinct {column} from {table}").fetchall()}
            require(observed <= schema[dictionary].keys(), f"unmapped {column}: {observed - schema[dictionary].keys()}")
        for row in records(db, "select record_id from data_conflicts"):
            require(all(ref in endpoints for ref in row["record_id"].split("|")), f"conflict {row}")
        for row in records(db, "select * from event_inspection_temporal_links"):
            for key in ("event_id", "segment_id", "treatment_id", "same_year_pqi_inspection_id",
                        "same_year_pci_inspection_id", "nearest_before_pqi_id", "nearest_before_pci_id",
                        "first_after_pqi_id", "first_after_pci_id"):
                if row[key] is not None:
                    require(row[key] in endpoints, f"unknown {key} in {row['evt_insp_link_id']}")
            for key in ("same_year_pqi_inspection_id", "same_year_pci_inspection_id"):
                if row[key]:
                    require(row["same_year_order_status"] == "same_year_order_unknown"
                            and endpoints[row[key]][1]["evaluation_year"] == row["reported_year"], "same-year order")
        tables = {}
        primary_keys = dict(db.execute("""select table_name, constraint_column_names from duckdb_constraints()
            where constraint_type='PRIMARY KEY'""").fetchall())
        for name, in db.execute("show tables").fetchall():
            signature = "select count(*), bit_xor(hash(t)) from "
            count, digest = db.execute(signature + f'"{name}" t').fetchone()
            path = root / cfg.paths.processed_dir / (name + ".parquet")
            pq = db.execute(signature + "read_parquet(?) t", [str(path)]).fetchone()
            require((count, digest) == pq, f"{name} Parquet mismatch")
            tables[name] = {"rows": count, "primary_key": primary_keys[name], "row_hash_xor": str(digest),
                            "columns": {r[0]: r[1] for r in db.execute(f'describe "{name}"').fetchall()}}
        coverage = {}
        for table, target in schema["one_projection_per_row"].items():
            expected = tables[table]["rows"]
            mapped = (nodes if target in schema["entities"] else edges)[target]
            require(mapped == expected, f"{table} -> {target}: {mapped}/{expected}")
            coverage[table] = {"target": target, "mapped": mapped, "expected": expected}
        sample = evidence_sample(db, root)
        exclusions = list(records(db, """select source_granularity,before_status,after_status,same_year_order_status,
            count(*) as records from event_inspection_temporal_links group by all order by all"""))
    config_bytes = json.dumps(schema, sort_keys=True, ensure_ascii=False).encode()
    with (root / cfg.paths.duckdb_path).open("rb") as source:
        database_hash = hashlib.file_digest(source, "sha256").hexdigest()
    return schema, {"version": schema["ontology_version"], "database_sha256": database_hash,
                    "schema_sha256": hashlib.sha256(config_bytes).hexdigest(), "tables": tables, "nodes": dict(nodes),
                    "edges": dict(edges), "sample": sample, "projection_samples": samples,
                    "one_to_one_row_coverage": coverage, "candidate_events_per_treatment": usage,
                    "event_time_input_groups": exclusions}


def write_outputs(root, schema, report):
    output = root / "results/ontology"
    output.mkdir(parents=True, exist_ok=True)
    for path, obj in ((root / "ontology/ontology.json", schema), (output / "mapping_validation.json", report)):
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf8")
    lines = ["# 图谱 Schema 全图", "", "```mermaid", "flowchart LR"]
    for group in schema["enums"]["subgraph"]:
        lines.append(f"  subgraph {group}")
        lines.extend(f"    {n}[{n}]" for n, spec in schema["entities"].items() if spec["subgraph"] == group)
        lines.append("  end")
    for label, spec in schema["relationships"].items():
        for head in spec["head_labels"]:
            for tail in spec["tail_labels"]:
                lines.append(f"  {head} -->|{label}| {tail}")
    (output / "schema.md").write_text("\n".join(lines + ["```", ""]), encoding="utf8")
