"""Audit fresh literal worksheet questions before evaluating any service output."""
from collections import Counter, defaultdict
from math import isclose
import json
import random
from time import perf_counter

import duckdb
import openpyxl
from openpyxl.utils import get_column_letter

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.evaluation.research_support import (
    group_bootstrap_ci, load_research_protocol, read_jsonl, sha256_file, write_csv, write_json, write_jsonl,
)
from pavement_knowledge.ingestion.locator import format_excel_cell_locator
from pavement_knowledge.retrieval.query_parser import norm, parse
from pavement_knowledge.retrieval.structured import facts, resolve_segments, rows
import yaml


YEARS = (2022, 2023)
FIELDS = ("PQI", "RQI", "RDI", "SRI")


def audit(root, db, out):
    protocol = load_research_protocol(root)
    benchmarks = root / "data/benchmark/research"
    p8 = json.loads((benchmarks / "historical_exclusion_registry.json").read_text("utf-8"))["items"]
    old_texts = {norm(r["normalized_question"]) for r in p8}
    used = [r.get("segment_id") for r in p8]
    for name in ("alignment_benchmark", "reasoning_benchmark", "case_queries"):
        for q in read_jsonl(benchmarks / f"{name}.jsonl"):
            used.extend(q.get(k) for k in ("segment_id", "anchor_id", "subject_id"))
    excluded = set()
    if any(used):
        for r in rows(db, "select route_id,start_stake_m from segment_master where segment_id in (select unnest(?))",
                      [[s for s in used if s]]):
            excluded.add((r["route_id"], int(r["start_stake_m"] // 1000)))
    source = rows(db, """select m.segment_id,i.inspection_id,i.route_id,i.evaluation_year,i.direction_code,i.lane_code,
          i.start_stake_m,i.end_stake_m,i.pavement_type,i.raw_pavement_type,i.source_record_id,i.has_quality_flag,
          s.relative_path,s.sheet_name,s.row_number,s.file_sha256
          from inspections i join source_records s using(source_record_id)
          join segment_inspection_mapping m using(inspection_id)
          join segment_master g on m.segment_id=g.segment_id
          where i.source_table_type='PQI' and m.confidence_status='verified_lane_unit'
            and i.evaluation_year in (2022,2023) and i.spatial_granularity='lane_segment'
            and i.start_stake_m=g.start_stake_m and i.end_stake_m=g.end_stake_m
            and i.direction_code=g.direction_code and i.lane_code=g.lane_code
            and i.end_stake_m-i.start_stake_m=100
          order by m.segment_id,i.evaluation_year,i.inspection_id""")
    route_data = {r["route_id"]: r for r in rows(db, "select route_id,route_code,display_name from routes")}
    locations = defaultdict(lambda: defaultdict(list))
    for r in source:
        if (r["route_id"], int(r["start_stake_m"]//1000)) not in excluded:
            locations[r["segment_id"]][r["evaluation_year"]].append(r)
    rng = random.Random(protocol["seeds"]["primary"])
    candidate_locations = list(locations)
    rng.shuffle(candidate_locations)
    scheduled = defaultdict(list)
    for sid in candidate_locations:
        for annual in locations[sid].values():
            for r in annual:
                scheduled[r["relative_path"], r["sheet_name"]].append(r)

    raw, errors = {}, Counter()
    for (relative_path, sheet_name), batch in scheduled.items():
        if sha256_file(root / relative_path) != batch[0]["file_sha256"]:
            raise ValueError(f"Workbook digest differs from source registry: {relative_path}")
        book = openpyxl.load_workbook(root / relative_path, read_only=True, data_only=True)
        try:
            sheet = book[sheet_name]
            sheet.reset_dimensions()
            values = sheet.values
            header = {cell: col for col, cell in enumerate(next(values)) if isinstance(cell, str)}
            required = {"评定年份", "路线编码", "路线方向", "车道", "起点桩号", "终点桩号", "路面类型", "PSSI", *FIELDS}
            if not required <= header.keys():
                errors["unknown_header"] += len(batch)
                continue
            targets = defaultdict(list)
            for r in batch:
                targets[r["row_number"]].append(r)
            last = max(targets)
            for i, row in enumerate(values, 2):
                for r in targets.get(i, []):
                    actual = {key: row[header[key]] if header[key] < len(row) else None for key in required}
                    direction = {"UP": "上行", "DOWN": "下行"}.get(r["direction_code"])
                    try:
                        identifiers_match = (int(actual["评定年份"]) == r["evaluation_year"]
                            and actual["路线编码"] == route_data[r["route_id"]]["route_code"]
                            and actual["路线方向"] == direction and actual["车道"] == r["lane_code"]
                            and float(actual["起点桩号"]) == r["start_stake_m"]
                            and float(actual["终点桩号"]) == r["end_stake_m"]
                            and actual["路面类型"] == r["raw_pavement_type"])
                    except (TypeError, ValueError):
                        identifiers_match = False
                    if not identifiers_match:
                        errors["raw_scope_mismatch"] += 1
                        continue
                    raw[r["inspection_id"]] = (actual, header)
                if i >= last:
                    break
        finally:
            book.close()

    targets = {"dev": {"single_fact": 9, "historical_state": 12, "missing_conflict": 9},
               "test": {"single_fact": 21, "historical_state": 28, "missing_conflict": 21}}
    questions, seen, counts = [], set(), Counter()
    for category in ("historical_state", "missing_conflict", "single_fact"):
        for sid in candidate_locations:
            annual = locations[sid]
            years = YEARS if category == "historical_state" else (YEARS[-1],)
            if any(len(annual[y]) != 1 or annual[y][0]["inspection_id"] not in raw for y in years):
                continue
            records = [annual[y][0] for y in years]
            first = records[0]
            rid = first["route_id"]
            split = "dev" if rid in protocol["split_policy"]["dev_routes"] else "test"
            group = (rid, int(first["start_stake_m"] // 1000))
            if group in seen or counts[split, category] >= targets[split][category]:
                continue
            if len({r["pavement_type"] for r in records}) != 1:
                continue
            field = "PSSI" if category == "missing_conflict" else FIELDS[counts[split, category] % len(FIELDS)]
            references = []
            for r in records:
                values, columns = raw[r["inspection_id"]]
                value = values[field]
                valid = value is None if category == "missing_conflict" else type(value) in (int, float) and 0 <= value <= 100
                if not valid:
                    break
                references.append(dict(year=r["evaluation_year"], expected_value=value,
                    source_record_id=r["source_record_id"], workbook_sha256=r["file_sha256"],
                    locator=format_excel_cell_locator(r["relative_path"],r["sheet_name"],r["row_number"],get_column_letter(columns[field]+1))))
            if len(references) != len(years):
                continue
            km, metre = divmod(int(first["start_stake_m"]), 1000)
            direction = {"UP": "上行", "DOWN": "下行"}[first["direction_code"]]
            location = f"{rid} {direction}{first['lane_code']}车道 K{km}+{metre:03d}"
            times = "和".join(f"{y}年" for y in years)
            tail = {"historical_state":"原表各是多少分及出处？", "single_fact":"原表是多少分及出处？",
                    "missing_conflict":"栏是否有原表记录？空白在本题只表示该表未提供数值。"}[category]
            question = f"{location} {times} PQI 评定表的 {field} {tail}"
            if norm(question) in old_texts:
                continue
            questions.append(dict(query_id=f"RA_P16_RAW_{len(questions)+1:03d}", text=question, split=split,
                group_id=f"RAW:{rid}:{group[1]}", task_category=category, route_id=rid, segment_id=sid,
                label_origin="raw_source_verified", review_status="programmatic_cell_and_scope_readback",
                scope="archived_worksheet_only", field=field, references=references, years=years))
            seen.add(group)
            counts[split, category] += 1
    target = benchmarks / "raw_cell_benchmark.jsonl"
    write_jsonl(target, questions)
    write_json(out / "raw_cell_freeze.json", dict(questions=len(questions), sha256=sha256_file(target),
        evaluated_scope="literal archive facts only; no independent engineering adjudication",
        split_counts={f"{split}:{cat}": n for (split, cat), n in sorted(counts.items())},
        skipped_raw_rows=dict(errors), seed=protocol["seeds"]["primary"],
        excluded_kilometre_groups=len(excluded), workbook_count=len(scheduled)))
    return questions


def evaluate(root, db, out, questions):
    route_table = rows(db, "select * from routes")
    taxonomy = yaml.safe_load((root / "ontology/treatment_taxonomy.yaml").read_text("utf-8"))["treatments"]
    concepts = yaml.safe_load((root / "ontology/concept_dictionary.yaml").read_text("utf-8"))
    observations = []
    for q in questions:
        if q["split"] != "test":
            continue
        start = perf_counter()
        parsed = parse(q["text"], route_table, taxonomy, concepts)
        segments = resolve_segments(db, parsed, None, 2)
        result = facts(db, segments, max(q["years"]), q["years"])
        observations_for_cell = []
        for ref in q["references"]:
            candidates = [r for r in result["inspection_history"] if r["source_table_type"] == "PQI"
                          and r["evaluation_year"] == ref["year"] and r["confidence_status"] == "verified_lane_unit"]
            correct_source = len(candidates) == 1 and candidates[0]["source_record_id"] == ref["source_record_id"]
            value = candidates[0].get(q["field"].lower()) if len(candidates)==1 else None
            expected = ref["expected_value"]
            value_correct = value is None if expected is None else value is not None and isclose(value, expected, abs_tol=1e-7)
            observations_for_cell.append(dict(expected=expected, value=value, expected_locator=ref["locator"],
                returned_source_ids=[r["source_record_id"] for r in candidates], correct_source=correct_source,
                correct_value=value_correct))
        observations.append(dict(query_id=q["query_id"], task_category=q["task_category"], group_id=q["group_id"],
            correct=([s["segment_id"] for s in segments] == [q["segment_id"]] and
                     all(c["correct_source"] and c["correct_value"] for c in observations_for_cell)),
            cells=observations_for_cell, duration_ms=(perf_counter()-start)*1000))
    write_jsonl(out / "raw_cell_observations.jsonl", observations)
    write_csv(out / "raw_cell_metrics.csv", [dict(task_category=name,
        **group_bootstrap_ci([(r["group_id"],float(r["correct"])) for r in observations if r["task_category"]==name]))
        for name in sorted({r["task_category"] for r in observations})])


if __name__ == "__main__":
    root = find_project_root()
    output = root / "results/research/credibility_and_robustness"
    with duckdb.connect(str(root / load_config(root=root).paths.duckdb_path), read_only=True) as db:
        questions = audit(root, db, output)
        evaluate(root, db, output, questions)
        print(f"Frozen literal source questions: {len(questions)}")
