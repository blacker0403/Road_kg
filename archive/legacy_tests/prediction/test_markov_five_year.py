"""Markov transition, causal cohort, and five-year publication checks."""

import numpy as np
import pandas as pd
import pytest
from PIL import Image
from scipy.stats import norm
from threadpoolctl import threadpool_limits

from pavement_knowledge.prediction.models.markov_chain import (
    FIT_MAINTENANCE_FLAG, KNOWLEDGE_KIND, MAINTENANCE_FLAG, AgeStratifiedMarkovChain, CovariateGBDTMarkov,
    CovariateOrderedLogitMarkov, HomogeneousMarkovChain, HybridAnchoredMarkov, MarkovEstimator,
    UnconstrainedOrderedLogitMarkov, build_uncensored_horizon_cohorts, cutoff_maintenance_flag, encode_states,
    evaluate_markov_horizon, fit_state_medians, grade_groups, load_state_spaces, summarize_network_plan,
)
from scripts.prediction.run_markov_five_year import (
    CONFIG_PATH, FIGURE_STEMS, MC0, MC2, MC3, OUTPUT, PCI, ROOT, ROUTES, loro_training_panel,
    read_json, read_yaml, sha256_file, transition_hazards, verify_protected_manifests,
)

CONFIG = read_yaml(CONFIG_PATH)
SPECS = load_state_spaces(CONFIG)
PCI_SPEC = SPECS[PCI]


@pytest.mark.parametrize("indicator, boundaries", [
    (PCI, [100, 96, 92, 90, 85, 80]), ("pqi", [98, 96, 94, 92, 90]), ("sri", [95, 90, 85, 80]),
])
def test_state_boundaries_and_missing_scores(indicator, boundaries):
    spec = SPECS[indicator]
    np.testing.assert_array_equal(encode_states(boundaries, spec), np.arange(len(boundaries)))
    np.testing.assert_array_equal(encode_states(np.nextafter(boundaries, -np.inf), spec), np.arange(1, spec.n_states))
    np.testing.assert_array_equal(encode_states([100.01, 0, np.nan, np.inf], spec), [0, spec.n_states - 1, -1, -1])
    assert fit_state_medians(boundaries, np.arange(len(boundaries)), spec)[-1] == boundaries[-1] / 2


def transition_frame():
    ages = np.tile(np.arange(1, 13), 3)
    return pd.DataFrame({
        "pci_standard_t": np.repeat([100, 94, 78], 12),
        "target_pci_standard_t1": [100, 99, 99, 95, 100, 92, 98, 88, 94, 87, 90, 89,
                                  98, 97, 96, 94, 93, 92, 91, 90, 88, 81, 78, 93] + [94] * 12,
        FIT_MAINTENANCE_FLAG: False, "service_age_years": ages, "heavy_vehicle_veh_per_day": ages * 100,
        "surface_thickness_cm": 12, "traffic_is_suspected_outlier": False,
        "spatial_block_id": [f"block{i % 6}" for i in range(len(ages))],
    })


@pytest.mark.parametrize("estimator", [HomogeneousMarkovChain, AgeStratifiedMarkovChain,
                                      CovariateOrderedLogitMarkov, CovariateGBDTMarkov])
def test_probability_simplex_and_absorbing_tail(estimator):
    rows = transition_frame()
    with threadpool_limits(4):
        model = estimator().fit(rows, PCI, PCI_SPEC)
        matrix = model.predict_step_matrix(rows, step_offset=2, traffic_growth=0.05)
        probs = model.propagate(rows, [0, 1, 3, 5])
    assert matrix.shape == (len(rows), 7, 7)
    assert np.all((matrix >= 0) & (matrix <= 1))
    np.testing.assert_allclose(matrix.sum(axis=2), 1.0)
    assert not np.any(np.tril(matrix, k=-1))
    np.testing.assert_array_equal(matrix[:, -1, -1], np.ones(len(rows)))
    for probability in probs.values():
        assert np.all((probability >= 0) & (probability <= 1))
        np.testing.assert_allclose(probability.sum(axis=1), 1.0)
    assert np.all(probs[5][:, -1] >= probs[1][:, -1] - 1e-12)


