"""Verify the frozen question pack, exercise development facts and score reviewed replies."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import read_jsonl, sha256_file, write_json, write_jsonl

ROOT = find_project_root()
PACK = ROOT / "data/benchmark/four_modules_v2"
PRIVATE = PACK / "reviewer"
STATES = {"适用", "不适用", "信息不足", "冲突"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def by_id(rows):
    result = {}
    for row in rows:
        key = row["id"]
        require(key not in result, f"重复题号 {key}")
        result[key] = row
    return result


def same_cell(left, right):
    if type(left) in (int, float) and type(right) in (int, float):
        return math.isclose(left, right, rel_tol=0, abs_tol=1e-8)
    return type(left) is type(right) and left == right


def verify_cells(refs):
    sheets = defaultdict(dict)
    for ref in refs:
        cells = sheets[ref["文件"], ref["表"]]
        for addr, value in ref["单元格"].items():
            require(coordinate_to_tuple(addr)[0] == ref["行"], f"源行号与单元格不符 {addr}")
            if addr in cells:
                require(same_cell(cells[addr], value), f"评分资料中的同格取值冲突 {addr}")
            cells[addr] = value
    for (file, sheet), cells in sheets.items():
        positions = {coordinate_to_tuple(addr): value for addr, value in cells.items()}
        book = load_workbook(ROOT / file, read_only=True, data_only=True)
        try:
            ws = book[sheet]
            ws.reset_dimensions()
            # Some original XLSX files have a broken worksheet dimension declaration.
            rows = defaultdict(dict)
            for (num, col), v in positions.items():
                rows[num][col] = v
            first, last = min(rows), max(rows)
            seen = set()
            for num, row in enumerate(ws.iter_rows(min_row=first, max_row=last,
                    max_col=max(col for _, col in positions), values_only=True), first):
                for col, expected in rows.get(num, {}).items():
                    require(same_cell(row[col-1], expected), f"原件不符 {file} {sheet} R{num}C{col}")
                    seen.add((num, col))
            require(seen == positions.keys(), f"工作表截断 {file} {sheet}")
        finally:
            book.close()
    return {"verified_cells": sum(map(len, sheets.values())), "worksheets": len(sheets),
            "workbooks": len({f for f, _ in sheets})}


def check_manifest(file, base):
    for line in file.read_text().splitlines():
        digest, name = line.split("  ", 1)
        require(sha256_file(base / name) == digest, f"快照变化 {name}")


def verify():
    import duckdb

    check_manifest(PRIVATE / "package.sha256", PACK)
    check_manifest(PRIVATE / "sources.sha256", ROOT)
    cases = by_id(read_jsonl(PRIVATE / "cases.jsonl"))
    counts = Counter(q["task"] for q in cases.values())
    require(counts == {"DEV": 20, "T1": 8, "T2": 12, "T3": 12, "T4": 16, "T5": 16, "T6": 32}, "配额不符")
    dimensions = defaultdict(lambda: defaultdict(set))
    for split in ("formal", "development"):
        public = by_id(read_jsonl(PACK / "answerer" / f"{split}.jsonl"))
        require(set(public) == {q["id"] for q in cases.values() if q["split"] == split}, "题号与分册不符")
        for id_, entry in public.items():
            q = cases[id_]
            require(set(entry) == {"id", "question", "instructions"} and entry["question"] == q["question"], id_)
            require(q["criteria"] and q["reference"] and (q["clauses"] or q["source_rows"]), f"评分缺失 {id_}")
            text = entry["question"].split("。", 1)[-1] if q["input_key"] else entry["question"]
            dimensions["template"][split].add(re.sub(r"\d+(?:\.\d+)?", "#", text))
            dimensions["group"][split].add(q["group"])
    refs = []
    clauses = by_id(read_jsonl(ROOT / "data/processed/clauses.jsonl"))
    isolation = json.loads((PRIVATE / "isolation.json").read_text())
    historical = set(isolation["legacy_checked_clause_ids"])
    for q in cases.values():
        refs.extend(q["source_rows"])
        for n in q["clauses"]:
            lines = (ROOT / n["文件"]).read_text().splitlines()
            require(n["索引ID"] and not historical.intersection(n["索引ID"]), f"旧条款目标重叠 {q['id']}")
            for a, b in n["行段"]:
                require(1 <= a <= b <= len(lines) and any(lines[a-1:b]), f"规范行段 {q['id']}")
                group = [clauses[i] for i in n["索引ID"]]
                require(any(c["standard_code"] == n["版本"].replace("—", "-") and
                            c["start_line"] <= b and c["end_line"] >= a for c in group), f"规范定位 {q['id']}")
        observed = {(r["文件"], r["表"], addr): v for r in q["source_rows"] for addr, v in r["单元格"].items()}
        for f in q["cell_probes"]:
            require(same_cell(observed[f["file"], f["sheet"], f["cell"]], f["value"]), f"字段定位 {q['id']}")
    sources = {s["候选代号"]: s for s in read_jsonl(PRIVATE / "case_sources.jsonl")}
    for s in sources.values():
        refs.extend(s["核验"])
    pairs = read_jsonl(PRIVATE / "case_ratings.jsonl")
    rated = set()
    for pair in pairs:
        id_, card = pair["id"], pair["card"]
        s = sources[card]
        require((id_, card) not in rated and pair["grade"] in (0, 1, 2, 3, "U") and pair["reason"], "案例初评缺失或重复")
        require(pair["candidate"] == s["工况"] and pair["candidate_year"] == s["前测年"] < s["养护标注年"], f"案例前测 {card}")
        dimensions["candidate_group"][cases[id_]["split"]].add(s["工程组"])
        rated.add((id_, card))
    require(rated == {(q["id"], card) for q in cases.values() for card in q["seed_cards"]}, "案例评分不齐")
    for k, sets in dimensions.items():
        require(not sets["formal"].intersection(sets["development"]), f"开发与正式有交集 {k}")
    availability = {}
    for table in ("inspections", "maintenance_cases"):
        records = duckdb.sql("SELECT available_time_status, count(*) FROM read_parquet(?) GROUP BY 1",
                             params=[str(ROOT / "data/processed" / f"{table}.parquet")]).fetchall()
        require(len(records) == 1 and records[0][0] == "unknown_retrospective", "严格历史题的时间依据须复审")
        availability[table] = records[0][1]
    return {"tasks": dict(counts), **verify_cells(refs), "reviewed_pairs": len(rated),
            "unknown_availability": availability, "groups": isolation["groups"]}


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_answers(cases, answers):
    for key, a in answers.items():
        require(key in cases and set(a) <= {"id", "answer", "state", "status"}, f"未知题号或作答字段 {key}")
        require(isinstance(a.get("answer", ""), str), f"作答文本无效 {key}")
        require(a.get("status", "ok") in {"ok", "timeout", "error"}, f"作答状态无效 {key}")
        require(a.get("state") in STATES | {None}, f"四态取值无效 {key}")


def has_reply(a):
    return a.get("status", "ok") == "ok" and bool(a.get("answer", "").strip())


def make_sheet(cases, answers, version=""):
    validate_answers(cases, answers)
    return [{"id": key, "binding": digest([version, q, answers[key]]), "answer": answers[key]["answer"],
             "criteria": q["criteria"], "verdicts": dict.fromkeys(q["criteria"]),
             "observed_state": answers[key].get("state"), "reviewer": "", "basis": ""}
            for key, q in cases.items() if key in answers and has_reply(answers[key])]


def score(cases, answers, sheets, version=""):
    validate_answers(cases, answers)
    valid = by_id(make_sheet(cases, answers, version))
    require(sheets.keys() <= valid.keys(), "评审表含未作答或不属于本次运行的题号")
    results = []
    for key, q in cases.items():
        a = answers.get(key, {})
        sheet = sheets.get(key)
        state = a.get("state") if has_reply(a) else None
        outcome, why = "pending", "待审"
        if not has_reply(a):
            outcome, why = "fail", a.get("status", "missing" if key not in answers else "empty")
            if why == "ok":
                why = "empty"
        elif sheet is not None:
            blank = valid[key]
            require(set(sheet) == set(blank) and all(sheet[k] == blank[k] for k in
                    ("binding", "answer", "criteria")), f"作答或用例版本已变 {key}")
            v = sheet["verdicts"]
            require(isinstance(v, dict) and v.keys() == q["criteria"].keys() and all(
                    x is None or type(x) is bool for x in v.values()), f"逐项判定无效 {key}")
            state = sheet["observed_state"]
            require(state in STATES | {None} and (a.get("state") is None or state == a["state"]), f"作答四态不符 {key}")
            require(all(isinstance(sheet[k], str) for k in ("reviewer", "basis")), f"审核字段无效 {key}")
            if any(x is not None for x in v.values()) or state != a.get("state"):
                require(sheet["reviewer"].strip() and sheet["basis"].strip(), f"缺审核身份或依据 {key}")
            if all(x is not None for x in v.values()):
                bad = [k for k, passed in v.items() if not passed]
                if q["scope_state"] and state != q["scope_state"]:
                    bad.append("scope_state")
                outcome, why = ("fail", ",".join(bad)) if bad else ("pass", "全部必需项通过")
        results.append({"id": key, "task": q["task"], "group": q["group"], "result": outcome,
                        "reason": why, "reference_state": q["scope_state"], "answer_state": state})
    def summarize(rows):
        n = len(rows)
        c = Counter(r["result"] for r in rows)
        return {"n": n, **{k: c[k] for k in ("pass", "fail", "pending")},
                "pass_rate": c["pass"]/n if n and not c["pending"] else None}
    negatives = [r for r in results if r["reference_state"] in STATES - {"适用"}]
    unresolved = sum(r["result"] == "pending" and r["answer_state"] is None for r in negatives)
    wrong = sum(r["answer_state"] == "适用" for r in negatives)
    return {"wrong_acceptance": {"wrong": wrong, "eligible": len(negatives), "pending_state": unresolved,
                                 "rate": wrong/len(negatives) if negatives and not unresolved else None},
            "all": summarize(results), "T6_exploratory": summarize([r for r in results if r["task"] == "T6"]),
            "items": results}


def smoke(cases):
    from fastapi.testclient import TestClient
    from pavement_knowledge.api.main import create_app

    rows = []
    fields = {"PQI": "pqi", "SRI": "sri", "RQI": "rqi", "RDI": "rdi", "PQI等级": "raw_pqi_grade"}
    with TestClient(create_app(ROOT)) as client:
        for q in cases.values():
            if q["split"] != "development" or not q["cell_probes"]:
                continue
            route, direction, lane, start, end, year = q["input_key"]
            segment = f"{route}_{direction}_{lane}_{start}_{end}"
            reply = client.post("/api/v1/get_inspection_history", json={
                "segment_id": segment, "year": year, "privacy_mode": "strict_local", "llm_assist": False})
            reply.raise_for_status()
            body = reply.json()
            require(body["status"] == "ok", q["id"])
            for probe in q["cell_probes"]:
                source = next(r for r in q["source_rows"] if r["文件"] == probe["file"] and
                              r["表"] == probe["sheet"] and probe["cell"] in r["单元格"])
                found = [r for r in body["data"]["items"] if r["source_table_type"] == "PQI" and
                         r["source_record_id"] == source["源记录"] and r["segment_id"] == segment and
                         r["evaluation_year"] == year and r["source_locator"] ==
                         f"{source['文件']}#sheet={source['表']}!R{source['行']}"]
                field = fields[probe["name"]]
                passed = len(found) == 1 and field in found[0] and same_cell(found[0][field], probe["value"])
                rows.append({"id": q["id"], "field": field, "source": source["源记录"], "cell": probe["cell"],
                             "raw": probe["value"], "api": found[0].get(field) if len(found)==1 else None, "pass": passed})
    require(rows and all(r["pass"] for r in rows), f"开发题接口与原件不符 {rows}")
    return {"endpoint": "get_inspection_history", "scope": "development fact fields and source locators", "items": rows}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cmds = cli.add_subparsers(dest="action", required=True)
    for action in ("verify", "smoke", "sheet", "score"):
        p = cmds.add_parser(action)
        p.add_argument("--out", type=Path, required=action in {"sheet", "score"})
        if action in {"sheet", "score"}:
            p.add_argument("--split", choices=["development", "formal"], required=True)
            p.add_argument("--answers", type=Path, required=True)
        if action == "score":
            p.add_argument("--sheet", type=Path, required=True)
    args = cli.parse_args()
    if args.action == "verify":
        result = verify()
    else:
        cases = by_id(read_jsonl(PRIVATE / "cases.jsonl"))
        if args.action == "smoke":
            result = smoke(cases)
        else:
            cases = {k: v for k, v in cases.items() if v["split"] == args.split}
            answers = by_id(read_jsonl(args.answers))
            version = sha256_file(PRIVATE / "package.sha256")
            if args.action == "sheet":
                write_jsonl(args.out, make_sheet(cases, answers, version))
                return
            result = score(cases, answers, by_id(read_jsonl(args.sheet)), version)
    if args.out:
        write_json(args.out, result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
