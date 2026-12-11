"""Test-only diagnostics of locked forecasts and pre-test calibration curves."""

from __future__ import annotations

from statistics import NormalDist

import numpy as np
import pandas as pd

from pavement_knowledge.prediction.conformal import BatchForecast, conformal_adjustment
from pavement_knowledge.prediction.evaluation import _cohorts, interval_metrics, score_forecasts
from pavement_knowledge.prediction.models import MODE_INDICES, require_fit_rows
from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi
from pavement_knowledge.prediction.panel_builder import FEATURE_GROUPS

HYBRID = "M3+M1-Hybrid"


def _scale_interval(values, nominal, reference):
    normal = NormalDist()
    scale = normal.inv_cdf((1 + nominal) / 2) / normal.inv_cdf((1 + reference) / 2)
    if scale == 1.0:
        return values
    median = values[:, 1:2]
    return np.clip(median + scale * (values - median), 0, 100)


def calibration_adjustments(models, calibration, hybrid_cal, coverages):
    """Lock adjustments at all nominal levels before opening the test row group."""
    for fold in (calibration, hybrid_cal):
        require_fit_rows(fold, allow_validation_in_train=True)
    result = {}
    for name, model in models.items():
        fold = hybrid_cal if name == HYBRID else calibration
        by_level = result[name] = {f"{nominal:g}": {} for nominal in coverages}
        reference = 1 - model.alpha
        for (mode, indicator), observed, raw in model._calibration_quantiles(fold):
            for nominal in coverages:
                alpha = model.alpha if nominal == reference else 1 - nominal
                adjustment, n = conformal_adjustment(observed, _scale_interval(raw, nominal, reference), alpha)
                if nominal == reference and (adjustment, n) != model.adjustments[mode, indicator]:
                    raise ValueError("The nominal 80% diagnostic differs from the locked forecast interval")
                by_level[f"{nominal:g}"][f"{mode}/{indicator}"] = {"adjustment": adjustment, "n": n}
    return result


def calibration_curve(test, predictions, adjustments, reference_alpha):
    records = []
    reference = 1 - reference_alpha
    groups = list(_cohorts(test))
    for name, prediction in predictions.items():
        levels = sorted((float(level), values) for level, values in adjustments[name].items())
        for regime, mode, indicator, cohort in groups:
            cohort = cohort.loc[cohort[f"target_{indicator}_t1"].notna()]
            if cohort.empty:
                continue
            q = prediction.by_indicator[indicator].loc[cohort.index]
            observed = cohort[f"target_{indicator}_t1"].to_numpy(dtype=float)
            raw = q[["raw_p10", "p50", "raw_p90"]].to_numpy()
            point = q["point"].to_numpy()
            modes = cohort["input_mode"]
            previous = {}
            for nominal, values in levels:
                alpha = reference_alpha if nominal == reference else 1 - nominal
                low, _, high = _scale_interval(raw, nominal, reference).T
                offsets = {m: values[f"{m}/{indicator}"] for m in modes.unique()}
                adjustment = modes.map({m: info["adjustment"] for m, info in offsets.items()}).to_numpy()
                intervals = {
                    "raw": (low, high),
                    "conformal": (np.minimum(low - adjustment, point).clip(0, 100),
                                  np.maximum(high + adjustment, point).clip(0, 100)),
                }
                if nominal == reference:
                    np.testing.assert_array_equal(np.column_stack(intervals["conformal"]), q[["p10", "p90"]].to_numpy())
                for method, (lower, upper) in intervals.items():
                    non_nested = 0
                    if method in previous:
                        prev_lower, prev_upper = previous[method]
                        non_nested = int(((lower > prev_lower + 1e-12) | (upper < prev_upper - 1e-12)).sum())
                    previous[method] = lower, upper
                    records.append({
                        "model": name, "regime": regime, "mode": mode, "indicator": indicator, "method": method,
                        "nominal_coverage": nominal, "n": len(cohort),
                        "n_spatial_blocks": cohort["spatial_block_id"].nunique(),
                        "n_calibration": sum(info["n"] for info in offsets.values()) if method == "conformal" else None,
                        "non_nested_prev_count": non_nested, "non_nested_prev_rate": non_nested / len(cohort),
                        **interval_metrics(observed, lower, upper, alpha),
                    })
    return pd.DataFrame(records)


