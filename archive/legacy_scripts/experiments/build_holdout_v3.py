"""Build and verify the local, source-isolated four-module engineering holdout."""
from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
import json
import math
from pathlib import Path
import re

import duckdb
from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter
import yaml

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import read_jsonl, sha256_file, write_json, write_jsonl
from pavement_knowledge.preprocessing.pipeline import _extract_sheet_composite_headers
from pavement_knowledge.retrieval.normative_index_v2 import load_v2_normative_corpus
from pavement_knowledge.retrieval.structured import rows

PACK = Path("data/benchmark/four_modules_v3_holdout")
OLD = Path("data/benchmark/four_modules_v2/reviewer")
HISTORY = {
    "P8": ("historical_exclusion_registry.json", "p8_exclusion_registry.json"),
    "P11": ("alignment_benchmark.jsonl", "p11_alignment_benchmark.jsonl"),
    "P12": ("reasoning_benchmark.jsonl", "p12_reasoning_benchmark.jsonl"),
    "P13": ("case_queries.jsonl", "p13_case_queries.jsonl"),
    "P14": ("normative_benchmark.jsonl", "p14_normative_benchmark.jsonl"),
    "P16_inherited": ("inherited_query_registry.jsonl", "p16_inherited_registry.jsonl"),
    "P16_raw": ("raw_cell_benchmark.jsonl", "p16_raw_cell_supplement.jsonl"),
}
SEGMENT_ID = re.compile(r"\b([GS]\d+_[A-Z_]+)_(UP|DOWN)_([A-Z0-9]+)_(\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)\b")
RECORD_ID = re.compile(r"\b(?:SREC|INSP|STR|TRF|DIST|MEVT|MOBS)_\d+\b")
CASE_ID = re.compile(r"\bCASE_(?:SUB|PAR)_MEVT_\w+\b")
CLAUSE_ID = re.compile(r"\bCLS_[A-Z0-9_]+\b")
TASK_COUNTS = {"T2": 4, "T3": 4, "T4": 8, "T5": 4, "T6": 4}
INSTRUCTIONS = "请按问题范围逐项回答，注明引用证据、原表或条文定位及关键缺项。"


def spatial_blocks(route, start, end):
    """Direction- and lane-independent route + 1 km half-open blocks."""
    return {(route, k) for k in range(math.floor(start / 1000),
                                     max(math.ceil(end / 1000), math.floor(start / 1000) + 1))}


def segment_blocks(segment_id):
    match = SEGMENT_ID.fullmatch(segment_id)
    if not match:
        raise ValueError(f"Cannot locate segment {segment_id}")
    return spatial_blocks(match[1], float(match[4]), float(match[5]))


