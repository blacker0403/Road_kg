"""Run the read-only five-year pavement Markov experiments and publish their artifacts."""

from __future__ import annotations

import json
import pickle
import sys
import warnings
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import numpy as np
import pandas as pd
import torch
from fontTools.ttLib import TTFont
from threadpoolctl import threadpool_limits

from pavement_knowledge.evaluation.research_support import group_bootstrap_ci, paired_group_bootstrap, sha256_file
from pavement_knowledge.prediction.evaluation import load_panel_split
from pavement_knowledge.prediction.models import markov_chain
from pavement_knowledge.prediction.models.markov_chain import (
    FIT_MAINTENANCE_FLAG, KNOWLEDGE_KIND, MAINTENANCE_FLAG, AgeStratifiedMarkovChain, CovariateGBDTMarkov,
    CovariateOrderedLogitMarkov, HomogeneousMarkovChain, HybridAnchoredMarkov, UnconstrainedOrderedLogitMarkov,
    baseline_column, build_uncensored_horizon_cohorts, cutoff_maintenance_flag, encode_states, evaluate_markov_horizon,
    grade_groups, load_state_spaces, summarize_network_plan, supports_baseline_mode,
)
from pavement_knowledge.prediction.normative import PQI_WEIGHTS, PREVENTIVE_THRESHOLDS, SUBINDICES, synthesize_pqi

from .generate_prediction_figures import BLUE, GRAY, GRID, INK, ORANGE, PURPLE, ROUTES, TEAL, configure_fonts, plt
from .package_pred_s4_delivery import read_json, read_yaml, verify_protection
from .run_pred_s1_validation import markdown_table

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "configs/prediction/markov_5yr_v1.yaml"
OUTPUT = ROOT / "results/research/performance_prediction/markov_5yr_planning"
MODEL_CLASSES = (HomogeneousMarkovChain, AgeStratifiedMarkovChain, CovariateOrderedLogitMarkov,
                 CovariateGBDTMarkov, UnconstrainedOrderedLogitMarkov)
MC0, MC1, MC2, MC3, UNCONSTRAINED = (model.name for model in MODEL_CLASSES)
HYBRID = "M3+M1-Hybrid"
PCI = "pci_standard"
BASE_YEAR = 2025
INDICATOR_LABELS = {PCI: "PCI", "pqi": "PQI", "sri": "SRI"}
TRACE_COLS = ["panel_row_id", "segment_id", "route_id", "spatial_block_id", "segment_length_m"]
FIGURE_STEMS = (
    "fig1_multi_horizon_rollout_metrics", "fig2_loro_5yr_network_validation",
    "fig3_network_2026_2030_planning", "fig4_transition_hazards_by_age",
)


def _unique_index(rows, keys, *, drop=True):
    indexed = rows.set_index(keys, drop=drop)
    if not indexed.index.is_unique:
        raise ValueError(f"Duplicate row keys: {keys}")
    return indexed


def verify_protected_manifests(config):
    """Verify member bytes under all seven existing seals and the pinned Pred-S4 release."""
    s4_path = ROOT / config["pred_s4_manifest_path"]
    s4_digest = sha256_file(s4_path)
    if s4_digest != config["pred_s4_manifest_sha256"]:
        raise ValueError("The pinned Pred-S4 delivery manifest has drifted")
    release = read_json(s4_path)
    delivery_config = config["pred_s4_delivery_config"]
    if sha256_file(ROOT / delivery_config) != release["inputs_sha256"][delivery_config]:
        raise ValueError("The Pred-S4 protection configuration has drifted")
    _, audit, hashes = verify_protection(ROOT, read_yaml(ROOT / delivery_config))
    entries = release["inputs_sha256"] | {
        str(s4_path.parent.relative_to(ROOT) / name): digest for name, digest in release["outputs_sha256"].items()
    }
    drift = []
    for name, expected in entries.items():
        if name not in hashes:
            path = ROOT / name
            hashes[name] = sha256_file(path) if path.is_file() else None
        if hashes[name] != expected:
            drift.append(name)
    if drift:
        raise ValueError(f"Pred-S4 release member drift: {drift}")
    s4_name = str(s4_path.relative_to(ROOT))
    hashes[s4_name] = s4_digest
    audit[s4_name] = {"sha256": s4_digest, "members": len(entries), "drift": drift}
    return audit, hashes


def _verify_observations(rows, trajectories, year_col, columns):
    keys = pd.MultiIndex.from_arrays([rows["segment_id"], rows[year_col]])
    observed = trajectories.reindex(keys)
    if not np.array_equal(observed["source_record_id"].to_numpy(), rows[columns["source_record_id"]].to_numpy()):
        raise ValueError(f"The sealed detection sources for {year_col} disagree")
    for indicator in (*SUBINDICES, "pqi"):
        if indicator in columns:
            np.testing.assert_allclose(observed[indicator], rows[columns[indicator]], rtol=0, atol=0, equal_nan=True)
    # Archive PQI is rounded to two decimals. Use it at observed state boundaries.
    formula = synthesize_pqi(*(observed[name] for name in SUBINDICES))
    np.testing.assert_allclose(observed["pqi"], formula, rtol=0, atol=0.00500001, equal_nan=True)
    return observed


def read_inputs(config, protected_hashes):
    paths = {name: ROOT / value for name, value in config.items() if name.endswith("_path")}
    if any(str(path.relative_to(ROOT)) not in protected_hashes for path in paths.values()):
        raise ValueError("All configured Markov data inputs must be members of the verified seals")
    manifest = read_json(paths["panel_manifest_path"])
    panel_path = paths["panel_path"]
    if manifest["sha256"][config["panel_path"]] != protected_hashes[config["panel_path"]]:
        raise ValueError("The annual panel and its verified digest disagree")
    panel = pd.concat([
        load_panel_split(panel_path, split, allow_frozen_test=(split == "test"),
                         expected_digest=manifest["split_digests"][split])
        for split in ("train", "val", "test")
    ], verify_integrity=True).sort_index()
    if len(panel) != manifest["rows"]:
        raise ValueError("The annual panel size differs from its manifest")
    trajectories = _unique_index(pd.read_parquet(paths["trajectories_path"]), ["segment_id", "evaluation_year"])
    baseline = {name: baseline_column(panel, name) for name in (*SUBINDICES, "pqi")}
    target = {name: f"target_{name}_t1" for name in (*SUBINDICES, "pqi")}
    observed = _verify_observations(panel, trajectories, "as_of_year", baseline | {"source_record_id": "source_record_id"})
    if not np.array_equal(observed["input_mode"].to_numpy(), panel["input_mode"].to_numpy()):
        raise ValueError("The baseline modes in the panel and annual observation roster disagree")
    _verify_observations(panel, trajectories, "after_eval_year", target | {"source_record_id": "target_source_record_id"})
    operational = _unique_index(pd.read_parquet(paths["operational_2025_path"]), "segment_id", drop=False)
    if (not operational["as_of_year"].eq(BASE_YEAR).all()
            or set(operational.index) != set(trajectories.xs(BASE_YEAR, level="evaluation_year").index)):
        raise ValueError("2025 snapshot and annual trajectory coverage differ")
    observed = _verify_observations(operational, trajectories, "as_of_year", {
        **{name: f"{name}_t" for name in SUBINDICES}, "source_record_id": "source_record_id",
    })
    operational["pqi_t"] = observed["pqi"].to_numpy()

    # Check the sealed one-kilometre blocks and the annual traffic cutoff before any fits.
    for rows in (panel, operational):
        blocks = [f"{route}_KM{int(m // 1000):04d}" for route, m in zip(rows["route_id"], rows["start_stake_m"])]
        if (not rows["spatial_block_id"].eq(blocks).all() or rows["traffic_year"].gt(rows["as_of_year"]).any()
                or not rows["segment_length_m"].gt(0).all()):
            raise ValueError("Invalid spatial block, segment length or future traffic in sealed features")
    return panel, operational, trajectories.reset_index()


