"""Forward replays of the frozen PCI marginals and stabilized medium-growth chain."""
import numpy as np
import pandas as pd
from scipy.optimize import brentq
from scipy.special import expit, logit, softmax
from sklearn.linear_model import LogisticRegression

from pavement_knowledge.prediction.models.markov_chain import encode_states
from pavement_knowledge.prediction_v2.markov_v2 import CONFIG as MARKOV_CONFIG
from pavement_knowledge.prediction_v3_1 import CFG, CONFIG, DATA_V2, META, OUT, PCI, ROOT
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import (
    SETTINGS, V1, V2_SPACE, _exposures, _nuisance, _weights, risk_roster,
)
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter, split_history
from pavement_knowledge.prediction_v3_1.three_state_tail_model import ZeroInflatedThreeStateModel

PANEL = DATA_V2/"asphalt_panel_v2.parquet"
ANNUAL = OUT/"predictions.parquet"
INPUTS = (PANEL, ANNUAL, CONFIG, MARKOV_CONFIG, ROOT/SETTINGS["reference"], ROOT/V1["database_path"],
          ROOT/V1["trajectories_path"], ROOT/"configs/prediction_v2/pred_v2.yaml",
          ROOT/"configs/prediction_v3/pred_v3.yaml")
KEYS = ["route_id", "segment_id", "as_of_year"]
QUANTILES = (5, 10, 25, 50, 75, 90, 95)


def _annual(history, query, year, forward):
    # The marginal quantiles do not use the separate PQI copula or CQR radius.
    if year == CFG["locked_origin"]:
        archive = pd.read_parquet(ANNUAL).set_index("panel_row_id").loc[query.index]
        if not archive[KEYS].equals(query[KEYS]) or not archive.trained_through.eq(year).all():
            raise ValueError("Mismatched annual replay keys or cutoff")
        point = archive
    else:
        fit, prob, _ = split_history(history, year)
        model = ZeroInflatedThreeStateModel().fit(fit, prob, indicators=[PCI], cutoff=year)
        if forward:
            # Join labels only after the corresponding prediction is in the past.
            cols = ["input_mode", "partition", "panel_row_id", "spatial_block_id", "as_of_year", "route_id",
                    "after_eval_year", "tau_crit", "target_pci_standard_t1"]
            model.fit_reliability(prob[cols].join(pd.concat(forward), how="inner"))
        point = model.predict(query)
        fields = [c for c in point if c.startswith(PCI+"_prob_") and c.endswith(("_prior", "_platt"))]
        forward.append(point.loc[query.partition.eq("prob"), fields].assign(trained_through=year))
    return query[KEYS].assign(
        target_year=year+1, horizon=1, model="prediction_v3_1", scenario="annual",
        trained_through=year, y_mean=point.pci_standard_mean_forecast,
        y_risk=point.pci_standard_prob_lt_threshold_cdf,
        **{f"y_q{q:02}": point[f"{PCI}_q{q:02}"] for q in QUANTILES}, **META)


