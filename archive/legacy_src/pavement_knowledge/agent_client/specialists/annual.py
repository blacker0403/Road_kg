"""A4. Render each table, chart and export from a single, fully reconciled scope."""

from collections import Counter
from datetime import date

from pavement_knowledge.agent.annual_snapshot import daily_work
from pavement_knowledge.agent.plan_library import check_partition
from pavement_knowledge.agent.tools import Rejected, digest

from ..workspace import DIRECTION, location, report, row
from .investment import option_cost, price_basis

SHEETS = {
    "coverage": ("网格覆盖", ["网格", "五项齐备", "仅 PCI", "隔离", "其他路面", "底册成员摘要"]),
    "calendar": (
        "日常窗口",
        [
            "作业",
            "起日",
            "止日",
            "作业范围",
            "责任单位",
            "依据",
            "执行情况",
            "工程量",
            "费用（元）",
            "工作键",
        ],
    ),
    "repairs": ("维修复查", ["位置", "线索", "复核事项", "责任单位", "执行情况", "依据", "单元键", "工作键"]),
    "candidates": (
        "预防候选",
        [
            "位置",
            "长度（车道米）",
            "备选数",
            "安全复查",
            "修复复核",
            "待办",
            "年度",
            "已核列入",
            "工程量（km）",
            "估算（元）",
            "需求键",
            "项目键",
            "方向",
            "车道",
            "起点（米）",
            "终点（米）",
        ],
    ),
    "options": (
        "互斥备选",
        [
            "位置",
            "工法",
            "检测面积（㎡）",
            "主体参考试算（元）",
            "核准量",
            "核准费（元）",
            "效费比",
            "技术缺项",
            "需求键",
            "备选键",
        ],
    ),
    "resources": ("年度资源", ["年度", "资源", "要求", "情况", "责任单位", "需求", "可用", "剩余"]),
    "rolling": (
        "规划期",
        [
            "年度",
            "预测情景数",
            "标准 PCI 均值范围",
            "五项 PQI 均值范围",
            "日常窗口",
            "核验列入",
            "资金（元）",
            "情况",
        ],
    ),
    "targets": (
        "目标复核",
        ["指标", "研究参照", "已核片段值", "差距", "可用方向米", "待核方向米", "正式评定"],
    ),
    "review": ("补件与转办", ["核查角色", "材料", "成员数", "影响", "来源文件"]),
}

SUMMARY_COLUMNS = [
    "管养路段",
    "网格",
    "巡查窗口",
    "维修单元",
    "维修记录",
    "预防候选",
    "互斥备选",
    "安全交叉",
    "修复交叉",
    "核验列入",
]
TOTALS = (
    "grid",
    "calendar",
    "repair_units",
    "repair_items",
    "projects",
    "options",
    "safety",
    "rehab",
    "selected",
)
ANCHORS = [
    "JTG/T 5310—2026 · 3.1.6、3.3.6、6.2～6.4、7.1～7.4、附录 D 与 E",
    "JTG 5110—2023 · 4.3～4.5、5.3.1",
    "JTG 5142—2019 · 4.3、5.4",
    "JTG/T 5142-01—2021 · 4.2～4.4、6.2",
]
NOTE = "研究讨论稿，未发布。历史线索须现场复核。窗口按Ⅰ级假设，互斥备选不能相加，预测不能作为实测或干预收益。"


def span(values):
    return "缺预测" if values is None else "～".join(f"{x:.2f}" for x in values)


def schedule(ws, rid, ref):
    r = ws.routes[rid]
    resources = [x for x in ws.s["resources"] if x["route_id"] == rid]
    if not resources or {x["kind"] for x in resources} != set(ws.bound["policy"]["resources"]):
        raise Rejected("incomplete_schedule")
    rows = [row(r["name"], "上年执行", "待核", "逐项核对批复、完成、取消、结转与原因")]
    rows.extend(row(r["name"], v["kind"], v["status"], v["request"]) for v in resources)
    rows.extend(row(r["name"], k, "待补", label) for k, label in ws.s["survey"].items())
    return report(
        "compare_schedule",
        "初选、补查与年度安排",
        f"{r['name']}核验列入 {len(r['selected'])} 项。上年执行和四类资源仍待核。",
        ["路段", "类别", "状态", "补查或转办"],
        rows,
        signals=["missing_resources"],
        sources=ANCHORS,
        note="实际达阈而未列入者应加强日常养护。本版达阈依据未核，不把全部候选自动列为暂缓项目。",
    )


