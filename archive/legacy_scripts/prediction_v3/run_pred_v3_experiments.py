"""Phase 2b. Lock the model and calibration before loading endpoint labels."""
from collections import defaultdict
from pathlib import Path
import json
import pickle
import time

import numpy as np
import pandas as pd

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction_v2.models_v2 import MAIN, ALIGNED, STAGES, PCI, PERSIST, RiskWarningModel
from pavement_knowledge.prediction_v2.panel_v2 import add_priors
from pavement_knowledge.prediction_v3 import CFG, CONFIG, ROOT, DATA_V2, OUT_V2, DATA_V3, OUT, META, POST, regime, verify_inputs
from pavement_knowledge.prediction_v3.three_state_model import ZeroInflatedThreeStateModel, forecast_bundle
from pavement_knowledge.prediction_v3.asymmetric_cqr import MODES, AsymmetricJointCQR
from pavement_knowledge.prediction_v3.evaluation_v3 import (
    align_v2, equal_width_coverage_curve, historical_selection, interval_metrics, persistence_intervals,
    point_metrics, quantile_metrics, risk_metrics, sensitivity, split_history,
)

MODELS = {"ThreeState-K1": STAGES[ALIGNED], "ThreeState-K1+K2abcd": STAGES[MAIN]}
WEIGHTED = "forward_nexcp_weighted"
KEYS = ["as_of_year", "after_eval_year", "panel_row_id", "segment_id", "route_id", "spatial_block_id",
        "input_mode", "target_pci_standard_t1", "pci_standard_t"]


def cqr(model, split, gamma):
    return AsymmetricJointCQR(model, CFG["alpha"], *CFG["alpha_splits"][split], gamma, CFG["min_group_neff"])


def append(table, records, year, **extra):
    table.extend(dict(**r, **extra, as_of_year=year, regime_tag=regime(year), **META) for r in records)


def save(name, rows):
    pd.DataFrame(rows).to_csv(OUT/f"{name}.csv", index=False)


def run_loro(dev, score):
    cases = pd.read_parquet(DATA_V2/"p6_registry.parquet")
    assert np.array_equal(dev.panel_row_id, np.arange(len(dev)))
    v2 = pd.read_parquet(OUT_V2/"loro_predictions.parquet", filters=[("model", "in", [PERSIST, MAIN])])
    result = []
    for name in (PERSIST, MAIN):
        base = align_v2(score, v2, name)
        result.append(score[KEYS].assign(model=name, estimator="released", prediction=base.pci_standard_forecast))
    routes = sorted(score.route_id.unique())
    assert len(routes) == 7
    for route in routes:
        print("LORO", route, flush=True)
        training = dev[dev.route_id.ne(route) & dev.partition.ne("interval")]
        test = score[score.route_id == route]
        # add_priors indexes donor arrays by original panel_row_id. Keep the contiguous dev prefix.
        query = pd.concat([training, test])
        priors = add_priors(query, dev, cases, held_route=route)
        ids = priors.k2c_ref_row_ids.explode().dropna().unique().astype(int)
        assert not dev.iloc[ids].route_id.eq(route).any()
        held_cases = set(cases.loc[cases.route_id == route, "case_id"])
        for col in ("k2d_ref_case_ids", "k2d_global_case_ids"):
            assert held_cases.isdisjoint(priors[col].explode().dropna())
        query = query.drop(columns=priors.columns).join(priors)
        training, test = query.loc[training.index], query.loc[test.index]
        fit, prob = (training[training.partition == k] for k in ("fit", "prob"))
        assert route not in set(training.route_id) and training.after_eval_year.le(2024).all()
        for name, columns in MODELS.items():
            m = ZeroInflatedThreeStateModel(columns, CFG).fit(fit, prob, [PCI])
            pred = m.predict(test)
            for kind in ("mean", "median"):
                result.append(test[KEYS].assign(model=name, estimator=kind, prediction=pred[f"{PCI}_{kind}_forecast"]))
    data = pd.concat(result, ignore_index=True).assign(**META, regime_tag=POST)
    data.to_parquet(OUT/"loro_predictions.parquet", compression="zstd", index=False)
    records = []
    for (name, kind), frame in data.groupby(["model", "estimator"]):
        assert frame.panel_row_id.is_unique and len(frame) == len(score)
        by_route = []
        for route, part in [*frame.groupby("route_id"), ("micro", frame)]:
            error = part.prediction-part.target_pci_standard_t1
            row = dict(route_id=route, n=len(part), mae=abs(error).mean(), rmse=np.sqrt((error**2).mean()))
            by_route.append(row)
        macro = pd.DataFrame(by_route[:-1])[["mae", "rmse"]].mean().to_dict()
        append(records, by_route+[dict(route_id="macro", n=len(routes), **macro)], 2024, model=name, estimator=kind)
    save("loro_comparison", records)


