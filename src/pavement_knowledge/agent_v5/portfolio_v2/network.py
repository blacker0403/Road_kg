"""Deterministic feasible construction for large, overlapping multi-year offer sets."""
from dataclasses import dataclass


@dataclass(slots=True)
class Window:
    start: int
    end: int
    units: tuple
    cents: int
    benefit: float
    credit: tuple
    pv: float
    carbon: float | None
    net: float | None
    service: float | None


class NetworkSearch:
    """Rank minimum-length windows. Recompute marginal target credit and setup at insertion."""
    def __init__(self, program):
        self.p = program
        self.windows = []
        self.feasible = []
        for j, item in enumerate(program.options):
            if not item.required:
                continue
            end = j + item.required
            run = program.options[j:end]
            impacts = program.impacts[j:end]
            def known(key):
                values = [r[key] for r in impacts]
                return sum(values) if None not in values else None
            carbon = known("carbon_t")
            if program.policy.carbon_cap_t is not None and carbon is None:
                continue
            gains = item.gain if len(run) == 1 else sum(r.gain for r in run)
            credit = tuple(((item.group,t), float(g)) for t,g in enumerate(gains)
                           if g and (item.group,t) in program.credit)
            net = known("net_benefit_yuan")
            self.windows.append(Window(j, end, tuple(r.offer.index for r in run), sum(r.cents for r in run),
                                       known("score_km_year"), credit, known("pv_yuan")+program.setup_pv[j],
                                       carbon, None if net is None else net-program.setup_pv[j], known("service")))

    def solve(self, goal, floor, improvement, minimize, priority_groups=()):
        # Unit benefit and benefit per yuan can order the same options very
        # differently under loose and tight budgets. Verify both constructions.
        for efficiency in (True, False):
            self.construct(goal, floor, improvement, minimize, efficiency, priority_groups)
        key = "closed_km_year" if goal == "credit" else goal
        candidates = [(ids,r) for ids,r in self.feasible if r[key] is not None
                      and r["closed_km_year"]*1000+1e-6 >= floor and r["score_km_year"]+1e-6 >= improvement]
        if not candidates:
            return None
        return min(candidates, key=lambda x: (
                   -self.p.priority_credit(x[0], priority_groups) if priority_groups else 0.,
                   x[1][key] if minimize else -x[1][key],
                   x[1]["mean_gap_score_km_year"] if goal == "credit" else 0., x[1]["pv_yuan"]))[0]

    def construct(self, goal, floor, improvement, minimize, efficiency, priority_groups=()):
        p = self.p
        chosen, units = set(), set()
        money = [round((v or 0)*100) for v in p.caps]
        total = round(p.total*100) if p.total is not None else sum(money)
        carbon = p.policy.carbon_cap_t
        deficits = p.credit.copy()
        closed = score = 0.
        field = {"carbon_t":"carbon", "net_benefit_yuan":"net", "service":"service"}.get(goal)
        pool = [w for w in self.windows if not field or getattr(w, field) is not None]
        if field and not pool:
            return None

        def cost(w):
            if not efficiency:
                return 1.
            return max(w.carbon, 1.e-10) if goal == "carbon_t" else max(w.pv, .01)

        def insert(w, target=False):
            nonlocal closed, score, total, carbon
            if not units.isdisjoint(w.units) or carbon is not None and w.carbon > carbon+1e-9:
                return
            gain = sum(min(deficits[k],v) for k,v in w.credit)
            if target and gain <= 1.e-7:
                return
            item = p.options[w.start]
            left = item.previous in chosen
            right = w.end in chosen and p.options[w.end].previous == w.end-1
            spend = w.cents + (1-int(left)-int(right))*item.setup
            if spend > min(total, money[item.period]):
                return
            total -= spend
            money[item.period] -= spend
            if carbon is not None:
                carbon -= w.carbon
            chosen.update(range(w.start, w.end))
            units.update(w.units)
            for k,v in w.credit:
                deficits[k] = max(0., deficits[k]-v)
            closed += gain
            score += w.benefit

        quota = sum(p.credit.values()) if goal == "credit" else floor
        if quota > 0:
            order = sorted((w for w in pool if w.credit),
                           key=lambda w: (p.options[w.start].group not in priority_groups,
                                          -sum(min(p.credit[k],v) for k,v in w.credit)/cost(w), w.pv))
            for w in order:
                if closed+1e-7 >= quota:
                    break
                insert(w, True)
        if (goal == "credit" or p.policy.enforce_targets) and p.mean_floor:
            unmet = p.mean_floor.copy()
            def subtract(indices):
                for j in indices:
                    item = p.options[j]
                    for t, value in enumerate(item.offer.effect):
                        key = item.group,t
                        if key in unmet:
                            unmet[key] -= value*p.mean_m[item.offer.index,t]
            subtract(chosen)
            def mean_gain(w):
                group = p.options[w.start].group
                effect = sum(p.options[j].offer.effect*p.mean_m[p.options[j].offer.index]
                             for j in range(w.start,w.end))
                return sum(min(max(0.,unmet.get((group,t),0.)),v) for t,v in enumerate(effect))
            for w in sorted(pool, key=lambda w: -mean_gain(w)/cost(w)):
                if not any(v>1.e-6 for v in unmet.values()):
                    break
                if not units.isdisjoint(w.units) or mean_gain(w) <= 1.e-7:
                    continue
                insert(w)
                if w.start in chosen:
                    subtract(range(w.start,w.end))
            if p.policy.enforce_targets and any(v>1.e-6 for v in unmet.values()):
                return None
        if goal != "credit":
            def utility(w):
                if goal == "service":
                    return w.service
                if goal == "net_benefit_yuan":
                    return w.net
                return w.benefit
            if score+1e-7 < improvement:
                for w in sorted(pool, key=lambda w: -w.benefit/cost(w)):
                    if score+1e-7 >= improvement:
                        break
                    if w.benefit > 0:
                        insert(w)
            if not minimize:
                for w in sorted(pool, key=lambda w: (-utility(w)/cost(w), w.pv)):
                    if utility(w) > 0:
                        insert(w)

        if closed+1e-6 >= floor and score+1e-6 >= improvement:
            ids = sorted(chosen)
            self.feasible.append((ids,p.summarize(ids)))
