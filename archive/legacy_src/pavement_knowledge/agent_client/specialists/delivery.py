"""Read an immutable draft once for the linked preview and the complete local export."""

import csv
import io
import json
from hashlib import sha256
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from ..exports import spreadsheet_cell
from ..task_state import PAGE_SIZE, Problem, digest
from .annual import SHEETS, summarize_routes


def select_draft(table, route):
    if table.get("tool") != "assemble_draft" or not table.get("annual") or table.get("released") is not False:
        raise Problem("请打开一份完成对账的年度讨论稿。", 409)
    annual = table["annual"]
    if digest(table.get("sheets")) != annual["sheet_hash"] or set(table["sheets"]) != set(SHEETS):
        raise Problem("原分表与年度稿摘要不一致，请重新核查。", 409)
    routes = [r for r in annual["routes"] if not route or r["route_id"] == route]
    if not routes:
        raise Problem("所选路段不在这份年度稿的范围内。", 422)
    names = {r["name"] for r in routes}
    label = routes[0]["name"] if route else table["receipt"]["scope_label"]
    summary = summarize_routes(routes, table["year"], annual["years"], label)
    sheets = {
        k: {**s, "rows": [row for row in s["rows"] if row[0] in names]} for k, s in table["sheets"].items()
    }
    t = summary["totals"]
    expected = {
        "calendar": t["calendar"],
        "repairs": t["repair_items"],
        "candidates": t["projects"],
        "options": t["options"],
        "coverage": len(names),
        "rolling": len(names) * len(annual["years"]),
    }
    if (
        any(len(sheets[k]["rows"]) != v for k, v in expected.items())
        or sum(summary["months"]) != t["calendar"]
        or (not route and summary != annual["summary"])
    ):
        raise Problem("年度分表未通过同版核对，不能交付。", 409)
    return label, summary, sheets


def annual_page(table, route, sheet, page, month=0):
    label, summary, sheets = select_draft(table, route)
    if sheet not in sheets or page < 1 or not 0 <= month <= 12 or month and sheet != "calendar":
        raise Problem("请核对分表、月份和页码。", 422)
    current = sheets[sheet]
    rows = current["rows"]
    if month:
        rows = [r for r in rows if int(r[2][5:7]) == month]
    start = (page - 1) * PAGE_SIZE
    if start >= max(len(rows), 1):
        raise Problem("页码超出这份分表。", 422)
    bands = []
    if route:
        for i, r in enumerate(sheets["candidates"]["rows"], 1):
            direction, lane, left, right = r[-4:]
            bands.append(
                {
                    "ordinal": i,
                    "description": r[1],
                    "direction": direction,
                    "lane": lane,
                    "start": left,
                    "end": right,
                    "safety": r[4] == "是",
                    "rehab": r[5] == "是",
                }
            )
    return {
        "artifact_id": table["artifact_id"],
        "view_id": table["view_id"],
        "scope_label": label,
        "route": route,
        "plan": table["plan"],
        "cutoff": table["cutoff"],
        "sheet": sheet,
        "month": month,
        "name": current["name"],
        "columns": current["columns"],
        "rows": rows[start : start + PAGE_SIZE],
        "page": page,
        "page_size": PAGE_SIZE,
        "row_count": len(rows),
        "summary": summary,
        "bands": bands,
        "counts": {k: len(s["rows"]) for k, s in sheets.items()},
        "sheet_hash": table["annual"]["sheet_hash"],
    }