def _markov(history, query, cutoff, horizons):
    """Expose the discrete probability law before forecast_envelope reduces it to means."""
    roster = risk_roster(history, cutoff)
    anchor = CFG["critical_thresholds"]["expressway"]
    if query.as_of_year.nunique() != 1 or query.as_of_year.min() < cutoff or not query.tau_crit.eq(anchor).all():
        raise ValueError("Expected the local expressway panel and a single prospective origin")
    origin = int(query.as_of_year.iloc[0])
    spec, settings = V2_SPACE, CFG["markov"]
    n, k = spec.n_states, spec.lower_bounds.index(anchor)+1
    a, b = (encode_states(roster[c], spec) for c in ("pci_standard_t", "target_pci_standard_t1"))
    fit, retained = roster.partition.ne("prob").to_numpy(), roster.retained.to_numpy(bool)
    live = fit & retained
    cat = ["route_id", "direction_code", "lane_code", "input_mode", "highway_grade", "as_of_year"]
    features = pd.get_dummies(roster[cat].astype(str), dtype=float).to_numpy()
    x = np.column_stack((features, (roster.pci_standard_t-anchor)/10, np.eye(n)[a]))
    p, _ = _nuisance(x, retained, b, roster.spatial_block_id.to_numpy(), fit, n, settings)
    weights = dict(_weights(p, retained, fit))["stabilized_ipcw"]
    mass = weights[:, None]*np.eye(n)[np.maximum(b, 0)]
    offset = np.subtract.outer(np.arange(n), np.arange(n))
    prior = SETTINGS["smoothing_count"]*softmax(-abs(offset)-.5*(offset > 0), axis=1)
    counts = np.eye(n)[a[fit]].T @ mass[fit] + prior
    matrix = counts/counts.sum(axis=1, keepdims=True)
    head, tail = matrix[:, :k], matrix[:, k:]
    y = roster.target_pci_standard_t1.to_numpy(float)
    means = np.array([y[live & (b == j)].mean() if (live & (b == j)).any()
                      else spec.edges[j:j+2].mean() for j in range(n)])
    medians = roster.loc[live, ["service_age_years", "heavy_vehicle_veh_per_day"]].median().fillna(0).to_numpy()
    exposure = _exposures(roster, medians)
    centers = np.array([exposure[live & (a == j)].mean(axis=0) if (live & (a == j)).any()
                        else exposure[live].mean(axis=0) for j in range(n)])
    design = np.column_stack((np.eye(n)[a], exposure-centers[a]))
    slopes = LogisticRegression(max_iter=500).fit(design[live], b[live] >= k).coef_[0, -2:]
    baseline = logit(tail.sum(axis=1))-centers @ slopes
    head, tail = head/head.sum(axis=1, keepdims=True), tail/tail.sum(axis=1, keepdims=True)
    cal = ~fit if (~fit & retained).any() else fit
    rate = (mass[cal, k:].sum()+.5)/(weights[cal].sum()+1)
    logits = baseline[a[cal]] + exposure[cal] @ slopes
    intercept = brentq(lambda z: np.average(expit(logits+z), weights=weights[cal])-np.clip(rate, 1e-6, 1-1e-6),
                       -100, 100)
    prob = np.eye(n)[encode_states(query.pci_standard_t, spec)]
    for h in range(1, horizons+1):
        shift = _exposures(query, medians, h-1, settings["growth"]["medium"]) @ slopes
        risk = expit(baseline + intercept + shift[:, None])
        prob = np.column_stack(((prob*(1-risk)) @ head, (prob*risk) @ tail))
        if (prob < 0).any() or not np.allclose(prob.sum(axis=1), 1., atol=1e-10, rtol=0):
            raise ValueError("Invalid Markov transition probability")
        cdf = np.cumsum(prob[:, ::-1], axis=1)
        yield query[KEYS].assign(
            target_year=origin+h, horizon=h, model="markov_5yr_v2_1", scenario="medium",
            trained_through=cutoff, y_mean=prob @ means, y_risk=prob[:, k:].sum(axis=1),
            **{f"y_q{q:02}": means[::-1][(cdf < q/100).sum(axis=1)] for q in QUANTILES}, **META)


def legacy_predictions():
    """Never splice an annual forecast onto a multiyear curve."""
    adapter = PanelForecastAdapter()
    history = adapter.adapt(PANEL, cutoff=CFG["locked_origin"])
    results, forward = [], []
    for year in range(int(history.as_of_year.min())+1, CFG["locked_origin"]+1):
        query = adapter.adapt(PANEL, origin=year)
        past = history[history.after_eval_year.le(year)]
        results.append(_annual(past, query, year, forward))
        results.extend(_markov(past, query, year, CFG["operational_origin"]-year))
    return pd.concat(results, ignore_index=True)
