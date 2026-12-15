"""Immutable H4 exports. Empty monetary fields are unknown and never replaced by trial prices."""

import base64
from collections import Counter
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pavement_knowledge.audits.manifest_guard import sha256

from .annual_evidence import read_rows
from .annual_review import MATERIALS
from .h1_report import _write_json
from .h2_report import STATUS, _table
from .tools import Rejected

LABEL = {"full_5": "五项齐备", "pci_fallback": "仅 PCI 趋势", "quality_blocked": "隔离",
         "other_pavement": "其他路面", "historical_variant": "历史变体"}


def _stake(m):
    return f"K{int(m//1000)}+{m%1000:03.0f}"


def _cell(v):
    return "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v


def _tables(out, d, bound, tickets):
    version, year = d["plan_id"], d["years"][0]
    routes = {r["route_id"]: r for r in d["routes"]}

    def table(name, header, rows):
        _table(out / (name+".csv"), ["版本", *header], ([version, *map(_cell, row)] for row in rows))

    def loc(p):
        return [p["route_id"], p["direction"], p["lane"], _stake(p["start_m"]), _stake(p["end_m"])]

    location = ["管养路段", "方向", "车道", "起点桩号", "终点桩号"]
    table("appendix_e1", ["年份", "路线编码", "起点桩号", "终点桩号", "工程量（km）", "路面类型", "技术等级",
          "实施车道", "资金（万元）", "备注", "项目ID", "需求ID", "管养路段", "方向", "养护类型", "对策备选",
          "来源草案", "估算依据", "前期工作", "提议年份", "提议工法", "状态", "原区间车道米"],
          ([p["year"], routes[p["route_id"]]["code"], _stake(p["start_m"]), _stake(p["end_m"]), p["quantity_km"],
            "沥青", "高速公路", p["lane"], None, "、".join(p["holds"]), p["project_id"], "、".join(p["need_ids"]),
            p["route_id"], p["direction"], "预防", "、".join(p["methods"].values()), "、".join(p["members"]),
            "H3 原检测面参考区间，非核准量价", "设计及调查待查", p["proposed_year"],
            p["methods"].get(p["proposed_method"]), "待核候选" if p["status"] == "candidate" else "已退出草案",
            p["lane_m"]] for p in d["projects"]))
    table("daily", ["计划年", "作业ID", "管养路段", "责任单位待核", "事项", "窗口起", "窗口止", "范围",
          "单元ID", "依据", "核定数量", "估算元", "执行与考核"],
          ([year, w["work_id"], w["route_id"], w["owner"], w["task"], w["window_start"], w["window_end"],
            w["scope"], w["segment_id"], w["basis"], w["quantity"], w["cost_yuan"], w["status"]] for w in d["daily"]))
    table("preventive", ["建议表年度", "项目ID", *location, "养护类型", "备选对策", "处治量km", "工程估算元",
          "实施窗口", "管养单位", "补查", "是否列入", "状态", "未列入原因", "H3复核单"],
          ([year, p["project_id"], *loc(p), "预防", "、".join(p["methods"].values()), p["quantity_km"], p["cost_yuan"],
            p["window"], p["owner"], "未初选，待核", "否", "候选待核" if p["status"] == "candidate" else "退出草案",
            "、".join(p["holds"]), "、".join(p["h3"])] for p in d["projects"]))
    table("deferred", ["年度", "管养路段", "待核需求数", "确认达阈暂缓数", "项目ID", "暂缓原因", "加强作业",
          "工作量", "责任单位待核", "复查节点", "新增费用元", "资金与资源", "核查说明"],
          ([year, r["route_id"], r["references"].get("yes", 0), 0, None, None, None, None, r["owner"], None,
            None, "待重核", "阈值与年度决议未签认。不能确认无暂缓需求"] for r in d["routes"]))
    table("follow_up", ["单元ID", *location, "主网格", "原状态", "参考判断", "复查去向", "缺项", "项目ID",
          "原记录", "原始位置", "H1待办", "H2待办", "责任单位待核", "回执"],
          ([u["segment_id"], *loc(u), "否" if u["status"] == "historical_variant" else "是",
            LABEL.get(u["status"], u["status"]), STATUS.get(u["reference"]), u["follow_up"],
            "、".join(u.get("missing", [])), u["project_id"], u["source"], u["locator"], "、".join(u["h1"]),
            "、".join(u["h2"]), routes[u["route_id"]]["owner"], "待补"] for u in d["units"]+d["variants"]))
    table("survey", ["项目ID", *location, "补查项", "任务内容", "状态", "下一复核角色", "证据", "工程师签认"],
          ([p["project_id"], *loc(p), k, v, "初选后启动，现未确认", p["review_route"], None, None]
           for p in d["projects"] if p["status"] == "candidate" for k, v in d["survey"].items()))
    table("resources", ["年度", "管养路段", "资源", "状态", "所需", "可用", "占用", "余额", "核查单位", "核查事项"],
          ([a["year"], a["route_id"], a["kind"], a["status"], a["required"], a["available"], a["used"],
            a["remaining"], a["owner"], a["request"]] for a in d["resources"]))
    table("rolling", ["年度", "管养路段", "日常窗口数", "预防调年提议ID", "核验列入数", "估算元", "预测单元",
          "五项分母", "PCI均值范围", "五项PQI均值范围", "预警期望车道km范围", "年度目标差距", "说明"],
          ([s["year"], s["route_id"], s["calendar"], "、".join(s["proposed"]), len(s["selected"]), s["cost_yuan"],
            s["units"], s["full_5"], _span(s["pci"]), _span(s["pqi"]), _span(s["warning"]), s["target_gap"],
            s["status"]] for s in d["rolling"]))
    keys = ["route_id", "target_year", "model", "scenario", "traffic_growth", "units", "full_5", "pci_mean",
            "full_5_pqi_mean", "warning_lane_km", "cold_start", "age_extrapolation", "traffic_extrapolation", "traffic_missing"]
    table("forecast", [*keys, "knowledge_kind", "advisory_only"],
          ([*[s[k] for k in keys], "model_prediction", True] for s in d["forecasts"]["scenarios"]))
    table("targets", ["管养路段", "台账双方向米", "可对照米", "未纳入米", "正式应评米", "参考项", "参考目标",
          "可用范围值", "可用范围差额", "正式判定", "异常方向评定ID"],
          ([r["route_id"], a["register_m"], a["valid_m"], a["unavailable_m"], a["official_m"], k, target,
            a["values"][k], a["gap"][k], "已知异常待复核" if a["exceptions"] else "无法判断", "、".join(a["exceptions"])]
           for r in d["routes"] for a in [r["rating"]] for k, target in d["targets"].items()))
    table("directions", ["管养路段", "方向", "起点米", "终点米", "方向米", "评定ID", "MQI", "PQI", "纳入对照",
          "限制", "来源"], ([r["route_id"], r["direction_code"], r["start_stake_m"], r["end_stake_m"],
            r["segment_length_m"], r["inspection_id"], r.get("mqi"), r.get("pqi"), "否" if r["hold"] else "是",
            "、".join(r["hold"]), r["source_locator"]] for r in read_rows(bound["h2"] / "directions.jsonl")))
    table("materials", ["管养路段", "材料", "状态", "经营管理单位待核", "复核人", "补件事项", "材料路径", "任务ID", "票据ID"],
          ([t["route_id"], t["title"], _status(t["kind"]), t["owner"], t["reviewer"], t["request"],
            _path(t), t["task_id"], tickets[t["task_id"]]["ticket"]["ticket_id"]] for t in d["tasks"]))


