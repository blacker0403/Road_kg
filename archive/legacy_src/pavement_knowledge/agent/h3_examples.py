"""Reproducible controls only. No sample values may enter an operational comparison."""

from datetime import date

from .economics import INDICES, compare_life, evaluate
from .portfolio import Charge, Scheme, Window, available, combination, ledger, road_km, sensitivity
from .ranking import rank_groups


def _fees():
    grid = [("R", d, lane, 0, 10000) for d in ("up", "down") for lane in "ABC"]
    km = road_km(grid)
    basis = dict(scope="R-road", contract="contract-1", basis="test", start=date(2026, 1, 1),
                 end=date(2027, 1, 1), start_m=0, end_m=10000)
    lines = [Charge(**basis, line_id="patrol", category="inspection", work=("patrol",),
                    quantity=float(km), unit="km", rate_unit="km", rate_yuan=500),
             Charge(**basis, line_id="comprehensive", category="routine", work=("clean", "patch"),
                    quantity=float(km), unit="km", rate_unit="km", rate_yuan=1000)]
    for name, category in (("work_order", "routine"), ("bill", "engineering")):
        lines.append(Charge(**basis, line_id=name, category=category, work=("patch",), quantity=3,
                            unit="m2", rate_unit="m2", rate_yuan=100, included_in="comprehensive"))
    return dict(road_km=str(km), periodic_lane_km=str(road_km(grid, per_lane=True)),
                inputs=[r.model_dump(mode="json") for r in lines], result=ledger(lines))


def _resource_trials():
    basis = dict(year=2026, pool="test", basis="test")
    balance = available("total", 1200000, inspection=50000, routine=100000, reserved=30000, committed_net=20000)
    demand = {"A": (1000, None), "B": (500, None)}

    def scheme(name, cost, start, extra=None):
        window = Window(start=date(2026, 7, start), end=date(2026, 7, start+3), crew=name,
                        diversion="shared", permits_verified=True)
        return Scheme(**basis, option_id=name, needs=(name,), main_yuan=cost, extra_yuan=extra,
                      prerequisite="extra" if extra is not None else "none", feasible_method=True, window=window)

    def trial(*items, needs=demand):
        return combination(items, needs, **basis, balance=balance)

    b = scheme("B", 350000, 4)
    a = scheme("A", 600000, 1, 120000)
    return dict(budget_yuan=1200000, deductions_yuan=[50000, 100000, 30000, 20000],
                balance_yuan=str(balance), demand=demand, sample_schemes=[p.model_dump(mode="json") for p in (a, b)],
                sensitivity=sensitivity(balance, 950000, 0, 150000),
                prework=[dict(extra_yuan=x, **trial(scheme("A", 600000, 1, x), b))
                         for x in (0, 50000, 50100, 120000, 150000)],
                defer_b=trial(a), routine_rechecked=trial(a, needs={**demand, "B": (500, 20000)}),
                exhausted_then_defer=trial(scheme("A", 1000000, 1), needs={**demand, "B": (500, 20000)}),
                overlapping=trial(scheme("A", 600000, 1, 50000), scheme("B", 350000, 3)),
                shifted=trial(scheme("A", 600000, 1, 50000), b))


def _repricing():
    def data(price):
        return [dict(year=2026, pool=pool, project_id=key, priority="normal",
                     factors={"cost": v, "traffic": volume})
                for pool, key, v, volume in (("X", "a", price, 200), ("X", "b", 80, 300), ("X", "c", 90, 100),
                                             ("Y", "d", 50, 30), ("Y", "e", 20, 10))]
    policy = dict(evidence="synthetic", factors={"cost": dict(weight=0.7, direction="lower"),
                                                "traffic": dict(weight=0.3, direction="higher")})
    policies = {(2026, pool): policy for pool in ("X", "Y")}
    before = rank_groups(data(50), policies)
    after = rank_groups(data(120), policies, before)
    return dict(inputs=[data(50), data(120)], policy=policy, before=list(before.values()), after=list(after.values()),
                full_matches=after == rank_groups(data(120), policies),
                separate_pool_reused=before[2026, "Y"] is after[2026, "Y"])


def _economics():
    cost = dict(evidence="synthetic:cash_flow", review_status="synthetic", comparable=True, price_basis="test", discount=0.04,
                years=5, initial=100000, rebuild=[0]*6, maintenance=[0]+[2000]*5, last_life=8,
                detour_differs=True, users=[5000]+[100]*5)
    response = dict(kind="paired_response", evidence="synthetic:curves", review_status="synthetic",
                    weights={k: 0.25 for k in INDICES},
                    baseline={k: [80, 78, 76, 74, 72, 70] for k in INDICES},
                    treated={k: [90, 88, 86, 84, 82, 80] for k in INDICES})
    options = dict(base=dict(cost=cost, response=response),
                   variation=dict(cost={**cost, "initial": 110000}, response=response))
    return dict(inputs=options, evaluated=compare_life(options),
                baseline_only=evaluate(cost, dict(kind="model_prediction", pbi_bump=98, before_after=8)))


def controls():
    return dict(kind="synthetic_control_only", fees=_fees(), resources=_resource_trials(),
                repricing=_repricing(), economics=_economics())