def need_slice(ws, rid, ref):
    units = [u for u in ws.s["units"] if u["route_id"] == rid]
    counts = Counter(a for u in units for a in u["actions"])
    if counts != ws.routes[rid]["actions"]:
        raise Rejected("unreconciled_actions")
    if any((u["reference"] == "yes") != bool(u["project_id"]) for u in units):
        raise Rejected("unbound_demand")
    return {"actions": counts, "signals": ["site_receipt_required"]}


def draft_slice(ws, rid, ref):
    s = ws.s
    r = ws.routes[rid]
    sections = {key: [] for key in SHEETS}

    def add(key, *values):
        if len(values) != len(SHEETS[key][1]):
            raise Rejected("invalid_sheet")
        sections[key].append([r["name"], *["待核" if v is None else v for v in values]])

    all_daily = {w["work_id"]: w for w in s["daily"] if w["route_id"] == rid}
    if len(all_daily) != sum(w["route_id"] == rid for w in s["daily"]):
        raise Rejected("duplicate_daily_work")
    original = next(x for x in ws.bound["routes"] if x["route_id"] == rid)
    windows = {w["work_id"]: w for w in daily_work([original], ws.year, [])}
    if windows != {k: w for k, w in all_daily.items() if w["window_start"]} or len(windows) != r["calendar"]:
        raise Rejected("calendar_mismatch")
    monthly = Counter()
    repair_keys = set()
    for w in sorted(all_daily.values(), key=lambda w: w["window_start"] or ""):
        if w["window_start"]:
            monthly[date.fromisoformat(w["window_start"]).month] += 1
            add(
                "calendar",
                w["task"],
                w["window_start"],
                w["window_end"],
                w["scope"],
                w["owner"],
                w["basis"],
                w["status"],
                w["quantity"],
                w["cost_yuan"],
                w["work_id"],
            )
        else:
            u = ws.units[w["segment_id"]]
            if u["route_id"] != rid or not any(
                "R-" + d["work_id"] == w["work_id"] and d["locator"] == w["basis"]
                for d in u.get("distress", [])
            ):
                raise Rejected("unbound_repair")
            add(
                "repairs",
                location(u),
                w["task"],
                w["scope"],
                w["owner"],
                w["status"],
                w["basis"],
                u["segment_id"],
                w["work_id"],
            )
            repair_keys.add(u["segment_id"])
    if len(sections["repairs"]) != r["repair_items"] or len(repair_keys) != r["actions"].get(
        "repair_inspection", 0
    ):
        raise Rejected("repair_count_mismatch")

    atoms = {k: v for k, v in s["atoms"].items() if v["route_id"] == rid}
    all_projects = {p["project_id"]: p for p in s["projects"] if p["route_id"] == rid}
    check_partition(all_projects, atoms)
    projects = [p for p in all_projects.values() if p["status"] == "candidate"]
    if set(r["project_ids"]) != {p["project_id"] for p in projects}:
        raise Rejected("project_inventory_mismatch")
    price = price_basis(ws)
    safety = rehab = 0
    for p in sorted(projects, key=lambda v: (v["start_m"], v["direction"], v["lane"])):
        safe = "safety_recheck" in p["upstream_checks"]
        fix = "rehab_review" in p["upstream_checks"]
        safety += safe
        rehab += fix
        add(
            "candidates",
            location(p),
            p["lane_m"],
            len(p["methods"]),
            "是" if safe else "否",
            "是" if fix else "否",
            "、".join(p["holds"]),
            p["proposed_year"],
            "是" if p["selected"] else "否",
            p["quantity_km"],
            p["cost_yuan"],
            "、".join(p["need_ids"]),
            p["project_id"],
            DIRECTION[p["direction"]],
            p["lane"],
            p["start_m"],
            p["end_m"],
        )
        for member in p["members"]:
            atom = atoms[member]
            if {o["treatment_id"] for o in atom["options"]} != p["methods"].keys():
                raise Rejected("unbound_options")
            for o in atom["options"]:
                add(
                    "options",
                    location(ws.units[atom["segment_id"]]),
                    o["treatment"],
                    atom["measurement"]["area_m2"],
                    option_cost(atom, o, price),
                    o["approved_quantity"],
                    o["approved_cost_yuan"],
                    None,
                    "、".join(s["checks"].get(k, k) for k in o["method_gaps"]) or "待现场复核",
                    atom["need_id"],
                    o["option_id"],
                )
    if len({row[-1] for row in sections["options"]}) != len(sections["options"]):
        raise Rejected("duplicate_option")
    for x in s["resources"]:
        if x["route_id"] == rid:
            add(
                "resources",
                x["year"],
                x["kind"],
                x["request"],
                x["status"],
                x["owner"],
                x["required"],
                x["available"],
                x["remaining"],
            )
    for x in s["rolling"]:
        if x["route_id"] == rid:
            if not x["scenarios"] and any(x[k] is not None for k in ("pci", "pqi", "warning")):
                raise Rejected("invented_forecast")
            add(
                "rolling",
                x["year"],
                x["scenarios"],
                span(x["pci"]),
                span(x["pqi"]),
                x["calendar"],
                len(x["selected"]),
                x["cost_yuan"],
                x["status"],
            )
    if (
        [v[1] for v in sections["rolling"]] != s["years"]
        or len(sections["resources"]) != len(ws.bound["policy"]["resources"])
        or {v[2] for v in sections["resources"]} != set(ws.bound["policy"]["resources"])
    ):
        raise Rejected("incomplete_plan")
    rating = r["rating"]
    labels = {
        "mqi": "MQI（分）",
        "pqi": "PQI（分）",
        "mqi_excellent_pct": "MQI 优等率（%）",
        "pqi_excellent_pct": "PQI 优等率（%）",
        "below_good": "中及以下（单元数）",
    }
    for k, value in s["targets"].items():
        add(
            "targets",
            labels.get(k, k),
            value,
            rating["values"].get(k),
            rating["gap"].get(k),
            rating["valid_m"],
            rating["unavailable_m"],
            "待核",
        )
    totals = dict(
        grid=r["grid"],
        calendar=len(windows),
        repair_units=len(repair_keys),
        repair_items=len(sections["repairs"]),
        projects=len(projects),
        options=len(sections["options"]),
        safety=safety,
        rehab=rehab,
        selected=len(r["selected"]),
        **{k: r["counts"].get(k, 0) for k in ("full_5", "pci_fallback", "quality_blocked", "other_pavement")},
    )
    return {
        "route_id": rid,
        "name": r["name"],
        "totals": totals,
        "sheets": sections,
        "months": [monthly[k] for k in range(1, 13)],
        "missing_years": [v[1] for v in sections["rolling"] if not v[2]],
        "signals": ["missing_resources", "forecast_gap"],
    }