def exclusions(root, db):
    """Index the registered question anchors and source references, including case provenance."""
    def one(path, records):
        blob = "\n".join(json.dumps(r, ensure_ascii=False) for r in records)
        source_ids = {key for key in RECORD_ID.findall(blob) if key.startswith("SREC_")}
        entity_ids = set(RECORD_ID.findall(blob)) - source_ids
        case_ids = set(CASE_ID.findall(blob))
        clause_ids = set(CLAUSE_ID.findall(blob))
        blocks = set()
        for match in SEGMENT_ID.finditer(blob):
            blocks.update(segment_blocks(match[0]))
        for record in records:
            if key := record.get("input_key"):
                blocks |= spatial_blocks(key[0], key[3], key[4])
            if "start_stake_m" in record and record.get("route_id") and record.get("end_stake_m") is not None:
                blocks |= spatial_blocks(record["route_id"], record["start_stake_m"], record["end_stake_m"])
        if entity_ids:
            source_ids.update(r[0] for r in db.execute(
                "select source_record_id from source_records where primary_entity_id in (select unnest(?))",
                [sorted(entity_ids)]).fetchall())
            source_ids.update(r[0] for r in db.execute(
                "select source_record_id from distress_records where distress_record_id in (select unnest(?))",
                [sorted(entity_ids)]).fetchall())
            source_ids.update(r[0] for r in db.execute(
                """select s.source_record_id from maintenance_observation_sources s
                   left join maintenance_event_observations e using(observation_id)
                   where e.event_id in (select unnest(?)) or s.observation_id in (select unnest(?))""",
                [sorted(entity_ids), sorted(entity_ids)]).fetchall())
        if case_ids:
            case_rows = rows(db, """select case_id, route_id, start_stake_m, end_stake_m,
                                    primary_source_record_id, source_record_ids_json
                                    from maintenance_cases where case_id in (select unnest(?))""",
                             [sorted(case_ids)])
            for case in case_rows:
                blocks |= spatial_blocks(case["route_id"], case["start_stake_m"], case["end_stake_m"])
                source_ids.update(json.loads(case["source_record_ids_json"]))
                source_ids.add(case["primary_source_record_id"])
        if source_ids:
            # Lane-scale reference rows in old work also reserve their physical block.
            for route, start, end in db.execute(
                """select route_id, start_stake_m, end_stake_m from inspections
                   where spatial_granularity='lane_segment' and start_stake_m is not null
                   and end_stake_m is not null and source_record_id in (select unnest(?))""",
                [sorted(source_ids - {None})]).fetchall():
                blocks |= spatial_blocks(route, start, end)
        return {"path": path.relative_to(root).as_posix(), "sha256": sha256_file(path),
                "records": len(records), "sources": source_ids - {None}, "blocks": blocks,
                "cases": case_ids, "clauses": clause_ids}

    old_file = root / OLD / "cases.jsonl"
    old = read_jsonl(old_file)
    if len(old) != 116 or len({q["id"] for q in old}) != 116:
        raise ValueError("Expected all 116 four_modules_v2 questions")
    groups = {"four_modules_v2": one(old_file, old)}
    old_cases = root / OLD / "case_sources.jsonl"
    groups["four_modules_v2_case_seeds"] = one(old_cases, read_jsonl(old_cases))
    for stage, (name, relocated) in HISTORY.items():
        path = root / "data/benchmark/research" / name
        if not path.is_file():
            path = root / "data/benchmark/route_a" / relocated
        if stage == "P8":
            registry = json.loads(path.read_text(encoding="utf-8"))
            if registry["source_benchmark_sha256"] != sha256_file(root / "data/benchmark/benchmark.jsonl"):
                raise ValueError("P8 registry and source benchmark differ")
            records = registry["items"]
            if len(records) != registry["total_excluded_p8_questions"]:
                raise ValueError("P8 exclusion inventory is incomplete")
        else:
            records = read_jsonl(path)
        groups[stage] = one(path, records)
    for stage, name in (
        ("P16_compound", "results/research/credibility_and_robustness/compound_probes.jsonl"),
        ("P16_derived", "results/research/credibility_and_robustness/derived_regression.jsonl"),
    ):
        path = root / name
        groups[stage] = one(path, read_jsonl(path))
    # P15 observations replay registered query IDs. Check the registry join is complete.
    registered = set()
    for stage, entry in groups.items():
        if stage.startswith(("P11", "P12", "P13", "P14", "P16")):
            registered.update(r.get("query_id") for r in read_jsonl(root / entry["path"]))
    p15 = root / "results/research/knowledge_fusion/observations.jsonl"
    p15_rows = read_jsonl(p15)
    uncovered = {r["query_id"] for r in p15_rows} - registered
    if uncovered:
        raise ValueError(f"P15 records without a registered query: {sorted(uncovered)}")
    groups["P15_registry_join"] = one(p15, [{"query_id": row["query_id"]} for row in p15_rows])
    controlled = root / "results/research/four_module_evaluation/controlled/contexts.jsonl"
    scope = [card["data"] for q in read_jsonl(controlled) for card in q["cards"]
             if card["kind"] == "controlled_input"]
    groups["controlled_v1_anchors"] = one(controlled, scope)
    return groups


