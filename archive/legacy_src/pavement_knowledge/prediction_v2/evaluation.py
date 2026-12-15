"""Matched scoring populations, risk budgets, simultaneous coverage and paired bootstrap."""
import numpy as np
import pandas as pd
from sklearn.metrics import auc, average_precision_score, precision_recall_curve

from . import CFG, META, POST, regime
from .conformal_v2 import strata
from .models_v2 import PCI, PERSIST, INDICES, SUBINDICES, MAIN, STAGES
from .neural import NEURAL
from .panel_v2 import GY


def metrics(y, p):
    diff = p-y
    return dict(n=len(diff), mae=np.mean(abs(diff)), rmse=np.sqrt(np.mean(diff**2)), bias=np.mean(diff))


def cohorts(rows):
    yield "unified", np.ones(len(rows), bool)
    yield "full_5", rows.eval_target_full_5.to_numpy(bool)
    yield "pci_fallback", rows.input_mode.eq("pci_fallback").to_numpy(bool)


def compare(rows, forecasts, year):
    comparison, ablation = [], []
    for mode, mask in cohorts(rows):
        for i in INDICES if mode == "full_5" else [PCI]:
            y = rows[f"target_{i}_t1"].to_numpy(float)[mask]
            losses = {}
            for name, pred in forecasts.items():
                point = pred[i+"_forecast"].to_numpy()[mask]
                if not np.isfinite(y+point).all():
                    raise ValueError(f"Incomplete {mode} {i} forecast")
                stats = metrics(y, point)
                losses[name] = stats["mae"]
                info = dict(as_of_year=year, regime_tag=regime(year), mode=mode, indicator=i, model=name)
                if i == PCI and "prob_full_score" in pred:
                    prob = pred.prob_full_score.to_numpy()[mask]
                    info["full_score_brier"] = np.mean((prob-(y == 100))**2)
                    info["mean_prob_full_score"] = prob.mean()
                    info["full_score_rate"] = (y == 100).mean()
                comparison.append(dict(**info, **stats, delta_vs_persistence=stats["mae"]-losses[PERSIST]))
            for ladder, additions in [(list(STAGES), ["PlainTabular", "K1", "K2a", "K2b", "K2c", "K2d"]),
                                      (NEURAL, ["K3a", "K3b", "K3c", "K4"])]:
                for a, b, feature in zip(ladder, ladder[1:], additions):
                    ablation.append(dict(as_of_year=year, regime_tag=regime(year), mode=mode, indicator=i,
                                         added=feature, reference=a, model=b, n=len(y), mae=losses[b],
                                         delta_mae=losses[b]-losses[a]))
    return comparison, ablation


def risk_metrics(rows, risk, year):
    results = []
    for mode in ("full_5", "pci_fallback"):
        for i in (PCI, "pqi"):
            if mode == "pci_fallback" and i == "pqi":
                results.append(dict(as_of_year=year, regime_tag=regime(year), mode=mode, indicator=i,
                                    model="RiskWarningModel", n=0, positives=0, status="unavailable_pci_only"))
                continue
            y = rows[f"target_{i}_t1"].to_numpy(float)
            valid = rows.input_mode.eq(mode).to_numpy() & np.isfinite(y)
            prob = risk[f"prob_{i}_lt90"].to_numpy()[valid]
            cut = risk[f"{i}_risk_threshold"].to_numpy()[valid]
            truth = y[valid] < 90
            n, positives = len(prob), int(truth.sum())
            record = dict(as_of_year=year, regime_tag=regime(year), mode=mode, indicator=i,
                          model="RiskWarningModel", n=n, positives=positives,
                          status="observed" if n else "no_observed_target")
            if n:
                alarms = prob >= cut
                tp = int((alarms & truth).sum())
                record.update(threshold=cut[0], alerts=alarms.sum(), tp=tp, fp=alarms.sum()-tp,
                              brier=np.mean((prob-truth)**2), recall_at_05=(truth & (prob >= .5)).sum()/max(1, positives))
                if positives:
                    precision, recall, _ = precision_recall_curve(truth, prob)
                    record.update(pr_auc=auc(recall, precision), average_precision=average_precision_score(truth, prob),
                                  threshold_recall=tp/positives, f1=2*tp/(alarms.sum()+positives),
                                  precision=tp/max(1, alarms.sum()))
                    ranked = truth[np.argsort(-prob, kind="stable")]
                    for budget in (5, 10):
                        record[f"recall_top_{budget}pct"] = ranked[:int(np.ceil(n*budget/100))].sum()/positives
            results.append(record)
    return results