def archived_anchors(config, panel, specs):
    rows = pd.read_parquet(ROOT / config["val_predictions_s2_path"], filters=[("model", "==", HYBRID)])
    rows = _unique_index(rows, "panel_row_id")
    origin = panel.loc[panel["as_of_year"].eq(2023)]
    if (set(rows.index) != set(origin.index) or not rows["base_year"].eq(2023).all()
            or not rows["target_year"].eq(2024).all()
            or not rows["segment_id"].eq(origin.loc[rows.index, "segment_id"]).all()
            or not rows["knowledge_kind"].eq(KNOWLEDGE_KIND).all()):
        raise ValueError("The archived Hybrid anchor disagrees with the 2023 panel identities")
    columns = {"point": "forecast", "p10": "conformal_p10", "p90": "conformal_p90"}
    return {
        name: rows[[f"{name}_{suffix}" for suffix in columns.values()]].set_axis(columns, axis=1).dropna()
        for name in specs
    }


def runtime_anchors(config, operational):
    """Deserialize the hash-verified Pred-S4 CPU-only bundle, then invoke its batch API."""
    path = ROOT / config["runtime_model_2024_path"]
    seal = read_json(ROOT / config["pred_s4_manifest_path"])
    if (path.parent != (ROOT / config["pred_s4_manifest_path"]).parent
            or sha256_file(path) != seal["outputs_sha256"].get(path.name)):
        raise ValueError("The runtime model is not an authenticated Pred-S4 output")
    with path.open("rb") as source:
        bundle = pickle.load(source)
    hybrid = bundle[HYBRID]
    if hybrid.latest_observed_year_ != 2024:
        raise ValueError("Unexpected training cutoff on the sealed Year-1 anchor")
    neural = bundle["M3-KG-STMTN"]
    for model in (neural.point_model, neural.quantile_model):
        if model.device.type != "cpu" or any(
            tensor.device.type != "cpu" for _, module in model.fitted.values()
            for tensor in (*module.parameters(), *module.buffers())
        ):
            raise ValueError("The sealed bundle must contain CPU estimators")
    with torch.inference_mode():
        forecast = hybrid.predict_frame(operational)
    by_indicator = forecast.by_indicator
    pqi_rows = by_indicator["pqi"].index
    expected = synthesize_pqi(*(by_indicator[name].loc[pqi_rows, "point"] for name in SUBINDICES))
    np.testing.assert_allclose(by_indicator["pqi"]["point"], expected, rtol=0, atol=1e-10)
    return {name: frame[["point", "p10", "p90"]] for name, frame in by_indicator.items()}


def loro_training_panel(panel, held_out_route):
    if held_out_route not in set(panel["route_id"]):
        raise ValueError(f"Unknown held-out route: {held_out_route}")
    training = panel.loc[panel["route_id"].ne(held_out_route)]
    if training.empty or training["route_id"].eq(held_out_route).any():
        raise ValueError(f"Invalid LORO training rows for {held_out_route}")
    return training


def _fit_models(training, indicator, spec, config, model_classes=MODEL_CLASSES):
    return [cls(covariates=config["covariates"], random_seed=config["random_seed"]).fit(training, indicator, spec)
            for cls in model_classes]


def _fit_support(models, training, spec, metadata):
    first = models[0]
    gbdt = next(model for model in models if model.name == MC3)
    if not first.origin_counts_.sum():
        raise ValueError(f"No uncensored training support for {spec.indicator} in {metadata['fold']}")
    flagged_rows = int(training[FIT_MAINTENANCE_FLAG].sum())
    for j, label in enumerate(spec.labels):
        yield {
            **metadata, "indicator": spec.indicator, "state": label,
            "train_panel_rows": len(training), "train_usable_rows": first.origin_counts_.sum(),
            "train_maintenance_flagged_by_cutoff_rows": flagged_rows,
            "train_origin_state_rows": first.origin_counts_[j],
            "score_median": first.state_medians_[j], "score_mean": first.state_means_[j],
            "observed_improving_transitions": first.observed_improvements_,
            "gbdt_events_fitted": gbdt.fitted_events_, "gbdt_events_calibrated": gbdt.calibrated_events_,
        }


def run_validation_fold(
    training, evaluation, trajectories, origin, horizons, specs, config, *, experiment, fold,
    anchors=None, late_evidence_rows=0,
):
    """Fit before scoring. Roll out on the baseline, then join each horizon's eligible labels."""
    cohorts, censoring = build_uncensored_horizon_cohorts(
        evaluation, origin, horizons, tuple(specs), baseline_roster_df=trajectories,
    )
    base = evaluation.loc[evaluation["as_of_year"].eq(origin)]
    metadata = {"experiment": experiment, "fold": fold, "base_year": origin,
                "training_max_outcome_year": int(training["after_eval_year"].max())}
    metrics, traces, support = [], [], []
    for indicator, spec in specs.items():
        eligible = base.loc[np.isfinite(base[baseline_column(base, indicator)]) & supports_baseline_mode(base, indicator)]
        models = _fit_models(training, indicator, spec, config)
        support.extend(_fit_support(models, training, spec, metadata | {"train_late_maintenance_evidence_rows": late_evidence_rows}))
        batches = [("uncensored", eligible, models)]
        if anchors is not None:
            anchor = anchors[indicator]
            anchored = eligible.loc[eligible.index.isin(anchor.index)]
            pure = [m for m in models if m.name in (MC2, MC3)]
            batches.append(("anchor_matched", anchored, [*pure, *(HybridAnchoredMarkov(m, anchor) for m in pure)]))

        for cohort_kind, scoring_base, predictors in batches:
            for model in predictors:
                predictions = model.propagate(scoring_base, horizons)
                for horizon, probs in predictions.items():
                    cohort = cohorts[horizon]
                    endpoint = f"observed_{indicator}"
                    cohort = cohort.loc[cohort.index.isin(scoring_base.index) & np.isfinite(cohort[endpoint])]
                    if cohort.empty:
                        continue
                    matched = probs[scoring_base.index.get_indexer(cohort.index)]
                    values = evaluate_markov_horizon(cohort, matched, indicator, spec, model.state_means_)
                    tags = {**metadata, "indicator": indicator, "model": model.name, "cohort": cohort_kind,
                            "horizon": horizon, "target_year": origin + horizon, "knowledge_kind": KNOWLEDGE_KIND}
                    errors = {name: values.pop(name) for name in ("row_rps", "row_abs_err", "row_sq_err", "row_expected_score")}
                    metrics.append({
                        **tags, "n": len(cohort), "blocks": cohort["spatial_block_id"].nunique(),
                        "lane_km": cohort["segment_length_m"].sum() / 1000, **values,
                    })
                    traces.append(cohort[TRACE_COLS].assign(
                        **tags, observed_score=cohort[endpoint], observed_state=encode_states(cohort[endpoint], spec),
                        **errors, **{f"state_{i}_prob": matched[:, i] for i in range(spec.n_states)},
                    ))
    return (pd.DataFrame(metrics), pd.concat(traces, ignore_index=True),
            censoring.assign(experiment=experiment, fold=fold), pd.DataFrame(support))


