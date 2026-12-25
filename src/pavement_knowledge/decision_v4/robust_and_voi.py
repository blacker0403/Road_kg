"""Finite-scenario regret, upper-tail risk, and Bayesian preposterior investment value."""
from itertools import product
import json

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix, eye, hstack
from scipy.stats import spearmanr

from pavement_knowledge.knowledge_v4_2.empirical_voi import EmpiricalPackagePlanner
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view
from pavement_knowledge.knowledge_v4_2.mechanism_screening import MechanismScreening

from . import KEY, METHOD, OUT, ROOT, UNIT, load_catalog
from .dynamic_sectional_milp import curves, economics, performance, section_rows
from .upstream_v4_adapter import ANNUAL, PATHS


def scenario_set(cfg):
    prior = cfg["d2"]["scenario_prior"]
    axes = ("cqr", "traffic", "cost_basis", "recovery_ci", "life_case")
    rows = []
    for values in product(*(prior[k] for k in axes)):
        row = dict(zip(axes, values))
        probability = float(np.prod([prior[k][v] for k, v in row.items()]))
        rows.append(dict(scenario_id=f"S{len(rows)+1:02d}", **row, weight=probability))
    if not np.isclose(sum(r["weight"] for r in rows), 1) or min(r["weight"] for r in rows) <= 0:
        raise ValueError("Invalid joint prior")
    return rows


def scenario_values(model, scenarios):
    """Common decision domain under the high cost cap. Utility is avoided RUC minus agency PVC."""
    o, cfg, cat = model.o, model.cfg, load_catalog()
    annual = pd.read_parquet(ROOT/ANNUAL).set_index(UNIT).loc[o[UNIT]]
    mech = pd.read_parquet(OUT/"lcca_v4_options.parquet", filters=[
        ("model", "=", "mechanistic_multi_index_v3_3"), ("retention_mode", "=", "nonlinear"),
        ("scenario", "in", ["baseline", "high"])], columns=KEY+["scenario", "baseline_curves"])
    idx = pd.MultiIndex.from_frame(o[KEY])
    paths = {case: curves(g.set_index(KEY).loc[idx]) for case, g in mech.groupby("scenario")}
    specs = [cat["treatments"][key] for key in o[METHOD]]
    h = model.years
    weights = cfg["pqi_weights"]["asphalt"]["expressway"]
    benefits, payoffs = [], []
    for row in scenarios:
        # Shift each mechanistic path to the observed-scale annual CQR anchor, preserving its subsequent changes.
        base, rec = {}, {}
        side = int(row["recovery_ci"] == "hi")
        pci = np.array([s.get("recovery_ci", [s["recovery"]["pci"]]*2)[side] for s in specs])
        ratio = pci/np.array([s["recovery"]["pci"] for s in specs])
        for k in weights:
            if k == "pbi":
                continue
            name = "pci_standard" if k == "pci" else k
            suffix = "q50" if row["cqr"] == "q50" else "conformal_"+row["cqr"]
            anchor = annual[name+"_"+suffix].to_numpy()
            path = paths[row["traffic"]][k][:, :h+1].copy()
            path[:, 1:] = np.clip(anchor[:, None]+path[:, 1:]-path[:, [1]], 0, 100)
            base[k] = path
            rec[k] = np.array([s["recovery"][k] for s in specs])
        rec["pci"] = pci
        # Shared quality stress is a scenario assumption, never an empirical RQI interval.
        rec["rqi"] = np.clip(rec["rqi"]*(1+cfg["d2"]["rqi_recovery_elasticity"]*(ratio-1)), 0, 1)
        life = np.array([s["life_years"][int(row["life_case"] == "hi")] for s in specs])
        gain, rqi = performance(o, base, cat, h, rec, life)
        cost = o["var_cost_"+row["cost_basis"]+"_yuan"].to_numpy()
        pvc, setup, voc, delay = economics(o, base, rqi, life, cost, cfg, cat)
        payoffs.append(-model.project(pvc+voc, setup+delay, model.pv_saving))
        benefits.append(model.project(gain.sum(axis=2)*o.area_m2.to_numpy()*~model.topology.transition/100))
    return np.asarray(payoffs), np.asarray(benefits)


def cvar(losses, weights, alpha):
    """Exact finite upper-tail mean with fractional probability at the VaR atom."""
    losses, weights = np.asarray(losses, float), np.asarray(weights, float)
    if (not 0 <= alpha < 1 or weights.shape != losses.shape or not np.isfinite(losses).all()
            or (weights < 0).any() or not np.isclose(weights.sum(), 1)):
        raise ValueError("Invalid weighted losses")
    order = np.argsort(-losses)
    p = weights[order]
    mass = np.minimum(p, np.maximum(0, 1-alpha-(p.cumsum()-p)))
    return float(mass @ losses[order]/(1-alpha))