def test_unconstrained_ablation_shares_all_ordinal_threshold_fits():
    rows = transition_frame()
    constrained_model = CovariateOrderedLogitMarkov().fit(rows, PCI, PCI_SPEC)
    ablation_model = UnconstrainedOrderedLogitMarkov().fit(rows, PCI, PCI_SPEC)
    constrained = constrained_model.predict_step_matrix(rows)
    ablation = ablation_model.predict_step_matrix(rows)
    np.testing.assert_allclose(ablation.sum(axis=2), 1)
    assert (ablation[:, 2, 1] > 0).all()
    assert np.all(ablation[:, -1, 2] == 1)
    assert np.all(constrained[:, -1, -1] == 1)
    for state, (rates, active, classifier) in ablation_model.models_.items():
        reference_rates, reference_active, reference_classifier = constrained_model.models_[state]
        assert len(rates) == PCI_SPEC.n_states - 1
        np.testing.assert_array_equal(rates, reference_rates)
        np.testing.assert_array_equal(active, reference_active)
        if classifier is not None:
            np.testing.assert_allclose(classifier.coef_, reference_classifier.coef_)
            np.testing.assert_allclose(classifier.intercept_, reference_classifier.intercept_)
    for state in range(PCI_SPEC.n_states):
        np.testing.assert_allclose(constrained[:, state, state + 1:], ablation[:, state, state + 1:])
        np.testing.assert_allclose(constrained[:, state, state], ablation[:, state, :state + 1].sum(axis=1))


def test_age_shrinkage_and_gating():
    rows = pd.DataFrame({"pci_standard_t": [100] * 5, "target_pci_standard_t1": [100, 95, 95, 79, np.nan],
                         FIT_MAINTENANCE_FLAG: [False, False, False, True, False],
                         MAINTENANCE_FLAG: [True] * 5, "service_age_years": [5, 6, 11, 5, 5]})
    age = AgeStratifiedMarkovChain().fit(rows, PCI, PCI_SPEC)
    matrix = age.predict_step_matrix(rows.iloc[:1])
    assert age.origin_counts_[0] == 3
    assert matrix[0, 0, 2] == pytest.approx((29 / 30) * (2 / 3))
    assert age.predict_step_matrix(rows.iloc[:1], 1)[0, 0, 2] == pytest.approx(1 / 30 + (29 / 30) * (2 / 3))


def test_logit_is_continuous_in_age_and_masks_flagged_heavy_traffic():
    rows = transition_frame()
    model = CovariateOrderedLogitMarkov().fit(rows, PCI, PCI_SPEC)
    profile = rows.iloc[[0, 1, 2, 3]].assign(
        service_age_years=[13.999999, 14, 14.000001, 14],
        traffic_is_suspected_outlier=True, heavy_vehicle_veh_per_day=[1, 10, 100, 9e8],
    )
    a, b, c, d = model.predict_step_matrix(profile)
    assert np.max(np.abs(a - c)) < 1e-6
    np.testing.assert_array_equal(b, d)


def test_cumulative_gbdt_handles_mixed_labels_with_constant_features():
    constant = pd.DataFrame({"pci_standard_t": [100, 100], "target_pci_standard_t1": [80, 79], FIT_MAINTENANCE_FLAG: False})
    model = CovariateGBDTMarkov().fit(constant, PCI, PCI_SPEC)
    np.testing.assert_allclose(model.predict_step_matrix(constant)[:, 0, 5:], 0.5)


