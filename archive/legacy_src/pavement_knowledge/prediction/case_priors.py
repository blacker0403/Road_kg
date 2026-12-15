"""Year-gated, out-of-route nearest historical transitions."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .normative import SUBINDICES

# Fixed bin widths and upper bounds keep the distance scale independent of future folds.
NUMERIC_BINS = {
    "pci_standard_t": (5, 100),
    "rdi_t": (5, 100),
    "sri_t": (5, 100),
    "heavy_vehicle_veh_per_day": (1_000, 30_000),
    "service_age_years": (3, 45),
}
CONTEXT = (
    "distress_alligator_flag_t", "structure_category", "base_category",
    "heavy_vehicle_veh_per_day", "service_age_years",
)
SIMILARITY_FEATURES = {
    "full_5": ("pci_standard_t", "rdi_t", "sri_t", *CONTEXT),
    "pci_fallback": ("pci_standard_t", *CONTEXT),
}
PRIOR_PREFIXES = {"full_5": "hist_prior", "pci_fallback": "hist_pci_prior"}
PRIOR_REF_COLUMNS = {mode: f"{prefix}_ref_row_ids_t" for mode, prefix in PRIOR_PREFIXES.items()}


def prior_columns(mode: str) -> tuple[str, ...]:
    prefix = PRIOR_PREFIXES[mode]
    indices = SUBINDICES if mode == "full_5" else ("pci_standard",)
    return (
        f"has_{prefix}_t",
        f"{prefix}_similarity_weight_t",
        *(f"{prefix}_{name}_delta_{stat}_t" for name in indices for stat in ("p50", "iqr")),
    )


def _encode(panel: pd.DataFrame, features: tuple[str, ...]) -> np.ndarray:
    codes = []
    for column in features:
        if column in NUMERIC_BINS:
            width, maximum = NUMERIC_BINS[column]
            source = panel[column]
            if column == "heavy_vehicle_veh_per_day":
                source = source.mask(panel["traffic_is_suspected_outlier"].fillna(False))
            values = source.to_numpy(dtype=float, na_value=np.nan)
            binned = np.floor(np.clip(values, 0, maximum) / width)
            codes.append(np.where(np.isfinite(values), binned, -1).astype(np.int32))
        else:
            codes.append(pd.factorize(panel[column], sort=True)[0].astype(np.int32))
    return np.column_stack(codes)


def _similarity(queries: np.ndarray, refs: np.ndarray, features: tuple[str, ...]) -> np.ndarray:
    # Integer scores make tied similarities stable across feature ordering and platforms.
    score = np.zeros((len(queries), len(refs)), dtype=np.int32)
    for i, column in enumerate(features):
        query, ref = queries[:, i, None], refs[None, :, i]
        known = (query >= 0) & (ref >= 0)
        if column in NUMERIC_BINS:
            width, maximum = NUMERIC_BINS[column]
            contribution = 1_000 - (1_000 * np.abs(query - ref) * width // maximum)
        else:
            contribution = 1_000 * (query == ref)
        score += np.where(known, contribution, 0)
    return score


def _decay_quantiles(deltas: np.ndarray, weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    valid = np.isfinite(deltas) & (weights > 0)
    order = np.argsort(np.where(valid, deltas, np.inf), axis=1, kind="stable")
    values = np.take_along_axis(deltas, order, axis=1)
    cdf = np.take_along_axis(np.where(valid, weights, 0.0), order, axis=1).cumsum(axis=1)
    total = cdf[:, -1]
    quantiles = []
    for q in (0.25, 0.50, 0.75):
        position = (cdf >= total[:, None] * q).argmax(axis=1)
        quantiles.append(np.where(total > 0, values[np.arange(len(deltas)), position], np.nan))
    return quantiles[1], quantiles[2] - quantiles[0]


def _prior_family(queries: pd.DataFrame, reference_pool: pd.DataFrame, mode: str, top_k: int) -> pd.DataFrame:
    """Search binned profiles in batches, searching each unique query profile once per route/year."""
    features = SIMILARITY_FEATURES[mode]
    if queries is reference_pool:
        query_codes = ref_codes = _encode(queries, features)
        query_blocks = ref_blocks = pd.factorize(queries["spatial_block_id"])[0]
    else:
        # Both sides must use the same categorical codes. Read outcomes only from the reference pool.
        context = list(dict.fromkeys((*features, "traffic_is_suspected_outlier", "spatial_block_id")))
        profiles = pd.concat([queries[context], reference_pool[context]], ignore_index=True)
        query_codes, ref_codes = np.split(_encode(profiles, features), [len(queries)])
        query_blocks, ref_blocks = np.split(pd.factorize(profiles["spatial_block_id"])[0], [len(queries)])
    names = prior_columns(mode)
    targets = SUBINDICES if mode == "full_5" else ("pci_standard",)
    delta = reference_pool[[f"target_delta_{name}" for name in targets]].to_numpy(dtype=float)
    base_year = reference_pool["as_of_year"].to_numpy()
    after_year = reference_pool["after_eval_year"].to_numpy()
    routes = reference_pool["route_id"].to_numpy()
    row_ids = reference_pool["panel_row_id"].to_numpy()
    order = np.lexsort((row_ids, -after_year))  # Most recent outcome first, then stable row ID.
    results = np.full((len(queries), len(names)), np.nan)
    results[:, 0] = 0
    references: list[list[int]] = [[] for _ in range(len(queries))]

    for (year, route), query_rows in queries.groupby(["as_of_year", "route_id"], sort=True).indices.items():
        eligible = (after_year <= year) & (base_year < year) & (routes != route) & np.isfinite(delta[:, 0])
        pool = order[eligible[order]]
        if not len(pool):
            continue

        # Route-prefixed blocks normally make this exclusion redundant. Keep the gate
        # explicit so it also holds for shared blocks in alternate sources.
        focal_blocks = query_blocks[query_rows]
        block_guard = np.where(np.isin(focal_blocks, ref_blocks[pool]), focal_blocks, -1)
        profile, inverse = np.unique(
            np.column_stack((query_codes[query_rows], block_guard)), axis=0, return_inverse=True,
        )
        k = min(top_k, len(pool))
        profile_results = np.empty((len(profile), len(names)))
        profile_refs: list[list[int]] = []
        n_pool = len(pool)
        tie_break = np.arange(n_pool, 0, -1)
        for start in range(0, len(profile), 96):
            batch = profile[start:start + 96]
            score = _similarity(batch[:, :-1], ref_codes[pool], features)
            score[batch[:, -1, None] == ref_blocks[pool]] = 0
            rank = score.astype(np.int64) * (n_pool + 1) + tie_break
            best = np.argpartition(rank, -k, axis=1)[:, -k:]
            best_rank = np.take_along_axis(rank, best, axis=1)
            best = np.take_along_axis(best, np.argsort(-best_rank, axis=1), axis=1)
            selected = pool[best]
            weights = np.take_along_axis(score, best, axis=1) / (1_000 * len(features))
            count = (weights > 0).sum(axis=1)
            batch_results = profile_results[start:start + len(batch)]
            batch_results[:, 0] = count > 0
            batch_results[:, 1] = weights.sum(axis=1) / np.where(count > 0, count, np.nan)
            for i in range(len(targets)):
                batch_results[:, 2 + 2 * i], batch_results[:, 3 + 2 * i] = _decay_quantiles(
                    delta[selected, i], weights,
                )
            profile_refs.extend(row_ids[indices[w > 0]].tolist() for indices, w in zip(selected, weights))
        results[query_rows] = profile_results[inverse]
        for row, profile_index in zip(query_rows, inverse):
            references[row] = profile_refs[profile_index]

    frame = pd.DataFrame(results, columns=names, index=queries.index)
    frame[names[0]] = frame[names[0]].astype(bool)
    frame[PRIOR_REF_COLUMNS[mode]] = references
    return frame


def compute_case_priors(queries: pd.DataFrame, reference_pool: pd.DataFrame, top_k: int = 25) -> pd.DataFrame:
    """Compute both prior families using historical outcomes from the specified pool."""
    if top_k < 1:
        raise ValueError("top_k must be positive")
    return pd.concat(
        [_prior_family(queries, reference_pool, mode, top_k) for mode in SIMILARITY_FEATURES], axis=1,
    )


def add_case_priors(panel: pd.DataFrame, top_k: int = 25) -> pd.DataFrame:
    """Full-5 and independent PCI-only similarity, with selected reference IDs for audit."""
    return pd.concat([panel, compute_case_priors(panel, panel, top_k)], axis=1)


def audit_case_prior_references(queries: pd.DataFrame, reference_pool: pd.DataFrame) -> dict:
    """Verify every recorded reference against its actual pool, year, route and block."""
    pool_ids = pd.Index(reference_pool["panel_row_id"])
    pool_after = reference_pool["after_eval_year"].to_numpy()
    if not (pool_after == reference_pool["as_of_year"].to_numpy() + 1).all():
        raise ValueError("K2 case-prior references require one-year transitions")
    query_year = queries["as_of_year"].to_numpy()
    audit = {}
    for mode, column in PRIOR_REF_COLUMNS.items():
        lists = queries[column].to_list()
        repeated = np.repeat(np.arange(len(queries)), [len(ids) for ids in lists])
        references = np.concatenate(lists, dtype=np.int64, casting="unsafe") if lists else np.empty(0, dtype=np.int64)
        positions = pool_ids.get_indexer(references)
        if (positions < 0).any():
            raise ValueError(f"{mode} case-prior IDs outside the reference pool")
        if ((pool_after[positions] > query_year[repeated]).any() or any(
            (reference_pool[key].to_numpy()[positions] == queries[key].to_numpy()[repeated]).any()
            for key in ("route_id", "spatial_block_id")
        )):
            raise ValueError(f"{mode} case-prior references violate the as-of year, route or block exclusion")
        audit[mode] = {"references": len(references), "unique_ids": len(np.unique(references)),
                       "max_outcome_year": int(pool_after[positions].max()) if len(positions) else None}
    return audit
