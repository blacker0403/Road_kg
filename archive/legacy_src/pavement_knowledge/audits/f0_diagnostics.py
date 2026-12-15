"""Post hoc diagnostics. All forecast scores come from frozen row-level archives."""

from itertools import combinations
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
import pandas as pd
from openpyxl import load_workbook
from sklearn.linear_model import LogisticRegression

from pavement_knowledge.prediction.models.markov_chain import baseline_column, encode_states, load_state_spaces

PCI = "pci_standard"
SUBINDICES = (PCI, "rqi", "rdi", "pbi", "sri")
GY = "G80_GUANGYUN"
PERSIST, TREE, NEURAL, HYBRID = "M0a-Persistence", "M1+K1", "M3-KG-STMTN", "M3+M1-Hybrid"
MODELS = (PERSIST, "M1-Base", TREE, "M2-MaskedGRU", NEURAL, HYBRID)
MC3 = "MC-3-CalibratedGBDT"
MAINT = "eval_only_has_t_or_t1_maint"
NATURAL = "eval_only_is_natural_regime"
SEED, REPEATS = 42, 2000


def ratio(num, den):
    return num / den if den else None


def workbook(path):
    with ZipFile(path) as archive:
        core = ElementTree.fromstring(archive.read("docProps/core.xml"))
    meta = {tag.tag.split("}")[-1]: tag.text for tag in core}
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet, = book.worksheets
        rows = sheet.values
        headers = [next(rows) for _ in range(5)]
        if headers[3][41] != "规范PCI" or headers[1][39] != "块状修补":
            raise ValueError(f"Unexpected PCI header in {path}")
        data, years = {}, set()
        for row in rows:
            key = row[9:15]  # route, surface, direction, lane, start, end
            if key in data or None in key:
                raise ValueError(f"Invalid raw interval {key}")
            years.add(row[2])
            data[key] = (row[41], row[17:40])  # AP, R:AN, preserving blanks
        meta.update(sheet_title=sheet.title, header_rows=headers, evaluation_years=sorted(years),
                    date_headers=[h for h in headers[0] if h and "日期" in str(h)], rows=len(data))
        return data, meta
    finally:
        book.close()


def duplicates(trajectories, raw_paths):
    wide = trajectories.pivot(index=["route_id", "segment_id"], columns="evaluation_year", values=PCI)
    rows = []
    for route, values in wide.groupby(level="route_id"):
        for y1, y2 in combinations(sorted(wide.columns), 2):
            matched = values[[y1, y2]].dropna()
            same = matched[y1].eq(matched[y2]) & matched[y1].lt(100)
            rows.append(dict(route_id=route, y1=y1, y2=y2, matched=len(matched),
                             exact_non100=int(same.sum()), mean_abs_diff=(matched[y1] - matched[y2]).abs().mean()))
    flagged = wide[wide[2020].eq(wide[2025]) & wide[2020].lt(100)]
    (a, meta_a), (b, meta_b) = map(workbook, raw_paths)
    common = a.keys() & b.keys()
    same = {k for k in common if a[k][0] == b[k][0] and a[k][0] < 100}
    directions = {"上行": "UP", "下行": "DOWN"}
    raw_keys = {(directions[k[2]], *k[3:]) for k in same}
    locations = trajectories.loc[trajectories.route_id.eq(GY) & trajectories.evaluation_year.eq(2020)
                                 & trajectories.segment_id.isin(flagged.index.get_level_values("segment_id")),
                                 ["direction_code", "lane_code", "start_stake_m", "end_stake_m"]]
    if raw_keys != set(locations.itertuples(index=False, name=None)):
        raise ValueError("Raw and trajectory non-100 matches differ by location")
    raw = dict(raw_matched=len(common), raw_non100=len(same),
               raw_r_an_exact=sum(a[k][1] == b[k][1] for k in same),
               raw_r_an_exact_including_full_marks=sum(a[k][1] == b[k][1] for k in common))
    table = pd.DataFrame(rows)
    focus = table.route_id.eq(GY) & table.y1.eq(2020) & table.y2.eq(2025)
    for col, value in raw.items():
        table.loc[focus, col] = value
    info = dict(**raw, workbooks={"2020": meta_a, "2025": meta_b},
                exact_by_route=flagged.groupby(level=0).size().to_dict(),
                trajectory_non100=int(table.loc[focus, "exact_non100"].item()))
    return table, flagged.index.get_level_values("segment_id"), info


