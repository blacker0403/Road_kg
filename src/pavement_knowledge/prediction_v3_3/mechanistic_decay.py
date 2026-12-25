"""Joint natural-loss regression, conditional on the measured origin.

For active indicator j, D_j = max(X_j,t - X_j,t+1, 0). Estimate its mean with
a log-link quasi-Poisson score (losses are continuous, not event counts):

    log μ_ij = a_j + b_age T_i + b_esal log(1+E_i) + z_i'γ_j + u_route(i),j
    b_age, b_esal ≥ 0,  sum_r u_rj = 0,  penalty = λ/2 Σ u_rj².

Each year advances age and annual ESAL. Baseline distress/structure remain
fixed absent new measurements. Expected losses accumulate from the observed
origin, truncated at the physical floor. Missing intervention history cannot
establish absence of treatment. These are censoring sensitivity scenarios.
"""
from dataclasses import dataclass

import duckdb
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.linear_model import LogisticRegression, PoissonRegressor
from sklearn.model_selection import GroupKFold

from pavement_knowledge.core.forecast_primitives import SETTINGS, V1
from pavement_knowledge.core.panel_builder import CONTEXT_SQL, INSPECTION_MATCHES_SQL, select_annual_inspections
from pavement_knowledge.prediction_v3_1 import CFG as V31, INDICES, PCI, SUBINDICES, require_history
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import METHODS, _weights, risk_roster
from . import CFG, META, ROOT
from .feature_enrichment import enrich_features, load_operational, load_panel

MODEL = "mechanistic_multi_index_v3_3"
ACTIVE = (PCI, "rqi", "rdi", "sri")
PROFILE = V31["pqi_profiles"]["expressway"]["asphalt"]
GROWTH = V31["markov"]["growth"]
PRIMARY = "stabilized_ipcw"
# Penalties are on the sum loss scale. λ=100 corresponds to a 0.1 log-rate SD.
ROUTE_PENALTY = 100.
SENSITIVITY = (1., 10., 100., 1000., 10000.)
KEYS = ["segment_id", "route_id", "as_of_year"]
EXPOSURES = ["service_age_years", "esal_annual_mid", "surface_thickness_cm"]
DISTRESS = ["has_alligator_crack", "has_non_patch_distress"]
FACTORS = {"structure_category": "subgrade", "base_category": "semi_rigid_base"}


def _check_origins(frame):
    if (frame[KEYS].isna().any().any() or frame.duplicated(KEYS).any()
            or not frame.evaluation_year.eq(frame.as_of_year).fillna(False).all()
            or not frame.pavement_type.eq("asphalt").all() or not frame.highway_grade.eq("expressway").all()):
        raise ValueError("Expected unique expressway asphalt origins")
    if any(frame[key].gt(frame.as_of_year).any() for key in ("traffic_year", "esal_traffic_year")):
        raise ValueError("Future traffic in decay inputs")
    if (frame[EXPOSURES] < 0).any().any():
        raise ValueError("Negative physical exposure")


def _measurements(rows):
    values = rows[EXPOSURES].astype(float).copy()
    values.loc[rows.has_thickness_conflict.eq(True).fillna(False), "surface_thickness_cm"] = np.nan
    return values


def _design(rows, medians, columns=None):
    z = _measurements(rows)
    features = z.isna().add_suffix("_missing").astype(float)
    z = z.fillna(medians)
    features["surface_thickness_cm"] = z.surface_thickness_cm-medians.surface_thickness_cm
    for name in DISTRESS:
        features[name] = rows[name].fillna(0.).astype(float)
        features[name+"_missing"] = rows[name].isna().astype(float)
    for key, reference in FACTORS.items():
        levels = rows[key].fillna("unknown")
        dummy = pd.get_dummies(levels, prefix=key, dtype=float)
        features = features.join(dummy.drop(columns=[key+"_"+reference], errors="ignore"))
    features = features.join(pd.get_dummies(rows.route_id, prefix="route", dtype=float))
    if columns is None:
        features = features.loc[:, features.nunique().gt(1)]
    else:
        features = features.reindex(columns=columns, fill_value=0.)
    exposure = np.column_stack(((z.service_age_years-medians.service_age_years)/10,
                                np.log1p(z.esal_annual_mid)-np.log1p(medians.esal_annual_mid)))
    return exposure, features, z.esal_annual_mid.to_numpy()