def experiment_a(panel, trajectories, terminal_fit_flags, specs, config):
    anchors = archived_anchors(config, panel, specs)
    results = []
    for origin in (2021, 2022, 2023):
        fold = f"A{origin - 2020}"
        training = panel.loc[panel["after_eval_year"].le(origin)].drop(columns=MAINTENANCE_FLAG)
        if sorted(training["as_of_year"].unique()) != list(range(2020, origin)):
            raise ValueError(f"Unexpected chronological training origins in {fold}")
        fit_flags = cutoff_maintenance_flag(training, ROOT / config["database_path"], origin)
        late = int((terminal_fit_flags.loc[training.index] & ~fit_flags).sum())
        training = training.assign(**{FIT_MAINTENANCE_FLAG: fit_flags})
        print(f"{fold}: {origin} origin, {len(training):,} candidate training transitions, {late:,} later evidence flags", flush=True)
        results.append(run_validation_fold(training, panel, trajectories, origin, range(1, BASE_YEAR - origin + 1),
                                           specs, config, experiment="A", fold=fold,
                                           anchors=anchors if origin == 2023 else None, late_evidence_rows=late))
    return tuple(pd.concat(parts, ignore_index=True) for parts in zip(*results))


def experiment_b(panel, trajectories, training_panel, specs, config):
    routes = sorted(panel["route_id"].unique())
    if set(routes) != set(ROUTES):
        raise ValueError("The seven-route LORO study population has changed")
    results, splits = [], []
    for route in routes:
        held_out = panel.loc[panel["route_id"].eq(route)]
        origin = 2021 if route == "S6_HEHUIGUAN" else 2020
        if int(held_out["as_of_year"].min()) != origin:
            raise ValueError(f"The first evaluation origin changed for {route}")
        training = loro_training_panel(training_panel, route)
        overlap = training["spatial_block_id"].isin(held_out["spatial_block_id"]).sum()
        if overlap:
            raise ValueError(f"Held-out spatial blocks leaked into training for {route}")
        splits.append({
            "held_out_route": route, "base_year": origin, "maximum_horizon": BASE_YEAR - origin,
            "train_rows": len(training), "holdout_panel_rows": len(held_out),
            "train_routes": "|".join(sorted(training["route_id"].unique())),
            "held_out_route_rows_in_training": int(training["route_id"].eq(route).sum()),
            "held_out_blocks_in_training": int(overlap),
            "training_max_outcome_year": int(training["after_eval_year"].max()),
        })
        print(f"B: holding out {route}, {len(training):,} candidate training transitions", flush=True)
        roster = trajectories.loc[trajectories["route_id"].eq(route)]
        results.append(run_validation_fold(training, held_out, roster, origin, range(1, BASE_YEAR - origin + 1),
                                           specs, config, experiment="B", fold=route))
    return (*[pd.concat(parts, ignore_index=True) for parts in zip(*results)], pd.DataFrame(splits))


def summarize_loro(route_metrics, traces, support, specs, config):
    aggregates, comparisons = [], []
    resamples, seed = config["bootstrap_resamples"], config["random_seed"]
    mean_lookup = support.pivot(index=["fold", "indicator"], columns="state", values="score_mean")
    metric_col = {"rps": "row_rps", "expected_mae": "row_abs_err", "expected_mse": "row_sq_err"}
    reference_pairs = ((MC1, MC0), (MC2, MC0), (MC2, MC1), (MC3, MC2), (MC2, UNCONSTRAINED))
    for (indicator, horizon), pooled in traces.groupby(["indicator", "horizon"]):
        spec = specs[indicator]
        route_scores = route_metrics.loc[route_metrics["indicator"].eq(indicator) & route_metrics["horizon"].eq(horizon)]
        tags = {"indicator": indicator, "horizon": horizon}
        for model, rows in pooled.groupby("model"):
            route_codes, route_names = pd.factorize(rows["route_id"])
            means = mean_lookup.loc[[(name, indicator) for name in route_names], list(spec.labels)].to_numpy()[route_codes]
            data = evaluate_markov_horizon(
                rows.rename(columns={"observed_score": f"observed_{indicator}"}),
                rows[[f"state_{i}_prob" for i in range(spec.n_states)]].to_numpy(), indicator, spec, means,
            )
            metrics = {key: value for key, value in data.items() if not key.startswith("row_")}
            summary = {**tags, "model": model, "n": len(rows), "routes": len(route_names),
                       "blocks": rows["spatial_block_id"].nunique(), "lane_km": rows["segment_length_m"].sum() / 1000}
            micro_intervals = {}
            for name in ("rps", "expected_mae"):
                ci = group_bootstrap_ci(list(zip(rows["spatial_block_id"], rows[metric_col[name]])), repeats=resamples, seed=seed)
                micro_intervals.update({f"{name}_ci_low": ci["ci_low"], f"{name}_ci_high": ci["ci_high"]})
            aggregates.append({**summary, "aggregation": "micro", **metrics, **micro_intervals})
            macro = route_scores.loc[route_scores["model"].eq(model), list(metrics)].mean().to_dict()
            aggregates.append({**summary, "aggregation": "route_macro", **macro})

        reference = {model: _unique_index(rows, "panel_row_id") for model, rows in pooled.groupby("model")}
        for method, baseline in reference_pairs:
            left, right = reference[method].align(reference[baseline], join="inner", axis=0)
            if len(left) != len(reference[method]) or len(left) != len(reference[baseline]):
                raise ValueError("LORO model comparisons require exactly paired rows")
            for name, column in metric_col.items():
                stats = paired_group_bootstrap(list(zip(left["spatial_block_id"], left[column], right[column])),
                                               repeats=resamples, seed=seed)
                comparisons.append({**tags, "method": method, "reference": baseline, "metric": name,
                                    "resamples": resamples, **stats})
    return pd.DataFrame(aggregates), pd.DataFrame(comparisons)


def _planning_draws(rows, repeats, seed):
    """Resample whole 1 km blocks within route, holding observed route lane-km fixed."""
    blocks = rows[["route_id", "spatial_block_id"]].drop_duplicates().sort_values("spatial_block_id")
    ids = pd.Index(blocks["spatial_block_id"])
    codes = ids.get_indexer(rows["spatial_block_id"])
    lengths = rows["segment_length_m"].to_numpy(dtype=float) / 1000
    block_lengths = np.bincount(codes, weights=lengths, minlength=len(ids))
    rng = np.random.default_rng(seed)
    weights = np.zeros((repeats, len(ids)))
    groups = blocks.groupby("route_id").indices
    for indices in groups.values():
        n = len(indices)
        sampled = rng.integers(n, size=(repeats, n))
        counts = np.zeros((repeats, n))
        np.add.at(counts, (np.arange(repeats)[:, None], sampled), 1)
        lengths_on_route = block_lengths[indices]
        weights[:, indices] = counts * (lengths_on_route.sum() / (counts @ lengths_on_route))[:, None]
    groups["NETWORK"] = np.arange(len(ids))
    return codes, lengths, block_lengths, weights, groups


