"""A one-step censoring sensitivity analysis for the v2 non-homogeneous PCI chain."""
import numpy as np
import pandas as pd
from scipy.optimize import brentq
from scipy.special import expit, logit, softmax
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold

from pavement_knowledge.prediction.models.markov_chain import cutoff_maintenance_flag, encode_states, StateSpaceSpec
from pavement_knowledge.prediction_v2.markov_v2 import PCI as V2_SPACE, SETTINGS, V1
from . import CFG, META, ROOT, SUBINDICES, require_history
from .panel_adapter import PanelForecastAdapter

METHODS = ("naive_unweighted", "stabilized_ipcw", "trimmed_ipcw_p95", "trimmed_ipcw_p99", "doubly_robust")


def risk_roster(history, cutoff, cfg=CFG):
    """Include annual origins with no matched next inspection in the denominator."""
    require_history(history, cutoff)
    source = pd.read_parquet(ROOT/V1["trajectories_path"], filters=[("evaluation_year", "<", cutoff)])
    source = source.rename(columns={"evaluation_year": "as_of_year", **{i: i+"_t" for i in SUBINDICES}})
    roster = PanelForecastAdapter(cfg).adapt(source)
    flag = cutoff_maintenance_flag(history, ROOT/V1["database_path"], cutoff)
    cols = ["route_id", "segment_id", "as_of_year"]
    data = history[cols+["target_pci_standard_t1", "service_age_years", "heavy_vehicle_veh_per_day"]]
    data = data.assign(retained=~flag)
    result = roster.merge(data, how="left", on=cols, validate="1:1")
    if result.retained.notna().sum() != len(history):
        raise ValueError("The transition panel and fixed origin roster do not align")
    result["retained"] = result.retained.eq(True)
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


def forecast_envelope(roster, operational, *, cutoff, cfg=CFG):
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
    design = np.column_stack((np.eye(n)[a], exposure-centers[a]))
    slopes = np.zeros(2)
    if len(np.unique(b[live] >= k)) > 1:
        slopes = LogisticRegression(max_iter=500).fit(design[live], b[live] >= k).coef_[0, -2:]
    network = operational[["route_id", "segment_id", "input_mode", "as_of_year", "tau_crit"]].reset_index(drop=True)
    starting = np.eye(n)[encode_states(operational.pci_standard_t, spec)]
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
        logits = baseline[a[cal]]+exposure[cal] @ slopes
        intercept = brentq(lambda z: np.average(expit(logits+z), weights=cal_w)
                           - np.clip(cal_rate, 1e-6, 1-1e-6), -100, 100)
        w = weights[live]
        for scenario, growth in settings["growth"].items():
            prob = starting
            for h in range(1, settings["horizons"]+1):
                shift = _exposures(operational, medians, h-1, growth) @ slopes
                risk = expit(baseline + intercept + shift[:, None])
                prob = np.column_stack(((prob*(1-risk)) @ head, (prob*risk) @ tail))
                if not np.allclose(prob.sum(axis=1), 1., atol=1e-10, rtol=0) or (prob < 0).any():
                    raise ValueError("Invalid Markov state probabilities")
                mean, warning = prob @ means, (prob*event).sum(axis=1)
                tags = dict(scenario=scenario, traffic_growth=growth, horizon=h, target_year=origin+h,
                            trained_through=cutoff, model="markov_5yr_v2_1", **META)
                key = (scenario, h)
                if key not in scenarios:
                    scenarios[key] = network.assign(**tags)
                scenarios[key][f"pci_{method}"] = mean
                scenarios[key][f"risk_{method}"] = warning
                summaries.append(dict(**tags, method=method, units=len(network), at_risk_n=len(roster),
                    retained_n=int(retained.sum()), training_retained_n=int(live.sum()),
                    ess=w.sum()**2/(w@w), max_weight=w.max(), min_propensity=p.min(),
                    projected_negative_mass=negative, calibration_rate=cal_rate,
                    pci_mean=mean.mean(), warning_rate=warning.mean(),
                    warning_lane_km=lengths @ warning if lengths is not None else np.nan))
    envelope = pd.concat(scenarios.values(), ignore_index=True)
    for name in ["pci", "risk"]:
        estimates = envelope[[name+"_"+m for m in METHODS]]
        envelope[name+"_min"], envelope[name+"_max"] = estimates.min(axis=1), estimates.max(axis=1)
    return envelope, pd.DataFrame(summaries)
