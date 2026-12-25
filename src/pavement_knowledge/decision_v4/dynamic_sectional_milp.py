"""Exact run-column formulation. x = X y, z = Z y; only y and lane indicators need branching."""
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from hashlib import sha256 as digest
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
import yaml
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import block_diag, coo_matrix, csr_matrix, hstack, vstack

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v3.network_decision_adapter import local_network
from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
from pavement_knowledge.decision_v3.tiered_queues import SafetyPreemptionQueue, StructureSpecialQueue

from . import CONFIG, KEY, METHOD, OUT, ROOT, UNIT, load_catalog, load_config
from .lcca_v4 import default_options, iri_from_rqi
from .upstream_v4_adapter import PATHS, checked

D2 = OUT.parent / "d2"
BASELINES = ("Statutory-MRI-Rank", "Static-Year1-Myopic", "Corridor-Greedy", "Unit-Greedy")

PINNED_SOURCES = ROOT/"scripts/decision_v4/pinned_sources"
LCCA_SOURCE = "src/pavement_knowledge/decision_v4/lcca_v4.py"
LCCA_LIVE = "98023f28a6985b61793802e3cc0fe84df2d29d76bf9b2c09555f488c8337b16a"


def verify_stage_file(name, expected):
    """The sealed D1/D2 implementation and the isolated writer have independent pins."""
    if name == LCCA_SOURCE:
        checked(ROOT/name, LCCA_LIVE)
        if expected != LCCA_LIVE:
            return checked(PINNED_SOURCES/"lcca_v4.py.snapshot", expected)
    return checked(ROOT/name, expected)


def verify_d1(cfg):
    pin = cfg["d2"]["d1_provenance_sha256"]
    path = OUT/"provenance.json"
    checked(path, pin)
    doc = json.loads(path.read_text())
    for name, expected in doc["outputs_sha256"].items():
        checked(OUT/name, expected)
    for name, expected in (doc["code_sha256"] | doc["inputs_sha256"] | doc["config_sha256"]).items():
        if name == "configs/decision_v4/decision_v4.yaml":
            # D2 is an append-only YAML section. Verify every byte of the sealed D1 prefix.
            prefix, sep, suffix = (ROOT/name).read_bytes().partition(b"\nd2:\n")
            if not sep or digest(prefix).hexdigest() != expected:
                raise ValueError("D1 configuration SHA-256 mismatch")
            if set(yaml.safe_load(sep+suffix)) != {"d2"}:
                raise ValueError("Unexpected top-level override after D1 config")
        else:
            verify_stage_file(name, expected)
    return doc


def read_network(cfg):
    doc = verify_d1(cfg)
    net = local_network(cfg)
    grid = net.network.set_index(UNIT)
    options = default_options(pd.read_parquet(OUT/"lcca_v4_options.parquet"), cfg).copy()
    options["lane_position"] = options[UNIT].map(grid.lane_position)
    ranks = pd.read_csv(OUT/"smaa_v4_rankings.csv")
    ranks = ranks[ranks.weight_regime.eq(cfg["primary_regime"])].set_index(UNIT)
    if set(ranks.index) != set(grid.index[grid.candidate]) or grid.loc[options[UNIT], "is_special"].any():
        raise ValueError("Candidate or special-asset mismatch")
    if len(options) != doc["primary_options"] or options.duplicated(KEY).any():
        raise ValueError("Incomplete D1 option set")
    return doc, grid, options


def incidence(groups, n):
    rows, cols = [], []
    for i, group in enumerate(groups):
        rows.extend([i]*len(group))
        cols.extend(group)
    return coo_matrix((np.ones(len(cols)), (rows, cols)), shape=(len(groups), n)).tocsr()


def curves(frame):
    rows = [json.loads(s) for s in frame.baseline_curves]
    return {k: np.array([r[k] for r in rows]) for k in rows[0]}


def performance(o, base, catalog, years, recovery=None, lives=None):
    """Improvement at annual assessment, age zero in the work year. No repeat work."""
    specs = [catalog["treatments"][k] for k in o[METHOD]]
    life = o.service_life_years.to_numpy() if lives is None else lives
    alpha = o.alpha_m.to_numpy()
    if recovery is None:
        recovery = {k: np.array([s["recovery"][k] for s in specs]) for k in ("pci", "rqi", "rdi", "sri")}
    weights = load_config()["pqi_weights"]["asphalt"]["expressway"]
    deficit = {k: (100-base[k][:, 1:years+1])*v[:, None] for k, v in recovery.items()}
    pqi = sum(weights[k]*d for k, d in deficit.items())
    ages = np.arange(years)[None, :] - np.arange(years)[:, None]
    retained = np.where(ages[:, None, :] < 0, 0., 1-np.minimum(
        np.maximum(ages[:, None, :], 0)/life[None, :, None], 1.)**alpha[None, :, None])
    return retained*pqi, retained*deficit["rqi"]


def economics(o, base, rqi_gain, life, cost, cfg, catalog):
    """Per unit and per start. Positive RUC is additional cost relative to untreated travel."""
    years = len(rqi_gain)
    t = np.arange(years)
    df = (1+cfg["discount_rate"])**-t.astype(float)
    salvage = np.maximum(0., 1-(years-t[:, None])/life[None, :])
    pvc = cost*(df[:, None]-salvage/(1+cfg["discount_rate"])**years)
    setup = df[:, None]*o.setup_yuan.to_numpy()
    ruc = catalog["ruc"]
    voc, work = ruc["voc"], ruc["work_zone"]
    flow = o.lane_flow_scenario.to_numpy()
    exposure = flow*o.length_m.to_numpy()/1000*voc["days_per_year"]*voc["incremental_yuan_per_vehicle_km_per_iri"]
    untreated = base["rqi"][:, 1:years+1]
    change = iri_from_rqi(untreated+rqi_gain, "expressway", voc)-iri_from_rqi(untreated, "expressway", voc)
    operating = (change @ (df/(1+cfg["discount_rate"])))*exposure
    delay = (df[:, None]*flow*work["hours_per_intervention"]/24*work["delay_minutes_per_vehicle"]/60
             * work["value_yuan_per_vehicle_hour"])
    return pvc, setup, operating, delay


