"""Compare verified nominal cash flows. Unknown annual charges are never set to zero."""
from collections import defaultdict
from decimal import Decimal

from .worksheet import _fmt


def _annual_rows(name, flows, limits, recurring, notes, pending):
    amounts = defaultdict(Decimal)
    extras = defaultdict(Decimal)
    for flow in flows:
        amounts[flow.year] += flow.amount
        if flow.added:
            extras[flow.year] += flow.amount
    rows = []
    for year, amount in sorted(amounts.items(), key=lambda pair: pair[0] or 0):
        cap = limits.get(year, limits.get(None)) if year else None
        margin = cap - amount if cap is not None else None
        gap = max(-margin, 0) if margin is not None else None
        extra_pending = (name, year) in pending or (name, None) in pending
        incomplete = recurring or extra_pending
        feasible = False if gap else None if incomplete or cap is None else True
        row = dict(核查项="年度费用", 来源="委托假设", 方案=name, 年份=year, 费用元=amount,
                   年度预算元=cap, 余额元=margin if not incomplete else None,
                   追加费用元=None if extra_pending else extras[year], 已核追加元=extras[year],
                   年度缺口元=gap if not incomplete else None, 已核支出缺口元=gap, 预算可行=feasible)
        rows.append(row)
        detail = f"{name}{str(year)+'年' if year else '实施期'}已列{_fmt(amount)}元"
        if extras[year]:
            detail += f"（含追加{_fmt(extras[year])}元）"
        if cap is not None:
            detail += f"，限额{_fmt(cap)}元"
            if gap:
                detail += f"，超限至少{_fmt(gap)}元，额度需达{_fmt(amount)}元"
            elif not incomplete:
                detail += f"，余{_fmt(margin)}元"
        elif limits:
            detail += "，年度额度待核"
        notes.append(detail + "。")
    return rows


def _recurring_difference(base, other, notes):
    """C_other - C_base = F_other - F_base - (r_base*n_base - r_other*n_other)."""
    left, right = base["日常年费用元"], other["日常年费用元"]
    if left is None or right is None:
        return
    first, next_name = base["方案"], other["方案"]
    diff = other["固定支出差额元"]
    if left == right and left > 0:
        threshold = diff / left
        other["持平计费年差"] = threshold
        # Keep the exact quotient alongside any rounded display.
        value = _fmt(threshold.quantize(Decimal("0.0001")))
        approx = "约" if Decimal(value) * left != diff else ""
        same = (f"{first}省{_fmt(diff)}元" if diff > 0 else
                f"{next_name}省{_fmt(-diff)}元" if diff < 0 else "两者持平")
        notes.append(f"同年数计费时{same}。令Δ年为{first}计费年数减{next_name}计费年数，"
                     f"{next_name}减{first}的累计差为{_fmt(diff)}−{_fmt(left)}×Δ年（元）。"
                     f"持平点为{_fmt(diff)}/{_fmt(left)}年（{approx}{value}年），"
                     f"低于此值选{first}省钱，高于此值选{next_name}省钱。")
    elif left != right:
        notes.append(f"{first}日常费减{next_name}日常费为{_fmt(left)}×{first}计费年数"
                     f"−{_fmt(right)}×{next_name}计费年数（元）。该差等于{_fmt(diff)}元时两者持平，"
                     f"低于时{first}更省，高于时{next_name}更省。")


def _choice(totals, limits, notes):
    eligible = [r for r in totals if r["预算可行"] is True and r["费用元"] is not None]
    if eligible:
        minimum = min(r["费用元"] for r in eligible)
        for r in eligible:
            r["费用优先"] = r["费用元"] == minimum
        names = "、".join(r["方案"] for r in eligible if r["费用优先"])
        notes.append(f"按已列费用，若工法适用、目标效果相当，在逐年通过额度核对的方案中优先{names}，"
                     f"累计{_fmt(minimum)}元。")
    elif all(r["预算可行"] is False for r in totals):
        notes.append("原方案均超限。可按超限年份申请补足缺口，或在允许分期且安全可控时拆分工程量，"
                     "重核各期报价及保通费。不同年份的余额不能直接抵扣。")
    elif limits:
        notes.append("尚无方案通过全部年度核对，先核实缺失额度和费用归属。")
    elif all(r["费用元"] is not None for r in totals):
        minimum = min(r["费用元"] for r in totals)
        names = "、".join(r["方案"] for r in totals if r["费用元"] == minimum)
        notes.append(f"若适用性和目标效果相当，{names}已列支出最低，年度预算可行性待核。")


def compare_cashflows(events, recurring_rates, limits, length, horizon, out, notes, warnings, pending):
    """One ledger per alternative, with no netting of annual balances across years."""
    recurring = bool(recurring_rates) and any(recurring_rates.get(name) != 0 for name in events)
    totals = []
    if horizon:
        notes.append(f"截至{horizon}年末，按同一范围比较未折现支出。")
    for name, flows in events.items():
        main, = [flow for flow in flows if not flow.added]
        annual = _annual_rows(name, flows, limits, recurring, notes, pending)
        out.extend(annual)
        states = [r["预算可行"] for r in annual]
        unresolved = any(plan == name for plan, _ in pending)
        feasible = False if False in states else None if unresolved or None in states else True
        fixed = sum(r["费用元"] for r in annual)
        total = None if recurring or unresolved else fixed
        rate = recurring_rates.get(name)
        item = dict(核查项="累计费用", 来源="委托假设", 方案=name, 覆盖米=length, 实施年=main.year,
                    分析终年=horizon, 一次费用元=main.amount, 日常年费用元=rate, 固定支出元=fixed,
                    费用元=total, 预算可行=feasible, 费用优先=False, 追加待核=unresolved)
        base = totals[0] if totals else item
        item.update(一次费用差额元=main.amount-base["一次费用元"], 固定支出差额元=fixed-base["固定支出元"],
                    较首项差额元=total-base["费用元"] if total is not None and base["费用元"] is not None else None)
        if total is not None:
            notes.append(f"{name}累计{_fmt(total)}元。")
            if totals and item["较首项差额元"] is not None:
                notes.append(f"{name}减{base['方案']}的累计差额为{_fmt(item['较首项差额元'])}元。")
        elif unresolved:
            warnings.append(f"{name}已核支出{_fmt(fixed)}元，追加费用待核，不能据此确定累计费用或可用余额。")
        else:
            charge = f"加{_fmt(rate)}元乘本方案计费年数" if rate is not None else "，是否另计日常费待核"
            notes.append(f"{name}累计为{_fmt(fixed)}元{charge}。")
            if totals and not base["追加待核"]:
                _recurring_difference(base, item, notes)
        totals.append(item)
        out.append(item)
    _choice(totals, limits, notes)
    if len({r["实施年"] for r in totals}) > 1:
        notes.append("提前实施会占用当期资金。等待期间需跟踪病害发展和保通需求，"
                     "若错过适用窗口，应重新核定工法与报价。")
    if recurring:
        warnings.append("日常养护起算年、实施当年及实施后计费年数待核，年度缺口仅按已列固定支出计算。")
    if limits and any(flow.added for flows in events.values() for flow in flows):
        warnings.append("追加费用暂按共用当年额度试算，专项资金归属待核。")
    if limits and any(r["预算可行"] is None for r in totals):
        warnings.append("未确定的年度费用或额度未作可行判定。")