def locked_rows(path, panel):
    cols = ["panel_row_id", "segment_id", "route_id", "spatial_block_id"]
    fields = [f"{i}_{s}" for i in (*SUBINDICES, "pqi") for s in ("forecast", "conformal_p10", "conformal_p90")]
    pred = pd.read_parquet(path, columns=cols + ["model", "prediction_mode", *fields])
    test = panel.loc[panel.split.eq("test")]
    joined = pred.merge(test, on=cols, validate="many_to_one")
    if (len(joined) != len(pred) or joined.duplicated(["model", "panel_row_id"]).any()
            or not joined.groupby("model").size().eq(len(test)).all()
            or not joined.prediction_mode.eq(joined.input_mode).all()):
        raise ValueError("Incomplete or misaligned S3 pairs")
    joined["error"] = joined.pci_standard_forecast - joined.target_pci_standard_t1
    return joined


def modes(rows):
    yield "unified", rows
    yield "full_5", rows.loc[rows.eval_target_full_5 & rows.input_mode.eq("full_5")]
    yield "pci_fallback", rows.loc[rows.input_mode.eq("pci_fallback")]


def sensitivity(locked, flagged):
    rows = []
    for model in MODELS:
        data = locked.loc[locked.model.eq(model)]
        for sample, group in [
            ("all", data), ("exclude_guangyun", data.loc[data.route_id.ne(GY)]),
            ("exclude_equal_non100", data.loc[~data.segment_id.isin(flagged)]),
        ]:
            for mode, sub in modes(group):
                rows.append(dict(sample=sample, model=model, mode=mode, n=len(sub),
                                 mae=sub.error.abs().mean(), rmse=np.sqrt(sub.error.pow(2).mean())))
    return pd.DataFrame(rows)


def paired_scores(rows, losses, km):
    """Micro CIs resample whole route/stake blocks. Route macro gives each route equal weight."""
    block = rows.spatial_block_id
    if km > 1:
        bucket = block.str.rsplit("_KM", n=1).str[-1].astype(int) // km
        block = rows.route_id + "_" + bucket.astype(str)
    codes, names = pd.factorize(block, sort=True)
    draws = np.random.default_rng(SEED).integers(len(names), size=(REPEATS, len(names)))
    denom = np.bincount(codes)[draws].sum(axis=1)
    result = dict(n=len(rows), routes=rows.route_id.nunique(), block_km=km, blocks=len(names),
                  seed=SEED, resamples=REPEATS)
    for metric, (model, ref) in losses.items():
        transform = np.sqrt if metric == "rmse" else np.asarray
        scores = []
        for label, values in (("model", model), ("persistence", ref)):
            sums = np.bincount(codes, weights=values)
            samples = transform(sums[draws].sum(axis=1) / denom)
            route = transform(pd.Series(np.asarray(values)).groupby(rows.route_id.to_numpy()).mean().to_numpy())
            micro = float(transform(np.mean(values)))
            result[f"{label}_{metric}"] = micro
            result[f"{label}_macro_{metric}"] = route.mean()
            scores.append((micro, route, samples))
        (a, ra, sa), (b, rb, sb) = scores
        result[f"delta_{metric}"] = a - b
        result[f"macro_delta_{metric}"] = (ra - rb).mean()
        result[f"route_wins_{metric}"] = int((ra < rb).sum())
        result[f"route_ties_{metric}"] = int((ra == rb).sum())
        result[f"{metric}_ci_low"], result[f"{metric}_ci_high"] = np.quantile(sa - sb, [.025, .975])
    return result


def multiscale(locked):
    records = []
    ref = locked.loc[locked.model.eq(PERSIST)].set_index("panel_row_id").error
    for model in (NEURAL, TREE, HYBRID):
        for mode, group in modes(locked.loc[locked.model.eq(model)]):
            err = group.error.to_numpy()
            baseline = ref.loc[group.panel_row_id].to_numpy()
            losses = {"mae": (abs(err), abs(baseline)), "rmse": (err**2, baseline**2)}
            for km in (1, 5, 10):
                records.append(dict(model=model, mode=mode, **paired_scores(group, losses, km)))
    return pd.DataFrame(records)