HEADER_ALIASES = {
    "evaluation_year": ("评定年份",),
    "direction_code": ("路线方向", "方向"),
    "lane_code": ("车道类型", "车道"),
    "start_stake_m": ("起点桩号",),
    "end_stake_m": ("终点桩号",),
    "pavement_type": ("路面类型",),
    "structure_category": ("构造物", "构造物类型", "桥隧类型"),
    "pqi": ("PQI",),
    "pci_standard": ("规范PCI", "PCI"),
    "rqi": ("RQI",),
    "rdi": ("RDI",),
    "sri": ("SRI",),
    "pssi": ("PSSI",),
    "mqi": ("MQI",),
    "maintenance_history_raw": ("养护历史",),
    "surface_thickness_cm": ("面层厚度（cm）", "面层总厚度(cm)", "面层厚度(cm)", "面层厚度", "面层总厚度"),
    "surface_layers": ("面层结构", "沥青面层", "面层结构及厚度"),
    "note_date": ("检测日期", "检测时间"),
}


def read_raw_references(root, db, requirements):
    """Reopen original workbooks. Verify normalized quantities against actual cells."""
    requested = sorted(requirements)
    indexed = rows(db, """select source_record_id, relative_path, sheet_name, row_number,
                                 file_sha256, source_locator, raw_values_json
                          from source_records where source_record_id in (select unnest(?))""", [requested])
    if {r["source_record_id"] for r in indexed} != set(requested):
        raise ValueError("Missing raw source index records")
    by_workbook = defaultdict(list)
    for row in indexed:
        by_workbook[row["relative_path"]].append(row)
    references, sheets = {}, set()
    for filename, records in by_workbook.items():
        file = root / filename
        sha = sha256_file(file)
        book = load_workbook(file, data_only=True)
        try:
            header_cache = {}
            for rec in records:
                sid, name, number = rec["source_record_id"], rec["sheet_name"], rec["row_number"]
                if sha != rec["file_sha256"] or not filename.startswith("data/raw/"):
                    raise ValueError(f"Workbook digest/source mismatch: {filename}")
                ws = book[name]
                sheets.add((filename, name))
                if name not in header_cache:
                    _, start, headers, _ = _extract_sheet_composite_headers(ws)
                    header_cache[name] = (start, headers)
                start, headers = header_cache[name]
                if not start <= number <= ws.max_row or rec["source_locator"] != f"{filename}#sheet={name}!R{number}":
                    raise ValueError(f"Source row locator mismatch: {sid}")
                raw_values = json.loads(rec["raw_values_json"])
                cells, locators = {}, {}
                for field, expected in requirements[sid].items():
                    aliases = HEADER_ALIASES.get(field, (field,))
                    indices = [i for alias in aliases for i, header in enumerate(headers, 1)
                               if header == alias]
                    if not indices:
                        indices = [i for alias in aliases for i, header in enumerate(headers, 1)
                                   if header.split("|")[-1] == alias]
                    if not indices:
                        raise ValueError(f"Raw field {field} missing for {sid}: {headers}")
                    col = indices[0]
                    raw = ws.cell(number, col).value
                    indexed_value = raw_values.get(headers[col - 1])
                    if raw not in (None, "") and str(raw).strip() and raw != indexed_value and str(raw) != indexed_value:
                        raise ValueError(f"Indexed raw value differs from workbook for {sid} {field}")
                    if expected is not ...:
                        if isinstance(expected, (int, float)):
                            try:
                                matches = math.isclose(float(raw), expected, abs_tol=1e-8, rel_tol=0)
                            except (TypeError, ValueError):
                                matches = False
                        elif expected is None:
                            matches = raw is None or isinstance(raw, str) and not raw.strip()
                        else:
                            matches = expected == raw
                        if not matches:
                            raise ValueError(f"Reference value differs from workbook for {sid} {field}")
                    cell = f"{get_column_letter(col)}{number}"
                    cells[cell] = raw.isoformat() if hasattr(raw, "isoformat") else raw
                    locators[field] = cell
                references[sid] = {"源记录": sid, "文件": filename, "表": name, "行": number,
                                   "单元格": cells, "字段定位": locators, "sha256": sha}
        finally:
            book.close()
    return references, {"workbooks": len(by_workbook), "worksheets": len(sheets),
                        "rows": len(references), "cells": sum(len(r["单元格"]) for r in references.values())}