def planning_bands(draws, probabilities, spec, means, watch_state=None):
    codes, lengths, block_lengths, weights, groups = draws
    warn = spec.edges[:-1] <= PREVENTIVE_THRESHOLDS[spec.indicator]
    excellent = grade_groups(spec)["excellent"]
    rows = []
    for horizon, probs in probabilities.items():
        block_state_km = np.zeros((len(block_lengths), spec.n_states))
        np.add.at(block_state_km, codes, lengths[:, None] * probs)
        for route, pos in groups.items():
            lane_km = block_lengths[pos].sum()
            shares = (weights[:, pos] @ block_state_km[pos]) / lane_km
            samples = {
                "expected_score": shares @ means, "warning_lane_km": shares[:, warn].sum(axis=1) * lane_km,
                "grade_excellent_pct": 100 * shares[:, excellent].sum(axis=1),
                "above_warning_pct": 100 * (1 - shares[:, warn].sum(axis=1)),
            }
            if watch_state is not None:
                samples["preventive_watch_lane_km"] = shares[:, spec.labels.index(watch_state)] * lane_km
            for metric, values in samples.items():
                low, high = np.quantile(values, [0.05, 0.95])
                rows.append({
                    "route_id": route, "scope": "network" if route == "NETWORK" else "route",
                    "horizon": horizon, "target_year": BASE_YEAR + horizon, "metric": metric,
                    "lane_km": lane_km, "blocks": len(pos), "resamples": len(weights), "confidence_level": 0.90,
                    "ci_low": low, "ci_high": high,
                })
    return pd.DataFrame(rows)


def _cost_equivalents(plans, bands, config):
    scenario = config["cost_equivalent_scenario"]
    costs = _unique_index(pd.read_parquet(ROOT / config["cost_references_path"]), "cost_ref_id")
    watch = f"state_{scenario['watch_state']}_pct"
    pci = plans.loc[plans["indicator"].eq(scenario["indicator"])].copy()
    pci["preventive_watch_lane_km"] = pci[watch] / 100 * pci["lane_km"]
    keys = ["scope", "route_id", "indicator", "model", "scenario", "horizon", "target_year"]
    ci = bands.loc[bands["metric"].eq("preventive_watch_lane_km"), [*keys, "ci_low", "ci_high"]]
    pci = pci[[*keys, "preventive_watch_lane_km"]].merge(ci, on=keys, how="left", validate="one_to_one")
    width = scenario["assumed_lane_width_m"]
    if width <= 0 or scenario["lane_width_basis"] != "scenario_assumed_lane_width_not_fact":
        raise ValueError("The descriptive cost scenario requires a labelled assumed lane width")
    tables = []
    for cost_id, reference in scenario["references"].items():
        actual = costs.loc[cost_id]
        price = reference["yuan_per_m2"]
        if (actual.review_status != "approved" or actual.treatment_id != reference["treatment_id"]
                or actual.pavement_type != "asphalt" or not actual.is_reference_only
                or actual.normalized_unit_status != "verified_yuan_per_m2" or price <= 0
                or not actual.price_min == actual.price_max == price):
            raise ValueError(f"Cost reference {cost_id} does not match the approved scenario price")
        area = pci["preventive_watch_lane_km"] * 1000 * width
        tables.append(pci.drop(columns=["ci_low", "ci_high"]).assign(
            preventive_watch_state=scenario["watch_state"], assumed_lane_width_m=width,
            lane_width_basis=scenario["lane_width_basis"], equivalent_area_m2=area, cost_ref_id=cost_id,
            treatment_id=actual.treatment_id, reference_unit_price_yuan_per_m2=price,
            descriptive_cost_equivalent_yuan=area * price,
            cost_equivalent_ci_low_yuan=pci["ci_low"] * 1000 * width * price,
            cost_equivalent_ci_high_yuan=pci["ci_high"] * 1000 * width * price,
            reference_source_locator=actual.source_locator, reference_review_status=actual.review_status,
        ))
    return pd.concat(tables, ignore_index=True)


def transition_hazards(training, spec, model, config):
    indicator = spec.indicator
    baseline = baseline_column(training, indicator)
    eligible = training.loc[
        training[FIT_MAINTENANCE_FLAG].eq(False) & np.isfinite(training[baseline])
        & np.isfinite(training[f"target_{indicator}_t1"])
    ]
    ages = np.arange(0, 25.25, 0.25)
    covariates = config["covariates"]
    reliable_traffic = eligible.loc[~eligible["traffic_is_suspected_outlier"].eq(True).fillna(False)]
    profile = {name: eligible[name].median() for name in covariates["numeric_static"]}
    for name in (*covariates["boolean"], *covariates["categorical"]):
        modes = eligible[name].mode(dropna=True)
        profile[name] = modes.iloc[0] if len(modes) else np.nan
    profile.update(traffic_is_suspected_outlier=False, heavy_vehicle_veh_per_day=reliable_traffic["heavy_vehicle_veh_per_day"].median())
    snapshots = pd.DataFrame({**profile, "service_age_years": ages})
    matrix = model.predict_step_matrix(snapshots)
    origin_states = encode_states(eligible[baseline], spec)
    counts = eligible.assign(origin_state=origin_states).groupby(["origin_state", "service_age_years"]).size()
    grid = pd.MultiIndex.from_product([range(spec.n_states), ages])
    observed_counts = counts.reindex(grid, fill_value=0).to_numpy().reshape(spec.n_states, len(ages))
    return pd.concat([
        snapshots.assign(indicator=indicator, model=model.name, origin_state=label,
                         worsening_probability=1 - matrix[:, i, i], training_rows_at_age=observed_counts[i])
        for i, label in enumerate(spec.labels)
    ], ignore_index=True)


def experiment_c(training, operational, specs, config):
    anchors = runtime_anchors(config, operational)
    plans, bands, support, hazards = [], [], [], []
    for indicator, spec in specs.items():
        eligible = operational.loc[np.isfinite(operational[baseline_column(operational, indicator)])
                                   & supports_baseline_mode(operational, indicator)]
        anchor = anchors[indicator]
        if set(eligible.index) != set(anchor.index):
            raise ValueError(f"The runtime anchor does not cover the 2025 {indicator} cohort")
        print(f"C: fitting {indicator}; {len(eligible):,} operational baseline rows", flush=True)
        mc2, mc3 = _fit_models(training, indicator, spec, config, (CovariateOrderedLogitMarkov, CovariateGBDTMarkov))
        support.extend(_fit_support([mc2, mc3], training, spec, {
            "experiment": "C", "fold": "projection", "base_year": BASE_YEAR,
            "training_max_outcome_year": int(training["after_eval_year"].max()), "train_late_maintenance_evidence_rows": 0,
        }))
        hazards.append(transition_hazards(training, spec, mc2, config))
        draws = _planning_draws(eligible, config["planning_band_resamples"], config["random_seed"])
        models = (mc2, mc3, HybridAnchoredMarkov(mc2, anchor), HybridAnchoredMarkov(mc3, anchor))
        cost = config["cost_equivalent_scenario"]
        watch = cost["watch_state"] if indicator == cost["indicator"] else None
        for growth in config["traffic_growth_scenarios"]:
            scenario = f"{growth:.0%}"
            for model in models:
                probs = model.propagate(eligible, range(1, 6), traffic_growth=growth)
                plans.append(summarize_network_plan(eligible, probs, indicator, spec, model.state_means_, BASE_YEAR,
                                                    model.name, scenario).assign(traffic_growth=growth))
                if model is mc2:
                    bands.append(planning_bands(draws, probs, spec, model.state_means_, watch).assign(
                        base_year=BASE_YEAR, indicator=indicator, model=model.name, scenario=scenario, traffic_growth=growth,
                    ))
    plans, bands = pd.concat(plans, ignore_index=True), pd.concat(bands, ignore_index=True)
    return plans, bands, _cost_equivalents(plans, bands, config), pd.DataFrame(support), pd.concat(hazards, ignore_index=True)


