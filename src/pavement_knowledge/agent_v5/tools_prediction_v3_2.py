"""Read-only adapter exposing prediction_v3_2 scenarios and transition evidence to Agent V5."""
from functools import lru_cache
import json

import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v3_2 import CFG, DATA, GROWTH, META, QUANTILES
from pavement_knowledge.prediction_v3_2.decay_model import Decay
from pavement_knowledge.prediction_v3_2.evidence import as_of as _as_of_cutoff
from pavement_knowledge.prediction_v3_2.intervention_model import SPARSE, Treatment
from pavement_knowledge.prediction_v3_2.observation_model import Observation
from pavement_knowledge.prediction_v3_2.simulator import simulate

REQUIRED_FILES = (
    "operational_2025.parquet",
    "origin_posterior.parquet",
    "annual_evidence.parquet",
    "assumption_envelope.parquet",
    "model.json",
)

EVIDENCE_LABELS = {
    "same_lane_strict_order": "同车道严格跨年候选",
    "same_lane_same_year_order_unknown": "同车道同年标注（先后未知）",
    "direction_level_candidate": "仅方向级候选",
    "conflict": "养护证据冲突",
    "suspected_routine_patch": "疑似日常修补线索（间接证据）",
    "no_record_found": "未见对应养护记录（不等于未养护）",
    "history_unprovided": "未提供养护历史（不等于未养护）",
}


def available_v3_2() -> bool:
    return all((DATA / name).is_file() for name in REQUIRED_FILES)


def _clean_value(v):
    if v is None:
        return None
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.integer, int)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if not np.isfinite(v) else float(v)
    if pd.isna(v):
        return None
    return v


def _clean_records(df: pd.DataFrame) -> list[dict]:
    return [{k: _clean_value(v) for k, v in row.items()} for row in df.to_dict("records")]


def _artifact_fingerprint() -> tuple[tuple[str, int, int], ...]:
    items = []
    for name in REQUIRED_FILES:
        st = (DATA / name).stat()
        items.append((name, st.st_mtime_ns, st.st_size))
    return tuple(items)


@lru_cache(maxsize=2)
def _load_model_bundle_cached(fingerprint: tuple[tuple[str, int, int], ...]):
    raw = json.loads((DATA / "model.json").read_text())
    d = raw["decay"]
    decay = Decay(
        cutoff=int(d["cutoff"]),
        coefficients=np.asarray(d["coefficients"], dtype=float),
        medians=np.asarray(d["medians"], dtype=float),
        positive=np.asarray(d["positive"], dtype=float),
        route_effects=d.get("route_effects", {"legacy": 0.}),
    )
    o = raw["observation"]
    obs = Observation(
        sigma=float(o["sigma"]),
        family=str(o["family"]),
        flagged_batches=tuple(o.get("flagged_batches", ())),
    )
    return raw, decay, obs, raw["intervention"]


def _load_model_bundle():
    return _load_model_bundle_cached(_artifact_fingerprint())


@lru_cache(maxsize=2)
def _treatment_catalog_cached(fingerprint: tuple[tuple[str, int, int], ...]) -> list[dict]:
    _, _, _, intervention = _load_model_bundle_cached(fingerprint)
    rows = []
    for tid, item in intervention["support"].items():
        rows.append(dict(
            treatment_id=tid,
            name=item["standard_name"],
            family=item.get("family"),
            evidence_tier=item["evidence_tier"],
            n_projects=int(item["n_projects"]),
            n_units=int(item["n_units"]),
            mixed_projects=int(item.get("mixed_projects") or 0),
            mixed_units=int(item.get("mixed_units") or 0),
            pci_min=_clean_value(item.get("pci_min")),
            pci_max=_clean_value(item.get("pci_max")),
            routes=item.get("routes") or "",
        ))
    rows.sort(key=lambda r: (r["evidence_tier"] == SPARSE, -r["n_projects"], r["treatment_id"] != "TRT_NOVACHIP", r["treatment_id"]))
    return rows


def treatment_catalog() -> list[dict]:
    return _treatment_catalog_cached(_artifact_fingerprint())


