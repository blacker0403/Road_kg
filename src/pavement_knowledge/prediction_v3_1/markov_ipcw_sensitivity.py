"""A one-step censoring sensitivity analysis for the v2 non-homogeneous PCI chain."""
import numpy as np
import pandas as pd
from scipy.optimize import brentq, minimize
from scipy.special import expit, logit, softmax
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold

from pavement_knowledge.core.forecast_primitives import (
    cutoff_maintenance_flag, encode_states, StateSpaceSpec, PCI as V2_SPACE, SETTINGS, V1,
)
from . import CFG, META, ROOT, SUBINDICES, require_history
from .panel_adapter import PanelForecastAdapter

METHODS = ("naive_unweighted", "stabilized_ipcw", "trimmed_ipcw_p95", "trimmed_ipcw_p99", "doubly_robust")


def risk_roster(history, cutoff, cfg=CFG, *, censor_patches=True):
    """Include annual origins with no matched next inspection in the denominator."""
    require_history(history, cutoff)
    source = pd.read_parquet(ROOT/V1["trajectories_path"], filters=[("evaluation_year", "<", cutoff)])
    source = source.rename(columns={"evaluation_year": "as_of_year", **{i: i+"_t" for i in SUBINDICES}})
    roster = PanelForecastAdapter(cfg).adapt(source)
    flag = cutoff_maintenance_flag(history, ROOT/V1["database_path"], cutoff)
    cols = ["route_id", "segment_id", "as_of_year"]
    data = history[cols+["target_pci_standard_t1", "service_age_years", "heavy_vehicle_veh_per_day"]]
    patch = pd.Series(False, index=history.index)
    if censor_patches:
        from pavement_knowledge.prediction_v3_2.evidence import _measurements, patch_flags

        measurements = _measurements(cutoff).set_index(["segment_id", "evaluation_year"])
        pairs = history[["segment_id", "as_of_year", "after_eval_year"]]
        for suffix, year in (("_t", "as_of_year"), ("_t1", "after_eval_year")):
            pairs = pairs.join(measurements.add_suffix(suffix), on=["segment_id", year], validate="m:1")
        patch = patch_flags(pairs).suspected_routine_patch
    data = data.assign(retained=~(flag | patch), suspected_routine_patch=patch, maintenance_flag=flag)
    result = roster.merge(data, how="left", on=cols, validate="1:1")
    if result.retained.notna().sum() != len(history):
        raise ValueError("The transition panel and fixed origin roster do not align")
    result["retained"] = result.retained.eq(True)
    for col in ("suspected_routine_patch", "maintenance_flag"):
        result[col] = result[col].eq(True)
    result["after_eval_year"] = result.as_of_year+1
    result.loc[~result.retained, "target_pci_standard_t1"] = np.nan
    return result


def _nuisance(x, retained, destination, blocks, fit, n_states, cfg):
    """Group cross-fit retention and outcome regression. Prob blocks only receive predictions."""
    p = np.empty(len(x))
    mu = np.zeros((len(x), n_states))
    idx = np.flatnonzero(fit)
    k = min(cfg["spatial_folds"], len(np.unique(blocks[idx])))
    folds = []
    if k >= 2:
        folds.extend((idx[a], idx[b]) for a, b in GroupKFold(k).split(idx, groups=blocks[idx]))
    else:
        folds.append((idx, idx))
    if not fit.all():
        folds.append((idx, np.flatnonzero(~fit)))
    for train, test in folds:
        live = train[retained[train]]
        if len(live) == 0 or len(live) == len(train):
            p[test] = (len(live)+.5)/(len(train)+1)
        else:
            prop = LogisticRegression(max_iter=1000).fit(x[train], retained[train])
            p[test] = prop.predict_proba(x[test])[:, 1]
        if len(np.unique(destination[live])) <= 1:
            counts = np.bincount(destination[live], minlength=n_states)
            mu[test] = (counts+.5)/(counts.sum()+n_states*.5)
        else:
            outcome = LogisticRegression(max_iter=1000).fit(x[live], destination[live])
            mu[np.ix_(test, outcome.classes_)] = outcome.predict_proba(x[test])
    return p.clip(cfg["propensity_floor"], 1.), mu


def _exposures(rows, medians, offset=0, growth=0.):
    x = rows.reindex(columns=["service_age_years", "heavy_vehicle_veh_per_day"]).to_numpy(float)
    age, traffic = np.where(np.isfinite(x), x, medians).T
    return np.column_stack(((age+offset)/10, np.log1p(traffic*(1+growth)**offset)))