def _span(values):
    return "待更新" if values is None else "～".join(f"{v:.3f}" for v in values)


def _status(kind):
    return "外部成果待补" if kind == "rating" else "执行资料待补" if kind == "execution" else "研究草案待审"


def _path(t):
    return "materials/" + t["route_id"] + "/" + t["kind"] + ".md"


def _material(t, r, d):
    kind, a = t["kind"], r["rating"]
    year, prev = d["years"][0], r["previous_year"]
    period = f"{year}～{d['years'][-1]}" if kind == "planning" else str(prev if kind in ("rating", "execution") else year)
    lines = [f"# {r['name']} · {period} 年{t['title']}", "",
             f"**{_status(kind)}** · 版本 `{d['plan_id']}` · 任务 `{t['task_id']}` · 未报送", "",
             f"拟由经营管理单位编制。台账管养单位为{r['owner']}，主体和属地待核。直属上级单位审核后，"
             "按属地定期报所属地级以上市交通运输主管部门，抄送地级以上市公路管理机构。具体收件单位、周期与模板待确认。",
             "", f"## 本次核查范围", "", f"{_stake(r['start_m'])}～{_stake(r['end_m'])}，台账 {r['road_km']:.3f} 路线公里。"
             f"主网格 {r['grid']:,} 个，运营 {r['operational']:,} 个。可对照 {a['valid_m']/1000:.3f} 方向公里，"
             f"未纳入 {a['unavailable_m']/1000:.3f} 方向公里。正式应评里程待核。", ""]
    if kind == "planning":
        lines += ["## 五年滚动安排", "", "| 年度 | 日常窗口 | PCI 均值范围 | 五项 PQI 均值范围 | 核验工程 | 资金 |",
                  "|---|---:|---:|---:|---:|---|"]
        for s in d["rolling"]:
            if s["route_id"] == r["route_id"]:
                lines.append(f"| {s['year']} | {s['calendar']} | {_span(s['pci'])} | {_span(s['pqi'])} | 0 | 待估 |")
        lines += ["", "模型及交通情景间的极值仅供储备调查。未作养护响应推演。逐年核新检测、前期工作、建设安排及适用政策，"
                  "远期超出预测或文件适用期时更新依据。见[分年表](../../rolling.csv)和[附录 E-1 草案](../../appendix_e1.csv)。"]
    elif kind == "rating":
        lines += ["## 外部年度评定尚未取得", "", f"以下仅为 {d['fact_cutoff'][:4]} 年历史方向记录的研究对照。"
                  "请附年度检测评定报告、委托和应评边界、原始检测日期、分项覆盖、缺测与隔离处置、审核签章及归档时间。",
                  "", "| 对照项 | 参考目标 | 可用范围 |", "|---|---:|---:|"]
        for k, name in (("mqi", "MQI"), ("pqi", "PQI"), ("mqi_excellent_pct", "MQI 优等路率 %"),
                        ("pqi_excellent_pct", "PQI 优等路率 %"), ("below_good", "中及以下单元数")):
            value = a["values"][k]
            lines.append(f"| {name} | {d['targets'][k]} | {'待补' if value is None else f'{value:.3f}'} |")
        lines += ["", f"纳入 {a['valid_rows']} 条，暂留 {a['held_rows']} 条。缺评定时不得用预测替代。"
                  "详见[方向记录](../../directions.csv)和[分母复核](../../targets.csv)。"]
    elif kind == "annual":
        lines += ["## 日常与预防两条支路", "", f"上年执行清单待补。按Ⅰ级假设列 {r['calendar']} 个日历窗口，"
                  f"另有 {r['repair_items']} 条原病害线索。优先核 {r['actions'].get('safety_recheck', 0)} 个安全线索单元，"
                  "查合同覆盖与处治回执，日常费用待核。见[日常表](../../daily.csv)。", "",
                  f"预防候选 {len(r['project_ids'])} 个，原区间共 {r['candidate_m']/1000:.3f} 车道公里。核验列入 0 项，资金待估。"
                  "初选后补查详细损坏、结构、功能、病因及趋势，复核范围、工程量、费用与四类资源。"
                  "见[预防表](../../preventive.csv)、[补查单](../../survey.csv)和[资源表](../../resources.csv)。"]
    else:
        lines += ["## 计划与执行对账", "", f"截至情景日 {d['decision_date']}，{prev} 年未完成全年核销。"
                  "未取得可核对的正式计划及执行资料。不得从建议稿、修补痕迹或空白记录推定已实施或未实施。", "",
                  "| 核对项 | 本版状态 | 需附依据 |", "|---|---|---|",
                  "| 计划与调整 | 待补 | 批复及项目明细、变更理由和审核记录 |",
                  "| 实际完成与资金 | 待补 | 开完工日期、范围、计量、工单考核、验收及支付凭据 |",
                  "| 结转或未完成 | 待补 | 原项目编号、未完成原因、剩余量、费用、工作窗口及处置责任人 |",
                  "| 取消或退出 | 待补 | 依据、复核意见、遗留需求和日常保障 |", "",
                  "取得清单后逐条核对范围与重复项。现有草案不能直接认作上年结转。"]
    if kind in ("annual", "planning"):
        lines += ["", "## 待核项目 ID", "", "、".join(r["project_ids"]) or "本版无在库候选。"]
    lines += ["", f"**复核建议**　{t['reviewer']}负责核查。{t['request']}", "",
              "核对[广东办法第十一、十二、三十三条](https://www.zhanjiang.gov.cn/zjsfw/bmdh/glswzx/zwgk/zcfg/content/mpost_2157637.html)。"
              "本地待审稿未签发、未外发。[返回全网报告](../../report.md)", ""]
    return "\n".join(lines)


