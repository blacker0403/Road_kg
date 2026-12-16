"""Conditional annual trajectories for imported networks. No forecast is stored as a measurement."""
from dataclasses import dataclass

import numpy as np

from .quality_targets import GROUP, lengths, numeric, rate, target
from .regional_forecast import _fit_lock, _project_paths
from .workspace_manager import json_value


@dataclass
class Scenario:
    years: list
    components: dict
    weights: dict
    scores: np.ndarray
    length: np.ndarray
    groups: np.ndarray
    targets: dict
    support: dict
    multiplier: float
    pqi: np.ndarray

    def effect(self, idx, t, spec):
        """One application, recovery of a fraction of the gap to 100, no unpaid renewal."""
        years = np.arange(len(self.years)) - t
        retain = np.where(years < 0, 0., np.maximum(0., 1. - years / spec["life_years"][0]))
        gain = 0.
        for k, factor in spec["recovery"].items():
            weight = self.weights[k][idx]
            if weight and np.isfinite(self.components[k][idx, 0]):
                gain += weight * factor * (100 - self.components[k][idx, t+1])
        baseline = self.scores[idx, 1:]
        if self.multiplier != 1. and self.scores[idx, 0] == 0.:
            return np.zeros_like(retain)
        # Compute recovery once at intervention. Continued deterioration without
        # treatment must not artificially increase that intervention's benefit.
        recovery = np.minimum(100. - self.pqi[idx, 1:], gain * retain)
        return np.maximum(0., np.minimum(100. - baseline, recovery * self.multiplier))

    def assessments(self, adjusted):
        """Each target is checked separately. A group with no support has no reported rate."""
        for group, rule in self.targets.items():
            mask = self.groups == group
            size = self.length[mask]
            for t, year in enumerate(self.years):
                natural = self.scores[mask, t+1]
                final = adjusted[mask, t]
                reference = rule["standard_cutoff"]
                scenario = rate(final, size, rule["cutoff"])
                value, goal = scenario["percent"], rule["target_percent"]
                yield dict(**rule, year=year, **scenario,
                           baseline_percent=rate(natural, size, rule["cutoff"])["percent"],
                           standard_percent=rate(final, size, reference)["percent"] if reference else None,
                           gap_pp=max(0., goal-value) if goal is not None and value is not None else None)


def _pci_paths(manager, meta, df, horizon):
    origin = max(meta.years)
    with _fit_lock:
        _, paths, _, support = _project_paths(manager.projects_root, meta.project_id, meta.data_version, origin)
    pci = np.full((len(df), horizon+1), np.nan)
    pci[:, 0] = numeric(df, "pci_standard_t")
    if paths is not None:
        scenario = "medium" if support["traffic_scenarios"] else "baseline"
        selected = paths[paths.scenario.eq(scenario) & paths.horizon.le(horizon)]
        wide = selected.pivot(index="segment_id", columns="horizon", values="pci_stabilized_ipcw")
        pci[:, 1:] = wide.reindex(index=df.segment_id, columns=range(1, horizon+1)).to_numpy()
    supported = int(np.isfinite(pci[:, 1]).sum())
    static = horizon == 1 and not supported
    if static:
        pci[:, 1] = pci[:, 0]
    return pci, dict(**support, projected_units=supported, static_comparison=static)


def scenario(manager, meta, df, horizon, cfg, policy):
    """Anchor PQI in the reported score. Use weighted changes, never substitute a PCI level."""
    pci, support = _pci_paths(manager, meta, df, horizon)
    comp = dict(pci=pci)
    years = np.arange(horizon + 1) * (not support["static_comparison"])
    for k in ("rqi", "rdi", "sri"):
        comp[k] = np.clip(numeric(df, k+"_t")[:, None] - cfg["annual_loss"][k]*years, 0., 100.)
    grade = df.reindex(columns=["pavement_type", "highway_grade"])
    types = grade.itertuples(index=False, name=None)
    profiles = [cfg["pqi_weights"].get(p, {}).get(g, {}) for p, g in types]
    weights = {k: np.array([p.get(k, 0.) for p in profiles]) for k in comp}
    pqi = numeric(df, "pqi_t")
    delta = np.zeros_like(pci)
    for k, path in comp.items():
        delta += np.nan_to_num(path-path[:, :1]) * weights[k][:, None]
    scores = np.clip(pqi[:, None] + delta, 0., 100.)
    pavement = scores
    mult = 1.
    if policy.metric == "MQI":
        mult = .70
        mqi = numeric(df, "mqi_t")
        support["mqi_supplied"] = int(np.isfinite(mqi).sum())
        scores = np.clip(mqi[:, None] + mult*(scores-pqi[:, None]), 0., 100.)
        # Never improve a possible safety override by way of a pavement scenario.
        scores[mqi == 0., :] = 0.
        if not policy.mqi_same_unit:
            scores[:] = np.nan
    scores[:, 1:][~np.isfinite(pci[:, 1:])] = np.nan
    scores[weights["pci"] == 0., 1:] = np.nan
    support["score_units"] = int(np.isfinite(scores[:, 1]).sum())
    groups = grade.highway_grade.map(GROUP).fillna("技术等级待核").to_numpy()
    targets = {g: target(g, policy) for g in sorted(set(groups))}
    return Scenario(list(range(max(meta.years)+1, max(meta.years)+1+horizon)), comp, weights, scores,
                    lengths(df), groups, targets, json_value(support), mult, pavement)
