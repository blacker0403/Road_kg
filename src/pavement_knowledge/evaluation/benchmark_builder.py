"""Freeze reference answers before invoking any P7 retriever or rule interpreter."""

from collections import defaultdict, deque
from hashlib import file_digest, sha256
import json
from pathlib import Path
import random
import re
import unicodedata
from warnings import filterwarnings

import duckdb
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter
import yaml

from pavement_knowledge.config import load_config


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text("utf8").splitlines() if line]


def jsonl(rows):
    return "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) + "\n"
        for row in rows
    )


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fetch(db, statement, args=()):
    result = db.execute(statement, args)
    names = [item[0] for item in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def norm(value):
    return "".join(unicodedata.normalize("NFKC", str(value)).split())


def read_cells(root, requests):
    """Batch independent reads by original sheet and return exact cell locators."""
    plans = defaultdict(dict)
    for locator, header in requests:
        path, sheet_cell = locator.split("#sheet=", 1)
        sheet, cell = sheet_cell.rsplit("!", 1)
        row_number = int(re.search(r"\d+$", cell)[0])
        plans[path, sheet][(locator, header)] = (row_number, cell)
    answers = {}
    filterwarnings(
        "ignore", message="Workbook contains no default style", module="openpyxl"
    )
    for (path, sheet), wanted in plans.items():
        workbook = load_workbook(root / path, read_only=True, data_only=True)
        try:
            ws = workbook[sheet]
            ws.reset_dimensions()
            wanted_rows = {row for row, _ in wanted.values()}
            raw = {
                row: values
                for row, values in enumerate(
                    ws.iter_rows(max_row=max(wanted_rows), values_only=True), 1
                )
                if row == 1 or row in wanted_rows
            }
            columns = {norm(val): i for i, val in enumerate(raw[1]) if val is not None}
            for (locator, header), (row, cell) in wanted.items():
                if header is not None and norm(header) not in columns:
                    continue
                col = (
                    columns[norm(header)]
                    if header
                    else column_index_from_string(re.match(r"[A-Z]+", cell)[0]) - 1
                )
                values = raw[row]
                value = values[col] if col < len(values) else None
                answers[locator, header] = {
                    "locator": f"{path}#sheet={sheet}!{get_column_letter(col + 1)}{row}",
                    "value": value,
                }
        finally:
            workbook.close()
    return answers


def case_inventory(db, processed):
    """Reference profiles use original PQI sheet categories, including for parent intervals."""
    cases = {c["case_id"]: c for c in read_jsonl(processed / "maintenance_cases.jsonl")}
    rows = fetch(
        db,
        """
        SELECT c.case_id, i.source_locator AS before_locator, c.route_id,
               greatest(c.after_eval_year, p.evaluation_year, a.evaluation_year) AS outcome_year
        FROM maintenance_cases c
        LEFT JOIN inspections i ON i.inspection_id=c.before_pqi_inspection_id
        LEFT JOIN inspections p ON p.inspection_id=c.after_pqi_inspection_id
        LEFT JOIN inspections a ON a.inspection_id=c.after_pci_inspection_id
    """,
    )
    headers = ("评定等级", "路面类型", "构造物", "结构层类型")
    child_cases = defaultdict(list)
    for case in cases.values():
        if case["parent_case_id"]:
            child_cases[case["parent_case_id"]].append(case["case_id"])
    for row in rows:
        cases[row["case_id"]].update(row)
    for parent_id, children in child_cases.items():
        parent = cases[parent_id]
        parent["outcome_year"] = max(
            (cases[key]["outcome_year"] or 0 for key in [parent_id, *children]),
            default=0,
        )
    return cases, headers, child_cases


def original_profiles(cases, headers, children, raw):
    profiles = {}
    for case in cases.values():
        evidence = [raw.get((case["before_locator"], header)) for header in headers]
        if all(item and item["value"] is not None for item in evidence[:3]):
            profiles[case["case_id"]] = (
                [
                    norm(item["value"]) if item and item["value"] else None
                    for item in evidence
                ],
                evidence,
            )
    for parent, units in children.items():
        parts = [profiles[key] for key in units if key in profiles]
        if len(parts) == len(units) and len({tuple(row[0][:3]) for row in parts}) == 1:
            layers = {row[0][3] for row in parts}
            profile = parts[0][0][:3] + [layers.pop() if len(layers) == 1 else None]
            profiles[parent] = (profile, [part[1] for part in parts])
    return profiles


def balanced(rows, target, rng, key):
    pools = defaultdict(list)
    for row in sorted(rows, key=key):
        pools[row["route_id"]].append(row)
    for items in pools.values():
        rng.shuffle(items)
    waiting = [deque(pools[k]) for k in sorted(pools)]
    take = []
    while any(waiting) and len(take) < target:
        for group in waiting:
            if group and len(take) < target:
                take.append(group.popleft())
    return take


def base(kind, split, group, question, difficulty="medium", **data):
    return dict(
        question_type=kind,
        split=split,
        engineering_group_id=group,
        difficulty=difficulty,
        question=question,
        as_of_date=None,
        knowledge_time_mode="retrospective",
        qrels={},
        **data,
    )


def site_text(row):
    start = round(row["start_stake_m"])
    direction = {"UP": "上行", "DOWN": "下行"}[row["direction_code"]]
    return f"{row['display_name']} {direction} {row['lane_code']}车道 K{start//1000}+{start%1000:03d}"


SITES = """
    SELECT z.segment_id,z.route_id,z.start_stake_m,z.end_stake_m,z.lane_code,z.direction_code,
           r.display_name
    FROM segment_master z JOIN routes r USING(route_id)
    WHERE z.is_canonical_non_overlapping_grid AND z.is_standard_100m
          AND z.direction_code IN ('UP','DOWN') AND z.lane_code IN ('A','B')
"""


def engineering_pools(db):
    inspection = fetch(
        db,
        f"""
        WITH site AS ({SITES})
        SELECT z.*, i.inspection_id, i.evaluation_year, i.source_record_id, i.source_locator,
               p.inspection_id AS earlier_id, p.evaluation_year AS earlier_year,
               p.source_record_id AS earlier_source_id, p.source_locator AS earlier_locator
        FROM site z JOIN segment_inspection_mapping m USING(segment_id)
        JOIN inspections i USING(inspection_id)
        LEFT JOIN LATERAL (
            SELECT o.inspection_id, o.evaluation_year, o.source_record_id, o.source_locator
            FROM segment_inspection_mapping older JOIN inspections o USING(inspection_id)
            WHERE older.segment_id=z.segment_id
              AND older.confidence_status='verified_lane_unit' AND older.coverage_ratio=1
              AND o.source_table_type='PQI' AND o.evaluation_year<i.evaluation_year
              AND o.rdi IS NOT NULL
            ORDER BY o.evaluation_year DESC, o.inspection_id LIMIT 1
        ) p ON true
        WHERE i.source_table_type='PQI' AND m.confidence_status='verified_lane_unit'
              AND m.coverage_ratio=1 AND i.pqi IS NOT NULL
        QUALIFY row_number() over(partition by z.route_id, floor(z.start_stake_m/1000),
                  i.evaluation_year order by hash(z.segment_id), i.inspection_id)=1
    """,
    )
    structure = fetch(
        db,
        f"""
        WITH site AS ({SITES})
        SELECT z.*, s.structure_id, s.source_record_id, s.source_locator
        FROM site z JOIN segment_structure_mapping m USING(segment_id)
        JOIN pavement_structures s USING(structure_id)
        WHERE m.coverage_ratio=1 AND s.surface_thickness_cm IS NOT NULL
              AND NOT s.has_thickness_conflict
        QUALIFY row_number() over(partition by z.route_id, s.structure_id
                    order by hash(z.segment_id))=1
    """,
    )
    events = fetch(
        db,
        f"""
        WITH site AS ({SITES})
        SELECT z.*, e.event_id, e.reported_year, e.raw_measure_name, e.event_status,
               c.case_group_id, c.spatial_eval_block_id, s.source_record_id, s.source_locator
        FROM site z JOIN segment_maintenance_mapping m USING(segment_id)
        JOIN maintenance_events e USING(event_id)
        JOIN maintenance_cases c ON c.event_id=e.event_id AND c.case_level='parent_corridor_case'
        JOIN maintenance_event_observations o ON o.event_id=e.event_id
        JOIN maintenance_observation_sources s ON s.observation_id=o.observation_id
        WHERE m.coverage_ratio=1 AND regexp_matches(s.source_locator,'!D[0-9]+$')
        QUALIFY row_number() over(partition by e.event_id order by s.source_record_id,
                    hash(z.segment_id),z.segment_id)=1
    """,
    )
    return inspection, structure, events


def engineering_labels(pools, route_split, targets, rng):
    inspection, structure, events = pools
    selected = []
    groups = [
        (
            "road_fact",
            structure,
            "structure_id",
            "面层厚度（cm）",
            "surface_thickness_cm",
        ),
        ("annual_status", inspection, "inspection_id", "RDI", "rdi"),
        (
            "maintenance_event",
            [q for q in events if q["event_status"] == "reported"],
            "event_id",
            None,
            "reported_year",
        ),
        ("multi_hop", inspection, "inspection_id", "PQI", "pqi"),
        (
            "missing_conflict",
            [q for q in events if q["event_status"] == "conflict"],
            "event_id",
            None,
            "event_status",
        ),
    ]
    for kind, rows, id_col, header, field in groups:
        for sample_index, item in enumerate(
            balanced(rows, targets[kind], rng, lambda r: (r[id_col], r["segment_id"]))
        ):
            question = {
                "road_fact": "所在结构区间的原表面层厚度是多少厘米？",
                "annual_status": f"{item.get('evaluation_year')}年 PQI 评定表中 RDI 是多少？",
                "maintenance_event": f"{item.get('reported_year')}年{item.get('raw_measure_name')}对应哪条历史养护标注？",
                "multi_hop": f"请沿道路单元、{item.get('evaluation_year')}年检测记录、原表找到 PQI 的来源行。",
                "missing_conflict": f"{item.get('reported_year')}年的{item.get('raw_measure_name')}记录是否存在年份冲突？",
            }[kind]
            answer_id = item[id_col]
            cut = None
            if kind == "maintenance_event":
                cut = f"{item['reported_year']}-12-31"
            elif kind in ("annual_status", "multi_hop"):
                cut = f"{item['evaluation_year']}-12-31"
            paired = (
                kind == "annual_status" and item["earlier_id"] and sample_index % 2 == 0
            )
            if paired:
                question = f"逐年核对{item['earlier_year']}年与{item['evaluation_year']}年 PQI 评定表的 RDI。"
            site = site_text(item)
            group = (
                item.get("case_group_id")
                or f"{item['route_id']}:{item['start_stake_m']//1000:.0f}"
            )
            datum = base(
                kind,
                route_split[item["route_id"]],
                group,
                f"{site} {question}",
                "hard" if kind in ("multi_hop", "missing_conflict") else "medium",
                route_id=item["route_id"],
                expected_segment_id=item["segment_id"],
                spatial_eval_block_id=item.get("spatial_eval_block_id"),
                source_locator=item["source_locator"],
                evidence_ids=[answer_id, item["source_record_id"]],
                item_id=answer_id,
                answer_field=field,
                path=(
                    [item["segment_id"], answer_id, item["source_record_id"]]
                    if kind == "multi_hop"
                    else None
                ),
                review_status="raw_sheet_verified",
                expected_value=item.get(field),
            )
            datum["as_of_date"] = cut
            if paired:
                datum["paired_id"] = item["earlier_id"]
                datum["paired_locator"] = item["earlier_locator"]
                datum["evidence_ids"] += [item["earlier_id"], item["earlier_source_id"]]
            selected.append((datum, header))
    selected.append(
        (
            base(
                "missing_conflict",
                "test",
                "S14_route_ambiguity",
                "S14 上行 A车道 K668+200 历年PCI",
                "hard",
                evidence_ids=["S14_XINYANG_EAST", "S14_XINYANG_WEST"],
                expected_value=True,
                answer_field="route_ambiguous",
                item_id=None,
                source_locator=None,
                review_status="route_register_reviewed",
            ),
            None,
        )
    )
    return selected


def case_qrels(query, candidates, profiles, cross_road):
    target, _ = profiles[query["case_id"]]
    profile = query["retrospective_pre_state_features"]
    cutoff = profile["decision_cutoff_year"]
    qrels = {}
    reference = {}
    judged = set()
    for case in candidates:
        action = case["historical_action_and_post_observations"]
        if (
            case["case_level"] != query["case_level"]
            or case["case_group_id"] == query["case_group_id"]
            or case["spatial_eval_block_id"] == query["spatial_eval_block_id"]
            or (cross_road and case["route_id"] == query["route_id"])
            or action["reported_year"] > cutoff
            or (case["outcome_year"] or 0) > cutoff
        ):
            continue
        key = case["case_id"]
        if case["case_quality_grade"] in ("C", "D"):
            judged.add(key)
            continue
        if key not in profiles:
            continue
        judged.add(key)
        candidate, evidence = profiles[key]
        if candidate[:3] == target[:3]:
            qrels[key] = 2 if candidate[3] and candidate[3] == target[3] else 1
            reference[key] = [
                case["provenance"]["primary_source_record_id"],
                (evidence[0][0] if isinstance(evidence[0], list) else evidence[0])[
                    "locator"
                ],
            ]
    return qrels, reference, sorted(judged)


def cases_labels(cases, profiles, route_split, target, rng):
    questions = []
    pool_summary = {}
    for split in ("dev", "test"):
        candidates = [c for c in cases.values() if route_split[c["route_id"]] == split]
        queries = [
            c
            for c in candidates
            if c["case_id"] in profiles and c["case_quality_grade"] in ("A", "B")
        ]
        ordered = balanced(queries, len(queries), rng, lambda c: c["case_id"])
        reference = {
            (c["case_id"], mode): case_qrels(c, candidates, profiles, mode)
            for c in ordered
            for mode in (False, True)
        }
        pool_summary[split] = {
            "raw_profile_queries": len(ordered),
            "with_any_positive": sum(
                bool(reference[c["case_id"], False][0]) for c in ordered
            ),
            "with_cross_road_positive": sum(
                bool(reference[c["case_id"], True][0]) for c in ordered
            ),
        }
        selected = []
        sampled = set()

        def choose(amount, mode, *, level=None, has_positive=True):
            added = 0
            for c in ordered:
                if added >= amount:
                    break
                block = (c["spatial_eval_block_id"], c["case_level"])
                if block in sampled or (level and c["case_level"] != level):
                    continue
                if bool(reference[c["case_id"], mode][0]) != has_positive:
                    continue
                sampled.add(block)
                selected.append((c, mode))
                added += 1

        per_split = target // 2
        choose(per_split // 5, True)
        choose(per_split // 4, False, level="parent_corridor_case")
        choose(max(0, per_split - len(selected) - 4), False)
        choose(per_split - len(selected), False, has_positive=False)
        choose(per_split - len(selected), False)
        for c, mode in selected:
            profile = c["retrospective_pre_state_features"]
            key = c["case_id"]
            question = base(
                "case",
                split,
                c["case_group_id"],
                f"截至{profile['decision_cutoff_year']}年底，案例 {key} 的回顾性可比前状态有哪些？",
                "hard",
                route_id=c["route_id"],
                spatial_eval_block_id=c["spatial_eval_block_id"],
                case_id=key,
                case_level=c["case_level"],
                cross_road=mode,
                evidence_ids=[c["provenance"]["primary_source_record_id"]],
                review_status="independent_source_profile",
                reference_profile=profiles[key][0],
            )
            question["as_of_date"] = f"{profile['decision_cutoff_year']}-12-31"
            gold, evidence, judged = reference[c["case_id"], mode]
            question.update(
                qrels=gold,
                positive_evidence=evidence,
                judged_ids=judged,
                answer=dict(positive_count=len(gold)),
            )
            questions.append(question)
    return questions, pool_summary


def edition_data(root, processed):
    clauses = {row["id"]: row for row in read_jsonl(processed / "clauses.jsonl")}
    standards = {row["id"]: row for row in read_jsonl(processed / "standards.jsonl")}
    source_cache = {}
    for clause in clauses.values():
        location = clause["page_or_location"]
        if "#L" not in location or not location.endswith(tuple("0123456789)")):
            continue
        path = location.split("#", 1)[0]
        if path not in source_cache:
            source_cache[path] = (root / path).read_text("utf-8-sig").splitlines()
        clause["source_excerpt"] = "\n".join(
            source_cache[path][clause["start_line"] - 1 : clause["end_line"]]
        )
    return clauses, standards, list(source_cache)


def text_labels(root, clauses, standards):
    markup = yaml.safe_load(
        (root / "data/benchmark/normative_annotations.yaml").read_text("utf8")
    )
    questions = []
    lookup = {}
    for group, spec in markup["retrospective"].items():
        for index, (question, answer, marker, *ids) in enumerate(spec["items"], 1):
            primary = clauses[ids[0]]
            if norm(marker) not in norm(primary.get("source_excerpt", "")):
                raise ValueError(
                    f"Text gold marker does not resolve: {group}/{index} {ids[0]}"
                )
            if any(clauses[k]["review_status"] != "approved" for k in ids):
                raise ValueError(f"Unreviewed clause in text gold: {ids}")
            text = base(
                "normative",
                spec["split"],
                group,
                question,
                answer=answer,
                evidence_ids=ids,
                review_status="normative_source_read",
                evidence_locators=[clauses[key]["page_or_location"] for key in ids],
                pavement=(
                    primary["pavement_type"]
                    if primary["pavement_type"] != "composite"
                    else None
                ),
            )
            text["qrels"] = {
                key: 2 if position == 0 else 1 for position, key in enumerate(ids)
            }
            questions.append(text)
            lookup[group, index] = text
    for group, index, cutoff, eligible in markup["strict_as_of"]:
        initial = lookup[group, index]
        primary = clauses[initial["evidence_ids"][0]]
        standard = standards[primary["standard_id"]]
        if eligible != (
            standard["publish_date"] <= cutoff and primary["valid_from"] <= cutoff
        ):
            raise ValueError(
                f"Incorrect edition availability annotation: {group}/{cutoff}"
            )
        ids = [
            key
            for key in initial["evidence_ids"]
            if clauses[key]["standard_id"] == primary["standard_id"]
        ]
        questions.append(
            initial
            | dict(
                question=f"截至{cutoff}，依据{primary['standard_code']}，{initial['question']}",
                search_text=initial["question"],
                as_of_date=cutoff,
                knowledge_time_mode="strict_as_of",
                expected_available=eligible,
                standard=standard["standard_code"],
                answer=initial["answer"] if eligible else "指定版本尚不可用",
                qrels={key: initial["qrels"][key] for key in ids} if eligible else {},
                edition_evidence=dict(
                    publish_date=standard["publish_date"],
                    valid_from=primary["valid_from"],
                ),
            )
        )
    return questions


def rule_labels(root, clauses):
    annotation = yaml.safe_load(
        (root / "data/benchmark/rule_annotations.yaml").read_text("utf8")
    )
    units = annotation["units"]
    questions = []
    for family, spec in annotation["families"].items():
        evidence = [clauses[key]["page_or_location"] for key in spec["clauses"]]
        if not all(clauses[key].get("source_excerpt") for key in spec["clauses"]):
            raise ValueError(f"Rule annotations have no raw text: {family}")
        for number, (changes, outcome, reasoning) in enumerate(spec["probes"], 1):
            inputs = (
                dict(highway_grade="expressway", pavement_type="asphalt")
                | spec["defaults"]
                | changes
            )
            inputs = {
                k: (
                    {"value": value, "unit": units[k]}
                    if k in units and value is not None and not isinstance(value, dict)
                    else value
                )
                for k, value in inputs.items()
            }
            questions.append(
                base(
                    "rule",
                    spec["split"],
                    family,
                    f"按题设工程条件核查{spec['name']}的适用状态（情景 {number}）。",
                    "hard",
                    inputs=inputs,
                    answer=outcome,
                    reasoning=reasoning,
                    treatment_id=spec["treatment"],
                    evidence_ids=spec["clauses"],
                    evidence_locators=evidence,
                    input_kind="hypothetical_inputs_real_norms",
                    review_status="independent_normative_decision_table",
                )
            )
    return questions


def strict_engineering(questions, targets):
    road = {}
    for q in questions:
        if q["question_type"] == "annual_status":
            road.setdefault(q["route_id"], q)
    cases = [q for q in questions if q["question_type"] == "case"][
        : targets["strict_engineering_case"] // 2
    ]
    cases += [
        q for q in questions if q["question_type"] == "case" and q["split"] == "test"
    ][: targets["strict_engineering_case"] // 2]
    probes = []
    for q in [*list(road.values())[: targets["strict_engineering_road"]], *cases]:
        cutoff = q["as_of_date"] or q["case_cutoff_end"]
        probes.append(
            {
                **{
                    key: q[key]
                    for key in (
                        "route_id",
                        "split",
                        "engineering_group_id",
                        "difficulty",
                        "question",
                    )
                },
                "expected_segment_id": q.get("expected_segment_id"),
                "case_id": q.get("case_id"),
                "case_level": q.get("case_level"),
                "question_type": "strict_engineering",
                "strict_context": q["question_type"],
                "question": f"严格截至{cutoff}，{q['question'].replace('回顾性', '')}",
                "knowledge_time_mode": "strict_as_of",
                "qrels": {},
                "evidence_ids": [],
                "answer": "资料可用时间未核实",
                "as_of_date": cutoff,
                "review_status": "availability_evidence_missing",
            }
        )
    return probes


def freeze(root):
    evaluation = yaml.safe_load((root / "configs/evaluation.yaml").read_text("utf8"))
    rng = random.Random(evaluation["seed"])
    config = load_config(root=root)
    processed = root / config.paths.processed_dir
    out = root / config.paths.benchmark_dir
    routes = {
        value: name.removesuffix("_routes")
        for name, values in evaluation["split"].items()
        for value in values
    }
    targets = evaluation["sample_targets"]
    with duckdb.connect(str(root / config.paths.duckdb_path), read_only=True) as db:
        actual_routes = {
            row[0] for row in db.execute("SELECT route_id from routes").fetchall()
        }
        if actual_routes != set(routes):
            raise ValueError("Unassigned route in benchmark configuration")
        cases, headers, children = case_inventory(db, processed)
        engineering = engineering_labels(engineering_pools(db), routes, targets, rng)
    requests = {(r["source_locator"], h) for r, h in engineering if r["source_locator"]}
    requests |= {
        (r["paired_locator"], h) for r, h in engineering if r.get("paired_locator")
    }
    requests |= {
        (c["before_locator"], header)
        for c in cases.values()
        if c["before_locator"]
        for header in headers
    }
    raw = read_cells(root, requests)
    fact_questions = []
    for record, header in engineering:
        if record["source_locator"]:
            item = raw.get((record["source_locator"], header))
            if not item:
                raise ValueError(f"Missing original row: {record['source_locator']}")
            record["raw_evidence"] = item
            if header:
                record["expected_value"] = (
                    float(item["value"]) if item["value"] is not None else None
                )
                if record.get("paired_locator"):
                    earlier = raw[record["paired_locator"], header]
                    record["paired_raw_evidence"] = earlier
                    record["paired_value"] = (
                        float(earlier["value"])
                        if earlier["value"] is not None
                        else None
                    )
            else:
                if not item["value"] or str(
                    record["expected_value"]
                    if record["answer_field"] == "reported_year"
                    else re.search(r"(\d{4})年", record["question"])[1]
                ) not in str(item["value"]):
                    raise ValueError(f"Event year not in source: {item}")
            record["case_cutoff_end"] = (
                re.search(r"(\d{4})年", record["question"])[1] + "-12-31"
                if re.search(r"(\d{4})年", record["question"])
                else None
            )
        record["answer"] = (
            {
                record["paired_id"]: record["paired_value"],
                record["item_id"]: record["expected_value"],
            }
            if record.get("paired_id")
            else record["expected_value"]
        )
        record["qrels"] = {key: 1 for key in record["evidence_ids"]}
        fact_questions.append(record)
    profiles = original_profiles(cases, headers, children, raw)
    case_questions, case_pool = cases_labels(
        cases, profiles, routes, targets["case"], rng
    )
    clauses, standards, sources = edition_data(root, processed)
    questions = (
        fact_questions
        + case_questions
        + text_labels(root, clauses, standards)
        + rule_labels(root, clauses)
    )
    questions += strict_engineering(questions, targets)
    for index, question in enumerate(questions, 1):
        question["query_id"] = f"P8_{index:04d}"
    # Case groups and physical blocks must be consistent across every case query and candidate.
    for key in ("case_group_id", "spatial_eval_block_id"):
        groups = defaultdict(set)
        for c in cases.values():
            groups[c[key]].add(routes[c["route_id"]])
        if any(len(partitions) > 1 for partitions in groups.values()):
            raise ValueError(f"Partition leak on {key}")
    payload = jsonl(questions)
    manifest = dict(
        version=evaluation["version"],
        seed=evaluation["seed"],
        route_split=routes,
        benchmark_sha256=sha256(payload.encode("utf8")).hexdigest(),
        items={
            split: [r["query_id"] for r in questions if r["split"] == split]
            for split in ("dev", "test")
        },
        case_profiles_count=len(profiles),
        case_reference_pool=case_pool,
        case_groups={
            split: sorted(
                {
                    c["case_group_id"]
                    for c in cases.values()
                    if routes[c["route_id"]] == split
                }
            )
            for split in ("dev", "test")
        },
        spatial_blocks={
            split: sorted(
                {
                    c["spatial_eval_block_id"]
                    for c in cases.values()
                    if routes[c["route_id"]] == split
                }
            )
            for split in ("dev", "test")
        },
        source_sha256={
            rel: digest(root / rel)
            for rel in sorted(
                {
                    str(p.relative_to(root).as_posix())
                    for p in processed.glob("*.parquet")
                }
                | {
                    str((processed / name).relative_to(root).as_posix())
                    for name in (
                        "clauses.jsonl",
                        "standards.jsonl",
                        "maintenance_cases.jsonl",
                    )
                }
                | {
                    "configs/evaluation.yaml",
                    "data/benchmark/normative_annotations.yaml",
                    "data/benchmark/rule_annotations.yaml",
                }
                | set(sources)
                | {locator.split("#", 1)[0] for locator, _ in requests}
            )
        },
    )
    benchmark = out / "benchmark.jsonl"
    if benchmark.exists() and benchmark.read_text("utf8") != payload:
        raise ValueError(
            "Frozen benchmark differs. Create a new evaluation version before replacing it."
        )
    benchmark.write_bytes(payload.encode("utf8"))
    (out / "split_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
    return manifest
