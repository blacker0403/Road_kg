"""One annual fit per project vintage and scenario. Render after choosing the cohort."""

from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd

from ..prediction_v3_4 import universal_selector as v34
from . import C2_TREATMENTS, CFG, META
from . import panel_builder as ds
from .model_cache import load_cached_forecast, save_cached_forecast

HYBRID_F0 = "gd_hybrid_f0_v3_5"
B3_LINEAR = "gd_b3_linear_v3_5"
B4_LGBM = "gd_b4_lgbm_v3_5"
ENGINES = {"hybrid_f0": HYBRID_F0, "b3_linear": B3_LINEAR, "b4_lgbm": B4_LGBM}
CALIBRATION = {HYBRID_F0: "spatial_asymmetric_cqr", B3_LINEAR: "linear_quantile", B4_LGBM: "lgbm_quantile"}
RATIONALE = "一年期同址配对推演，Hybrid-F0、B3 和 B4 按相同单元比较。处治情景仅反映观测关联。"


def compare(references, primary, keys=None):
    """Aggregate unrounded predictions by unit, never by preview page."""
    frame = references if keys is None else references.loc[references.index.isin(keys)]
    result = {}
    for engine, model in ENGINES.items():
        paired = frame[[engine, primary]].notna().all(axis=1)
        x = frame.loc[paired]
        stats = (
            x[engine].mean(),
            x[engine + "_width"].mean(),
            x[engine + "_risk"].mean(),
            (x[engine] - x[primary]).abs().max(),
        )
        result[engine] = dict(
            selected_model=model,
            n_units=len(x),
            **dict(
                zip(
                    ("mean_q50", "mean_width80", "mean_p_deg", "max_abs_diff_vs_primary"),
                    [float(v) if pd.notna(v) else None for v in stats],
                )
            ),
        )
    return result


def _annual(frames, info, metric, engine, by_identity, hit, digest):
    selected = ENGINES[engine]
    name = metric.lower()
    frame = frames[engine]
    key = "identity" if by_identity else "segment_id"
    if frame[key].duplicated().any():
        raise ValueError("Ambiguous segment ID, use by_identity=True")
    ref = pd.DataFrame(index=pd.Index(frame[key]))
    for label, data in frames.items():
        if not data[key].equals(frame[key]):
            raise ValueError("Inconsistent triad units")
        ref[label] = data[name + "_q50"].to_numpy()
        ref[label + "_width"] = (data[name + "_q90"] - data[name + "_q10"]).to_numpy()
        ref[label + "_risk"] = data.p_deg.to_numpy()
    selection = dict(
        **META,
        selected_model=selected,
        selection_rationale=RATIONALE,
        forecast_release_version="v3_5",
        cache_hit=hit,
        calibration_mode=CALIBRATION[selected],
        feature_tier=info["features"][engine],
        active_feature_count=info["counts"][engine],
        triad_comparison=compare(ref, engine),
        _triad_references=ref,
        **info["summary"],
    )
    if digest:
        selection["model_cache_sha256"] = digest
    if metric == "PBI":
        selection["pbi_carry_forward"] = True
    year = info["origin"] + 1
    curves, partial = {}, {}
    cols = [key, name + "_q10", name + "_q50", name + "_q90", "p_deg", "pqi_bound_lo", "pqi_bound_hi"]
    for unit, lo, mid, hi, risk, lower, upper in frame[cols].itertuples(index=False, name=None):
        if pd.notna(mid):
            curves[unit] = [
                {
                    "year": year,
                    name: mid,
                    name + "_q50": mid,
                    name + "_min": lo,
                    name + "_max": hi,
                    "p_deg": risk,
                }
            ]
        elif metric == "PQI":
            partial[unit] = [{"year": year, "lower": lower, "upper": upper}]
    if partial:
        selection["_partial_pqi"] = partial
    return selection, curves


