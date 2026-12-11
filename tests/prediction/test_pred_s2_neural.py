"""Pred-S2 neural behavior, fold isolation, and frozen-input regressions."""

from dataclasses import replace
from io import FileIO
import json
from pathlib import Path
import platform

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("sklearn")

from pavement_knowledge.evaluation.research_support import sha256_file
from pavement_knowledge.prediction.case_priors import PRIOR_REF_COLUMNS
from pavement_knowledge.prediction.conformal import BatchForecast, SplitConformalForecaster
from pavement_knowledge.prediction.evaluation import load_panel_split, panel_row_groups, read_panel_footer
from pavement_knowledge.prediction.models import MODE_INDICES
from pavement_knowledge.prediction.models.hybrid_ensemble import (
    HybridEnsemble, fit_chronological_weights, split_hybrid_calibration,
)
from pavement_knowledge.prediction.models.kg_stmtn import (
    AS_OF_MAINTENANCE_FLAGS, GatedContext, K3Penalty, K3Settings, KGSTMTN, KGSTMTNRegressor,
    NeuralFeaturePreprocessor, NeuralSettings,
    _calibrate_tau, _targets,
)
from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi
from pavement_knowledge.prediction.panel_builder import CATEGORICAL_FEATURES, SHORT_NAMES, feature_columns
from pavement_knowledge.prediction.schemas import PredictionRequest

ROOT = Path(__file__).resolve().parents[2]
GROUPS = ("base", "k1", "k2")
FAST = replace(NeuralSettings(), temporal_width=6, hidden_width=8, dropout=0, batch_size=48, epochs=3)


@pytest.fixture(scope="module", autouse=True)
def cpu_threads():
    previous = torch.get_num_threads()
    torch.set_num_threads(1)
    yield
    torch.set_num_threads(previous)


@pytest.fixture(scope="module")
def transitions():
    columns = set(feature_columns("full_5", GROUPS) + feature_columns("pci_fallback", GROUPS))
    records = []
    for year in range(2020, 2024):
        for i in range(32):
            full = i % 2 == 1
            route = f"R{i // 8}"
            record = {name: "sample" if name in CATEGORICAL_FEATURES else float(i % 5) for name in columns}
            record.update(
                segment_id=f"S{i}", panel_row_id=len(records), source_record_ids=[f"SRC{i}-{year}"],
                route_id=route, spatial_block_id=f"{route}_KM{i // 4:03d}", as_of_year=year, after_eval_year=year + 1,
                split="train" if year < 2023 else "val", is_frozen_test=False,
                input_mode="full_5" if full else "pci_fallback", eval_target_full_5=full,
                eval_only_is_natural_regime=i % 5 != 0,
                has_same_year_t_maint=i % 7 == 0, has_same_year_t_direction_candidate_maint=i % 11 == 0,
                has_maint_conflict_le_t=i % 13 == 0,
                hist_prior_ref_row_ids_t=[11, 12], hist_pci_prior_ref_row_ids_t=[13],
                is_structure_boundary_t=False, gated_neighbor_count_t=2, adjacent_lane_count_t=1,
                has_hist_prior_t=True, has_hist_pci_prior_t=True, traffic_is_suspected_outlier=False,
            )
            for j, name in enumerate(SUBINDICES):
                values = 87.0 + i / 4 + j / 4
                record[f"{name}_t"] = values if full or j == 0 else np.nan
                record[f"mask_{SHORT_NAMES[name]}_t"] = full or j == 0
                record[f"{name}_t_minus_1"] = values + 0.4
                record[f"{name}_t_minus_2"] = values + 0.8 if year > 2020 else np.nan
                record[f"target_{name}_t1"] = values + 0.6 - (i % 7) / 3
                record[f"target_delta_{name}"] = record[f"target_{name}_t1"] - record[f"{name}_t"]
            record["target_pqi_t1"] = (
                synthesize_pqi(*(record[f"target_{name}_t1"] for name in SUBINDICES)) if full else np.nan
            )
            records.append(record)
    rows = pd.DataFrame(records)
    return (
        rows.loc[rows["as_of_year"].lt(2023)],
        rows.loc[rows["as_of_year"].lt(2022)],
        rows.loc[rows["as_of_year"].eq(2022)],
        rows.loc[rows["as_of_year"].eq(2023)],
    )