def _station(value):
    return f"K{int(value) // 1000}+{int(value) % 1000:03d}"


def _inspection_refs(db, seed, requirements, seen_blocks):
    segment = seed["segment"]
    metadata = rows(db, """select s.segment_id, s.route_id, s.direction_code, s.lane_code,
                                 s.start_stake_m, s.end_stake_m, r.display_name
                          from segment_master s join routes r using(route_id) where segment_id=?""", [segment])[0]
    declared = segment_blocks(segment)
    if declared & seen_blocks:
        raise ValueError(f"Duplicate holdout block: {segment}")
    seen_blocks.update(declared)
    inspections = rows(db, """select i.* from segment_inspection_mapping m join inspections i using(inspection_id)
                              where m.segment_id=? and i.source_table_type='PQI'
                              and i.direction_code=? and i.lane_code=? and i.start_stake_m=? and i.end_stake_m=?
                              and i.evaluation_year in (select unnest(?))
                              order by i.evaluation_year""",
                       [segment, metadata["direction_code"], metadata["lane_code"], metadata["start_stake_m"],
                        metadata["end_stake_m"], seed["years"]])
    if [r["evaluation_year"] for r in inspections] != seed["years"]:
        raise ValueError(f"Archive does not have exactly one matching PQI row in each target year: {segment}")
    sources = []
    for row in inspections:
        sid = row["source_record_id"]
        required = {k: row[k] for k in ("evaluation_year", "raw_direction", "lane_code",
                                        "start_stake_m", "end_stake_m", "raw_pavement_type")}
        required["direction_code"] = required.pop("raw_direction")
        required["pavement_type"] = required.pop("raw_pavement_type")
        for field in seed["fields"]:
            if field == "structure_category":
                required[field] = ...
            else:
                required[field] = row[field]
                if field in seed.get("blank", []) and row[field] is not None:
                    raise ValueError(f"Declared blank is populated: {sid}/{field}")
                if field not in seed.get("blank", []) and row[field] is None:
                    raise ValueError(f"Expected measured field is blank: {sid}/{field}")
        if seed.get("strict") and row["available_time_status"] != "unknown_retrospective":
            raise ValueError(f"Strict availability probe no longer describes the source: {sid}")
        requirements[sid] = required
        sources.append(sid)
    if seed.get("structure"):
        records = rows(db, """select p.* from segment_structure_mapping m join pavement_structures p using(structure_id)
                              where m.segment_id=? and m.coverage_ratio>=1 and p.direction_code=?""",
                       [segment, metadata["direction_code"]])
        if len(records) != 1:
            raise ValueError(f"Ambiguous structure reference for {segment}")
        structure = records[0]
        sid = structure["source_record_id"]
        if seed.get("thickness_conflict") and not structure["has_thickness_conflict"]:
            raise ValueError(f"Expected thickness conflict is missing: {sid}")
        extent = spatial_blocks(structure["route_id"], structure["start_stake_m"], structure["end_stake_m"])
        declared.update(extent)
        required = {k: structure[k] for k in ("start_stake_m", "end_stake_m", "surface_thickness_cm")}
        required["direction_code"] = structure["raw_direction"]
        required["structure_category"] = structure["raw_structure_category"]
        required["pavement_type"] = structure["raw_pavement_type"]
        for header in ("基层类型", "上面层", "中面层", "下面层"):
            required[header] = ...
        requirements[sid] = required
        sources.append(sid)
    direction = {"UP": "上行", "DOWN": "下行"}[metadata["direction_code"]]
    years = "和".join(f"{year}年" for year in seed["years"])
    start, end = (_station(metadata[key]) for key in ("start_stake_m", "end_stake_m"))
    prefix = f"{years}档案，{metadata['display_name']} {direction}{metadata['lane_code']}车道 {start}–{end}。"
    return metadata, declared, sources, prefix