def _long_term(source, origin, seed):
    if seed:
        # Preserve the validated operational curves. Historical origins have no released snapshot.
        if origin != v34.v33.CFG["operational_origin"]:
            return pd.DataFrame(), {}
        stream, digest = v34.v33._snapshot(v34.v33.MULTI_FILE, origin)
        columns = [
            "segment_id",
            "target_year",
            "horizon",
            "input_mode",
            "trained_through",
            *META,
            *v34.METRICS.values(),
        ]
        rows = pd.read_parquet(
            stream,
            columns=columns,
            filters=[("scenario", "=", "baseline"), ("model", "=", v34.v33.AGE), ("as_of_year", "=", origin)],
        )
        if (
            rows.empty
            or not rows.trained_through.eq(v34.v33.CFG["locked_origin"]).all()
            or not rows.target_year.eq(origin + rows.horizon).all()
            or rows.duplicated(["segment_id", "horizon"]).any()
            or not rows.groupby("segment_id").size().eq(5).all()
            or any(not rows[k].eq(value).all() for k, value in META.items())
        ):
            raise ValueError("Invalid frozen forecast curves")
        return rows, {"snapshot": digest}
    pairs, current, profile = v34.build_causal_regional_panel(source, origin=origin)
    model = v34.fit_and_predict_long_term(pairs, current, origin=origin, horizon_years=5)
    info = {
        "maturity": asdict(v34.assess_project_maturity(pairs, current, profile)),
        "feature_profile": asdict(profile),
        "long": (model.selected_model, model.metrics),
        "unknown_available_year_rows": current.attrs.get("unknown_available_year_rows", 0),
        "fitted_parameters": model.fitted_parameters,
    }
    return v34._profile_points(model.forecasts, current, annual=False), info


def _regional(source, origin, db_path, h1_path, exclusions):
    from ..prediction_v3_4.dynamic_features import _annual_rows

    panel = ds.build_regional_asphalt_panel(source, origin, **exclusions)
    if panel.empty or panel.duplicated(ds.KEY).any():
        return None
    # Retain the external lane and direction in the display key, independent of feature encoding.
    identities = _annual_rows(source.loc[source.as_of_year.le(origin)].copy(), None)
    if identities.groupby("segment_id")._unit.nunique().gt(1).any():
        return None
    panel = panel.drop(columns=["identity"], errors="ignore")
    panel = panel.merge(
        identities[["segment_id", "as_of_year", "identity"]], on=["segment_id", "as_of_year"], validate="1:1"
    )
    if db_path is not None:
        original = ds.build_duckdb_asphalt_panel(db_path, origin, h1_path=h1_path, **exclusions)
        indexed = original.set_index(ds.KEY).reindex(pd.MultiIndex.from_frame(panel[ds.KEY]))
        same = np.isclose(indexed.pci_standard, panel.pci_standard, rtol=0, atol=1e-8)
        if "inspection_id" in panel:
            same &= indexed.inspection_id_pqi.to_numpy() == panel.inspection_id.to_numpy()
        for k in ds.INDIVIDUAL + ds.GROUPS + ["dr_standard_pct"]:
            panel.loc[same, k] = panel.loc[same, k].fillna(
                pd.Series(indexed[k].to_numpy(), index=panel.index)
            )
        valid = set(panel.loc[same, "segment_id"]) - set(panel.loc[~same, "segment_id"])
        panel.attrs["events"] = tuple(e for e in original.attrs["events"] if e[0] in valid)
    panel.attrs["distress_detail_available"] = bool(panel[ds.INDIVIDUAL].notna().any().any())
    return panel


def training_pool(panel, origin):
    if panel is None or panel.empty:
        return None
    pairs = ds.build_causal_transitions(panel, origin)
    train = pairs[pairs.training_weight.gt(0) & pairs.d_pci_standard.notna()].copy()
    natural = train[train.data_subclass.eq(ds.C1A)]
    if (
        len(train) < CFG["min_training_pairs"]
        or not train[[k + "_end" for k in ["rqi", "rdi", "sri", "pbi", "pqi"]]].notna().any().any()
        or natural.spatial_block_1km_id.nunique() < CFG["min_spatial_blocks"]
    ):
        return None
    return train