class RegretMILP:
    def __init__(self, model, caps, fixed, values, weights):
        self.model, self.caps, self.fixed = model, caps, fixed
        self.values, self.weights = np.asarray(values, float), np.asarray(weights, float)
        if (self.values.shape != (len(weights), model.n) or not np.isfinite(self.values).all()
                or not np.isclose(self.weights.sum(), 1) or (self.weights <= 0).any()):
            raise ValueError("Invalid scenarios or probabilities")
        self.optional = np.ones(model.n, bool)
        for ids in model.required(fixed):
            self.optional[ids] = False
        if model.nw:
            self.optional[:] = False
        self.oracle_plans = [self.maximize(v, "scenario_oracle", f"S{i+1:02d}") for i, v in enumerate(self.values)]
        self.oracle = np.array([v @ p.vector for v, p in zip(self.values, self.oracle_plans)])
        self.mean = self.weights @ self.values
        self.nominal = self.maximize(self.mean, "nominal")
        self.base = float(self.mean @ self.nominal.vector)
        self.evpi = float(self.weights @ self.oracle-self.base)
        if self.evpi < -1e-4:
            raise ValueError("Inconsistent perfect information bound")

    def maximize(self, objective, tier, case=""):
        # Dropping a complete nonpositive, uncommitted section preserves feasibility.
        blocked = np.flatnonzero(self.optional & (objective <= 0))
        plan = self.model.solve(objective, self.caps, self.fixed, blocked=blocked, tier=tier, gap=1e-9, case=case)
        if plan.status != "certified":
            raise RuntimeError(f"Uncertified information bound: {tier}, gap={plan.gap}")
        return plan

    def robust(self, alpha=None):
        n = len(self.weights)
        scale = 10000.
        rows = [csr_matrix(-self.values/scale), csr_matrix(-np.ones((n, 1)))]
        cost = np.ones(1)
        if alpha is not None:
            if not 0 <= alpha < 1:
                raise ValueError("Invalid CVaR confidence")
            rows.append(-eye(n))
            cost = np.r_[1., self.weights/(1-alpha)]
        extra = hstack(rows), -self.oracle/scale, cost
        block = np.flatnonzero(self.optional & (self.values.max(0) <= 0))
        plan = self.model.solve(np.zeros(self.model.n), self.caps, self.fixed, extra=extra, blocked=block,
                                tier="minimax" if alpha is None else "cvar", gap=1e-5, limit=40)
        if plan.status != "certified":
            raise RuntimeError(f"Uncertified robust optimum: {plan.gap}")
        return plan

    def sample_value(self, likelihood, package=""):
        """P(signal+ | omega). Reoptimize under both posteriors with the same constraints."""
        p = np.asarray(likelihood, float)
        if p.shape != self.weights.shape or not ((0 <= p) & (p <= 1)).all():
            raise ValueError("Invalid package likelihood")
        if np.ptp(p) < 1e-12:
            return 0.
        post = 0.
        for sign, chance in (("+", p), ("-", 1-p)):
            joint = self.weights*chance
            value = (joint/joint.sum()) @ self.values
            choice = self.maximize(value, "evsi_posterior", package+sign)
            post += joint.sum()*(value @ choice.vector)
        result = float(post-self.base)
        if not -1e-4 <= result <= self.evpi+1e-4:
            raise ValueError("EVSI outside [0, EVPI]")
        return max(0., result)


def inspection_value(problem, scenarios):
    """Compare complete inspection campaigns on the K4.2 candidate population."""
    cfg = problem.model.spec
    units = [u for u in load_holistic_view() if u.candidate]
    engine = MechanismScreening()
    decisions = [engine.screen_unit(u) for u in units]
    planner = EmpiricalPackagePlanner(units, decisions, optional_packages=True)
    records = []
    for pkg, spec in planner.packages.items():
        fields = planner.fields[pkg]
        routes, ids, information = set(), set(), 0.
        for u, group in zip(units, decisions):
            required = problem.model.cfg["mandatory_test_packages"]
            if not any(d.region != "NEG" and (fields.intersection(d.l2_missing)
                       or pkg in required.get(d.treatment_id, ())) for d in group):
                continue
            routes.add(u.route_id)
            ids.add(u.segment_id)
            information += planner.value(planner.profiles[u.segment_id], fields).objective
        cost = len(routes)*spec["mobilisation_cost_yuan"] + len(ids)*spec["unit_cost_yuan"]
        active = set(problem.model.by_unit) & ids
        signal = cfg["inspection_signals"].get(pkg)
        likelihood = np.full(len(scenarios), .5)
        if active and signal:
            axis, accuracy = signal["axis"], signal["accuracy"]
            likelihood = np.array([.5 if s[axis] == "q50" else accuracy if s[axis] == signal["favorable"]
                                   else 1-accuracy for s in scenarios])
        evsi = problem.sample_value(likelihood, pkg)
        records.append(dict(package_id=pkg, fields=json.dumps(sorted(fields)), eligible_sites=len(ids),
                            investable_sites=len(active), routes=len(routes), ds_voi=information, cost_yuan=cost,
                            evpi_yuan=problem.evpi, evsi_yuan=evsi, net_value_yuan=evsi-cost,
                            signal_probability=float(likelihood @ problem.weights),
                            signal_model=json.dumps(signal if active and signal else {"axis": "independent"}),
                            remaining_expected_regret_yuan=problem.evpi-evsi))
    d = pd.DataFrame(records).sort_values("package_id")
    k = cfg["voi_top_k"]
    for field in ("ds_voi", "evsi_yuan"):
        d[field+"_rank"] = d[field].rank(ascending=False, method="average")
    top = lambda col: set(d.nlargest(k, col).package_id)
    rho = spearmanr(d.ds_voi, d.evsi_yuan).statistic
    return d, dict(evpi_yuan=problem.evpi, expected_perfect_value_yuan=float(problem.weights @ problem.oracle),
                   nominal_expected_value_yuan=problem.base, spearman=float(rho) if np.isfinite(rho) else None,
                   top_k=k, overlap=len(top("ds_voi") & top("evsi_yuan")), tie_break="package_id ascending for top-k",
                   population=len(units), signal="one binary campaign signal, assumed likelihoods, no observed results",
                   cost="one mobilisation per eligible route plus each eligible site once",
                   ds_basis="K4.2 empirical expected delta U_hard plus dual-unlock bonus, same fields and sites",
                   net_positive_packages=int((d.net_value_yuan > 0).sum()))