MODEL_STYLES = {
    MC0: (GRAY, "--", "MC-0"), MC1: (PURPLE, ":", "MC-1"), MC2: (TEAL, "-", "MC-2"),
    MC3: (BLUE, "-", "MC-3"), UNCONSTRAINED: (INK, "-.", "无约束"),
    f"Hybrid-Anchored+{MC2}": (ORANGE, "--", "锚定 + MC-2"),
    f"Hybrid-Anchored+{MC3}": ("#99674c", ":", "锚定 + MC-3"),
}


def _model_lines(ax, rows, metric):
    for model, group in rows.sort_values("horizon").groupby("model", sort=False):
        color, ls, label = MODEL_STYLES[model]
        ax.plot(group["horizon"], group[metric], color=color, ls=ls, marker="o", ms=3, lw=1.5, label=label)
    ax.set(xticks=sorted(rows["horizon"].unique()))
    ax.grid(axis="y")
    ax.set_axisbelow(True)


def _rolling_figure(metrics):
    fig, axs = plt.subplots(2, 3, figsize=(11.5, 6.2), layout="constrained")
    fig.suptitle("时间滚动验证 · PCI 分布偏差与排序概率评分", fontsize=15, fontweight="semibold")
    for j, (fold, rows) in enumerate(metrics.loc[metrics["indicator"].eq(PCI)].groupby("fold")):
        compared = rows.loc[rows["cohort"].eq("uncensored") | rows["model"].str.startswith("Hybrid-Anchored")]
        if fold == "A3":
            compared = rows.loc[rows["cohort"].eq("anchor_matched") | (
                rows["cohort"].eq("uncensored") & ~rows["model"].isin([MC2, MC3])
            )]
        for ax, metric, label in zip(axs[:, j], ("rps", "tvd"), ("排序概率评分 RPS", "总变差距离 TVD")):
            _model_lines(ax, compared, metric)
            ax.set_ylabel(label)
        axs[0, j].set_title(f"{fold} · {int(rows['base_year'].iat[0])} 年起点")
        axs[1, j].set_xlabel("预测步长（年）")
    axs[0, 2].legend(loc="best", ncols=2, fontsize=7.5)
    return fig


def _loro_figure(metrics, summary, pairs):
    fig, axs = plt.subplots(1, 3, figsize=(13.3, 4.35), width_ratios=[1.2, 1.04, 1], layout="constrained")
    fig.suptitle("留一路线验证 · 条件性自然退化", fontsize=15, fontweight="semibold")
    pci = metrics.loc[metrics["indicator"].eq(PCI) & metrics["model"].isin([MC0, MC2, MC3])]
    endpoints = pci.loc[pci["horizon"].eq(pci.groupby("fold")["horizon"].transform("max"))]
    route_index = {route: i for i, route in enumerate(ROUTES)}
    for offset, (model, group) in zip((-0.18, 0, 0.18), endpoints.groupby("model")):
        color, _, label = MODEL_STYLES[model]
        axs[0].scatter(group["rps"], group["fold"].map(route_index) + offset, color=color, s=21, label=label)
    axs[0].set(title="(a) 各路线最长步长 · PCI", xlabel="RPS", yticks=list(route_index.values()),
               yticklabels=[f"{name}（{4 if route == 'S6_HEHUIGUAN' else 5} 年）" for route, name in ROUTES.items()])
    axs[0].invert_yaxis()
    axs[0].legend(loc="lower right")
    for aggregation, group in summary.loc[summary["indicator"].eq(PCI) & summary["model"].eq(MC2)].groupby("aggregation"):
        micro = aggregation == "micro"
        axs[1].plot(group["horizon"], group["rps"], "o-" if micro else "s--", color=TEAL if micro else PURPLE,
                    ms=4, label="单元微平均" if micro else "路线宏平均")
        if micro:
            axs[1].fill_between(group["horizon"], group["rps_ci_low"], group["rps_ci_high"], color=TEAL, alpha=0.13)
    axs[1].set(title="(b) MC-2 全网 · PCI", xlabel="预测步长（年）", ylabel="RPS", xticks=range(1, 6))
    axs[1].legend(loc="best")
    diffs = pairs.loc[pairs["metric"].eq("rps") & pairs["horizon"].eq(5)
                      & pairs["method"].eq(MC2) & pairs["reference"].eq(MC0)].set_index("indicator").loc[list(INDICATOR_LABELS)]
    axs[2].axvline(0, color=GRAY, lw=1, ls="--")
    axs[2].hlines(range(len(diffs)), diffs["ci_low"], diffs["ci_high"], color=TEAL, lw=1.5)
    axs[2].scatter(diffs["mean_diff"], range(len(diffs)), color=TEAL, s=27, zorder=3)
    axs[2].set(title="(c) 第 5 年配对差及 95% 区间", xlabel="RPS 差 · MC-2 减 MC-0", yticks=range(len(diffs)),
               yticklabels=list(INDICATOR_LABELS.values()))
    axs[2].invert_yaxis()
    for ax in axs:
        ax.grid(axis="x", color=GRID, alpha=0.9)
        ax.set_axisbelow(True)
    return fig


def _planning_figure(plans, bands):
    fig, axs = plt.subplots(1, 3, figsize=(12, 4.5), layout="constrained")
    fig.suptitle("2026–2030 全网预警车道里程 · 无新增养护情景", fontsize=15, fontweight="semibold")
    for ax, (indicator, label) in zip(axs, INDICATOR_LABELS.items()):
        subset = plans.loc[plans["scope"].eq("network") & plans["indicator"].eq(indicator)]
        for color, ls, (growth, group) in zip((GRAY, TEAL, BLUE), (":", "-", "--"), subset.loc[subset["model"].eq(MC2)].groupby("traffic_growth")):
            ax.plot(group["target_year"], group["warning_lane_km"], color=color, ls=ls, lw=1.7, label=f"MC-2 · {growth:.0%}")
        ci = bands.loc[bands["scope"].eq("network") & bands["indicator"].eq(indicator)
                       & bands["scenario"].eq("3%") & bands["metric"].eq("warning_lane_km")]
        ax.fill_between(ci["target_year"], ci["ci_low"], ci["ci_high"], color=TEAL, alpha=0.15, label="3% · 90% 空间块区间")
        anchored = subset.loc[subset["model"].eq(f"Hybrid-Anchored+{MC2}") & subset["scenario"].eq("3%")]
        ax.plot(anchored["target_year"], anchored["warning_lane_km"], "o--", color=ORANGE, ms=3, lw=1.4, label="锚定 + MC-2 · 3%")
        lane_km = subset["lane_km"].iat[0]
        ax.set(title=f"{label} < {PREVENTIVE_THRESHOLDS[indicator]:g} · 覆盖 {lane_km:,.0f} 车道公里",
               xlabel="预测年份", ylabel="预警车道公里", xticks=range(2026, 2031), ylim=(0, None))
        ax.grid(axis="y")
        ax.set_axisbelow(True)
    axs[0].legend(loc="best", fontsize=7.5)
    return fig