def _unmatched_features(starts):
    """Reconstruct the same origin evidence when no annual pair exists.

    A null ESAL induced by joining against complete pairs would itself reveal
    future loss to follow-up. Use original annual inspections and P1 rules.
    """
    years = starts.as_of_year
    with duckdb.connect(str(ROOT / V1["database_path"]), read_only=True) as db:
        matches = db.execute(INSPECTION_MATCHES_SQL, [int(years.min()), int(years.max())]).df()
        annual, winners = select_annual_inspections(matches, SETTINGS["min_coverage"])
        keys = ["route_id", "segment_id", "source_record_id", "evaluation_year"]
        bases = starts.assign(evaluation_year=years)[keys].merge(annual, on=keys, validate="1:1")
        if len(bases) != len(starts):
            raise ValueError("Missing source for an unmatched origin")
        db.register("prediction_bases", bases)
        db.register("prediction_inspection_winners", winners)
        context = db.execute(CONTEXT_SQL).df()
    origins = bases[keys+["lane_code", "direction_code"]].merge(
        context, on=["segment_id", "evaluation_year"], validate="1:1")
    return enrich_features(origins.assign(as_of_year=origins.evaluation_year))


def _risk_set(history, cutoff):
    """Retain even unmatched starts in the censoring denominator as in v3.1."""
    roster = risk_roster(history, cutoff)
    extras = ["esal_annual_mid", "surface_thickness_cm", "has_thickness_conflict", *DISTRESS,
              *FACTORS, *[f"target_{i}_t1" for i in ACTIVE if i != PCI]]
    data = roster.merge(history[KEYS+["source_record_id", *extras]], how="left",
                        on=KEYS+["source_record_id"], validate="1:1", indicator=True)
    if data._merge.eq("both").sum() != len(history):
        raise ValueError("Inconsistent origin sources in censoring roster")
    missing = data._merge.eq("left_only")
    if missing.any():
        starts = data.loc[missing]
        recovery = _unmatched_features(starts).set_index(KEYS).loc[pd.MultiIndex.from_frame(starts[KEYS])]
        for col in [*EXPOSURES, "has_thickness_conflict", *DISTRESS, *FACTORS]:
            data.loc[missing, col] = recovery[col].to_numpy()
    return data[data.partition.ne("prob")].reset_index(drop=True)


def _nuisance(x, y, live, blocks, *, fit_outcome):
    """Spatially cross-fitted retention and conditional loss in the at-risk cohort."""
    prop, mu = np.empty(len(x)), np.zeros(len(x))
    folds = min(V31["markov"]["spatial_folds"], len(np.unique(blocks)))
    for train, held in GroupKFold(folds).split(x, groups=blocks):
        obs = train[live[train]]
        if len(obs) == len(train) or not len(obs):
            prop[held] = (len(obs)+.5)/(len(train)+1)
        else:
            estimator = LogisticRegression(max_iter=1000).fit(x[train], live[train])
            prop[held] = estimator.predict_proba(x[held])[:, 1]
        if not len(obs):
            raise ValueError("No observed losses outside a nuisance fold")
        # The nuisance regression also models a nonnegative conditional mean.
        # An additive linear fit can badly extrapolate in sparse structure cells.
        if fit_outcome and y[obs].sum() > 0:
            outcome = PoissonRegressor(alpha=.001, solver="newton-cholesky", max_iter=150, tol=1e-7)
            mu[held] = outcome.fit(x[obs], y[obs]).predict(x[held]).clip(max=100)
    return prop.clip(V31["markov"]["propensity_floor"], 1.), mu


