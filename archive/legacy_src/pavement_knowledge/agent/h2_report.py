"""H2 human review sheets, machine-readable provenance and immutable run checks."""

from collections import Counter
import csv
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction_v2.interval_rules import CHECKS

from .condition import verify_sources
from .h1_report import _json, _write_json
from .h2 import REPORTS, bind
from .needs import calendar
from .s1 import OBSERVED
from .tools import Rejected, digest

FILES = {"report.md", "assessments.jsonl", "predictions.jsonl", "directions.jsonl", "rules.json",
         "calendar.csv", "diagnoses.csv", "candidates.csv", "review.csv", "tasks.json", "tickets.json",
         "condition.csv", "repairs.csv", "counterexamples.csv", "direction_review.csv"}
STATUS = {"yes": "两种解释均命中", "no": "未命中", "unknown": "缺项待核", "conflict": "抗滑口径冲突",
          "endpoint_review": "端点待审"}
VERDICT = {"certain_trigger": "明确障碍", "certain_pass": "已评条件通过", "insufficient_data": "资料不足",
           "rule_conflict": "规则冲突", "boundary_uncertain": "区间跨界", None: "未预筛"}
LOC = ["单元ID", "路段", "方向", "车道", "起点米", "终点米"]


def _table(path, header, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)


def _loc(r):
    return [r[k] for k in ("segment_id", "route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m")]


def _condition(rows):
    for r in rows:
        n = r["need"]
        yield [*_loc(r), *[n["observed"][k] for k in OBSERVED], *[n["grades"][k] for k in OBSERVED],
               n["decision_age"], n["design_age"], "、".join(map(str, n["missing_history_years"])),
               STATUS[n["preventive_reference"]["status"]],
               "、".join(n["actions"]), r["source_record_id"], r["detail"]["source_record_id"],
               "、".join(r["h1_tasks"])]


def _diagnoses(rows, policy):
    for r in rows:
        for k in r["need"]["diagnosis_keys"]:
            items = [i["distress_record_id"] for i in r["detail"]["items"] if i["distress_code"] == k]
            yield [*_loc(r), k, "、".join(items) or r["source_record_id"],
                   *policy["checks"].get(k, policy["checks"]["default"]), "病因未确认"]


def _repairs(rows, owners):
    for r in rows:
        for d in r["detail"]["items"]:
            if d["is_patch_trace"] or d["measured_value"] <= 0:
                continue
            yield [*_loc(r), d["distress_record_id"], d["distress_name_cn"], d["severity"], d["measured_value"],
                   d["unit"], d["source_locator"], owners[r["route_id"]],
                   "安全优先" if "safety_recheck" in r["need"]["actions"] else "核查现况",
                   "待核现况及既往处治", "待核", "待核", None, None, None]


def _candidates(rows, policy, prediction):
    for r in rows:
        need = r["need"]
        ref = need["preventive_reference"]
        if ref["status"] not in ("yes", "endpoint_review", "conflict"):
            continue
        forecasts = prediction.get(r["segment_id"], {}).get("methods", {})
        for tid, item in r["observed_methods"].items():
            gaps = [CHECKS.get(k, k) for k in item["gaps"]]
            yield [*_loc(r), STATUS[ref["status"]], tid, policy["labels"].get(tid, tid),
                   VERDICT[item["status"]], "、".join(item["obstacles"]), "。".join(gaps),
                   "需先填充，待验收凭据" if item.get("precondition") else "",
                   VERDICT[forecasts.get(tid, {}).get("status")], "、".join(forecasts.get(tid, {}).get("boundaries", [])),
                   "、".join(k for k in ("safety_recheck", "rehab_review", "decline_review") if k in need["actions"]),
                   "条件备选" if tid in r["conditional_options"] else "暂不列入", "待工程师复核，未放行"]


