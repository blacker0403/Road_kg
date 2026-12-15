"""Local, immutable forks of the registered two-project H4 scheduling example."""

import json
import re
from decimal import Decimal

from pydantic import ValidationError

from pavement_knowledge.agent.annual_trial import AnnualTrial
from pavement_knowledge.agent.tools import Rejected

from .impact import run_verified
from .model import Pause
from .task_state import Problem, ScenarioEdit, uid
from .workspace import report, row

STATUS = {
    "conditional_suggestion": "有条件建议",
    "deferred": "暂缓",
    "initial_pending_survey": "仅初选",
    "return_for_review": "退回复核",
    "pending": "待核",
    "prior_closed": "上年关闭",
}
FINDINGS = {
    "cause": "病因",
    "method": "工法",
    "new_measurement": "新测值",
    "quantity": "数量",
    "price": "价格",
    "budget": "预算依据",
    "window": "窗口",
    "unchanged": "无变化",
}
BALANCES = ("available_yuan", "engineering_yuan", "enhanced_yuan", "remaining_yuan")
BASIS = "仅为新博两处候选的假设试排，未发布。达阈、工程量、价格、上年执行和回执均为示例，不能用于签认。"
SOURCE = "本机两处假设_同基期包干价"


def money(value):
    if value is None:
        return "待核"
    return f"{Decimal(str(value)):,.2f} 元"


def as_yuan(value):
    number = Decimal(value.value) * (10000 if value.unit == "万元" else 1)
    if number < 0 or number > 10**11 or number != number.quantize(Decimal(".01")):
        raise Pause("请填写非负金额，换算为元后精确到分。")
    return number


def numeric(amount):
    result = int(amount) if amount == int(amount) else float(amount)
    if amount < 0 or Decimal(str(result)) != amount:
        raise Pause("减额超过总额或金额精度无法核对。")
    return result