@pytest.fixture(scope="module")
def forecaster(transitions):
    train, subtrain, cal, _ = transitions
    args = dict(settings=FAST, regularization=K3Settings(), adapter_width=4, device="cpu")
    return SplitConformalForecaster(
        KGSTMTNRegressor(**args), KGSTMTNRegressor(quantile=True, **args), alpha=0.20,
    ).fit(train, subtrain, cal)


def test_mps_neural_forward_backward_is_repeatable(transitions):
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        assert torch.backends.mps.is_built() and torch.backends.mps.is_available()
    elif not torch.backends.mps.is_available():
        pytest.skip("An MPS device is required for this hardware test")
    rows = transitions[0].iloc[:16]
    prep = NeuralFeaturePreprocessor().fit(rows, rows["input_mode"])
    batch = {name: torch.tensor(value, device="mps") for name, value in prep.transform(rows, rows["input_mode"]).items()}

    def run():
        torch.manual_seed(42)
        net = KGSTMTN(prep, FAST, quantile=True, adapter_width=4).to("mps")
        torch.nn.init.constant_(net.heads["full_5"].deep.weight, 0.05)
        output, gates = net(batch)
        assert output.device.type == gates.device.type == "mps"
        output.square().mean().backward()
        gradients = [net.gru.weight_ih_l0.grad, net.embeddings[0].weight.grad]
        for gradient in gradients:
            assert gradient.device.type == "mps" and torch.count_nonzero(gradient).item() > 0
        return tuple(tensor.detach().cpu() for tensor in (output, *gradients))

    was_enabled = torch.are_deterministic_algorithms_enabled()
    was_warn_only = torch.is_deterministic_algorithms_warn_only_enabled()
    try:
        torch.use_deterministic_algorithms(True)
        first, second = run(), run()
    finally:
        torch.use_deterministic_algorithms(was_enabled, warn_only=was_warn_only)
    for a, b in zip(first, second):
        assert torch.isfinite(a).all()
        torch.testing.assert_close(a, b, rtol=0, atol=1e-6)


def test_fallback_never_consumes_non_pci_columns(transitions, forecaster):
    val = transitions[-1]
    rows = val.loc[val["input_mode"].eq("pci_fallback")]
    ignored = set(feature_columns("full_5", GROUPS)) - set(feature_columns("pci_fallback", GROUPS))
    mutated = rows.assign(**{name: (-1) ** i * (20000.0 + i) for i, name in enumerate(sorted(ignored))})
    assert mutated[[f"{name}_t" for name in SUBINDICES[1:]]].notna().all().all()
    for model in (forecaster.point_model, forecaster.quantile_model):
        prep, _ = model.fitted["shared"]
        original = prep.transform(rows, "pci_fallback")
        perturbed = prep.transform(mutated, "pci_fallback")
        assert original["sequence"].shape == (len(rows), 3, 10)
        assert np.all(original["sequence"][:, :, [1, 2, 3, 4, 6, 7, 8, 9]] == 0)
        assert np.all(original["sequence"][:, :, 5] == 1)
        for name, values in original.items():
            np.testing.assert_array_equal(perturbed[name], values)
        point = model.predict_index(rows, "pci_fallback", "pci_standard")
        for alternative in (mutated, mutated.drop(columns=list(ignored))):
            prediction = model.predict_index(alternative, "pci_fallback", "pci_standard")
            np.testing.assert_allclose(prediction, point, rtol=0, atol=1e-6)


