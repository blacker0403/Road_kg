"""Year-forward comparative experiments. Truth is joined only after forecasts are locked."""
from dataclasses import asdict

import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from . import CFG, GROWTH, KEYS, META, OP, PANEL, QUANTILES, TRAJECTORIES
from .baselines import legacy_predictions
from .decay_model import fit_decay, retention
from .evidence import as_of
from .intervention_model import Treatment, fit_treatments
from .observation_model import Observation, anchor, forward_filter
from .simulator import initial_summary, simulate

INDEX = KEYS+["as_of_year", "target_year", "horizon"]
MAIN = "ipcw_p99"
BASE = ["persistence", "prediction_v3_1", "markov_5yr_v2_1", "marked", "patch",
        "latent", MAIN, "treatment"]
FIELDS = KEYS+["as_of_year", "input_mode", "pci_standard_t", "tau_crit", "spatial_block_id",
               "service_age_years", "heavy_vehicle_veh_per_day", "traffic_is_suspected_outlier",
               "traffic_year", "source_record_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m"]


def query_at(origin):
    if origin == CFG["origin"]:
        return PanelForecastAdapter().adapt(OP, origin=origin)[FIELDS].reset_index(drop=True)
    # Assemble the contemporaneous origin roster before future follow-up labels or quarantines exist.
    traj = pd.read_parquet(TRAJECTORIES, filters=[("evaluation_year", "=", int(origin))])
    traj = traj.rename(columns={"evaluation_year": "as_of_year", "pci_standard": "pci_standard_t"})
    traj["tau_crit"] = 90.0
    km = np.floor(traj.start_stake_m / 1000).astype(int).astype(str).str.zfill(4)
    traj["spatial_block_id"] = traj.route_id + "_KM" + km
    hist = pd.read_parquet(PANEL, filters=[("as_of_year", "<=", int(origin))])
    cov_cols = ["service_age_years", "heavy_vehicle_veh_per_day", "traffic_is_suspected_outlier", "traffic_year"]
    curr = hist[hist.as_of_year.eq(origin)].set_index(KEYS)[cov_cols]
    out = traj.join(curr, on=KEYS)
    missing = out["service_age_years"].isna()
    if missing.any():
        prior = hist[hist.as_of_year.lt(origin)].sort_values("as_of_year").drop_duplicates(KEYS[:2], keep="last")
        prior = prior.assign(service_age_years=prior.service_age_years+(origin-prior.as_of_year)).set_index(KEYS[:2])[cov_cols]
        fill = out.loc[missing, KEYS[:2]].join(prior, on=KEYS[:2]).set_index(out.index[missing])
        for c in cov_cols:
            out.loc[missing, c] = fill[c]
    if (out.traffic_year > out.as_of_year).any() or out.duplicated(KEYS).any() or out.pci_standard_t.isna().any():
        raise ValueError("Invalid causal origin roster")
    return out[FIELDS].sort_values(KEYS).reset_index(drop=True)


def strata(h):
    return (h.same_lane | h.direction_only | h.conflict).groupby(h.route_id).mean()


def selection(rows, weights, cutoff):
    records = []
    for name, subset in [("all", np.ones(len(rows), bool)), ("lt90", rows.pci_standard_t < 90),
                         ("85_90", rows.pci_standard_t.between(85, 90, inclusive="left")),
                         ("perfect", rows.pci_standard_t == 100)]:
        for arm, w in {"unfiltered": np.ones(len(rows)), **weights}.items():
            chosen = (w > 0) & subset
            records.append(dict(cutoff=cutoff, group=name, arm=arm, n=int(chosen.sum()), total=int(subset.sum()),
                                retained_fraction=chosen.sum()/subset.sum(), raw_share=chosen.sum()/(w > 0).sum(),
                                weighted_share=w[subset].sum()/w.sum(),
                                mean_change=np.average(rows.target_delta_pci_standard[subset], weights=w[subset]),
                                rises=int((chosen & rows.target_delta_pci_standard.gt(0)).sum())))
    return pd.DataFrame(records)