def _training(data, exposure, features, methods):
    """Aggregate sufficient statistics by equal design rows for all five fits."""
    design = np.column_stack([exposure, np.ones(len(data)), features])
    unique, codes = np.unique(design, axis=0, return_inverse=True)
    codes = codes.ravel()
    strata = pd.get_dummies(data[["direction_code", "lane_code", "input_mode", "as_of_year"]].astype(str))
    nuisance = np.column_stack([exposure, features, strata, (100-data.pci_standard_t)/10])
    batches, diagnostics = {key: [] for key in methods}, []
    for i in ACTIVE:
        start = data[i+"_t"].to_numpy(float)
        eligible = np.isfinite(start)
        origin = start[eligible]
        target = data.loc[eligible, f"target_{i}_t1"].to_numpy(float)
        retained = data.retained.to_numpy()[eligible] & np.isfinite(target)
        loss = np.where(retained, np.maximum(origin-target, 0.), 0.)
        x = np.column_stack((nuisance[eligible], (100-origin)/10, origin == 100))
        p, mu = _nuisance(x, loss, retained, data.spatial_block_id.to_numpy()[eligible],
                          fit_outcome="doubly_robust" in methods)
        for method, weights in _weights(p, retained, np.ones(len(loss), bool)):
            if method not in batches:
                continue
            # AIPW response remains signed. Clipping it would change the estimating equation.
            dr = method == "doubly_robust"
            mass = np.ones(len(loss)) if dr else weights
            response = mu+weights*(loss-mu) if dr else weights*loss
            batches[method].append([np.bincount(codes[eligible], weights=w, minlength=len(unique))
                                    for w in (mass, response)])
            diagnostics.append(dict(method=method, indicator=i, at_risk=len(loss), retained=int(retained.sum()),
                                    propensity_min=float(p.min()), max_weight=float(weights.max()),
                                    effective_n=float(weights.sum()**2/(weights @ weights)),
                                    signed_negative_n=int((response < 0).sum())))
    return unique, batches, pd.DataFrame(diagnostics)


def _solve(design, stats, columns, penalty):
    """Shared exposure slopes with four indicator-specific, centered route effects."""
    if not np.isfinite(penalty) or penalty <= 0:
        raise ValueError("Expected positive route precision")
    mass, response = np.asarray(stats).transpose(1, 2, 0)
    route = np.array([False, *[name.startswith("route_") for name in columns]])
    x, z = design[:, :2], design[:, 2:].copy()
    # Project the random effects onto the zero-sum subspace without dropping a route.
    if route.any():
        z[:, route] -= 1/route.sum()
    precision = np.where(route, penalty, 1.)
    precision[0] = 0.  # unpenalized indicator intercepts
    initial = np.zeros((z.shape[1], len(ACTIVE)))
    initial[0] = np.log(np.maximum(response.sum(0)/mass.sum(0), 1e-6))
    # Diagonal Fisher scaling keeps rare crack flags and dense intercepts comparable.
    info = mass*np.exp(initial[0])
    scale = np.sqrt(np.maximum(1., np.r_[(x*x).T @ info.sum(1),
                                         ((z*z).T @ info + precision[:, None]).ravel()]))

    def objective(scaled):
        theta = scaled/scale
        coef = theta[2:].reshape(initial.shape)
        eta = (x @ theta[:2])[:, None] + z @ coef
        fitted = mass*np.exp(eta)
        residual = fitted-response
        ridge = precision[:, None]*coef
        value = (fitted-response*eta).sum() + .5*(coef*ridge).sum()
        return value, np.r_[x.T @ residual.sum(1), (z.T @ residual+ridge).ravel()]/scale

    result = minimize(objective, scale*np.r_[0., 0., initial.ravel()], method="L-BFGS-B", jac=True,
                      bounds=[(0., None)]*2+[(None, None)]*initial.size,
                      options={"ftol": 1e-13, "maxiter": 1000, "maxls": 50})
    if not result.success:
        raise RuntimeError(result.message)
    theta = result.x/scale
    coef = theta[2:].reshape(initial.shape)
    if route.any():
        coef[route] -= coef[route].mean(0)
    return theta[0]/10, theta[1], pd.DataFrame(coef, index=["intercept", *columns], columns=ACTIVE)


@dataclass
class MechanisticModel:
    cutoff: int
    medians: pd.Series
    estimates: dict
    diagnostics: pd.DataFrame
    sensitivity: pd.DataFrame
    route_penalty: float

    def coefficients(self, method=PRIMARY):
        age, load, table = self.estimates[method]
        return dict(beta_age=float(age), beta_esal=float(load), beta_age_positive=bool(age > 0),
                    beta_esal_positive=bool(load > 0), route_precision=self.route_penalty,
                    centered_at=self.medians.to_dict(), references=FACTORS, effects=table.to_dict())

    def predict(self, query, horizon=5, growth=0., *, method=PRIMARY):
        """Conditional means for horizons 1..H, using E_t (1+g)^(h−1)."""
        _check_origins(query)
        if (query.as_of_year.nunique() != 1 or query.as_of_year.min() < self.cutoff
                or not isinstance(horizon, (int, np.integer)) or not 1 <= horizon <= 5
                or not np.isfinite(growth) or growth < 0):
            raise ValueError("Invalid origin, growth or horizon")
        age, load, table = self.estimates[method]
        exposure, features, esal = _design(query, self.medians, table.index[1:])
        fixed = table.iloc[0].to_numpy() + features.to_numpy() @ table.iloc[1:].to_numpy()
        fixed += (age*10*exposure[:, 0])[:, None]
        base = query[[i+"_t" for i in ACTIVE]].to_numpy(float, copy=True)
        full = query.input_mode.eq("full_5").to_numpy()
        base[~full, 1:] = np.nan
        pbi = query.pbi_t.where(full).to_numpy(float)
        result, cumulative = [], np.zeros_like(base)
        keys = query[["panel_row_id", *KEYS, "input_mode"]].reset_index(drop=True)
        for h in range(1, horizon+1):
            shift = age*(h-1) + load*(np.log1p(esal*(1+growth)**(h-1))-np.log1p(self.medians.esal_annual_mid))
            cumulative += np.exp(fixed+shift[:, None])
            frame = keys.assign(horizon=h, target_year=keys.as_of_year+h, trained_through=self.cutoff,
                                traffic_growth=growth, method=method, model=MODEL, **META)
            frame[list(ACTIVE)] = np.maximum(0., base-cumulative)
            frame["pbi"] = pbi
            frame["pqi"] = sum(PROFILE[i]*frame[i] for i in SUBINDICES)
            result.append(frame)
        return pd.concat(result, ignore_index=True)