def test_training_scaler_uses_observed_log_values_and_unk(transitions):
    train = transitions[0].iloc[:3].copy()
    train["distress_item_count_t"] = [0.0, np.expm1(2.0), np.nan]
    prep = NeuralFeaturePreprocessor().fit(train, train["input_mode"])
    size = len(prep.numeric_columns["k1"])
    count = prep.numeric_columns["k1"].index("distress_item_count_t")
    natural = prep.numeric_columns["k1"].index("natural_traffic_veh_per_day")
    assert prep.scales["k1"][0][count] == pytest.approx(1.0)
    assert prep.scales["k1"][1][count] == pytest.approx(1.0)
    features = prep.transform(train, train["input_mode"])
    np.testing.assert_array_equal(features["k1"][:, count], [-1, 1, 0])
    np.testing.assert_array_equal(features["k1"][:, size + count], [0, 0, 1])
    new = train.assign(lane_code="unseen", traffic_is_suspected_outlier=True, natural_traffic_veh_per_day=999999)
    new_features = prep.transform(new, new["input_mode"])
    assert (new_features["categories"][:, prep.categories.index("lane_code")] == 0).all()
    assert (new_features["k1"][:, natural] == 0).all() and (new_features["k1"][:, size + natural] == 1).all()


def test_spatial_identity_boundary_and_missing_prior(transitions, forecaster):
    val = transitions[-1]
    for mode, prior in (("full_5", "has_hist_prior_t"), ("pci_fallback", "has_hist_pci_prior_t")):
        rows = val.loc[val["input_mode"].eq(mode)].iloc[:3].copy()
        rows["is_structure_boundary_t"] = [False, True, False]
        rows["gated_neighbor_count_t"] = [2, 2, 0]
        rows["adjacent_lane_count_t"] = [1, 1, 0]
        rows[prior] = [True, False, False]
        model = forecaster.point_model
        prep, network = model.fitted["shared"]
        arrays = prep.transform(rows, mode)
        np.testing.assert_array_equal(arrays["spatial_active"][:, 0], [True, False, False])
        np.testing.assert_array_equal(arrays["prior_active"][:, 0], [True, False, False])
        for part in ("spatial", "prior"):
            assert (arrays[part][1:] == 0).all()
        batch = {name: torch.tensor(values) for name, values in arrays.items()}
        with torch.no_grad():
            prediction, gates = network(batch)
            assert torch.all(gates[0] > 0) and torch.count_nonzero(gates[1:]) == 0
            for part in ("spatial", "prior"):
                batch[part][1:] = 1234.5
            perturbed, _ = network(batch)
        torch.testing.assert_close(perturbed, prediction, rtol=0, atol=1e-6)
    initial = GatedContext(3, 4, start_at_identity=True)
    spatial, gate = initial(torch.ones(2, 4), torch.ones(2, 3), torch.ones(2, 1, dtype=torch.bool))
    assert torch.count_nonzero(spatial) == 0 and torch.all(gate > 0)


def test_k3_losses_respect_partial_targets_and_grade_direction(transitions):
    train = transitions[0].iloc[:2].copy()
    full_id = train.index[1]
    train.loc[full_id, "target_rdi_t1"] = np.nan
    train.loc[full_id, "eval_target_full_5"] = False
    labels = _targets(train, train["input_mode"], include_k3=True)
    np.testing.assert_array_equal(labels["valid"], [[1, 0, 0, 0, 0], [1, 1, 0, 1, 1]])
    assert not labels["pqi_valid"].any()
    tensors = {name: torch.tensor(value) for name, value in labels.items()}
    penalty = K3Penalty(K3Settings(), [0.25] * len(SUBINDICES), 1.0)
    assert penalty(tensors["delta"], tensors)[0].item() == 0
    full = transitions[0].iloc[[3]].copy()
    full["pci_standard_t"] = 92.0
    full["target_pci_standard_t1"] = 92.5
    full["target_pqi_t1"] = synthesize_pqi(*(full[f"target_{index}_t1"] for index in SUBINDICES))
    labels = {name: torch.tensor(value) for name, value in _targets(full, full["input_mode"], include_k3=True).items()}
    match = labels["delta"]
    wrong_grade = match.clone()
    wrong_grade[:, 0] -= 1.5
    correct_losses, wrong_losses = penalty(match, labels), penalty(wrong_grade, labels)
    assert correct_losses[0].item() < 1e-8 and wrong_losses[0] > correct_losses[0]
    assert wrong_losses[1] > correct_losses[1]


