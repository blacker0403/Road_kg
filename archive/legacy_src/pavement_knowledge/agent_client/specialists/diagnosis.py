"""A2. Disjoint historical observations, diagnostic hypotheses and rule pre-screens."""

import json

from pavement_knowledge.agent import preventive
from pavement_knowledge.agent.diagnosis import TASKS, explain
from pavement_knowledge.agent.inventory import ACTIVE
from pavement_knowledge.agent.needs import demand_reference
from pavement_knowledge.agent.s1 import COMPONENTS
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2.interval_rules import (
    CHECKS,
    TypedRuleInput,
    prescreen,
)

from ..workspace import clues, location, report, row
from .evidence import assessment, held, verified

VERDICT = {
    "certain_trigger": "有排除或必要条件不满足",
    "certain_pass": "预筛通过，仍待核",
    "insufficient_data": "资料不足",
    "rule_conflict": "有冲突",
    "boundary_uncertain": "跨越边界",
}
MODALITY = {
    "exclusion_condition": "排除",
    "recommendation": "建议",
    "eligibility": "适用范围",
    "required_condition": "必要条件",
}
TASK_NAMES = {
    "safety_recheck": "安全现况",
    "repair_inspection": "局部维修",
    "rehab_review": "修复或专项核查",
    "decline_review": "衰减",
    "preventive_review": "预防候选",
    "timing_review": "时间触发",
    "rule_review": "口径争议",
    "evidence": "资料时效",
}


def rules(ws):
    data = json.loads(verified(ws, 2, "rules.json").read_text())
    registry = preventive.reviewed(ws.root, ws.h1_manifest["snapshot"]["snapshot_id"])
    if registry["registry_id"] != ws.h2_manifest["version"]["registry_id"]:
        raise Rejected("wrong_rule_version")
    selected = preventive.methods(registry, ws.bound["ctx"].decision_date)
    if set(selected) != set(data["reviewed_methods"]):
        raise Rejected("method_scope_mismatch")
    return data["reference"], selected


def lookup_rule(ws, rid, ref):
    policy, method_rules = rules(ws)
    rows = []
    sources = []
    for tid, scoped in method_rules.items():
        for rule in scoped["rules"]:
            rows.append(
                dict(
                    row(
                        ws.label(rid),
                        policy["labels"].get(tid, tid),
                        rule["standard_version"],
                        rule["source_clause_number"],
                        MODALITY.get(rule["rule_modality"], rule["rule_modality"]),
                        "已审 · 已启用" if rule["approved"] and rule["review_status"] == "active" else "待核",
                        rule["valid_from"],
                        rule.get("valid_to") or "未载明",
                    ),
                    _identity=("rule", [rid, rule["rule_id"]]),
                    review_status=rule["review_status"],
                    approved=rule["approved"],
                )
            )
            sources.append(rule["source_locator"])
    return report(
        "lookup_rule",
        "已审工法依据与适用时间",
        f"{ws.label(rid)}按高速沥青路面预防阶段核对 {len(method_rules)} 种工法的规则。",
        ["管养路段", "工法", "版本", "条款", "效力", "审核状态", "起日", "止日"],
        rows,
        sources=sources,
        note="这里列出有效注册表的条款定位。需求参考表另处于工程待审状态，不能用它替代地方实测阈值。",
    )


def assess_need(ws, rid, ref):
    u = ws.units[ref]
    if u["status"] not in ACTIVE:
        return held(ws, "assess_need", u)
    item = assessment(ws, rid, ref)
    need = item["need"]
    policy = json.loads(verified(ws, 2, "rules.json").read_text())["reference"]
    test = demand_reference(need["observed"], policy)
    if test != need["preventive_reference"] or test["status"] != u["reference"]:
        raise Rejected("demand_reference_changed")
    status = {
        "yes": "命中研究参考表",
        "no": "未命中研究参考表",
        "endpoint_review": "端点待复核",
        "conflict": "存在口径冲突",
        "unknown": "资料不足",
    }.get(test["status"], "待核")
    hit = [str(i) for i, x in enumerate(test["half_open"], 1) if x == "yes"]
    if hit:
        status += "第 " + "、".join(hit) + " 行"
    actions = [k for k in TASKS if k in need["actions"]]
    rows = [row(TASK_NAMES.get(k, k), *TASKS[k]) for k in actions]
    opening = f"{ws.label(rid)} {location(u)}。原记录有{clues(u)}。"
    if "repair_inspection" in actions:
        opening += "正值病害需要日常复查，先核现场现况和处治回执。"
    opening += status + "。"
    if "preventive_review" in actions:
        opening += "可同时保留预防候选，不能直接确定工法或列入施工。"
    if "rehab_review" in actions:
        opening += "另有修复或专项核查线索，需查明是否涉及结构问题。"
    if u["status"] == "pci_fallback":
        opening += "分项不全，仅保留 PCI，不能据此合成 PQI。"
    data = report(
        "assess_need",
        "技术状况与养护需求 · " + location(u),
        opening,
        ["核查事项", "责任角色", "下一步"],
        rows,
        signals=["site_receipt_required", "pending_reference"]
        + (["has_safety"] if "safety_recheck" in actions else []),
        note="历史记录不能证明现时风险。JTG/T 5310—2026 表 5.3.2-1 为待工程复核的研究对照，地方阈值未提供。",
        sources=[
            u["locator"],
            u["detail_locator"],
            *(x["locator"] for x in u["distress"]),
            "H2 需求参考 · " + policy["version"],
        ],
    )
    return {
        **data,
        "demand": {
            "actions": actions,
            "grades": need["grades"],
            "reference": test,
            "review_status": policy["status"],
            "approved": False,
            "time_trigger": need["time_trigger"],
        },
    }