def parse_changes(text, active):
    """Parse local-only example changes. Unknown values are never inferred by a remote model."""
    if re.search(r"回到|切回|退出|结束试算|返回", text) and re.search(
        r"原稿|真实|登记|基线|情景|试算|试排", text
    ):
        return "baseline"
    start = bool(
        re.search(
            r"(?:首选窗口|共用通道|两处.*首选|乙.*(?:后挪|换期)|示例.*(?:窗口|换期|试排)|(?:窗口|换期).*示例)",
            text,
        )
    )
    if (
        not active
        and not start
        and not (
            re.search(r"假设|示例|试排|试算|情景", text) and re.search(r"总额|总池|预算|窗口|换期|试排", text)
        )
    ):
        return
    if re.search(r"批准|签认通过|派工|发布|上报|审批|下发", text):
        raise Pause("假设试排不能批准、发布或派工。")
    if re.search(r"净预防|净额改|其他资金池|跨池|第二个池|合并资金|万元/|单价改为", text):
        raise Pause("本例只调整示例总池或项目包干总价。不能混用净预防资金、单价或外部资金池。")
    changes = []
    if re.search(r"首选窗口|共用通道|都按首选", text):
        changes.append({"kind": "conflict"})
    elif re.search(r"往后挪|后移|换期|加.*窗口|备选窗口|错开|另一个窗口|延后", text):
        changes.append({"kind": "shift"})
    if "工程师" in text:
        if "乙" not in text or "甲" in text:
            raise Pause("当前示例仅支持调整乙的工程师回执。")
        if re.search(r"拿掉|撤掉|删除|缺少?|去掉|没有", text):
            changes.append({"kind": "remove_engineer"})
        elif re.search(r"恢复|补回", text):
            changes.append({"kind": "restore_engineer"})
        else:
            raise Pause("请说明要拿掉还是恢复乙的示例回执。")
    amount_text = re.sub(r"(?<=\d)[,，](?=\d{3}(?:\D|$))", "", text).replace("一万", "1万")
    if re.search(r"[-−负]\s*[\d.]|(?<!\d)\.\d|\d+\.\d+\.|(?:\d|万)[,，]\d", amount_text):
        raise Pause("金额格式不清或为负数，请用非负数字写明元或万元。")
    matches = re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(万元|万|元)", amount_text)
    if len(matches) > 1:
        raise Pause("检测到多个金额，请逐笔说明是总额、减额还是项目总价。")
    if matches:
        digits, unit = matches[0]
        data = {"value": digits, "unit": "CNY" if unit == "元" else "万元"}
        if re.search(r"总价|包干价|工程费", text):
            targets = [p for p in "甲乙" if p in text]
            if len(targets) != 1 or re.search(r"少给|调减|减少|增加", text):
                raise Pause("请指明甲或乙，以及调整后的包干总价。")
            changes.append(dict(kind="set_cost", project=targets[0], **data))
        elif re.search(r"少给|减去|调减|减少|削减|少拨|减掉", text):
            changes.append(dict(kind="reduce_pool_total", pool_ref="example-1", **data))
        elif re.search(r"总额|总池|总预算|预算|改[成为]|调整为|经费", text) and not re.search(
            r"增加|提高了|追加|加上", text
        ):
            changes.append(dict(kind="set_pool_total", pool_ref="example-1", **data))
        else:
            raise Pause("请说明金额代表示例总池、减额还是甲或乙的包干总价。")
    elif re.search(r"少给|调减|减去|总额|总池|(?:预算|改[为成]|调到|总价).{0,6}\d", text):
        raise Pause("请写明示例总额或减额及单位，如“总额改为 55,750 元”。")
    if (
        not matches
        and "工程师" not in text
        and re.search(r"变|不同|新测|新实测|复核价|重新核价|补查|改价|重核|有误", text)
    ):
        kinds = [
            k
            for k, pattern in (
                ("new_measurement", r"新测|新实测|测值"),
                ("cause", r"病因|原因"),
                ("method", r"工法|对策"),
                ("quantity", r"工程量|数量"),
                ("price", r"价"),
                ("budget", r"预算依据"),
                ("window", r"窗口"),
            )
            if re.search(pattern, text)
        ]
        if kinds:
            where = [p for p in "甲乙" if p in text]
            if len(where) != 1 or len(kinds) != 1:
                raise Pause("请指明甲或乙，以及一项需要重新复核的发现。")
            changes.append({"kind": "finding", "project": where[0], "value": kinds[0]})
    if not changes:
        if start or re.search(r"示例试排|假设试排", text):
            changes = [{"kind": "conflict"}]
        elif active and re.search(r"试算|情景|试排|预算|改价|甲|乙|暂缓|占用|余额", text):
            raise Pause("可以从原情景查看账本和冲突，或明确要调整的窗口、总额、甲乙总价及补查发现。")
        else:
            return
    try:
        return ScenarioEdit(parent_scenario_ref=active, changes=changes)
    except ValidationError:
        raise Pause("金额超出范围或精度不清，请核对后继续。") from None


def scenario_from(table):
    if table.get("tool") != "scenario" or not table.get("scenario"):
        raise Problem("未找到对应的试排版本。", 409)
    return table["scenario"]


def apply_changes(ws, edit, parent):
    initial = ws.trials["conflict"]
    if len(initial.items) != 2 or len(ws.trials["shift"].items) != 2 or initial.pools[0].kind != "total":
        raise Pause("示例项目或资金池不完整，请核对试排资料。")
    template = ws.trials["shift"].model_dump(mode="json")
    base = initial.model_dump(mode="json")
    data = (
        AnnualTrial.model_validate_json(parent["input_json"]).model_dump(mode="json")
        if parent
        else initial.model_dump(mode="json")
    )
    if any(
        [x["project_id"] for x in other["items"]] != [x["project_id"] for x in base["items"]]
        for other in (template, data)
    ):
        raise Pause("试排成员已变化，请从同一版示例重新开始。")
    data["source"] = SOURCE
    changes = []
    pool = data["pools"][0]
    labels = {"甲": data["items"][0], "乙": data["items"][1]}
    used = set()
    for edit_item in edit.changes:
        kind = edit_item.kind
        unit = ""
        if kind in ("set_pool_total", "reduce_pool_total"):
            obj, field, name, unit = pool, "budget_yuan", "总池", "元"
            new = as_yuan(edit_item)
            if kind == "reduce_pool_total":
                new = Decimal(str(pool[field])) - new
            new = numeric(new)
        elif kind == "set_cost":
            obj, field, name, unit = (
                labels[edit_item.project],
                "cost_yuan",
                edit_item.project + "包干总价",
                "元",
            )
            new = numeric(as_yuan(edit_item))
        elif kind in ("conflict", "shift"):
            obj, field, name = labels["乙"], "slots", "乙可选窗口"
            new = (base if kind == "conflict" else template)["items"][1][field]
        elif kind in ("remove_engineer", "restore_engineer"):
            obj, field, name = labels["乙"], "survey", "乙工程师回执"
            new = obj[field].copy()
            if kind == "remove_engineer":
                new.pop("engineer", None)
            else:
                new["engineer"] = base["items"][1]["survey"]["engineer"]
        else:
            obj, field, name = labels[edit_item.project], "finding", edit_item.project + "补查发现"
            new = edit_item.value
        if name in used:
            raise Pause("同一字段出现多个要求，请明确保留哪一个。")
        used.add(name)
        changes.append(
            {
                "field": name,
                "before": obj[field],
                "after": new,
                "unit": unit,
                "action": kind,
                "basis": "hypothesis_only",
            }
        )
        obj[field] = new
    return AnnualTrial.model_validate_json(json.dumps(data)), changes


