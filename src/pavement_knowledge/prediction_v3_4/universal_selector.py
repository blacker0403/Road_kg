"""Regional natural deterioration dispatcher. Frozen releases retain their own estimands."""
from dataclasses import asdict, dataclass
from hashlib import sha256

import numpy as np
import pandas as pd

from ..prediction_v3_3 import model_selector as v33
from . import CFG, META
from .adaptive_long_term import (EXPONENTIAL, MARKOV, PERSISTENCE, STRATIFIED,
                                 compute_year1_coupling_gap, fit_and_predict_long_term)
from .adaptive_short_term import (FULL, LITE, TRANSFER, NoTransferHistory, eligible_short_term,
                                  fit_and_predict_short_term, zero_shot_transfer_predict)
from .dynamic_features import FeatureProfile, build_causal_regional_panel
from .model_cache import load_cached_forecast, save_cached_forecast

METRICS = {**v33.METRICS, "PBI": "pbi"}
UNIVERSAL_ROUTES = {
    **v33.ROUTES,
    **{key: dict(selected_model=key, selection_rationale=reason, normative_basis=v33.STANDARD)
       for key, reason in (
           (FULL, "本地多年配对，协变量驱动的 IPCW 纠偏自然衰减，跨年校准、Copula 联合风险、非对称 CQR 与历史回升诊断。"),
           (LITE, "本地单周期配对，协变量驱动的 IPCW 纠偏自然衰减，空间分块校准、Copula 联合风险、非对称 CQR 与历史回升诊断。"),
           (TRANSFER, "仅有一年观测，经显式启用后借用跨路网先验，扩大区间供初筛。"))}
}
UNIVERSAL_ROUTES[v33.AGE] = v33.ROUTES[v33.AGE] | dict(
    selection_rationale="按本项目相邻年配对标定修正 S 曲线，以实测路龄和评分锚定。")


@dataclass(frozen=True)
class MaturityAssessment:
    data_maturity_tier: str
    years_available: int
    transition_cycles: int
    training_pairs: int
    distinct_spatial_blocks: int
    age_coverage_ratio: float
    feature_tier: str
    active_feature_count: int
    recommended_short_term: str
    recommended_long_term: str
    cached_ready: bool


def _has_age(frame):
    if "service_age_years" not in frame:
        return np.zeros(len(frame), bool)
    age = frame.service_age_years.to_numpy(float, na_value=np.nan)
    return np.isfinite(age) & (age >= 0)


def assess_project_maturity(transitions=None, origin_rows=None, feature_profile: FeatureProfile | None = None,
                            *, origin=None, seed_snapshot=False, cached_ready=False, cfg=CFG) -> MaturityAssessment:
    """Accept either a prepared triple or a raw panel with an explicit origin."""
    if seed_snapshot:
        return MaturityAssessment("L0_seed_frozen", 0, 0, 0, 0, 0., "frozen", 0,
                                  v33.ANNUAL, v33.AGE, cached_ready)
    if origin_rows is None:
        transitions, origin_rows, feature_profile = build_causal_regional_panel(transitions, origin=origin, cfg=cfg)
    cycles, n = transitions.as_of_year.nunique(), len(transitions)
    observed = set(transitions.as_of_year) | set(transitions.after_eval_year) | set(origin_rows.as_of_year)
    years = int(origin_rows.attrs.get("years_available", len(observed)))
    blocks = transitions.spatial_block_id.nunique() if n else origin_rows.spatial_block_id.nunique()
    age = _has_age(origin_rows)
    ratio = float(age.mean()) if len(age) else 0.
    natural = MARKOV if n else PERSISTENCE
    if n and age.any() and _has_age(transitions).any():
        natural = v33.AGE if age.all() else STRATIFIED
    annual = eligible_short_term(transitions, cfg=cfg) or natural
    if years >= cfg["min_years_full_three_state"]:
        tier = "L3_multi_year_adaptive"
    elif years >= cfg["min_years_lite_three_state"]:
        tier = "L2_two_year_local"
    else:
        tier = "L1_cold_start"
    return MaturityAssessment(tier, years, cycles, n, blocks, ratio, feature_profile.feature_tier,
                              len(feature_profile.feature_columns), annual, natural, cached_ready)