def resolve_treatment_alias(text: str) -> str | None:
    if not available_v3_2() or not text:
        return None
    upper = text.upper()
    _, _, _, intervention = _load_model_bundle()
    support = intervention["support"]
    for tid in support:
        if tid in upper:
            return tid
    alias_pairs = [
        ("NOVACHIP", "TRT_NOVACHIP"),
        ("超薄磨耗层", "TRT_NOVACHIP"),
        ("超级微表处", "TRT_SUPER_MICRO_SURFACING"),
        ("超级微表", "TRT_SUPER_MICRO_SURFACING"),
        ("普通微表处", "TRT_MICRO_SURFACING"),
        ("就地热再生", "TRT_HOT_IN_PLACE_RECYCLING"),
        ("热再生", "TRT_HOT_IN_PLACE_RECYCLING"),
        ("HIR", "TRT_HOT_IN_PLACE_RECYCLING"),
        ("OGFC-10", "TRT_OGFC_10"),
        ("OGFC", "TRT_OGFC_10"),
        ("HET-P", "TRT_HET_P"),
        ("超粘磨耗层", "TRT_ULTRA_BOND_WEARING"),
        ("含砂雾封层", "TRT_CAP_FOG_SEAL"),
    ]
    for alias, tid in alias_pairs:
        if alias in upper and tid in support:
            return tid
    for tid, spec in support.items():
        name = str(spec.get("standard_name") or "").upper()
        if name and name in upper:
            return tid
    return None


def is_ambiguous_micro_surfacing(text: str) -> bool:
    if not text or resolve_treatment_alias(text) is not None:
        return False
    return ("微表处" in text or "微表面" in text) and "超级微表" not in text and "普通微表" not in text


def _path_rows(df: pd.DataFrame, env: pd.DataFrame | None = None, ref: pd.DataFrame | None = None) -> list[dict]:
    cols = [
        "horizon", "target_year", "x_mean", "x_risk",
        *(f"x_q{q:02d}" for q in QUANTILES),
        "y_mean", "y_risk",
        *(f"y_q{q:02d}" for q in QUANTILES),
    ]
    merged = df[cols].sort_values("target_year").copy()
    if env is not None and not env.empty:
        merged = merged.merge(
            env[["target_year", "x_mean_min", "x_mean_max", "y_mean_min", "y_mean_max",
                 "x_risk_min", "x_risk_max", "y_risk_min", "y_risk_max"]],
            on="target_year", how="left",
        )
    if ref is not None and not ref.empty:
        r = ref.sort_values("target_year").reset_index(drop=True)
        merged = merged.reset_index(drop=True)
        merged["x_difference"] = merged["x_mean"] - r["x_mean"]
        merged["y_difference"] = merged["y_mean"] - r["y_mean"]
    return _clean_records(merged)


