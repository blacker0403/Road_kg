"""Route/mode covariate shift and nested donor-only transfer evaluation."""
from itertools import combinations

import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist, pdist
from scipy.stats import wasserstein_distance

from pavement_knowledge.prediction_v2.models_v2 import ALIGNED, MAIN, STAGES
from pavement_knowledge.prediction_v2.panel_v2 import add_priors
from . import CFG, META, PCI, require_history
from .panel_adapter import feature_columns, split_history
from .three_state_tail_model import ZeroInflatedThreeStateModel


def energy_distance(x, y):
    """Multivariate energy distance, using empirical V-statistics including the diagonals."""
    d = cdist(x, y).mean()-pdist(x).sum()/len(x)**2-pdist(y).sum()/len(y)**2
    return np.sqrt(max(0., 2*d))


class RouteModeOOD:
    def __init__(self, cfg=CFG):
        self.settings, self.seed = cfg["ood"], cfg["seed"]

    def matrix(self, rows):
        x = rows.reindex(columns=self.columns).to_numpy(float)
        missing = ~np.isfinite(x)
        z = (np.where(missing, self.center, x)-self.center)/self.scale
        return np.column_stack([z, missing.astype(float)])

    def distances(self, a, b):
        w = np.mean([wasserstein_distance(x, y) for x, y in zip(a.T, b.T)])
        cap = self.settings["max_energy_sample"]

        def sample(x):
            if len(x) <= cap:
                return x
            index = np.lexsort(x.T)
            return x[index[np.random.default_rng(self.seed).choice(len(x), cap, replace=False)]]

        return w, energy_distance(sample(a), sample(b))

    def fit(self, history, *, cutoff, excluded=()):
        require_history(history, cutoff, excluded=excluded)
        if history.empty:
            raise ValueError("No historical OOD reference")
        self.cutoff = cutoff
        self.columns = [k for k in self.settings["features"] if k in history and history[k].notna().any()]
        if not self.columns or self.columns != feature_columns(self.columns):
            raise ValueError("Expected baseline covariates")
        x = history[self.columns].to_numpy(float)
        self.center = np.nanmedian(x, axis=0)
        self.scale = np.nanstd(x, axis=0)
        self.scale[self.scale < 1e-8] = 1.
        self.reference = self.matrix(history)
        self.support = history.groupby(["route_id", "input_mode"]).size().to_dict()
        self.by_mode = {m: self.reference[idx] for m, idx in history.groupby("input_mode").indices.items()}
        distances = []
        for (_, mode, _), idx in history.groupby(["route_id", "input_mode", "as_of_year"]).indices.items():
            distances.append(self.distances(self.reference[idx], self.by_mode[mode]))
        self.thresholds = np.maximum(np.quantile(distances, .95, axis=0), 1e-8) * [
            self.settings["wasserstein_q95_multiplier"], self.settings["energy_q95_multiplier"]]
        return self

    def predict(self, rows):
        if rows.as_of_year.lt(self.cutoff).any():
            raise ValueError("OOD reference from the future")
        x = self.matrix(rows)
        result = []
        for (route, mode, _), idx in rows.groupby(["route_id", "input_mode", "as_of_year"]).indices.items():
            w, e = self.distances(x[idx], self.by_mode.get(mode, self.reference))
            n = self.support.get((route, mode), 0)
            ratio = max(w/self.thresholds[0], e/self.thresholds[1])
            if n == 0:
                warning = "HIGH_UNSEEN_ROUTE_MODE"
            elif n < self.settings["min_route_mode_support"]:
                warning = "LOW_SUPPORT"
            elif ratio > 1:
                warning = "COVARIATE_SHIFT"
            else:
                warning = "NORMAL"
            result.append(pd.DataFrame(dict(ood_distance=w, wasserstein_distance=w, energy_distance=e,
                                            ood_shift_ratio=ratio, route_mode_hist_support=n,
                                            ood_warning_level=warning,
                                            ood_widen_factor=1. if warning == "NORMAL"
                                            else self.settings["widen_factor"]), index=rows.index[idx]))
        return pd.concat(result).loc[rows.index]