def interval_metrics(rows, interval, year):
    records = []
    low = rows.target_pci_standard_t1.to_numpy() < 90
    jump = abs(rows.target_delta_pci_standard.to_numpy()) >= 2
    groups = strata(rows)
    for mode, mask in cohorts(rows):
        if mode == "unified":
            continue
        regions = [(i, [i], "conformal") for i in (INDICES if mode == "full_5" else [PCI])]
        if mode == "full_5":
            regions += [("joint_5", SUBINDICES, "joint"), ("marginal_overlap_5", SUBINDICES, "conformal")]
        for name, indices, method in regions:
            lo, hi = [interval[[f"{i}_{method}_{s}" for i in indices]].to_numpy() for s in ("lo", "hi")]
            obs = rows[[f"target_{i}_t1" for i in indices]].to_numpy(float)
            hit = ((lo <= obs) & (obs <= hi)).all(axis=1)
            width = (hi-lo).mean(axis=1)
            subsets = [("all", "all", mask)]
            for (tier, history), pos in groups[mask].groupby(["tier", "history"]).groups.items():
                subsets.append((tier, history, rows.index.isin(pos)))
            for tier, history, use in subsets:
                records.append(dict(as_of_year=year, regime_tag=regime(year), model=MAIN, mode=mode,
                                    indicator=name, baseline_score_tier=tier, history_length_bucket=history,
                                    n=use.sum(), coverage=hit[use].mean(), mean_width=width[use].mean(),
                                    low_n=(use & low).sum(), jump_n=(use & jump).sum(),
                                    coverage_pci_lt90=hit[use & low].mean() if (use & low).any() else np.nan,
                                    coverage_abs_delta_ge2=hit[use & jump].mean() if (use & jump).any() else np.nan))
    return records


def sensitivity(rows, forecasts):
    """Compare the cleaned endpoint with two independent additional exclusions."""
    if (rows.route_id.eq(GY) & rows.eval_only_equal_non100).any():
        raise ValueError("Discard Guangyun duplicates before scoring")
    output, intervals = [], []
    y = rows.target_pci_standard_t1.to_numpy()
    errors = np.column_stack([pred.pci_standard_forecast.to_numpy()-y for pred in forecasts.values()])
    for sample, keep in [("all", np.ones(len(y), bool)), ("exclude_guangyun", rows.route_id.ne(GY).to_numpy()),
                         ("exclude_equal_non100", ~rows.eval_only_equal_non100.to_numpy(bool))]:
        for mode, mask in cohorts(rows):
            use = mask & keep
            for j, name in enumerate(forecasts):
                output.append(dict(regime_tag=POST, as_of_year=2024, model=name, sample=sample, mode=mode,
                                   **metrics(y[use], y[use]+errors[use, j])))
        for km in (1, 5, 10):
            keys = rows.route_id + "_" + (rows.start_stake_m//(1000*km)).astype(str)
            ids, unique = pd.factorize(keys[keep], sort=True)
            n = len(unique)
            rng = np.random.default_rng(CFG["seed"])
            weights = rng.multinomial(n, np.full(n, 1/n), size=CFG["bootstrap_resamples"]).astype(float)
            sizes = weights @ np.bincount(ids)
            for metric, vals in [("mae", abs(errors[keep])), ("rmse", errors[keep]**2)]:
                sums = np.zeros((n, vals.shape[1]))
                np.add.at(sums, ids, vals)
                sampled = (weights @ sums)/sizes[:, None]
                actual = vals.mean(axis=0)
                if metric == "rmse":
                    sampled, actual = np.sqrt(sampled), np.sqrt(actual)
                ci = np.quantile(sampled-sampled[:, :1], [0.025, 0.975], axis=0)
                for j, name in enumerate(forecasts):
                    if name != PERSIST:
                        intervals.append(dict(regime_tag=POST, as_of_year=2024, model=name, reference=PERSIST,
                                              sample=sample, metric=metric, block_km=km, blocks=n,
                                              delta=actual[j]-actual[0], ci_low=ci[0, j], ci_high=ci[1, j],
                                              resamples=len(weights), seed=CFG["seed"]))
    return output, intervals


def loro_summary(predictions):
    result = []
    for model, frame in predictions.groupby("model"):
        y, p = frame.target_pci_standard_t1, frame.pci_standard_forecast
        by_route = []
        for route, part in frame.groupby("route_id"):
            stats = metrics(part.target_pci_standard_t1, part.pci_standard_forecast)
            by_route.append(stats)
            result.append(dict(model=model, route_id=route, **stats))
        result.append(dict(model=model, route_id="micro", **metrics(y, p)))
        avg = pd.DataFrame(by_route).mean()
        result.append(dict(model=model, route_id="macro", n=len(by_route), mae=avg.mae, rmse=avg.rmse, bias=avg.bias))
    frame = pd.DataFrame(result)
    base = frame[frame.model == PERSIST].set_index("route_id").mae
    return frame.assign(as_of_year=2024, regime_tag=POST, delta_vs_persistence=frame.mae-frame.route_id.map(base),
                        **META)