def test_k3_train_only_decay_penalty_reduces_unmaintained_jumps():
    # A mostly decaying cohort with rare positive fluctuations and a separate maintained regime.
    regime = torch.tensor([0] * 18 + [1] * 2 + [2] * 4)
    delta = torch.tensor([-0.5, 3.0, 4.0])[regime, None].expand(-1, len(SUBINDICES))
    current = torch.full_like(delta, 90.0)
    labels = {
        "delta": delta, "valid": torch.ones_like(delta, dtype=torch.bool),
        "current": current, "observed": current + delta,
        "pqi": torch.zeros(len(delta)), "pqi_valid": torch.zeros(len(delta), dtype=torch.bool),
        "causal_unmaintained": regime != 2,
    }
    settings = K3Settings(lambda_pqi=0, lambda_grade_margin=0, lambda_mono=2.0)
    tau = _calibrate_tau({name: value.numpy() for name, value in labels.items()}, settings)
    np.testing.assert_allclose(tau, [0.3] * len(SUBINDICES))
    regularizer = K3Penalty(settings, tau, 1.0)

    def optimize(weight):
        offsets = torch.nn.Parameter(torch.zeros(3))
        optimizer = torch.optim.SGD([offsets], lr=0.5)
        for _ in range(200):
            forecast = offsets[regime, None].expand_as(delta)
            loss = torch.nn.functional.huber_loss(forecast, delta) + weight * regularizer(forecast, labels)[2]
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
        return offsets.detach()

    baseline, constrained = optimize(0), optimize(settings.lambda_mono)
    natural = labels["causal_unmaintained"]
    assert (baseline[regime[natural]] > 1).float().mean() > (constrained[regime[natural]] > 1).float().mean()
    torch.testing.assert_close(constrained[[0, 2]], baseline[[0, 2]])
    assert constrained[1] > 0


def test_k3_uses_only_as_of_maintenance_and_fits_without_eval_only_columns(transitions):
    train, _, _, val = transitions
    clean = train.drop(columns=["eval_only_is_natural_regime"])
    altered = train.assign(eval_only_is_natural_regime=~train["eval_only_is_natural_regime"],
                           eval_only_has_t1_maint=True)
    labels = _targets(clean, clean["input_mode"], include_k3=True)
    expected = ~clean[list(AS_OF_MAINTENANCE_FLAGS)].any(axis=1)
    np.testing.assert_array_equal(labels["causal_unmaintained"], expected)
    assert not expected.equals(train["eval_only_is_natural_regime"])
    assert _targets(
        clean.drop(columns=list(AS_OF_MAINTENANCE_FLAGS)), clean["input_mode"],
        include_k3=True, use_maintenance_features=False,
    )["causal_unmaintained"].all()
    args = dict(groups=("base", "k1"), regularization=K3Settings(), settings=FAST, adapter_width=4)
    left, right = KGSTMTNRegressor(**args).fit(clean), KGSTMTNRegressor(**args).fit(altered)
    assert left.fit_summary["shared"]["tau"] == right.fit_summary["shared"]["tau"]
    for mode in MODE_INDICES:
        cohort = val.loc[val["input_mode"].eq(mode)]
        prediction = left.predict_index(cohort.drop(columns=["eval_only_is_natural_regime"]), mode, "pci_standard")
        np.testing.assert_array_equal(prediction, right.predict_index(
            cohort.assign(eval_only_is_natural_regime=False, eval_only_has_t1_maint=True), mode, "pci_standard",
        ))