def _weights(p, retained, fit):
    raw = retained*retained[fit].mean()/p
    yield METHODS[0], retained.astype(float)
    yield METHODS[1], raw
    for method, pct in zip(METHODS[2:4], (.95, .99)):
        yield method, np.minimum(raw, np.quantile(raw[fit & retained], pct))
    yield METHODS[-1], retained/p


def bounded_logit(design, response, weights, initial):
    """Penalized Bernoulli likelihood, including fractional EM responses."""
    def loss(beta):
        z = design @ beta
        return (weights @ (np.logaddexp(0., z) - response*z) + .5*(beta @ beta),
                design.T @ (weights*(expit(z)-response)) + beta)

    result = minimize(loss, initial, jac=True, method="L-BFGS-B",
                      bounds=[(None, None)]*(len(initial)-2) + [(0., None)]*2,
                      options={"maxiter": 500, "ftol": 1e-11})
    if not result.success:
        raise RuntimeError(result.message)
    return result.x


def natural_transition(matrix):
    """Fold apparent improvements into staying. Order rows by first-order stochastic dominance."""
    transition = np.triu(matrix)
    idx = np.arange(matrix.shape[-1])
    transition[..., idx, idx] += np.tril(matrix, -1).sum(axis=-1)
    cdf = np.minimum.accumulate(transition.cumsum(axis=-1), axis=-2).clip(0., 1.)
    cdf[..., -1] = 1.
    return np.diff(cdf, prepend=0., axis=-1)


