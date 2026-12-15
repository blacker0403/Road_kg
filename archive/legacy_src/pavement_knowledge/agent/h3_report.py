"""Publish immutable H3 research drafts separately from the live, local review state."""

from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from pavement_knowledge.audits.manifest_guard import sha256

from .condition import verify_sources
from .economics import number, yuan
from .h1_report import _json, _write_json
from .h2_report import _table
from .h3 import REPORTS, bind
from .tools import Rejected, digest

FILES = {"report.md", "projects.csv", "projects.jsonl", "options.csv", "sensitivity.csv", "adjacent.csv",
         "accounts.json", "fees.csv", "prices.json", "appendix_d.json", "controls.json", "tasks.json",
         "tickets.json", "review.csv"}
LOC = ["草案ID", "需求ID", "单元ID", "路段", "方向", "车道", "起点米", "终点米"]
WHY = {"special_asset": "桥隧等专用条件待查", "structure_boundary": "结构跨界或覆盖待查",
       "structure_disagreement": "结构资料不一致", "structure_conflict": "结构或厚度冲突",
       "missing_area": "缺检测面积", "no_checked_price": "缺核对过的同工法参考价"}


def _loc(p):
    return [p[k] for k in ("project_id", "need_id", "segment_id", "route_id", "direction_code", "lane_code",
                           "start_stake_m", "end_stake_m")]


def _summary(projects):
    rows = []
    for p in projects:
        m = p["measurement"]
        traffic = m["traffic"][0] if len(m["traffic"]) == 1 else {}
        rows.append([*_loc(p), p["owner"], p["lane_m"], m["asset"], m["layer"], m["area_m2"], m["area_locator"],
                     "、".join(s["structure_id"] for s in m["structures"]), "、".join(WHY[k] for k in p["area_gaps"]),
                     p["condition"]["pqi"], p["condition"]["pci_standard"], p["score_source"],
                     traffic.get("natural_traffic_veh_per_day"), traffic.get("source_locator"),
                     "、".join(p["actions"]), "、".join(p["h2_tasks"]), len(p["options"]),
                     sum(bool(o["main_trial"]) for o in p["options"]), "待补证，保留原需求", None, None, None])
    return rows


def _options(projects, prices):
    for p in projects:
        for o in p["options"]:
            price = prices.get(o["treatment_id"], {})
            trial = o["main_trial"] or {}
            prediction = (p["forecast"] or {}).get("methods", {}).get(o["treatment_id"], {})
            yield [*_loc(p), o["option_id"], o["treatment_id"], o["treatment"], o["observed_check"],
                   "、".join(o["method_gaps"]), p["measurement"]["area_m2"], o["cost_ref_id"],
                   price.get("condition_variant"), price.get("price_min"), price.get("price_max"),
                   price.get("source_locator"), trial.get("low_yuan"), trial.get("high_yuan"),
                   "、".join(WHY[k] for k in o["reference_gap"]),
                   o["precondition"] or "范围待查", "未核合同、前置与交通组织费", None, None, "未放行",
                   (p["forecast"] or {}).get("target_year"), prediction.get("status"),
                   "、".join(prediction.get("boundaries", []))]


def sensitivity_rows(projects):
    """For a single area, calculate the full signed main-cost difference interval A minus B."""
    for p in projects:
        quotes = [o for o in p["options"] if o["main_trial"]]
        for a, b in combinations(quotes, 2):
            x, y = a["main_trial"], b["main_trial"]
            lo = number(x["low_yuan"])-number(y["high_yuan"])
            hi = number(x["high_yuan"])-number(y["low_yuan"])
            status = "可能翻转" if lo < 0 < hi else "存在相等" if lo*hi == 0 else "区间分离"
            yield [p["project_id"], p["segment_id"], a["option_id"], a["treatment"], b["option_id"],
                   b["treatment"], yuan(lo), yuan(hi), status, "按同一检测面积，仅主体参考价，工艺和价格时点待核"]


def by_method(projects):
    methods = {}
    for p in projects:
        for o in p["options"]:
            row = methods.setdefault(o["treatment_id"], dict(treatment=o["treatment"], options=0, trials=0,
                                                              area_m2=0, low_yuan=None, high_yuan=None))
            row["options"] += 1
            if o["main_trial"]:
                row["trials"] += 1
                row["area_m2"] += p["measurement"]["area_m2"]
                for k in ("low_yuan", "high_yuan"):
                    row[k] = yuan(number(row[k] or 0) + number(o["main_trial"][k]))
    return methods


def common_scope(projects, methods):
    """Compare only on the intersection, without requiring every method to be priced."""
    priced = {k for k, v in methods.items() if v["trials"]}
    if len(priced) < 2:
        return {}
    shared = [p for p in projects if {o["treatment_id"] for o in p["options"] if o["main_trial"]} == priced]
    return {k: v for k, v in by_method(shared).items() if k in priced}