def test_inner_case_priors_exclude_all_heldout_blocks(transitions, monkeypatch):
    _, subtrain, _, _ = transitions
    outside = max(subtrain["panel_row_id"]) + 1
    subtrain = subtrain.assign(hist_prior_ref_row_ids_t=[[outside] for _ in range(len(subtrain))])
    original = KGSTMTNRegressor._train
    validation_reference_counts = []

    def audited_train(self, rows, modes, network_modes, epochs, holdout=None):
        pool = set(rows["panel_row_id"])
        cohorts = (rows,) if holdout is None else (rows, holdout[0])
        for cohort in cohorts:
            for name in PRIOR_REF_COLUMNS.values():
                used = {reference for case in cohort[name] for reference in case}
                assert used <= pool and outside not in used
                if holdout is not None and cohort is holdout[0]:
                    assert not used.intersection(cohort["panel_row_id"])
                    assert not set(rows["spatial_block_id"]).intersection(cohort["spatial_block_id"])
                    validation_reference_counts.append(len(used))
        return original(self, rows, modes, network_modes, epochs, holdout)

    monkeypatch.setattr(KGSTMTNRegressor, "_train", audited_train)
    model = KGSTMTNRegressor(settings=FAST, adapter_width=4, case_prior_top_k=4).fit(subtrain)
    assert len(validation_reference_counts) == 2 and min(validation_reference_counts) > 0
    assert model.fit_summary["shared"]["inner_case_prior_audit"]["outside_pool_rows"] == 0


def test_conformal_integration_refits_full_folds_and_preserves_provenance(transitions, forecaster):
    train, subtrain, _, val = transitions
    for model, fold in ((forecaster.point_model, train), (forecaster.quantile_model, subtrain)):
        info = model.fit_summary["shared"]
        blocks = set(info["inner_holdout_blocks"])
        assert info["fit_rows"] == len(fold)
        assert info["inner_holdout_rows"] == fold["spatial_block_id"].isin(blocks).sum()
        assert info["inner_fit_rows"] + info["inner_holdout_rows"] == info["fit_rows"]
        assert info["max_outcome_year"] == fold["after_eval_year"].max()
        assert all(tau > 0 for tau in info["tau"].values())
        curves = model.training_curves["shared"]
        assert all("inner_val_loss" in epoch for epoch in curves["epoch_selection"])
        assert len(curves["full_fold_refit"]) == info["selected_epoch"]
    features = val.drop(columns=[name for name in val if name.startswith(("target_", "eval_"))])
    batch = forecaster.predict_frame(features, allow_frozen_test=False)
    assert isinstance(batch, BatchForecast)
    assert batch.metadata["knowledge_kind"].eq("model_prediction").all()
    assert batch.metadata["panel_row_id"].tolist() == val["panel_row_id"].tolist()
    for index, frame in batch.by_indicator.items():
        assert len(frame) == (len(val) if index == "pci_standard" else val["input_mode"].eq("full_5").sum())
        assert frame[["point", "p10", "p50", "p90"]].apply(lambda values: values.between(0, 100)).all().all()
        assert (frame["p10"] <= frame["p50"]).all() and (frame["p50"] <= frame["p90"]).all()
        assert (frame["raw_p10"] <= frame["p50"]).all() and (frame["p50"] <= frame["raw_p90"]).all()
    pqi = batch.by_indicator["pqi"]["point"]
    expected = synthesize_pqi(*(batch.by_indicator[name].loc[pqi.index, "point"] for name in SUBINDICES))
    np.testing.assert_array_equal(pqi, expected)
    fallback = batch.output_for(val.index[0])
    full = batch.output_for(val.index[1])
    assert fallback.pqi_forecast is None and fallback.case_prior_ref_ids == [13]
    assert full.pqi_forecast.point == pqi.at[val.index[1]] and full.case_prior_ref_ids == [11, 12]
    assert full.source_record_ids == val.at[val.index[1], "source_record_ids"]
    row = val.iloc[0]
    request = PredictionRequest(
        segment_id=row["segment_id"], as_of_year=row["as_of_year"], pci_standard=row["pci_standard_t"],
        panel_row_id=row["panel_row_id"], source_record_ids=row["source_record_ids"],
    )
    single = forecaster.predict(request, row.to_dict())
    assert single.case_prior_ref_ids == [13] and single.pqi_forecast is None
    assert single.subindex_forecasts["pci_standard"].point == pytest.approx(
        fallback.subindex_forecasts["pci_standard"].point, abs=1e-6,
    )