def sheet_row(table, filters, number, page=1, relative=False):
    index = number + (page - 1) * PAGE_SIZE if relative else number
    if number < 1 or (relative and number > PAGE_SIZE):
        raise Problem("行号超出当前年度分表。", 422)
    current = annual_page(table, page=(index - 1) // PAGE_SIZE + 1, **filters)
    if index > current["row_count"]:
        raise Problem("行号超出当前年度分表。", 422)
    cells = current["rows"][(index - 1) % PAGE_SIZE]
    name = current["scope_label"] + " · " + current["name"]
    if current["month"]:
        name += f" · {current['month']} 月"
    cite = {k: table[k] for k in ("artifact_id", "view_id", "revision")}
    cite.update(
        title=name,
        annual_filter=filters,
        display_ordinal=index,
        page=current["page"],
        row_key=digest([current["sheet_hash"], filters, index, cells]),
        row_kind="annual_sheet",
    )
    return dict(zip(current["columns"], cells)), cite


def annual_bundle(table, route):
    label, summary, sheets = select_draft(table, route)
    manifest = {
        k: table[k]
        for k in ("artifact_id", "view_id", "plan", "cutoff", "year", "kind", "released", "revision")
    }
    manifest.update(
        scope=label,
        snapshot_sha256=table["evidence"]["snapshot_sha256"],
        sheet_hash=table["annual"]["sheet_hash"],
        summary=summary,
        files={},
    )
    text = [
        f"# {table['year']} 年日常与预防养护讨论稿",
        f"**{label}**　｜　资料截至 {table['cutoff']}　｜　研究稿，未签认、未发布",
        *summary["paragraphs"],
        "## 复核顺序",
        "1. 核对日常养护等级、上一年执行和现有合同。按检查窗口起月计数，跨月只计一次。维修记录和维修单元分列。",
        "2. 先核现场安全、工单及修复线索，再判断结构病因和工法适用条件。各方案试算只涉及主体参考费用，检测面积不能替代核准处治量。",
        "3. 补齐最新检测、地方阈值、工程量、分年资金池和四类资源，再复算排序和占用。核验列入为零不能解释为无需养护。",
        "4. 规划期预测只用于储备复核，不能当作实测或养护收益。目标差额仅覆盖已核片段，优等率差额以百分点计。",
        "## 按起月统计日常窗口",
        " | ".join(f"{i} 月 {v} 个" for i, v in enumerate(summary["months"], 1)),
        "## 同版附件",
        "涉及本地工程资料，按项目资料权限保管。",
    ]
    sink = io.BytesIO()
    with ZipFile(sink, "w") as book:

        def write(name, content):
            book.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)
            manifest["files"][name] = {"sha256": sha256(content).hexdigest()}

        for i, key in enumerate(SHEETS, 1):
            sheet = sheets[key]
            name = f"{i:02d}_{sheet['name']}.csv"
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
            writer.writerow(
                [
                    "行",
                    *sheet["columns"],
                    "导出范围",
                    "计划版本",
                    "资料截止日",
                    "依据编号",
                    "状态",
                    "released",
                ]
            )
            for n, cells in enumerate(sheet["rows"], 1):
                writer.writerow(
                    [
                        spreadsheet_cell(x)
                        for x in [
                            n,
                            *cells,
                            label,
                            table["plan"],
                            table["cutoff"],
                            table["evidence"]["evidence_id"],
                            "研究讨论稿，未发布",
                            "false",
                        ]
                    ]
                )
            write(name, stream.getvalue().encode("utf-8-sig"))
            manifest["files"][name].update(rows=len(sheet["rows"]), sheet=key)
            text.append(f"- [{sheet['name']}]({name})　{len(sheet['rows']):,} 行")
        text.extend(
            [
                "## 版本与复核位置",
                *table["sources"],
                f"计划版本 `{table['plan']}`，依据编号 `{table['evidence']['evidence_id']}`。",
                f"本次范围为{label}。文件摘要及本版各表行数见 `manifest.json`。",
            ]
        )
        write("年度讨论稿.md", ("\n\n".join(text) + "\n").encode())
        book.writestr(
            ZipInfo("manifest.json"),
            json.dumps(manifest, ensure_ascii=False, indent=2).encode(),
            compress_type=ZIP_DEFLATED,
        )
    return sink.getvalue()