def select_universal_model(horizon_years, *, maturity: MaturityAssessment, traffic_growth="baseline",
                           stress_test=False, ipcw=False, diagnostic=None, prefer_exponential=False,
                           allow_zero_shot_transfer=False) -> dict:
    if type(allow_zero_shot_transfer) is not bool:
        raise ValueError("Transfer requires an explicit boolean")
    frozen = maturity.data_maturity_tier == "L0_seed_frozen"
    # Reuse the original typed horizon, scenario and diagnostic boundaries.
    selection = v33.select_model(horizon_years, source="road_kg_default" if frozen else "project_parquet",
                                 traffic_growth=traffic_growth, stress_test=stress_test, ipcw=ipcw,
                                 diagnostic=diagnostic, prefer_exponential=prefer_exponential)
    if not frozen:
        name = maturity.recommended_short_term if horizon_years == 1 else maturity.recommended_long_term
        if (horizon_years == 1 and allow_zero_shot_transfer and maturity.years_available == 1
                and maturity.data_maturity_tier == "L1_cold_start"):
            name = TRANSFER
        elif name == TRANSFER:
            raise ValueError("Transfer requires an explicit one-year cold-start request")
        elif name == MARKOV and prefer_exponential:
            name = EXPONENTIAL
        selection = UNIVERSAL_ROUTES[name].copy()
        if name == PERSISTENCE:
            selection.update(data_status="insufficient_local_pairs", uncertainty="HIGH_UNSEEN_ROUTE_MODE")
        elif name == STRATIFIED:
            selection.update(data_status="stratified")
    return selection | META | dict(forecast_release_version=CFG["version"],
                                   data_maturity_tier=maturity.data_maturity_tier)


def _profile_points(frame, current, *, annual):
    """Use linearity of expectation for point scores. Preserve joint draws and calibrated intervals."""
    from ..prediction_v3_1 import SUBINDICES
    from ..prediction_v3_1.panel_adapter import WEIGHTS
    if frame.empty or not set(WEIGHTS) <= set(current):
        return frame
    suffix = "_mean_forecast" if annual else ""
    fields = [k + suffix for k in SUBINDICES]
    if not set(fields) <= set(frame):
        return frame
    weights = current.set_index("panel_row_id")[WEIGHTS].reindex(frame.panel_row_id).to_numpy(float)
    from .planning_v1 import partial_components
    values = partial_components(frame, current, frame[fields].to_numpy(float))
    valid = np.isclose(weights.sum(axis=1), 1, rtol=0, atol=1e-10)
    missing = np.where(np.isfinite(values), 0., weights).sum(axis=1)
    lower = (weights * np.nan_to_num(values)).sum(axis=1)
    complete = valid & (missing == 0) & frame.input_mode.ne("pci_fallback").to_numpy(bool)
    result = frame.copy()
    result["pqi_point"] = np.where(complete, np.clip(lower, 0, 100), np.nan)
    result["pqi_bound_lo"] = np.where(valid, lower, np.nan)
    result["pqi_bound_hi"] = np.where(valid, np.minimum(100., lower + 100*missing), np.nan)
    return result


def _format_curves(frame, metric, horizon, *, annual, by_identity, stratified):
    """Use the operational column names and omit unsupported indicator/unit pairs."""
    i, name = METRICS[metric], metric.lower()
    col = i + "_mean_forecast" if annual else i
    if metric == "PQI" and "pqi_point" in frame:
        col = "pqi_point"
    if col not in frame:
        return {}
    use = frame.horizon.le(horizon) & frame[col].notna()
    if metric != "PCI":
        use &= frame.input_mode.ne("pci_fallback")
    key = "identity" if by_identity else "segment_id"
    names = {"target_year": "year", col: name}
    if annual:
        names.update({i+"_conformal_lo": name+"_min", i+"_conformal_hi": name+"_max",
                      i+"_q50": name+"_q50", "joint_any_exceed_prob": "joint_any_exceed_prob"})
        if metric == "PCI":
            names["prob_lt_threshold"] = "prob_lt_threshold"
        if metric == "PQI" and by_identity:
            names["pqi_prob_le90_raw"] = "pqi_prob_le90_raw"
        if by_identity:
            # The workbench may filter the display after fitting the full project.
            # Align its reference point and propensity to those same forecastable rows.
            names.update({i + "_observed_habit_mean": "observed_habit_mean",
                          i + "_jump_propensity": "jump_propensity"})
    else:
        names.update({i+s: name+s for s in ("_min", "_max")})
        if stratified:
            names["model"] = "selected_model"
    subset = frame.loc[use, [key, *[k for k in names if k in frame]]].rename(columns=names)
    if subset.duplicated([key, "year"]).any():
        raise ValueError("Ambiguous segment ID, use by_identity=True")
    curves = {}
    for row in subset.sort_values("year", kind="stable").to_dict("records"):
        segment = row.pop(key)
        curves.setdefault(segment, []).append({k: v for k, v in row.items() if pd.notna(v)})
    return curves