def markov_comparison(path, panel, config):
    specs = load_state_spaces(config)
    keys = ["panel_row_id", "segment_id", "route_id", "spatial_block_id"]
    cols = ["experiment", "fold", "indicator", "cohort", "horizon", "base_year", "observed_score",
            "observed_state", "row_abs_err", "row_rps"]
    traces = pd.read_parquet(path, columns=keys + cols, filters=[("model", "=", MC3)])
    baseline = panel[keys + ["as_of_year", *[baseline_column(panel, i) for i in specs]]]
    joined = traces.merge(baseline, on=keys, validate="many_to_one")
    if len(joined) != len(traces) or not joined.base_year.eq(joined.as_of_year).all():
        raise ValueError("Markov baseline mismatch")
    joined["experiment"] = joined.experiment.where(joined.experiment.eq("B"), joined.fold)
    groups = ["experiment", "cohort", "indicator", "horizon"]
    if joined.duplicated(groups + ["panel_row_id"]).any():
        raise ValueError("Duplicated evaluation row within Markov cohort")
    records = []
    for tags, group in joined.groupby(groups):
        exp, cohort, indicator, horizon = tags
        spec = specs[indicator]
        base = group[baseline_column(group, indicator)].to_numpy()
        obs = group.observed_score.to_numpy()
        state = encode_states(obs, spec)
        if not np.isfinite(base).all() or not np.array_equal(state, group.observed_state):
            raise ValueError("Invalid baseline score or ordered state encoding")
        # Two point-mass CDFs differ by one on exactly |i-j| of K-1 thresholds.
        group = group.assign(persist_rps=abs(encode_states(base, spec) - state) / (spec.n_states - 1),
                             persist_mae=abs(base - obs))
        for sample, sub in [("all", group), ("exclude_guangyun", group.loc[group.route_id.ne(GY)])]:
            losses = {"rps": (sub.row_rps, sub.persist_rps), "mae": (sub.row_abs_err, sub.persist_mae)}
            records.append(dict(experiment=exp, cohort=cohort, indicator=indicator, horizon=horizon,
                                model=MC3, sample=sample, **paired_scores(sub, losses, 1)))
    five = joined.loc[joined.experiment.eq("B") & joined.horizon.eq(5) & joined.indicator.eq(PCI)
                      & joined.cohort.eq("uncensored")]
    return pd.DataFrame(records), five.set_index("segment_id", verify_integrity=True).observed_score


def retention(trajectories, panel, five):
    """First exclusion along a path is absorbing. Keep endpoint availability separate."""
    roster = {year: group.set_index("segment_id", verify_integrity=True).pci_standard
              for year, group in trajectories.groupby("evaluation_year")}
    steps = {year: group.set_index("segment_id", verify_integrity=True)
             for year, group in panel.groupby("as_of_year")}
    records = []
    for year, initial in roster.items():
        live = pd.Series(True, index=initial.index)
        natural = live.copy()
        maintained, missing, unknown = (~live.copy() for _ in range(3))
        for h in range(1, max(roster) - year + 1):
            transitions = steps[year + h - 1]
            step = transitions[[MAINT, NATURAL]].reindex(initial.index)
            present = initial.index.isin(transitions.index)
            yes, no = (step[MAINT].eq(v).fillna(False) for v in (True, False))
            maintained |= live & yes
            missing |= live & ~present
            unknown |= live & present & ~(yes | no)
            live &= present & no
            natural &= present & step[NATURAL].eq(True).fillna(False)
            end = roster[year + h].reindex(initial.index)
            retained = live & end.notna()
            eligible = natural & end.notna()
            for label, mask in [("all", initial.notna()), ("pci_ge90", initial.ge(90)), ("pci_lt90", initial.lt(90))]:
                n = int(mask.sum())
                nr = int((mask & retained).sum())
                at_risk = mask & eligible & initial.lt(90)
                recovered = int((at_risk & end.ge(90)).sum())
                jumped = int((mask & eligible & (end - initial).round(10).gt(2)).sum())
                records.append(dict(
                    analysis="retention", base_year=year, horizon=h, stratum=label, baseline_n=n,
                    endpoint_n=(mask & end.notna()).sum(), endpoint_rate=ratio((mask & end.notna()).sum(), n),
                    retained_n=nr, retention_rate=ratio(nr, n), maintenance_n=(mask & maintained).sum(),
                    maintenance_rate=ratio((mask & maintained).sum(), n), missing_n=(mask & missing).sum(),
                    unknown_n=(mask & unknown).sum(), natural_n=(mask & eligible).sum(),
                    natural_low_n=at_risk.sum(), recovered_n=recovered, recovery_rate=ratio(recovered, at_risk.sum()),
                    jump_gt2_n=jumped, jump_gt2_rate=ratio(jumped, (mask & eligible).sum()),
                ))
            if year == 2020 and h == 5:
                pd.testing.assert_series_equal(end[retained].sort_index(), five.sort_index(), check_names=False)
                weights, fit = ipcw(steps[year].loc[initial.index], retained, end)
                records.extend(weights)
    return pd.DataFrame(records), fit