def test_horizon_cohorts_exclude_gaps_and_maintenance_without_using_later_flags():
    interventions = {"clean": [False, False, True], "later": [False, True, False],
                     "unknown": [False, pd.NA, False], "gap": [False, None, False], "early": [True, False, False]}
    panel = pd.DataFrame([
        {"segment_id": name, "as_of_year": 2021 + i, "after_eval_year": 2022 + i, MAINTENANCE_FLAG: flag,
         "pci_standard_t": 100 - 2 * i, "target_pci_standard_t1": 98 - 2 * i}
        for name, flags in interventions.items() for i, flag in enumerate(flags) if flag is not None
    ])
    panel[MAINTENANCE_FLAG] = panel[MAINTENANCE_FLAG].astype("boolean")
    cohorts, audit = build_uncensored_horizon_cohorts(panel, 2021, [1, 2, 3], indicators=(PCI,))
    assert set(cohorts[1]["segment_id"]) == {"clean", "later", "unknown", "gap"}
    assert cohorts[2]["segment_id"].tolist() == ["clean"]
    assert cohorts[2]["observed_pci_standard"].tolist() == [96]
    assert cohorts[3].empty
    assert audit[["flagged_maintenance", "unknown_maintenance", "missing_transition", "scorable_rows"]].values.tolist() == [
        [1, 0, 0, 4], [2, 1, 1, 1], [3, 1, 1, 0],
    ]


def test_baseline_roster_counts_first_step_losses_with_mode_specific_denominators():
    roster = pd.DataFrame({
        "segment_id": ["full_missing", "fallback", "full_retained", "fallback_missing"],
        "evaluation_year": 2023, "input_mode": ["full_5", "pci_fallback", "full_5", "pci_fallback"],
    })
    panel = roster.iloc[[2, 1]].assign(
        as_of_year=2023, after_eval_year=2024, pci_standard_t=98, eval_only_pqi_t=[95, np.nan], sri_t=95,
        target_pci_standard_t1=97, target_pqi_t1=[94, np.nan], target_sri_t1=94,
        **{MAINTENANCE_FLAG: False},
    )
    cohorts, audit = build_uncensored_horizon_cohorts(panel, 2023, [1], baseline_roster_df=roster)
    assert audit[["base_rows", "missing_transition", "scorable_rows"]].values.tolist() == [[4, 2, 2], [2, 1, 1], [2, 1, 1]]
    assert cohorts[1].index.equals(panel.index)
    assert cohorts[1]["observed_sri"].notna().tolist() == [True, False]


def test_cutoff_maintenance_flag_reproduces_seal_at_2025_and_excludes_late_evidence():
    panel = pd.read_parquet(ROOT / CONFIG["panel_path"], columns=[
        "panel_row_id", "segment_id", "as_of_year", "after_eval_year", MAINTENANCE_FLAG,
    ]).set_index("panel_row_id").iloc[::-1]
    database = ROOT / CONFIG["database_path"]
    terminal = cutoff_maintenance_flag(panel, database, 2025)
    pd.testing.assert_series_equal(terminal, panel[MAINTENANCE_FLAG].rename(FIT_MAINTENANCE_FLAG))
    for cutoff, flagged, late in [(2021, 1247, 0), (2022, 1297, 556), (2023, 1398, 1502)]:
        training = panel.loc[panel["after_eval_year"].le(cutoff)]
        by_cutoff = cutoff_maintenance_flag(training, database, cutoff)
        final_flags = terminal.loc[training.index]
        assert by_cutoff.sum() == flagged and (final_flags & ~by_cutoff).sum() == late
        assert not (by_cutoff & ~final_flags).any()


def test_loro_training_isolates_route_not_just_year():
    panel = pd.DataFrame({"route_id": ["test", "train", "test", "train"], "as_of_year": [2020, 2020, 2024, 2024]})
    assert loro_training_panel(panel, "test")["route_id"].tolist() == ["train", "train"]
    with pytest.raises(ValueError, match="Unknown held-out route"):
        loro_training_panel(panel, "missing")