def _frozen_curves(choice, metric, origin, horizon, growth):
    # PBI is in both releases but absent from the v3.3 public metric enumeration.
    # Validate the shared full-five cohort through the existing operational reader.
    curves = v33.operational_forecast(choice, metric="PQI" if metric == "PBI" else metric,
                                      origin=origin, horizon_years=horizon, traffic_growth=growth)
    if metric not in ("PBI", "PQI"):
        return curves
    annual = horizon == 1
    stream, digest = v33._snapshot(v33.ANNUAL_FILE if annual else v33.MULTI_FILE, origin)
    if digest != choice["forecast_snapshot_sha256"]:
        raise ValueError("Operational snapshot SHA-256 mismatch")
    model = choice["selected_model"]
    filters = [("as_of_year", "=", origin), ("model", "=", model), ("horizon", "<=", horizon)]
    columns = ["segment_id", "target_year", "horizon", "input_mode"]
    if metric == "PQI":
        # This release covers expressway asphalt only. Reconcile the reported mean
        # analytically on the immutable component forecasts, retaining the snapshot's
        # calibrated quantiles and joint risk (different statistical estimands).
        from ..decision_v4_1 import load_config
        weights = load_config()["pqi_weights"]["asphalt"]["expressway"]
        suffix = "_mean_forecast" if annual else ""
        fields = {METRICS[k.upper()] + suffix: value for k, value in weights.items()}
        if not annual:
            filters.append(("scenario", "=", growth if model == v33.MECHANISTIC else "baseline"))
        rows = pd.read_parquet(stream, columns=columns + list(fields), filters=filters)
        if rows.duplicated(["segment_id", "target_year"]).any():
            raise ValueError("Ambiguous frozen component support")
        if not rows.loc[rows.input_mode.eq("full_5"), list(fields)].apply(lambda col: col.between(0, 100)).all().all():
            raise ValueError("Invalid frozen component support")
        lower = rows[list(fields)].fillna(0).dot(pd.Series(fields))
        missing = rows[list(fields)].isna().astype(float).dot(pd.Series(fields))
        bounds = {}
        for sid, year, step, lo, mass in zip(rows.segment_id, rows.target_year, rows.horizon, lower, missing):
            if mass > 0:
                bounds.setdefault(sid, []).append(dict(year=int(year), lower=float(lo),
                                                       upper=min(100., float(lo+100*mass))))
            elif sid in curves:
                point = curves[sid][int(step)-1]
                if point["year"] != year:
                    raise ValueError("Mismatched frozen component year")
                point["pqi"] = min(100., float(lo))
        if bounds:
            choice["_partial_pqi"] = {k: sorted(v, key=lambda r: r["year"]) for k, v in bounds.items()}
        return curves
    if annual:
        columns += ["pbi_mean_forecast", "pbi_q50", "pbi_conformal_lo", "pbi_conformal_hi", "joint_any_exceed_prob"]
    else:
        filters.append(("scenario", "=", growth if model == v33.MECHANISTIC else "baseline"))
        columns += ["pbi", "pbi_min", "pbi_max"] if model == v33.MECHANISTIC else ["pbi"]
    rows = pd.read_parquet(stream, columns=columns, filters=filters)
    values = rows["pbi_mean_forecast" if annual else "pbi"]
    if not values.between(0, 100).eq(rows.input_mode.eq("full_5")).all():
        raise ValueError("Invalid PBI support")
    paths = _format_curves(rows, metric, horizon, annual=annual, by_identity=False, stratified=False)
    if paths.keys() != curves.keys() or any(len(p) != horizon for p in paths.values()):
        raise ValueError("Mismatched full-five cohort")
    return paths