def _hazard_figure(hazards, specs):
    fig, axs = plt.subplots(1, 3, figsize=(11.9, 4.2), layout="constrained")
    fig.suptitle("MC-2 年度劣化概率 · 固定交通、结构及车道协变量", fontsize=15, fontweight="semibold")
    for ax, (indicator, spec) in zip(axs, specs.items()):
        subset = hazards.loc[hazards["indicator"].eq(indicator)]
        for state, color in zip(spec.labels[:3], (TEAL, BLUE, ORANGE)):
            group = subset.loc[subset["origin_state"].eq(state)]
            support = group.loc[group["training_rows_at_age"].gt(0)]
            ax.plot(group["service_age_years"], 100 * group["worsening_probability"], color=color, lw=1.5, label=state)
            ax.scatter(support["service_age_years"], 100 * support["worsening_probability"], color=color, s=8)
        ax.axvspan(12, 16, color=GRAY, alpha=0.12, label="13–15 年龄缺口")
        ax.axvspan(20, 25, color=GRAY, alpha=0.07, label="高龄外推")
        ax.set(title=INDICATOR_LABELS[indicator], xlabel="服役年限（年）", ylabel="至少下降一档的概率（%）",
               xlim=(0, 25), ylim=(0, 102), xticks=range(0, 26, 5))
        ax.grid(axis="y")
        ax.set_axisbelow(True)
    axs[0].legend(loc="best", fontsize=7.5)
    return fig


def render_figures(directory, a, b, summaries, comparisons, plans, bands, hazards, specs):
    family, font_path = configure_fonts()
    # CFF fonts such as PingFang can use native vector outlines in the PDF backend.
    with TTFont(font_path, fontNumber=0, lazy=True) as font:
        pdf_fonttype = 3 if "CFF " in font or "CFF2" in font else 42
    plt.rcParams["svg.hashsalt"] = "Road_kg_Markov_5yr_v1"
    directory.mkdir()
    builders = ((_rolling_figure, (a,)), (_loro_figure, (b, summaries, comparisons)),
                (_planning_figure, (plans, bands)), (_hazard_figure, (hazards, specs)))
    with plt.rc_context({"pdf.fonttype": pdf_fonttype}), warnings.catch_warnings():
        warnings.filterwarnings("error", message=r"Glyph .* missing from font")
        warnings.filterwarnings("error", message=r"constrained_layout not applied.*")
        for stem, (build, args) in zip(FIGURE_STEMS, builders, strict=True):
            fig = build(*args)
            try:
                description = f"knowledge_kind = {KNOWLEDGE_KIND}"
                for ext, metadata in (
                    ("png", {"Description": description}),
                    ("pdf", {"Subject": description, "CreationDate": None, "ModDate": None}),
                    ("svg", {"Description": description, "Date": None}),
                ):
                    fig.savefig(directory / f"{stem}.{ext}", dpi=600, metadata=metadata)
            finally:
                plt.close(fig)
    return {"font": family, "font_file": font_path.name, "pdf_fonttype": pdf_fonttype,
            "dpi": 600, "formats": ["png", "pdf", "svg"]}


