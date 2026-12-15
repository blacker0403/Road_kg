"""Independent longitudinal data generator; no engineering observation enters this check."""
import numpy as np
import pandas as pd

from . import CFG, KEYS
from .decay_model import fit_decay
from .intervention_model import fit_treatments, predict_rho
from .observation_model import GRID, Observation, anchor, forward_filter

SIGMA, ONSET, RHO = .60, .40, .50


def _cohort(rng, start, n):
    """Continuous losses (unlike the fitted grid), with an independent effect per five-unit project."""
    projects = np.arange(n)//5
    treated = projects % 2 == 0
    rho = RHO+rng.uniform(-.06, .06, projects.max()+1)[projects]
    x = np.empty((6, n))
    x[0] = rng.uniform(84., 95., n)
    d = (rng.random((5, n)) < ONSET)*rng.uniform(1., 4., (5, n))
    r = np.zeros_like(d)
    for t in range(5):
        pre = np.maximum(0, x[t]-d[t])
        if t == 2:
            r[t] = np.where(treated, rho*(100-pre), 0.)
        x[t+1] = pre+r[t]
    y = np.round((x+rng.normal(0., SIGMA, x.shape)).clip(0., 100.), 2)
    units = pd.DataFrame(dict(route_id=f"synthetic_{start}", segment_id=np.arange(n),
                              service_age_years=rng.uniform(3, 13, n),
                              heavy_vehicle_veh_per_day=rng.uniform(500, 3000, n)))
    records = []
    for t in range(5):
        marked = treated & (t == 2)
        records.append(units.assign(as_of_year=start+t, after_eval_year=start+t+1, pci_standard_t=y[t],
            target_pci_standard_t1=y[t+1], same_lane=marked, strict_order=marked,
            suspected_routine_patch=False, direction_only=False, conflict=False,
            first_lane_year=np.where(marked, start+3, np.nan), first_direction_year=np.nan,
            conflict_year=np.nan, history_provided_t=True, history_provided_t1=True, dated_events=""))
    # The catalogue ID only selects a valid test slot. These effects are wholly synthetic.
    reg = units[treated].assign(treatment_id=CFG["policy_method"], event_id=projects[treated],
        as_of_year=start+2, traffic_year=start+2, first_evidence_year=start+3, conflict_year=np.nan,
        other_year=np.nan, reported_year=start+3, before_eval_year=start+2, after_eval_year=start+4,
        coverage_ratio=1., source_granularity="lane_segment", project_backfill_year=np.nan,
        complete_window=True, is_standard_100m=True, pci_before=y[2, treated], pci_after=y[4, treated],
        net_change_2y=y[4, treated]-y[2, treated])
    return pd.concat(records, ignore_index=True), reg, x, y, d, r


def synthetic_validation():
    """Fit once on independent units and score every forward state on a fresh network."""
    rng = np.random.default_rng(CFG["seed"])
    cutoff = CFG["cutoff"]
    train, reg, *_ = _cohort(rng, cutoff-5, 4000)
    scale = anchor(train)
    obs = Observation(scale["sigma"])
    decay = fit_decay(train, (~train.same_lane).to_numpy(float), cutoff, obs)
    model, _ = fit_treatments(reg, train, cutoff=cutoff)
    panel, _, x, y, loss, recovery = _cohort(rng, cutoff, 1200)
    predictions, bounds, forecasts, losses = [], [], [], []
    levels = [.05, .10, .90, .95]
    for t in range(len(x)):
        source = panel[panel.as_of_year.eq(cutoff+min(t, 4))]
        query = source[KEYS+["service_age_years", "heavy_vehicle_veh_per_day"]].assign(
            as_of_year=cutoff+t, pci_standard_t=y[t])
        mass, _, _ = forward_filter(query, panel[panel.after_eval_year <= cutoff+t], decay, obs)
        predictions.append(mass @ GRID)
        cdf = mass.cumsum(axis=1)
        bounds.append([GRID[(cdf < q).sum(axis=1)] for q in levels])
        if t == len(loss):
            break
        state = np.array([GRID[np.searchsorted(row, rng.random(CFG["draws"]))] for row in cdf])
        pre = decay.step(state, decay.exposure(query)[:, None], rng.random(state.shape), rng.random(state.shape))
        losses.append(state-pre)
        if t == 2:
            # Prespecified schedule. The held-out effect and true X are never passed to predict_rho.
            treated = (query.segment_id.to_numpy()//5) % 2 == 0
            rate = predict_rho(model, CFG["policy_method"], pre[treated],
                               query.service_age_years.to_numpy()[treated, None],
                               query.heavy_vehicle_veh_per_day.to_numpy()[treated, None])
            gain = rate*(100-pre[treated])
            pre[treated] += gain
        forecasts.append(np.quantile(obs.read(pre, rng), levels, axis=1, method="inverted_cdf"))
    error = np.asarray(predictions)-x
    rows = []

    def record(parameter, truth, estimate, n):
        rows.append(dict(parameter=parameter, truth=truth, estimate=estimate,
                         absolute_error=abs(estimate-truth), n=n, synthetic=True))

    record("sigma_obs", SIGMA, obs.sigma, scale["chains"])
    losses = np.asarray(losses)
    record("p_loss", ONSET, np.mean(losses > 0), loss.size)
    record("mean_D", ONSET*2.5, losses.mean(), loss.size)
    record("positive_D", 2.5, losses[losses > 0].mean(), np.count_nonzero(loss))
    record("rho", RHO, rate.mean(), np.count_nonzero(recovery))
    record("mean_R", recovery[recovery > 0].mean(), gain.mean(), np.count_nonzero(recovery))
    record("x_rmse", 0., np.sqrt(np.mean(error**2)), x.size)
    record("raw_y_rmse", 0., np.sqrt(np.mean((y-x)**2)), x.size)
    record("x_bias", 0., error.mean(), x.size)
    for name, values, intervals in [("x", x, bounds), ("y", y[1:], forecasts)]:
        lo90, lo80, hi80, hi90 = np.asarray(intervals).transpose(1, 0, 2)
        for label, lo, hi in [(80, lo80, hi80), (90, lo90, hi90)]:
            record(f"{name}_coverage{label}", label/100, ((lo <= values) & (values <= hi)).mean(), values.size)
    return pd.DataFrame(rows)