def _regional_result(short, long, info, *, metric, horizon_years, options, by_identity, hit, decay_model):
    maturity = MaturityAssessment(**(info["maturity"] | dict(cached_ready=hit)))
    selection = select_universal_model(horizon_years, maturity=maturity, **options)
    annual = horizon_years == 1 and not short.empty
    name, metrics = (info["short"] if annual else info["long"])
    if selection["selected_model"] != name:
        selection.update(UNIVERSAL_ROUTES[name])
    if info.get("transfer_unavailable"):
        selection["transfer_unavailable"] = info["transfer_unavailable"]
    if decay_model:
        expected = {"modified_s": v33.AGE, "markov": MARKOV, "exponential": EXPONENTIAL}[decay_model]
        if name != expected:
            if decay_model != "modified_s":
                raise ValueError("Requested decay model is incompatible with this project")
            selection["requested_decay_model"] = decay_model
    selection.update(asdict(maturity), **metrics, cache_hit=hit, feature_profile=info["feature_profile"],
                     availability="按检测年截断，资料实际可用时间未知时不假设当年已知",
                     unknown_available_year_rows=info["unknown_available_year_rows"])
    diagnostic = selection.pop("jump_diagnostics", {}).get(METRICS[metric])
    if diagnostic:
        selection["jump_diagnostics"] = diagnostic
        selection["monotonic_violations"] = diagnostic["monotonic_violations"]
    if annual:
        selection.update(joint_adjustment=v33.JOINT_ADJUSTMENT | dict(lower_bound="calibrated P(PCI < tau_crit)"),
                         model_coverage_counts={name: len(short)}, bundle_summary=info["bundle_summary"])
        if name in (FULL, LITE) and "ood_warning_level" in short:
            warnings = set(short.ood_warning_level.dropna())
            for level in ("HIGH_UNSEEN_ROUTE_MODE", "LOW_SUPPORT", "COVARIATE_SHIFT"):
                if level in warnings:
                    selection["ood_warning_level"] = level
                    break
    if not short.empty and info["short"][0] in (FULL, LITE):
        gap = compute_year1_coupling_gap(short, long, metric=metric)
        if gap is not None:
            selection["year1_coupling_gap"] = gap
    curves = _format_curves(short if annual else long, metric, horizon_years, annual=annual,
                            by_identity=by_identity, stratified=name == STRATIFIED)
    if metric == "PQI" and by_identity:
        frame = short if annual else long
        if "pqi_point" in frame and "identity" in frame:
            partial = frame[frame.horizon.le(horizon_years) & frame.pqi_point.isna() & frame.pqi_bound_lo.notna()]
            bounds = {}
            for key, year, lo, hi in partial[["identity", "target_year", "pqi_bound_lo", "pqi_bound_hi"]].itertuples(index=False, name=None):
                bounds.setdefault(tuple(key), []).append(dict(year=int(year), lower=float(lo), upper=float(hi)))
            if bounds:
                selection["_partial_pqi"] = bounds
    if not annual and diagnostic and not short.empty:
        # The dual cache also contains a strictly one-year habit reference. Keep
        # the long arm's own score-band weights and compare only the first knot.
        indicator = METRICS[metric]
        reference = info["short"][1].get("jump_diagnostics", {}).get(indicator)
        if reference and diagnostic.get("natural_decay_mean") is not None:
            habit = reference["observed_habit_mean"]
            selection["jump_diagnostics"] = diagnostic | dict(
                observed_habit_mean=habit, habit_natural_gap=diagnostic["natural_decay_mean"] - habit,
                predicted_jump_propensity_mean=reference["predicted_jump_propensity_mean"])
            if by_identity:
                columns = ["identity", indicator+"_observed_habit_mean", indicator+"_jump_propensity"]
                for identity, mean, propensity in short[columns].itertuples(index=False, name=None):
                    if identity in curves and pd.notna(mean):
                        curves[identity][0].update(observed_habit_mean=mean,
                                                   jump_propensity=propensity if pd.notna(propensity) else None)
    return selection, curves


def _scope_digest(source, origin):
    """A project version can be queried through different route, lane or metric filters."""
    rows = pd.DataFrame(source)
    fields = ("segment_id", "route_id", "route", "section", "direction", "direction_code", "lane", "lane_code",
              "start_m", "start_stake_m", "end_m", "end_stake_m", "score_version", "as_of_year", "year",
              "available_year", "quality_blocked", "conflict", "highway_grade", "metric", "input_mode",
              "pavement_type", "identity", "pci_standard_t", "rqi_t", "rdi_t", "sri_t", "pbi_t", "pqi_t")
    if rows.empty:
        return sha256(b"").hexdigest()
    year = rows["as_of_year" if "as_of_year" in rows else "year"]
    keys = rows.loc[pd.to_numeric(year).le(origin), [k for k in fields if k in rows]].copy()
    if "identity" in keys:
        keys["identity"] = keys.identity.map(str)
    digest = sha256(repr(sorted(rows.columns)).encode())
    digest.update(pd.util.hash_pandas_object(keys, index=False).to_numpy().tobytes())
    return digest.hexdigest()