def fit_mechanistic(history, *, cutoff, route_penalty=ROUTE_PENALTY, methods=METHODS, sensitivity=()):
    """Use only complete historical years, retaining the censored starts in the risk set."""
    require_history(history, cutoff)
    _check_origins(history)
    if not set(methods) <= set(METHODS) or PRIMARY not in methods:
        raise ValueError("Expected known censoring estimators including stabilized_ipcw")
    data = _risk_set(history, cutoff)
    medians = _measurements(data).median()
    exposure, features, _ = _design(data, medians)
    design, batches, diagnostics = _training(data, exposure, features, methods)
    estimates = {m: _solve(design, batch, features.columns, route_penalty) for m, batch in batches.items()}
    alternative = []
    for strength in sensitivity:
        age, load, table = (estimates[PRIMARY] if strength == route_penalty else
                            _solve(design, batches[PRIMARY], features.columns, strength))
        effects = table.loc[table.index.str.startswith("route_")]
        alternative.append(dict(route_precision=strength, beta_age=age, beta_esal=load,
                                beta_age_positive=age > 0, beta_esal_positive=load > 0,
                                route_rms=np.sqrt(np.mean(effects.to_numpy()**2))))
    return MechanisticModel(cutoff, medians, estimates, diagnostics, pd.DataFrame(alternative), route_penalty)


def forecast_envelope(model, query, horizon=5):
    """Pointwise estimator sensitivity, including PQI synthesized within each estimator."""
    output = []
    if set(model.estimates) != set(METHODS):
        raise ValueError("An IPCW envelope requires all five estimators")
    for scenario, growth in GROWTH.items():
        paths = {m: model.predict(query, horizon, growth, method=m) for m in METHODS}
        frame = paths[PRIMARY].drop(columns=["method", *INDICES]).assign(scenario=scenario)
        for indicator in INDICES:
            estimates = np.column_stack([paths[m][indicator] for m in METHODS])
            frame[[f"{indicator}_{m}" for m in METHODS]] = estimates
            frame[indicator+"_min"] = estimates.min(axis=1)
            frame[indicator+"_max"] = estimates.max(axis=1)
        output.append(frame)
    return pd.concat(output, ignore_index=True)


