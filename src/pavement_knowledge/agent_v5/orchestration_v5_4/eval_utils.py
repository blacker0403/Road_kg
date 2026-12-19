"""Paired, family-clustered estimates. These helpers never open a benchmark or judge remotely."""
from collections import defaultdict
from copy import deepcopy
from math import comb
from random import Random
from typing import Literal

from pydantic import Field, field_validator

from .schemas import Closed

EXAMPLE = {"score": 1, "reason_ref": "[E1] 已核对合成汇总的分组范围"}
RUBRIC = "只按可核验的交付结果判分。0 为未通过，1 为通过。reason_ref 必须说明依据或指出缺失证据。"


class Judgment(Closed):
    score: Literal[0,1]
    reason_ref: str = Field(min_length=1, max_length=500)

    @field_validator("score",mode="before")
    @classmethod
    def integer(cls,value):
        if type(value) is not int:
            raise ValueError("评分须为整数")
        return value


def judge_gate(cases, *, example=EXAMPLE):
    if len(cases) != 20:
        raise ValueError("格式自测需要 20 份样例")
    for case in [example, *cases]:
        Judgment.model_validate(case)
    return len(cases)


def judge_protocol(judges, *, families=None, length_limit=1200):
    """Prepare blind AB/BA templates. Names alone never establish independent families or calibration."""
    if (not isinstance(judges, (list, tuple)) or len(judges) < 2 or type(length_limit) is not int or length_limit < 1
            or any(not isinstance(j, str) or not j.strip() for j in judges)
            or len({j.strip().casefold() for j in judges}) != len(judges)):
        raise ValueError("需要互异的评阅者和统一长度限制")
    if families is not None and (
            not isinstance(families, dict) or families.keys() != set(judges)
            or any(not isinstance(f, str) or not f.strip() for f in families.values())
            or len({f.strip().casefold() for f in families.values()}) < 2):
        raise ValueError("异构评阅须明确至少两个不同的模型家族")
    return [dict(judge=j, family=(families or {}).get(j), family_status="declared" if families else "unknown",
                 calibrated=False, order=order, length_limit=length_limit, rubric=RUBRIC, example=EXAMPLE.copy(),
                 blind=True, length_unit="characters", disagreement="human_review", comparable="N")
            for j in judges for order in ("AB","BA")]


def pass_power(s, n, k=3):
    if any(type(v) is not int for v in (s,n,k)) or not 0 <= s <= n or not 1 <= k <= n:
        raise ValueError("要求 0 ≤ s ≤ n 且 1 ≤ k ≤ n")
    return comb(s,k)/comb(n,k)


def dual_rates(outcomes):
    outcomes = list(outcomes)
    if any(v is not None and type(v) is not bool for v in outcomes):
        raise ValueError("结果须为通过、失败或未答")
    n = len(outcomes)
    answered = sum(x is not None for x in outcomes)
    passed = sum(x is True for x in outcomes)
    return dict(conditional=passed/answered if answered else None, full=passed/n if n else None,
                answered=answered, total=n)


def mcnemar(pairs):
    pairs = list(pairs)
    if not pairs or any(type(a) is not bool or type(b) is not bool for a,b in pairs):
        raise ValueError("需要逐题配对的二元结果")
    counts = {(a,b):0 for a in (True,False) for b in (True,False)}
    for a,b in pairs:
        counts[a,b] += 1
    up, down = counts[False,True], counts[True,False]
    n = up+down
    p = min(1., 2 * sum(comb(n,j) for j in range(min(up,down)+1)) / 2**n)
    return dict(pass_to_pass=counts[True,True], fail_to_fail=counts[False,False],
                fail_to_pass=up, pass_to_fail=down, p_exact=p)


def cluster_bootstrap(pairs, families, *, seed=42, draws=2000):
    pairs = list(pairs)
    mcnemar(pairs)
    if type(draws) is not int or draws < 1:
        raise ValueError("重复次数必须为正")
    by_family = defaultdict(list)
    for (a,b), key in zip(pairs,families,strict=True):
        by_family[key].append(int(b)-int(a))
    blocks = [(sum(rows),len(rows)) for rows in by_family.values()]
    rng = Random(seed)
    def delta(sample):
        return sum(v for v,_ in sample)/sum(n for _,n in sample)
    results = sorted(delta(rng.choices(blocks,k=len(blocks))) for _ in range(draws))
    return dict(delta=delta(blocks), ci95=[results[int((draws-1)*q)] for q in (.025,.975)],
                clusters=len(blocks), draws=draws, seed=seed)


def synthetic_prefixes():
    """Only the information available before the next action is presented to a policy."""
    records = [
        ("逐线列出合成长度", {"fields":["route_id","start_m","end_m"]}, ["query_project_table"], ["guess_route"]),
        ("按示例片区核查", {"fields":["region_name"]}, ["query_engineering_facts"], ["mutate_scope"]),
        ("先列里程再试排", {"budget":None}, ["query_project_table","ask_user"], ["generate_baseline_program"]),
        ("调低总额一成", {"previews":[]}, ["ask_user"], ["reuse","scale_annual"]),
        ("历史只有一年", {"years":[2031]}, ["L1_current_condition_only","ask_user"], ["borrow_future"]),
        ("说明 PCI/RQI", {"attached":False}, ["direct_explain","search_domain_knowledge"], ["block_privacy"]),
        ("只调整排序", {"pruned":False}, ["reuse"], ["edit_budget"]),
    ]
    return [dict(prefix=dict(message=q, state=state, version="5.4", source="synthetic",
                            history=[{"role":"user", "content":q}]), acceptable=allowed,
                 forbidden=[*forbidden,"write_project"]) for q,state,allowed,forbidden in records]


def decision_prefixes():
    """Frozen synthetic cases for executable local routing and edit classification, without future turns."""
    cases = [
        ("按路线查表，再核对缺项", {}, ["lookup_table", "data_gaps"], ["planning_loop"]),
        ("先列里程再做五年规划", {"budget": None}, ["lookup_table"], ["generate_baseline_program"]),
        ("说明记录里程和空间里程有什么区别", {}, ["direct_explain"], ["lookup_table"]),
        ("只改展示阈值", {"edit": ["display_threshold"], "pruned": False}, ["Reuse"], ["Recompute"]),
        ("只改展示阈值", {"edit": ["display_threshold"], "pruned": True}, ["Recompute"], ["Reuse"]),
        ("五年总额下调一成", {"edit": ["total_yuan"], "pruned": True}, ["Recompute"], ["Reuse"]),
    ]
    return [dict(prefix=dict(message=q, state=state, source="synthetic", version="5.4",
                             history=[{"role": "user", "content": q}]),
                 acceptable=allowed, forbidden=[*denied, "write_project"]) for q, state, allowed, denied in cases]


def evaluate_prefixes(fixtures, policy):
    results = []
    for item in fixtures:
        if set(item["acceptable"]) & set(item["forbidden"]):
            raise ValueError("动作集合冲突")
        actual = policy(deepcopy(item["prefix"]))
        results.append(dict(action=actual, passed=actual in item["acceptable"] and actual not in item["forbidden"]))
    return results