def _variants(h, w, year, obs):
    for name, arm in [("marked", "marked"), ("patch", "clean"), ("latent", "clean"), (MAIN, MAIN)]:
        yield name, w[arm], None if name in ("marked", "patch") else obs
    if year == CFG["cutoff"]:
        for name in ("ipcw", "ipcw_p95", "relax_order", "discount"):
            yield name, w[name], obs
        for name, scale in CFG["sigma_multipliers"].items():
            if name != "central":
                yield "sigma_"+name, w[MAIN], Observation(obs.sigma*scale)
        yield "student_t4", w[MAIN], Observation(obs.sigma, "student")
        # Remove entire suspect source batches as a sensitivity, never change raw evidence.
        keys = ["batch_t", "batch_t1"]
        cracks = h[["long_crack_m_t", "trans_crack_m_t"]].gt(0).any(axis=1)
        later = h[["long_crack_m_t1", "trans_crack_m_t1"]].gt(0).any(axis=1)
        suspect = ((cracks.groupby([h[k] for k in keys]).transform("sum") >= 20) &
                   (later.groupby([h[k] for k in keys]).transform("sum") == 0))
        yield "exclude_shifted_batch", w[MAIN]*(~suspect).to_numpy(float), obs
        flagged = tuple(sorted(h.loc[suspect, "batch_t1"].unique()))
        yield "batch_scale", w[MAIN], Observation(obs.sigma, flagged_batches=flagged)


def predict_arm(query, history, weights, law, *, horizon, requests=(), treatment_model=None):
    cutoff = int(query.as_of_year.iloc[0])
    model = fit_decay(history, weights, cutoff, law)
    posterior = forward_filter(query, history, model, law)[0] if law else None
    result = simulate(query, posterior, model, law, horizon=horizon, requests=requests,
                      treatment_model=treatment_model)
    return model, result


def _hold_routes(h, query, registry, cutoff):
    """Outer spatial test. Each route contains whole route-km blocks and entire projects."""
    records, predictions = [], []
    for route, test in query.groupby("route_id"):
        fit = h[h.route_id.ne(route)]
        blocks = set(fit.spatial_block_id) & set(test.spatial_block_id)
        held = registry.route_id.eq(route)
        projects = set(registry.event_id[held]) & set(registry.event_id[~held])
        if blocks or projects or route in fit.route_id.unique():
            raise AssertionError("Spatial split leaked")
        w, _, _ = retention(fit, cutoff, in_network=False)
        law = Observation(anchor(fit)["sigma"])
        m = fit_decay(fit, w[MAIN], cutoff, law)
        post = forward_filter(test, h[h.route_id.eq(route)], m, law)[0]
        f = simulate(test, post, m, law, horizon=1)[0]
        predictions.append(f.assign(model="leave_route_out"))
        records.append(dict(held_route=route, training_rows=len(fit), held_units=len(test),
                            train_routes=fit.route_id.nunique(), shared_km_blocks=len(blocks),
                            shared_projects=len(projects), sigma=law.sigma))
    return pd.concat(predictions, ignore_index=True), pd.DataFrame(records)


def run_forward(pairs, registry):
    """Return label-free forecasts and all locked estimates before any scoring."""
    predictions, queries = [legacy_predictions()], []
    diagnostics, censor, cohorts, ledgers, audits, treatments = [], [], [], [], [], []
    models, parameter_log, extras = {}, {}, {}
    for year in range(int(pairs.as_of_year.min())+1, CFG["cutoff"]+1):
        print("Forward origin", year, flush=True)
        h, q = as_of(pairs, year), query_at(year)
        horizon = CFG["origin"]-year
        a = anchor(h)
        obs = Observation(a["sigma"])
        diagnostics.append(dict(cutoff=year, **a))
        weights, summary, ledger = retention(h, year)
        censor.append(summary)
        ledgers.append(ledger)
        cohorts.append(selection(h, weights, year))
        rates = strata(h)
        queries.append(q.assign(record_rate=q.route_id.map(rates),
                                sparse_route=q.route_id.map(rates).fillna(0).lt(CFG["sparse_record_rate"])))
        for j in range(1, horizon+1):
            predictions.append(q[KEYS+["as_of_year"]].assign(
                target_year=year+j, trained_through=year, horizon=j, scenario="constant", model="persistence",
                y_mean=q.pci_standard_t, y_risk=(q.pci_standard_t < q.tau_crit).astype(float),
                **{f"y_q{v:02d}": q.pci_standard_t for v in QUANTILES}, **META))
        treatment, ts = fit_treatments(registry, h, cutoff=year)
        treatments.append(ts)
        # Pre-specified policy trial. Actual future treatments are never queried.
        requests = [Treatment(treatment_id=CFG["policy_method"], segment_id=s,
                              treatment_year=year+1, timing="pre_inspection")
                    for s in q.loc[q.pci_standard_t.between(85, 90, inclusive="left"), "segment_id"]]
        for name, w, law in _variants(h, weights, year, obs):
            m, (natural, policy, receipts, audit, _) = predict_arm(
                q, h, w, law, horizon=horizon, requests=requests if name == MAIN else (), treatment_model=treatment)
            audits.append(dict(model=name, **audit))
            predictions.append(natural.assign(model=name))
            parameter_log[f"{year}/{name}"] = dict(decay=asdict(m), observation=asdict(law) if law else None)
            if name == MAIN:
                predictions.append((policy if policy is not None else natural).assign(model="treatment"))
                if receipts:
                    extras[f"policy_{year}"] = pd.DataFrame(receipts).drop(columns="related_methods")
                models[year] = (m, law, treatment)
    held, extras["spatial_splits"] = _hold_routes(h, q, registry, year)
    predictions.append(held)
    plan = pd.concat(queries, ignore_index=True)
    forecasts = pd.concat(predictions, ignore_index=True).merge(
        plan, on=KEYS+["as_of_year"], how="left", validate="m:1")
    if forecasts.duplicated(INDEX+["model"]).any() or forecasts.pci_standard_t.isna().any():
        raise AssertionError("Duplicate or unmatched forecast")
    forecasts["version"] = forecasts.version.fillna(forecasts.model)
    forecasts["regime_tag"] = np.where(forecasts.target_year.eq(CFG["origin"]),
                                       "exploratory_post_unsealing", "forward_validation")
    forecasts["uncertainty_source"] = forecasts.model.map({
        "persistence": "point_mass", "prediction_v3_1": "released_marginal",
        "markov_5yr_v2_1": "state_representatives", "marked": "loss", "patch": "loss"
    }).fillna("filtered_state+loss+inspection")
    forecasts["evidence_source"] = "annual_panel_v2_by_origin"
    for _, group in forecasts.groupby(["as_of_year", "horizon"]):
        v32 = group[~group.model.isin(["prediction_v3_1", "markov_5yr_v2_1"])]
        counts = v32.groupby("model").size()
        if counts.nunique() != 1 or v32.segment_id.nunique() != counts.iloc[0]:
            raise AssertionError("Unpaired validation")
    extras.update(observation_anchor=pd.DataFrame(diagnostics), ipcw=pd.concat(censor),
                  selection=pd.concat(cohorts), treatment_support=pd.concat(treatments),
                  path_checks=pd.DataFrame(audits))
    return forecasts, extras, pd.concat(ledgers, ignore_index=True), models[year], parameter_log


