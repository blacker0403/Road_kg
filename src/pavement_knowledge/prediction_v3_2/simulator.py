"""One common-random-number experiment for every horizon and intervention timing."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import CFG, GROWTH, KEYS, META, QUANTILES
from .intervention_model import Treatment, estimate, predict_rho
from .observation_model import GRID


@dataclass(frozen=True)
class Plan:
    request: Treatment
    index: int


def _schedule(query, requests, treatment_model, horizon):
    schedule = {}
    if not requests:
        return schedule
    ids = pd.Index(query.segment_id)
    if not ids.is_unique:
        raise ValueError("An intervention requires a unique unit scope")
    seen = set()
    origin = int(query.as_of_year.iloc[0])
    if treatment_model["trained_through"] > origin:
        raise ValueError("Future treatment model")
    for req in requests:
        if not isinstance(req, Treatment) or req.segment_id not in ids or req.segment_id in seen:
            raise ValueError("Expected one typed treatment per in-scope unit")
        if not origin < req.treatment_year <= origin+horizon:
            raise ValueError("Construction outside the prospective window")
        if req.treatment_id not in treatment_model["support"]:
            raise ValueError("Unknown treatment")
        seen.add(req.segment_id)
        key = (req.treatment_year-origin, req.timing)
        schedule.setdefault(key, []).append(Plan(req, ids.get_loc(req.segment_id)))
    return schedule


def _apply(plans, x, query, model, growth, h, receipts):
    for plan in plans:
        req, i = plan.request, plan.index
        row = query.iloc[i]
        age = row.get("service_age_years", np.nan)+h
        traffic = row.get("heavy_vehicle_veh_per_day", np.nan)*(1+growth)**h
        receipt = estimate(model, req, x_pre=float(x[i].mean()), age=age, traffic=traffic)
        if receipt["scenario_source"] == "empirical":
            rho = predict_rho(model, req.treatment_id, x[i], age, traffic)
        else:
            rho = receipt["applied_rho"]
        receipts.append(receipt)
        if rho is not None:
            x[i] = np.minimum(100, x[i]+rho*(100-x[i]))


def _summary(values, threshold, label):
    if not np.isfinite(values).all() or values.min() < 0 or values.max() > 100:
        raise ArithmeticError("Invalid simulated score")
    ordered = np.sort(values, axis=1)
    quantiles = np.quantile(ordered, np.array(QUANTILES)/100, axis=1, method="inverted_cdf")
    if (np.diff(quantiles, axis=0) < 0).any():
        raise ArithmeticError("Crossed quantiles")
    return {label+"_mean": values.mean(axis=1), label+"_risk": (values < threshold).mean(axis=1),
            **{f"{label}_q{q:02d}": v for q, v in zip(QUANTILES, quantiles)}}


def _initial(query, posterior, draws):
    # Key streams by unit and origin. Subsetting the network cannot change a comparison.
    hashes = pd.util.hash_pandas_object(query[KEYS+["as_of_year"]], index=False).to_numpy()
    rngs = [np.random.default_rng(int(code)^CFG["seed"]) for code in hashes]
    if posterior is None:
        return np.repeat(query.pci_standard_t.to_numpy()[:, None], draws, axis=1), rngs
    if (posterior.shape != (len(query), len(GRID)) or (posterior < 0).any()
            or not np.allclose(posterior.sum(axis=1), 1)):
        raise ValueError("Invalid posterior mass")
    cdf = posterior.cumsum(axis=1)
    cdf[:, -1] = 1.
    idx = np.array([np.searchsorted(c, (np.arange(draws)+r.random())/draws) for r, c in zip(rngs, cdf)])
    return GRID[idx], rngs


def initial_summary(query, posterior, draws=CFG["draws"]):
    """Summarize the exact stratified initial draws paired with simulate()."""
    x0, _ = _initial(query, posterior, draws)
    return _summary(x0, query.tau_crit.to_numpy()[:, None], "x0")


def simulate(query, posterior, decay, obs, scenario="medium", *, horizon=5, requests=(),
             treatment_model=None, draws=CFG["draws"], paths=False):
    """Always return nature, plus a paired requested policy if supplied. No implicit treatments."""
    if (query.as_of_year.nunique() != 1 or query.duplicated(KEYS).any() or
            not query.tau_crit.between(0, 100, inclusive="right").all() or
            not query.pci_standard_t.between(0, 100).all() or not 1 <= horizon <= 5
            or scenario not in GROWTH or not isinstance(draws, int) or draws < 1):
        raise ValueError("Invalid origin, units, observations, thresholds, traffic or horizon")
    origin, growth = int(query.as_of_year.iloc[0]), GROWTH[scenario]
    if origin < decay.cutoff:
        raise ValueError("Future decay model")
    schedule = _schedule(query, requests, treatment_model, horizon)
    x, rngs = _initial(query, posterior, draws)
    threshold = query.tau_crit.to_numpy()[:, None]
    natural, policy, receipts, samples = [], [], [], []
    y = np.broadcast_to(query.pci_standard_t.to_numpy()[:, None], x.shape)
    treated = x.copy() if requests else None
    reference, treated_reference = x, treated
    effective = np.full(len(query), horizon+1)
    construction = effective.copy()
    for plans in schedule.values():
        for plan in plans:
            effective[plan.index] = plan.request.effective_year-origin
            construction[plan.index] = plan.request.treatment_year-origin
    audit = dict(paths=len(x)*draws, steps=0, x_rises=0, y_rises=0, before_diff=0,
                 post_rises=0, scenario=scenario, as_of_year=origin)
    base = query[KEYS+["as_of_year"]].reset_index(drop=True).assign(
        scenario=scenario, traffic_growth=growth, trained_through=decay.cutoff, **META)
    for h in range(1, horizon+1):
        exposure = decay.exposure(query, h-1, growth)[:, None]
        zero = decay.exposure(query, h-1, 0.)[:, None] if growth else exposure
        u, v, noise = np.stack([r.random((3, draws)) for r in rngs], axis=1)

        def advance(current, anchor):
            # Condition severity and the hazard band on the same zero-growth draw.
            # A higher exposure can add losses but cannot switch to a milder band.
            following = decay.step(anchor, zero, u, v)
            if not growth:
                return following, following
            loss = anchor-decay.step(anchor, exposure, u, v)
            return np.maximum(0., current-loss), following

        prev, last_y = x, y
        x, reference = advance(prev, reference)
        y = obs.from_uniform(x, noise) if obs else x
        audit["steps"] += x.size
        audit["x_rises"] += int((x > prev).sum())
        audit["y_rises"] += int((y > last_y).sum())
        tags = base.assign(horizon=h, target_year=origin+h)
        natural.append(tags.assign(**_summary(x, threshold, "x"), **_summary(y, threshold, "y")))
        if requests:
            old = treated
            treated, treated_reference = advance(old, treated_reference)

            def intervene(timing):
                plans = schedule.get((h, timing), ())
                _apply(plans, treated, query, treatment_model, growth, h, receipts)
                if growth:
                    _apply(plans, treated_reference, query, treatment_model, 0., h, [])

            intervene("pre_inspection")
            yt = obs.from_uniform(treated, noise) if obs else treated
            before = h < effective
            audit["before_diff"] += int(((x[before] != treated[before]) | (y[before] != yt[before])).sum())
            audit["post_rises"] += int((treated[h > construction] > old[h > construction]).sum())
            policy.append(tags.assign(**_summary(treated, threshold, "x"), **_summary(yt, threshold, "y")))
            if paths:
                samples.append((x.copy(), y.copy(), treated.copy(), yt.copy()))
            intervene("post_inspection")
    if audit["x_rises"] or audit["before_diff"] or audit["post_rises"]:
        raise ArithmeticError("CRN or monotone transition violation")
    return (pd.concat(natural, ignore_index=True), pd.concat(policy, ignore_index=True) if policy else None,
            receipts, audit, samples)
