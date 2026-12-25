"""Research probabilities inform package value only. No inferred field enters observations."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import json
from math import exp, fsum, isfinite, isnan, log
from numbers import Real
from typing import NamedTuple

import duckdb
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix
from scipy.special import expit, ndtr
from scipy.stats import beta
from sklearn.linear_model import LogisticRegression

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.knowledge_v4_1 import load_config as load_v41
from pavement_knowledge.knowledge_v4_1.combinatorial_voi import PackagePlanner
from . import KNOWLEDGE_KIND, ROOT, load_config


@dataclass(frozen=True, slots=True)
class PssiPrior:
    probability: float
    beta_mean: float
    beta_interval: tuple[float, float]  # Conditional stratum posterior, before logistic mixing/clipping.
    hist_pssi_year: int | None
    knowledge_kind: str = field(default=KNOWLEDGE_KIND, init=False)
    l2_verified: bool = field(default=False, init=False)  # JTG 5421-2018 §4.3.1


class _Pqi(NamedTuple):
    segment_id: str
    route_id: str
    direction_code: str
    lane_code: str
    year: int
    pssi: float
    source_record_id: str


def _group(unit):
    return unit.route_id, unit.direction_code, unit.lane_code


def _features(previous, year):
    # Only a strictly earlier non-null value from the identical lane interval is available.
    return (1., (previous.pssi - 90.) / 10., year - previous.year - 1) if previous else (0., 0., 0.)


def _scores(y, p, bins):
    """Equal-width ECE, including p=1 in the final bin."""
    p = np.broadcast_to(p, y.shape)
    residual = p - y
    ece = np.abs(np.bincount(np.minimum((p * bins).astype(int), bins - 1), weights=residual)).sum() / y.size
    return dict(brier=float(np.mean(residual**2)), log_loss=float(-np.mean(np.log(np.where(y, p, 1-p)))),
                ece=float(ece))


class EmpiricalBayesPssiPrior:
    """Global Jeffreys posterior → route → direction/lane Beta-Binomial shrinkage.

    At each child, (α, β) = (s + κμ_parent, n − s + κ(1 − μ_parent)).
    Mix this mean with an L2 logistic estimate using w = exp(−decay × (lag − 1))
    × n_paired/(n_paired + κ). Without a previous observation use the group mean.
    PSSI ≥ 90 is 优 in JTG 5210-2018 Table 4.0.2 (L203–204). These three
    calibration endpoints never constitute a structural acceptance test.
    """

    def __init__(self, *, root=ROOT, config=None):
        benchmark = load_v41()["operational_benchmark"]
        self.db_path = root / benchmark["database"]
        self.h2 = root / benchmark["release"]
        self.statuses = set(benchmark["statuses"])
        self.cfg = (config or load_config())["empirical_bayes"]
        lo, hi = self.cfg["probability_bounds"]
        if not (0 < lo < hi < 1 and self.cfg["C"] > 0 and self.cfg["shrinkage_strength"] > 0
                and self.cfg["lag_decay"] >= 0 and 0 < self.cfg["credible_level"] < 1
                and self.cfg["ece_bins"] > 0):
            raise ValueError("Invalid empirical Bayes settings")
        self.models = {}

    def _read(self, *, holdout):
        # Isolate labels at the source. Never materialize 2025 in fit(), even for imputation.
        cutoff, params = "i.evaluation_year <= 2024", []
        if holdout:
            path = self.h2 / "assessments.jsonl"
            manifest = json.loads((self.h2 / "manifest.json").read_text(encoding="utf-8"))
            if sha256(path) != manifest["files"][path.name]:
                raise ValueError("H2 assessment hash mismatch")
            with path.open(encoding="utf-8") as stream:
                ids = {r["source_record_id"] for r in map(json.loads, stream) if r["status"] in self.statuses}
            if len(ids) != manifest["audit"]["operational"]:
                raise ValueError("Incomplete H2 source IDs")
            cutoff = "i.evaluation_year = 2025 AND i.source_record_id IN (SELECT unnest(?))"
            params = [sorted(ids)]
        with duckdb.connect(str(self.db_path), read_only=True) as db:
            rows = db.execute(f"""
                SELECT m.segment_id, i.route_id, i.direction_code, i.lane_code, i.evaluation_year, i.pssi,
                       i.source_record_id
                FROM inspections i JOIN segment_inspection_mapping m USING (inspection_id)
                WHERE m.match_method='exact_lane_interval' AND i.source_table_type='PQI'
                  AND i.pavement_type='asphalt' AND i.pssi IS NOT NULL AND {cutoff}
                ORDER BY i.evaluation_year, m.segment_id
            """, params).fetchall()
        return [_Pqi(*row) for row in rows]

    def fit(self):
        rows = self._read(holdout=False)
        self.train_rows = len(rows)
        self.train_years = tuple(sorted({r.year for r in rows}))
        self.history, self.paired = {}, Counter()
        X, groups = [], Counter()
        for r in rows:
            key = _group(r)
            previous = self.history.get((key, r.segment_id))
            if previous:
                if previous.year >= r.year:
                    raise ValueError("Ambiguous PSSI history")
                self.paired[key] += 1
            X.append(_features(previous, r.year))
            self.history[key, r.segment_id] = r
            groups.update(((), key[:1], key))
        k = self.cfg["shrinkage_strength"]
        for threshold in (80, 85, 90):
            y = np.array([r.pssi >= threshold for r in rows])
            hits = Counter(key for r, ok in zip(rows, y) if ok for key in ((), _group(r)[:1], _group(r)))
            posterior = {}
            for key in sorted(groups, key=len):
                if key:
                    parent = posterior[() if len(key) == 1 else key[:1]][0]
                    a, b = k * parent, k * (1 - parent)
                else:
                    a = b = .5
                a, b = a + hits[key], b + groups[key] - hits[key]
                interval = beta.interval(self.cfg["credible_level"], a, b)
                posterior[key] = a / (a + b), tuple(map(float, interval))
            # lbfgs defaults to L2 across the supported scikit-learn versions.
            model = LogisticRegression(C=self.cfg["C"], solver="lbfgs", max_iter=500).fit(X, y)
            self.models[threshold] = (posterior, model.coef_[0], model.intercept_[0], float(y.mean()))
        return self

    def predict(self, unit, threshold=85, *, method="empirical_bayes"):
        if threshold not in self.models:
            raise ValueError("Fit the prior first and choose a PSSI threshold of 80, 85 or 90")
        posterior, coef, intercept, rate = self.models[threshold]
        if method == "constant_global_rate":
            return PssiPrior(rate, *posterior[()], None)
        if method not in ("beta_only", "empirical_bayes"):
            raise ValueError(f"Unknown PSSI prior method: {method}")
        key = _group(unit)
        mean, interval = posterior.get(key, posterior.get(key[:1], posterior[()]))
        previous = self.history.get((key, unit.segment_id))
        p = mean
        if previous and method == "empirical_bayes":
            x = _features(previous, 2025)
            n = self.paired[key]
            w = exp(-self.cfg["lag_decay"] * x[2]) * n / (n + self.cfg["shrinkage_strength"])
            p += w * (expit(intercept + coef @ x) - mean)
        lo, hi = self.cfg["probability_bounds"]
        return PssiPrior(float(max(lo, min(hi, p))), mean, interval, previous.year if previous else None)

    def evaluate_2025(self):
        """Post-hoc check only. Return the same frozen priors after the check."""
        if not self.models:
            raise ValueError("Fit before evaluating 2025")
        held = self._read(holdout=True)
        bins = self.cfg["ece_bins"]
        results = {}
        for t, (posterior, _, _, rate) in self.models.items():
            y = np.array([r.pssi >= t for r in held])
            def score(method):
                return _scores(y, [self.predict(r, t, method=method).probability for r in held], bins)

            results[t] = dict(passes=int(y.sum()), global_rate=rate, global_beta_interval=posterior[()][1],
                              naive_p05=_scores(y, .5, bins), constant_global_rate=_scores(y, rate, bins),
                              beta_only=score("beta_only"), empirical_bayes=score("empirical_bayes"))
        return dict(knowledge_kind=KNOWLEDGE_KIND, train_rows=self.train_rows, train_years=self.train_years,
                    heldout_rows=len(held), heldout_scope="H2_operational_source_record_id",
                    ece_bins=bins, credible_level=self.cfg["credible_level"],
                    thresholds=results)


@dataclass(frozen=True, slots=True)
class RutPrior:
    probability: float
    mean_rd_lower_mm: float | None  # Point inverse except RDI=0, which is right-censored.
    right_censored: bool
    rho: float
    knowledge_kind: str = field(default=KNOWLEDGE_KIND, init=False)


def inverse_rdi(rdi, *, config=None):
    """JTG 5210-2018 §7.4.8. At zero return only the lower bound RD_b."""
    if isinstance(rdi, bool) or not isinstance(rdi, Real) or not 0 <= rdi <= 100:
        raise ValueError("RDI must lie in [0, 100]")
    spec = (config or load_config())["rut"]
    if rdi == 0:
        return spec["RD_b"]
    return (100 - rdi) / spec["a0"] if rdi >= 90 else spec["RD_a"] + (90 - rdi) / spec["a1"]


def physical_rut_pass_prior(rdi, rho=None, *, config=None):
    """P(RD_max ≤ limit). Log peak factor ~ N(log ρ, σ²) conditional on peak ≥ mean."""
    config = config or load_config()
    spec = config["rut"]
    rho = spec["default_rho"] if rho is None else rho
    sigma = spec["log_sigma"]
    if rho not in spec["rho_grid"] or not isfinite(sigma) or sigma <= 0:
        raise ValueError("Invalid rut scenario")
    if rdi is None or (isinstance(rdi, Real) and isnan(rdi)):
        return RutPrior(.5, None, False, rho)
    rd = inverse_rdi(rdi, config=config)
    limit = spec["limit_mm"]
    if rd == 0:
        p = 1.
    elif rd >= limit:
        p = 0.
    else:
        lower = ndtr(-log(rho) / sigma)
        p = (ndtr(log(limit / (rd * rho)) / sigma) - lower) / (1 - lower)
    return RutPrior(float(p), rd, rdi == 0, rho)


class EmpiricalPackagePlanner(PackagePlanner):
    """V4.1's exact shared-event utility with unit-specific p[u,f].

    Each prior vector gets an independent V4.1 bundle cache. Never reuse a
    dominated-bundle decision or a marginal gain computed under another prior.
    The same global MILP/greedy budget covers every cache and every route.
    """

    knowledge_kind = KNOWLEDGE_KIND

    def __init__(self, units, matrix, *, prior=None, config=None, rho=None,
                 optional_packages=False, uniform=False, pssi_method="empirical_bayes"):
        cfg, base = config or load_config(), load_v41()
        spec = cfg["voi"]
        self.rho = cfg["rut"]["default_rho"] if rho is None else rho
        if not uniform:
            prior = prior or EmpiricalBayesPssiPrior(config=cfg).fit()
        # Hold the four package definitions AND prices fixed between arms.
        core = base["test_packages"]["PKG_CORING"]
        core["fields"].extend(spec["coring_fields"])
        core["method_ref"] += "；龟裂另按 JTG 5421-2018 §A.2.7 双点取芯并核验基层"
        if optional_packages:
            base["test_packages"].update(spec["optional_packages"])
        super().__init__([], [], base)
        self.unit_priors, groups = {}, defaultdict(list)
        for u, decisions in zip(units, matrix, strict=True):
            if not u.candidate:
                continue
            sid = u.segment_id
            if sid in self.unit_priors:
                raise ValueError(f"Duplicate segment: {sid}")
            probs = {} if uniform else {
                "pssi": prior.predict(u, 80, method=pssi_method).probability,
                "structural_strength_adequate": prior.predict(
                    u, spec["strength_proxy_threshold"], method=pssi_method).probability,
                "rut_depth_mm": physical_rut_pass_prior(u.facts.get("rdi"), self.rho, config=cfg).probability,
            }
            self.unit_priors[sid] = probs
            groups[tuple(probs.items())].append((u, decisions))

        values = {}
        for key, pairs in groups.items():
            policy = self.policy | {"pass_probabilities": dict(key)}
            group = PackagePlanner(*zip(*pairs), base | {"voi": policy})
            self.units.update(group.units)
            for sid, profile in group.profiles.items():
                self.profiles[sid] = key, profile
                self.options[key, profile] = group.options[profile]
            values[key] = group.value
        self.value = lambda profile, fields: values[profile[0]](profile[1], fields)

    def _summarize(self, chosen, budget, method):
        row, orders = super()._summarize(chosen, budget, method)
        row["knowledge_kind"] = KNOWLEDGE_KIND
        for order in orders:
            order["knowledge_kind"] = KNOWLEDGE_KIND
        return row, orders

    def solve(self, budget):
        """Exact projection of V4.1: zeta[u,g] = sum_{S containing g} y[u,S].

        Aggregate only identical (route, bundle utilities) rows. Integer bundle
        counts with sum <= multiplicity lift to disjoint binary choices of units.
        Fixed cost xi[r,g] is paid once and only for a nonempty route/package.
        """
        if not isfinite(budget) or budget < 0:
            raise ValueError("Invalid budget")
        classes = defaultdict(list)
        for sid, unit in self.units.items():
            options = self.options[self.profiles[sid]]
            if options:
                classes[unit.route_id, tuple(options.items())].append(sid)
        if not classes:
            return self._summarize({}, budget, "milp")

        xi, groups, starts = {}, [], defaultdict(list)
        costs, prizes, bounds = [], [], []
        rows, cols, data, upper = [], [], [], []

        def variable(cost, prize=0., limit=1):
            costs.append(cost)
            prizes.append(-prize)
            bounds.append(limit)
            return len(costs) - 1

        def constrain(entries, cap):
            for index, coefficient in entries:
                rows.append(len(upper))
                cols.append(index)
                data.append(coefficient)
            upper.append(cap)

        for (route, options), members in classes.items():
            n = len(members)
            y = {s: variable(sum(self.price[g] for g in s), gain.objective, n) for s, gain in options}
            groups.append((sorted(members), y))
            constrain([(j, 1) for j in y.values()], n)
            for g in sorted({g for s in y for g in s}):
                key = route, g
                if key not in xi:
                    xi[key] = variable(self.mobile[g])
                zeta = [(j, 1) for s, j in y.items() if g in s]
                starts[key].extend(j for j, _ in zeta)
                constrain([*zeta, (xi[key], -n)], 0)
        for key, indices in starts.items():
            constrain([(xi[key], 1), *((j, -1) for j in indices)], 0)
        constrain(enumerate(costs), budget)
        A = coo_matrix((data, (rows, cols)), shape=(len(upper), len(costs))).tocsc()
        result = milp(prizes, integrality=1, bounds=Bounds(0, bounds),
                      constraints=LinearConstraint(A, -np.inf, upper), options={"mip_rel_gap": 0.})
        if not result.success:
            raise RuntimeError(result.message)
        chosen = {}
        for members, y in groups:
            offset = 0
            for bundle, j in y.items():
                count = round(result.x[j])
                for sid in members[offset:offset+count]:
                    chosen[sid] = bundle
                offset += count
        row, orders = self._summarize(chosen, budget, "milp")
        if (abs(row["objective"] + result.fun) > 1e-6 or
                abs(row["spent_yuan"] - np.dot(costs, np.rint(result.x))) > 1e-6):
            raise RuntimeError("Bundle lift disagrees with MILP")
        row["mip_gap"] = float(result.mip_gap or 0.)
        return row, orders


def _allocation(orders, units, spec):
    """Split each mobilisation equally among its tests. Strata can overlap."""
    counts = Counter((o["route_id"], o["package_id"]) for o in orders)
    starts = Counter()
    for o in orders:
        starts[o["route_id"], o["package_id"]] += o["mobilisation_cost_yuan"]
    costs = Counter()
    for o in orders:
        k = o["route_id"], o["package_id"]
        costs[o["segment_id"]] += o["unit_cost_yuan"] + starts[k] / counts[k]
    strata = {
        "alligator": lambda u: u.has_alligator_crack,
        "no_or_low_pssi": lambda u: u.hist_pssi_value is None or u.hist_pssi_value < spec["low_history_threshold"],
        "bridge_or_tunnel": lambda u: u.has_bridge_overlap or u.has_tunnel_overlap,
        "older": lambda u: u.opening_year is not None and 2025 - u.opening_year >= spec["older_service_years"],
    }
    total = fsum(costs.values())
    out = {}
    for name, matches in strata.items():
        ids = {sid for sid, unit in units.items() if matches(unit)}
        spend = fsum(costs[sid] for sid in ids)
        out[name] = dict(eligible=len(ids), tested=len(ids & costs.keys()), yuan=spend,
                         share=spend / total if total else 0.)
    return out


def run_exp_k2_plus(units, engine=None, *, budgets=None, config=None, prior=None):
    """Compare actual allocations on one common empirical utility scale.

    Native objectives use different probabilities and predicates. Revalue each
    baseline order under the primary V4.2 model before computing differences.
    The six-package scenario has its own frontier, never a base comparator.
    """
    from .mechanism_screening import MechanismScreening, legacy_facts

    cfg = config or load_config()
    engine = engine or MechanismScreening(cfg)
    candidates = [u for u in units if u.candidate]
    budgets = tuple(engine.base.config["voi_budgets_yuan"] if budgets is None else budgets)
    original = [[engine.base.screen(t, legacy_facts(u.facts))
                 for t in engine.base.treatments_for(u.pavement_type)] for u in candidates]
    current = [engine.screen_unit(u) for u in candidates]
    model = prior or EmpiricalBayesPssiPrior(config=cfg).fit()
    baseline = EmpiricalPackagePlanner(candidates, original, config=cfg, uniform=True)
    # Change PSSI probabilities alone. Keep current gates, field bundles, prices and physical rut prior.
    constant = EmpiricalPackagePlanner(candidates, current, config=cfg, prior=model, pssi_method="constant_global_rate")
    primary = EmpiricalPackagePlanner(candidates, current, config=cfg, prior=model)
    frontier, sensitivity, expanded, shifts, work = [], [], [], [], []

    def record(planner, method, solve, budget, table):
        row, orders = solve(budget)
        tags = dict(method=method, rho=None if planner is baseline else planner.rho,
                    package_count=len(planner.packages))
        row.update(tags)
        row["strata"] = _allocation(orders, planner.units, cfg["voi"])
        row["package_counts"] = dict(Counter(o["package_id"] for o in orders))
        # In surface-seal mode >30 mm calls for pre-treatment, not exclusion.
        # Report this sensitivity even when it does not change the hard-mass optimum.
        if planner is not baseline:
            row["expected_rut_above_30_on_laser"] = fsum(
                1 - planner.unit_priors[o["segment_id"]]["rut_depth_mm"]
                for o in orders if "rut_depth_mm" in o["fields"])
        if table is not expanded:
            chosen = defaultdict(set)
            for o in orders:
                chosen[o["segment_id"]].add(o["package_id"])
            common, _ = primary._summarize(chosen, budget, method)
            row["primary_objective"] = common["objective"]
            row["primary_expected_dual_unlocks"] = common["expected_dual_unlocks"]
        table.append(row)
        work.extend(o | tags for o in orders)
        return row

    name = "v4.2_empirical_bayes_physical"
    for budget in budgets:
        old = record(baseline, "v4.1_uniform_p05", baseline.solve, budget, frontier)
        pooled = record(constant, "constant_global_rate", constant.solve, budget, frontier)
        best = record(primary, name, primary.solve, budget, frontier)
        greedy = record(primary, "cost_aware_greedy", primary.cost_aware_greedy, budget, frontier)
        single = record(primary, "single_field_greedy", primary.greedy, budget, frontier)
        if best["objective"] + 1e-6 < max(r["primary_objective"] for r in (old, pooled, greedy, single)):
            raise RuntimeError("Feasible plan beats the empirical MILP")
        for key, new in best["strata"].items():
            ref = old["strata"][key]
            shifts.append(dict(budget_yuan=budget, stratum=key, delta_yuan=new["yuan"]-ref["yuan"],
                               delta_share_pp=100*(new["share"]-ref["share"]),
                               delta_tested=new["tested"]-ref["tested"], knowledge_kind=KNOWLEDGE_KIND))
    for rho in cfg["rut"]["rho_grid"]:
        if rho == primary.rho:
            sensitivity.extend(r for r in frontier if r["method"] == name)
        else:
            scenario = EmpiricalPackagePlanner(candidates, current, config=cfg, prior=model, rho=rho)
            for budget in budgets:
                record(scenario, name, scenario.solve, budget, sensitivity)
    optional = EmpiricalPackagePlanner(candidates, current, config=cfg, prior=model, optional_packages=True)
    for budget in budgets:
        record(optional, name, optional.solve, budget, expanded)
    return dict(knowledge_kind=KNOWLEDGE_KIND, candidates=len(candidates), frontier=frontier,
                metadata=dict(pssi_holdout_year=2025, strength_proxy_threshold=cfg["voi"]["strength_proxy_threshold"],
                              low_history_threshold=cfg["voi"]["low_history_threshold"],
                              older_service_years=cfg["voi"]["older_service_years"],
                              allocation="overlapping strata; equal shares of route-package mobilisations; "
                                         "segment ID order within identical utility classes"),
                rho_sensitivity=sensitivity, optional_packages=expanded, budget_shift=shifts, orders=work)
