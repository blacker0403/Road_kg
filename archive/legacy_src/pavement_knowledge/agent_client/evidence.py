"""Typed values, exclusions and local source bindings for maintenance reports."""

from collections import defaultdict
from decimal import Decimal
from fractions import Fraction

from pavement_knowledge.agent.inventory import ACTIVE
from pavement_knowledge.agent.portfolio import road_km

from .specialists import SPECIALS
from .task_state import digest
from .workspace import DIRECTION, FILTERS, TOPICS, clues, location, report, row

MEASURES = {"units": "单元", "lane_km": "车道公里", "direction_km": "方向公里"}
KINDS = {
    "inventory_check": ("reconciled_grid", "同版底册核对", "每个主网格只有一个质量去向"),
    "group_gaps": ("requests", "调阅申请", "不同申请的影响对象可能交叉"),
    "trace_source": ("engineering_observation", "历史检测与原表定位", "入档时间和现场现况待核"),
    "find_cases": ("historical_case", "历史案例类比", "回顾性观察不能代替规范依据或干预效果"),
    "lookup_rule": ("reviewed_registry", "已审规则定位", "核对适用范围和日期，需求参考表另行复核"),
    "assess_need": ("need_screen", "养护需求预筛", "实测、参考对照与正式认定分开"),
    "check_counterevidence": ("hypothesis", "竞争病因假设", "需要现场调查和反证"),
    "compare_methods": ("method_screen", "已审规则预筛", "保留排除条件和缺项，不能据此签认"),
    "check_cost": ("estimate", "量价试算", "检测面积不等于核定工程量"),
    "compare_options": ("estimate", "投资条件比较", "同需求互斥，缺干预响应不能计算效费比"),
    "rank_group": ("ranking_review", "排序条件核对", "缺核定年度、资金池或权重时不排位"),
    "check_register": ("project_library", "项目库副本", "登记库不变，变更后需重新复核"),
    "compare_schedule": ("draft", "年度条件核对", "上年执行、资源和专业签认待核"),
    "assemble_draft": ("research_draft", "年度讨论稿", "假设窗口、备选方案与已核计划分开，未发布"),
    "intake": ("staged_only", "本机暂存资料", "未入库，不用于严格历史或替代原测值"),
    "standards": ("reference_index", "规范定位索引", "待回查版本、适用范围及条文原文"),
    "rolling": ("model_prediction", "模型预测", "按模型情景看覆盖，不能代替实测"),
    "trial": ("hypothesis", "假设试算", "仅供研究，不构成签认或结算"),
    "methods": ("candidate", "预防备选", "需现场、核量、核价与专业复核"),
    "projects": ("candidate", "候选项目", "候选状态不等于列入年度实施计划"),
    "daily": ("draft", "假设巡查窗口", "需核实际等级与执行记录"),
    "annual": ("draft", "年度草案", "资源和签认待核对"),
    "materials": ("draft", "补证任务", "整理材料不会触发审批"),
    "blocked": ("isolated", "隔离记录", "只供追溯和复测"),
    "detail": ("engineering_observation", "历史检测与复核线索", "实际可用日期、现场状况与处治回执待核"),
}


def amount(units, measure):
    if measure == "units":
        return len(units)
    if any(
        u.get("start_m") is None
        or u.get("end_m") is None
        or u["end_m"] <= u["start_m"]
        or not u.get("direction")
        or (measure == "lane_km" and not u.get("lane"))
        for u in units
    ):
        return None
    intervals = [(u["route_id"], u["direction"], u.get("lane"), u["start_m"], u["end_m"]) for u in units]
    km = road_km(intervals, per_lane=measure == "lane_km") or Decimal(0)
    return int(km * 1000)


def value_text(amount_int, measure):
    if amount_int is None:
        return "缺原区间"
    return str(amount_int) if measure == "units" else f"{Decimal(amount_int) / 1000:.3f}"


def ratio(m):
    if m["denominator"] and m["numerator"] is not None:
        return Fraction(m["numerator"], m["denominator"])
    return None


def display_ratio(m):
    f = ratio(m)
    return f"{Decimal(f.numerator) / f.denominator:.2%}" if f is not None else "不可计算"