@pytest.mark.parametrize("indicator", [PCI, "pqi", "sri"])
def test_hybrid_tobit_preserves_tails_and_uses_unclipped_scale(indicator):
    spec = SPECS[indicator]
    anchors = pd.DataFrame({
        "point": [94, 100, 55, 97, 96], "p10": [88, 94, 0, 0, 96],
        "p50": [90, 97, 40, 80, 98], "p90": [98, 100, 90, 100, 100],
    })
    probs = HybridAnchoredMarkov.project_anchor(anchors, spec)
    thresholds = np.array(spec.lower_bounds)
    z80 = 1.2815515655446004
    scales = np.array([5, 6, 35, 50, 2]) / z80  # interior, upper clip, lower clip, both, unusable side
    for row, mu, sigma in zip(probs, anchors["point"], scales):
        dist = norm(loc=mu, scale=sigma)
        cdf = dist.cdf(thresholds)
        expected = np.r_[dist.sf(thresholds[0]), cdf[:-1] - cdf[1:], cdf[-1]]
        np.testing.assert_allclose(row, expected, rtol=0, atol=1e-14)
    np.testing.assert_allclose(probs.sum(axis=1), 1.0)
    assert (probs >= 0).all()
    if indicator == PCI:
        assert probs[1, 0] == 0.5
    else:
        assert probs[1, 0] > 0.5


def test_hybrid_year_one_can_improve_then_uses_monotone_transition_clock():
    rows = pd.DataFrame({"pci_standard_t": [78, 99], "service_age_years": [3, 7]}, index=["unit-a", "unit-b"])
    anchors = pd.DataFrame({"point": [100, 97], "p10": [100, 90], "p90": [100, 100]}, index=rows.index)

    class RecordingTail(MarkovEstimator):
        name = MC2
        spec = PCI_SPEC

        def __init__(self):
            self.calls = []

        def predict_step_matrix(self, rows_df, step_offset=0, traffic_growth=0.0):
            self.calls.append((step_offset, list(rows_df["service_age_years"] + step_offset), traffic_growth))
            return np.broadcast_to(np.eye(7)[np.minimum(np.arange(7) + step_offset, 6)], (len(rows_df), 7, 7))

    tail = RecordingTail()
    model = HybridAnchoredMarkov(tail, anchors)
    predicted = model.propagate(rows, [1, 2, 3], traffic_growth=0.03)
    assert model.year_one_monotone is False
    assert tail.calls == [(1, [4, 8], 0.03), (2, [5, 9], 0.03)]
    assert model.predict_step_matrix(rows)[0, 6, 0] == 1
    assert np.tril(model.predict_step_matrix(rows, step_offset=1), k=-1).sum() == 0
    np.testing.assert_array_equal(predicted[1][0], np.eye(7)[0])
    np.testing.assert_array_equal(predicted[2][0], np.eye(7)[1])
    np.testing.assert_array_equal(predicted[3][0], np.eye(7)[3])


def test_horizon_metrics_and_lane_km_weighting():
    rows = pd.DataFrame({"route_id": ["a", "b"], "segment_length_m": [100, 50], "observed_pci_standard": [100, 78]})
    probabilities = np.eye(7)[[0, 6]]
    medians = fit_state_medians([100, 78], [0, 6], PCI_SPEC)
    metrics = evaluate_markov_horizon(rows, probabilities, PCI, PCI_SPEC, medians)
    assert all(metrics[key] == 0 for key in ("tvd", "js_divergence", "rps", "nll", "expected_mae", "above_warning_err_pp"))
    assert metrics["warning_pr_auc"] == 1
    assert grade_groups(SPECS["pqi"])["mixed_below_excellent"] == (5,)
    plan = summarize_network_plan(rows, {1: probabilities}, PCI, PCI_SPEC, medians, 2025, MC2, "0%")
    aggregate = plan.loc[plan["route_id"].eq("NETWORK")].iloc[0]
    assert aggregate["lane_km"] == pytest.approx(0.15)
    assert aggregate["warning_lane_km"] == pytest.approx(0.05)
    assert aggregate["grade_excellent_pct"] == pytest.approx(100 * 2 / 3)
    assert aggregate["knowledge_kind"] == KNOWLEDGE_KIND


