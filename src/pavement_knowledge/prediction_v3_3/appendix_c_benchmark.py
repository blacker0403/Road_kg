"""Age-indexed C.2.5 curves and matched forward evaluation against observed endpoints.

JTG 5421-2018, PDF pp.42–43. Equation C.2.5-3 in the original repeats
0<T≤t1 in row 2 and omits the RCI subscript in row 1. Our interpretation
is continuous interpolation through (0,max), (t1,RCI1), ..., (t4,min)
with a constant terminal level. No service age is reset at the forecast origin.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import least_squares, nnls
from scipy.special import expit

from pavement_knowledge.agent_v5.portfolio_v2 import decay as legacy
from pavement_knowledge.prediction_v3_1 import CFG as V31, PCI, SUBINDICES, require_history
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import forecast_envelope, risk_roster
from pavement_knowledge.prediction_v3_1.panel_adapter import WEIGHTS, feature_columns

from . import CFG, META, ROOT
from .feature_enrichment import load_panel

ACTIVE = (PCI, "rqi", "rdi", "sri")
KEYS = ["route_id", "segment_id"]
SCENARIOS = {"baseline": 0., "medium": .03}
LEGACY = ("modified_s", "exponential", "piecewise")
ORIGINS = (2021, 2022, 2023)
LAST_YEAR = CFG["operational_origin"]
OUTPUT = ROOT / "results/research/prediction_v3_3/p2"


def modified_s_age(T, a0, a1, rci_min=30., rci_max=100.):
    """JTG 5421-2018 C.2.5-1, evaluated stably for large service ages."""
    if a0 < 0 or a1 < 0 or not 0 <= rci_min < rci_max <= 100:
        raise ValueError("Invalid modified S parameters")
    t = np.asarray(T, float)
    if a0 == 0:
        return np.full_like(t, rci_max)
    return rci_min + (rci_max-rci_min)*expit(-np.log(a0)-a1*t)


def exponential_age(T, a0, a1):
    """JTG 5421-2018 C.2.5-2."""
    if not 0 <= a0 <= 100 or a1 < 0:
        raise ValueError("Invalid exponential parameters")
    return a0*np.exp(-a1*np.asarray(T, float))


def piecewise_age(T, times, levels):
    """JTG 5421-2018 C.2.5-3 with four continuous age brackets and a flat tail."""
    if (len(times) != 5 or len(levels) != 5 or times[0] != 0 or not np.all(np.diff(times) > 0)
            or not np.all(np.diff(levels) <= 0) or not 0 <= levels[-1] <= levels[0] <= 100):
        raise ValueError("Expected five chronologically ordered, non-increasing knots")
    return np.interp(T, times, levels)


def sun_s_curve(T, alpha, beta, rci0=100.):
    """Sun Lijun comparator, including the continuous limit at T=0."""
    if alpha <= 0 or beta <= 0 or not 0 <= rci0 <= 100:
        raise ValueError("Invalid Sun curve parameters")
    t = np.asarray(T, float)
    ratio = np.divide(alpha, t, out=np.full_like(t, np.inf), where=t > 0)
    with np.errstate(over="ignore"):  # exp(-∞)=0 at the age-zero limit.
        return -rci0*np.expm1(-ratio**beta)


CURVES = {f.__name__: f for f in (modified_s_age, exponential_age, piecewise_age, sun_s_curve)}


def anchored_curve(kind, score, service_age_years, h, params):
    """Conditional score x + [f(T+h)−f(T)], retaining measured x at h=0."""
    x, age, step = np.broadcast_arrays(*[np.asarray(a, float) for a in (score, service_age_years, h)])
    if (np.any(age < 0) or np.any(step < 0) or np.any((x < 0) | (x > 100))):
        raise ValueError("Invalid ages, horizon or score")
    f = CURVES[kind]
    drop = f(age, **params)-f(age+step, **params)
    floor = params.get("rci_min", 30.) if kind == "modified_s_age" else 0.
    if kind == "piecewise_age":
        floor = params["levels"][-1]
    return np.maximum(np.minimum(x, floor), x-drop)


def fit_age_curves(age, x, y, weights):
    """Minimize weighted squared errors of starting level and one-year loss.

    The two terms, (f(T)−x)² and (f(T)−f(T+1)−max(x−y,0))², are in
    squared score units. The level term identifies scale before anchoring.
    Grouped age means and total weights suffice for this objective.
    The piecewise model estimates three internal ages from distinct observed
    service-age quartiles, four nonnegative slopes, and the age reaching 30.
    """
    t, x, y, w = map(lambda v: np.asarray(v, float), (age, x, y, weights))
    if (not t.size or t.ndim != 1 or not t.shape == x.shape == y.shape == w.shape
            or not np.isfinite(t+x+y+w).all() or np.any(t < 0) or np.any(w <= 0)):
        raise ValueError("Need finite age-paired observations and positive weights")
    ages, index = np.unique(t, return_inverse=True)
    mass = np.bincount(index, weights=w)
    loss = np.bincount(index, weights=w*np.maximum(x-y, 0))/mass
    level = np.bincount(index, weights=w*x)/mass
    scale = np.sqrt(mass/mass.sum())

    def solve(f, initial, bounds):
        def residual(p):
            start = f(ages, *p)
            return np.r_[scale*(start-level), scale*(start-f(ages+1, *p)-loss)]
        return min((least_squares(residual, start, bounds=bounds) for start in initial),
                   key=lambda result: result.cost).x.tolist()

    a0, a1 = solve(modified_s_age, [[.01, .1], [.001, .5], [.1, .05]], ([0., 0.], [np.inf, np.inf]))
    e0, e1 = solve(exponential_age, [[99., .01]], ([98., 0.], [100., np.inf]))
    # Fit log(alpha) because a long flat tail can imply a very large time scale.
    log_alpha, beta = solve(lambda t, u, b: sun_s_curve(t, np.exp(u), b),
                            [[np.log(t), 1.] for t in (5., 20., 40.)], ([-700., 1e-6], [700., np.inf]))
    interior = np.quantile(ages, [.25, .5, .75])
    if len(ages) < 2:
        interior = (ages[0]+1)*np.array([.25, .5, .75])
    starts = np.r_[0., interior]

    def durations(time):
        return np.clip(time[:, None]-starts, 0., np.diff(np.r_[starts, np.inf]))

    design = np.vstack((durations(ages), durations(ages+1)-durations(ages)))
    rates = nnls(design*np.tile(scale, 2)[:, None], np.r_[100.-level, loss]*np.tile(scale, 2))[0]
    levels = 100.-durations(starts) @ rates
    # If no late-age decline is identified, use the pooled rate beyond t3.
    tail = rates[-1] or np.average(loss, weights=mass)
    if levels[-1] <= 30:
        raise ValueError("Estimated curve reached its floor before the last age bracket")
    t4 = starts[-1]+(levels[-1]-30.)/tail if tail else ages[-1]+1.
    return {
        "modified_s_age": dict(a0=a0, a1=a1),
        "exponential_age": dict(a0=e0, a1=e1),
        "piecewise_age": dict(times=[*starts, t4], levels=[*levels, 30. if tail else levels[-1]]),
        "sun_s_curve": dict(alpha=np.exp(log_alpha), beta=beta),
    }


def _curve_paths(history, roster, query, steps):
    """Use the same retained pairs and project legacy weights for every curve family."""
    keys = KEYS+["as_of_year"]
    training = roster.loc[roster.partition.ne("prob"), keys+["retained"]].copy()
    retention = training.groupby("as_of_year").retained.transform("mean")
    training["weight"] = 1/retention.clip(lower=V31["markov"]["propensity_floor"])
    pairs = history.merge(training[training.retained], on=keys, validate="1:1")
    paths, fitted = {}, {}
    for i in ACTIVE:
        x, y = i+"_t", f"target_{i}_t1"
        p = pairs.dropna(subset=[x, y, "service_age_years"])
        age, a, b = (p[c].to_numpy(float) for c in ("service_age_years", x, y))
        w = p.weight.to_numpy(float) if i == PCI else np.ones(len(p))
        params = fit_age_curves(age, a, b, w)
        fitted[i] = dict(n=len(p), min_age=age.min(), max_age=age.max(), **params)
        base = query[x].to_numpy(float)[:, None]
        for kind in LEGACY:
            fit = legacy.calibrate(kind, a, b, w)
            label = "legacy_decay_"+kind
            fitted[i][label] = fit
            paths.setdefault(label, {})[i] = legacy.curve(kind, base, steps, fit)
        for kind, fit in params.items():
            current_age = query.service_age_years.to_numpy(float)[:, None]
            paths.setdefault("appendix_c_"+kind, {})[i] = anchored_curve(kind, base, current_age, steps, fit)
    paths["persistence"] = {i: np.broadcast_to(query[i+"_t"].to_numpy(float)[:, None],
                                                (len(query), len(steps))) for i in ACTIVE}
    for path in paths.values():
        path["pbi"] = np.broadcast_to(query.pbi_t.to_numpy(float)[:, None], path[PCI].shape)
        for i in SUBINDICES[1:]:
            path[i] = np.where(query.input_mode.eq("full_5").to_numpy()[:, None], path[i], np.nan)
        path["pqi"] = sum(path[i]*query[w].to_numpy(float)[:, None]
                          for i, w in zip(SUBINDICES, WEIGHTS, strict=True))
    return paths, fitted


def _aligned(frame, query, steps, fields):
    """Long forecast to (origin segment, horizon), with explicit one-to-one keys."""
    origin = int(query.as_of_year.iloc[0])
    if (not frame.trained_through.le(origin).all() or not frame.as_of_year.eq(origin).all()
            or not frame.target_year.eq(frame.as_of_year+frame.horizon).all()):
        raise ValueError("Invalid prediction cutoff or horizon")
    columns = KEYS + (["source_record_id"] if "source_record_id" in frame else [])
    keys = query[columns].reset_index(drop=True).merge(pd.DataFrame({"horizon": steps}), how="cross")
    paired = keys.merge(frame, on=columns+["horizon"], how="left", validate="1:1", indicator=True)
    if not paired._merge.eq("both").all():
        raise ValueError("Missing matched forecast")
    return {k: paired[k].to_numpy(float).reshape(len(query), len(steps)) for k in fields}


def _rollouts(history, query, arch, steps):
    """No evaluator target columns are available at the query interface."""
    from .mechanistic_decay import MODEL, fit_mechanistic

    origin = int(query.as_of_year.iloc[0])
    require_history(history, origin)
    if not query.as_of_year.eq(origin).all() or list(query) != feature_columns(query):
        raise ValueError("Expected one origin without outcomes")
    roster = risk_roster(history, origin)
    curves, fits = _curve_paths(history, roster, query, steps)
    paths = {(name, "fixed"): (path, None) for name, path in curves.items()}
    cfg = {**V31, "markov": {**V31["markov"], "horizons": len(steps), "growth": SCENARIOS}}
    # v3.2 also archived an unconstrained legacy chain. Here we explicitly
    # refit the natural v3.1 chain with its patch censoring at each origin.
    markov, _ = forecast_envelope(roster, query, cutoff=origin, cfg=cfg, natural=True)
    fitted = fit_mechanistic(history, cutoff=origin, methods=("stabilized_ipcw",))
    for scenario, growth in SCENARIOS.items():
        chain = _aligned(markov[markov.scenario.eq(scenario)], query, steps, ["pci_stabilized_ipcw"])
        paths["markov_5yr_v2_1", scenario] = ({PCI: chain["pci_stabilized_ipcw"]}, None)
        pred = fitted.predict(query, horizon=len(steps), growth=growth)
        paths[MODEL, scenario] = (_aligned(pred, query, steps, [*ACTIVE, "pqi"]), None)
    archive = _aligned(arch, query, steps, ["y_mean", "y_q50"])
    paths["prediction_v3_2", "medium"] = ({PCI: archive["y_mean"]}, archive["y_q50"])
    return paths, fits


def _score(panel, query, paths, steps):
    """Endpoint matching does not require an uninterrupted run of intermediate observations."""
    origin = int(query.as_of_year.iloc[0])
    records = []
    for j, h in enumerate(steps):
        year = int(origin+h)
        endpoint = panel.loc[panel.after_eval_year.eq(year) & ~panel.guangyun_2020_2025_duplicate_flag]
        truth = query[KEYS].merge(endpoint[KEYS+[f"target_{i}_t1" for i in (*ACTIVE, "pqi")]],
                                  on=KEYS, how="left", validate="1:1")
        for i in (*ACTIVE, "pqi"):
            base = query[i+"_t"].to_numpy(float)
            y = truth[f"target_{i}_t1"].to_numpy(float)
            eligible = np.isfinite(base+y)
            if i != PCI:
                eligible &= query.input_mode.eq("full_5").to_numpy()
            for (model, scenario), (values, q50) in paths.items():
                if i not in values:
                    continue
                level = values[i][:, j]
                prev = base if not j else values[i][:, j-1]
                center = level if q50 is None else q50[:, j]
                if not np.isfinite((level+prev+center)[eligible]).all():
                    raise ValueError("A required forecast is missing on the common evaluation cohort")
                error = (level-y)[eligible]
                records.append(dict(
                    model=model, scenario=scenario, indicator=i, as_of_year=origin, trained_through=origin,
                    target_year=year, horizon=int(h), n=int(eligible.sum()),
                    regime_tag=CFG["regime"] if year == LAST_YEAR else "forward_validation",
                    l1_head="y_q50" if q50 is not None else "point_path",
                    mae=np.abs((center-y)[eligible]).mean(), rmse=np.sqrt((error**2).mean()),
                    bias=error.mean(), point_mae=np.abs(error).mean(),
                    monotonic_violations=int(((level-prev)[eligible] > 1e-9).sum()), **META))
    return records


def run_benchmark(panel=None):
    """Compare nine origin/endpoint pairs. Past labels fit the models, later labels only score."""
    panel = load_panel() if panel is None else panel
    archive = pd.read_parquet(ROOT / "data/prediction_v3_2/forward_predictions.parquet",
        filters=[("model", "=", "ipcw_p99"), ("scenario", "=", "medium"), ("as_of_year", "in", list(ORIGINS))],
        columns=[*KEYS, "source_record_id", "as_of_year", "target_year", "trained_through",
                 "horizon", "traffic_growth", "y_mean", "y_q50"])
    if not archive.traffic_growth.eq(SCENARIOS["medium"]).all():
        raise ValueError("Unexpected v3.2 traffic scenario")
    records, fits, cohorts = [], {}, {}
    for origin in ORIGINS:
        history = panel.loc[panel.after_eval_year.le(origin)]
        query = panel.loc[panel.as_of_year.eq(origin), feature_columns(panel)]
        steps = np.arange(1, LAST_YEAR-origin+1)
        arch = archive[archive.as_of_year.eq(origin)]
        paths, fits[str(origin)] = _rollouts(history, query, arch, steps)
        cohorts[str(origin)] = dict(contemporaneous_origins=arch.segment_id.nunique(), features=len(query),
                                    training_rows=len(history), latest_label=int(history.after_eval_year.max()))
        records.extend(_score(panel, query, paths, steps))
    summaries = pd.DataFrame(records)
    metadata = dict(
        **META, cohorts=cohorts, curve_fits=fits,
        source="JTG 5421-2018 Appendix C.2.4(2), C.2.5 (PDF pp.42–43). Sun is an external comparator.",
        limits="C.2.5 PDF p.43 (printed p.37) permits max 98–100 and min 30–40 absent local references. "
               "Use 100/30 for modified S and piecewise, exponential initial level fitted in [98,100].",
        piecewise="Printed bracket 2 repeats bracket 1. Use continuous knots at distinct age quartiles "
                  "and the age reaching 30. Fitted knot ages and Sun scales beyond observed support are extrapolations.",
        fitting="Weighted level and nonnegative one-year loss squares on retained non-probability blocks. "
                "Conditional forecast x + f(T+h) - f(T). PBI held constant in PQI synthesis.",
        evaluation="Clean observed endpoints only, including unknown treatment history. No intermediate-label filter. "
                   "All origin PCI rows, other outcomes conditional on full_5. Positive bias = forecast above observation.",
        archive="v3.2 ipcw_p99 selected in selection_lock.json before scoring. Already unsealed 2025 is exploratory. "
                "Only medium growth is archived. y_q50 for MAE, y_mean for RMSE, bias, point_mae and increases. "
                "Observed-score rises do not imply latent recovery.",
        scenarios=dict(fixed="no traffic term", **SCENARIOS),
        monotonic_violations="Count Yhat(h)>Yhat(h-1)+1e-9 on scored units, starting from the measured origin.",
        results=records)
    return summaries, metadata


def save_benchmark(output: Path = OUTPUT):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    csv, report = output/"appendix_summary.csv", output/"appendix_summary.json"
    if csv.exists() or report.exists():
        raise FileExistsError("Choose an unused benchmark directory")
    summary, metadata = run_benchmark()
    summary.to_csv(csv, index=False, mode="x")
    with report.open("x", encoding="utf-8") as stream:
        json.dump(metadata, stream, ensure_ascii=False, allow_nan=False, indent=2)
    return summary


if __name__ == "__main__":
    print(save_benchmark().groupby(["model", "scenario"]).monotonic_violations.sum())