def robust_analysis(model, caps, fixed, sections):
    scenarios = scenario_set(model.cfg)
    weights = np.array([s["weight"] for s in scenarios])
    payoffs, gains = scenario_values(model, scenarios)
    problem = RegretMILP(model, caps, fixed, payoffs, weights)
    alpha = model.spec["cvar_alpha"]
    plans = {"nominal_expected": problem.nominal, "minimax_regret": problem.robust(),
             "cvar_regret": problem.robust(alpha)}
    rows = []
    for name, p in plans.items():
        utility = payoffs @ p.vector
        regret = problem.oracle - utility
        mean = float(weights @ utility)
        por = 0. if name == "nominal_expected" else problem.base-mean
        if por < -1e-4 or regret.min() < -1e-4:
            raise ValueError("Regret reference inconsistent")
        objective = mean if name == "nominal_expected" else (
            regret.max() if name == "minimax_regret" else cvar(regret, weights, alpha))
        lo, hi = (mean, p.bound) if name == "nominal_expected" else (-10000*p.bound, objective)
        if lo > hi+1e-4 or not np.isclose(hi-lo, abs(objective)*p.gap, atol=1e-4, rtol=1e-5):
            raise ValueError("Risk epigraph inconsistent with realized regret")
        rows.append(dict(strategy=name, expected_net_yuan=mean, expected_gain_m2_year=weights @ (gains @ p.vector),
                         objective_lower_yuan=min(lo, hi), objective_upper_yuan=hi,
                         por_yuan=max(0., por), por_pct=100*max(0., por)/abs(problem.base) if problem.base else np.nan,
                         expected_regret_yuan=weights @ regret, worst_regret_yuan=regret.max(),
                         cvar_regret_yuan=cvar(regret, weights, alpha), alpha=alpha, mip_gap=p.gap, seconds=p.seconds,
                         status=p.status, spend_hi_yuan=model.metrics["spend"] @ p.vector))
        for s, r in zip(scenarios, regret):
            s[name+"_regret_yuan"] = float(r)
        sections.extend(section_rows(model, p.vector, name))
    for s, opt, p in zip(scenarios, problem.oracle, problem.oracle_plans):
        s.update(oracle_net_yuan=float(opt), oracle_upper_yuan=p.bound, oracle_gap=p.gap, oracle_seconds=p.seconds)
    table = pd.DataFrame(rows)
    table["worst_regret_reduction_yuan"] = table.worst_regret_yuan.iloc[0]-table.worst_regret_yuan
    info, summary = inspection_value(problem, scenarios)
    doc = dict(knowledge_kind="research_prior_or_scenario", axes=model.spec["scenario_prior"], scenarios=scenarios,
               sources=dict(cqr=ANNUAL, mechanistic=PATHS, paths="d1/lcca_v4_options.parquet",
                            parameters="configs/decision_v4/treatment_lcca_v4.yaml"),
               annual_caps_yuan=caps, alpha=alpha, scenario_weights="product prior, independent axes",
               criterion="maximize avoided roughness VOC minus work-zone delay and agency PVC in yuan",
               feasibility="same high-price annual caps and fixed safety units in all states including oracles",
               paths="P3.3 annual conformal lo/q50/hi + mechanistic change since year 1, clipped to 0..100",
               recovery="D1 PCI CI where available. RQI multiplier 1 + elasticity*(PCI case / central - 1), scenario only",
               rqi_recovery_elasticity=model.spec["rqi_recovery_elasticity"],
               life="D1 life interval endpoints. No renewal inside the investment plan.")
    return table, doc, info, summary