def report_text(a, a_audit, rolling_evidence, summary, comparisons, plans, bands, costs, config):
    long_a = a.loc[a["horizon"].eq(a.groupby("fold")["horizon"].transform("max"))
                   & a["model"].isin([MC0, MC2, MC3]) & a["cohort"].eq("uncensored")]
    a3 = a.loc[a["cohort"].eq("anchor_matched")].copy()
    a3["路径"] = a3["model"].map(lambda name: MODEL_STYLES[name][2])
    a3_h2 = a3.loc[a3["horizon"].eq(2) & a3["indicator"].eq(PCI)].set_index("model")
    pci_flow = a_audit.loc[a_audit["indicator"].eq(PCI)]
    a3_first = a_audit.loc[a_audit["fold"].eq("A3") & a_audit["horizon"].eq(1)]
    b5 = summary.loc[summary["horizon"].eq(5)]
    pci_b5 = b5.loc[b5["indicator"].eq(PCI) & b5["aggregation"].eq("micro")]
    best_b5 = pci_b5.loc[pci_b5["rps"].idxmin()]
    paired = comparisons.loc[comparisons["horizon"].eq(5) & comparisons["method"].eq(MC2)
                             & comparisons["reference"].eq(MC0) & comparisons["metric"].eq("rps")]
    pci_difference = paired.loc[paired["indicator"].eq(PCI)].iloc[0]
    c5 = plans.loc[plans["scope"].eq("network") & plans["horizon"].eq(5) & plans["model"].eq(MC2)].copy()
    ci = bands.loc[bands["scope"].eq("network") & bands["horizon"].eq(5) & bands["metric"].eq("warning_lane_km")]
    c5 = c5.merge(ci[["indicator", "scenario", "ci_low", "ci_high"]], on=["indicator", "scenario"], validate="one_to_one")
    pci2030 = c5.loc[c5["indicator"].eq(PCI)].set_index("scenario")
    c_path = plans.loc[plans["scope"].eq("network") & plans["scenario"].eq("3%") & plans["indicator"].eq(PCI)]
    cost5 = costs.loc[costs["scope"].eq("network") & costs["horizon"].eq(5)
                      & costs["scenario"].eq("3%") & costs["model"].eq(MC2)]
    lines = [
        f"---\nknowledge_kind: {KNOWLEDGE_KIND}\nyear_one_monotone: {json.dumps(HybridAnchoredMarkov.year_one_monotone)}\n---",
        "# 方法二 · 协变量驱动的非齐次马尔可夫链",
        "## 模型与数据口径",
        "以检测单元的 PCI、PQI、SRI 分档为状态，逐年更新服役年龄，按情景增长率更新重车流量，固定结构和车道属性。"
        "缺失和疑似异常的重车流量以缺失值进入模型。首个转移使用基准年协变量，重车增长情景从第二次转移开始分化。"
        "历史 PQI 保留封存的两位小数，逐条复核其与五项指标合成式的偏差。前瞻 PQI 的链式状态演变与 PCI、SRI 分开拟合。",
        "MC-0 使用全局经验频率。MC-1 按 0–5、5–10、10–25 年分层，样本少于 30 条的起始状态按 n/30 加权向全局转移收缩。"
        "MC-2 和 MC-Unconstrained 对每个起始状态拟合同一个累积 Logit，覆盖全部目的状态阈值。"
        "各阈值共享协变量斜率，分别估计截距。MC-2 将升档概率折入原档，MC-Unconstrained 保留全部转移。"
        "MC-3 拟合累积事件 CatBoost，"
        "在训练折内留出 20% 的 1 km 空间块供概率校准。训练与校准均有两类且拟合校准斜率为正时采用 Platt 校准。"
        "两类支持不足时使用相应未校准模型或确定性事件概率。",
        "受约束模型允许留在原档或降档，尾档吸收。经验模型将观测升档计入原档，累积模型将其计入未降档。"
        "缺少某起始状态的训练样本时保留该档。无约束对照允许升档和离开尾档。预警定义为 PCI < 90、PQI < 90、SRI < 80。",
        "“优”界点为 PCI 92、PQI 和 SRI 90。PQI 的 Q5 合并了 90 以下状态，规划表保留这一混合档。"
        "PQI 的良及以上预测率采用训练状态条件均值代理，评价表同时给出由状态分档确定的比例上下界。"
        "期望分数以训练状态条件均值加权，空档使用区间中点。训练状态支持表同时保留均值和中位数。"
        "RPS 按状态界点数归一化，TVD 与以 2 为底的 JSD 比较聚合状态分布。NLL 以 10⁻¹² 作为概率下限。"
        "预警 PR-AUC 按平均精确率计算，单一类别留空。百分点偏差取预测减观测。",
        "## A · 按时间滚动验证",
        "A1、A2、A3 分别在 2021、2022、2023 年起报。训练终点和养护证据分别按起报年截断。"
        "按路线、方向、车道和区间连接养护观测，合格证据取最早检测表年份，排除回填证据和早于养护标注年份的证据。"
        "2025 年截面与封存养护列逐条校验一致。表中迟到证据指起报年之后才使相应训练转移被标记的记录。",
        markdown_table(rolling_evidence),
        "评价的每个步长需要完整的逐年转移，各步按封存回顾养护标记筛选，且基准和终点须有对应评分。"
        "年度实测名册包括没有首步转移的基准单元。PQI 和 SRI 均使用 Full-5 基准，PCI 使用两种模式。"
        "检测表年份提供年度证据截面，实际归档日期和历史养护记录完整性仍有不确定性。",
        markdown_table(pci_flow[["fold", "horizon", "base_rows", "flagged_maintenance", "missing_transition", "scorable_rows"]]),
        "A3 各指标的首步观察覆盖如下。",
        markdown_table(a3_first[["indicator", "base_rows", "missing_transition", "flagged_maintenance", "scorable_rows"]]),
        "下表列出各起点的最长步长。完整模型与指标见[时间滚动结果](exp_a_rollout_metrics.csv)。",
        markdown_table(long_a[["fold", "horizon", "indicator", "model", "n", "rps", "tvd", "expected_mae"]]),
        "A3 的第 1 年采用 Pred-S2 封存 Hybrid 的无单调约束机器学习锚点，标记 `year_one_monotone: false`。"
        "Tobit 高斯以 point 为中心，分布在 0 和 100 两端的尾部概率归入端点。"
        "单侧共形限触及端点时，优先使用另一侧到 point 的距离估计尺度。极窄区间以 point 的单点质量表示。"
        "正尺度且 point = 100 时，PCI 的满分单点 S0 获得 0.5 的概率。"
        f"在 A3 第 2 年相同的 PCI 样本上，MC-2 的 TVD 为 {a3_h2.at[MC2, 'tvd']:.4f}，"
        f"Tobit 锚定后为 {a3_h2.at[f'Hybrid-Anchored+{MC2}', 'tvd']:.4f}。第 2–5 年使用单调马尔可夫链，第二年转移从基准年龄加一开始。",
        markdown_table(a3[["horizon", "indicator", "路径", "n", "rps", "tvd", "expected_mae"]]),
        "## B · 七路线留一验证",
        "留出路线的任何行或 1 km 空间块都未进入训练。其余路线使用截至 2025 年的观测，因此这是回顾性跨路线迁移检验。"
        "六条路线从 2020 年起报并进入五年汇总，河惠莞 S6 的起点为 2021 年，最长四年。样本级微平均按评价单元聚合，路线宏平均等权汇总各路线指标。",
        f"五年 PCI 微平均比较中，{best_b5['model']} 的 RPS 最低，为 {best_b5['rps']:.4f}。"
        f"MC-2 相对 MC-0 的配对差为 {pci_difference.mean_diff:+.4f}，"
        f"95% 区间为 [{pci_difference.ci_low:+.4f}, {pci_difference.ci_high:+.4f}]。",
        markdown_table(b5[["indicator", "model", "aggregation", "n", "routes", "rps", "tvd", "expected_mae"]]),
        f"下表给出 MC-2 减 MC-0 的第 5 年 RPS 配对差及 95% 区间，按 1 km 空间块重采样 {config['bootstrap_resamples']:,} 次。"
        "负值表示 MC-2 误差较低。完整配对表包含 RPS、期望分数 MAE 和 MSE。",
        markdown_table(paired[["indicator", "n_paired", "groups", "mean_diff", "ci_low", "ci_high"]]),
        "## C · 2026–2030 年网络情景",
        "以 2025 年已检测车道单元为固定网络，按封存的实测区间长度计算车道公里。PCI 覆盖全部基准 PCI 单元，PQI 和 SRI 覆盖五项齐全的子网。"
        "MC-2 和 MC-3 都给出纯链与混合锚定结果。锚点来自 CPU 上运行的 Pred-S4 封存 Hybrid 模型，训练终点截至 2024 年。"
        "纯链的拟合终点截至 2025 年。无新增养护、结构固定和指定年重车增长适用于纯链全程与锚定后的第 2–5 年。",
        f"MC-2 的 2030 年 PCI 预警里程在 0% 和 5% 重车增长情景下分别为 {pci2030.at['0%', 'warning_lane_km']:.1f} 和 "
        f"{pci2030.at['5%', 'warning_lane_km']:.1f} 车道公里。90% 区间以路线内 1 km 空间块重采样 {config['planning_band_resamples']} 次、固定各路线覆盖里程，"
        "反映已拟合模型下的空间构成变动。参数估计误差、未来单元状态随机性和情景外风险仍未量化。",
        markdown_table(c5[["indicator", "scenario", "lane_km", "warning_lane_km", "ci_low", "ci_high", "expected_score"]]),
        "3% 情景下各模型的 PCI 预警车道公里如下。",
        markdown_table(c_path.pivot(index="target_year", columns="model", values="warning_lane_km").reset_index()),
        "PCI S3（90 ≤ PCI < 92）作为本研究预防性观察带。费用情景以该档期望车道公里乘 3.75 m 假定车道宽度和相应批准参考单价，"
        "用于年度量纲换算。工法适用性、实际宽度、施工范围、结算价格及实施顺序需另行取证。同一段可能在多个年度落入观察带。",
        markdown_table(cost5[["cost_ref_id", "treatment_id", "reference_unit_price_yuan_per_m2", "preventive_watch_lane_km",
                              "descriptive_cost_equivalent_yuan", "reference_source_locator"]]),
        "13–15 年龄段缺少面板训练观测，20 年以上为训练年龄范围外推。图上的实点表示该起始状态和该年龄组合在训练中均有观测。"
        "固定其他协变量的年龄曲线展示模型关联，年龄与路线、结构及交通条件存在共变。"
        "五年终点迁移评估覆盖六条路线，新增加载的年度检测可用于复核预测区间外和高龄路段的表现。",
        "## 复现与审计",
        "运行 `.venv/bin/python -m scripts.prediction.run_markov_five_year`。"
        "[运行清单](manifest.json)记录配置、耗时、输入及产物哈希，八份保护清单的漂移均为空。"
        "[逐行验证预测](validation_predictions.parquet)保留面板行号和状态概率。"
        "[训练状态支持表](training_state_support.csv)保留各折样本量和代表分数。",
        "[图 1 时间滚动验证](figures/fig1_multi_horizon_rollout_metrics.pdf) · "
        "[图 2 跨路线验证](figures/fig2_loro_5yr_network_validation.pdf) · "
        "[图 3 全网规划](figures/fig3_network_2026_2030_planning.pdf) · "
        "[图 4 年龄与转移](figures/fig4_transition_hazards_by_age.pdf)",
    ]
    return "\n\n".join(lines) + "\n"