def ipcw(base, retained, end):
    """Single five-year retention probability from 2020 covariates only."""
    categorical = ["route_id", "direction_code", "lane_code", "input_mode"]
    x = pd.get_dummies(base[categorical], dtype=float)
    pci = base.pci_standard_t
    x["pci_z"] = (pci - pci.mean()) / pci.std(ddof=0)
    x["pci_lt90"] = pci.lt(90).astype(float)
    fit = LogisticRegression(C=1.0, solver="lbfgs", max_iter=1000, tol=1e-9).fit(x, retained)
    prob = fit.predict_proba(x)[:, 1]
    raw = 1 / prob[retained.to_numpy()]
    upper = np.quantile(raw, .99)
    warning = end[retained].lt(90).to_numpy()
    rows = []
    for method, w in [("unweighted", np.ones(len(raw))), ("ipcw", raw), ("ipcw_p99", np.minimum(raw, upper))]:
        rows.append(dict(analysis=method, base_year=2020, horizon=5, stratum="all",
                         baseline_n=len(base), retained_n=len(w), warning_n=int(warning.sum()),
                         weight_min=w.min(), weight_median=np.median(w), weight_p99=np.quantile(w, .99),
                         weight_max=w.max(), truncation_threshold=upper if method == "ipcw_p99" else None,
                         truncated_n=int((raw > w).sum()) if method == "ipcw_p99" else 0,
                         ess=w.sum()**2 / (w @ w), warning_rate=np.average(warning, weights=w)))
    return rows, dict(outcome="retained", C=fit.C, solver=fit.solver, intercept=fit.intercept_[0],
                      coefficients=dict(zip(x.columns, fit.coef_[0])), pci_mean=pci.mean(), pci_sd=pci.std(ddof=0),
                      probability_min=prob.min(), probability_max=prob.max())


def warnings_and_coverage(locked):
    rows = []
    for model, data in locked.groupby("model"):
        for mode, group in modes(data):
            low = group.target_pci_standard_t1.lt(90)
            jump = (group.target_pci_standard_t1 - group.pci_standard_t).abs().round(10).ge(2)
            joint = pd.Series(True, index=group.index)
            for ind in (*SUBINDICES, "pqi"):
                if ind not in (PCI, "pqi") and mode != "full_5":
                    continue
                actual = group[f"target_{ind}_t1"]
                point, lower, upper = (group[f"{ind}_{s}"] for s in ("forecast", "conformal_p10", "conformal_p90"))
                valid = actual.notna() & point.notna() & lower.notna() & upper.notna()
                covered = actual.between(lower, upper)
                if ind in SUBINDICES:
                    joint &= valid & covered
                n = int(valid.sum())
                common = dict(model=model, mode=mode, indicator=ind, n=n)
                if not n:
                    rows.append(dict(**common, method="unavailable"))
                    continue
                common.update(covered_n=int((covered & valid).sum()), coverage=covered[valid].mean(),
                              actual_pci_lt90_n=int((valid & low).sum()), coverage_pci_lt90=covered[valid & low].mean(),
                              abs_delta_ge2_n=int((valid & jump).sum()), coverage_abs_delta_ge2=covered[valid & jump].mean())
                if ind not in (PCI, "pqi"):
                    rows.append(dict(**common, method="interval"))
                    continue
                event = valid & actual.lt(90)
                positives = int(event.sum())
                for method, forecast in [("point", point), ("conformal_p10", lower)]:
                    flagged = valid & forecast.lt(90)
                    tp, alerts = int((flagged & event).sum()), int(flagged.sum())
                    rows.append(dict(**common, method=method, positives=positives, alerts=alerts, tp=tp,
                                     fp=alerts - tp, fn=positives - tp, workload=alerts / n,
                                     recall=ratio(tp, positives), precision=ratio(tp, alerts),
                                     f1=ratio(2 * tp, alerts + positives)))
            if mode == "full_5":
                rows.append(dict(model=model, mode=mode, indicator="joint_5", method="interval",
                                 n=len(group), covered_n=int(joint.sum()), coverage=joint.mean(),
                                 actual_pci_lt90_n=int(low.sum()), coverage_pci_lt90=joint[low].mean(),
                                 abs_delta_ge2_n=int(jump.sum()), coverage_abs_delta_ge2=joint[jump].mean()))
    return pd.DataFrame(rows)