def test_frozen_test_and_outer_validation_guards(transitions, forecaster):
    train, subtrain, cal, val = transitions
    frozen = val.assign(split="test", is_frozen_test=True, as_of_year=2024, after_eval_year=2025)
    with pytest.raises(ValueError, match="Frozen test"):
        load_panel_split(Path("no-file-opened.parquet"), "test", allow_frozen_test=False)
    with pytest.raises(ValueError, match="Frozen test"):
        forecaster.predict_frame(frozen, allow_frozen_test=False)
    with pytest.raises(ValueError, match="Frozen test"):
        KGSTMTNRegressor(settings=FAST).fit(frozen)
    with pytest.raises(ValueError, match="transitions from train"):
        KGSTMTNRegressor(settings=FAST).fit(pd.concat([train, val]))
    with pytest.raises(ValueError, match="Frozen test"):
        SplitConformalForecaster(None, None).calibrate(train, subtrain, frozen)
    with pytest.raises(ValueError, match="pre-validation"):
        fit_chronological_weights(None, None, subtrain, val)
    with pytest.raises(ValueError, match="earlier"):
        fit_chronological_weights(None, None, train, cal)


@pytest.mark.parametrize("method", ("fit", "calibrate"))
def test_conformal_requires_train_folds_by_default(transitions, forecaster, method):
    train, subtrain, calibration, val = transitions
    guarded = SplitConformalForecaster(forecaster.point_model, forecaster.quantile_model)
    call = getattr(guarded, method)
    for i in range(3):
        folds = [train, subtrain, calibration]
        folds[i] = val
        with pytest.raises(ValueError, match="require train rows"):
            call(*folds)
    call(train, subtrain, val, allow_validation_in_train=True)
    assert guarded.latest_observed_year_ == 2024
    with pytest.raises(ValueError, match="Frozen test"):
        call(train, subtrain, val.assign(split="test"), allow_validation_in_train=True)


def test_hybrid_weights_use_only_subtrain_predictions_and_are_convex(transitions):
    _, subtrain, cal, val = transitions

    class Predictor:
        groups = ("base",)

        def __init__(self, offset):
            self.offset = offset

        def fit(self, rows):
            self.fit_rows = set(rows.index)
            return self

        def predict_index(self, rows, mode, indicator):
            return rows[f"{indicator}_t"].to_numpy() + self.offset

    neural, tree = Predictor(2.0), Predictor(-2.0)
    calibration = cal.copy()
    expected = {}
    for i, (mode, indices) in enumerate(MODE_INDICES.items()):
        selection = calibration["input_mode"].eq(mode)
        for j, name in enumerate(indices):
            expected[mode, name] = (i + j + 1) / 10
            calibration.loc[selection, f"target_{name}_t1"] = (
                calibration.loc[selection, f"{name}_t"] - 2 + 4 * expected[mode, name]
            )
    weight_fit, conformal_cal = split_hybrid_calibration(calibration, seed=42)
    assert weight_fit["spatial_block_id"].nunique() == conformal_cal["spatial_block_id"].nunique() == 4
    assert not set(weight_fit["spatial_block_id"]).intersection(conformal_cal["spatial_block_id"])
    assert set(weight_fit.index).union(conformal_cal.index) == set(calibration.index)
    shuffled_fit, _ = split_hybrid_calibration(calibration.sample(frac=1, random_state=17), seed=42)
    assert set(shuffled_fit.index) == set(weight_fit.index)
    weights, counts = fit_chronological_weights(neural, tree, subtrain, weight_fit)
    assert neural.fit_rows == tree.fit_rows == set(subtrain.index)
    assert not neural.fit_rows.intersection(calibration.index)
    assert weights == pytest.approx(expected) and set(counts.values()) == {8}
    hybrid = HybridEnsemble(neural, tree, weights)
    rows = val.loc[val["input_mode"].eq("pci_fallback")]
    np.testing.assert_allclose(
        hybrid.predict_index(rows, "pci_fallback", "pci_standard"),
        rows["pci_standard_t"] - 2 + 4 * expected["pci_fallback", "pci_standard"],
    )


