"""Freeze fresh engineering targets and author-defined mechanism probes before evaluation."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import shutil

import duckdb

from pavement_knowledge.knowledge_v3 import ROOT, SNAPSHOT, encode, read_jsonl
from pavement_knowledge.knowledge_v3.experiments import (
    AUDIT, BENCH, CASES, COHORTS, DB, NEW, OUT, P14, guard, hashes, read_csv, write_csv, write_json,
)
from pavement_knowledge.knowledge_v3.rule_registry_v3 import load_registry_v3
from pavement_knowledge.retrieval.structured import rows


def legacy_paths():
    paths = {BENCH / "split_manifest.json", AUDIT, ROOT / "results/knowledge/rule_conflicts.jsonl",
             *(BENCH / "route_a").glob("*.json*")}
    for _, folder, _ in COHORTS:
        paths.update((BENCH / folder).rglob("*.json*"))
    old = json.loads((BENCH / "four_modules_v2/reviewer/isolation.json").read_text())
    paths.update(ROOT / f for f in old["legacy_registries"])
    for stage in ("baseline_validation", "spatiotemporal_alignment", "graph_reasoning", "case_retrieval",
                  "standard_retrieval", "knowledge_fusion", "credibility_and_robustness", "research_delivery"):
        folder = ROOT / "results/research" / stage
        paths.update(folder.glob("*manifest.json"))
        paths.update(folder.glob("*.jsonl"))
    return paths


def legacy_inventory(db):
    paths = legacy_paths()
    routes = [x[0] for x in db.execute("select route_id from routes order by route_id").fetchall()]
    route = "(?:" + "|".join(map(re.escape, routes)) + ")"
    segments, blocks, sources, entities, case_ids = set(), set(), set(), set(), set()
    for path in sorted(paths):
        text = path.read_text(encoding="utf-8-sig")
        segments.update(re.findall(route + r"_(?:UP|DOWN)_[A-Z]_\d+_\d+", text))
        # Some analysis group IDs use a different block width. Reserve their numeric
        # keys conservatively in addition to the blocks resolved from concrete intervals.
        blocks.update(re.findall(route + r":\d+", text))
        sources.update(re.findall(r"SREC_\d+", text))
        entities.update(re.findall(r"(?:INSP|TRF|STR)_\d+", text))
        case_ids.update(re.findall(r"CASE_(?:PAR|SUB)_MEVT_\d+(?:_\w+_\d+_\d+)?", text))
    for _, folder, _ in COHORTS:
        for q in read_jsonl(BENCH / folder / "reviewer/cases.jsonl"):
            if q.get("input_key"):
                r, d, lane, left, right, _ = q["input_key"]
                segments.add(f"{r}_{d}_{lane}_{int(left)}_{int(right)}")
    for c in read_jsonl(CASES):
        if c["case_id"] in case_ids:
            sources.update(c["provenance"]["source_record_ids"])
            f = c["retrospective_pre_state_features"]
            if f.get("segment_id"):
                segments.add(f["segment_id"])
            blocks.update(block_ids(f["route_id"], f["start_stake_m"], f["end_stake_m"]))
    sources.update(x[0] for x in db.execute("""select source_record_id from source_records
        where primary_entity_id in (select unnest(?))""", [sorted(entities)]).fetchall())
    segments.update(x[0] for x in db.execute("""select distinct segment_id from segment_inspection_mapping
        join inspections using(inspection_id) where source_record_id in (select unnest(?))""",
                                             [sorted(sources)]).fetchall())
    for sid in segments:
        r, _, _, left, right = sid.rsplit("_", 4)
        blocks.update(block_ids(r, left, right))
    return dict(segment_ids=segments, spatial_1km_blocks=blocks, engineering_source_ids=sources)


def block_ids(route, start, end):
    return {f"{route}:{k}" for k in range(int(start)//1000, (int(end)-1)//1000+1)}


def stake(m):
    return f"K{int(m)//1000}+{int(m)%1000:03}"


def engineering_questions(db, old):
    records = rows(db, """select s.segment_id,s.route_id,s.direction_code,s.lane_code,
        s.start_stake_m,s.end_stake_m,i.evaluation_year,i.source_record_id,i.source_locator,i.rqi
        from segment_master s join segment_inspection_mapping m using(segment_id)
        join inspections i on i.inspection_id=m.inspection_id
        where s.is_standard_100m and s.is_canonical_non_overlapping_grid and i.source_table_type='PQI'
        and i.rqi is not null and m.confidence_status='verified_lane_unit'
        and i.start_stake_m=s.start_stake_m and i.end_stake_m=s.end_stake_m
        and i.direction_code=s.direction_code and i.lane_code=s.lane_code
        order by s.route_id,s.direction_code,s.lane_code,s.start_stake_m,i.evaluation_year,i.inspection_id""")
    pool = defaultdict(dict)
    for r in records:
        route, d, lane, start = (r[k] for k in ("route_id", "direction_code", "lane_code", "start_stake_m"))
        block = f"{route}:{int(start)//1000}"
        if (block in old["spatial_1km_blocks"] or r["segment_id"] in old["segment_ids"]
                or r["source_record_id"] in old["engineering_source_ids"]):
            continue
        pool[route, d, lane, block][start, r["evaluation_year"]] = r
    used = set()
    questions = []
    for (route, d, lane, block), by_key in pool.items():
        if block in used or sum(q["request"]["route_id"] == route for q in questions) >= 2:
            continue
        for start, year in sorted(by_key, key=lambda x: (-x[1], x[0])):
            keys = [(m, y) for m in (start, start+100) for y in (year-1, year)]
            if not all(k in by_key for k in keys):
                continue
            refs = [by_key[k] for k in keys]
            direction = "上行" if d == "UP" else "下行"
            text = (f"回顾{route} {direction}{lane}车道 {stake(start)}–{stake(start+200)}，"
                    f"请分别列出相邻两段在{year-1}年和{year}年PQI原表中的RQI、变化方向和行号，勿跨车道合并。")
            questions.append(dict(subtype="multi_segment_alignment", question=text, references=refs,
                segment_ids=sorted({r["segment_id"] for r in refs}), spatial_1km_blocks=[block],
                engineering_source_ids=[r["source_record_id"] for r in refs], required_groups=[],
                request=dict(route_id=route, direction_code=d, lane_code=lane, year=year, metric="rqi"),
                label_origin="duckdb_verified_lane_unit"))
            used.add(block)
            break
    if not questions:
        raise ValueError("No isolated two-year lane pair")
    return questions


def normative_questions():
    clauses = read_jsonl(ROOT / SNAPSHOT / "clauses_v3.jsonl")
    codes = {"g": "JTG 5142-2019", "p": "JTG/T 5142-01-2021", "d": "JTG 5421-2018"}
    # The commentary repeats some clause numbers after the normative body.
    lookup = {}
    for c in sorted(clauses, key=lambda c: c["start_line"]):
        lookup.setdefault((c["standard_code"], c["clause_number"]), c["id"])
    # Author targets are independent of BM25 ranks and traversal output.
    def make(text, targets, subtype="multi_clause", **meta):
        ids = [lookup[codes[t[0]], t[1:]] for t in targets.split()]
        return dict(question=text, subtype=subtype, required_groups=[[i] for i in ids],
                    label_origin="author_clause_probe_pending_review", **meta)

    questions = [
        make("从预防养护表5.2.5微表处起查。车辙填补如何分层，超过直接填充深度上限时应再核哪张处治表？",
             "p表5.2.5 g8.4.11 g表6.4.6"),
        make("由表5.3.2审查超薄罩面。如何界定超薄厚度，旧路高差变形未处理时还要核哪条限制？",
             "p表5.3.2 p2.1.6 g9.1.5"),
        make("审查一般养护表9.2.1的功能性罩面方案。需补查原结构强度、厚度分级和处治前提，分别给出处。",
             "g表9.2.1 g9.1.1 g9.1.2 g9.1.5"),
        make("查一般养护表8.4.1的微表处条件。原路面清理、干燥和车辙直接填充上限还要查哪些规定？",
             "g表8.4.1 g8.1.5 g表6.4.6"),
        make("由雾封层适用性第5.2.2条追到对应路况表，再核对集料岩性排除条件与交通荷载等级依据。",
             "p5.2.2 p表5.2.2 g8.2.1 p表4.4.1"),
        make("结构性补强第10.1.1条选定加铺后，设计人还须核对哪些结构验算、铺筑厚度与预期使用年限规定？",
             "g10.1.1 g10.1.2 d表3.3.2"),
        make("由第9.4.1条的普通罩面适用性追到其路况表，再给出直接加铺对病害深度及结构强度的依据。",
             "g9.4.1 g表9.4.1 d表5.6.2 g9.1.1"),
        make("以表5.4.2就地热再生作初筛，能否省去原路面整体结构强度核查？请列两处依据。",
             "p表5.4.2 p4.1.2"),
    ]
    common = dict(highway_grade="expressway", pavement_type="asphalt")
    rules = {r["method"]: r for r in load_registry_v3()["rules"] if "method" in r}
    scenarios = [
        ("贴缝", "干燥路面气温恰为5℃，能否贴缝？另列开槽灌缝对应气象条款。", "g6.2.5 g6.2.4",
         dict(ambient_temperature_c=5, surface_dry=True), "not_applicable"),
        ("开槽灌缝", "气温8℃且路面干燥，开槽灌缝是否满足施工天气要求？对照贴缝条文。", "g6.2.4 g6.2.5",
         dict(ambient_temperature_c=8, surface_dry=True), "applicable"),
        ("桥梁沥青铺装铣刨重铺", "按12.3.4钢桥面沥青铺装铣刨重铺，原厚8cm拟铺10cm。是否符合厚度建议？辨明措辞效力。",
         "g12.3.4 g12.1.4", dict(original_asphalt_paving_thickness_cm=8, proposed_overlay_thickness_cm=10), "not_met"),
        ("桥梁沥青铺装功能性罩面或封层", "按12.2.2水泥混凝土桥面沥青铺装做功能性罩面，荷载验算未通过。能否放行？追溯通用条款。",
         "g12.2.2 g12.1.4", dict(bridge_load_check_passed=False), "not_applicable"),
        ("坑槽就地热修补", "有专用设备，坑槽最深7cm，能否就地热修补？另核微表处前原路面病害处治要求。",
         "g6.3.3 g8.1.5", dict(pothole_maximum_depth_cm=7, dedicated_hot_patch_equipment=True), "not_applicable"),
    ]
    for method, text, targets, inputs, expected in scenarios:
        rule = rules[method]
        questions.append(make("高速公路沥青路面，" + text, targets, "wp1_multi_clause",
            request=dict(treatment_id=rule["treatment_id"], inputs=common | inputs),
            required_rule_ids=[rule["rule_id"]], expected_verdict=expected))
    for name, p, g in (("微表处", "5.2.5", "8.4.1"), ("含砂雾封层", "5.2.2", "8.2.1"),
                       ("超薄罩面", "5.3.2", "9.2.1")):
        questions.append(make(f"高速公路沥青路面{name}，预防养护表{p}与一般养护表{g}的指数下限不同。"
                              "两个阶段能否合并判为同一适用域的矛盾？分别列出依据。",
                              f"p表{p} g表{g}", "stage_difference", expected_verdict="no_conflict",
                              request=dict(inputs=common)))
    # No invented standard or approved edge. Both hypothetical premises are part of the prompt in every arm.
    for op, expected in (("<", "conflict"), ("<=", "no_conflict")):
        scope = common | dict(maintenance_stage="preventive", indicator_caliber="demo_index")
        requirements = [dict(scope=scope, treatment_id="SYN_ONLY", clause_id=f"SYN_{i}", valid_from="2020-01-01",
                             requirement=dict(field="demo_index", unit="point", operator=sign, value=80))
                        for i, sign in enumerate((">=", op), 1)]
        questions.append(dict(question=f"合成逻辑题，非规范。2025年底同一高速沥青预防养护工法的两项同步有效条件"
                              f"为同口径指标 X≥80分和 X{op}80分，能否同时满足？",
                              subtype="synthetic_scope_control", scope=scope, premises=requirements,
                              expected_verdict=expected, required_groups=[], request=dict(as_of_date="2025-12-31"),
                              label_origin="synthetic_logic_only"))
    return questions


PROTOCOL = """# 工程师独立盲审与仲裁

