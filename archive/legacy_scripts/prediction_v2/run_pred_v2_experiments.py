"""Run three origins, held-route refits, paired robustness checks and CPU replay."""
import json
import pickle
import time


import numpy as np
import pandas as pd
import torch

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.prediction_v2 import ROOT, DATA, OUT, CFG, META
from pavement_knowledge.prediction_v2.panel_v2 import add_priors
from pavement_knowledge.prediction_v2.models_v2 import (
    MAIN, ALIGNED, PERSIST, STAGES, LOSSES, SUBINDICES, PCI, TwoStageFullScoreGBDT, RiskWarningModel,
    ResidualGBDT, point_frame, forecast_bundle,
)
from pavement_knowledge.prediction_v2.neural import train_neural, NEURAL
from pavement_knowledge.prediction_v2.conformal_v2 import StratifiedConformal
from pavement_knowledge.prediction_v2.evaluation import (
    compare, risk_metrics, interval_metrics, sensitivity, loro_summary,
)


def splits(history):
    return tuple(history[history.partition == part] for part in ("fit", "prob", "interval"))


def identify(rows, pred, model):
    keys = ["as_of_year", "after_eval_year", "panel_row_id", "segment_id", "route_id", "spatial_block_id",
            "target_pci_standard_t1", "eval_only_is_natural_regime"]
    if "pqi_risk_status" not in pred:
        pred = pred.assign(pqi_risk_status=np.where(rows.input_mode.eq("pci_fallback"),
                                                   "unavailable_pci_only", "not_estimated"))
    return rows[keys].join(pred).assign(model=model)


def persistence(rows):
    return point_frame(rows, {i: rows[i+"_t"].to_numpy(float) for i in SUBINDICES})


def run_loro(panel, cases):
    results = []
    dev = panel[panel.as_of_year < 2024]
    for route in sorted(panel.route_id.unique()):
        print("LORO", route, flush=True)
        train = dev[(dev.route_id != route) & dev.partition.ne("interval")].copy()
        score = panel[(panel.route_id == route) & (panel.as_of_year == 2024)]
        # Score rows already exclude their own route. Rebuild every training and Platt prior without it.
        priors = add_priors(train, dev, cases, held_route=route)
        train = train.drop(columns=priors.columns).join(priors)
        fit, prob, _ = splits(train)
        assert not (set(fit.route_id) | set(prob.route_id)) & {route}
        for name in (PERSIST, ALIGNED, MAIN):
            if name == PERSIST:
                pred = persistence(score)[["pci_standard_forecast", "prediction_mode", "regime_tag", *META]]
            else:
                model = TwoStageFullScoreGBDT(STAGES[name]).fit(fit, prob, [PCI], diagnostics=False)
                pred = model.predict(score)
            results.append(identify(score, pred, name))
    predictions = pd.concat(results, ignore_index=True)
    predictions.to_parquet(OUT/"loro_predictions.parquet", index=False, compression="zstd")
    loro_summary(predictions).to_csv(OUT/"pred_v2_loro_comparison.csv", index=False)


def save_csv(name, records):
    pd.DataFrame(records).assign(**META).to_csv(OUT/f"pred_v2_{name}.csv", index=False)


def operational(bundle, score, predicted):
    path = OUT/"runtime_v2_bundle_2024.pkl"
    path.write_bytes(pickle.dumps(bundle, protocol=5))
    loaded = pickle.loads(path.read_bytes())
    replay = forecast_bundle(loaded, score)
    pd.testing.assert_frame_equal(predicted, replay, check_exact=False, atol=1e-7, rtol=1e-7)
    snapshot = pd.read_parquet(DATA/"operational_features_2025.parquet")
    pred = forecast_bundle(loaded, snapshot)
    snapshot.drop(columns=snapshot.columns.intersection(pred.columns)).join(pred).to_parquet(
        DATA/"operational_2025_v2.parquet", index=False, compression="zstd")