def test_panel_reads_do_not_overlap_frozen_payload(monkeypatch):
    path = ROOT / "data/prediction/asphalt_panel_v1.parquet"
    manifest = json.loads(path.with_name("panel_manifest_v1.json").read_text("utf-8"))
    metadata = read_panel_footer(path)
    layout = panel_row_groups(metadata)
    frozen_chunks = []
    for group in layout["test"]:
        row_group = metadata.row_group(group)
        for i in range(row_group.num_columns):
            column = row_group.column(i)
            offset = column.dictionary_page_offset if column.has_dictionary_page else column.data_page_offset
            frozen_chunks.append((offset, offset + column.total_compressed_size))
    native_file, native_open = pq.ParquetFile, Path.open
    handles, reads, groups_read = [], [], []

    class CheckedFile(FileIO):
        def check(self, size):
            start = self.tell()
            assert size >= 0 and not any(start < right and start + size > left for left, right in frozen_chunks)
            reads.append((start, size))

        def read(self, size=-1):
            self.check(size)
            return super().read(size)

        def readinto(self, buffer):
            self.check(len(buffer))
            return super().readinto(buffer)

    class ObservedParquetFile(native_file):
        def __init__(self, source, *args, **kwargs):
            if source == path:
                source = CheckedFile(path, "rb")
                handles.append(source)
            super().__init__(source, *args, **kwargs)

        def read_row_groups(self, groups, *args, **kwargs):
            groups_read.extend(groups)
            return super().read_row_groups(groups, *args, **kwargs)

    def checked_open(source, *args, **kwargs):
        if source == path:
            assert kwargs.get("buffering") == 0
            return CheckedFile(path, "rb")
        return native_open(source, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked_open)
    monkeypatch.setattr(pq, "ParquetFile", ObservedParquetFile)
    try:
        for split in ("train", "val"):
            rows = load_panel_split(path, split, allow_frozen_test=False, expected_digest=manifest["split_digests"][split])
            assert len(rows) == sum(layout[split].values())
        with pytest.raises(ValueError, match="Frozen test"):
            load_panel_split(path, "test", allow_frozen_test=False)
    finally:
        for handle in handles:
            handle.close()
    assert reads and groups_read == [*layout["train"], *layout["val"]]


@pytest.mark.parametrize(("relative", "key", "count", "expected"), [
    ("results/research/four_module_evaluation/freeze.json", "files", 135,
     "2e927a3add00dcdc051c86fa158bc33a3d2a46d17c1e993ea73aaff5b2728754"),
    ("results/research/four_module_evaluation_v2/stage2_manifest.json", "files", 25,
     "adc630f2849132899c5cf3193159ecf736c77af3de32dffaace926847b8ebd2e"),
    ("results/research/four_module_evaluation/assessment_code_manifest.json", None, 12,
     "022931bc2dc2d41d2f16146d173e320f231e9445f883283f541d6b2d77d042b7"),
    ("data/prediction/panel_manifest_v1.json", "sha256", 1,
     "e90ee5107f2a0113430f126c5bf5c06ddb07fabb7f66ddc7fa904660d82a7c8c"),
    ("results/research/performance_prediction/pred_s1_validation/manifest.json", "outputs_sha256", 6,
     "ce09d4f70091577ecbc555c1ae62c6772cd3cc6acb5643f47b051e1609120ba5"),
])
def test_sha256_of_pred_s2_protected_manifests_and_members(relative, key, count, expected):
    path = ROOT / relative
    assert sha256_file(path) == expected
    manifest = json.loads(path.read_text("utf-8"))
    if key == "outputs_sha256":
        members = {path.parent / name: digest for name, digest in manifest[key].items()}
    elif key == "sha256":
        panel = "data/prediction/asphalt_panel_v1.parquet"
        assert manifest[key][panel] == "de0a64fb761c55bd9e90170430578776ad2c729097ea4b4491c823a5fda74dc8"
        return
    else:
        members = {ROOT / name: digest for name, digest in (manifest[key] if key else manifest).items()}
    assert len(members) == count
    assert [member.name for member, digest in members.items() if sha256_file(member) != digest] == []