def _counterexamples(rows):
    for r in rows:
        n = r["need"]
        ref = n["preventive_reference"]["status"]
        flags = []
        if n["preventive_reference"]["endpoint_changes_rows"]:
            flags.append("区间上端点")
        if ref == "yes" and "rehab_review" in n["actions"]:
            flags.append("参考命中与修复复核并存")
        if "decline_review" in n["actions"] and n["grades"]["pci_standard"] == "优":
            flags.append("PCI优但衰减需核实")
        if r["status"] == "pci_fallback" and n["observed"]["rqi"] is not None:
            flags.append("预测降级但有其他实测分项")
        if ref == "yes" and len(r["conditional_options"]) < 2:
            flags.append("条件备选不足两项")
        if flags:
            yield [*_loc(r), "、".join(flags), STATUS[ref], r["source_record_id"],
                   r["detail"]["source_record_id"], None, None, None, None]


def _sheets(out, rows, bound, state):
    owners = {r["route_id"]: r["management_unit"] for r in bound["routes"]}
    policy = bound["policy"]
    _table(out / "condition.csv", [*LOC, *OBSERVED, *(k + "等级" for k in OBSERVED), "决策时效", "设计时效",
           "前五年缺合格同区间记录的年份", "需求参考", "并行复核项", "检测来源", "病害来源", "H1待办"], _condition(rows))
    _table(out / "diagnoses.csv", [*LOC, "现象或指标线索", "记录ID", "解释甲", "解释乙", "辨别检查与反证", "状态"],
           _diagnoses(rows, policy))
    _table(out / "repairs.csv", [*LOC, "明细ID", "病害", "原严重程度", "原检测数量", "单位", "原始单元格",
           "管养单位", "先查事项", "状态", "合同覆盖", "处治时限", "核定维修量", "处治凭据", "复查结果"],
           _repairs(rows, owners))
    _table(out / "candidates.csv", [*LOC, "需求参考", "工法ID", "名称", "实测条件", "障碍字段", "需核材料",
           "前置工序", "预测联合预筛", "预测跨界项", "并行复核", "比选状态", "最终状态"],
           _candidates(rows, policy, state["forecast"]["units"]))
    _table(out / "direction_review.csv", ["路段", "方向", "起点米", "终点米", "评定ID", "结果", "限制", "来源位置"],
           ([r["route_id"], r["direction_code"], r["start_stake_m"], r["end_stake_m"], r["inspection_id"],
             r["result"], "、".join(r["hold"]), r["source_locator"]] for r in state["evidence"]["directions"]
            if r["result"] in ("withheld", "below_good")))
    _table(out / "counterexamples.csv", [*LOC, "争议类型", "需求参考", "检测来源", "病害来源", "工程师需求意见",
           "能推翻原判断的证据及定位", "复核人", "日期"], _counterexamples(rows))
    _table(out / "review.csv", ["任务ID", "路段", "类别", "管养单位", "建议复核角色", "对象数", "复核内容", "票据ID"],
           ([t["task_id"], t["route_id"], t["kind"], t["owner"], t["reviewer"], t["member_count"], t["request"],
             state["tickets"][t["task_id"]]["ticket"]["ticket_id"]] for t in state["tasks"]))
    dates = calendar(bound["routes"], bound["ctx"].decision_date.year)
    _table(out / "calendar.csv", ["路段", "管养单位", "事项", "开始", "结束", "覆盖与触发", "依据", "状态"],
           (list(d.values()) for d in dates))