def _report(d):
    a, y = d["audit"], d["years"][0]
    actions = Counter(a["actions"])
    distress = sum((Counter(r["distress"]) for r in d["routes"]), Counter())
    lines = [f"# {y} 年路网养护决策分析与滚动规划建议", "",
             f"版本 `{d['plan_id']}` · 第 {d['revision']} 版 · 情景日 {d['decision_date']} · 事实截止 {d['fact_cutoff']} · 研究待审", "",
             f"**优先核实 {actions['safety_recheck']} 个安全线索单元，补齐上年执行和最新评定。** "
             f"本版保留 {a['active']} 个在审预防候选，核验列入 0 项。预算、正式工程量和三类费用未知。"
             "待审状态不能说明没有养护需求。未签发、报送或派工。", "",
             "[打开同版工作台](workbench.html) · [材料清单](materials.csv) · [版本变更](delta.json) · "
             f"[H3 量价依据](../../agent_h3/{d['h3_run']}/report.md) · [口径和命令](../../../../docs/agent_h4.md)", "",
             "## 1　基本情况", "",
             f"{len(d['routes'])} 个管养路段，共 {sum(r['road_km'] for r in d['routes']):.3f} 路线公里。"
             f"{a['grid']:,} 个主网格中，{a['operational']:,} 个运营，{a['held'].get('quality_blocked',0)} 个隔离，"
             f"{a['held'].get('other_pavement',0)} 个其他路面。另有 {a['historical_variants']} 个历史变体，仅保留定位。", "",
             "## 2　历史评定与目标核查", "",
             f"[方向级记录](directions.csv)中，{a['direction_m']/1000:.3f} 方向公里可作研究对照，"
             f"台账双向长度中另有 {a['unavailable_direction_m']/1000:.3f} 方向公里未纳入。"
             "按可用方向长度加权计算均值和优等路率。隔离及其他暂留记录不参与。"
             "主管部门应评范围、最新外部评定和登记时间待核，不能认定达标。[逐项参考差额](targets.csv)", "",
             "| 管养路段 | 主网格 | 运营 | 可对照方向 km | 未纳入方向 km | 安全复查 | 在审项目 | 四类材料 |",
             "|---|---:|---:|---:|---:|---:|---:|---|"]
    for r in d["routes"]:
        links = " · ".join(f"[{label}](materials/{r['route_id']}/{key}.md)"
                           for key, label in zip(MATERIALS, ("规划", "评定", "年度", "执行")))
        lines.append(f"| {r['name']} | {r['grid']:,} | {r['operational']:,} | {r['rating']['valid_m']/1000:.3f} "
                     f"| {r['rating']['unavailable_m']/1000:.3f} | {r['actions'].get('safety_recheck',0)} "
                     f"| {len(r['project_ids'])} | {links} |")
    lines += ["", "## 3　典型病害与现场复核", "",
              f"原表 {a['repair_items']:,} 条正值病害涉及 {actions['repair_inspection']:,} 个单元。按原条目计数，"
              + "、".join(f"{k} {v} 条" for k, v in distress.most_common(5)) + "。"
              "坑槽、抗滑等安全线索先查现况和既往处治，不能等待年度轮转。数量和不同量纲不相加。", "",
              "## 4　历史变化", "",
              f"{actions['decline_review']} 个单元有连续三期衰减复核线索。先核对检测设备、分项覆盖及施工时序。"
              "不能将评分变化归因为工法效果。见"
              f"[H2 历史记录](../../agent_h2/{d['h2_run']}/assessments.jsonl)。", "",
              "## 5　养护需求", "",
              f"{a['needs']} 个参考命中单元对应 {a['options']:,} 个互斥备选。"
              f"另有 {actions['rehab_review']:,} 个单元涉及修复或专项复核，可与预防、日常及安全线索重叠。"
              "逐单元查[补测与转办表](follow_up.csv)，逐项目查[补查清单](survey.csv)。", "",
              "## 6　滚动规划建议", "",
              f"{y}～{d['years'][-1]} 年按[五年表](rolling.csv)复核。"
              f"[项目库 E-1 草案](appendix_e1.csv)中的在审原区间合计 {a['candidate_m']/1000:.3f} 车道公里，"
              "没有核准处治量和实施年。每年至少核对一次最新检测、前期工作与建设计划。", "",
              f"[模型情景](forecast.csv)覆盖 {', '.join(map(str,a['forecast_years'])) or '暂无可用年份'}。"
              "各年仅作无措施储备对照。PCI 覆盖运营单元，PQI 只取五项齐备子集。预警期望车道公里为原区间长度乘 PCI 低于 90 的模型概率再求和。"
              "不同模型和交通情景的极值不表示置信区间。超出覆盖的年份留空，逐年复核广东办法有效期及替代文件。", "",
              "## 7　年度建议与执行跟踪", "",
              f"先补 {y-1} 年批复、实际完成、取消和结转。按Ⅰ级假设重建 {y} 年 {a['calendar']:,} 个日历窗口，"
              "含事件和维修编制窗口。未按窗口乘费率，未核定工单数量。复核设备、材料、价格变化、合同已含项和桥隧分界。", "",
              "- [日常养护年度建议表](daily.csv)和[预防养护工程年度建议表](preventive.csv)分列。工程表保留未列入的原因，"
              "初选后须复查病害、结构、功能、病因和趋势，重核方案、范围、量价与资源。",
              "- [暂缓及加强日常养护表](deferred.csv)按路段列待核需求。尚未取得达阈确认，未创建虚拟延期工单。"
              "确认后逐项目核工作量、复查时间、责任与新增资金，缺口交管理者。",
              "- [资源平衡表](resources.csv)分别核资金、施工、交通、环保。缺资料时不作可行性承诺，不以预防专项抵扣日常费用。",
              "- [反馈要求](feedback.json)将日常计量考核、实际完成、工程交验和独立后评估分开。"
              "微表处按 5220 第 5.3 节、就地热再生按第 5.5 节核对。SMA 表面层抗滑补充说明仅按实际工法、设计与验收阶段匹配。",
              "", "按[同版快照](snapshot.json)回查单元、原始位置、预筛缺项及上游复核单。"
              "[文件摘要](manifest.json)与[待办票据](tickets.json)保留生成时状态。签收不改变本版工程结论。", ""]
    return "\n".join(lines)


