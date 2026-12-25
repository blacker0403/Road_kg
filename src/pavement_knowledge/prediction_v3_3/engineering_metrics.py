"""Post-unsealing engineering scores. None of the 2026 thresholds enter a fit."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import binomtest

from pavement_knowledge.core.forecast_primitives import StateSpaceSpec, encode_states
from pavement_knowledge.knowledge_v4_1 import load_config
from pavement_knowledge.knowledge_v4_1.network_adapter import matrix_state
from pavement_knowledge.thesis_evaluation_v3.ablation_stats import BlockSample

from . import CFG

GRADES = ("优", "良", "中", "次", "差")
GRADE_SOURCE = "JTG 5210-2018 表4.0.2 (PDF p.11)"
WINDOW_SOURCE = "JTG/T 5310-2026 §5.3.2 表5.3.2-1 (PDF p.19)"
MATRIX, = (m["rows"] for m in load_config()["matrix"]
           if m["pavement_type"] == "asphalt" and "expressway" in m["grades"])
WINDOW_INDICES = ("pci_standard", "rqi", "rdi", "sri")


def _scores(*vectors):
    arrays = [pd.array(v, dtype="Float64").to_numpy(float, na_value=np.nan) for v in vectors]
    if any(v.ndim != 1 or v.shape != arrays[0].shape or np.any((v < 0) | (v > 100))
           for v in arrays):
        raise ValueError("Expected paired vectors of scores in [0,100] or missing")
    return arrays


def grade_metrics(observed, predicted, *, expressway_pci=False):
    """Rows = observed, columns = forecast. Note 1 is distinct from the table body."""
    threshold = 92 if expressway_pci else 90
    spec = StateSpaceSpec("grade", GRADES, (threshold, 80, 70, 60))
    y, p = (encode_states(v, spec) for v in _scores(observed, predicted))
    valid = (y >= 0) & (p >= 0)
    cm = np.bincount(5*y[valid]+p[valid], minlength=25).reshape(5, 5)
    # The common 1/(k-1)^2 factor in the observed and chance disagreement cancels.
    cost = np.subtract.outer(np.arange(5), np.arange(5))**2
    expected = (cost * np.outer(cm.sum(1), cm.sum(0))).sum()
    kappa = float(1 - (cost*cm).sum()*valid.sum()/expected) if expected else None
    return dict(n=int(valid.sum()), missing=int((~valid).sum()), labels=list(GRADES),
                confusion_matrix=cm.tolist(), quadratic_weighted_kappa=kappa,
                scope="descriptive_only_pending_human_signoff",
                excellent_min=threshold, threshold_source=GRADE_SOURCE + (" 注1" if expressway_pci else ""))


def preventive_window(pci, rqi, rdi, sri):
    """Three-valued expressway asphalt screen. A dash in the table imposes no test."""
    states = {"yes": True, "no": False, "unknown": pd.NA}
    results = []
    for values in zip(*_scores(pci, rqi, rdi, sri)):
        facts = {k: x for k, x in zip(("pci", "rqi", "rdi", "sri"), values) if np.isfinite(x)}
        results.append(states[matrix_state(facts, MATRIX, inclusive=False)])
    return pd.array(results, dtype="boolean")


def window_entry_metrics(current, observed, predicted):
    """Only units demonstrably outside at t can enter at t+1. Count abstentions."""
    a, b, p = (pd.array(v, dtype="boolean") for v in (current, observed, predicted))
    if not len(a) == len(b) == len(p):
        raise ValueError("Unpaired window observations")
    outside = (~a).fillna(False)
    eligible = outside & ~b.isna()
    scored = eligible & ~p.isna()
    tp, fp, fn = (int((scored & mask).sum()) for mask in (b & p, ~b & p, b & ~p))
    abstained_events = int((eligible & b & p.isna()).sum())
    return dict(threshold_source=WINDOW_SOURCE, scope="retrospective_reference_asphalt_expressway",
                boundary="strict_upper_open", n=int(scored.sum()), unknown_t=int(a.isna().sum()),
                inside_t=int(a.sum()), unknown_t1=int((outside & b.isna()).sum()),
                abstentions=int((eligible & p.isna()).sum()), abstained_events=abstained_events,
                tp=tp, fp=fp, fn=fn, recall=tp/(tp+fn) if tp+fn else None,
                f1=2*tp/(2*tp+fp+fn) if tp+fp+fn else None)


def _top_weight(values, k):
    """Inclusion probability under uniform tie-breaking at the kth largest value."""
    cutoff = np.partition(values, -k)[-k]
    above, tied = values > cutoff, values == cutoff
    return above + tied*((k - int(above.sum()))/int(tied.sum()))


def deterioration_capture(current, observed, predicted, *, predicted_is_drop=False, fractions=(.05, .10, .20)):
    """Capture the K worst positive drops with K inspection slots, averaging over cutoff ties."""
    a, b, p = _scores(current, observed, predicted)
    valid = np.isfinite(a+b+p)
    actual, forecast = (a-b)[valid], (p if predicted_is_drop else a-p)[valid]
    n = len(actual)
    result = {}
    for fraction in fractions:
        if not 0 < fraction <= 1:
            raise ValueError("Inspection fraction must lie in (0,1]")
        k = int(np.ceil(n*fraction))
        events = min(k, int((actual > 0).sum()))
        capture = float(_top_weight(actual, events) @ _top_weight(forecast, k) / events) if events else None
        result[f"{fraction:g}"] = dict(n=n, k=k, events=events, capture_at_k=capture,
                                      lift=capture*n/k if events else None)
    return result


def paired_block_bootstrap(blocks, reference, candidate, *, metric="mae",
                           resamples=CFG["bootstrap_resamples"], seed=CFG["seed"]):
    """Paired residuals, candidate minus reference. Resample route-km blocks, not rows.

    Percentile interval and centered empirical p concern the unit-weighted difference.
    The separate exact two-sided sign test concerns the direction of non-tied block
    improvements under the equal-probability null, independent of the draw count.
    """
    a, b = np.asarray(reference, float), np.asarray(candidate, float)
    if (a.shape != (len(blocks),) or a.shape != b.shape or not np.isfinite(a+b).all()
            or metric not in {"mae", "rmse"} or resamples < 1):
        raise ValueError("Need paired finite residuals, mae or rmse, and positive resamples")
    sample = BlockSample(blocks, {"bootstrap": resamples, "seed": seed})
    loss, transform = (np.abs, np.asarray) if metric == "mae" else (np.square, np.sqrt)
    old, new = loss(a), loss(b)
    delta = float(transform(new.mean()) - transform(old.mean()))
    draws = transform(sample.means(new)) - transform(sample.means(old))
    ci = sample.interval(delta, draws)
    diff = np.bincount(sample.ids, weights=new-old)
    n = int(np.count_nonzero(diff))
    wins = int((diff < 0).sum())
    return dict(metric=metric, n=len(a), delta=delta, block_km=1, non_tied_blocks=n, wins=wins,
                p_exact_sign=binomtest(wins, n, alternative="two-sided").pvalue if n else 1.,
                p_bootstrap=float(ci.pop("paired_p_value")), **ci)


def engineering_metrics(rows: pd.DataFrame, predictions: pd.DataFrame, *, reference=None,
                        reference_mean=None, resamples=CFG["bootstrap_resamples"], seed=CFG["seed"]):
    """Evaluate aligned panel rows and forecasts. Reference vectors are prediction levels."""
    if "panel_row_id" in predictions and "panel_row_id" in rows:
        left, right = (pd.Index(f.panel_row_id) for f in (rows, predictions))
    else:
        left, right = rows.index, predictions.index
    if not left.is_unique or left.hasnans or not left.equals(right):
        raise ValueError("Unpaired panel rows")
    if (("pavement_type" in rows and not rows.pavement_type.eq("asphalt").all())
            or ("highway_grade" in rows and not rows.highway_grade.eq("expressway").all())):
        raise ValueError("Expected the asphalt expressway panel")

    def head(indicator, names):
        for suffix in names:
            col = f"{indicator}_{suffix}"
            if col in predictions:
                return predictions[col].to_numpy(float, na_value=np.nan)
        if indicator == "pci_standard":
            raise ValueError(f"Missing forecast for {indicator}: {names}")
        return np.full(len(rows), np.nan)

    missing = np.full(len(rows), np.nan)
    current = [rows.pci_standard_t, *(rows.get(f"{i}_t", missing) for i in WINDOW_INDICES[1:])]
    actual = [rows.target_pci_standard_t1, *(rows.get(f"target_{i}_t1", missing) for i in WINDOW_INDICES[1:])]
    medians = [head(i, ("q50", "median_forecast")) for i in WINDOW_INDICES]
    y, q = actual[0].to_numpy(float), medians[0]
    paired = {}
    if reference is not None or reference_mean is not None:
        if {"route_id", "start_stake_m"} <= set(rows):
            if rows[["route_id", "start_stake_m"]].isna().any().any():
                raise ValueError("Missing route or 1 km block position")
            blocks = pd.MultiIndex.from_arrays([rows.route_id, np.floor(rows.start_stake_m/1000)])
        else:
            blocks = rows.spatial_block_id
        for metric, ref in (("mae", reference), ("rmse", reference_mean)):
            if ref is not None:
                if isinstance(ref, pd.Series) and not ref.index.equals(rows.index):
                    if not ref.index.is_unique or len(ref) != len(left) or not left.isin(ref.index).all():
                        raise ValueError("Unpaired reference forecast")
                    ref = ref.reindex(left)
                pred = q if metric == "mae" else head("pci_standard", ("mean_forecast", "mean"))
                ref, pred = _scores(ref, pred)
                paired[metric] = paired_block_bootstrap(
                    blocks, ref-y, pred-y, metric=metric, resamples=resamples, seed=seed)
    report = dict(grades=grade_metrics(y, q), expressway_pci_note_1=grade_metrics(y, q, expressway_pci=True),
                  window_entry=window_entry_metrics(*(preventive_window(*v) for v in (current, actual, medians))),
                  deterioration=deterioration_capture(current[0], y, q), paired=paired)
    if "predicted_drop" in predictions:
        report["deterioration_expected_drop"] = deterioration_capture(
            current[0], y, predictions.predicted_drop, predicted_is_drop=True)
    return report