def metric_cell(population, hits, op, excluded=0):
    missing = [u for u in population if op.metric and u["scores"].get(op.metric) is None]
    denominator = (
        population
        if op.denominator == "all_analyzable_units"
        else [u for u in population if u["scores"].get(op.metric) is not None]
    )

    def fingerprint(items):
        return digest(sorted(u["segment_id"] for u in items))

    n, d = amount(hits, op.measure), amount(denominator, op.measure)
    return {
        "measure": op.measure,
        "unit": MEASURES[op.measure],
        "raw_unit": "个" if op.measure == "units" else "米",
        "precision": 0 if op.measure == "units" else 3,
        "numerator": n,
        "denominator": d,
        "denominator_policy": op.denominator,
        "missing_policy": "exclude_from_hits",
        "matched_units": len(hits),
        "analyzable_units": len(population),
        "denominator_units": len(denominator),
        "missing": len(missing),
        "excluded": excluded,
        "pci_only": sum(u["status"] == "pci_fallback" for u in population),
        "matched_hash": fingerprint(hits),
        "denominator_hash": fingerprint(denominator),
        "state": "missing_interval" if n is None or d is None else "empty_denominator" if not d else "ok",
    }


def rank_rows(rows, order):
    """Rank complete numeric groups before rendering. Unknowns have no rank."""

    def key(r):
        m = r["metrics"]
        return ratio(m) if order == "ratio" else m["numerator"]

    rows.sort(key=lambda r: (key(r) is None, -(key(r) or 0), r["cells"][0]))
    last, rank = None, None
    for i, r in enumerate(rows, 1):
        current = key(r)
        if current is not None and current != last:
            rank = i
        r["rank"] = rank if current is not None else None
        r["tied"] = current is not None and (current == last or (i < len(rows) and key(rows[i]) == current))
        last = current


def grouped_query(ws, op, route):
    ids = set(ws.scope(route))
    labels = {**TOPICS, "rehab": "修复复核", "pci_only": "仅 PCI"}
    actions = {**FILTERS, "rehab": "rehab_review"}
    groups = defaultdict(list)
    excluded = defaultdict(int)
    hits = defaultdict(list)
    for u in ws.units.values():
        if u["route_id"] not in ids:
            continue
        key = {
            "route": ws.routes[u["route_id"]]["name"],
            "direction": DIRECTION[u["direction"]],
            "lane": u["lane"] + " 车道",
            "network": "所选范围",
        }[op.group]
        if u["status"] not in ACTIVE:
            excluded[key] += 1
            continue
        groups[key].append(u)
        score = u["scores"].get(op.metric)
        if op.metric and (score is None or score >= op.lt):
            continue
        conditions = {k for k, a in actions.items() if a in u["actions"]}
        if u["project_id"] in ws.projects:
            conditions.add("projects")
        if u["status"] == "pci_fallback":
            conditions.add("pci_only")
        if set(op.filters) <= conditions:
            hits[key].append(u)
    rows = []
    for key in groups.keys() | excluded.keys():
        m = metric_cell(groups[key], hits[key], op, excluded[key])
        r = row(
            key,
            value_text(m["numerator"], op.measure),
            value_text(m["denominator"], op.measure),
            display_ratio(m),
            m["missing"],
        )
        r["metrics"] = m
        r["examples"] = [
            row(ws.routes[u["route_id"]]["name"], location(u), clues(u), ref=u["segment_id"])
            for u in hits[key][:40]
        ]
        m["examples"] = len(r["examples"])
        rows.append(r)
    rank_rows(rows, op.sort)
    filters = [labels[k] for k in op.filters]
    if op.metric:
        filters.append(f"{op.metric.upper()} < {op.lt:g}")
    unit = MEASURES[op.measure]
    counts = sum(len(items) for items in hits.values())
    matched_groups = sum(bool(x) for x in hits.values())
    population = sum(len(items) for items in groups.values())
    denom = (
        "全部可分析网格"
        if op.denominator == "all_analyzable_units"
        else f"有 {op.metric.upper()} 实测值的可分析网格"
    )
    length = {
        "units": "",
        "lane_km": "按管养段、方向与车道合并重叠区间。",
        "direction_km": "按管养段和方向合并，一条车道命中即覆盖该方向相应区间。",
    }[op.measure]
    title = " ∩ ".join(filters) or "可分析单元"
    if op.measure != "units":
        title += " · " + unit
    order = "占比" if op.sort == "ratio" else "数量" if op.measure == "units" else "长度"
    value = report(
        "query",
        title,
        f"{ws.label(route)}共 {counts:,} 个单元满足条件，{len(rows)} 组中有 {matched_groups} 组命中。按{order}由高到低排列。",
        [
            "分组",
            "符合" + ("（" + unit + "）" if length else ""),
            "分母（" + unit + "）",
            "占比",
            "指标缺测（个）",
        ],
        rows,
        note=f"分母为组内{denom}。{length}指标缺测不计入命中，隔离和其他路面不参与统计。每组最多展示 40 个样本，排序不代表处治优先级。",
    )
    value["population"] = {
        "analyzable_units": population,
        "excluded": sum(excluded.values()),
        "matched_units": counts,
        "groups": len(rows),
        "matched_groups": matched_groups,
        "complete": True,
        "scope_label": ws.label(route),
        "unit": unit,
        "denominator": denom,
        "measure": op.measure,
        "order": op.sort,
        "denominator_policy": op.denominator,
    }
    return value