def _offline(root, path, data):
    # Reuse exactly the live panel and snapshot. The file also opens under file:// with no server.
    payload = base64.b64encode(gzip.compress((path / "snapshot.json").read_bytes(), mtime=0)).decode()
    js = (root / "app/annual_plan.js").read_text()
    css = (root / "app/annual_plan.css").read_text()
    (path / "workbench.html").write_text(f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:">
<title>{data['years'][0]} 年养护规划与年度建议</title>
<style>body{{margin:0;background:#f4f6f8}}{css}</style>
<main id="annual-plan">正在核对本地方案…</main>
<script type="module">
{js}
const host = document.getElementById("annual-plan");
try {{
  const zipped = Uint8Array.from(atob("{payload}"), c => c.charCodeAt(0));
  const stream = new Blob([zipped]).stream().pipeThrough(new DecompressionStream("gzip"));
  await loadPlan(host, await new Response(stream).arrayBuffer(), "{sha256(path / 'snapshot.json')}");
}} catch (e) {{
  host.textContent = "无法核对快照。请使用支持本地解压的新版浏览器，或从预测工作区选择原始快照。";
}}
</script></html>""", encoding="utf-8")


def publish(target, bound, data, tickets, root):
    if (data["plan_id"] != target.name or data["released"] is not False
            or set(tickets) != {t["task_id"] for t in data["tasks"]}):
        raise Rejected("plan_publication_mismatch")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        out = Path(tmp)
        with (out / "snapshot.json").open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
        for name, value in (("delta", data["delta"]), ("tasks", data["tasks"]), ("tickets", tickets),
                            ("feedback", dict(requirements=data["feedback_requirements"], receipts=data["feedback"]))):
            _write_json(out / (name+".json"), value)
        _tables(out, data, bound, tickets)
        routes = {r["route_id"]: r for r in data["routes"]}
        for t in data["tasks"]:
            file = out / _path(t)
            if not file.resolve().is_relative_to(out):
                raise Rejected("material_outside_package")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(_material(t, routes[t["route_id"]], data), encoding="utf-8")
        (out / "report.md").write_text(_report(data), encoding="utf-8")
        _offline(root, out, data)
        manifest = dict(version=bound["version"], audit=data["audit"], standards=bound["policy"]["standards"],
                        cloud_calls=0, submissions=0, released=False, human_review_required=True,
                        files={str(f.relative_to(out)): sha256(f) for f in sorted(out.rglob("*")) if f.is_file()})
        _write_json(out / "manifest.json", manifest)
        out.rename(target)