def _fees(accounts, projects):
    for a in accounts:
        route, cal = a["route_id"], a["calendar"]
        units = [p for p in projects if p["route_id"] == route]
        yield [route, "检查费", "经常巡查与检查", a["road_km"], "双向路基公里", None, None,
               "按单向工作指标核对，另核桥隧。日历窗口不乘入年度费率"]
        yield [route, "检查费", "定期与专项", None, "计划车道公里或专项工作量", None, None,
               "年度检测车道计划及专项合同未核"]
        yield [route, "日常养护费", "道路综合指标", a["road_km"], "双向路基公里", None, None,
               "核定分摊及已含内容，不乘车道数。桥隧另列"]
        yield [route, "日常养护费", "局部维修复查", None, "核定维修量", len(a["repair_checks"]), None,
               "条数仅为病害线索，复核现况及综合指标、工单、工程是否已含"]
        yield [route, "养护工程费", "预防研究草案", None, "核定处治量", len(units), None,
               "互斥备选逐项见 options.csv，未审核前置和交通组织费"]
        yield [route, "核查依据", "检查和维修编制日历", None, "非计费项", sum(cal.values()), None,
               "包含时段和事件触发，非已完成任务"]
        for kind, key in (("桥梁", "bridge_m"), ("隧道", "tunnel_m")):
            yield [route, "核查依据", kind + "分方向台账", a[key], "米", None, None, "专用计量待核，未套道路指标"]


def _sheets(out, state, pairs):
    projects, accounts = state["projects"], state["daily"]["accounts"]
    _table(out / "projects.csv", [*LOC, "管养单位", "车道米", "原构造物", "结构层类型", "检测面积㎡", "原始面积单元格",
           "结构记录", "普通路段试算限制", "原PQI", "规范PCI", "评分来源", "同年收费断面方向自然车每天", "交通来源",
           "H2复核事项", "H2任务", "互斥备选数", "可试算数", "入库建议", "核准年度", "资金池", "正式MRI"], _summary(projects))
    _table(out / "options.csv", [*LOC, "互斥备选ID", "工法ID", "工法", "H2判断", "工法缺证", "检测面积㎡",
           "价格来源ID", "参考规格", "参考下限元每㎡", "参考上限元每㎡", "价格原文位置", "主体试算下限元", "主体试算上限元",
           "未试算原因", "前置工序", "另计内容", "审定工程量", "审定总价元", "状态", "基线预测年",
           "预测预筛", "预测联合区间跨界项"], _options(projects, state["prices"]))
    _table(out / "sensitivity.csv", ["草案ID", "单元ID", "备选A", "工法A", "备选B", "工法B", "A减B下限元",
           "A减B上限元", "主体参考价顺序", "限制"], pairs)
    _table(out / "adjacent.csv", ["路段", "方向", "车道", "起点米", "终点米", "车道米", "检测面积㎡", "草案ID", "状态"],
           ([r["route_id"], r["direction"], r["lane"], r["start_m"], r["end_m"], r["lane_m"], r["area_m2"],
             "、".join(r["project_ids"]), "仅供合并复查，施工窗口及组织边界未核"] for r in state["adjacent"]))
    _table(out / "fees.csv", ["路段", "科目", "内容", "台账参考量", "口径", "线索数", "核准金额元", "限制"],
           _fees(accounts, projects))
    _table(out / "review.csv", ["任务ID", "路段", "类别", "管养单位", "建议复核人", "对象数", "核查内容", "票据ID"],
           ([t["task_id"], t["route_id"], t["kind"], t["owner"], t["reviewer"], t["member_count"], t["request"],
             state["tickets"][t["task_id"]]["ticket"]["ticket_id"]] for t in state["tasks"]))


