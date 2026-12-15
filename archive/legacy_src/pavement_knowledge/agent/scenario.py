"""Optional, local, non-authoritative user scenarios bound to published H3 option IDs."""

from typing import Annotated, Literal

from pydantic import AfterValidator, Field

from .contracts import Contract, Id
from .economics import amount, number, yuan
from .portfolio import Scheme, Window, available, combination
from .ranking import rank_groups
from .tools import Rejected, digest

def _cents(value):
    if amount(value) != amount(yuan(value)):
        raise ValueError("amount must be in whole cents")
    return value


Money = Annotated[int | float, Field(ge=0, allow_inf_nan=False), AfterValidator(_cents)]


class Assumption(Contract):
    option_id: Id
    selected: bool
    main_yuan: Money | None
    prerequisite: Literal["included", "extra", "none", "unknown"]
    extra_yuan: Money | None
    deferred_routine_yuan: Money | None
    window: Window | None
    priority: Literal["normal", "priority"] | None


class Factor(Contract):
    direction: Literal["higher", "lower"]
    weight: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    constant_score: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] | None = None


class Scenario(Contract):
    run_id: Id
    year: int = Field(ge=1, le=9998)
    pool: Id
    basis: Id
    assumption_source: Id
    budget_kind: Literal["total", "preventive"]
    budget_yuan: Money | None
    inspection_yuan: Money | None = None
    routine_yuan: Money | None = None
    reserved_yuan: Money | None = None
    committed_net_yuan: Money | None = None
    factors: dict[Literal["pqi", "pci_standard", "cost_yuan", "lane_m"], Factor]
    items: tuple[Assumption, ...] = Field(min_length=1)


def simulate(scenario, run_id, projects, *, decision_date):
    """Evaluate exactly the submitted subset. Real H2 holds can never be changed by assumptions."""
    s = Scenario.model_validate(scenario)
    if s.run_id != run_id:
        raise Rejected("wrong_scenario_version")
    if s.year < decision_date.year or any(i.window and i.window.start < decision_date for i in s.items):
        raise Rejected("scenario_before_decision")
    by_option = {o["option_id"]: p for p in projects for o in p["options"]}
    group = (s.year, s.pool)
    budget = available(s.budget_kind, s.budget_yuan, inspection=s.inspection_yuan, routine=s.routine_yuan,
                       reserved=s.reserved_yuan, committed_net=s.committed_net_yuan)
    selected, ranking, demand, held = [], [], {}, {}
    owners = set()
    for item in s.items:
        p = by_option.get(item.option_id)
        if not p or p["need_id"] in demand:
            raise Rejected("unknown_or_mutually_exclusive_option")
        owners.add(p["owner"])
        if len(owners) > 1:
            raise Rejected("cross_owner_funding_not_verified")
        demand[p["need_id"]] = (p["lane_m"], item.deferred_routine_yuan)
        held[p["project_id"]] = p["h2_tasks"]
        row = Scheme(option_id=item.option_id, needs=(p["need_id"],), year=s.year, pool=s.pool, basis=s.basis,
                     main_yuan=item.main_yuan, extra_yuan=item.extra_yuan, prerequisite=item.prerequisite,
                     feasible_method=None, window=item.window)
        if item.selected:
            selected.append(row)
        cost = None
        if item.main_yuan is not None and item.prerequisite != "unknown" and (
                item.prerequisite != "extra" or item.extra_yuan is not None):
            cost = yuan(amount(item.main_yuan) + amount(item.extra_yuan or 0))
        ranking.append(dict(project_id=p["project_id"], option_id=item.option_id, year=s.year, pool=s.pool,
                            basis=s.basis, priority=item.priority,
                            factors=dict(cost_yuan=cost, lane_m=p["lane_m"], pqi=p["condition"]["pqi"],
                                         pci_standard=p["condition"]["pci_standard"])))
    policy = dict(evidence=s.assumption_source, factors={k: v.model_dump() for k, v in s.factors.items()})
    ranked = rank_groups(ranking, {group: policy} if s.factors else {})[group]
    result = combination(selected, demand, year=s.year, pool=s.pool, basis=s.basis, balance=budget,
                         budget_kind=s.budget_kind)
    return dict(kind="user_hypothesis_only", run_id=run_id, input_hash=digest(s.model_dump(mode="json")),
                year=s.year, pool=s.pool, basis=s.basis, source=s.assumption_source,
                balance_yuan=None if budget is None else yuan(budget), submitted_needs=len(demand),
                outside_subset=len(projects)-len(demand), comparison=result, conditional_ranking=ranked,
                outstanding_h2=held, released=False)


def compare_scenarios(before, after, run_id, projects, *, decision_date):
    """Compare like-for-like needs, including every deferral. Report changes, not causal effects."""
    if (before.year, before.pool, before.basis, before.budget_kind) != (
            after.year, after.pool, after.basis, after.budget_kind):
        raise Rejected("incomparable_funding_basis")
    a, b = (simulate(s, run_id, projects, decision_date=decision_date) for s in (before, after))
    index = {o["option_id"]: p["project_id"] for p in projects for o in p["options"]}
    left, right = ({index[i.option_id]: i.model_dump() for i in s.items} for s in (before, after))
    if left.keys() != right.keys():
        raise Rejected("incomparable_demand_sets")
    changes = {}
    for pid in left:
        fields = sorted(k for k in left[pid] if left[pid][k] != right[pid][k])
        ranks = [r["conditional_ranking"]["projects"][pid]["rank"] for r in (a, b)]
        if fields or ranks[0] != ranks[1]:
            changes[pid] = dict(changed_fields=fields, ranks=ranks)
    old, new = a["comparison"], b["comparison"]
    balances = [r["remainder_yuan"] for r in (old, new)]
    return dict(before=a, after=b, project_changes=changes,
                account_changes=sorted(k for k in type(before).model_fields if k != "items"
                                       and getattr(before, k) != getattr(after, k)),
                newly_covered=sorted(set(new["covered"])-set(old["covered"])),
                newly_deferred=sorted(set(new["deferred"])-set(old["deferred"])),
                balance_change_yuan=None if None in balances else yuan(number(balances[1])-number(balances[0])),
                released=False)