def main():
    started = perf_counter()
    config = read_yaml(CONFIG_PATH)
    if (ROOT / config["output_dir"]).resolve() != OUTPUT or (OUTPUT / "figures").is_symlink():
        raise ValueError("The Markov run requires its dedicated output directory")
    protected, inputs = verify_protected_manifests(config)
    print(f"Verified {len(protected)} protected manifests; no drift", flush=True)
    for path in (CONFIG_PATH, Path(__file__).resolve(), Path(markov_chain.__file__).resolve()):
        inputs[str(path.relative_to(ROOT))] = sha256_file(path)
    specs = load_state_spaces(config)
    panel, operational, trajectories = read_inputs(config, inputs)
    terminal_fit_flags = cutoff_maintenance_flag(panel, ROOT / config["database_path"], BASE_YEAR)
    if not terminal_fit_flags.eq(panel[MAINTENANCE_FLAG]).all():
        raise ValueError("2025 maintenance evidence flags differ from the sealed retrospective flags")
    training_panel = panel.drop(columns=MAINTENANCE_FLAG).assign(**{FIT_MAINTENANCE_FLAG: terminal_fit_flags})
    phase_seconds = {"verify_and_load": perf_counter() - started}
    torch.set_num_threads(4)
    with threadpool_limits(4):
        phase_start = perf_counter()
        a, trace_a, audit_a, support_a = experiment_a(panel, trajectories, terminal_fit_flags, specs, config)
        phase_seconds["experiment_a"] = perf_counter() - phase_start
        phase_start = perf_counter()
        b, trace_b, audit_b, support_b, splits = experiment_b(panel, trajectories, training_panel, specs, config)
        summaries, comparisons = summarize_loro(b, trace_b, support_b, specs, config)
        phase_seconds["experiment_b"] = perf_counter() - phase_start
        phase_start = perf_counter()
        plans, bands, costs, support_c, hazards = experiment_c(training_panel, operational, specs, config)
        phase_seconds["experiment_c"] = perf_counter() - phase_start

    rolling_evidence = support_a[["fold", "training_max_outcome_year", "train_panel_rows",
                                  "train_maintenance_flagged_by_cutoff_rows", "train_late_maintenance_evidence_rows"]].drop_duplicates()

    OUTPUT.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=OUTPUT, prefix=".markov-") as temporary:
        stage = Path(temporary)
        tables = {
            "exp_a_rollout_metrics": a, "exp_a_censoring_audit": audit_a,
            "exp_b_loro_route_metrics": b, "exp_b_loro_summary": summaries,
            "exp_b_loro_paired_bootstrap": comparisons, "exp_b_loro_censoring_audit": audit_b,
            "exp_b_loro_training_audit": splits, "exp_c_network_plan": plans,
            "exp_c_spatial_bootstrap_bands": bands, "exp_c_cost_equivalents": costs,
            "training_state_support": pd.concat([support_a, support_b, support_c], ignore_index=True),
            "transition_hazards_by_age": hazards,
        }
        for name, table in tables.items():
            table.assign(knowledge_kind=KNOWLEDGE_KIND).to_csv(stage / f"{name}.csv", index=False)
        traces = pd.concat([trace_a, trace_b], ignore_index=True)
        traces.to_parquet(stage / "validation_predictions.parquet", index=False, compression="zstd")
        (stage / "markov_5yr_report.md").write_text(
            report_text(a, audit_a, rolling_evidence, summaries, comparisons, plans, bands, costs, config), "utf-8",
        )
        figure_info = render_figures(stage / "figures", a, b, summaries, comparisons, plans, bands, hazards, specs)
        print("Figures written; rechecking all eight protected manifests before publication", flush=True)
        after, after_hashes = verify_protected_manifests(config)
        if after != protected or any(inputs[name] != digest for name, digest in after_hashes.items()):
            raise ValueError("Protected hashes changed during the run")
        for name in set(inputs) - set(after_hashes):
            if sha256_file(ROOT / name) != inputs[name]:
                raise ValueError(f"Run source or configuration changed: {name}")
        outputs = {str(path.relative_to(stage)): sha256_file(path) for path in sorted(stage.rglob("*")) if path.is_file()}
        phase_seconds["export_and_recheck"] = perf_counter() - started - sum(phase_seconds.values())
        manifest = {
            "method": "covariate_driven_inhomogeneous_markov_chain", "knowledge_kind": KNOWLEDGE_KIND,
            "config": str(CONFIG_PATH.relative_to(ROOT)), "settings": config,
            "runtime_seconds": perf_counter() - started, "phase_seconds": phase_seconds,
            "versions": {name: version(name) for name in ("numpy", "pandas", "scikit-learn", "catboost", "torch", "matplotlib")},
            "cpu_threads": 4, "pqi_weights": PQI_WEIGHTS, "frozen_test_read_authorized": True,
            "hybrid_anchor": {"year_one_model": HYBRID, "year_one_monotone": HybridAnchoredMarkov.year_one_monotone,
                              "distribution": "tobit_censored_gaussian", "latent_center": "point", "monotone_horizons": [2, 3, 4, 5]},
            "maintenance_screening": {"database_read_only": True, "terminal_cutoff_year": BASE_YEAR,
                                      "terminal_flag_parity_rows": len(panel), "rolling_fits": rolling_evidence.to_dict("records")},
            "rows": {"panel": len(panel), "trajectories": len(trajectories), "operational_2025": len(operational),
                     "validation_predictions": len(traces), **{name: len(table) for name, table in tables.items()}},
            "protected_manifest_checks": after, "protected_manifests_drift": [],
            "inputs_sha256": dict(sorted(inputs.items())), "outputs_sha256": outputs,
            "figures_sha256": {name: digest for name, digest in outputs.items() if name.startswith("figures/")},
            "figure_export": figure_info,
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")
        (OUTPUT / "figures").mkdir(exist_ok=True)
        for name in (*outputs, "manifest.json"):
            (stage / name).replace(OUTPUT / name)
    print(f"Published {len(outputs)} artifacts in {perf_counter() - started:.1f} s under {OUTPUT.relative_to(ROOT)}", flush=True)


if __name__ == "__main__":
    main()