def load_v3_2_unit_forecast(
    segment_id: str,
    *,
    scenario: str = "medium",
    treatment_id: str | None = None,
    treatment_year: int | None = None,
    timing: str = "pre_inspection",
) -> dict:
    if not available_v3_2():
        raise FileNotFoundError("prediction_v3_2 artifacts are not available")
    if scenario not in GROWTH:
        raise ValueError(f"Unsupported traffic scenario: {scenario}")
    if timing not in ("pre_inspection", "post_inspection"):
        raise ValueError(f"Unsupported construction timing: {timing}")
    if (treatment_id is None) != (treatment_year is None):
        raise ValueError("Specify both treatment_id and treatment_year for an intervention scenario")

    origin_df = pd.read_parquet(DATA / "origin_posterior.parquet", filters=[("segment_id", "=", segment_id)])
    if origin_df.empty:
        raise KeyError(f"未在 prediction_v3_2 运营快照中找到单元 {segment_id}。")
    origin_row = origin_df.iloc[0]
    origin_year = int(origin_row["as_of_year"])

    op_df = pd.read_parquet(
        DATA / "operational_2025.parquet",
        filters=[("segment_id", "=", segment_id), ("scenario", "=", scenario)],
    ).sort_values("target_year")
    env_df = pd.read_parquet(
        DATA / "assumption_envelope.parquet",
        filters=[("segment_id", "=", segment_id)],
    ).sort_values("target_year")
    natural_path = _path_rows(op_df, env=env_df if scenario == "medium" else None)

    _, decay, obs, intervention_model = _load_model_bundle()
    intervention_payload = None
    if treatment_id is not None:
        tyear = int(treatment_year)
        if treatment_id not in intervention_model["support"]:
            raise ValueError(f"未知工法 {treatment_id}。")
        if not origin_year < tyear <= origin_year + CFG["horizons"]:
            raise ValueError(f"施工年份需在 {origin_year + 1}–{origin_year + CFG['horizons']} 之间。")
        grid_mass = np.asarray(origin_row["grid_mass"], dtype=float)[None, :]
        base_cols = [
            "route_id", "segment_id", "as_of_year", "pci_standard_t", "tau_crit",
            "service_age_years", "heavy_vehicle_veh_per_day", "traffic_is_suspected_outlier",
        ]
        base_df = origin_df[base_cols].reset_index(drop=True)
        timing_paths, receipt_info = {}, None
        for t_mode in ("pre_inspection", "post_inspection"):
            plan = Treatment(treatment_id=treatment_id, segment_id=segment_id,
                             treatment_year=tyear, timing=t_mode)
            ref, alt, info, _, _ = simulate(
                base_df, grid_mass, decay, obs, scenario=scenario,
                horizon=CFG["horizons"], requests=[plan], treatment_model=intervention_model,
            )
            timing_paths[t_mode] = _path_rows(alt, ref=ref)
            if t_mode == timing:
                receipt_info = info[0]
        item = intervention_model["support"][treatment_id]
        intervention_payload = {
            "treatment_id": treatment_id,
            "treatment_name": item["standard_name"],
            "treatment_year": tyear,
            "requested_timing": timing,
            "effective_year": tyear + int(timing == "post_inspection"),
            "evidence_tier": receipt_info["evidence_tier"],
            "scenario_source": receipt_info["scenario_source"],
            "applied_rho": _clean_value(receipt_info["applied_rho"]),
            "point_estimate": _clean_value(receipt_info["point_estimate"]),
            "rho_lo": _clean_value(receipt_info["rho_lo"]),
            "rho_hi": _clean_value(receipt_info["rho_hi"]),
            "n_projects": int(receipt_info["n_projects"]),
            "n_units": int(receipt_info["n_units"]),
            "mixed_projects": int(receipt_info.get("mixed_projects") or 0),
            "mixed_units": int(receipt_info.get("mixed_units") or 0),
            "pci_min": _clean_value(receipt_info.get("pci_min")),
            "pci_max": _clean_value(receipt_info.get("pci_max")),
            "routes": receipt_info.get("routes") or "",
            "in_support": bool(receipt_info.get("in_support")),
            "evidence_gap": receipt_info.get("evidence_gap"),
            "related_methods": {k: int(v) for k, v in (receipt_info.get("related_methods") or {}).items()},
            "pre_inspection_path": timing_paths["pre_inspection"],
            "post_inspection_path": timing_paths["post_inspection"],
            "selected_path": timing_paths[timing],
        }

    input_mode = str(origin_row["input_mode"])
    return {
        **META,
        "trained_through": int(origin_row["trained_through"]),
        "as_of_year": origin_year,
        "route_id": str(origin_row["route_id"]),
        "segment_id": segment_id,
        "direction_code": _clean_value(origin_row["direction_code"]),
        "lane_code": _clean_value(origin_row["lane_code"]),
        "source_record_id": _clean_value(origin_row["source_record_id"]),
        "input_mode": input_mode,
        "pqi": None,
        "pqi_status": "unavailable_pci_only" if input_mode == "pci_fallback" else "not_forecasted_in_pci_v3_2",
        "score_definition": "PCI_standard",
        "scenario": scenario,
        "traffic_growth": float(GROWTH[scenario]),
        "tau_crit": float(origin_row["tau_crit"]),
        "y0": float(origin_row["y0"]),
        "x0_mean": float(origin_row["x0_mean"]),
        "x0_q05": float(origin_row["x0_q05"]),
        "x0_q50": float(origin_row["x0_q50"]),
        "x0_q95": float(origin_row["x0_q95"]),
        "x0_p100": float(origin_row["x0_p100"]),
        "history_n": int(origin_row["history_n"]),
        "reset_windows": int(origin_row["reset_windows"]),
        "sigma_obs": float(obs.sigma),
        "risk_targets": {"latent": "P(X < tau_crit)", "observed": "P(Y < tau_crit)"},
        "observation_layer_note": "检测误差属于无养护自然衰减与指定养护情景共同的观测层，单次实测 PCI 仍可能高于上年。",
        "natural_path": natural_path,
        "intervention": intervention_payload,
        "treatment_catalog": treatment_catalog(),
        "is_counterfactual": intervention_payload is not None,
    }