def subgroup_scores(test, forecasts, config, options):
    structure = test["structure_category"]
    boundary = test["is_structure_boundary_t"]
    neighbors = test["gated_neighbor_count_t"]
    levels = [(str(level), structure.eq(level)) for level in config["structures"]] + [("unknown", structure.isna())]
    boundaries = [("boundary", boundary), ("confirmed_interior", ~boundary & neighbors.gt(0)),
                  ("unassessable", ~boundary & neighbors.eq(0))]
    if not sum(mask.astype(int) for _, mask in boundaries).eq(1).all():
        raise ValueError("Structure-boundary strata must assign every test row exactly once")
    groups = {
        "route": list((route, test["route_id"].eq(route)) for route in sorted(test["route_id"].unique())),
        "lane_role": [("main_driving_AB", test["lane_code"].isin(config["main_lanes"])),
                      ("outer_CDEF", test["lane_code"].isin(config["outer_lanes"]))],
        "structure_category": levels,
        "structure_boundary": boundaries,
        "structure_and_boundary": [(f"{category}/{label}", mask & loc)
                                   for category, mask in levels for label, loc in boundaries],
        "traffic_sensitivity": [("all_test", pd.Series(True, index=test.index)),
                                ("excluding_traffic_suspected_outliers",
                                 ~test["traffic_is_suspected_outlier"].fillna(False))],
    }
    tables = []
    for group, values in groups.items():
        for value, mask in values:
            rows = test.loc[mask]
            if rows.empty:
                continue
            sliced = {
                name: BatchForecast(model.metadata.loc[rows.index],
                                    {i: frame.loc[frame.index.isin(rows.index)] for i, frame in model.by_indicator.items()})
                for name, model in forecasts.items()
            }
            scores, _ = score_forecasts(rows, sliced, allow_frozen_test=True, **options)
            tables.append(scores.assign(subgroup=group, value=value))
    return pd.concat(tables, ignore_index=True)


def feature_attribution(test, features, models, config, seed):
    name = config["model"]
    tree = models[name].point_model
    families = {"k1_total": list(FEATURE_GROUPS["k1"]["full_5"]), **config["k1_families"]}
    assigned = [field for names in config["k1_families"].values() for field in names]
    if sorted(assigned) != sorted(families["k1_total"]):
        raise ValueError("K1 feature families must partition the locked K1 features")
    records = []
    for mode, subindices in MODE_INDICES.items():
        eligible = test["input_mode"].eq(mode)
        if mode == "full_5":
            eligible &= test["eval_target_full_5"]
        rows = features.loc[eligible]
        matrix = tree.feature_matrix(rows, mode)
        current = {i: rows[f"{i}_t"].to_numpy(dtype=float) for i in subindices}
        groups = {"base": list(FEATURE_GROUPS["base"][mode]), **families}
        leaves = {column: group for group, columns in groups.items() if group != "k1_total" for column in columns}

        def points(matrix):
            output = {i: (current[i] + tree.estimators[mode, i].predict(matrix)).clip(0, 100) for i in subindices}
            if mode == "full_5":
                output["pqi"] = synthesize_pqi(*(output[i] for i in SUBINDICES))
            return output

        reference = points(matrix)
        targets = {i: test.loc[rows.index, f"target_{i}_t1"].to_numpy(dtype=float) for i in reference}
        errors = {i: np.abs(ref - targets[i]).mean() for i, ref in reference.items()}
        for i in subindices:
            importance = dict(zip(matrix.columns, tree.estimators[mode, i].get_feature_importance()))
            for feature, weight in importance.items():
                records.append({"model": name, "mode": mode, "indicator": i, "family": leaves[feature],
                                "feature": feature, "method": "catboost_prediction_values_change",
                                "importance": float(weight), "n": len(rows)})
            for group, columns in groups.items():
                records.append({"model": name, "mode": mode, "indicator": i, "family": group, "feature": None,
                                "method": "catboost_prediction_values_change",
                                "importance": float(sum(importance[c] for c in columns)), "n": len(rows)})
        permutations = [np.random.default_rng(seed + repeat).permutation(len(matrix)) for repeat in range(config["repeats"])]
        for group, columns in groups.items():
            increases = {i: [] for i in reference}
            for order in permutations:
                shuffled = matrix.copy()
                shuffled[columns] = matrix[columns].iloc[order].set_axis(matrix.index)
                for i, scores in points(shuffled).items():
                    increases[i].append(float(np.abs(scores - targets[i]).mean() - errors[i]))
            for i, changes in increases.items():
                records.append({
                    "model": name, "mode": mode, "indicator": i, "family": group, "feature": None,
                    "method": "test_grouped_permutation_delta_mae", "importance": float(np.mean(changes)),
                    "repeat_sd": float(np.std(changes, ddof=1)), "repeats": len(changes), "seed": seed,
                    "reference_mae": float(errors[i]), "n": len(rows),
                })
    return pd.DataFrame(records)