def test_training_conditional_means_drive_score_and_good_or_better_proxy():
    spec = SPECS["pqi"]
    training = pd.DataFrame({"pqi_t": [79, 79, 88], "target_pqi_t1": [79, 79, 88], FIT_MAINTENANCE_FLAG: False})
    model = HomogeneousMarkovChain().fit(training, "pqi", spec)
    assert model.state_medians_[-1] == 79
    assert model.state_means_[-1] == 82
    assert model.state_means_[0] == model.state_medians_[0] == 99
    cohort = pd.DataFrame({"route_id": ["route"], "segment_length_m": [100], "observed_pqi": [79]})
    probs = np.eye(spec.n_states)[[-1]]
    metrics = evaluate_markov_horizon(cohort, probs, "pqi", spec, model.state_means_)
    assert metrics["row_expected_score"].tolist() == [82]
    assert metrics["expected_mae"] == metrics["expected_rmse"] == metrics["expected_bias"] == 3
    assert metrics["good_or_better_err_pp"] == 100
    plan = summarize_network_plan(cohort, {1: probs}, "pqi", spec, model.state_means_, 2025, MC0, "0%")
    assert plan["expected_score"].eq(82).all() and plan["good_or_better_pct"].eq(100).all()


def test_transition_hazard_support_is_per_origin_and_age():
    training = transition_frame().assign(total_thickness_cm=45, design_deflection_001mm=18,
                                         is_main_driving_lane=True, structure_category="A", base_category="B",
                                         wearing_material_family="C")
    training.loc[(training["service_age_years"].eq(1) & training["pci_standard_t"].eq(94)), FIT_MAINTENANCE_FLAG] = True
    model = CovariateOrderedLogitMarkov().fit(training, PCI, PCI_SPEC)
    hazards = transition_hazards(training, PCI_SPEC, model, CONFIG)
    age_one = hazards.loc[hazards["service_age_years"].eq(1)].set_index("origin_state")["training_rows_at_age"]
    assert age_one.to_dict() == {"S0": 1, "S1": 0, "S2": 0, "S3": 0, "S4": 0, "S5": 0, "S6": 1}
    np.testing.assert_array_equal(hazards.groupby("origin_state")["training_rows_at_age"].sum(), model.origin_counts_)


@pytest.fixture(scope="module")
def manifest():
    return read_json(OUTPUT / "manifest.json")


def test_release_hashes_and_all_eight_protected_manifests(manifest):
    audit, protected_hashes = verify_protected_manifests(CONFIG)
    assert len(audit) == 8
    assert all(check["drift"] == [] for check in audit.values())
    assert manifest["protected_manifests_drift"] == []
    assert manifest["protected_manifest_checks"] == audit
    assert {name: manifest["inputs_sha256"][name] for name in protected_hashes} == protected_hashes
    for name, digest in manifest["inputs_sha256"].items():
        assert sha256_file(ROOT / name) == digest
    assert manifest["knowledge_kind"] == KNOWLEDGE_KIND
    actual = {str(path.relative_to(OUTPUT)) for path in OUTPUT.rglob("*") if path.is_file()}
    assert actual == set(manifest["outputs_sha256"]) | {"manifest.json"}
    for name, digest in manifest["outputs_sha256"].items():
        assert sha256_file(OUTPUT / name) == digest
        if name.endswith(".csv"):
            assert pd.read_csv(OUTPUT / name, usecols=["knowledge_kind"])["knowledge_kind"].eq(KNOWLEDGE_KIND).all()
    report = (OUTPUT / "markov_5yr_report.md").read_text("utf-8")
    assert "knowledge_kind: model_prediction" in report and "year_one_monotone: false" in report
    assert manifest["hybrid_anchor"]["year_one_monotone"] is False
    assert manifest["hybrid_anchor"]["monotone_horizons"] == [2, 3, 4, 5]
    assert manifest["hybrid_anchor"]["latent_center"] == "point"
    screening = manifest["maintenance_screening"]
    assert screening["database_read_only"] is True
    assert screening["terminal_flag_parity_rows"] == manifest["rows"]["panel"]
    assert [fold["train_late_maintenance_evidence_rows"] for fold in screening["rolling_fits"]] == [0, 556, 1502]