def main():
    start = time.monotonic()
    if not verify_all_protected_manifests(ROOT)["all_intact"]:
        raise RuntimeError("Protected input drift")
    panel_doc = json.loads((DATA/"panel_manifest_v2.json").read_text())
    for path, digest in panel_doc["sha256"].items():
        if sha256(ROOT/path) != digest:
            raise RuntimeError(f"Rebuild v2 panel before running, changed input {path}")
    OUT.mkdir(parents=True, exist_ok=True)
    panel = pd.read_parquet(DATA/"asphalt_panel_v2.parquet")
    cases = pd.read_parquet(DATA/"p6_registry.parquet")
    torch.set_num_threads(4)
    torch.use_deterministic_algorithms(True)
    device = CFG["neural"]["device"] if torch.backends.mps.is_available() else "cpu"
    performance, ablations, risks, coverage, predictions, devices, diagnostics = [], [], [], [], [], [], []
    # Seed the forward calibration with an actual 2020→21 fit, forecasting 2021→22.
    initial = min(CFG["origins"])-1
    fit, prob, interval = splits(panel[panel.after_eval_year <= initial])
    seed = TwoStageFullScoreGBDT().fit(fit, prob, diagnostics=False)
    previous = StratifiedConformal(seed).fit(fit, interval, prob.spatial_block_id)
    forward, spatial, pooled = [], [], []
    for year in CFG["origins"]:
        print("Origin", year, flush=True)
        fit, prob, interval = splits(panel[panel.after_eval_year <= year])
        score = panel[panel.as_of_year == year]
        forecasts = {PERSIST: persistence(score)}
        for name, loss in LOSSES.items():
            forecasts[name] = ResidualGBDT(loss).fit(fit).predict(score)
        for name, columns in STAGES.items():
            model = TwoStageFullScoreGBDT(columns).fit(fit, prob, diagnostics=name == MAIN)
            forecasts[name] = model.predict(score)
        risk = RiskWarningModel().fit(fit, prob)
        conformal = StratifiedConformal(model).fit(fit, interval, prob.spatial_block_id)
        spatial.extend(interval_metrics(score, conformal.predict(score), year))
        past = interval[interval.as_of_year == year-1]
        forward.append(previous.scores(past))
        conformal.calibrate(pd.concat(forward, ignore_index=True))
        pooled.extend(interval_metrics(score, conformal.predict(score), year))
        # A single previous origin avoids mixing early one-year training errors into mature strata.
        history = pd.concat(forward, ignore_index=True)
        latest = history.groupby(["mode", "history"]).as_of_year.transform("max")
        conformal.calibrate(history[history.as_of_year == latest])
        previous = conformal
        bundle = dict(trained_through=year, model=model, risk=risk, conformal=conformal, **META)
        detailed = forecast_bundle(bundle, score)
        risks.extend(risk_metrics(score, detailed, year))
        coverage.extend(interval_metrics(score, detailed, year))
        natural = score.eval_only_is_natural_regime
        for label, sign in [("degrade", -1), ("recover", 1)]:
            observed = (sign*score.target_delta_pci_standard[natural] > 2)
            p = detailed["p_"+label][natural]
            diagnostics.append(dict(as_of_year=year, regime_tag=score.regime_tag.iloc[0], event=label, n=len(p),
                                    observed=observed.mean(), probability=p.mean(), brier=((p-observed)**2).mean()))
        for stage, name in enumerate(NEURAL):
            try:
                pred, net, features, diff = train_neural(fit, score, stage, device)
            except (RuntimeError, NotImplementedError) as exc:
                if device == "cpu":
                    raise
                print("MPS fallback", exc, flush=True)
                device = "cpu"
                pred, net, features, diff = train_neural(fit, score, stage, device)
            forecasts[name] = pred
            devices.append(dict(year=year, model=name, device=device, cpu_max_diff=diff,
                                regime_tag=score.regime_tag.iloc[0]))
        comparison, delta = compare(score, forecasts, year)
        performance.extend(comparison)
        ablations.extend(delta)
        for name, pred in forecasts.items():
            predictions.append(identify(score, detailed if name == MAIN else pred, name))
        if year == 2024:
            bundle.update(neural=net, neural_features=features)
            operational(bundle, score, detailed)
            samples, bootstrap = sensitivity(score, forecasts)
            save_csv("guangyun_sensitivity", samples)
            # Preserve the prefixed release filename alongside the requested standalone CSV.
            (OUT/"guangyun_sensitivity.csv").write_bytes((OUT/"pred_v2_guangyun_sensitivity.csv").read_bytes())
            save_csv("bootstrap", bootstrap)
        print(f"Completed {year} in {time.monotonic()-start:.1f}s cumulative", flush=True)
    for name, records in [("model_comparison", performance), ("k1_k4_ablation", ablations),
                          ("risk_warning_metrics", risks), ("conformal_tail_joint", coverage),
                          ("conformal_spatial_only", spatial), ("conformal_forward_pooled", pooled), ("mixture_diagnostics", diagnostics)]:
        save_csv(name, records)
    pd.concat(predictions, ignore_index=True).to_parquet(OUT/"predictions.parquet", index=False, compression="zstd")
    pd.concat(forward, ignore_index=True).assign(**META, regime_tag="rolling_historical").to_parquet(
        OUT/"forward_calibration_scores.parquet", index=False)
    run_loro(panel, cases)
    from pavement_knowledge.prediction_v2.report import finalize
    finalize(devices, time.monotonic()-start)


if __name__ == "__main__":
    main()