def bind_evidence(ws, table, context):
    """The receipt belongs to the immutable artifact. Aliases are allocated only at delivery."""
    tool = table["tool"]
    kind, label, limit = KINDS.get(
        tool, ("descriptive", "底册描述性统计", "历史记录需核对现场，不作因果或实施判断")
    )
    if table.get("scenario_id"):
        kind, label, limit = KINDS["trial"]
    if table.get("register_meta", {}).get("delta"):
        kind, label = "hypothesis_only", "项目库变更试验"
    source = {
        "plan": table["plan"],
        "snapshot_sha256": ws.snapshot_sha,
        "as_of": table["cutoff"],
        "scope": table["scope"],
        "source_kind": kind,
        "locators": table["sources"],
        "subject": table.get("ref"),
        "scenario_id": table.get("scenario_id"),
        "method": table["operation"],
        "parent_view": table.get("parent_view_id"),
    }
    evidence_id = digest(source)
    status = "ok" if table["rows"] or table["sources"] else "empty"
    if any(i["decision"] == "needs_review" for i in table.get("investigations", [])):
        status = "needs_review"
    if set(table["signals"]) & {
        "need_selection",
        "missing_resources",
        "forecast_gap",
        "no_sample",
        "no_candidate",
    }:
        status = "missing_input"
    if "isolated" in table["signals"] or tool == "blocked":
        status = "isolated"
    if "partial_investigation" in table["signals"]:
        status = "partial"
    table["evidence"] = {
        **source,
        "evidence_id": evidence_id,
        "label": label,
        "review": "research_only",
        "available_on": None,
        "observed_on": None,
        "limit": limit,
    }
    table["receipt"] = {
        "status": status,
        "receipt_id": table["artifact_id"],
        "tool_version": "client-5" if tool in SPECIALS or tool == "intake" else "client-2",
        "scope_label": ws.label(table["scope"]),
        "action_hash": digest([source, context.get("budget") if tool == "trial" else None]),
        "displayed": len(table["rows"]),
        "gaps": table["signals"],
        "evidence_id": evidence_id,
    }
    for r in table["rows"]:
        if r.get("metrics"):
            r["metrics"].update(row_key=r["row_key"], evidence_id=evidence_id)
            r["claim_id"] = digest([evidence_id, r["row_key"], r["metrics"]])
    table["receipt"]["rows_hash"] = digest(table["rows"])
    table["claim"] = {
        "id": digest([evidence_id, table["answer"], table["artifact_id"]]),
        "kind": kind,
        "evidence_id": evidence_id,
        "artifact_id": table["artifact_id"],
        "text": table["answer"],
        "qualification": limit,
        "verification": "tool_receipt",
    }


def reorder(table, order):
    """Rearrange the previous complete population without querying the current snapshot again."""
    pop = table["population"]
    if not pop["complete"] or len(table["rows"]) != pop["groups"]:
        from .model import Pause

        raise Pause("原表缺少完整分组，不能据此重排名次。")
    value = {k: table[k] for k in ("tool", "title", "columns", "rows", "signals", "note", "sources")}
    value["population"] = {**pop, "order": order}
    rank_rows(value["rows"], order)
    label = "占比" if order == "ratio" else "数量" if pop["measure"] == "units" else "长度"
    value["answer"] = (
        f"{pop['scope_label']}共 {pop['matched_units']:,} 个单元满足条件，{pop['groups']} 组中有 {pop['matched_groups']} 组命中。按{label}由高到低排列。"
    )
    return value
