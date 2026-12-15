"""Annual what-if calculations. All input amounts are yuan, never ten-thousand yuan."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from itertools import combinations
from typing import Literal

from pydantic import Field, model_validator

from .contracts import Contract, Id, Ids
from .economics import amount, number, yuan
from .tools import Rejected

CATEGORIES = ("inspection", "routine", "engineering")


def road_km(intervals, *, per_lane=False):
    """Union measured intervals by road/direction, or by lane for periodic inspection."""
    groups = defaultdict(list)
    for route, direction, lane, start, end in intervals:
        if not route or not direction or (per_lane and not lane) or end <= start:
            raise Rejected("invalid_length_scope")
        groups[route, direction, lane if per_lane else None].append((number(start), number(end)))
    if not groups:
        return None
    length = Decimal(0)
    for ranges in groups.values():
        last = None
        for start, end in sorted(ranges):
            length += end-start if last is None else max(0, end-max(start, last))
            last = end if last is None else max(last, end)
    return length / 1000


class Charge(Contract):
    line_id: Id
    category: Literal["inspection", "routine", "engineering"]
    contract: Id
    basis: Id
    scope: Id  # route, direction, asset and work zone, common to all billing sources
    work: Ids = Field(min_length=1)
    start_m: int
    end_m: int
    start: date
    end: date  # exclusive
    quantity: int | float | None
    rate_yuan: int | float | None
    unit: Id
    rate_unit: Id
    included_in: Id | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.end <= self.start or self.end_m <= self.start_m or self.rate_unit != self.unit:
            raise ValueError("invalid charge basis")
        for value in (self.quantity, self.rate_yuan):
            if value is not None:
                amount(value)
        return self


def ledger(lines):
    """An explicit contract link can remove an included charge. Unresolved overlaps block totals."""
    by_id = {r.line_id: r for r in lines}
    if len(by_id) != len(lines):
        raise Rejected("duplicate_line")
    payable, covered, gaps = [], {}, []
    for r in lines:
        if not r.included_in:
            payable.append(r)
            continue
        owner = by_id.get(r.included_in)
        if (not owner or owner.included_in or owner.contract != r.contract or owner.scope != r.scope
                or owner.basis != r.basis or not set(r.work) <= set(owner.work)
                or not owner.start_m <= r.start_m < r.end_m <= owner.end_m
                or not owner.start <= r.start < r.end <= owner.end):
            raise Rejected("invalid_inclusion")
        covered[r.line_id] = owner.line_id
    if len({r.basis for r in payable}) > 1:
        raise Rejected("mixed_charge_basis")
    for a, b in combinations(payable, 2):
        if (a.scope == b.scope and set(a.work) & set(b.work)
                and a.start_m < b.end_m and b.start_m < a.end_m and a.start < b.end and b.start < a.end):
            gaps.append("overlap:" + a.line_id + ":" + b.line_id)
    billed = {}
    for r in payable:
        if None in (r.quantity, r.rate_yuan):
            gaps.append("unpriced:" + r.line_id)
        else:
            billed[r.line_id] = yuan(amount(r.quantity)*amount(r.rate_yuan))
    totals = {k: None for k in CATEGORIES}
    if not gaps:
        for k in CATEGORIES:
            entries = [number(billed[r.line_id]) for r in payable if r.category == k]
            if entries:
                totals[k] = yuan(sum(entries))
    return dict(included=covered, amounts_yuan=billed, by_category_yuan=totals, gaps=gaps)


def available(kind, budget, *, inspection=None, routine=None, reserved=None, committed_net=None):
    """Only net commitments absent from the other accounts may be supplied."""
    if kind not in ("total", "preventive"):
        raise Rejected("unrecognized_budget")
    if budget is None:
        return None
    if kind == "preventive":
        return amount(budget)
    deductions = (inspection, routine, reserved, committed_net)
    return None if None in deductions else amount(budget) - sum(map(amount, deductions))


def sensitivity(balance, base, low, high):
    if None in (balance, base, low, high):
        return dict(status="unknown")
    low, high, base = map(amount, (low, high, base))
    if low > high:
        raise Rejected("reversed_cost_range")
    limit = number(balance)-base
    return dict(status="flips" if low <= limit < high else "within" if limit >= high else "over",
                low_yuan=yuan(base+low), high_yuan=yuan(base+high), extra_limit_yuan=yuan(limit))


class Window(Contract):
    start: date
    end: date  # exclusive
    crew: Id
    diversion: Id
    permits_verified: bool | None

    @model_validator(mode="after")
    def valid(self):
        if self.end <= self.start:
            raise ValueError("empty construction window")
        return self


class Scheme(Contract):
    option_id: Id
    needs: Ids = Field(min_length=1)
    year: int
    pool: Id
    basis: Id
    main_yuan: int | float | None = Field(ge=0)
    extra_yuan: int | float | None = Field(ge=0)
    prerequisite: Literal["included", "extra", "none", "unknown"]
    feasible_method: bool | None
    window: Window | None

    @model_validator(mode="after")
    def valid(self):
        if self.prerequisite != "extra" and self.extra_yuan is not None:
            raise ValueError("confirm additional charges separately")
        if self.window and (self.window.start.year != self.year or self.window.end > date(self.year+1, 1, 1)):
            raise ValueError("window outside funding year")
        return self


def conflicts(selected):
    """Shared resources may conflict even across funding pools."""
    issues = []
    for row in selected:
        if row.window is None or row.window.permits_verified is not True:
            issues.append(("environment_or_window_blocked:" if row.window and row.window.permits_verified is False
                           else "environment_or_window_unknown:") + row.option_id)
    for a, b in combinations(selected, 2):
        wa, wb = a.window, b.window
        if wa and wb and wa.start < wb.end and wb.start < wa.end:
            for key in ("diversion", "crew"):
                if getattr(wa, key) == getattr(wb, key):
                    issues.append(f"{key}:{a.option_id}:{b.option_id}")
    return issues


def combination(selected, demand, *, year, pool, basis, balance, budget_kind="total"):
    """Check one explicitly proposed combination against ALL needs in the same account.

    demand maps need_id to (lane metres, incremental routine yuan if deferred).
    No project-library write, implicit priority, or inference of completed work.
    """
    if budget_kind not in ("total", "preventive"):
        raise Rejected("unrecognized_budget")
    covered, gaps, total = set(), [], Decimal(0)
    if len({p.option_id for p in selected}) != len(selected):
        raise Rejected("duplicate_option")
    for row in selected:
        if (row.year, row.pool, row.basis) != (year, pool, basis):
            raise Rejected("mixed_portfolio_basis")
        if covered.intersection(row.needs) or set(row.needs).difference(demand):
            raise Rejected("duplicate_or_outside_need")
        covered.update(row.needs)
        if row.feasible_method is not True:
            gaps.append(("method_unknown:" if row.feasible_method is None else "method_blocked:") + row.option_id)
        if row.main_yuan is None:
            gaps.append("main_cost:" + row.option_id)
        else:
            total += amount(row.main_yuan)
        if row.prerequisite == "unknown" or (row.prerequisite == "extra" and row.extra_yuan is None):
            gaps.append("prework:" + row.option_id)
        elif row.prerequisite == "extra":
            total += amount(row.extra_yuan)
    deferred = sorted(set(demand)-covered)
    engineering = total
    engineering_unknown = any(g.startswith(("main_cost:", "prework:")) for g in gaps)
    for need in deferred:
        routine = demand[need][1]
        if routine is None:
            gaps.append("enhanced_routine:" + need)
        else:
            total += amount(routine)
            if budget_kind == "preventive" and routine > 0:
                gaps.append("separate_routine_funding:" + need)
    unpriced = engineering_unknown or any(g.startswith("enhanced_routine:") for g in gaps)
    if balance is None:
        gaps.append("budget_unknown")
    debit = engineering if budget_kind == "preventive" else total
    unknown = engineering_unknown if budget_kind == "preventive" else unpriced
    remainder = None if unknown or balance is None else number(balance)-debit
    issues = conflicts(selected)
    return dict(selected=[r.option_id for r in selected], covered=sorted(covered), deferred=deferred,
                covered_lane_m=str(sum(amount(demand[k][0]) for k in covered)),
                enhanced_routine_yuan={k: demand[k][1] for k in deferred},
                known_yuan=yuan(total), complete_yuan=None if unpriced else yuan(total), budget_kind=budget_kind,
                charged_to_pool_yuan=None if unknown else yuan(debit),
                remainder_yuan=None if remainder is None else yuan(remainder),
                over_budget=None if remainder is None else remainder < 0,
                gaps=gaps, resource_issues=issues, feasible=not (issues or gaps) and remainder >= 0)
