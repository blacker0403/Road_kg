"""Text exports are re-bound to the stored task, never to the currently open panel."""

import csv
import io
import re

from .task_state import Problem


def spreadsheet_cell(value):
    text = str(value if value is not None else "")
    if re.match(r"^\s*[=+\-@]", text) and not re.fullmatch(r"[+-]?\d+(?:\.\d+)?%?", text):
        return "'" + text
    return text


def csv_bytes(table):
    out = io.StringIO(newline="")
    writer = csv.writer(out, quoting=csv.QUOTE_ALL)
    # Older views use these headings for both business fields and receipt metadata.
    labels = {"范围": "作业范围", "状态": "业务状态"}
    writer.writerow(
        [
            "行",
            *(labels.get(name, name) for name in table["columns"]),
            "表名",
            "截止日",
            "计划版本",
            "范围",
            "口径",
            "来源类型",
            "状态",
            "依据编号",
            "行键",
            "假设情景",
            "kind",
            "released",
        ]
    )
    receipt = table.get("receipt", {})
    evidence = table.get("evidence", {})
    for i, row in enumerate(table["rows"], 1):
        writer.writerow(
            [
                spreadsheet_cell(v)
                for v in [
                    i,
                    *row["cells"],
                    table["title"],
                    table["cutoff"],
                    table["plan"],
                    receipt.get("scope_label") or table["scope"] or "全路网",
                    table["note"],
                    evidence.get("label"),
                    receipt.get("status"),
                    evidence.get("evidence_id"),
                    row["row_key"],
                    table.get("scenario_id"),
                    table.get("kind"),
                    "false" if table.get("released") is False else None,
                ]
            ]
        )
    return out.getvalue().encode("utf-8-sig")


def markdown(store, key, revision=None):
    data = store.snapshot(key)
    version = data["binding"]
    if revision is not None and not 1 <= revision <= data["revision"]:
        raise Problem()
    parts = [
        "# 养护研判工作记录",
        f"研究草案，未经签认。数据截至 {version['cutoff']}，计划版本 {version['plan']}。",
    ]

    def get(ref):
        return store.artifact(key=key, artifact_id=ref["artifact_id"], view_id=ref["view_id"])

    def line(cells):
        return "| " + " | ".join(str(x).replace("|", "／").replace("\n", " ") for x in cells) + " |"

    def add_table(t):
        if t.get("scenario"):
            s = t["scenario"]
            parts.append(
                f"仅供假设试排 · kind=hypothesis_only · released=false。父版 {s['parent'] or '登记研究稿'}。"
            )
            parts.append(f"总池 {s['account']['total_yuan']} 元，窗口不含止日。")
            for p in s["projects"]:
                for a in p["attempts"]:
                    reason = "、".join(a["issues"]) or ("有条件建议" if p["occupied"] else "仅初选，未占用")
                    parts.append(f"{p['name']} {a['start']} 至 {a['end']}，{reason}。")
                if p["recheck"]:
                    parts.append(f"{p['name']} 加强日常复查日 {p['recheck']}。")
        if t["row_count"] > 35:
            parts.append(f"完整清单共 {t['row_count']} 行，可在原成果中另存 CSV。")
        elif t["row_count"]:
            parts.append(
                "\n".join(
                    [
                        line(t["columns"]),
                        line(["---"] * len(t["columns"])),
                        *[line(r["cells"]) for r in t["rows"]],
                    ]
                )
            )

    for e in data["events"]:
        if revision and e["revision"] != revision:
            continue
        if e["type"] == "accepted":
            parts.append(f"## 第 {e['revision']} 轮 · {e['question']}")
        elif e["type"] in ("pause", "clarify"):
            parts.append(e["message"])
        elif e["type"] == "result":
            t = get(e["result"])
            parts.extend([f"### [E{e['number']}] {t['title']}", t["answer"], t["note"], *t["sources"]])
            if t.get("scenario_id"):
                parts.append(f"假设情景 {t['scenario_id']}，不改变登记草案，未发布。")
            add_table(t)
        elif e["type"] == "done":
            parts.append(e.get("answer"))
            for i, ref in enumerate(e.get("bindings", []), 1):
                t = get(ref)
                if t["claim"]["id"] != ref["claim_id"] or t["evidence"]["evidence_id"] != ref["evidence_id"]:
                    raise Problem("成稿与原依据不符。", 409)
                parts.append(
                    f"[E{i}] 第 {t['revision']} 轮《{t['title']}》，范围 {t['receipt']['scope_label']}，"
                    f"数据截至 {t['cutoff']}，{t['evidence']['label']}。依据 {ref['evidence_id']}，主张 {ref['claim_id']}。"
                )
                if t["revision"] != e["revision"] and revision:
                    parts.append(t["note"])
                    add_table(t)
            if e.get("citation"):
                ref = e["citation"]
                t = get(ref)
                if ref.get("annual_filter"):
                    from .specialists.delivery import sheet_row

                    _, row = sheet_row(t, ref["annual_filter"], ref["display_ordinal"])
                    parts.append(f"分表《{row['title']}》。")
                else:
                    row = t["rows"][ref["display_ordinal"] - 1]
                if row["row_key"] != ref["row_key"]:
                    raise Problem("引用行已失效。", 409)
                parts.append(
                    f"原表第 {t['revision']} 轮，第 {ref['display_ordinal']} 行，行键 {ref['row_key']}。"
                )
    return "\n\n".join(p for p in parts if p) + "\n"