def build(root):
    seed_file = root / "configs/research/holdout_v3_seeds.yaml"
    seeds = yaml.safe_load(seed_file.read_text("utf-8"))["items"]
    if Counter(seed["task"] for seed in seeds) != TASK_COUNTS or len({s["id"] for s in seeds}) != 24:
        raise ValueError("The holdout must contain 24 distinct questions in the preregistered strata")
    standards, normative = load_v2_normative_corpus(root)
    clauses = {c["id"]: c for c in normative}
    stds = {s["id"]: s for s in standards}
    verified = yaml.safe_load((root / "ontology/rules/verified_standard_rules.yaml").read_text("utf-8"))["rules"]
    verified = {r["id"]: r for r in verified if r["review_status"] == "active" and r["synthetic"] is False}
    expected = {k: set() for k in ("sources", "blocks", "cases", "clauses")}
    requirements = {}
    seen = set()

    @lru_cache(maxsize=None)
    def standard_text(path):
        return ((root / path).read_text(encoding="utf-8-sig").splitlines(), sha256_file(root / path))

    def normative_ref(clause_id):
        clause = clauses[clause_id]
        standard = stds[clause["standard_id"]]
        path, start, end = standard["relative_path"], clause["start_line"], clause["end_line"]
        lines, sha = standard_text(path)
        if standard["review_status"] != "approved" or clause["clause_type"] == "commentary":
            raise ValueError(f"Normative reference is not an approved substantive clause: {clause_id}")
        if not (sha == standard["file_sha256"] and 1 <= start <= end <= len(lines)):
            raise ValueError(f"Wrong normative markdown digest/locator: {clause_id}")
        text = "\n".join(lines[start - 1:end]).strip()
        if not text or text != clause["raw_text"].strip():
            raise ValueError(f"Normative text differs from its line locator: {clause_id}")
        return {"判分角色": "必要命题", "文件": path, "条款": [clause["clause_number"]],
                "版本": standard["standard_code"], "索引ID": [clause_id], "行段": [[start, end]],
                "sha256": sha, "verbatim_excerpt": text}

    db = duckdb.connect(str(root / "databases/pavement_knowledge.duckdb"), read_only=True)
    try:
        inventories = exclusions(root, db)
        historical_clause_ids = set().union(*(i["clauses"] for i in inventories.values()))
        built = []
        for seed in seeds:
            segment = seed.get("segment")
            if segment:
                meta, blocks, sources, prefix = _inspection_refs(db, seed, requirements, seen)
                expected["sources"].update(sources)
                expected["blocks"].update(blocks)
                input_key = [meta[k] for k in ("route_id", "direction_code", "lane_code",
                                               "start_stake_m", "end_stake_m")] + [max(seed["years"])]
            else:
                sources, blocks, prefix, input_key = [], set(), "", None
            rule_ids = seed.get("rules", [])
            clause_ids = list(dict.fromkeys([*seed.get("clauses", []),
                                              *(verified[r]["source_clause_id"] for r in rule_ids)]))
            shared = sorted(historical_clause_ids.intersection(clause_ids))
            if seed["task"] == "T2" and shared:
                raise ValueError(f"T2 normative sources overlap prior questions: {shared}")
            expected["clauses"].update(clause_ids)
            question = prefix + seed["ask"]
            built.append({
                "id": seed["id"], "split": "holdout", "task": seed["task"], "question": question,
                "group": seed["id"], "input_key": input_key, "source_ids": sources,
                "spatial_blocks": [f"{route}:{km}" for route, km in sorted(blocks)],
                "clauses": [normative_ref(cid) for cid in clause_ids], "scope_state": seed.get("state"),
                "reference": seed["reference"], "approved_rule_ids": rule_ids, "reused_normative_clause_ids": shared,
                "time_mode": "strict_as_of" if seed.get("strict") else "retrospective",
                "case_mode": "shared_corpus_unlabeled" if "案例" in question else "none",
                "criteria": {"source_trace": "核实条文或原表定位、版本及对象。",
                             "scoped_conclusion": seed["reference"]},
                "label_origin": "raw_cell_and_markdown_readback_with_author_rubric",
                "independent_review_status": "pending",
            })
        raw_refs, provenance = read_raw_references(root, db, requirements)
    finally:
        db.close()

    report_groups = {}
    for name, inventory in inventories.items():
        overlaps = {k: expected[k] & inventory[k] for k in ("sources", "blocks", "cases", "clauses")}
        if any(overlaps[k] for k in ("sources", "blocks", "cases")):
            raise ValueError(f"Holdout overlaps {name}: {overlaps}")
        report_groups[name] = {
            "path": inventory["path"], "sha256": inventory["sha256"], "records": inventory["records"],
            "excluded_source_records": len(inventory["sources"]), "excluded_1km_blocks": len(inventory["blocks"]),
            "source_record_id_overlap": sorted(overlaps["sources"]),
            "spatial_1km_block_overlap": sorted(overlaps["blocks"]),
            "case_id_overlap": sorted(overlaps["cases"]),
            "shared_normative_clause_ids": sorted(overlaps["clauses"]),
        }
    for item in built:
        item["source_rows"] = [raw_refs[sid] for sid in item.pop("source_ids")]
    rule_counts = Counter(item["task"] for item in built if item["approved_rule_ids"])
    if rule_counts["T4"] < 4 or not rule_counts["T6"]:
        raise ValueError("Insufficient approved-rule exercises")
    audit = {
        "checks_passed": True, "benchmark": "holdout_v3", "questions": len(built), "tasks": TASK_COUNTS,
        "seed_config_sha256": sha256_file(seed_file), "v2_questions_checked": inventories["four_modules_v2"]["records"],
        "source_record_id_overlap": [], "spatial_1km_block_overlap": [], "case_id_overlap": [],
        "engineering_source_records": len(expected["sources"]), "engineering_1km_blocks": len(expected["blocks"]),
        "routes": sorted({r for r, _ in expected["blocks"]}),
        "raw_workbook_provenance": provenance | {"verified_rate": 1.0},
        "standard_markdown_provenance": {"references": sum(len(q["clauses"]) for q in built),
            "unique_clauses": len(expected["clauses"]), "files": len({n["文件"] for q in built for n in q["clauses"]}),
            "verified_rate": 1.0, "T2_historical_clause_id_overlap": [],
            "existing_clause_ids_reused_by_engineering_questions": sorted(expected["clauses"] & historical_clause_ids)},
        "approved_rule_exercises": dict(rule_counts),
        "case_reference_scope": "Unseen archival query inputs. Search uses the shared case library. "
                                "Comparable candidates require independent evidence review; no frozen positive labels.",
        "spatial_scope": "Route and half-open 1 km intervals, ignoring direction and lane. "
                         "Holdout blocks include the footprint of every registered engineering source. "
                         "Prior blocks include query anchors, lane-scale evidence and registered cases; "
                         "interval-level background records are also excluded by exact source ID.",
        "independent_human_review": False, "inventories": report_groups,
    }
    return built, audit


def main():
    root = find_project_root()
    reviewer, audit = build(root)
    dest = root / PACK
    answerer = [{"id": q["id"], "question": q["question"], "instructions": INSTRUCTIONS} for q in reviewer]
    write_jsonl(dest / "answerer/holdout.jsonl", answerer)
    write_jsonl(dest / "reviewer/cases.jsonl", reviewer)
    audit["answerer_sha256"] = sha256_file(dest / "answerer/holdout.jsonl")
    audit["reviewer_sha256"] = sha256_file(dest / "reviewer/cases.jsonl")
    write_json(dest / "holdout_isolation_audit.json", audit)
    print(json.dumps({k: v for k, v in audit.items() if k != "inventories"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