def run_universal_forecast(source_panel, *, metric, origin, horizon_years, seed_snapshot=False,
                           project_dir=None, project_id=None, data_version=None, traffic_growth="baseline",
                           stress_test=False, ipcw=False, prefer_exponential=False, allow_zero_shot_transfer=False,
                           decay_model=None, progress=None, by_identity=False) -> tuple[dict, dict]:
    """Read a verified frozen release, or forecast strictly within the supplied project version."""
    if (metric not in METRICS or type(origin) is not int or type(horizon_years) is not int
            or not 1 <= horizon_years <= 5 or traffic_growth not in v33.GROWTH
            or any(type(flag) is not bool for flag in (seed_snapshot, stress_test, ipcw, prefer_exponential,
                                                       allow_zero_shot_transfer, by_identity))
            or decay_model not in (None, "markov", "exponential", "modified_s")):
        raise ValueError("Invalid forecast request")
    options = dict(traffic_growth=traffic_growth, stress_test=stress_test, ipcw=ipcw,
                   prefer_exponential=prefer_exponential or decay_model == "exponential",
                   allow_zero_shot_transfer=allow_zero_shot_transfer)
    report = progress if progress is not None else lambda done, total: None
    report(0, 100)
    if seed_snapshot:
        if decay_model:
            raise ValueError("Regional decay overrides cannot consume a frozen snapshot")
        choice = select_universal_model(horizon_years, maturity=assess_project_maturity(seed_snapshot=True), **options)
        curves = _frozen_curves(choice, metric, origin, horizon_years, traffic_growth)
        choice["forecast_release_version"] = CFG["version"]
        if choice["selected_model"] == v33.MECHANISTIC:
            choice["traffic_growth"] = traffic_growth
        report(100, 100)
        return choice, curves

    caching = project_dir is not None and data_version is not None and decay_model is None and not prefer_exponential
    binding = dict(project_dir=project_dir, project_id=project_id, data_version=data_version, origin=origin,
                   allow_zero_shot_transfer=allow_zero_shot_transfer)
    render = dict(metric=metric, horizon_years=horizon_years, options=options,
                  by_identity=by_identity, decay_model=decay_model)
    scope = _scope_digest(source_panel, origin) if caching else None
    if caching:
        cached = load_cached_forecast(**binding)
        if (cached is not None and cached.metadata.get("scope") == scope
                and not (horizon_years == 1 and cached.metadata.get("transfer_pending"))):
            result = _regional_result(cached.short_term, cached.long_term, cached.metadata, **render, hit=True)
            result[0]["model_cache_sha256"] = cached.model_cache_sha256
            report(100, 100)
            return result

    transitions, current, profile = build_causal_regional_panel(source_panel, origin=origin)
    maturity = assess_project_maturity(transitions, current, profile)
    selection = select_universal_model(horizon_years, maturity=maturity, **options)
    report(10, 100)
    short = None
    unavailable = None
    if not current.empty and decay_model is None and not current.attrs.get("standalone_indicator"):
        if selection["selected_model"] == TRANSFER:
            try:
                short = zero_shot_transfer_predict(current, origin=origin)
            except NoTransferHistory:
                unavailable = "no_pre_origin_transfer_pairs"
        elif maturity.recommended_short_term in (FULL, LITE) and (horizon_years == 1 or caching):
            short = fit_and_predict_short_term(transitions, current, profile, origin=origin,
                                               progress=lambda d, n: report(10 + 70*d//max(n, 1), 100))
    report(80, 100)
    long = fit_and_predict_long_term(transitions, current, origin=origin, horizon_years=5 if caching else horizon_years,
                                     prefer_exponential=options["prefer_exponential"])
    feature_info = asdict(profile) | dict(feature_columns=list(profile.feature_columns),
                                          active_families=list(profile.active_families))
    info = dict(maturity=asdict(maturity), feature_profile=feature_info, scope=scope,
                transfer_pending=allow_zero_shot_transfer and maturity.years_available == 1 and horizon_years > 1,
                transfer_unavailable=unavailable,
                unknown_available_year_rows=current.attrs.get("unknown_available_year_rows", 0),
                short=(short.selected_model, short.metrics) if short else None,
                bundle_summary=short.bundle_summary if short else {},
                long=(long.selected_model, long.metrics), fitted_parameters=long.fitted_parameters)
    annual = _profile_points(short.predictions, current, annual=True) if short else pd.DataFrame()
    long.forecasts = _profile_points(long.forecasts, current, annual=False)
    result = _regional_result(annual, long.forecasts, info, **render, hit=False)
    report(95, 100)
    if caching:
        saved = save_cached_forecast(**binding, short_term=annual, long_term=long.forecasts, metadata=info)
        result[0]["model_cache_sha256"] = saved.model_cache_sha256
    report(100, 100)
    return result
