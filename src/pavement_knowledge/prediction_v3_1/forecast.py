"""One causal forecasting path shared by the external validation and local panel."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import CFG, META, PCI, SUBINDICES, require_history
from .clustered_nex_cqr import ClusteredNexCQR, forward_scores
from .copula_joint_pqi import COPULAS, CopulaPQI
from .ood_route_gate import RouteModeOOD
from .panel_adapter import PanelForecastAdapter, feature_columns, split_history
from .three_state_tail_model import ZeroInflatedThreeStateModel


@dataclass
class ForecastBundle:
    model: ZeroInflatedThreeStateModel
    copula: CopulaPQI
    cqr: ClusteredNexCQR
    ood: RouteModeOOD
    temporal_only: bool = False

    def predict(self, query, *, compare=False, ensembles=None):
        point, marginal = self.model.predict_marginals(query)
        primary = self.model.cfg["copula"]["primary"]
        pqis = {}
        for family in COPULAS if compare else [primary]:
            if ensembles is None:
                pqis[family] = self.copula.synthesize(query, marginal, family)
            else:
                pqis[family], ensembles[family] = self.copula.synthesize(query, marginal, family, return_draws=True)
        point = point.join(pqis[primary])
        shift = self.ood.predict(query)
        bounds = self.cqr.predict(query, point, widen=shift.ood_widen_factor, compare=compare)
        result = point.join(bounds).join(shift).assign(
            engineering_role=np.where(query.input_mode.eq("full_5") & shift.ood_warning_level.ne("HIGH_UNSEEN_ROUTE_MODE"),
                                      "full_5_decision_grade", "coarse_screening_and_inspection_trigger"),
            model="ThreeState-K1-POT", trained_through=self.model.cutoff, target_year=query.as_of_year+1,
            calibration="temporal_only_nex_cqr" if self.temporal_only else "clustered_kernel_nex_cqr",
            alpha_split="boundary_asymmetric", gamma=self.cqr.settings["gamma"])
        return result, pqis


def fit_forecaster(history, *, cutoff, cfg=CFG):
    """Forecast each held year with a model fitted before its labels, including the prob fold."""
    require_history(history, cutoff)
    # A tiny external network can have no disjoint spatial folds. Preserve
    # strictly out-of-year calibration, and disclose the missing spatial split.
    temporal_only = not {"fit", "interval"}.issubset(history.partition.unique())
    if temporal_only and history.attrs.get("auto_partition", False):
        history = history.assign(partition="fit")
    else:
        temporal_only = False
    scores, probabilities, audit, branches, rolling = [], [], [], [], []
    origins = sorted({*history.as_of_year.unique(), cutoff})
    for year in origins[1:]:
        fit, prob, interval = split_history(history, year)
        if fit.empty:
            continue
        model = ZeroInflatedThreeStateModel(cfg=cfg).fit(fit, prob, cutoff=year)
        for partition, frame in [("fit", fit), ("prob", prob), ("interval", interval)]:
            audit.append(dict(as_of_year=year, partition=partition, n=len(frame), blocks=frame.spatial_block_id.nunique(),
                              latest_outcome=frame.after_eval_year.max()))
        branches.extend(dict(as_of_year=year, indicator=i, **record) for i, record in model.diagnostics.items())
        if probabilities:
            model.fit_reliability(pd.concat(probabilities))
        if len(prob):
            _, margins = model.predict_marginals(prob, calibration=True)
        else:
            margins = {}
        copula = CopulaPQI(cfg).fit(prob, margins, cutoff=year)
        held = fit if temporal_only else pd.concat([prob, interval])
        if year == cutoff:
            if not scores:
                raise ValueError("Need a previous forward interval fold for CQR")
            ood = RouteModeOOD(cfg).fit(held, cutoff=cutoff)
            cqr = ClusteredNexCQR(cfg).fit(pd.concat(scores), cutoff=cutoff)
            bundle = ForecastBundle(model, copula, cqr, ood, temporal_only)
            return bundle, pd.DataFrame(audit), pd.DataFrame(branches), pd.DataFrame(rolling)
        current = history[history.as_of_year.eq(year)]
        past = current.assign(partition="interval") if temporal_only else current[current.partition.ne("fit")]
        if past.empty:
            continue
        query = past[feature_columns(past)]
        point, margins = model.predict_marginals(query)
        point = point.join(copula.synthesize(query, margins))
        use = past.partition.eq("interval")
        bounds = None
        if scores and use.any():
            cal = ClusteredNexCQR(cfg).fit(pd.concat(scores), cutoff=year)
            ood = RouteModeOOD(cfg).fit(held, cutoff=year)
            shift = ood.predict(query[use])
            bounds = cal.predict(query[use], point[use], widen=shift.ood_widen_factor)
            y = past.loc[use, "target_pci_standard_t1"]
            a, b = bounds.pci_standard_conformal_lo, bounds.pci_standard_conformal_hi
            for mode, g in past[use].groupby("input_mode"):
                idx = g.index
                rolling.append(dict(as_of_year=year, mode=mode, n=len(idx), alpha=cal.alpha[PCI],
                    coverage=((a <= y) & (y <= b)).loc[idx].mean(), width=(b-a).loc[idx].mean(),
                    winkler=((b-a)+10*np.maximum(0, np.maximum(a-y, y-b))).loc[idx].mean()))
        if use.any():
            population = current[["as_of_year", "route_id", "input_mode"]]
            scores.append(forward_scores(past[use], point[use], model, population=population, issued=bounds,
                                         temporal_only=temporal_only))
        prob_mask = ~use & past.target_pci_standard_t1.notna()
        if prob_mask.any():
            cols = ["input_mode", "partition", "panel_row_id", "spatial_block_id", "route_id", "as_of_year",
                    "after_eval_year", "tau_crit", "target_pci_standard_t1"]
            fields = [c for c in point if c.startswith(PCI+"_prob_") and c.endswith(("_prior", "_platt", "_raw"))]
            probabilities.append(past.loc[prob_mask, cols].join(point.loc[prob_mask, fields]).assign(trained_through=year))
    raise ValueError("Missing historical training fold")


def synthetic_validation(cfg=CFG, *, frozen=None):
    """An unrelated network with new identifiers, different grades, cement and missing indices."""
    rng = np.random.default_rng(cfg["seed"])
    adapter = PanelForecastAdapter(cfg)
    records = []
    start = 2011
    for j, (grade, surface) in enumerate([("expressway", "asphalt"), ("class_1", "cement"),
                                          ("class_2", "asphalt"), ("local", "asphalt")]):
        n = 96
        base = np.clip(rng.normal([92-3*j, 92, 91, 98, 90], [5, 2, 2, 1, 3], (n, len(SUBINDICES))), 0, 100)
        for t in range(start, start+5):
            after = (base+rng.normal(-.25, 1.2, base.shape)).clip(0, 100)
            unchanged = rng.random(n) < .35
            after[unchanged, 0] = base[unchanged, 0]
            for k in range(n):
                row = dict(route_id=f"demo-{j}", segment_id=f"unit-{j}-{k}", start_stake_m=k*500,
                           as_of_year=t, after_eval_year=t+1, highway_grade=grade, pavement_type=surface)
                for c, i in enumerate(SUBINDICES):
                    if (j == 1 and i == "rdi") or (j == 2 and c > 1) or (k % 11 == 0 and c > 0):
                        continue
                    row[i+"_t"], row[f"target_{i}_t1"] = base[k, c], after[k, c]
                records.append(row)
            base = after
    cutoff = start+4
    raw = pd.DataFrame(records)
    dev = adapter.adapt(raw, cutoff=cutoff)
    test = adapter.adapt(raw, origin=cutoff)
    bundle, *_ = fit_forecaster(dev, cutoff=cutoff, cfg=cfg)
    forecast, _ = bundle.predict(test)
    fallback = test.input_mode.eq("pci_fallback")
    if (not forecast.pci_standard_conformal_lo.notna().all()
            or forecast.pqi_mean_forecast[fallback].notna().any()
            or not forecast.pqi_mean_forecast[~fallback].notna().all()
            or not forecast.knowledge_kind.eq("model_prediction").all()):
        raise ValueError("External panel contract failed")
    alternative = PanelForecastAdapter(cfg, scenario=True).adapt(raw, origin=cutoff)
    one = dev[dev.route_id.eq(dev.route_id.iloc[0])]
    single = test[test.route_id.eq(one.route_id.iloc[0])]
    solo, *_ = fit_forecaster(one, cutoff=cutoff, cfg=cfg)
    solo_prediction, _ = solo.predict(single)
    if not solo_prediction.pci_standard_median_forecast.notna().all():
        raise ValueError("Single-route forecast unavailable")
    transfer = None
    if frozen is not None:
        # Advance the simulated snapshot to the model's origin. No synthetic
        # row contributes to the local model, calibration or OOD reference.
        new = test.assign(as_of_year=frozen.model.cutoff)
        out, _ = frozen.predict(new)
        if (not out.route_mode_hist_support.eq(0).all()
                or not out.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").all()
                or not out.pci_standard_conformal_lo.notna().all()
                or not out.pqi_mean_forecast.notna().equals(~fallback)):
            raise ValueError("Unseen network transfer contract failed")
        transfer = dict(origin=frozen.model.cutoff, synthetic_training_rows=0, units=len(out),
                        unseen_route_modes=int(out.route_mode_hist_support.eq(0).sum()),
                        pqi_forecasts=int(out.pqi_mean_forecast.notna().sum()))
    return dict(synthetic=True, independent_engineering_validation=False, cutoff=cutoff, seed=cfg["seed"],
                routes=test.route_id.nunique(), rows=len(test), training_rows=len(dev), single_route_rows=len(single),
                known_thresholds=test.groupby("highway_grade").tau_crit.first().to_dict(),
                modes=test.groupby("input_mode").size().to_dict(), scenario_profile_rows=int(
                    (alternative.pqi_t-test.pqi_t).abs().gt(1e-8).sum()),
                pci_forecasts=int(forecast.pci_standard_forecast.notna().sum()),
                pqi_forecasts=int(forecast.pqi_mean_forecast.notna().sum()), frozen_transfer=transfer, **META)