def score_locked(forecasts, pairs):
    from .metrics import score_tables
    actual = pairs[KEYS+["after_eval_year", "target_pci_standard_t1", "target_source_record_id"]].rename(
        columns={"after_eval_year": "target_year", "target_pci_standard_t1": "observed"})
    scored = forecasts.merge(actual, on=KEYS+["target_year"], how="left", validate="m:1")
    den = scored.groupby(["as_of_year", "horizon", "model"], as_index=False).agg(
        forecasts=("segment_id", "size"), scorable=("observed", "count"))
    scored = scored.dropna(subset=["observed"])
    if not den.groupby(["as_of_year", "horizon"]).scorable.nunique().eq(1).all():
        raise AssertionError("Unmatched measured endpoints")
    tables = score_tables(scored)
    tables["backtest_coverage"] = den
    held = scored[scored.model.eq("leave_route_out")].copy()
    held["model"] = held.route_id
    tables["spatial_validation"] = score_tables(held)["ablation"].rename(columns={"model": "held_route"})
    return tables


def operational(pairs, fitted):
    m, obs, treatment = fitted
    q, h = query_at(CFG["origin"]), as_of(pairs, CFG["origin"])
    mass, steps, switches = forward_filter(q, h, m, obs)
    if not q.segment_id.is_unique or not np.isfinite(mass).all():
        raise AssertionError("Invalid operational inputs")
    x0 = initial_summary(q, mass, CFG["draws"])
    base = q.assign(y0=q.pci_standard_t, x0_p100=mass[:, -1], history_n=steps,
                    reset_windows=switches, trained_through=m.cutoff,
                    pqi_status=np.where(q.input_mode.eq("pci_fallback"), "unavailable_pci_only", "outside_PCI_scope"),
                    evidence_source="annual_evidence+origin_snapshot", **x0, **META)
    network, audits = [], []
    for scenario in GROWTH:
        print("Operational CRN", scenario, flush=True)
        natural, _, _, audit, _ = simulate(q, mass, m, obs, scenario, horizon=CFG["horizons"])
        audits.append(dict(model=MAIN, **audit))
        network.append(natural)
    forecast = pd.concat(network, ignore_index=True).merge(
        base.drop(columns=[*META, "trained_through"]), on=KEYS+["as_of_year"], validate="m:1")
    forecast = forecast.assign(model=MAIN, treatment="none", regime_tag="operational_forecast",
                               uncertainty_source="filtered_state+loss+inspection", draws=CFG["draws"])
    validate_network(base, forecast)
    coverage = forecast.groupby(["scenario", "horizon", "target_year", "route_id", "input_mode"],
                                as_index=False).agg(units=("segment_id", "nunique"), rows=("segment_id", "size"),
                                                   mean_x=("x_mean", "mean"), mean_y=("y_mean", "mean"),
                                                   risk_x=("x_risk", "mean"), risk_y=("y_risk", "mean"))
    diagnostics = {"operational_coverage": coverage, "operational_checks": pd.DataFrame(audits)}
    return base, mass, forecast, diagnostics