def operational(panel, previous, forward, lock):
    fit, prob, interval = split_history(panel, 2025)
    name = lock["model"]
    model = ZeroInflatedThreeStateModel(MODELS[name], CFG).fit(fit, prob)
    split, gamma = lock["alpha_split"], lock["gamma"]
    past = interval[interval.as_of_year == 2024]
    scores = [*forward[name, split], cqr(previous[name], split, gamma).scores(past)]
    conformal = cqr(model, split, gamma).fit_bins(prob, 2025).calibrate(pd.concat(scores), lock["calibration"])
    bundle = dict(model=model, risk=RiskWarningModel().fit(fit, prob), conformal=conformal,
                  trained_through=2025, name=name, selection=lock, **META)
    snapshot = pd.read_parquet(DATA_V2/"operational_features_2025.parquet")
    pred = forecast_bundle(bundle, snapshot)
    path = OUT/"runtime_v3_bundle_2025.pkl"
    path.write_bytes(pickle.dumps(bundle, protocol=5))
    replay = forecast_bundle(pickle.loads(path.read_bytes()), snapshot)
    pd.testing.assert_frame_equal(pred, replay, check_exact=False, atol=1e-7, rtol=0)
    keys = ["segment_id", "route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
            "source_record_id", "spatial_block_id", "input_mode", "as_of_year", "pci_standard_t"]
    snapshot[keys].join(pred).to_parquet(
        DATA_V3/"operational_2025_v3.parquet", index=False, compression="zstd")
    return len(pred)