def summarize_routes(routes, year, years, label):
    totals = Counter()
    for item in routes:
        totals.update(item["totals"])
    t = totals
    missing = sorted({y for item in routes for y in item["missing_years"]})
    prediction = (
        "、".join(map(str, missing)) + " 年缺预测，需补充同口径预测。"
        if missing
        else "各年仍需核实模型情景及区间。"
    )
    paragraphs = [
        f"{label} · {year} 年养护讨论稿。核对 {t['grid']:,} 个主网格，五项齐备 {t['full_5']:,} 个，仅 PCI {t['pci_fallback']:,} 个，隔离 {t['quality_blocked']:,} 个，其他路面 {t['other_pavement']:,} 个。",
        f"日常养护按Ⅰ级假设保留 {t['calendar']:,} 个巡查与检查窗口。{t['repair_units']:,} 个单元涉及 {t['repair_items']:,} 条维修复查记录，先核现况、合同覆盖和处治回执。",
        f"预防储备有 {t['projects']:,} 个候选、{t['options']:,} 个互斥备选。其中 {t['safety']} 项需核安全线索，{t['rehab']} 项需核修复或专项条件，两组可交叉。",
        f"核验列入 {t['selected']} 项。先核上年执行、最新实测、病因、地方阈值与量价，再核资金、施工、交通和环保。达阈未列入的路段应加强日常养护，当前缺少确认依据。",
        f"{years[0]}～{years[-1]} 年滚动规划中，{prediction}暂无可比干预响应和经核定的投资排序，不能据此认定没有需求。",
    ]
    return {
        "totals": dict(totals),
        "missing_years": missing,
        "paragraphs": paragraphs,
        "months": [sum(r["months"][i] for r in routes) for i in range(12)],
    }