def donor_priors(history, rows, cases, *, cutoff, excluded=()):
    """Rebuild *both* sides of K2c/d. Never pass foreign labels to the donor routine."""
    require_history(history, cutoff, excluded=excluded)
    dates = ["after_eval_year", "evidence_year", "max_child_after_eval_year"]
    if cases is None:
        cases = pd.DataFrame(columns=["route_id", "fit_blocks", "case_id", "structure", "pci", "delta", *dates])
    cases = cases[~cases.route_id.isin(excluded) & cases[dates].le(cutoff).all(axis=1)]
    donors = history.rename_axis(None).assign(panel_row_id=np.arange(len(history)))
    if "structure_category" not in donors:
        donors = donors.assign(structure_category="unknown")
    if "target_delta_pci_standard" not in donors:
        donors = donors.assign(target_delta_pci_standard=donors.target_pci_standard_t1-donors.pci_standard_t)
    query = rows if "structure_category" in rows else rows.assign(structure_category="unknown")
    # The legacy routine uses route-prefixed identifiers for an integrity check.
    if not all(b.startswith(r+"_KM") for r, b in zip(query.route_id, query.spatial_block_id)):
        query = query.assign(spatial_block_id=query.route_id+"_KM"+query.spatial_block_id.astype(str))
    enriched = add_priors(query, donors, cases)
    return rows.drop(columns=rows.columns.intersection(enriched.columns)).join(enriched)


def _experts(history, query, cases, year, excluded, cfg):
    fit, prob, _ = split_history(history, year, excluded=excluded)
    training = pd.concat([fit, prob]).sort_index()
    if fit.empty:
        return None
    test = query[feature_columns(query)]
    query_frame = pd.concat([training, test], ignore_index=True)
    frame = donor_priors(training, query_frame, cases, cutoff=year, excluded=excluded)
    training = frame.iloc[:len(training)]
    test = frame.iloc[len(training):].set_axis(test.index)
    fit, prob, _ = split_history(training, year, excluded=excluded)
    out = test[["route_id", "input_mode", "spatial_block_id", "as_of_year", "pci_standard_t"]].copy()
    for key in ("pci_standard_delta_prev_1y", "pci_standard_spatial_residual_t", "has_same_year_t_maint",
                "pci_standard_lateral_difference_t", "pci_standard_rolling_std_le_t"):
        out[key] = test[key] if key in test else np.nan
    for name, stage in [("k1", ALIGNED), ("k2", MAIN)]:
        model = ZeroInflatedThreeStateModel(STAGES[stage], cfg).fit(fit, prob, [PCI], cutoff=year, excluded=excluded)
        pred = model.predict(test)
        for field in ("median_forecast", "mean_forecast", "p_degrade", "p_recover"):
            out[name+"_"+field] = pred[PCI+"_"+field]
    ref = prob if len(prob) else fit
    ood = RouteModeOOD(cfg).fit(ref, cutoff=year, excluded=excluded).predict(test)
    return out.join(ood).assign(trained_through=int(training.after_eval_year.max()), **META)


def donor_folds(history, query, cases, *, cutoff, cfg=CFG):
    """One fit per unordered pair suffices for both directions of inner route holdout."""
    require_history(history, cutoff)
    if not query.as_of_year.eq(cutoff).all():
        raise ValueError("LORO needs one origin")
    routes = sorted(query.route_id.unique())
    all_routes = sorted(set(routes) | set(history.route_id))
    origins = sorted(y for y in history.as_of_year.unique() if y > history.as_of_year.min())
    for year in origins[-cfg["loro"]["donor_origins"]:]:
        for excluded in combinations(all_routes, 2):
            if not set(excluded).intersection(routes):
                continue
            held = history[history.route_id.isin(excluded) & history.as_of_year.eq(year)]
            if held.empty:
                continue
            pred = _experts(history, held, cases, year, excluded, cfg)
            if pred is None:
                continue
            for outer in excluded:
                donor = pred[pred.route_id.ne(outer)]
                if outer in routes and len(donor):
                    yield outer, donor.assign(after_eval_year=year+1,
                                              target_pci_standard_t1=held.loc[donor.index, "target_pci_standard_t1"])


def _gate_cells(frame):
    """Separate ceiling dynamics from recovery, conditioning on prior movement and local contrast."""
    base = frame.pci_standard_t
    direction = np.sign((frame.k1_median_forecast+frame.k2_median_forecast)/2-base)
    previous = np.sign(frame.pci_standard_delta_prev_1y.fillna(0))
    neighbor = np.sign(frame.pci_standard_spatial_residual_t.fillna(0))
    return pd.MultiIndex.from_arrays([base.eq(100), direction, previous, neighbor])