def main():
    start = time.monotonic()
    integrity = verify_inputs()
    OUT.mkdir(parents=True, exist_ok=True)
    DATA_V3.mkdir(parents=True, exist_ok=True)
    path = DATA_V2/"asphalt_panel_v2.parquet"
    dev = pd.read_parquet(path, filters=[("after_eval_year", "<=", 2024)])
    tables, forward, previous = defaultdict(list), defaultdict(list), {}
    cached, predictions, archived, lock = [], [], [], None
    fit, prob, _ = split_history(dev, 2021)
    for name, columns in MODELS.items():
        previous[name] = ZeroInflatedThreeStateModel(columns, CFG).fit(fit, prob)
        append(tables["branches"], [dict(indicator=i, **v) for i, v in previous[name].diagnostics.items()],
               2021, model=name)
    for year in CFG["origins"]:
        print("Origin", year, flush=True)
        if year == 2024:
            ranking = historical_selection(tables["calibration_sensitivity"], MODELS)
            save("selection_history", ranking.assign(regime_tag=regime(2023), **META))
            winner = ranking.iloc[0]
            lock = dict(origins=[2022, 2023], model=winner.model, calibration=winner.calibration,
                        alpha_split=winner.alpha_split, gamma=float(winner.gamma),
                        mean_coverage=float(winner.mean_coverage), mean_winkler=float(winner.mean_winkler),
                        criterion="mean coverage >= 0.78 then minimum mean Winkler, else minimum shortfall; four equal cells",
                        config_sha256=sha256(CONFIG), history_sha256=sha256(OUT/"selection_history.csv"))
            (OUT/"selection_lock.json").write_text(json.dumps(lock, indent=2))
            print("Locked", lock, flush=True)
            score = pd.read_parquet(path, filters=[("as_of_year", "=", year)]).set_index("panel_row_id", drop=False)
        else:
            score = dev[dev.as_of_year == year]
        assert score.index.equals(pd.Index(score.panel_row_id))
        fit, prob, interval = split_history(dev, year)
        past = interval[interval.as_of_year == year-1]
        append(tables["partitions"], [dict(partition=k, n=len(d), blocks=d.spatial_block_id.nunique(),
                                            latest_target=d.after_eval_year.max())
                                      for k, d in zip(("fit", "prob", "interval"), (fit, prob, interval))], year)
        v2 = pd.read_parquet(OUT_V2/"predictions.parquet",
                             filters=[("as_of_year", "=", year), ("model", "in", [PERSIST, MAIN])])
        baselines = {PERSIST: persistence_intervals(interval, score, align_v2(score, v2, PERSIST)),
                     MAIN: align_v2(score, v2, MAIN)}
        for name, frame in baselines.items():
            append(tables["interval_comparison"], interval_metrics(score, frame), year, model=name)
        direct = RiskWarningModel().fit(fit, prob).predict(score)
        points = {}
        for name, columns in MODELS.items():
            model = ZeroInflatedThreeStateModel(columns, CFG).fit(fit, prob)
            append(tables["branches"], [dict(indicator=i, **v) for i, v in model.diagnostics.items()], year, model=name)
            point = points[name] = model.predict(score)
            prior, held, bin_point = previous[name].predict(past), model.predict(interval), model.predict(prob)
            candidates = {}
            for split in CFG["alpha_splits"]:
                old = cqr(previous[name], split, 1.).scores(past, prior)
                forward[name, split].append(old)
                archived.append(old.assign(model=name, alpha_split=split, regime_tag=regime(year-1), **META))
                history = pd.concat(forward[name, split])
                spatial = cqr(model, split, 1.).scores(interval, held)
                for mode in MODES:
                    for gamma in CFG["gammas"] if mode == WEIGHTED else [1.]:
                        cal = cqr(model, split, gamma).fit_bins(prob, year, bin_point)
                        cal.calibrate(spatial if mode == "spatial_held_block" else history, mode)
                        bounds = cal.predict(score, point)
                        append(tables["calibration_sensitivity"], interval_metrics(score, bounds), year, model=name,
                               calibration=mode, alpha_split=split, gamma=gamma)
                        if mode in ("forward_pooled", WEIGHTED):
                            candidates[mode, split, gamma] = cal
            previous[name] = model
            cached.append((year, score, name, point, candidates, direct, baselines))
        forecasts = {**baselines, **points}
        append(tables["model_comparison"], point_metrics(score, forecasts), year)
        append(tables["quantile_scores"], quantile_metrics(score, forecasts), year)
        append(tables["risk_warning"], risk_metrics(score, points, direct), year)
        print(f"Completed {year} at {time.monotonic()-start:.1f}s", flush=True)
    for year, rows, name, point, candidates, direct, baselines in cached:
        cal = candidates[lock["calibration"], lock["alpha_split"], lock["gamma"]]
        append(tables["risk_bins"], [dict(mode=mode, lower=cuts[0], upper=cuts[1], source="prob")
                                     for mode, cuts in cal.cuts.items()], year, model=name)
        bounds = cal.predict(rows, point)
        pred = point.join(bounds)
        pred = pred.join(direct.drop(columns=direct.columns.intersection(pred.columns)))
        spec = dict(model=name, gamma=cal.gamma, alpha_split=lock["alpha_split"], calibration=lock["calibration"])
        append(tables["interval_comparison"], interval_metrics(rows, bounds), year, **spec)
        predictions.append(rows[KEYS].join(pred).assign(**spec))
        if year == 2024:
            baselines[name] = pred
    append(tables["equal_width"], equal_width_coverage_curve(score, baselines, lock["model"]), 2024,
           reference=lock["model"])
    samples, bootstrap = sensitivity(score, baselines)
    append(tables["guangyun_sensitivity"], samples, 2024)
    append(tables["bootstrap"], bootstrap, 2024)
    for name, records in tables.items():
        save(name, records)
    pd.concat(predictions, ignore_index=True).to_parquet(OUT/"predictions.parquet", index=False, compression="zstd")
    pd.concat(archived, ignore_index=True).to_parquet(OUT/"forward_calibration_scores.parquet", index=False)
    panel = pd.concat([dev, score], ignore_index=True)
    n = operational(panel, previous, forward, lock)
    run_loro(dev, score)
    assert integrity == verify_inputs()
    assert sha256(OUT/"selection_history.csv") == lock["history_sha256"]
    assert json.loads((OUT/"selection_lock.json").read_text()) == lock
    from pavement_knowledge.prediction_v3.evaluation_v3 import write_report
    elapsed = time.monotonic()-start
    write_report(lock, elapsed, n, integrity)
    files = [CONFIG, Path(__file__), *sorted((ROOT/"src/pavement_knowledge/prediction_v3").glob("*.py")),
             DATA_V3/"operational_2025_v3.parquet", *sorted(p for p in OUT.iterdir()
             if p.is_file() and p.name != "manifest.json" and not p.name.startswith("."))]
    (OUT/"manifest.json").write_text(json.dumps({str(p.resolve().relative_to(ROOT)): sha256(p) for p in files}, indent=2))
    print(f"Verified {n} operational rows, total {time.monotonic()-start:.2f}s", flush=True)


if __name__ == "__main__":
    main()
