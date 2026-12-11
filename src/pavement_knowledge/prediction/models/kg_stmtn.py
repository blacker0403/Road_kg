"""Masked temporal residual forecasting with gated engineering knowledge."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from time import perf_counter

import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.nn import functional as F

from ..case_priors import (
    PRIOR_PREFIXES, PRIOR_REF_COLUMNS, audit_case_prior_references, compute_case_priors, prior_columns,
)
from ..conformal import QUANTILES
from ..normative import SUBINDICES, synthesize_pqi
from ..panel_builder import CATEGORICAL_FEATURES, FEATURE_GROUPS, SHORT_NAMES, feature_columns
from . import MODE_INDICES, input_modes, require_fit_rows

TIMESTEPS = ("t_minus_2", "t_minus_1", "t")
N_INDICES = len(SUBINDICES)
AS_OF_MAINTENANCE_FLAGS = (
    "has_same_year_t_maint", "has_same_year_t_direction_candidate_maint", "has_maint_conflict_le_t",
)
TRAFFIC_VALUES = ("natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day", "heavy_vehicle_ratio_pct")
LOG_COLUMNS = {
    *TRAFFIC_VALUES[:2], "weighted_damage_norm_m2_t", "patch_trace_item_count_t",
    *(name for name in FEATURE_GROUPS["k1"]["full_5"] if name.startswith("distress_") and name.endswith("_count_t")),
}


def _numeric(rows, columns):
    return rows.reindex(columns=columns).to_numpy(dtype=float, na_value=np.nan)


def _location_scale(values):
    observed = np.isfinite(values)
    n = observed.sum(axis=0).clip(min=1)
    mean = np.where(observed, values, 0).sum(axis=0) / n
    sd = np.sqrt((np.where(observed, values - mean, 0) ** 2).sum(axis=0) / n)
    return mean, np.where(sd > 1e-6, sd, 1.0)


class NeuralFeaturePreprocessor:
    """Fit a vocabulary and observed-value scales, then project each mode separately."""

    def __init__(self, groups=("base", "k1", "k2"), modes=tuple(MODE_INDICES)):
        self.groups, self.modes = groups, modes
        self.columns_by_mode = {}
        self.categories = tuple(
            name for name in feature_columns(modes[0], groups) if name in CATEGORICAL_FEATURES
        )
        self.base_category_count = sum(name in FEATURE_GROUPS["base"][modes[0]] for name in self.categories)
        for mode in modes:
            seq = {f"{index}_{step}" for index in MODE_INDICES[mode] for step in TIMESTEPS}
            seq.update(f"mask_{SHORT_NAMES[index]}_t" for index in MODE_INDICES[mode])
            columns = {
                "base": tuple(name for name in FEATURE_GROUPS["base"][mode] if name not in seq | CATEGORICAL_FEATURES),
            }
            if "k1" in groups:
                columns["k1"] = tuple(name for name in FEATURE_GROUPS["k1"][mode] if name not in CATEGORICAL_FEATURES)
            if "k2" in groups:
                priors = prior_columns(mode)
                columns["spatial"] = tuple(name for name in FEATURE_GROUPS["k2"][mode] if name not in priors)
                columns["prior"] = priors[1:]
            self.columns_by_mode[mode] = columns
        self.numeric_columns = {
            family: tuple(dict.fromkeys(
                self._canonical(mode, name) for mode in modes for name in self.columns_by_mode[mode][family]
            ))
            for family in self.columns_by_mode[modes[0]]
        }

    @staticmethod
    def _canonical(mode, name):
        return name.replace(f"{PRIOR_PREFIXES[mode]}_", "hist_prior_", 1)

    def _extract(self, rows, modes):
        n = len(rows)
        modes = np.full(n, modes) if isinstance(modes, str) else np.asarray(modes)
        if not np.isin(modes, self.modes).all() or modes.shape != (n,):
            raise ValueError("Each input row needs a supported prediction mode")
        sequence = np.full((n, len(TIMESTEPS), N_INDICES), np.nan)
        numeric = {part: np.full((n, len(names)), np.nan) for part, names in self.numeric_columns.items()}
        applicable = {part: np.zeros(values.shape, dtype=bool) for part, values in numeric.items()}
        active = {part: np.zeros(n, dtype=bool) for part in ("spatial", "prior") if part in numeric}
        for mode in self.modes:
            selected = np.flatnonzero(modes == mode)
            if not selected.size:
                continue
            indices = MODE_INDICES[mode]
            allowed = rows.columns.intersection(feature_columns(mode, self.groups))
            cohort = rows.loc[rows.index[selected], allowed]
            sequence[selected, :, :len(indices)] = np.stack(
                [_numeric(cohort, [f"{index}_{step}" for index in indices]) for step in TIMESTEPS], axis=1,
            )
            for part, names in self.columns_by_mode[mode].items():
                values = _numeric(cohort, names)
                observed_context = np.ones_like(values, dtype=bool)
                if part == "k1":
                    log_positions = [i for i, name in enumerate(names) if name in LOG_COLUMNS]
                    values[:, log_positions] = np.log1p(np.maximum(values[:, log_positions], 0))
                    outlier = _numeric(cohort, ["traffic_is_suspected_outlier"])[:, 0] > 0
                    values[np.ix_(outlier, [names.index(name) for name in TRAFFIC_VALUES])] = np.nan
                if part == "spatial":
                    boundary, along, adjacent = _numeric(cohort, [
                        "is_structure_boundary_t", "gated_neighbor_count_t", "adjacent_lane_count_t",
                    ]).T
                    active[part][selected] = (boundary == 0) & ((along > 0) | (adjacent > 0))
                    observed_context &= active[part][selected, None]
                    for j, name in enumerate(names):
                        if name.endswith(("gated_neighbor_mean_t", "spatial_residual_t")):
                            observed_context[:, j] &= along > 0
                        elif name.endswith(("adjacent_lane_mean_t", "lateral_difference_t")):
                            observed_context[:, j] &= adjacent > 0
                if part == "prior":
                    active[part][selected] = _numeric(cohort, [prior_columns(mode)[0]])[:, 0] == 1
                    observed_context &= active[part][selected, None]
                positions = [self.numeric_columns[part].index(self._canonical(mode, name)) for name in names]
                numeric[part][np.ix_(selected, positions)] = np.where(observed_context, values, np.nan)
                applicable[part][np.ix_(selected, positions)] = observed_context
        return sequence, numeric, applicable, active, modes

    def fit(self, rows, modes):
        sequence, numeric, _, _, _ = self._extract(rows, modes)
        self.sequence_scale = _location_scale(sequence.reshape(-1, N_INDICES))
        self.scales = {part: _location_scale(values) for part, values in numeric.items()}
        categories = rows.reindex(columns=self.categories)
        self.vocabularies = {
            name: {value: i for i, value in enumerate(sorted(categories[name].dropna().astype(str).unique()), start=1)}
            for name in self.categories
        }
        return self

    def transform(self, rows, modes):
        sequence, numeric, applicable, active, modes = self._extract(rows, modes)
        mean, scale = self.sequence_scale
        observed = np.isfinite(sequence)
        sequence = np.concatenate([np.where(observed, (sequence - mean) / scale, 0), observed], axis=2)
        result = {"sequence": sequence.astype(np.float32), "fallback": modes == "pci_fallback"}
        for part, values in numeric.items():
            mean, scale = self.scales[part]
            observed = np.isfinite(values)
            result[part] = np.column_stack([
                np.where(observed, (values - mean) / scale, 0), applicable[part] & ~observed,
            ]).astype(np.float32)
        categories = rows.reindex(columns=self.categories)
        result["categories"] = np.column_stack([
            categories[name].astype("string").map(vocab).fillna(0).to_numpy(dtype=np.int64)
            for name, vocab in self.vocabularies.items()
        ])
        result.update({f"{part}_active": valid[:, None] for part, valid in active.items()})
        return result


@dataclass(frozen=True)
class NeuralSettings:
    temporal_width: int = 24
    hidden_width: int = 48
    embedding_width: int = 4
    dropout: float = 0.10
    weight_decay: float = 0.0001
    batch_size: int = 768
    epochs: int = 40
    learning_rate: float = 0.002
    cosine_min_lr: float = 0.0002
    gradient_clip: float = 5.0
    huber_delta: float = 1.0
    inner_holdout_fraction: float = 0.15
    early_stopping_patience: int = 7
    early_stopping_min_delta: float = 0.0001


@dataclass(frozen=True)
class K3Settings:
    lambda_pqi: float = 0.25
    lambda_grade_margin: float = 0.08
    lambda_mono: float = 0.12
    grade_margin: float = 0.4
    grade_temperature: float = 0.35
    grade_window: float = 3.0
    tolerance_quantile: float = 0.90
    tolerance_floor: float = 0.25


class GatedResidualNetwork(nn.Module):
    def __init__(self, inputs, width, dropout):
        super().__init__()
        self.hidden = nn.Linear(inputs, width)
        self.skip = nn.Linear(inputs, width)
        self.gate = nn.Linear(width, width)
        self.dropout = nn.Dropout(dropout)
        self.norm = nn.LayerNorm(width)

    def forward(self, x):
        hidden = F.silu(self.hidden(x))
        return self.norm(self.skip(x) + self.dropout(hidden * self.gate(hidden).sigmoid()))


class GatedContext(nn.Module):
    def __init__(self, inputs, width, *, start_at_identity=False):
        super().__init__()
        self.gate = nn.Linear(inputs + width, width)
        self.projection = nn.Linear(inputs, width)
        if start_at_identity:
            nn.init.zeros_(self.projection.weight)
            nn.init.zeros_(self.projection.bias)

    def forward(self, h_self, context, active):
        gate = active * self.gate(torch.cat([h_self, context], dim=1)).sigmoid()
        return gate * self.projection(context), gate.mean(dim=1)


class ResidualHead(nn.Module):
    def __init__(self, width, highway_width, indicators, quantile, adapter_width):
        super().__init__()
        self.indices = indicators
        self.quantile = quantile
        self.adapter = nn.Sequential(nn.Linear(width, adapter_width), nn.SiLU()) if adapter_width else nn.Identity()
        self.deep = nn.Linear(adapter_width or width, indicators * (3 if quantile else 1))
        self.highway = nn.Linear(highway_width, indicators)
        for projection in (self.deep, self.highway):
            nn.init.zeros_(projection.weight)
            nn.init.zeros_(projection.bias)

    def forward(self, hidden, base):
        output = self.deep(self.adapter(hidden)).reshape(len(hidden), self.indices, -1)
        center = output[:, :, 0] + self.highway(base)
        if self.quantile:
            return torch.stack([center - F.softplus(output[:, :, 1]), center,
                                center + F.softplus(output[:, :, 2])], dim=-1)
        return center.unsqueeze(-1)


class _CategoricalEmbedding(nn.Embedding):
    def forward(self, indices):
        if indices.device.type != "mps":
            return super().forward(indices)
        # The native MPS embedding backward uses unordered gradient accumulation.
        selector = F.one_hot(indices, num_classes=self.num_embeddings).to(self.weight.dtype)
        return selector @ self.weight


class KGSTMTN(nn.Module):
    def __init__(self, preprocessor, settings, quantile, adapter_width):
        super().__init__()
        width = settings.hidden_width
        self.shared = len(preprocessor.modes) > 1
        self.gru = nn.GRU(2 * N_INDICES, settings.temporal_width, batch_first=True)
        self.embeddings = nn.ModuleList(
            _CategoricalEmbedding(len(vocab) + 1, settings.embedding_width) for vocab in preprocessor.vocabularies.values()
        )
        self.base_category_count = preprocessor.base_category_count
        sizes = {part: 2 * len(columns) for part, columns in preprocessor.numeric_columns.items()}
        highway_width = sizes["base"] + 2 * N_INDICES
        base_width = highway_width + self.base_category_count * settings.embedding_width + settings.temporal_width
        if self.shared:
            base_width += N_INDICES + 1
        self.temporal = nn.Sequential(
            nn.Linear(base_width, width), nn.SiLU(), nn.LayerNorm(width), nn.Dropout(settings.dropout),
        )
        self.knowledge = None
        if "k1" in sizes:
            k1_width = sizes["k1"] + (len(self.embeddings) - self.base_category_count) * settings.embedding_width
            self.knowledge = GatedResidualNetwork(width + k1_width, width, settings.dropout)
        self.spatial = self.prior = None
        if "spatial" in sizes:
            self.spatial = GatedContext(sizes["spatial"], width, start_at_identity=True)
            self.prior = GatedContext(sizes["prior"], width)
        self.heads = nn.ModuleDict({
            mode: ResidualHead(width, highway_width, len(MODE_INDICES[mode]), quantile, adapter_width)
            for mode in preprocessor.modes
        })

    def forward(self, batch):
        sequence = batch["sequence"]
        _, temporal = self.gru(sequence)
        base = torch.cat([batch["base"], sequence[:, -1]], dim=1)
        embedded = [table(batch["categories"][:, i]) for i, table in enumerate(self.embeddings)]
        base_inputs = [base, temporal[-1], *embedded[:self.base_category_count]]
        if self.shared:
            base_inputs.extend([batch["fallback"].to(base.dtype)[:, None], sequence[:, -1, N_INDICES:]])
        hidden = self.temporal(torch.cat(base_inputs, dim=1))
        if self.knowledge is not None:
            hidden = self.knowledge(torch.cat([hidden, batch["k1"], *embedded[self.base_category_count:]], dim=1))
        gates = base.new_zeros((len(base), 2))
        if self.spatial is not None:
            spatial, spatial_gate = self.spatial(hidden, batch["spatial"], batch["spatial_active"])
            prior, prior_gate = self.prior(hidden, batch["prior"], batch["prior_active"])
            hidden = hidden + spatial + prior
            gates = torch.stack([spatial_gate, prior_gate], dim=1)
        if "pci_fallback" in self.heads:
            pci = self.heads["pci_fallback"](hidden, base)
            pci = torch.cat([pci, pci.new_zeros((len(pci), N_INDICES - 1, pci.shape[-1]))], dim=1)
            if not self.shared:
                return pci, gates
            return torch.where(batch["fallback"][:, None, None], pci, self.heads["full_5"](hidden, base)), gates
        return self.heads["full_5"](hidden, base), gates


def _targets(rows, modes, *, include_k3, use_maintenance_features=True):
    current = np.full((len(rows), N_INDICES), np.nan)
    targets = np.full_like(current, np.nan)
    for mode, indices in MODE_INDICES.items():
        selected = modes.eq(mode).to_numpy()
        if selected.any():
            current_columns = [f"{name}_t" for name in indices]
            target_columns = [f"target_{name}_t1" for name in indices]
            current[selected, :len(indices)] = rows.loc[selected, current_columns].to_numpy(dtype=float, na_value=np.nan)
            targets[selected, :len(indices)] = rows.loc[selected, target_columns].to_numpy(dtype=float, na_value=np.nan)
    valid = np.isfinite(current) & np.isfinite(targets)
    labels = {"delta": np.where(valid, targets - current, 0).astype(np.float32), "valid": valid}
    if include_k3:
        pqi = rows["target_pqi_t1"].to_numpy(dtype=float, na_value=np.nan)
        pqi_valid = rows["eval_target_full_5"].eq(True).to_numpy(dtype=bool) & valid.all(axis=1) & np.isfinite(pqi)
        causal_unmaintained = np.ones(len(rows), dtype=bool)
        if use_maintenance_features:
            causal_unmaintained = (
                rows.reindex(columns=AS_OF_MAINTENANCE_FLAGS).eq(0).fillna(False).all(axis=1).to_numpy(dtype=bool)
            )
        labels.update(
            current=np.where(valid, current, 0).astype(np.float32),
            observed=np.where(valid, targets, 0).astype(np.float32),
            pqi=np.where(pqi_valid, pqi, 0).astype(np.float32),
            pqi_valid=pqi_valid,
            causal_unmaintained=causal_unmaintained,
        )
    return labels


def _masked_mean(values, weight):
    return (values * weight).sum() / weight.sum().clamp_min(1)


class K3Penalty(nn.Module):
    def __init__(self, settings, tau, huber_delta):
        super().__init__()
        self.settings, self.huber_delta = settings, huber_delta
        self.register_buffer("tau", torch.tensor(tau, dtype=torch.float32))
        self.register_buffer("thresholds", torch.tensor([
            [60, 70, 80, 92], *([[60, 70, 80, 90]] * N_INDICES),
        ], dtype=torch.float32))

    def forward(self, delta, labels):
        settings = self.settings
        points = (labels["current"] + delta).clamp(0, 100)
        pqi = synthesize_pqi(*points.unbind(dim=1))
        pqi_loss = _masked_mean(
            F.huber_loss(pqi, labels["pqi"], reduction="none", delta=self.huber_delta), labels["pqi_valid"],
        )
        predicted = torch.cat([points, pqi[:, None]], dim=1).unsqueeze(-1)
        observed = torch.cat([labels["observed"], labels["pqi"][:, None]], dim=1).unsqueeze(-1)
        valid = torch.cat([labels["valid"], labels["pqi_valid"][:, None]], dim=1)
        observed_distance = observed - self.thresholds
        signed_distance = (predicted - self.thresholds) * torch.where(observed_distance >= 0, 1.0, -1.0)
        weights = torch.exp(-observed_distance.abs() / settings.grade_window) * valid.unsqueeze(-1)
        grade_loss = _masked_mean(
            settings.grade_temperature * F.softplus((settings.grade_margin - signed_distance) / settings.grade_temperature),
            weights,
        )
        mono_loss = _masked_mean(
            (delta - self.tau).relu().square(), labels["valid"] & labels["causal_unmaintained"][:, None],
        )
        return torch.stack([pqi_loss, grade_loss, mono_loss])


def _calibrate_tau(labels, settings):
    tolerances = []
    for indicator in range(N_INDICES):
        eligible = labels["causal_unmaintained"] & labels["valid"][:, indicator]
        positive_part = np.maximum(labels["delta"][eligible, indicator], 0)
        quantile = float(np.quantile(positive_part, settings.tolerance_quantile)) if eligible.any() else 0.0
        tolerances.append(max(settings.tolerance_floor, quantile))
    return tolerances


def _prior_reference_ids(rows):
    return {ref for column in PRIOR_REF_COLUMNS.values() for refs in rows[column] for ref in refs}


class KGSTMTNRegressor:
    """Fit separate-mode or jointly shared PyTorch heads to one-year residuals."""

    def __init__(
        self, groups=("base", "k1", "k2"), *, settings=None, regularization=None, adapter_width=None,
        quantile=False, device="cpu", random_seed=42, case_prior_top_k=25,
    ):
        self.groups = groups
        self.settings = settings or NeuralSettings()
        self.regularization = regularization
        self.adapter_width = adapter_width
        self.quantile = quantile
        self.device = torch.device(device)
        self.random_seed = random_seed
        self.case_prior_top_k = case_prior_top_k
        self.fitted = {}
        self.training_curves = {}
        self.fit_summary = {}

    def feature_names(self, mode):
        return feature_columns(mode, self.groups)

    def _tensors(self, arrays):
        return {name: torch.tensor(values, device=self.device) for name, values in arrays.items()}

    def _prediction_loss(self, output, labels, levels):
        delta, valid = labels["delta"], labels["valid"]
        if self.quantile:
            residual = delta.unsqueeze(-1) - output
            pinball = torch.maximum(levels * residual, (levels - 1) * residual).mean(dim=-1)
            return _masked_mean(pinball, valid)
        return _masked_mean(F.huber_loss(
            output[:, :, 0], delta, reduction="none", delta=self.settings.huber_delta,
        ), valid)

    def _train(self, rows, modes, network_modes, epochs, holdout=None):
        settings = self.settings
        preprocessor = NeuralFeaturePreprocessor(self.groups, network_modes).fit(rows, modes)
        features = self._tensors(preprocessor.transform(rows, modes))
        targets = _targets(
            rows, modes, include_k3=self.regularization is not None, use_maintenance_features="k1" in self.groups,
        )
        labels = self._tensors(targets)
        torch.manual_seed(self.random_seed)
        network = KGSTMTN(preprocessor, settings, self.quantile, self.adapter_width).to(self.device)
        optimizer = torch.optim.AdamW(network.parameters(), lr=settings.learning_rate,
                                      weight_decay=settings.weight_decay, foreach=False)
        schedule = torch.optim.lr_scheduler.CosineAnnealingLR(
            optimizer, T_max=settings.epochs, eta_min=settings.cosine_min_lr,
        )
        levels = torch.tensor(QUANTILES, device=self.device, dtype=torch.float32)
        tau, penalty = [], None
        if self.regularization is not None:
            tau = _calibrate_tau(targets, self.regularization)
            penalty = K3Penalty(self.regularization, tau, settings.huber_delta).to(self.device)
            lambdas = torch.tensor([
                self.regularization.lambda_pqi, self.regularization.lambda_grade_margin, self.regularization.lambda_mono,
            ], device=self.device, dtype=torch.float32)
        if holdout is not None:
            hold_rows, hold_modes = holdout
            hold_features = self._tensors(preprocessor.transform(hold_rows, hold_modes))
            hold_labels = self._tensors(_targets(hold_rows, hold_modes, include_k3=False))
        rng = np.random.default_rng(self.random_seed)
        curve, best, best_epoch = [], float("inf"), 0
        for epoch in range(1, epochs + 1):
            network.train()
            summary = torch.zeros(7, device=self.device)
            permutation = torch.from_numpy(rng.permutation(len(rows))).to(self.device)
            for chunk in permutation.split(settings.batch_size):
                batch = {name: tensor.index_select(0, chunk) for name, tensor in features.items()}
                batch_labels = {name: tensor.index_select(0, chunk) for name, tensor in labels.items()}
                optimizer.zero_grad(set_to_none=True)
                output, gates = network(batch)
                prediction_loss = self._prediction_loss(output, batch_labels, levels)
                total = prediction_loss
                losses = output.new_zeros(3)
                if penalty is not None:
                    losses = penalty(output[:, :, int(self.quantile)], batch_labels)
                    total = total + (losses * lambdas).sum()
                total.backward()
                nn.utils.clip_grad_norm_(network.parameters(), settings.gradient_clip, foreach=False)
                optimizer.step()
                with torch.no_grad():
                    summary += len(chunk) * torch.cat([torch.stack([total, prediction_loss]), losses, gates.mean(dim=0)])
            train_stats = (summary / len(rows)).cpu().tolist()
            if not np.isfinite(train_stats).all():
                raise ValueError(f"Nonfinite neural training loss or gate at epoch {epoch}")
            entry = dict(zip(("train_loss", "train_prediction_loss", "train_pqi_loss", "train_grade_loss",
                              "train_mono_loss", "train_spatial_gate_mean", "train_prior_gate_mean"), train_stats))
            entry.update(epoch=epoch, learning_rate=optimizer.param_groups[0]["lr"])
            if holdout is not None:
                network.eval()
                with torch.no_grad():
                    output, gates = network(hold_features)
                    loss = self._prediction_loss(output, hold_labels, levels).item()
                    spatial, prior = gates.mean(dim=0).cpu().tolist()
                if not np.isfinite(loss):
                    raise ValueError(f"Nonfinite inner-holdout loss at epoch {epoch}")
                entry.update(inner_val_loss=loss, inner_spatial_gate_mean=spatial, inner_prior_gate_mean=prior)
                if loss < best - settings.early_stopping_min_delta:
                    best, best_epoch = loss, epoch
            curve.append(entry)
            schedule.step()
            if holdout is not None and epoch - best_epoch >= settings.early_stopping_patience:
                break
        return preprocessor, network.eval(), curve, best_epoch, dict(zip(SUBINDICES, tau))

    def fit(self, rows: pd.DataFrame, *, allow_validation_in_train: bool = False):
        require_fit_rows(rows, allow_validation_in_train=allow_validation_in_train,
                         split_error="Neural fitting needs one-year transitions from train")
        if not rows["after_eval_year"].eq(rows["as_of_year"] + 1).all():
            raise ValueError("Neural fitting needs one-year transitions from train")
        if self.device.type == "mps" and not torch.backends.mps.is_available():
            raise RuntimeError("The configured neural model requires an available PyTorch MPS device")
        rows = rows.loc[:, ~rows.columns.str.startswith("eval_only_")]
        if "k2" in self.groups:
            needs_priors = not set(PRIOR_REF_COLUMNS.values()).issubset(rows)
            if not needs_priors:
                needs_priors = not _prior_reference_ids(rows).issubset(rows["panel_row_id"])
            if allow_validation_in_train is True and not needs_priors:
                try:
                    audit_case_prior_references(rows, rows)
                except ValueError:
                    # Replace inherited priors that do not satisfy this fold's reference policy.
                    needs_priors = True
            if needs_priors:
                rows = rows.assign(**compute_case_priors(rows, rows, self.case_prior_top_k))
        modes = input_modes(rows)
        blocks = sorted(rows["spatial_block_id"].dropna().unique())
        fraction = self.settings.inner_holdout_fraction
        if len(blocks) < 2 or not 0 < fraction < 1 or rows["spatial_block_id"].isna().any():
            raise ValueError("Neural early stopping requires at least two spatial blocks and a proper holdout fraction")
        rng = np.random.default_rng(self.random_seed)
        holdout_blocks = sorted(rng.choice(blocks, size=min(len(blocks) - 1, ceil(len(blocks) * fraction)),
                                           replace=False).tolist())
        holdout = rows["spatial_block_id"].isin(holdout_blocks)
        variants = [("shared", tuple(MODE_INDICES))] if self.adapter_width else [
            (mode, (mode,)) for mode in MODE_INDICES
        ]
        fitted, curves, summaries = {}, {}, {}
        for name, network_modes in variants:
            started = perf_counter()
            subset = modes.isin(network_modes)
            full = rows.loc[subset]
            fit_index, hold_index = full.index[~holdout[subset]], full.index[holdout[subset]]
            if not len(fit_index) or not len(hold_index):
                raise ValueError(f"Both inner spatial folds need transitions for {name}")
            inner_fit, inner_holdout = full.loc[fit_index], full.loc[hold_index]
            inner_prior_audit = full_prior_audit = None
            if "k2" in self.groups:
                priors = compute_case_priors(full, inner_fit, self.case_prior_top_k)
                used = _prior_reference_ids(priors)
                if not used.issubset(inner_fit["panel_row_id"]):
                    raise ValueError("Inner case priors reference transitions outside the epoch-selection fit fold")
                inner_prior_audit = {"pool_rows": len(inner_fit), "used_reference_rows": len(used), "outside_pool_rows": 0}
                inner_fit = inner_fit.assign(**priors.loc[fit_index])
                inner_holdout = inner_holdout.assign(**priors.loc[hold_index])
                if allow_validation_in_train is True:
                    # The outer case history is common to both modes, including the separate heads.
                    # Verify its temporal and spatial gates before either full refit consumes it.
                    full_prior_audit = audit_case_prior_references(full, rows)
                    inner_prior_audit["chronology_and_spatial_gates"] = audit_case_prior_references(
                        full.assign(**priors), inner_fit,
                    )
            _, _, inner_curve, selected, inner_tau = self._train(
                inner_fit, modes.loc[fit_index], network_modes, self.settings.epochs,
                holdout=(inner_holdout, modes.loc[hold_index]),
            )
            prep, network, refit_curve, _, tau = self._train(full, modes.loc[full.index], network_modes, selected)
            if self.device.type == "mps":
                torch.mps.synchronize()
            fitted[name] = prep, network
            curves[name] = {"epoch_selection": inner_curve, "full_fold_refit": refit_curve}
            summaries[name] = {
                "parameter_count": sum(parameter.numel() for parameter in network.parameters()),
                "fit_seconds": perf_counter() - started,
                "fit_rows": len(full), "inner_fit_rows": len(fit_index), "inner_holdout_rows": len(hold_index),
                "inner_holdout_blocks": holdout_blocks, "max_outcome_year": int(full["after_eval_year"].max()),
                "inner_case_prior_audit": inner_prior_audit,
                "full_fold_case_prior_audit": full_prior_audit,
                "selected_epoch": selected,
                "tau": tau, "inner_train_tau": inner_tau,
                "feature_names": {mode: self.feature_names(mode) for mode in network_modes},
                "vocabulary_sizes": {column: len(vocab) + 1 for column, vocab in prep.vocabularies.items()},
            }
        self.fitted, self.training_curves, self.fit_summary = fitted, curves, summaries
        return self

    def predict_unclipped_indices(self, rows, mode):
        preprocessor, network = self.fitted["shared" if self.adapter_width else mode]
        indices = MODE_INDICES[mode]
        if rows.empty:
            shape = (0, len(indices), len(QUANTILES)) if self.quantile else (0, len(indices))
            return np.empty(shape)
        values = []
        with torch.no_grad():
            step = self.settings.batch_size
            for start in range(0, len(rows), step):
                batch = self._tensors(preprocessor.transform(rows.iloc[start:start + step], mode))
                output, _ = network(batch)
                values.append(output[:, :len(indices)].cpu().numpy())
        delta = np.concatenate(values).astype(float)
        current = _numeric(rows, [f"{name}_t" for name in indices])
        return current[:, :, None] + delta if self.quantile else current + delta[:, :, 0]

    def predict_unclipped_index(self, rows, mode, indicator):
        position = MODE_INDICES[mode].index(indicator)
        return self.predict_unclipped_indices(rows, mode)[:, position]

    def predict_index(self, rows, mode, indicator):
        return self.predict_unclipped_index(rows, mode, indicator).clip(0, 100)