@dataclass
class Plan:
    vector: np.ndarray
    gap: float
    seconds: float
    status: str
    bound: float = np.nan


class DynamicMILP:
    """Every legal start/end pair is a column. Adjacent identical runs must merge."""
    def __init__(self, options, years, cfg, lane_coordination=True):
        self.cfg, self.years, self.coordinated = cfg, years, lane_coordination
        self.spec = spec = cfg["d2"]
        if years < 1 or years > cfg["planning_horizon"] or not 0 <= spec["shared_tc_share"] <= 1:
            raise ValueError("Invalid planning horizon or traffic-control share")
        m = self.topology = SectionalMILP(options)
        self.o = o = m.o
        self.runs = []
        for first, window in m.windows.items():
            run = list(window)
            while True:
                if not m.transition[run[-1]]:
                    self.runs.append(tuple(run))
                if run[-1] not in m.next:
                    break
                run.append(m.next[run[-1]])
        if not self.runs:
            raise ValueError("No constructible sections")
        self.nr = nr = len(self.runs)
        self.starts = starts = np.array([r[0] for r in self.runs])
        self.X = incidence(self.runs, m.n).T.tocsr()
        self.Z = coo_matrix((np.ones(nr), (starts, np.arange(nr))), shape=(m.n, nr)).tocsr()
        self.ny = nr*years
        self.by_unit = defaultdict(list)
        self.by_start = defaultdict(list)
        self.ends = defaultdict(list)
        for j, run in enumerate(self.runs):
            self.by_start[run[0]].append(j)
            self.ends[run[-1]].append(j)
            for i in run:
                self.by_unit[m.ids[i]].append(j)
        # y is a non-overlapping section packing. At a same-method seam, the left
        # section cannot end where the right starts. Thus z=x(1-x_prev) exactly.
        seams = [left+self.by_start[m.next[i]] for i, left in self.ends.items()
                 if i in m.next and m.next[i] in self.by_start]
        once = incidence(list(self.by_unit.values()), nr)
        self.once = hstack([once]*years, format="csr")
        self.seams = block_diag([incidence(seams, nr)]*years, format="csr")
        self._coordination()
        self.run_index = {r: j for j, r in enumerate(self.runs)}
        self.base = curves(o)
        catalog = load_catalog()
        self.uplift, rqi = performance(o, self.base, catalog, years)
        pvc, setup, operating, delay = economics(o, self.base, rqi, o.service_life_years.to_numpy(),
                                                  o.var_cost_yuan.to_numpy(), cfg, catalog)
        gain = self.uplift * (o.area_m2.to_numpy()*~m.transition)[None, :, None]/100
        self.metrics = dict(
            spend=self.project(o.var_cost_yuan, o.setup_yuan, self.saving),
            gain=self.project(gain.sum(axis=2)),
            immediate=self.project(np.stack([gain[t, :, t] for t in range(years)])),
            agency_pvc=self.project(pvc, setup, self.pv_saving),
            ruc=self.project(operating, delay),
            carbon=self.project(o.carbon_kg_co2e_hi/o.interventions),
            carbon_lo=self.project(o.carbon_kg_co2e_lo/o.interventions))
        self.year_cost = incidence([np.flatnonzero(self.year_idx == t) for t in range(years)], self.n
                                   ).multiply(self.metrics["spend"]).tocsr()
        self.logs = []

    def _coordination(self):
        m, o, spec = self.topology, self.o, self.spec
        # w is the AND of adjacent lane start indicators in the same kilometre block.
        # One common component is saved per occupied adjacent pair, never for same-lane starts.
        lanes = defaultdict(list)
        if self.coordinated:
            for j, i in enumerate(self.starts):
                r = o.iloc[i]
                block = int(r.start_m // spec["corridor_block_m"])
                lanes[r.route_id, r.direction, block, int(r.lane_position)].append(j)
        edges = [(k, (*k[:3], k[3]+1)) for k in lanes if (*k[:3], k[3]+1) in lanes]
        self.edges, self.lanes = edges, lanes
        self.nw = len(edges)*self.years
        self.n = self.ny + self.nw
        self.year_idx = np.repeat(np.arange(self.years), self.nr).tolist() + list(np.repeat(np.arange(self.years), len(edges)))
        self.year_idx = np.asarray(self.year_idx)
        self.saving = np.tile([spec["shared_tc_share"]*o.setup_yuan.iloc[
            self.starts[lanes[a]+lanes[b]]].min() for a, b in edges], self.years)
        self.pv_saving = self.saving/(1+self.cfg["discount_rate"])**self.year_idx[self.ny:]
        limits, coefs, rhs = [], [], []
        for t in range(self.years):
            for e, (a, b) in enumerate(edges):
                w = self.ny + t*len(edges)+e
                sides = [[t*self.nr+j for j in lanes[k]] for k in (a, b)]
                # w <= any(left), w <= any(right), w >= y_left+y_right-1.
                for side in sides:
                    limits.append([w, *side]); coefs.extend([1., *([-1.]*len(side))]); rhs.append(0.)
                for left in sides[0]:
                    for right in sides[1]:
                        limits.append([left, right, w]); coefs.extend([1., 1., -1.]); rhs.append(1.)
        row = np.repeat(np.arange(len(limits)), [len(r) for r in limits]).astype(int)
        coord = coo_matrix((coefs, (row, [j for r in limits for j in r])), shape=(len(limits), self.n))
        base = vstack([self.once, self.seams])
        self.A = vstack([hstack([base, csr_matrix((base.shape[0], self.nw))]), coord], format="csr")
        self.ub = np.r_[np.ones(base.shape[0]), rhs]

    def project(self, unit, start=0., savings=None):
        def array(a):
            return np.broadcast_to(np.asarray(a, float), (self.years, len(self.o)))
        value = (self.X.T @ array(unit).T + self.Z.T @ array(start).T).T.ravel()
        return np.r_[value, np.zeros(self.nw) if savings is None else -savings]

    def vector(self, chosen):
        v = np.zeros(self.n)
        v[list(chosen)] = 1
        for t in range(self.years):
            for e, (a, b) in enumerate(self.edges):
                v[self.ny+t*len(self.edges)+e] = all(v[t*self.nr+np.array(self.lanes[k])].any() for k in (a, b))
        return v

    def xz(self, v):
        y = v[:self.ny].reshape(self.years, self.nr)
        return (self.X @ y.T).T, (self.Z @ y.T).T

    def required(self, fixed):
        return [self.X.getrow(i).indices + t*self.nr for t, i in fixed]

    def check(self, v, caps, fixed=()):
        if (len(v) != self.n or not np.isin(v, [0, 1]).all() or (self.A @ v > self.ub+1e-7).any()
                or (self.year_cost @ v > np.asarray(caps)+1e-5).any()
                or any(v[ids].sum() != 1 for ids in self.required(fixed))):
            raise ValueError("Infeasible section, safety commitment or annual budget")
        x, z = self.xz(v)
        for t in range(self.years):
            selected = set(np.flatnonzero(x[t]))
            if set(np.flatnonzero(z[t])) != {i for i in selected if self.topology.prev.get(i) not in selected}:
                raise ValueError("Start linearization failed")
        return v

    def solve(self, objective, caps, fixed=(), *, tier="annual", bounds=(), extra=None,
              blocked=(), limit=None, gap=None, case=""):
        """Maximize a linear objective. Extension variables implement regret epigraphs."""
        tic = perf_counter()
        tol = self.spec["solver_gap"] if gap is None else gap
        if len(caps) != self.years or not np.isfinite(caps).all() or min(caps) < 0:
            raise ValueError("Invalid annual caps")
        rows = [self.A, self.year_cost]
        upper = [self.ub, caps]
        if fixed:
            rows.append(-incidence(self.required(fixed), self.n))
            upper.append(-np.ones(len(fixed)))
        for vec, cap in bounds:
            rows.append(csr_matrix(vec))
            upper.append([cap])
        A = vstack(rows, format="csr")
        rhs = np.concatenate(upper)
        hi = np.ones(self.n)
        hi[list(blocked)] = 0
        # A committed x rules out every other method/year on that physical unit.
        for (t, i), allowed in zip(fixed, self.required(fixed)):
            incompatible = np.add.outer(np.arange(self.years)*self.nr, self.by_unit[self.topology.ids[i]])
            hi[np.setdiff1d(incompatible.ravel(), allowed)] = 0
        c = -np.asarray(objective, float)
        if extra is not None:
            add, limits, cost = extra
            A = vstack([hstack([A, csr_matrix((A.shape[0], len(cost)))]), add])
            rhs, c, hi = np.r_[rhs, limits], np.r_[c, cost], np.r_[hi, np.full(len(cost), np.inf)]
        solver_start = perf_counter()
        result = milp(c, integrality=np.r_[np.ones(self.n), np.zeros(len(c)-self.n)],
                      bounds=Bounds(np.zeros(len(hi)), hi), constraints=LinearConstraint(A.tocsc(), -np.inf, rhs),
                      options={"mip_rel_gap": tol, "time_limit": limit or self.spec["time_limit_s"]})
        seconds = perf_counter()-solver_start
        elapsed = perf_counter()-tic
        if result.x is None or result.status not in (0, 1):
            raise RuntimeError(f"{tier}: {result.message}")
        v = np.rint(result.x[:self.n])
        self.check(v, caps, fixed)
        if any(vec @ v > cap+1e-4 for vec, cap in bounds):
            raise ValueError("Epsilon violation")
        lower = -c @ np.r_[v, result.x[self.n:]]
        upper = -result.mip_dual_bound
        achieved = max(0., upper-lower)/max(abs(lower), 1e-12)
        if (not np.isfinite([lower, upper, achieved, result.mip_gap]).all()
                or lower > upper+1e-5 or not np.isclose(lower, -result.fun, rtol=1e-8, atol=1e-6)
                or not np.isclose(achieved, result.mip_gap, rtol=1e-5, atol=1e-8)
                or (result.status == 0 and achieved > tol+1e-8)):
            raise RuntimeError(f"{tier} {case}: inconsistent HiGHS certificate {lower}, {upper}, {result.mip_gap}")
        upper = max(lower, upper)  # Roundoff at equal bounds.
        status = "certified" if achieved <= tol+1e-10 else "time_limit_incumbent"
        self.logs.append(dict(tier=tier, case=case, seconds=elapsed, solver_seconds=seconds, gap=achieved,
                              status=status, target_gap=tol, lower_bound=lower, upper_bound=upper,
                              highs_gap=result.mip_gap, solver_status=result.status))
        return Plan(v, float(achieved), elapsed, status, float(upper))

    def totals(self, v):
        return {k: float(c @ v) for k, c in self.metrics.items()}

    def safety(self, caps):
        """Reserve disjoint, skid-restoring v3 work zones before discretionary investment."""
        fixed, used, chosen, audit = [], set(), [], []
        index = {(r.segment_id, r.treatment_id): i for i, r in enumerate(self.o.itertuples())}
        lookup = {r: j for j, r in enumerate(self.runs)}
        for t, cap in enumerate(caps):
            tic = perf_counter()
            sub = SectionalMILP(self.o[~self.o[UNIT].isin(used)], self.spec["solver_gap"])
            solve_start = perf_counter()
            q = SafetyPreemptionQueue(sub, cap, self.cfg)
            solver_seconds = perf_counter()-solve_start
            p = q.reserve
            # v3 reports its certified gap. Reconstruct the cardinality-first
            # objective and its implied upper bound in the original units.
            ids = sorted(p.chosen)
            value = 0.
            if ids:
                severity = np.clip(1-sub.o.sri_t.fillna(100).to_numpy(float)/100, 0, 1)
                value = float((sub.safe[ids]*(1+severity[ids]/(2*sub.safe.sum()))).sum()
                              - p.spend/(4*q.limit*sub.safe.sum()))
            self.logs.append(dict(tier="safety", case=str(self.spec["start_year"]+t),
                                  seconds=perf_counter()-tic, solver_seconds=solver_seconds, gap=p.gap, status="certified",
                                  lower_bound=value, upper_bound=value+abs(value)*p.gap, highs_gap=p.gap,
                                  target_gap=self.spec["solver_gap"]))
            for start in sorted(p.starts):
                i, run = start, []
                while i in p.chosen:
                    key = (sub.ids[i], sub.o.at[i, METHOD])
                    r = index[key]
                    fixed.append((t, r)); used.add(key[0]); run.append(r)
                    audit.append(dict(year=self.spec["start_year"]+t, segment_id=key[0], treatment_id=key[1],
                                      safety_trigger=bool(sub.safe[i]), priority_cap_yuan=q.limit,
                                      priority_spend_yuan=p.spend, source="JTG/T 5310-2026 §6.3.1"))
                    i = sub.next.get(i)
                chosen.append(t*self.nr+lookup[tuple(run)])
            if not p.chosen:
                break
        self.check(self.vector(chosen), caps, fixed)
        return fixed, chosen, audit

    def from_x(self, selected):
        """Canonicalize a feasible unit schedule into maximal same-method runs."""
        chosen = []
        for t, ids in enumerate(selected):
            for i in sorted(ids):
                if self.topology.prev.get(i) in ids:
                    continue
                run = []
                while i in ids:
                    run.append(i)
                    i = self.topology.next.get(i)
                chosen.append(t*self.nr+self.run_index[tuple(run)])
        return self.vector(chosen)

    def baseline(self, name, caps, fixed, reserved):
        tic = perf_counter()
        if name not in BASELINES:
            raise ValueError("Unknown comparator")
        selected = [set(i for s, i in fixed if s == t) for t in range(self.years)]
        used = {self.topology.ids[i] for _, i in fixed}
        v = self.vector(reserved)
        gaps = []
        for t in range(self.years):
            sl = slice(t*self.nr, (t+1)*self.nr)
            if name == "Static-Year1-Myopic":
                # Repeated current-year optimization, with later priority reservations frozen.
                past_future = np.arange(self.ny)//self.nr != t
                held = np.flatnonzero(past_future & (v[:self.ny] == 1))
                lock = np.zeros(self.n)
                lock[held] = -1
                score = np.zeros(self.n)
                score[sl] = self.metrics["immediate"][sl]
                plan = self.solve(score, caps, fixed, tier="myopic", case=str(t+self.spec["start_year"]),
                                  bounds=[(lock, -len(held))],
                                  blocked=np.flatnonzero(past_future & (v[:self.ny] == 0)))
                v = plan.vector
                gaps.append(plan.gap)
                continue
            cost = self.metrics["spend"][sl]
            efficiency = self.metrics["gain"][sl]/cost
            if name == "Corridor-Greedy":
                priority = efficiency
            else:
                if name == "Statutory-MRI-Rank":
                    # Annual condition update to the D1 MRI, retaining its other four factors.
                    pqi = self.base["pqi"][:, t+1]
                    original = self.base["pqi"][:, 0]
                    floor = self.cfg["weight_regimes"]["W_ordinal"]["minimum"]
                    weight = floor+(1-5*floor)*sum(1/i for i in range(1, 6))/5
                    def condition(p):
                        b = self.cfg["pqi_boundary"]
                        return 100-100*np.maximum(0, p-b)/max(p[~self.topology.transition].max()-b, 1e-9)
                    unit = self.o.expected_mri.to_numpy()+weight*(condition(pqi)-condition(original))
                else:
                    unit = self.uplift[t].sum(axis=1)*self.o.area_m2.to_numpy()/self.o.var_cost_yuan.to_numpy()
                unit[self.topology.transition] = -np.inf
                priority = np.array([max(unit[list(r)]) for r in self.runs])
            # A seed can only be admitted with a complete legal window.
            for j in np.lexsort((np.arange(self.nr), -efficiency, -priority)):
                run = self.runs[j]
                if any(self.topology.ids[i] in used for i in run):
                    continue
                selected[t].update(run)
                trial = self.from_x(selected)
                if (self.year_cost @ trial)[t] <= caps[t]+1e-6:
                    v = trial
                    used.update(self.topology.ids[i] for i in run)
                else:
                    selected[t].difference_update(run)
        self.check(v, caps, fixed)
        gap = max(gaps, default=np.nan)
        return Plan(v, gap, perf_counter()-tic, "annual_milp" if gaps else "rank_or_greedy")


def kpi(scores, lengths, target):
    """Length denominators include unknown PQI. Bounds range over [0,100] only there."""
    scores, lengths = np.asarray(scores, float), np.asarray(lengths, float)
    if scores.shape != lengths.shape or not np.isfinite(lengths).all() or (lengths <= 0).any():
        raise ValueError("Invalid KPI length support")
    ok = np.isfinite(scores)
    if not ((scores[ok] >= 0) & (scores[ok] <= 100+1e-8)).all():
        raise ValueError("Invalid PQI")
    total, known = lengths.sum(), lengths[ok].sum()
    unknown = total-known
    excellent = lengths[ok & (scores >= target["cutoff"])].sum()
    weighted = scores[ok] @ lengths[ok]
    row = dict(units=len(scores), evaluated_units=int(ok.sum()), length_m=total, evaluated_m=known,
               unknown_m=unknown, excellent_m=excellent)
    for key, numerator, threshold in (("excellent_pct", 100*excellent, target["PQI"]),
                                      ("mean_pqi", weighted, target["PQI_mean"])):
        lower = numerator/total if total else np.nan
        upper = (numerator+100*unknown)/total if total else np.nan
        row[key+"_known"] = numerator/known if known else np.nan
        row[key+"_lo"], row[key+"_hi"], row[key+"_target"] = lower, upper, threshold
        row[key+"_status"] = ("empty" if not total else "pass" if lower >= threshold else
                              "fail" if upper < threshold else "undetermined")
    return row


def kpi_rows(model, plan, grid, natural, label):
    x, _ = model.xz(plan.vector)
    target = model.cfg["kpi_targets"]["高速公路"]
    length = grid.length_m.to_numpy()
    active = np.zeros(len(grid), bool)
    for h in range(model.years):
        pqi = natural[:, h].copy()
        for t in range(h+1):
            idx = np.flatnonzero(x[t])
            pos = grid.index.get_indexer(model.o.iloc[idx][UNIT])
            if (pos < 0).any() or not np.isfinite(pqi[pos]).all():
                raise ValueError("Unbound PQI intervention")
            active[pos] = True
            pqi[pos] += model.uplift[t, idx, h]
        for scope, mask in (("treated_to_date", active), ("full_network", np.ones_like(active))):
            yield dict(plan_id=label, year=model.spec["start_year"]+h, scope=scope,
                       **kpi(pqi[mask], length[mask], target))


def section_rows(model, v, label):
    for col in np.flatnonzero(v[:model.ny]):
        t, j = divmod(int(col), model.nr)
        run = model.runs[j]
        r, last = model.o.iloc[run[0]], model.o.iloc[run[-1]]
        yield dict(plan_id=label, year=model.spec["start_year"]+t, route_id=r.route_id, direction=r.direction,
                   lane=r.lane, corridor_id=r.corridor_id, corridor_block=int(r.start_m//model.spec["corridor_block_m"]),
                   treatment_id=r.treatment_id, start_m=r.start_m, end_m=last.end_m, length_m=last.end_m-r.start_m,
                   min_length_m=r.min_length_m, length_exempt=bool(model.topology.exempt[run[0]]),
                   n_units=len(run), n_connectors=int(model.topology.transition[list(run)].sum()),
                   segment_ids=json.dumps(model.topology.ids[list(run)].tolist()), setup_yuan=r.setup_yuan,
                   gross_spend_yuan=model.metrics["spend"][col], gain_m2_year=model.metrics["gain"][col])


def report(model, plan, caps, fixed, label, network_n, candidate_n):
    v = model.check(plan.vector, caps, fixed)
    x, z = model.xz(v)
    count = int(x.sum())
    endpoint = int(x[:, ~model.topology.transition].sum())
    return dict(plan_id=label, horizon=model.years, budget_yuan=sum(caps), annual_caps=json.dumps(list(caps)),
                annual_spend=json.dumps((model.year_cost @ v).tolist()), n_units=count, n_candidates=endpoint,
                sections=int(z.sum()), network_n=network_n, candidate_n=candidate_n,
                network_pct=100*count/network_n, candidate_pct=100*endpoint/candidate_n,
                priority_units=len(fixed), priority_triggers=sum(int(model.topology.safe[i]) for _, i in fixed),
                skid_restored=int(x[:, model.topology.safe].sum()), shared_tc_yuan=model.saving @ v[model.ny:],
                seconds=plan.seconds, mip_gap=plan.gap, status=plan.status, **model.totals(v))


def epsilon_frontier(model, caps, fixed, best, sections):
    """Minimize each resource under explicit performance floors; intersect resource caps."""
    c = model.metrics
    gain_max = c["gain"] @ best.vector
    rows = []
    for fraction in model.spec["epsilon_gain_fractions"]:
        floor = fraction*gain_max
        constraints = [(-c["gain"], -floor)]
        anchors = []
        for objective in ("agency_pvc", "carbon", "ruc"):
            p = model.solve(-c[objective], caps, fixed, tier="epsilon", bounds=constraints,
                            case=f"min_{objective}_{fraction}", limit=6)
            anchors.append(p)
            label = f"epsilon_min_{objective}_{fraction}"
            sections.extend(section_rows(model, p.vector, label))
            rows.append(dict(plan_id=label, budget_yuan=sum(caps), objective="min_"+objective, gain_floor=floor,
                             lower_bound=-p.bound, upper_bound=c[objective] @ p.vector, **model.totals(p.vector),
                             status=p.status, mip_gap=p.gap, seconds=p.seconds))
        # The coordinate-wise maximum admits all three anchors by construction.
        limits = {k: max(c[k] @ p.vector for p in anchors) for k in ("agency_pvc", "carbon", "ruc")}
        p = model.solve(c["gain"], caps, fixed, tier="epsilon", case=f"max_gain_{fraction}",
                        bounds=constraints+[(c[k], v) for k, v in limits.items()])
        label = f"epsilon_max_gain_{fraction}"
        sections.extend(section_rows(model, p.vector, label))
        rows.append(dict(plan_id=label, budget_yuan=sum(caps), objective="max_gain", gain_floor=floor,
                         lower_bound=c["gain"] @ p.vector, upper_bound=p.bound,
                         **{k+"_cap": v for k, v in limits.items()},
                         **model.totals(p.vector), status=p.status, mip_gap=p.gap, seconds=p.seconds))
    table = pd.DataFrame(rows)
    values = table[["agency_pvc", "carbon", "ruc", "gain"]].to_numpy()*[1, 1, 1, -1]
    table["nondominated_on_grid"] = [not ((values <= v+1e-6).all(1) & (values < v-1e-6).any(1)).any()
                                       for v in values]
    return table


def matched_constraints(model, target):
    """Exact bill equality and implied residue cuts for rare partial-length units."""
    from itertools import product
    cost = model.metrics["spend"]
    bounds = [(cost, target), (-cost, -target)]
    if model.nw or not np.allclose(100*cost, np.rint(100*cost), rtol=0, atol=1e-5):
        return bounds
    # Work in cents. A residue group with a common physical unit can occur at most once.
    for modulus in (12500, 2500, 500):
        rem = np.rint(100*cost).astype(int) % modulus
        residues = np.unique(rem[rem != 0])
        if not 0 < len(residues) <= 8:
            continue
        groups = [np.flatnonzero(rem == r) for r in residues]
        if not all(set.intersection(*(set(model.topology.ids[list(model.runs[j % model.nr])])
                                      for j in g)) for g in groups):
            continue
        possible = np.array([mask for mask in product((0, 1), repeat=len(groups))
                             if (mask @ residues-round(100*target)) % modulus == 0])
        if not len(possible):
            raise ValueError("Unreachable matched bill")
        for i, g in enumerate(groups):
            if np.ptp(possible[:, i]) == 0:
                row = np.zeros(model.n)
                row[g] = 1 if possible[0, i] == 0 else -1
                bounds.append((row, -int(possible[0, i])))
        if len(possible) == 1:
            # Remove fixed cents and divide out the exact lattice spacing.
            scaled = np.rint(100*cost).astype(int)//modulus
            rhs = (round(100*target)-int(possible[0] @ residues))//modulus
            bounds[:2] = [(scaled, rhs), (-scaled, -rhs)]
        break
    return bounds


def annual_screen(model, bounds, fixed):
    """Exact cost-labelled interval DAG presolve, keeping every optimal run including ties."""
    cost, target = bounds[0]
    if model.years != 1 or model.nw or not np.issubdtype(cost.dtype, np.integer):
        return [], None
    # Each cut fixes the use of a residue class whose runs overlap on one unit.
    # Required units cannot be skipped, or crossed by a run of another method.
    ids = model.topology.ids
    position = {s: k for k, s in enumerate(dict.fromkeys(s for s in ids if s in model.by_unit))}
    n = len(position)
    starts = defaultdict(list)
    required, forbidden = set(), set()

    def force(sid, allowed):
        required.add(position[sid])
        forbidden.update(set(model.by_unit[sid])-set(allowed))

    for (_, i), cols in zip(fixed, model.required(fixed)):
        force(ids[i], cols)
    for row, rhs in bounds[2:]:
        cols = np.flatnonzero(row)
        if rhs == 0:
            forbidden.update(cols)
        else:
            common = set.intersection(*(set(ids[list(model.runs[j])]) for j in cols))
            force(min(common), cols)
    for j, run in enumerate(model.runs):
        if j not in forbidden and cost[j] <= target:
            start = position[ids[run[0]]]
            if position[ids[run[-1]]] != start+len(run)-1:
                return [], None
            starts[start].append((j, start+len(run), model.topology.next.get(run[-1])))
    gain = model.metrics["gain"]
    # State (physical position, forbidden same-method successor) with a vector
    # of exact remaining bills. Skipping a unit clears the seam restriction.

    @cache
    def best(i, seam):
        scores = np.full(target+1, -np.inf)
        if i == n:
            scores[0] = 0.
            return scores
        if i not in required:
            scores[:] = best(i+1, None)
        for j, end, successor in starts[i]:
            if model.starts[j] != seam:
                tail = scores[cost[j]:]
                np.maximum(tail, gain[j]+best(end, successor)[:len(tail)], out=tail)
        return scores

    opt = best(0, None)[target]
    if not np.isfinite(opt):
        raise ValueError("No reachable exact bill")
    keep, visited = set(), set()
    stack = [(0, None, target)]
    while stack:
        i, seam, bill = stack.pop()
        if i == n or (i, seam, bill) in visited:
            continue
        visited.add((i, seam, bill))
        floor = best(i, seam)[bill]-1e-8
        if i not in required and best(i+1, None)[bill] >= floor:
            stack.append((i+1, None, bill))
        for j, end, successor in starts[i]:
            rest = bill-cost[j]
            if model.starts[j] != seam and rest >= 0 and gain[j]+best(end, successor)[rest] >= floor:
                keep.add(j)
                stack.append((end, successor, rest))
    best.cache_clear()
    return sorted(set(range(model.n))-keep), opt


def matched_plan(model, caps, fixed, baseline):
    tic = perf_counter()
    model.check(baseline.vector, caps, fixed)
    spend, gain = model.metrics["spend"], model.metrics["gain"]
    bill = spend @ baseline.vector
    bounds = matched_constraints(model, bill)
    blocked, optimum = annual_screen(model, bounds, fixed)
    p = model.solve(gain, caps, fixed, bounds=bounds, tier="matched", blocked=blocked,
                    case=str(bill), limit=model.spec["matched_limit_s"])
    p.seconds = perf_counter()-tic
    model.logs[-1].update(seconds=p.seconds, interval_dp_bound=optimum, screened_columns=len(blocked))
    if abs(spend @ p.vector - bill) > 1e-5:
        raise ValueError("Unmatched agency spend")
    if optimum is not None and not np.isclose(gain @ p.vector, optimum, rtol=1e-10, atol=1e-6):
        raise ValueError("Annual interval recurrence and MILP disagree")
    return p


def _v3_parity(grid, model, mode, budget):
    old = grid[(grid.gap_mode == mode) & (grid.budget_yuan == budget)].iloc[0]
    ids = {tuple(k): i for i, k in enumerate(model.o[KEY].to_numpy())}
    chosen = {ids[tuple(k)] for k in json.loads(old.selected_keys)}
    v = model.from_x([chosen])
    # Revalue both allocations on identical natural paths. Keep the original bill distinct.
    repriced = model.metrics["spend"] @ v
    return dict(v3_spend_yuan=old.total_cost_yuan, v3_units=old.n_units, v3_candidates=old.n_candidates,
                v3_repriced_yuan=repriced, v3_repriced_within_budget=repriced <= budget,
                v3_common_gain=model.metrics["gain"] @ v)


def run_dynamic(cfg, grid, options, work):
    from .robust_and_voi import robust_analysis
    spec = cfg["d2"]
    network_n, candidate_n = len(grid), int(grid.candidate.sum())
    horizons = cfg["planning_horizon"]
    candidates = grid[grid.candidate].reset_index()
    special = StructureSpecialQueue(cfg).schedule(candidates)
    special.to_csv(work/"structure_special_queue.csv", index=False)
    source = pd.read_parquet(ROOT/PATHS, columns=[UNIT, "pqi", "horizon"], filters=[
        ("model", "=", cfg["default_path"][0]), ("scenario", "=", cfg["default_path"][1])])
    natural = source.pivot(index=UNIT, columns="horizon", values="pqi").loc[grid.index].to_numpy()
    v3 = pd.read_csv(ROOT/"results/research/decision_v3/pareto_budget_frontier.csv")
    frontier, baselines, matches, sections, safety, kpis, ablation, logs = [], [], [], [], [], [], [], []
    robust_case = epsilon_case = None
    cases = [(mode, 1, cfg["budget_grid_yuan"]) for mode in cfg["gap_modes"]]
    cases.append(("allow_gap_bridging", horizons, spec["five_year_budgets_yuan"]))
    for mode, years, budgets in cases:
        frame = options if mode == "allow_gap_bridging" else options[~options.is_transition]
        m = DynamicMILP(frame, years, cfg)
        if years > 1:
            off = DynamicMILP(frame, years, cfg, lane_coordination=False)
        for budget in budgets:
            label = f"{years}y_{mode}_{budget}"
            caps = [budget/years]*years
            f, reserved, queue = m.safety(caps)
            tier = "regional" if years > 1 else "annual"
            best = m.solve(m.metrics["gain"], caps, f, tier=tier)
            summary = report(m, best, caps, f, label, network_n, candidate_n)
            summary.update(gap_mode=mode, objective_lower_bound=summary["gain"], objective_upper_bound=best.bound)
            if years == 1:
                summary.update(_v3_parity(v3, m, mode, budget))
            frontier.append(summary)
            sections.extend(section_rows(m, best.vector, label))
            flagged = candidates[candidates.safety_recheck]
            by_id = {r["segment_id"]: r for r in queue}
            x, _ = m.xz(best.vector)
            covered = {m.topology.ids[i]: spec["start_year"]+t for t, i in zip(*np.nonzero(x)) if m.topology.safe[i]}
            for r in flagged.itertuples():
                priority = by_id.get(r.segment_id, {})
                safety.append(dict(plan_id=label, segment_id=r.segment_id, source_record_id=r.source_record_id,
                                   queue="SafetyPreemptionQueue", clause="JTG/T 5310-2026 §6.3.1",
                                   priority_year=priority.get("year"), priority_method=priority.get("treatment_id"),
                                   priority_cap_yuan=priority.get("priority_cap_yuan"),
                                   priority_spend_yuan=priority.get("priority_spend_yuan"),
                                   covered_year=covered.get(r.segment_id), special_kind=r.special_kind,
                                   status="preempted" if priority else "ordinary" if r.segment_id in covered else
                                   "structure_review" if r.is_special else "pending"))
            print(label, "gain", round(summary["gain"], 3), "gap", best.gap, flush=True)
            if years > 1:
                kpis.extend(kpi_rows(m, best, grid, natural, label))
                other = off.solve(off.metrics["gain"], caps, f, tier="lane_off")
                sections.extend(section_rows(off, other.vector, label+"_lane_off"))
                for run, plan in ((m, best), (off, other)):
                    ablation.append(dict(plan_id=label, lane_coordination=run.coordinated, budget_yuan=budget,
                                         opportunities=len(m.edges), active_pairs=int(plan.vector[run.ny:].sum()),
                                         shared_tc_yuan=float(run.saving @ plan.vector[run.ny:]),
                                         **run.totals(plan.vector), mip_gap=plan.gap, seconds=plan.seconds,
                                         status=plan.status, lower_bound=run.metrics["gain"] @ plan.vector,
                                         upper_bound=plan.bound))
                if budget == spec["epsilon_budget_yuan"]:
                    epsilon_case = m, caps, f, best
                if budget == spec["robust_budget_yuan"]:
                    robust_case = m, caps, f
            cache = {}
            for name in BASELINES:
                b = m.baseline(name, caps, f, reserved)
                br = report(m, b, caps, f, label, network_n, candidate_n)
                sections.extend(section_rows(m, b.vector, label+"_"+name))
                baselines.append(dict(**br, strategy=name, dynamic_gain=summary["gain"],
                                      dynamic_spend=summary["spend"], gain_delta=summary["gain"]-br["gain"]))
                if years > 1:
                    kpis.extend(kpi_rows(m, b, grid, natural, label+"_"+name))
                bill = br["spend"]
                if bill not in cache:
                    cache[bill] = matched_plan(m, caps, f, b)
                p = cache[bill]
                totals = m.totals(p.vector)
                sections.extend(section_rows(m, p.vector, label+"_matched_"+name))
                matches.append(dict(plan_id=label, strategy=name, horizon=years, budget_yuan=budget,
                                    baseline_spend_yuan=bill, milp_spend_yuan=totals["spend"],
                                    difference_yuan=totals["spend"]-bill, baseline_gain=br["gain"],
                                    milp_gain=totals["gain"], gain_delta=totals["gain"]-br["gain"],
                                    mip_gap=p.gap, seconds=p.seconds, status=p.status,
                                    lower_bound=totals["gain"], upper_bound=p.bound))
            for run in ([m, off] if years > 1 else [m]):
                logs.extend(dict(plan_id=label, **item) for item in run.logs)
                run.logs.clear()
    print("epsilon frontier", flush=True)
    eps = epsilon_frontier(*epsilon_case, sections)
    logs.extend(dict(plan_id="epsilon", **item) for item in epsilon_case[0].logs)
    epsilon_case[0].logs.clear()
    print("robust and information value", flush=True)
    robust, scenarios, packages, voi = robust_analysis(*robust_case, sections)
    logs.extend(dict(plan_id="robust", **item) for item in robust_case[0].logs)
    for filename, rows in dict(dynamic_frontier=frontier, baseline_comparison=baselines, matched_spend_v4=matches,
                               lane_coordination_ablation=ablation, epsilon_pareto_v4=eps, jtg5110_kpi_2026_2030=kpis,
                               safety_preemption_queue=safety, robust_comparison=robust, evpi_evsi_packages=packages,
                               solver_runs=logs).items():
        pd.DataFrame(rows).to_csv(work/(filename+".csv"), index=False)
    pd.DataFrame(sections).to_parquet(work/"selected_sections_d2.parquet", index=False, compression="zstd")
    write_json(work/"robust_scenarios.json", scenarios)
    write_json(work/"evpi_evsi_summary.json", voi)
    return pd.DataFrame(logs)


def write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False)+"\n")