def _report(rows, bound, state):
    audit, data = state["audit"], state["evidence"]
    act, ref = Counter(audit["actions"]), Counter(audit["reference"])
    pred = state["forecast"]["units"]
    methods = Counter(audit["measured_verdicts"])
    predicted = Counter(audit["predicted_verdicts"])
    crossing = sum(bool(v["boundaries"]) for p in pred.values() for v in p["methods"].values())
    options = Counter(len(r["conditional_options"]) for r in rows if "preventive_review" in r["need"]["actions"])
    common = sum("rehab_review" in r["need"]["actions"] and "preventive_review" in r["need"]["actions"] for r in rows)
    positive = sum(r["detail"]["distress_item_count"] for r in rows)
    held = sum(bool(d["hold"]) for d in data["directions"])
    ctx = bound["ctx"]
    lines = [
        "# H2 路面技术状况、病害与养护需求复核", "",
        f"实测基准年 {ctx.fact_cutoff.year} · 情景日 {ctx.decision_date} · "
        f"[H1 来源](../../agent_h1/{bound['version']['h1_id']}/report.md) · [判定口径及命令](../../../../docs/agent_h2.md)", "",
        f"**{audit['operational']:,} 个运营单元中，{ref['yes']:,} 个在两种区间解释下均命中预防需求参考表。** "
        f"其中 {common:,} 个同时需要核查修复或专项问题。现场证据、地方阈值和工程师意见尚缺，放行 0 个。", "",
        "## 先查哪些位置", "",
        f"1. [安全与维修复查](repairs.csv)涉及 {act['repair_inspection']:,} 个有正值病害的单元、{positive:,} 条病害明细。"
        f"共 {act['safety_recheck']:,} 个单元有坑槽或抗滑低值线索，含只有指标线索的单元，见[分项表](condition.csv)。"
        "请先核现状和处治回执。历史检测量不能直接作为本期维修量。",
        f"2. [病因及反证](diagnoses.csv)列出成对解释和能区分它们的检查。{act['decline_review']:,} 个单元出现衰减线索，"
        "应先核跨年可比性、检测设备及施工时序。",
        f"3. [争议样例](counterexamples.csv)供工程师在副本记录意见。[复核任务](review.csv)共 {len(state['tasks'])} 组，"
        "对象见[逐组清单](tasks.json)。签收待办不会批准工法或改变实测值。", "",
        "## 路段分布", "",
        "下表以车道分析单元计数，列间可重叠。实测分项缺失时仍可依据已有条件排除部分组合。", "",
        "| 路段 | 运营 | 正值病害 | 安全复查 | 修复核查 | 衰减核查 | 需求参考命中 | 命中车道 km |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for route in bound["routes"]:
        sub = [r for r in rows if r["route_id"] == route["route_id"]]
        c = Counter(k for r in sub for k in r["need"]["actions"])
        length = sum(r["segment_length_m"] for r in sub if "preventive_review" in r["need"]["actions"])
        lines.append(f"| {route['display_name']} | {len(sub):,} | {c['repair_inspection']:,} | {c['safety_recheck']:,} | "
                     f"{c['rehab_review']:,} | {c['decline_review']:,} | {c['preventive_review']:,} | {length/1000:.3f} |")
    lines += ["", "## 现有分项记录的等级分布", "",
              "按车道单元原表分值作研究比较。高速公路沥青路面标准 PCI 的优等起点为 92，"
              "其他表列指标为 90。缺值单列，不对 PCI 求平均重建路段分数。", "",
              "| 指标 | 优 | 良 | 中 | 次 | 差 | 缺值 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for k in OBSERVED:
        counts = Counter(r["need"]["grades"][k] for r in rows)
        lines.append("| " + k + " | " + " | ".join(f"{counts[g]:,}" for g in (*"优良中次差", None)) + " |")
    complete = sum(not r["need"]["missing_history_years"] for r in rows)
    lines += ["", f"基准年前五年中，{complete:,} 个单元每年都有同方向、车道、桩号且无质量标记的 PQI 表记录。"
              "此项只检查行覆盖。衰减比较另取最近三期，设备、资料可用时间与分项有效范围仍待核。",
              "", f"[方向级原评定](directions.jsonl)单列 {len(data['directions']):,} 条，"
              f"其中 {held} 条因方向、质量、范围等原因只留定位，详见[方向级复核单](direction_review.csv)。"
              f"其余记录中有 {sum(d['result']=='below_good' for d in data['directions'])} 条已知中及以下记录。"
              "应评范围未确认，不能认定全网达标。", "",
              "## 实测、工法与预测分别怎么看", "",
              " | ".join(f"{STATUS[k]} {ref[k]:,}" for k in STATUS) + "。未命中不排除时间触发或其他养护需求。", "",
              f"- 实测工法比较 {sum(methods.values()):,} 次，其中明确障碍 {methods['certain_trigger']:,} 次，"
              f"资料不足 {methods['insufficient_data']:,} 次，全部已评条件通过 {methods['certain_pass']:,} 次。"
              f"[条件备选](candidates.csv)中有 {options[0]+options[1]} 个命中单元不足两项条件备选。"
              "所有命中单元均缺两项已核实方案，须会审。",
              f"- [预测](predictions.jsonl)分支状态为 `{audit['forecast_status']}`。五项联合区间比较 {sum(predicted.values()):,} 次，"
              f"明确障碍 {predicted['certain_trigger']:,} 次，资料不足 {predicted['insufficient_data']:,} 次。"
              f"另有 {crossing:,} 次含跨界指标，可与资料不足重叠。"
              "降级单元只保留 PCI 趋势。预测不改变实测需求。",
              "- [检查日历](calendar.csv)按Ⅰ级假设列出核查窗口，含事件触发和抗滑周期核查。未认定已执行、逾期或派工。",
              "- [单元证据](assessments.jsonl)按单元 ID 串联 H1、病害原始单元格、实测比较与跨年来源。"
              "[依据和工法规则](rules.json)区分待审参考与已审核工法。[校验清单](manifest.json)记录输入及文件哈希。", ""]
    return "\n".join(lines)


def publish(root, bound, state):
    parent = root / REPORTS
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    active = [r for r in state["observed"] if "need" in r]
    with TemporaryDirectory(dir=parent) as tmp:
        out = Path(tmp)
        _sheets(out, active, bound, state)
        for name, items in (("assessments", state["observed"]), ("directions", state["evidence"]["directions"]),
                            ("predictions", (dict(segment_id=k, **v) for k, v in state["forecast"]["units"].items()))):
            with (out / (name + ".jsonl")).open("w", encoding="utf-8") as stream:
                for r in items:
                    stream.write(_json(r) + "\n")
        _write_json(out / "tasks.json", state["tasks"])
        _write_json(out / "tickets.json", state["tickets"])
        fields = ("rule_id", "standard_version", "source_locator", "source_clause_id", "source_clause_number",
                  "review_status", "rule_modality", "valid_from", "valid_to", "conditions_ast", "applicable_scope")
        approved = {k: [{**{f: r.get(f) for f in fields},
                         "qualification": reg["qualification"]["conditions"].get(r["rule_id"])}
                        for r in reg["rules"]] for k, reg in bound["scoped"].items()}
        _write_json(out / "rules.json", dict(reference=bound["policy"], reviewed_methods=approved))
        (out / "report.md").write_text(_report(active, bound, state), encoding="utf-8")
        manifest = dict(version=bound["version"], audit=state["audit"], raw_files=state["evidence"]["files"],
                        fact_cutoff=bound["ctx"].fact_cutoff.isoformat(), decision_date=bound["ctx"].decision_date.isoformat(),
                        scope=bound["ctx"].allowed_routes, cloud_calls=0, human_review_required=True,
                        files={f: sha256(out / f) for f in sorted(FILES)})
        target = parent / digest(manifest)[:24]
        _write_json(out / "manifest.json", manifest)
        if target.exists():
            if any(sha256(target / f) != sha256(out / f) for f in (*FILES, "manifest.json")):
                raise Rejected("existing_report_differs")
        else:
            out.rename(target)
    return target


def open_h2(root, run_id, principal):
    if not re.fullmatch("[a-f0-9]{24}", run_id):
        raise Rejected("invalid_run_id")
    directory = root / REPORTS / run_id
    manifest = json.loads((directory / "manifest.json").read_text())
    if digest(manifest)[:24] != run_id or set(manifest["files"]) != FILES:
        raise Rejected("invalid_h2_manifest")
    v = manifest["version"]
    bound = bind(root, v["h1_id"], principal, v["revision"])
    if v != bound["version"]:
        raise Rejected("stale_h2_binding")
    verify_sources(root, manifest["raw_files"])
    if any(sha256(directory / f) != expected for f, expected in manifest["files"].items()):
        raise Rejected("h2_report_changed")
    return directory, bound, manifest