def run_triad_forecast(
    source_panel=None,
    *,
    metric,
    origin,
    horizon_years=1,
    project_id=None,
    data_version=None,
    project_dir=None,
    cache_dir=None,
    seed_snapshot=False,
    db_path=None,
    h1_path=None,
    scenario_treatment=None,
    decay_model=None,
    by_identity=False,
    traffic_growth="baseline",
    stress_test=False,
    ipcw=False,
    allow_zero_shot_transfer=False,
    progress=None,
    exclude_route_id=None,
    exclude_spatial_block_id=None,
    seeds=None,
    epochs=None,
):
    if (
        metric not in v34.METRICS
        or type(origin) is not int
        or type(horizon_years) is not int
        or not 1 <= horizon_years <= 5
        or traffic_growth not in v34.v33.GROWTH
        or any(
            type(v) is not bool
            for v in (stress_test, ipcw, allow_zero_shot_transfer, seed_snapshot, by_identity)
        )
        or decay_model not in (None, *ENGINES, "markov", "modified_s", "exponential")
        or scenario_treatment not in (None, *C2_TREATMENTS)
    ):
        raise ValueError("Invalid triad forecast or scenario_treatment")
    report = progress or (lambda done, total: None)
    report(0, 100)
    engine = decay_model or "hybrid_f0"
    annual = horizon_years == 1 and engine in ENGINES
    exclusions = {"exclude_route_id": exclude_route_id, "exclude_spatial_block_id": exclude_spatial_block_id}
    shared = not any(v is not None for v in exclusions.values())
    if seed_snapshot:
        if project_dir is not None or cache_dir is not None and Path(cache_dir).name != ".v3_5_seed_cache":
            raise ValueError("Read-only seed requires a separate .v3_5_seed_cache")
        if db_path is None:
            from ..agent_v5 import MOUNT

            db_path = MOUNT["database"]
        source = None
    else:
        source = pd.DataFrame(source_panel).reset_index(drop=True)
        if "as_of_year" not in source and "year" in source:
            source["as_of_year"] = source.year
        if not shared:
            kept = ds.build_regional_asphalt_panel(
                source.assign(_source_row=source.index), origin, **exclusions
            )
            source = source.loc[kept["_source_row"]].reset_index(drop=True)
    options = {
        "traffic_growth": traffic_growth,
        "stress_test": stress_test,
        "ipcw": ipcw,
        "allow_zero_shot_transfer": allow_zero_shot_transfer,
    }

    def fallback():
        if scenario_treatment is not None:
            raise ValueError("scenario_treatment 仅支持具备 C2 养护样本的一年期三引擎预测")
        selection, curves = v34.run_universal_forecast(
            source,
            metric=metric,
            origin=origin,
            horizon_years=horizon_years,
            decay_model=decay_model if engine not in ENGINES else None,
            seed_snapshot=seed_snapshot,
            by_identity=by_identity,
            progress=progress,
            **options,
        )
        if seed_snapshot:
            selection["feature_tier"] = "frozen"
        return selection, curves

    directory = cache_dir if seed_snapshot else project_dir
    binding = {
        "project_dir": directory,
        "project_id": project_id,
        "data_version": data_version,
        "origin": origin,
        "scenario_treatment": scenario_treatment,
    }
    caching = shared and directory is not None and data_version is not None
    scope = "seed" if seed_snapshot else v34._scope_digest(source, origin)
    settings = {
        "seeds": list(CFG["seeds"] if seeds is None else seeds),
        "epochs": CFG["epochs"] if epochs is None else epochs,
    }
    cached = load_cached_forecast(**binding) if caching else None
    if cached and (cached.metadata.get("scope") != scope or cached.metadata.get("settings") != settings):
        cached = None
    if not annual:
        if (
            cached
            and seed_snapshot
            and engine in ENGINES
            and scenario_treatment is None
            and metric != "PQI"
            and not (stress_test or ipcw)
            and traffic_growth in ("baseline", "low")
            and not cached.long_term.empty
        ):
            # PQI and load scenarios retain the frozen reader's special reconciliation and bounds.
            _, digest = v34.v33._snapshot(v34.v33.MULTI_FILE, origin)
            if cached.metadata["long_info"]["snapshot"] != digest:
                raise ValueError("Frozen forecast cache mismatch")
            selection = v34.select_universal_model(
                horizon_years, maturity=v34.assess_project_maturity(seed_snapshot=True), **options
            )
            selection.update(
                feature_tier="frozen",
                forecast_snapshot_sha256=digest,
                cache_hit=True,
                model_cache_sha256=cached.model_cache_sha256,
            )
            curves = v34._format_curves(
                cached.long_term, metric, horizon_years, annual=False, by_identity=False, stratified=False
            )
            report(100, 100)
            return selection, curves
        if cached and not seed_snapshot and engine in ENGINES and scenario_treatment is None:
            result = v34._regional_result(
                pd.DataFrame(),
                cached.long_term,
                cached.metadata["long_info"],
                metric=metric,
                horizon_years=horizon_years,
                options=options,
                by_identity=by_identity,
                hit=True,
                decay_model=None,
            )
            result[0]["model_cache_sha256"] = cached.model_cache_sha256
            report(100, 100)
            return result
        return fallback()
    if cached:
        report(100, 100)
        return _annual(
            {k: getattr(cached, k) for k in ENGINES},
            cached.metadata,
            metric,
            engine,
            by_identity,
            True,
            cached.model_cache_sha256,
        )
    if seed_snapshot:
        panel = ds.build_duckdb_asphalt_panel(db_path, origin, h1_path=h1_path, **exclusions)
    else:
        if "pci_standard_t" not in source or not any(
            k + "_t" in source for k in ("rqi", "rdi", "sri", "pbi", "pqi")
        ):
            return fallback()
        panel = _regional(source, origin, db_path, h1_path, exclusions)
    train = training_pool(panel, origin)
    if train is None:
        return fallback()
    current = panel[panel.evaluation_year.eq(origin) & panel.pci_standard.notna()].copy()
    if current.empty:
        return fallback()
    from .baselines_b3_b4 import fit_baseline
    from .neural_hybrid import fit_hybrid

    report(10, 100)
    current.attrs.clear()
    panel.attrs.pop("events", None)
    hybrid = fit_hybrid(train, current, panel, scenario_treatment=scenario_treatment, **settings)
    frames = {"hybrid_f0": hybrid}
    for i, label in enumerate(("b3_linear", "b4_lgbm")):
        report(60 + i * 10, 100)
        frames[label] = fit_baseline(train, current, engine=label, scenario_treatment=scenario_treatment)
    report(85, 100)
    long, long_info = _long_term(source, origin, seed_snapshot)
    tier = "L0_seed_frozen" if seed_snapshot else long_info["maturity"]["data_maturity_tier"]
    summary = {
        "training_pairs": len(train),
        "training_years": int(panel.evaluation_year.nunique()),
        "data_maturity_tier": tier,
        "scenario_treatment": scenario_treatment,
        "maint_head_available": hybrid.attrs["maint_head_available"],
        "distress_detail_available": panel.attrs["distress_detail_available"],
    }
    info = {
        "scope": scope,
        "origin": origin,
        "settings": settings,
        "summary": summary,
        "long_info": long_info,
        "features": {k: v.attrs.get("feature_set", "F0") for k, v in frames.items()},
        "counts": {k: v.attrs.get("active_feature_count", 45) for k, v in frames.items()},
    }
    report(95, 100)
    digest = None
    if caching:
        saved = save_cached_forecast(**binding, **frames, long_term=long, metadata=info)
        digest = saved.model_cache_sha256
    report(100, 100)
    return _annual(frames, info, metric, engine, by_identity, False, digest)