def explain_gap(gap):
    prefix = gap.split(":")
    if prefix[0] == "repeat_review":
        return "重核" + FINDINGS.get(prefix[1], prefix[1])
    if gap.startswith("traffic:diversion:"):
        return "分流通道冲突"
    if gap.startswith("construction:crew:"):
        return "施工班组冲突"
    return {
        "funding:shortfall": "工程资金不足",
        "survey_incomplete": "缺工程师等调查回执",
        "ranking_pending": "排序依据待核",
        "tie_review": "并列待核",
        "funding:missing": "资金待核",
        "previous_execution_missing": "上年执行待核",
        "threshold_unconfirmed": "阈值待核",
        "unfunded_gap": "资金缺口",
        "quantity_or_price_missing": "量价待核",
    }.get(gap, gap)


def delta(current, previous):
    if any(
        current[k] != previous[k] for k in ("plan", "snapshot", "year", "pool", "basis", "scope", "members")
    ):
        raise Problem("计划、范围、基期或资金池不一致，无法直接比较。", 409)

    def difference(a, b):
        return None if a is None or b is None else f"{Decimal(a) - Decimal(b):.2f}"

    changes = {k: difference(current["account"][k], previous["account"][k]) for k in BALANCES}
    return {
        "kind": "hypothesis_only",
        "released": False,
        "against": previous["id"],
        "current": current["id"],
        "revisions": [previous["revision"], current["revision"]],
        "parents": [previous["parent"], current["parent"]],
        "amounts": changes,
        "projects": [
            {"name": a["name"], "before": b, "after": a}
            for a, b in zip(current["projects"], previous["projects"])
            if a != b
        ],
    }