def test_publication_figures_have_all_formats_and_provenance(manifest):
    assert set(manifest["figures_sha256"]) == {f"figures/{stem}.{ext}" for stem in FIGURE_STEMS for ext in ("png", "pdf", "svg")}
    for stem in FIGURE_STEMS:
        with Image.open(OUTPUT / "figures" / f"{stem}.png") as png:
            assert png.info["dpi"] == pytest.approx((600, 600), abs=0.01)
            assert "model_prediction" in png.info["Description"]
            assert min(png.size) > 2000
        assert b"%PDF" in (OUTPUT / "figures" / f"{stem}.pdf").read_bytes()[:8]
        assert "model_prediction" in (OUTPUT / "figures" / f"{stem}.svg").read_text("utf-8")


def test_experiment_a_chronological_training_and_paired_hybrid_endpoints():
    metrics = pd.read_csv(OUTPUT / "exp_a_rollout_metrics.csv")
    assert metrics["training_max_outcome_year"].eq(metrics["base_year"]).all()
    assert metrics.groupby("fold")["horizon"].max().to_dict() == {"A1": 4, "A2": 3, "A3": 2}
    matched = metrics.loc[metrics["cohort"].eq("anchor_matched")]
    assert set(matched["fold"]) == {"A3"}
    for _, group in matched.groupby(["horizon", "indicator"]):
        assert group["n"].nunique() == 1
        assert set(group["model"]) == {MC2, MC3, f"Hybrid-Anchored+{MC2}", f"Hybrid-Anchored+{MC3}"}


def test_a3_archived_point_ceiling_has_half_mass_at_s0():
    anchors = pd.read_parquet(ROOT / CONFIG["val_predictions_s2_path"], filters=[("model", "==", "M3+M1-Hybrid")],
                              columns=["panel_row_id", "pci_standard_forecast", "pci_standard_conformal_p10"])
    ceiling = anchors.loc[anchors["pci_standard_forecast"].eq(100) & anchors["pci_standard_conformal_p10"].lt(99.99)]
    rows = pd.read_parquet(OUTPUT / "validation_predictions.parquet", columns=["panel_row_id", "state_0_prob"], filters=[
        ("fold", "==", "A3"), ("horizon", "==", 1), ("indicator", "==", PCI), ("model", "==", f"Hybrid-Anchored+{MC2}"),
    ])
    selected = rows.loc[rows["panel_row_id"].isin(ceiling["panel_row_id"])]
    assert len(selected) > 0
    np.testing.assert_array_equal(selected["state_0_prob"], np.full(len(selected), 0.5))