def validate_network(base, forecast):
    keys = KEYS+["scenario", "target_year"]
    if (forecast.duplicated(keys).any() or len(forecast) != len(base)*len(GROWTH)*CFG["horizons"] or
            not forecast.target_year.eq(forecast.as_of_year+forecast.horizon).all() or
            set(forecast.scenario) != set(GROWTH) or set(forecast.segment_id) != set(base.segment_id) or
            not forecast.groupby("segment_id").size().eq(len(GROWTH)*CFG["horizons"]).all()):
        raise ValueError("Coverage mismatch")
    for label in ("x", "y"):
        q = forecast[[f"{label}_q{v:02d}" for v in QUANTILES]].to_numpy()
        if (not np.isfinite(q).all() or np.any(np.diff(q, axis=1) < 0) or q.min() < 0 or q.max() > 100
                or not forecast[label+"_mean"].between(0, 100).all()
                or not forecast[label+"_risk"].between(0, 1).all()):
            raise ValueError("Invalid uncertainty summary")
    if not forecast.advisory_only.all() or not forecast.knowledge_kind.eq("model_prediction").all():
        raise ValueError("Expected advisory prediction")
    # Compare to the independent fixed inspection roster. Enforce the local 654-row quarantine.
    raw = pd.read_parquet(TRAJECTORIES)
    now = raw[raw.evaluation_year.eq(CFG["origin"])].set_index("segment_id")
    old = raw[raw.evaluation_year.eq(2020)].set_index("segment_id").pci_standard.reindex(now.index)
    bad = now.route_id.eq("G80_GUANGYUN") & now.pci_standard.lt(100) & now.pci_standard.eq(old)
    if bad.sum() != 654 or set(now.index[~bad]) != set(base.segment_id):
        raise ValueError("Quarantine or roster drift")
    h1 = forecast[forecast.horizon.eq(1)]
    if (h1.x_mean > h1.x0_mean+1e-12).any():
        raise ValueError("Latent mean rose at h=1 relative to paired x0 draws")
    for label in ("x_mean", "y_mean"):
        traffic = forecast.pivot(index=KEYS+["horizon"], columns="scenario", values=label)
        if (traffic.isna().any().any() or not traffic.low.equals(traffic.baseline)
                or (traffic.high > traffic.medium).any() or (traffic.medium > traffic.baseline).any()):
            raise ValueError(f"{label} rose with traffic growth or identical growths differ")
    ordered = forecast.sort_values(["segment_id", "scenario", "horizon"])
    if ordered.groupby(["segment_id", "scenario"]).x_mean.diff().dropna().gt(1e-12).any():
        raise ValueError("Latent mean rose along forecast horizon")


def sensitivity(pairs, parameters, network):
    """Prospective parameter envelope, separate from within-model predictive quantiles."""
    from .decay_model import Decay

    fields = ["x_mean", "y_mean", "x_risk", "y_risk"]
    main = network[network.scenario.eq("medium")]
    q, h = query_at(CFG["origin"]), as_of(pairs, CFG["origin"])
    frames = [main[INDEX+fields+["model"]]]
    counts = []
    for arm in ("ipcw", "ipcw_p95", "latent", "sigma_low", "sigma_high", "student_t4", "batch_scale",
                "exclude_shifted_batch", "discount", "relax_order"):
        bundle = parameters[f"{CFG['cutoff']}/{arm}"]
        m = Decay(**bundle["decay"])
        law = Observation(**bundle["observation"])
        mass = forward_filter(q, h, m, law)[0]
        runs, _, _, audit, _ = simulate(q, mass, m, law)
        frames.append(runs[INDEX+fields].assign(model=arm))
        counts.append(dict(model=arm, **audit))
    panel = pd.concat(frames, ignore_index=True)
    bounds = panel.groupby(INDEX)[fields].agg(["min", "max"])
    bounds.columns = ["_".join(c) for c in bounds.columns]
    tags = dict(scenario="medium", trained_through=CFG["cutoff"], uncertainty_source="assumption_sensitivity",
                evidence_source="locked_variants", **META)
    envelope = bounds.reset_index().assign(variants=len(frames), **tags)
    summary = panel.groupby(["model", "target_year"], as_index=False)[fields].mean().assign(**tags)
    return envelope, dict(sensitivity=summary, sensitivity_checks=pd.DataFrame(counts))