def load_v3_2_unit_evidence(segment_id: str, *, as_of_year: int | None = None) -> dict:
    if not available_v3_2():
        raise FileNotFoundError("prediction_v3_2 artifacts are not available")
    cols = [
        "segment_id", "route_id", "direction_code", "lane_code", "as_of_year", "after_eval_year",
        "pci_standard_t", "target_pci_standard_t1", "target_delta_pci_standard", "sri_t", "target_sri_t1",
        "evidence_class", "event_ids", "candidate_count", "has_backfill", "conflict", "same_lane",
        "direction_only", "strict_order", "history_unprovided", "suspected_routine_patch", "strict_pattern",
        "conflict_year", "first_lane_year", "first_direction_year", "history_provided_t", "history_provided_t1", "dated_events",
        "raw_history_t", "raw_history_t1", "long_crack_m_t", "long_crack_m_state_t1",
        "trans_crack_m_t", "trans_crack_m_state_t1", "long_patch_m_t", "long_patch_m_t1",
        "trans_patch_m_t", "trans_patch_m_t1", "block_patch_m2_t", "block_patch_m2_t1",
        "neighbor_n", "neighbor_rises", "pci_locator_t", "pci_locator_t1", "pci_row_t", "pci_row_t1",
    ]
    filters = [("segment_id", "=", segment_id)]
    if as_of_year is not None:
        filters.append(("after_eval_year", "<=", int(as_of_year)))
    df = pd.read_parquet(
        DATA / "annual_evidence.parquet",
        filters=filters,
        columns=cols,
    )
    if as_of_year is not None:
        cutoff = int(as_of_year)
        df = _as_of_cutoff(df, cutoff)
        # The model recomputes flags but retains the retrospective source ledger.
        for field in ("first_lane_year", "first_direction_year", "conflict_year"):
            df[field] = df[field].where(df[field] <= cutoff)
        df["dated_events"] = df.dated_events.fillna("").map(
            lambda ledger: "|".join(item for item in ledger.split("|")
                                    if item and int(item.partition(":")[0]) <= cutoff) or None)
        # Raw cells can mix backfills with valid entries. Historical facts already
        # expose the dated source tokens separately in historical_metrics.
        df[["raw_history_t", "raw_history_t1"]] = None
    df = df.sort_values("as_of_year")
    rows = _clean_records(df)
    for row in rows:
        if row["sri_t"] is not None and row["target_sri_t1"] is not None:
            row["sri_delta"] = round(row["target_sri_t1"] - row["sri_t"], 4)
            row["sri_drop"] = round(max(0.0, row["sri_t"] - row["target_sri_t1"]), 4)
        else:
            row["sri_delta"] = None
            row["sri_drop"] = None
        if row["target_delta_pci_standard"] is not None:
            row["pci_abs_delta"] = round(abs(row["target_delta_pci_standard"]), 4)
        else:
            row["pci_abs_delta"] = None
        row["evidence_label"] = EVIDENCE_LABELS.get(row["evidence_class"], row["evidence_class"])
        row["same_year_order_note"] = (
            "同年检测与养护均缺少具体月日，无法仅凭年份先后判定施工与检测顺序。"
            if row["evidence_class"] == "same_lane_same_year_order_unknown" else None
        )
    return {
        **META,
        "segment_id": segment_id,
        "transition_count": len(rows),
        "transitions": rows,
    }