def test_validation_audits_include_initial_losses_and_only_score_full_5_subindices():
    for prefix, metric_file in [("exp_a", "rollout_metrics"), ("exp_b_loro", "route_metrics")]:
        audit = pd.read_csv(OUTPUT / f"{prefix}_censoring_audit.csv")
        results = pd.read_csv(OUTPUT / f"{prefix}_{metric_file}.csv").query("cohort == 'uncensored' and model == @MC2")
        keys = ["fold", "horizon", "indicator"]
        pd.testing.assert_series_equal(results.set_index(keys)["n"].sort_index(),
                                       audit.set_index(keys)["scorable_rows"].sort_index(), check_names=False)
        assert audit["base_rows"].eq(audit[["missing_transition", "flagged_maintenance", "unknown_maintenance", "uncensored_rows"]].sum(axis=1)).all()
        if prefix == "exp_a":
            a3_first = audit.query("fold == 'A3' and horizon == 1").set_index("indicator")
            assert a3_first.loc[PCI, ["base_rows", "missing_transition", "scorable_rows"]].tolist() == [11742, 36, 10769]
            assert a3_first.loc["sri", ["base_rows", "missing_transition"]].tolist() == [8944, 18]
            assert a3_first.loc["pqi", ["base_rows", "missing_transition"]].tolist() == [8944, 18]
    rows = pd.read_parquet(OUTPUT / "validation_predictions.parquet", columns=["panel_row_id"],
                           filters=[("indicator", "in", ["pqi", "sri"]), ("model", "==", MC2)])
    modes = pd.read_parquet(ROOT / CONFIG["panel_path"], columns=["panel_row_id", "input_mode"]).set_index("panel_row_id")
    assert modes.loc[rows["panel_row_id"].unique(), "input_mode"].eq("full_5").all()


def test_archived_validation_rows_have_continuous_unflagged_paths():
    columns = ["segment_id", "base_year", "horizon", "observed_score"]
    traces = pd.read_parquet(OUTPUT / "validation_predictions.parquet", columns=columns, filters=[
        ("indicator", "==", PCI), ("model", "==", MC2), ("cohort", "==", "uncensored"),
    ]).drop_duplicates()
    panel = pd.read_parquet(ROOT / CONFIG["panel_path"], columns=[
        "segment_id", "as_of_year", MAINTENANCE_FLAG, "target_pci_standard_t1",
    ]).set_index(["segment_id", "as_of_year"])
    for horizon, cohort in traces.groupby("horizon"):
        for offset in range(horizon):
            keys = pd.MultiIndex.from_arrays([cohort["segment_id"], cohort["base_year"] + offset])
            linked = panel.reindex(keys)
            assert linked[MAINTENANCE_FLAG].eq(False).all()
        np.testing.assert_array_equal(linked["target_pci_standard_t1"], cohort["observed_score"])


def test_experiment_b_held_out_routes_and_summary_recreate_from_traces():
    isolation = pd.read_csv(OUTPUT / "exp_b_loro_training_audit.csv")
    assert set(isolation["held_out_route"]) == set(ROUTES)
    assert not isolation[["held_out_route_rows_in_training", "held_out_blocks_in_training"]].to_numpy().any()
    for row in isolation.itertuples():
        assert set(row.train_routes.split("|")) == set(ROUTES) - {row.held_out_route}
        assert row.maximum_horizon == (4 if row.held_out_route == "S6_HEHUIGUAN" else 5)
    summary = pd.read_csv(OUTPUT / "exp_b_loro_summary.csv")
    route = pd.read_csv(OUTPUT / "exp_b_loro_route_metrics.csv").query("base_year == 2020 and horizon == 5 and indicator == @PCI and model == @MC2")
    h5 = summary.query("horizon == 5 and indicator == @PCI and model == @MC2").set_index("aggregation")
    assert h5.loc["micro", "routes"] == 6
    assert h5.loc["micro", "n"] == route["n"].sum()
    assert h5.loc["route_macro", "rps"] == pytest.approx(route["rps"].mean())
    trace = pd.read_parquet(OUTPUT / "validation_predictions.parquet",
                            filters=[("experiment", "==", "B"), ("horizon", "==", 5), ("indicator", "==", PCI), ("model", "==", MC2)])
    assert trace["knowledge_kind"].eq(KNOWLEDGE_KIND).all()
    assert h5.loc["micro", "rps"] == pytest.approx(trace["row_rps"].mean())
    probs = trace[[f"state_{i}_prob" for i in range(7)]]
    np.testing.assert_allclose(probs.sum(axis=1), 1)
    support = pd.read_csv(OUTPUT / "training_state_support.csv")
    means = support.query("experiment == 'B' and indicator == @PCI").pivot(index="fold", columns="state", values="score_mean")
    expected = (probs.to_numpy() * means.loc[trace["route_id"], list(PCI_SPEC.labels)].to_numpy()).sum(axis=1)
    np.testing.assert_allclose(trace["row_expected_score"], expected)
    assert h5.loc["micro", "expected_mae"] == pytest.approx(np.abs(expected - trace["observed_score"]).mean())
    pairs = pd.read_csv(OUTPUT / "exp_b_loro_paired_bootstrap.csv")
    pair = pairs.query("indicator == @PCI and horizon == 5 and method == @MC2 and reference == @MC0 and metric == 'rps'").iloc[0]
    assert pair["n_paired"] == len(trace) and pair["resamples"] == 2000
    assert pair["mean_diff"] == pytest.approx(pair["mean_a"] - pair["mean_b"])