请分别复制 A、B 空表到个人工作区，保留原始空表。两人独立查阅获准使用的本地原表和规范，
不得查看另一份答卷、模型输出、题库参考项或实验组别。先填 answer 和 source_locator（表名、行列或版本条款），
再评题目是否有明确可判定的答案（rating）及现有证据是否足以复核（evidence_rating）。
两列均使用 1 表示是、0 表示否、U 表示无法判定。未评留空。合成题只核对题设逻辑，来源填题设。
记录疑义和缺项于 notes。禁止从资料缺失推定未养护，区分建议与强制条件。

独立提交后按 query_id 配对。运行 python cohen_kappa_scorer.py A.csv B.csv，
另加 --column evidence_rating 复算证据项。仅两侧均有评级的题进入分母，U 单列为类别。
无配对或期望一致率为 1 时 κ 未定义。先封存原始答卷与一致性，再由第三位工程师独立核对分歧、
记录双方依据、最终裁决及理由。未解决项保留待核，严禁回填或替换原始评分。
"""


def blind_packet(questions):
    packet = NEW / "human_blind_review"
    packet.mkdir(parents=True, exist_ok=True)
    files = []
    for name, order in (("A", questions), ("B", reversed(questions))):
        sheet = packet / f"blind_review_sheet_engineer_{name}.csv"
        if sheet.exists() and any(any(r[k] for k in ("rating", "evidence_rating", "answer", "source_locator", "notes"))
                                  for r in read_csv(sheet)):
            raise ValueError("Preserve completed review sheets")
        write_csv(sheet, [dict(query_id=q["query_id"], question=q["question"], answer="", source_locator="",
                               rating="", evidence_rating="", notes="") for q in order])
        files.append(sheet)
    protocol = packet / "adjudication_protocol.md"
    protocol.write_text(PROTOCOL, encoding="utf-8")
    scorer = packet / "cohen_kappa_scorer.py"
    shutil.copyfile(Path(__file__).with_name(scorer.name), scorer)
    return files + [protocol, scorer]


def main():
    guard()
    with duckdb.connect(str(DB), read_only=True) as db:
        old = legacy_inventory(db)
        questions = engineering_questions(db, old) + normative_questions()
    p14 = read_jsonl(P14)
    audit = {r["query_id"]: r for r in read_csv(AUDIT)}
    if set(audit) != {q["query_id"] for q in p14}:
        raise ValueError("P14 provenance mismatch")
    def normalized(text):
        return re.sub(r"[^\w<>=≥≤]", "", text)

    previous = {normalized(q["question"]) for q in p14 + read_jsonl(BENCH / "benchmark.jsonl")}
    for _, folder, split in COHORTS:
        previous.update(normalized(q["question"]) for q in read_jsonl(BENCH / folder / f"answerer/{split}.jsonl"))
    for i, q in enumerate(questions, 1):
        text = normalized(q["question"])
        if text in previous:
            raise ValueError("Repeated question")
        previous.add(text)
        q.update(query_id=f"KU3_{i:03}", split="knowledge_v3_unexposed", review_status="pending_dual_review")
    inventory = {k: sorted({v for q in questions for v in q.get(k, [])}) for k in old}
    overlap = {k: sorted(old[k].intersection(inventory[k])) for k in old}
    if any(overlap.values()):
        raise ValueError(overlap)
    NEW.mkdir(parents=True, exist_ok=True)
    qpath, apath = NEW / "questions.jsonl", NEW / "provenance_audit.json"
    qpath.write_text("".join(encode(q)+"\n" for q in questions), encoding="utf-8")
    write_json(apath, dict(legacy_counts={k: len(v) for k, v in old.items()}, new=inventory, overlap=overlap,
        legacy={k: sorted(v) for k, v in old.items()}, p14_items=audit,
        engineering_unit="route + half-open 1 km block across lanes; source_record_id (worksheet row)",
        scope="Engineering targets isolated. Shared standards, curated edges and templates are not independent."))
    packet = blind_packet(questions)
    inputs = legacy_paths() | {DB, CASES, OUT / "active_rules_v3.json", ROOT / SNAPSHOT / "clauses_v3.jsonl",
                               Path(__file__).resolve(), Path(__file__).resolve().with_name("cohen_kappa_scorer.py")}
    counts = Counter(q["subtype"] for q in questions)
    write_json(NEW / "manifest.json", dict(counts=counts, inputs_sha256=hashes(inputs),
               outputs_sha256=hashes([qpath, apath, *packet]), cloud_calls=0))
    guard()
    print(counts, overlap)


if __name__ == "__main__":
    main()