def forecast_envelope(roster, operational, *, cutoff, cfg=CFG, natural=True):
    """Propagate alternative estimates of the same transition law, with common exposures."""
    require_history(roster, cutoff)
    if operational.as_of_year.nunique() != 1 or operational.as_of_year.min() < cutoff:
        raise ValueError("Expected a single prospective origin")
    origin = int(operational.as_of_year.min())
    # Split any state containing an external grade's warning threshold.
    anchor = cfg["critical_thresholds"].get("expressway", cfg["critical_thresholds"]["default"])
    bounds = sorted({*V2_SPACE.lower_bounds, *operational.tau_crit, anchor}, reverse=True)
    spec = StateSpaceSpec("pci_standard", tuple(f"S{j}" for j in range(len(bounds)+1)), tuple(bounds))
    n = spec.n_states
    k = bounds.index(anchor)+1
    a = encode_states(roster.pci_standard_t, spec)
    b = encode_states(roster.target_pci_standard_t1, spec)
    fit = roster.partition.ne("prob").to_numpy()
    retained = roster.retained.to_numpy(bool)
    live = fit & retained
    if not live.any() or np.any(b[retained] < 0):
        raise ValueError("Need observed uncensored transitions")
    cat = ["route_id", "direction_code", "lane_code", "input_mode", "highway_grade", "as_of_year"]
    features = pd.get_dummies(roster.reindex(columns=cat).astype(str), dtype=float).to_numpy()
    x = np.column_stack((features, (roster.pci_standard_t-anchor)/10, np.eye(n)[a]))
    settings = cfg["markov"]
    p, mu = _nuisance(x, retained, b, roster.spatial_block_id.to_numpy(), fit, n, settings)
    target = np.eye(n)[np.maximum(b, 0)]
    prior = np.subtract.outer(np.arange(n), np.arange(n))
    prior = SETTINGS["smoothing_count"]*softmax(-abs(prior)-.5*(prior > 0), axis=1)
    y = roster.target_pci_standard_t1.to_numpy(float)
    means = np.array([y[live & (b == j)].mean() if (live & (b == j)).any()
                      else spec.edges[j:j+2].mean() for j in range(n)])
    medians = roster.reindex(columns=["service_age_years", "heavy_vehicle_veh_per_day"])[live].median().fillna(0).to_numpy()
    exposure = _exposures(roster, medians)
    centers = np.array([exposure[live & (a == j)].mean(axis=0) if (live & (a == j)).any()
                        else exposure[live].mean(axis=0) for j in range(n)])
    routes = pd.get_dummies(roster.route_id, dtype=float)
    route_effect = {}
    design = np.column_stack((np.eye(n)[a], exposure-centers[a]))
    slopes = np.zeros(2)
    if natural:
        design = np.column_stack((np.eye(n)[a], routes, exposure-centers[a]))
        beta = bounded_logit(design[live], (b[live] >= k).astype(float), np.ones(live.sum()),
                             np.zeros(design.shape[1]))
        slopes = beta[-2:]
        route_effect = dict(zip(routes.columns, beta[n:-2], strict=True))
    elif len(np.unique(b[live] >= k)) > 1:
        # Original v2.1 estimator for the isolated unconstrained comparison.
        slopes = LogisticRegression(max_iter=500).fit(design[live], b[live] >= k).coef_[0, -2:]
    route_shift = operational.route_id.map(route_effect).fillna(0.).to_numpy()
    network = operational[["route_id", "segment_id", "input_mode", "as_of_year", "tau_crit"]].reset_index(drop=True)
    start_state = encode_states(operational.pci_standard_t, spec)
    starting = np.eye(n)[start_state]
    start_pci = operational.pci_standard_t.to_numpy()
    boundary = np.searchsorted(-np.asarray(bounds), -operational.tau_crit.to_numpy())
    event = np.arange(n)[None, :] > boundary[:, None]
    lengths = operational.segment_length_m.to_numpy()/1000 if "segment_length_m" in operational else None
    summaries, scenarios = [], {}
    for method, weights in _weights(p, retained, fit):
        dr = method == "doubly_robust"
        mass = mu + weights[:, None]*(target-mu) if dr else weights[:, None]*target
        counts = np.eye(n)[a[fit]].T @ mass[fit]
        negative = float(-np.minimum(counts, 0).sum())
        counts = np.maximum(counts, 0)+prior
        matrix = counts/counts.sum(axis=1, keepdims=True)
        head, tail = matrix[:, :k], matrix[:, k:]
        baseline = logit(tail.sum(axis=1))-centers @ slopes
        head, tail = head/head.sum(axis=1, keepdims=True), tail/tail.sum(axis=1, keepdims=True)
        cal = ~fit if (~fit & retained).any() else fit
        cal_w = np.ones(cal.sum()) if dr else weights[cal]
        cal_rate = (mass[cal, k:].sum()+.5)/(cal_w.sum()+1)
        logits = baseline[a[cal]]+exposure[cal] @ slopes + roster.route_id[cal].map(route_effect).fillna(0.).to_numpy()
        intercept = brentq(lambda z: np.average(expit(logits+z), weights=cal_w)
                           - np.clip(cal_rate, 1e-6, 1-1e-6), -100, 100)
        w = weights[live]
        for scenario, growth in settings["growth"].items():
            prob = starting
            previous = start_pci
            for h in range(1, settings["horizons"]+1):
                shift = _exposures(operational, medians, h-1, growth) @ slopes + route_shift
                risk = expit(baseline + intercept + shift[:, None])
                if natural:
                    trans = np.concatenate(((1-risk[..., None])*head, risk[..., None]*tail), axis=2)
                    prob = np.einsum("ni,nij->nj", prob, natural_transition(trans))
                else:
                    prob = np.column_stack(((prob*(1-risk)) @ head, (prob*risk) @ tail))
                if not np.allclose(prob.sum(axis=1), 1., atol=1e-10, rtol=0) or (prob < 0).any():
                    raise ValueError("Invalid Markov state probabilities")
                mean, warning = prob @ means, (prob*event).sum(axis=1)
                if natural:
                    # A unit remaining in its initial band retains its actual starting PCI.
                    mean += prob[np.arange(len(prob)), start_state]*(start_pci-means[start_state])
                    if np.any(mean > previous + 1e-9):
                        raise ArithmeticError("Untreated expected PCI increased")
                tags = dict(scenario=scenario, traffic_growth=growth, horizon=h, target_year=origin+h,
                            trained_through=cutoff, model="markov_5yr_v2_1", **META)
                key = (scenario, h)
                if key not in scenarios:
                    scenarios[key] = network.assign(**tags)
                scenarios[key][f"pci_{method}"] = mean
                scenarios[key][f"risk_{method}"] = warning
                summaries.append(dict(**tags, method=method, units=len(network), at_risk_n=len(roster),
                    chain="natural_decay" if natural else "unconstrained_replay",
                    beta_age=slopes[0], beta_heavy=slopes[1], rises=int((mean > previous + 1e-9).sum()),
                    patch_windows=int(roster.suspected_routine_patch.sum()) if "suspected_routine_patch" in roster else 0,
                    retained_n=int(retained.sum()), training_retained_n=int(live.sum()),
                    ess=w.sum()**2/(w@w), max_weight=w.max(), min_propensity=p.min(),
                    projected_negative_mass=negative, calibration_rate=cal_rate,
                    pci_mean=mean.mean(), warning_rate=warning.mean(),
                    warning_lane_km=lengths @ warning if lengths is not None else np.nan))
                previous = mean
    envelope = pd.concat(scenarios.values(), ignore_index=True)
    for name in ["pci", "risk"]:
        estimates = envelope[[name+"_"+m for m in METHODS]]
        envelope[name+"_min"], envelope[name+"_max"] = estimates.min(axis=1), estimates.max(axis=1)
    return envelope, pd.DataFrame(summaries)