def test_experiment_c_coverage_traffic_clock_warning_bands_and_costs():
    plans = pd.read_csv(OUTPUT / "exp_c_network_plan.csv")
    network = plans.loc[plans["route_id"].eq("NETWORK")]
    routes = plans.loc[~plans["route_id"].eq("NETWORK")]
    assert set(network["target_year"]) == set(range(2026, 2031))
    assert set(network["scenario"]) == {"0%", "3%", "5%"}
    assert network.loc[network["indicator"].eq(PCI), "n"].eq(14744).all()
    assert network.loc[network["indicator"].ne(PCI), "n"].eq(8925).all()
    keys = ["indicator", "model", "scenario", "horizon"]
    for col in ("lane_km", "warning_lane_km"):
        np.testing.assert_allclose(network.set_index(keys)[col].sort_index(), routes.groupby(keys)[col].sum().sort_index())
    support = pd.read_csv(OUTPUT / "training_state_support.csv").query("experiment == 'C'")
    hazards = pd.read_csv(OUTPUT / "transition_hazards_by_age.csv")
    counts = hazards.groupby(["indicator", "origin_state"])["training_rows_at_age"].sum()
    for indicator, spec in SPECS.items():
        subset = network.loc[network["indicator"].eq(indicator)]
        shares = subset[[f"state_{label}_pct" for label in spec.labels]]
        means = support.loc[support["indicator"].eq(indicator)].set_index("state").loc[list(spec.labels)]
        np.testing.assert_allclose(shares.sum(axis=1), 100)
        np.testing.assert_allclose(subset["expected_score"], shares.to_numpy() @ means["score_mean"] / 100)
        np.testing.assert_array_equal(counts.loc[indicator], means["train_origin_state_rows"])
    for _, group in network.groupby(["indicator", "model", "scenario"]):
        assert (np.diff(group.sort_values("horizon")["warning_lane_km"]) >= -1e-9).all()
    for _, group in network.loc[network["horizon"].eq(1)].groupby(["indicator", "model"]):
        np.testing.assert_allclose(group["warning_lane_km"], group["warning_lane_km"].iloc[0])
    bands = pd.read_csv(OUTPUT / "exp_c_spatial_bootstrap_bands.csv")
    assert bands["resamples"].eq(200).all() and bands["confidence_level"].eq(0.9).all()
    assert bands["ci_low"].le(bands["ci_high"]).all() and set(bands["model"]) == {MC2}
    costs = pd.read_csv(OUTPUT / "exp_c_cost_equivalents.csv")
    assert set(costs["cost_ref_id"]) == {"CREF_012", "CREF_013"}
    assert costs["reference_review_status"].eq("approved").all()
    assert costs["lane_width_basis"].eq("scenario_assumed_lane_width_not_fact").all()
    np.testing.assert_allclose(costs["descriptive_cost_equivalent_yuan"],
                               costs["preventive_watch_lane_km"] * 1000 * 3.75 * costs["reference_unit_price_yuan_per_m2"])