def case_trajectories(pretest, test, archive, model):
    history = pd.concat([pretest, test])[["segment_id", "as_of_year", "pci_standard_t", "source_record_id"]]
    histories = history.pivot(index="segment_id", columns="as_of_year", values="pci_standard_t").dropna()
    population = test.loc[test["is_standard_100m"] & test["is_canonical_non_overlapping_grid"]
                          & test["eval_only_is_natural_regime"] & test["segment_id"].isin(histories.index)].copy()
    population["pci_change"] = population["target_pci_standard_t1"] - population["pci_standard_t"]
    forecasts = archive.loc[archive["model"].eq(model)].set_index("panel_row_id")
    cases = []
    for mode, lane, mask in (
        ("full_5", "main", population["is_main_driving_lane"] & population["eval_target_full_5"]),
        ("pci_fallback", "outer", ~population["is_main_driving_lane"]),
    ):
        subset = population.loc[mask & population["input_mode"].eq(mode) & population["pci_change"].lt(0)].copy()
        subset["distance_to_median_decline"] = (subset["pci_change"] - subset["pci_change"].median()).abs()
        if subset.empty:
            raise ValueError(f"No complete observed canonical 100 m declining trajectory for {mode}")
        row = subset.sort_values(["distance_to_median_decline", "segment_id"]).iloc[0]
        values = history.loc[history["segment_id"].eq(row["segment_id"])]
        output = forecasts.loc[row["panel_row_id"]]
        shared = {"prediction_mode": mode, "lane_role": lane, "segment_id": row["segment_id"], "route_id": row["route_id"],
                  "lane_code": row["lane_code"], "direction_code": row["direction_code"], "model": model,
                  "start_stake_m": row["start_stake_m"], "end_stake_m": row["end_stake_m"],
                  "selection_candidates": len(subset)}
        for obs in values.itertuples(index=False):
            cases.append({**shared, "year": int(obs.as_of_year), "observed_pci": obs.pci_standard_t,
                          "source_record_id": obs.source_record_id})
        cases.append({**shared, "year": int(row["after_eval_year"]), "observed_pci": row["target_pci_standard_t1"],
                      "source_record_id": row["target_source_record_id"], "forecast": output["pci_standard_forecast"],
                      "p10": output["pci_standard_conformal_p10"], "p90": output["pci_standard_conformal_p90"]})
    return pd.DataFrame(cases)