def build_scenario(ws, edit, route, rev, parent_table=None):
    if not ws.trials or not ws.demo <= set(ws.scope(route)):
        raise Pause("当前范围没有匹配的试排示例。请核对本段项目、资金池和可用窗口，或选择全路网或新博。")
    previous = scenario_from(parent_table) if parent_table else None
    if edit.parent_scenario_ref != (previous["id"] if previous else None) or (
        previous
        and (
            previous["plan"] != ws.folder.name
            or previous["snapshot"] != ws.snapshot_sha
            or previous["scope"] != route
        )
    ):
        raise Pause("父版不属于同一任务范围或快照，无法沿用。")
    try:
        trial, changes = apply_changes(ws, edit, previous)
        receipt, impact = run_verified(trial, ws.s, previous)
    except (Rejected, ValidationError, KeyError) as exc:
        raise Pause("试排资料未通过项目、资金池或资源核对，未改变原版。") from exc
    pool = trial.pools[0].pool
    account = receipt["ledgers"][pool]
    projects = []
    for name, item in zip("甲乙", trial.items):
        pid = item.project_id
        line = receipt["lines"][pid]
        occupied = line["status"] == "conditional_suggestion"
        rank = account["ranking"]["projects"].get(pid, {})
        attempts = [
            {
                "start": a["slot"]["start"],
                "end": a["slot"]["end"],
                "issues": [explain_gap(k) for k in a["issues"]],
            }
            for a in line["attempts"]
            if a["slot"]
        ]
        extra = next((e for e in receipt["enhanced"] if e["project_id"] == pid), None)
        projects.append(
            {
                "name": name,
                "status": STATUS[line["status"]],
                "role": line["next_role"],
                "rank": rank.get("rank"),
                "tied": rank.get("tied", False),
                "cost": item.cost_yuan,
                "finding": FINDINGS.get(item.finding, "待核"),
                "gaps": [explain_gap(g) for g in line["gaps"]],
                "attempts": attempts,
                "occupied": line["selected_slot"] if occupied else None,
                "enhanced": extra["required_yuan"] if extra else "0.00",
                "recheck": extra["work"]["recheck"] if extra and extra["work"] else None,
            }
        )
    unresolved = any(p["role"] != "A4" or p["status"] in ("仅初选", "待核") for p in projects)
    detail = {
        "kind": "hypothesis_only",
        "released": False,
        "id": uid(),
        "parent": edit.parent_scenario_ref,
        "parent_revision": previous["revision"] if previous else None,
        "revision": rev,
        "year": trial.year,
        "plan": trial.plan_id,
        "basis": trial.basis,
        "pool": pool,
        "scope": route,
        "members": [x.project_id for x in trial.items],
        "snapshot": ws.snapshot_sha,
        "input_json": trial.model_dump_json(),
        "input_hash": receipt["input_hash"],
        "algorithm": "H4.simulate / client-4",
        "changes": changes,
        "receipt": receipt,
        "projects": projects,
        "impact": impact,
        "account": {
            **{k: account[k] for k in BALANCES},
            "total_yuan": trial.pools[0].budget_yuan,
            "complete_remaining_yuan": None if unresolved else account["remaining_yuan"],
        },
    }
    if previous:
        detail["diff"] = delta(detail, previous)
    return detail


def render_scenario(s):
    account = s["account"]
    summaries, rows = [], []
    for p in s["projects"]:
        slot = p["occupied"]
        name = p["name"]
        reason = "、".join(p["gaps"])
        window = (slot["start"][5:] + " 至 " + slot["end"][5:]) if slot else "未占用"
        summary = name + " " + p["status"] + ("（" + reason + "）" if reason else "")
        if p["role"] != "A4":
            summary += "，转 " + p["role"]
        summaries.append(summary)
        rows.append(
            row(name, p["status"], p["rank"], window, p["role"], reason or "无", money(p["enhanced"]))
        )
    balance = account["remaining_yuan"]
    label = "账面余量 " + money(balance)
    if balance is not None and Decimal(balance) < 0:
        label = "账面缺口 " + money(-Decimal(balance))
    if account["complete_remaining_yuan"] is None:
        label += "，完整方案余额待核"
    title = "、".join(x["field"] for x in s["changes"])
    if len(s["changes"]) == 1:
        title = {
            "conflict": "共用通道冲突",
            "shift": "乙增加备选窗口",
            "remove_engineer": "乙缺工程师回执",
            "restore_engineer": "恢复乙示例回执",
        }.get(s["changes"][0]["action"], title)
    answer = (
        "，".join(summaries)
        + "。净额 "
        + money(account["available_yuan"])
        + "，已占用工程费 "
        + money(account["engineering_yuan"])
        + "，加强日常 "
        + money(account["enhanced_yuan"])
        + "，"
        + label
        + "。"
    )
    note = BASIS + f"另有 {s['receipt']['outside_subset']} 项未参加。窗口不含止日，按原顺序试排。"
    result = report(
        "scenario",
        "假设试排 · " + title,
        answer,
        ["项目", "去向", "组内名次", "窗口", "复核", "原因", "加强日常"],
        rows,
        note=note,
        signals=["hypothesis_only"],
        sources=["H4 两处试排 · 输入摘要 " + s["input_hash"]],
    )
    return {
        **result,
        "scenario_id": s["id"],
        "scenario": s,
        "kind": "hypothesis_only",
        "released": False,
        "parent_scenario_ref": s["parent"],
    }