def _summaries(envelope, query):
    """Check every indicator, estimator, unit and horizon before any aggregation."""
    keys = ["panel_row_id", "horizon"]
    paths = {s: frame.set_index(keys).sort_index() for s, frame in envelope.groupby("scenario")}
    baseline = paths["baseline"]
    if any(not d.index.equals(baseline.index) for d in paths.values()):
        raise ValueError("Unpaired traffic scenarios")
    units = query.set_index("panel_row_id").sort_index()
    summary, groups = [], []
    for i in INDICES:
        cols = [f"{i}_{m}" for m in METHODS]
        valid = np.ones(len(units), bool) if i == PCI else units.input_mode.eq("full_5").to_numpy()
        matrices = {}
        for scenario, frame in paths.items():
            values = frame[cols].to_numpy().reshape(len(units), -1, len(cols))
            if not np.isfinite(values[valid]).all() or not np.isnan(values[~valid]).all():
                raise ValueError("Indicator availability changed")
            matrices[scenario] = values[valid]
            start = units.loc[valid, i+"_t"].to_numpy(float)
            before = np.broadcast_to(start[:, None, None], (len(start), 1, len(cols)))
            rises = np.diff(np.concatenate([before, values[valid]], axis=1), axis=1) > 0
            for h, x in enumerate(values[valid].transpose(1, 0, 2), start=1):
                summary.append(dict(scenario=scenario, indicator=i, horizon=h, n=len(x),
                                    target_year=int(units.as_of_year.iloc[0])+h, rises=int(rises[:, h-1].sum()),
                                    mean_band_min=x.min(axis=1).mean(), mean_band_max=x.max(axis=1).mean(),
                                    **dict(zip(METHODS, x.mean(axis=0), strict=True))))
        if (not np.array_equal(matrices["baseline"], matrices["low"])
                or (matrices["high"] > matrices["medium"]).any()
                or (matrices["medium"] > matrices["baseline"]).any()):
            raise ArithmeticError("Invalid ESAL response ordering")
        terminal = units.loc[valid, ["route_id", *FACTORS]].copy()
        for key, cube in matrices.items():
            terminal[key] = cube[:, -1, METHODS.index(PRIMARY)]
        terminal["baseline_minus_high"] = terminal.baseline-terminal.high
        for dimension in ["route_id", *FACTORS]:
            for level, part in terminal.groupby(dimension, dropna=False):
                groups.append(dict(indicator=i, dimension=dimension, level=level, n=len(part),
                                   **part[[*GROWTH, "baseline_minus_high"]].mean().to_dict()))
    scores = pd.DataFrame(summary)
    if scores.rises.sum():
        raise ArithmeticError("Untreated expected score increased")
    return scores, pd.DataFrame(groups)


def run_mechanistic():
    """The 2025 snapshot is forecast with the through-2024 model, as in P1."""
    panel = load_panel()
    histories = []
    for cutoff in range(2021, CFG["locked_origin"]+1):
        model = fit_mechanistic(panel[panel.after_eval_year.le(cutoff)], cutoff=cutoff,
                                methods=METHODS if cutoff == CFG["locked_origin"] else (PRIMARY,),
                                sensitivity=SENSITIVITY)
        histories.append(model.sensitivity.assign(trained_through=cutoff))
    query = load_operational()
    envelope = forecast_envelope(model, query)
    scores, groups = _summaries(envelope, query)
    details = dict(model=MODEL, trained_through=model.cutoff, operational_origin=CFG["operational_origin"],
                   primary=PRIMARY, by_method={m: model.coefficients(m) for m in METHODS},
                   target="Annual positive part of observed score loss, joint quasi-Poisson log link",
                   slopes="Shared per year and per log1p(annual ESAL), centered at training medians",
                   shrinkage="Sum loss, zero-sum Gaussian route offsets, unit L2 on other contrasts",
                   pbi="constant measured origin", pqi_weights=PROFILE,
                   pqi_source="JTG 5210-2018 Table 7.4.3, expressway asphalt SRI option",
                   natural_source="JTG 5421-2018 C.2.4(2), PDF p.42",
                   scenarios=GROWTH, exposure="ESAL_t * (1+growth)^(h-1), research_prior_or_scenario",
                   band="Within-unit minimum and maximum over censoring estimators, not a confidence interval",
                   retention="Non-prob blocks, unmatched follow-up, dated maintenance and patch patterns censored",
                   nuisance="5 route-km group folds, logistic retention (floor 0.02), log-link loss regression (L2 0.001)",
                   interpretation="Annual cutoff only. Unrecorded interventions and confounded route/base effects remain.",
                   **META)
    return envelope, scores, groups, pd.concat(histories), model.diagnostics, details


if __name__ == "__main__":
    from pavement_knowledge.prediction_v3_1.integrity import write_json

    folder = ROOT / "results/research/prediction_v3_3/p2"
    folder.mkdir(parents=True, exist_ok=True)
    outputs = [folder / ("mechanistic_"+file) for file in
               ("envelope.parquet", "summary.csv", "2030.csv", "shrinkage.csv", "ipcw.csv", "coefficients.json")]
    if any(path.exists() for path in outputs):
        raise FileExistsError("Existing P2 mechanistic experiment")
    paths, *tables, coefficients = run_mechanistic()
    paths.to_parquet(outputs[0], index=False, compression="zstd")
    for table, path in zip(tables, outputs[1:-1], strict=True):
        table.to_csv(path, index=False)
    write_json(outputs[-1], coefficients)