def _report(state, bound, methods, common, pairs):
    a, ctx = state["audit"], bound["ctx"]
    changes = {row[0] for row in pairs if row[8] == "可能翻转"}
    actions = Counter(a["h2_actions"])
    lines = [
        "# H3 路面养护投资与项目组合复核", "",
        f"实测基准年 {ctx.fact_cutoff.year} · 研究情景日 {ctx.decision_date} · "
        f"[H2 依据](../../agent_h2/{bound['version']['h2_id']}/report.md) · [使用说明](../../../../docs/agent_h3.md)", "",
        f"**{a['projects']:,} 个预防需求参考命中单元中，{a['eligible_roadbed']:,} 个可用原检测面积做普通路段主体费试算。** "
        f"其余 {a['projects']-a['eligible_roadbed']} 个保留草案，需复核结构分界、桥隧或专用条件。"
        "未核准技术方案、施工范围、资金和措施响应，当前不能给出正式项目名次、投资回报或年度名单。", "",
        "## 先查哪些资料", "",
        f"1. [逐单元草案](projects.csv)共 {a['lane_m']/1000:.3f} 车道公里，原检测面积 {a['checked_area_m2']:,.2f} ㎡。"
        f"{actions['safety_recheck']} 个先核安全现况，{actions['rehab_review']} 个兼有修复或专项复核线索，两者可重叠。"
        "核查现场及 H2 待办后，再决定是否进入预防方案比选。",
        f"2. [结构和施工边界](adjacent.csv)列出 {a['adjacent_runs']} 组可联合复查的相邻区间，涉及 {a['adjacent_members']} 个草案。"
        f"另有 {a['structure_boundaries']} 个单元跨结构边界或覆盖不完整。未核窗口，未自动归并工程。",
        f"3. [主体费用敏感性](sensitivity.csv)按同一单元两两比较，{len(changes)} 个单元存在价格顺序可能翻转的组合。"
        "先核同工艺、同厚度、同基期报价及前置处治，不能仅据区间选定工法。",
        f"4. [复核待办](review.csv)共 {len(state['tasks'])} 组，见[具体对象](tasks.json)。"
        "核对费用口径、工法、资源、措施响应和同池比较规则。签收待办不等于批准。", "",
        "## 各工法的条件试算", "",
        f"[全部备选](options.csv)共 {a['options']:,} 条，其中 {a['matched_prices']:,} 条匹配到已核对的沥青参考价。"
        f"限于单一连续路基结构、检测表与结构表一致、无已知厚度冲突的范围，得到 {a['reference_trials']:,} 条试算。"
        "假设覆盖整个检测面。只计对应规格主体，核定工程量、预处理、合同覆盖、施工组织、税费与基期均待查。", "",
        "| 工法 | 互斥备选 | 试算条数 | 试算检测面积 ㎡ | 主体参考费下限 元 | 上限 元 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for mid, m in sorted(methods.items()):
        price = state["prices"].get(mid)
        label = m["treatment"] + (f"（参考 {price['reference_thickness_cm']:g} cm）" if price else "")
        amounts = [f"{number(m[k]):,.2f}" if m[k] is not None else "待估" for k in ("low_yuan", "high_yuan")]
        area = f"{m['area_m2']:,.2f}" if m["trials"] else "—"
        lines.append(f"| {label} | {m['options']} | {m['trials']} | {area} | {amounts[0]} | {amounts[1]} |")
    lines += ["", "**各行可能覆盖同一单元，严禁相加。** 各工法覆盖不同，表中小计也不能直接作方案优劣排序。"
              "同一工法的参考厚度不能用于填补 H2 设计条件。参见[价格原文定位](prices.json)。", ""]
    if common:
        same = next(iter(common.values()))
        lines += ["## 只看有共同报价的范围", "",
                  f"下列各行均覆盖相同的 {same['trials']} 个单元、{same['area_m2']:,.2f} ㎡。"
                  f"若其中一种工法的参考单价整体变化 1 元/㎡，其主体小计变化 {same['area_m2']:,.2f} 元。"
                  "各行是互斥假设，尚未核实处治厚度、寿命和附加费用。", "",
                  "| 工法 | 同范围主体参考费下限 元 | 上限 元 |", "|---|---:|---:|"]
        for _, m in sorted(common.items()):
            lines.append(f"| {m['treatment']} | {number(m['low_yuan']):,.2f} | {number(m['high_yuan']):,.2f} |")
        lines.append("")
    lines += ["## 路段与费用范围", "",
              "| 路段 | 草案 | 车道 km | 可试算单元 | 可试算检测面积 ㎡ | 双向路基 km | 维修复查条数 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for route in bound["routes"]:
        rid = route["route_id"]
        sub = [p for p in state["projects"] if p["route_id"] == rid]
        priced = [p for p in sub if any(o["main_trial"] for o in p["options"])]
        account = next(x for x in state["daily"]["accounts"] if x["route_id"] == rid)
        lines.append(f"| {route['display_name']} | {len(sub)} | {sum(p['lane_m'] for p in sub)/1000:.3f} | "
                     f"{len(priced)} | {sum(p['measurement']['area_m2'] for p in priced):,.2f} | "
                     f"{number(account['road_km']):.3f} | {len(account['repair_checks'])} |")
    lines += ["", f"[三类费用核对](fees.csv)使用 {a['structure_rows']:,} 条结构台账，双向路基 {a['road_km']} km，"
              f"桥梁 {a['bridge_m']:,.0f} m、隧道 {a['tunnel_m']:,.0f} m 另列。台账生效日期待核。"
              "路基单向综合指标按两方向路基长度相加。定期检测需核对预算年计划车道长度。",
              f"[逐项依据](accounts.json)保留 {a['calendar_windows']:,} 个检查及维修编制窗口和 "
              f"{a['repair_items']:,} 条病害复查线索。尚无核定维修量和合同清单，三类正式费用均未知。", "",
              "## 排序、投资与资源限制", "",
              (f"- H2 基线预测中有 {a['forecast_crossings']:,} 条备选出现联合区间跨界，仅供复核。"
               "预测没有改变实测候选、试算面积或费用。" if a["forecast_status"] == "ok"
               else "- H2 未取得可用预测，保留实测备选，未判断预测跨界。"),
              f"- {a['traffic_sections_mapped']} 个单元有同年收费断面方向自然交通量映射。未换算为 AADT、当量轴次或车道实测。"
              "6.3.1 优先事项需专业复核，缺少同年同资金池范围、排序指标及批准权重，未给真实草案打分。",
              "- 资金、施工机组与窗口、共用分流通道及环保许可未核。资金缺口和资源可行性未知。"
              "无同期审定现金流、折现依据和有无措施响应曲线，未计算真实 PVC、EUAC、养护效益指数和 BCR。", "",
              "## 规范复算与合成验证", "",
              "- [附录 D 复算](appendix_d.json)按表列分项精度复算 10 项，名次及总分均与表 D.4.4 一致。"
              "第 2 项若仅在最后舍入为 39.4，使用表列分项得 39.3。示例赋分仅用于核对。",
              "- [合成情景](controls.json)在 100 万元余额下，前置费 5 万元恰好用尽，5.01 万元超 100 元，"
              "12 万元时合计 107 万元。暂缓乙后仅知甲需 72 万元，仍需复核乙的加强日常费用。上述输入均为示例。",
              "- [完整草案数据](projects.jsonl)保留原始位置、条件备选和 H1/H2 任务编号。"
              "[校验清单](manifest.json)记录输入版本、核查统计及文件哈希。", ""]
    return "\n".join(lines)


def publish(root, bound, state):
    parent = root / REPORTS
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    projects = state["projects"]
    pairs = list(sensitivity_rows(projects))
    methods = by_method(projects)
    common = common_scope(projects, methods)
    with TemporaryDirectory(dir=parent) as tmp:
        out = Path(tmp)
        _sheets(out, state, pairs)
        with (out / "projects.jsonl").open("w", encoding="utf-8") as stream:
            for p in projects:
                stream.write(_json(p) + "\n")
        for file, value in (("prices", dict(kind="reference_only", prices=state["prices"], by_method=methods,
                                            common_scope=common)),
                            ("accounts", state["daily"]["accounts"]), ("appendix_d", state["example"]),
                            ("controls", state["synthetic"]), ("tasks", state["tasks"]), ("tickets", state["tickets"])):
            _write_json(out / (file + ".json"), value)
        (out / "report.md").write_text(_report(state, bound, methods, common, pairs), encoding="utf-8")
        ctx = bound["ctx"]
        manifest = dict(version=bound["version"], audit=state["audit"], limitations=state["limitations"],
                        standards=bound["policy"]["standards"], price_source=bound["policy"]["price_source"],
                        raw_files={**state["files"], **state["daily"]["files"]}, scope=ctx.allowed_routes,
                        fact_cutoff=ctx.fact_cutoff.isoformat(), decision_date=ctx.decision_date.isoformat(),
                        cloud_calls=0, human_review_required=True, files={f: sha256(out / f) for f in sorted(FILES)})
        target = parent / digest(manifest)[:24]
        _write_json(out / "manifest.json", manifest)
        if target.exists():
            if any(sha256(target / f) != sha256(out / f) for f in (*FILES, "manifest.json")):
                raise Rejected("existing_report_differs")
        else:
            out.rename(target)
    return target


def open_h3(root, run_id, principal):
    if not re.fullmatch("[a-f0-9]{24}", run_id):
        raise Rejected("invalid_run_id")
    directory = root / REPORTS / run_id
    manifest = json.loads((directory / "manifest.json").read_text())
    if digest(manifest)[:24] != run_id or set(manifest["files"]) != FILES:
        raise Rejected("invalid_h3_manifest")
    v = manifest["version"]
    bound = bind(root, v["h2_id"], principal, v["revision"])
    if v != bound["version"] or tuple(manifest["scope"]) != bound["ctx"].allowed_routes:
        raise Rejected("stale_h3_binding")
    verify_sources(root, manifest["raw_files"])
    if any(sha256(directory / f) != checksum for f, checksum in manifest["files"].items()):
        raise Rejected("h3_report_changed")
    return directory, bound, manifest
