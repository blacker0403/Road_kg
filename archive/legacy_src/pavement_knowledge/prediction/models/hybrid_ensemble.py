"""Chronological convex blends of neural and tree forecasts."""

from __future__ import annotations

import numpy as np

from ..conformal import ordered_quantiles
from . import MODE_INDICES, input_modes, require_fit_rows

WEIGHT_GRID = np.linspace(0.0, 1.0, 101)
BLEND_SHRINKAGE = 0.05


def split_hybrid_calibration(calibration, seed, *, allow_validation_in_train: bool = False):
    """Use disjoint halves of the observed spatial blocks for weight fit and coverage."""
    require_fit_rows(calibration, allow_validation_in_train=allow_validation_in_train,
                     split_error="Hybrid calibration requires transitions from train")
    blocks = np.sort(calibration["spatial_block_id"].dropna().unique())
    if len(blocks) < 2 or calibration["spatial_block_id"].isna().any():
        raise ValueError("Hybrid calibration requires at least two nonmissing spatial blocks")
    weight_blocks = np.random.default_rng(seed).permutation(blocks)[:len(blocks) // 2]
    fit_mask = calibration["spatial_block_id"].isin(weight_blocks)
    return calibration.loc[fit_mask], calibration.loc[~fit_mask]


def _grid_weight(observed, neural, tree):
    scale = np.std(observed)
    normalized_errors = (
        tree[:, None] - observed[:, None] + (neural - tree)[:, None] * WEIGHT_GRID
    ) / (scale if scale > 1e-6 else 1.0)
    scores = (
        0.7 * np.abs(normalized_errors).mean(axis=0)
        + 0.3 * np.sqrt(np.square(normalized_errors).mean(axis=0))
        + BLEND_SHRINKAGE * np.square(WEIGHT_GRID - 0.5)
    )
    return float(WEIGHT_GRID[np.argmin(scores)])


def fit_chronological_weights(neural, tree, subtrain, weight_fit, *, allow_validation_in_train: bool = False):
    """Estimate per-mode, per-index weights with earlier models on the weight-only fold."""
    for fold in (subtrain, weight_fit):
        require_fit_rows(fold, allow_validation_in_train=allow_validation_in_train,
                         split_error="Blending weights require the pre-validation training and calibration folds")
        if fold.empty:
            raise ValueError("Blending weights require the pre-validation training and calibration folds")
    if (
        not subtrain["after_eval_year"].eq(subtrain["as_of_year"] + 1).all()
        or not weight_fit["after_eval_year"].eq(weight_fit["as_of_year"] + 1).all()
        or subtrain["after_eval_year"].max() > weight_fit["as_of_year"].min()
    ):
        raise ValueError("Blending weights require earlier one-year transitions for subtrain")
    fit_options = {"allow_validation_in_train": True} if allow_validation_in_train is True else {}
    neural.fit(subtrain, **fit_options)
    tree.fit(subtrain, **fit_options)
    modes = input_modes(weight_fit)
    weights, counts = {}, {}
    for mode, indices in MODE_INDICES.items():
        for indicator in indices:
            target = f"target_{indicator}_t1"
            cohort = weight_fit.loc[modes.eq(mode) & weight_fit[target].notna()]
            if cohort.empty:
                raise ValueError(f"No calibration labels for hybrid {mode}/{indicator}")
            observed = cohort[target].to_numpy(dtype=float)
            neural_point = neural.predict_index(cohort, mode, indicator)
            tree_point = tree.predict_index(cohort, mode, indicator)
            if not (np.isfinite(neural_point).all() and np.isfinite(tree_point).all()):
                raise ValueError(f"Nonfinite calibration forecasts for hybrid {mode}/{indicator}")
            weights[mode, indicator] = _grid_weight(observed, neural_point, tree_point)
            counts[mode, indicator] = len(cohort)
    return weights, counts


class HybridEnsemble:
    """Combine already-fitted components with fixed out-of-fold weights."""

    def __init__(self, neural, tree, weights, *, quantile=False):
        self.neural, self.tree = neural, tree
        self.groups = tuple(dict.fromkeys((*neural.groups, *tree.groups)))
        self.weights = dict(weights)
        self.quantile = quantile
        expected = {(mode, name) for mode, names in MODE_INDICES.items() for name in names}
        if self.weights.keys() != expected or not all(0 <= w <= 1 for w in self.weights.values()):
            raise ValueError("One convex neural weight is required for every mode and sub-index")

    def feature_names(self, mode):
        return list(dict.fromkeys(self.neural.feature_names(mode) + self.tree.feature_names(mode)))

    def predict_unclipped_index(self, rows, mode, indicator):
        weight = self.weights[mode, indicator]
        neural = self.neural.predict_index(rows, mode, indicator)
        tree = self.tree.predict_index(rows, mode, indicator)
        if self.quantile:
            neural, tree = ordered_quantiles(neural), ordered_quantiles(tree)
        return weight * neural + (1 - weight) * tree

    def predict_index(self, rows, mode, indicator):
        return self.predict_unclipped_index(rows, mode, indicator).clip(0, 100)