class DonorCVGate:
    """Convex stacking on past inner-LORO errors followed by explicit OOD shrinkage."""
    def __init__(self, cfg=CFG):
        self.settings = cfg["loro"]

    def fit(self, oof, *, cutoff, held_route):
        self.weights, self.audit = {}, []
        self.cutoff, self.held_route = cutoff, held_route
        if oof.empty:
            return self
        require_history(oof, cutoff, excluded=[held_route])
        if not oof.trained_through.le(oof.as_of_year).all() or oof.index.has_duplicates:
            raise ValueError("Donor predictions are repeated or not prequential")
        lattice = np.array([(a, b) for a in range(11) for b in range(11-a)])/10
        for cell, idx in oof.groupby(_gate_cells(oof), sort=True).indices.items():
            d = oof.iloc[idx]
            base = d.pci_standard_t.to_numpy()
            delta = d[["k1_median_forecast", "k2_median_forecast"]].to_numpy()-base[:, None]
            y = d.target_pci_standard_t1.to_numpy()-base
            # Average route-specific mean absolute errors; a large road cannot set the gate by itself.
            weight = 1/d.groupby("route_id").route_id.transform("size").to_numpy()
            loss = np.average(abs(delta @ lattice.T-y[:, None]), weights=weight, axis=0)
            pos = np.argmin(loss)
            n = d.spatial_block_id.nunique()
            strength = n/(n+self.settings["prior_strength"])
            self.weights[cell] = strength*lattice[pos]
            self.audit.append(dict(held_route=held_route, cell=str(cell), rows=len(d), blocks=n,
                                   donor_routes="|".join(sorted(d.route_id.unique())), latest=int(d.after_eval_year.max()),
                                   persistence_mae=loss[0], blended_mae=loss[pos],
                                   k1_weight=self.weights[cell][0], k2_weight=self.weights[cell][1]))
        return self

    def predict(self, experts):
        if not experts.route_id.eq(self.held_route).all() or experts.as_of_year.lt(self.cutoff).any():
            raise ValueError("Gate used on the wrong route or origin")
        coeff = np.array([self.weights.get(cell, (0., 0.)) for cell in _gate_cells(experts)])
        shift = experts.ood_shift_ratio.to_numpy()
        coeff /= 1+self.settings["shift_penalty"]*shift[:, None]**2
        base = experts.pci_standard_t.to_numpy()
        delta = experts[["k1_median_forecast", "k2_median_forecast"]].to_numpy()-base[:, None]
        return experts.assign(prediction=base+(coeff*delta).sum(axis=1), weight_persistence=1-coeff.sum(axis=1),
                              weight_k1=coeff[:, 0], weight_k2=coeff[:, 1], **META)


def run_loro(history, query, cases=None, *, cutoff, cfg=CFG):
    """Return label-free outer forecasts, donor predictions and cellwise training diagnostics."""
    query = query[feature_columns(query)]
    oof = {}
    for route, frame in donor_folds(history, query, cases, cutoff=cutoff, cfg=cfg):
        oof.setdefault(route, []).append(frame)
    predictions, inner, audit = [], [], []
    for route, target in query.groupby("route_id"):
        donors = pd.concat(oof[route]) if route in oof else pd.DataFrame()
        if len(donors):
            inner.append(donors.assign(held_route=route, panel_row_id=donors.index))
        experts = _experts(history, target, cases, cutoff, (route,), cfg)
        if experts is None:
            predictions.append(target[["route_id", "input_mode", "as_of_year", "pci_standard_t"]].assign(
                prediction=target.pci_standard_t, weight_persistence=1., weight_k1=0., weight_k2=0.,
                gate_status="no_training_donors", **META))
            continue
        gate = DonorCVGate(cfg).fit(donors, cutoff=cutoff, held_route=route)
        status = "donor_cv" if len(donors) else "no_inner_donors"
        predictions.append(gate.predict(experts).assign(gate_status=status))
        audit.extend(gate.audit)
    return (pd.concat(predictions).loc[query.index], pd.concat(inner, ignore_index=True) if inner else pd.DataFrame(),
            pd.DataFrame(audit))