def check_counterevidence(ws, rid, ref):
    u = ws.units[ref]
    if u["status"] not in ACTIVE:
        return held(ws, "check_counterevidence", u)
    rec = assessment(ws, rid, ref)
    policy = json.loads(verified(ws, 2, "rules.json").read_text())["reference"]
    hypotheses = explain(ws.root, rec, policy, model=None)
    names = {d["distress_code"]: d["distress_name_cn"] for d in rec["detail"]["items"]}
    names.update(rut="车辙", skid="抗滑", ride="行驶质量")
    rows = [
        dict(row(names.get(k, k), *v), _identity=("hypothesis", [ref, k]))
        for k, v in hypotheses["competing_causes"].items()
    ]
    first = hypotheses["investigation"]["first"]
    answer = (
        "先核现场通行风险和处治回执。"
        if first == "safety_recheck"
        else (
            "先核" + names.get(first, first) + "的现场证据。"
            if rows
            else "缺少可区分病因的记录，先调最新检测。"
        )
    )
    if rows:
        answer += " ".join(
            f"{r['cells'][0]}可能涉及{r['cells'][1]}或{r['cells'][2]}。{r['cells'][3]}。" for r in rows
        )
    return report(
        "check_counterevidence",
        "可能病因及反证 · " + location(u),
        answer,
        ["线索", "解释一", "解释二", "哪些发现会改变判断"],
        rows,
        signals=["site_receipt_required"],
        note="上述为待证伪假设，需由路面工程师复核。调查未完成时不能认定病因。",
        sources=[u["detail_locator"], "H2 病因核查表 · " + policy["version"]],
    )


def precedence(status, reference, case_opinions):
    """Return all evidence, retaining the reviewed veto even with favorable case opinions."""
    return {
        "disposition": VERDICT.get(status, "待核"),
        "screen": status,
        "excluded": status == "certain_trigger",
        "pending_reference": reference,
        "case_analogies": case_opinions,
        "approved": False,
    }


def compare_methods(ws, rid, ref):
    u = ws.units[ref]
    if u["status"] not in ACTIVE:
        return held(ws, "compare_methods", u)
    item = assessment(ws, rid, ref)
    policy, scoped = rules(ws)
    matrix = preventive.observed_screen(item["need"], scoped)
    if matrix != item["observed_methods"]:
        raise Rejected("screen_changed")
    inputs = TypedRuleInput(
        observed_facts=dict(
            highway_grade="expressway",
            pavement_type="asphalt",
            maintenance_stage="preventive",
            **{k: u["scores"][k] for k in COMPONENTS},
        )
    )
    rows = []
    sources = []
    for tid, entry in matrix.items():
        trace = prescreen(inputs, scoped[tid], tid)
        verdict = precedence(entry["status"], policy["status"], [])
        evidence = [r["source_locator"] for r in trace["rules"]]
        sources.extend(evidence)
        passed = [
            f"{r['standard_code']} {r['clause']}" for r in trace["rules"] if r["verdict"] == "certain_pass"
        ]

        def describe(keys):
            return "、".join(CHECKS.get(k, k) for k in keys) or "—"

        rows.append(
            dict(
                row(
                    policy["labels"].get(tid, tid),
                    verdict["disposition"],
                    "、".join(passed) or "—",
                    describe(entry["obstacles"]),
                    describe(entry["gaps"]),
                    describe(entry["conflicts"] + entry["boundaries"]),
                    "核实封层前车辙填补" if entry.get("precondition") else "—",
                ),
                _identity=("method_screen", [ref, tid]),
                screen=verdict,
                checks=trace["rules"],
            )
        )
    excluded = sum(r["screen"]["excluded"] for r in rows)
    return report(
        "compare_methods",
        "工法条件矩阵 · " + location(u),
        f"按同版实测预筛 {len(rows)} 种工法，{excluded} 种有明确障碍，{len(item['conditional_options'])} 种进入有条件比选。没有核准工法。",
        ["工法", "预筛", "通过的条款", "障碍复核", "未知条件", "冲突或边界", "前置要求"],
        rows,
        note="建议与必要条件分开。已审排除不能被案例、参考表或预测替代。缺项须现场核实。",
        signals=["site_receipt_required"],
        sources=[u["locator"], *sources],
    )