def assemble(ws, route, packets):
    expected = ws.scope(route)
    if set(packets) != set(expected):
        raise Rejected("missing_route_slice")
    routes = []
    sheets = {
        k: {"name": name, "columns": ["管养路段", *columns], "rows": []}
        for k, (name, columns) in SHEETS.items()
    }
    rows = []
    for rid in expected:
        parts = packets[rid]
        draft = parts["assemble_draft"]
        coverage = parts["inventory_check"]["coverage"]
        t = draft["totals"]
        if (
            draft["route_id"] != rid
            or coverage["grid"] != t["grid"]
            or len(parts["rank_group"]["rows"]) != t["projects"]
            or parts["review_needs"]["actions"].get("repair_inspection", 0) != t["repair_units"]
        ):
            raise Rejected("specialist_reconciliation_failed")
        data = draft["sheets"]
        data["coverage"] = [
            [
                draft["name"],
                t["grid"],
                t["full_5"],
                t["pci_fallback"],
                t["quality_blocked"],
                t["other_pavement"],
                coverage["membership"],
            ]
        ]
        data["review"] = [v["cells"] for v in parts["group_gaps"]["rows"]]
        for key, items in data.items():
            if any(x[0] != draft["name"] or len(x) != len(sheets[key]["columns"]) for x in items):
                raise Rejected("invalid_annual_row")
            sheets[key]["rows"].extend(items)
        rows.append(dict(row(draft["name"], *(t[k] for k in TOTALS)), _identity=("annual_route", rid)))
        routes.append({k: v for k, v in draft.items() if k not in ("sheets", "signals")})
    summary = summarize_routes(routes, ws.year, ws.s["years"], ws.label(route))
    if set(expected) == set(ws.routes):
        t = summary["totals"]
        for k in ("grid", "calendar", "repair_items", "options", "selected"):
            if t[k] != ws.s["audit"][k]:
                raise Rejected("unreconciled_annual_total")
        if (
            t["projects"] != ws.s["audit"]["active"]
            or t["repair_units"] != ws.s["audit"]["actions"]["repair_inspection"]
        ):
            raise Rejected("unreconciled_annual_members")
    result = report(
        "assemble_draft",
        f"{ws.year} · 日常与预防养护年度讨论稿",
        "\n\n".join(summary["paragraphs"]),
        SUMMARY_COLUMNS,
        rows,
        note=NOTE,
        signals=["missing_resources"] + (["forecast_gap"] if summary["missing_years"] else []),
        sources=[*ANCHORS, "H4 登记研究稿 · " + ws.folder.name],
    )
    return {
        **result,
        "kind": "research_draft",
        "released": False,
        "sheets": sheets,
        "annual": {
            "routes": routes,
            "summary": summary,
            "years": ws.s["years"],
            "sheets": {k: v["name"] for k, v in sheets.items()},
            "sheet_hash": digest(sheets),
        },
    }