def materialize():
    from tempfile import TemporaryDirectory
    import scipy
    tic = perf_counter()
    cfg = load_config()
    doc, grid, options = read_network(cfg)
    with TemporaryDirectory(dir=D2.parent) as directory:
        work = Path(directory)
        logs = run_dynamic(cfg, grid, options, work)
        tiers = logs.groupby("tier").agg(solves=("tier", "size"), max_gap=("gap", "max"),
                                        max_seconds=("seconds", "max"), total_seconds=("seconds", "sum"),
                                        solver_seconds=("solver_seconds", "sum"),
                                        limited=("status", lambda x: int((x != "certified").sum())))
        if not np.isfinite(logs[["seconds", "lower_bound", "upper_bound", "gap"]]).all().all():
            raise ValueError("Missing finite solver certificate")
        if (logs.lower_bound > logs.upper_bound+1e-5).any():
            raise ValueError("Invalid solver bounds")
        source = Path(__file__).parent
        files = [*source.glob("*.py"), *(ROOT/"tests/decision_v4").glob("test_d4_*.py")]
        manifest = dict(version="decision_v4/D2", knowledge_kind="decision_analysis", advisory_only=True,
                        is_reference_cost_only=True, not_causal_lift=True, not_administrative_approval=True,
                        d1_provenance_sha256=sha256(OUT/"provenance.json"), d1_outputs_sha256=doc["outputs_sha256"],
                        d1_config_sha256=doc["config_sha256"], d1_validation="sealed prefix before appended d2 section",
                        config_sha256={str(p.relative_to(ROOT)): sha256(p) for p in CONFIG.glob("*.yaml")},
                        code_sha256=doc["code_sha256"] | {str(p.relative_to(ROOT)): sha256(p) for p in files},
                        inputs_sha256=doc["inputs_sha256"], settings=cfg["d2"], tiers=tiers.to_dict("index"),
                        performance="sum of PQI gain x area/100 at annual assessment, m2-year, demand endpoints only",
                        timing="one intervention per unit, age zero in treatment year; no automatic renewal",
                        safety="v3 safety reserve on residual network each year; common fixed x across comparators",
                        coordination="one shared component per adjacent occupied lane pair, minimum setup in start block x share",
                        money="yuan; annual caps on commitments; agency PVC net of discounted remaining service at horizon",
                        ruc="incremental roughness VOC plus one work-zone delay per start, negative represents savings",
                        carbon="kg CO2e, upper scenario used in epsilon constraints, low reported alongside",
                        kpi="length weighted per lane, cohort to date including connectors, unknown full-network PQI bounded [0,100]",
                        rank_rule="JTG/T 5310-2026 6.3.2 operationalization: D1 MRI with annual PQI condition update, best priority seed first",
                        baselines="current-year immediate optimization, corridor gain/cost, unit gain/cost with legal completion",
                        matched="exact spend with common caps and safety commitments; annual integer-bill interval DP removes only nonoptimal runs before HiGHS; five-year direct MILP",
                        scipy_version=scipy.__version__,
                        bounds="solver_runs.csv in maximization units, direct total gain for matched bills; safety bound reconstructed from v3 reserve gap",
                        seconds="seconds include model assembly and matched presolve; solver_seconds times scipy.milp or the v3 safety queue call",
                        solver="scipy.optimize.milp/HiGHS, primal and dual for maximized objective; risk epigraph in 10000 yuan",
                        outputs_sha256={p.name: sha256(p) for p in work.iterdir()}, runtime_s=perf_counter()-tic)
        write_json(work/"provenance.json", manifest)
        D2.mkdir(exist_ok=True)
        for name in [*manifest["outputs_sha256"], "provenance.json"]:
            (work/name).replace(D2/name)
    print(tiers.to_string(), flush=True)
    print("D2 runtime_s", manifest["runtime_s"])


if __name__ == "__main__":
    materialize()
