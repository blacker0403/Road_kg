"""Dated prediction inputs and uncertainty diagnostics for the v1 planning comparison.

This module never writes to a project cache or the knowledge database. An earlier
observation with unknown availability remains a lagged *assumption* in the audit.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json

import numpy as np
import pandas as pd

from ..prediction_v3_1 import SUBINDICES
from .dynamic_features import _MAINTENANCE, _STRUCTURE, _THICKNESS, _TRAFFIC

VERSION = "gd_comparison_v1"
RISK_BINS = (0., .01, .05, .1, .2, .4, .6, .8, 1.)


def prepare_evidence(source, origin, *, availability="lagged"):
    """Choose one internally consistent traffic record per observation before enriching.

    Same-year data require an explicit release date, unless exercising the
    'same_year' sensitivity. 'confirmed' requires source availability even for lags.
    Maintenance records always need explicit availability and event chronology.
    """
    if availability not in {"lagged", "same_year", "confirmed"}:
        raise ValueError("未知的资料可用时间情景。")
    frame = pd.DataFrame(source)
    years = pd.to_numeric(frame["as_of_year" if "as_of_year" in frame else "year"])
    frame = frame.loc[years.le(origin)].copy().reset_index(drop=True)
    if "as_of_year" not in frame:
        frame["as_of_year"] = frame.year
    t = frame.as_of_year = pd.to_numeric(frame.as_of_year)
    empty = pd.Series(np.nan, index=frame.index)

    def number(name):
        return pd.to_numeric(frame.get(name, empty), errors="coerce")

    invalid_release = pd.Series(False, index=frame.index)

    def known(year, field, *, confirmed=False):
        # A non-empty conflicting date cannot inherit the missing-date exception.
        raw = frame.get(field, empty)
        release = number(field)
        invalid_release.loc[raw.notna() & ~(release.between(1900, 9999) & release.mod(1).eq(0)).fillna(False)] = True
        ok = year.between(1900, t) & year.mod(1).eq(0)
        explicit = release.between(year, t) & release.mod(1).eq(0)
        if confirmed or availability == "confirmed":
            return (ok & explicit).fillna(False)
        assumed = raw.isna() & (year.lt(t) if availability == "lagged" else year.le(t))
        return (ok & (explicit | assumed)).fillna(False)

    def mask(cols, valid):
        for key in frame.columns.intersection(cols):
            frame[key] = frame[key].where(valid)

    traffic = "natural_traffic_veh_per_day"
    primary, supplement = number(traffic), number("supplemental_"+traffic)
    first, second = number("traffic_year"), number("supplemental_traffic_year")
    release, supplemental_release = number("traffic_available_year"), number("supplemental_traffic_available_year")
    ok = known(first, "traffic_available_year") & primary.ge(0) & np.isfinite(primary)
    also = known(second, "supplemental_traffic_available_year") & supplement.ge(0) & np.isfinite(supplement)
    use = also & (~ok | second.gt(first))
    keep = ok & ~use
    diff = (primary - supplement).abs().gt(np.maximum(1., .05*supplement))
    if traffic in frame or "supplemental_"+traffic in frame or "traffic_year" in frame:
        mask([c for c in frame if c in _TRAFFIC or c.startswith(("traffic_", "vehicle_type_"))], keep)
        for key in (traffic, "heavy_vehicle_veh_per_day", "heavy_vehicle_ratio_pct", "traffic_source_granularity",
                    "traffic_toll_section", "traffic_source_locator"):
            extra = "supplemental_"+key
            if extra in frame:
                frame[key] = frame[extra].where(use, frame.get(key, empty))
        frame["traffic_year"] = second.where(use, first.where(keep))
        frame["traffic_available_year"] = supplemental_release.where(use, release.where(keep))
    extra_prefixes = ("supplemental_traffic_", "supplemental_natural_", "supplemental_heavy_", "supplemental_vehicle_")
    frame = frame.drop(columns=[k for k in frame if k.startswith(extra_prefixes)])
    dated = known(number("structure_effective_year"), "structure_available_year")
    conflict = frame.get("structure_thickness_conflict", empty).eq(True).fillna(False)
    conflict |= frame.get("has_thickness_conflict", empty).eq(True).fillna(False)
    mask([c for c in frame if c in _STRUCTURE or c.startswith(("structure_", "supplemental_structure_"))
          or c in {"section_structure_category", "original_asphalt_thickness_mm", "supplemental_pavement_type"}], dated)
    mask(_THICKNESS, ~conflict)
    reported, alternate = number("maintenance_reported_year"), number("maintenance_year")
    event = reported.where(frame.get("maintenance_reported_year", empty).notna(), alternate)
    consistent = frame.get("maintenance_year", empty).isna() | alternate.eq(event)
    seen = known(event, "maintenance_available_year", confirmed=True) & consistent.fillna(False)
    seen &= event.lt(t) | frame.get("maintenance_before_inspection", empty).eq(True)
    mask([c for c in frame if c in _MAINTENANCE or c.startswith(("maintenance_", "maint_"))], seen)
    if "last_major_rehab_year" in frame:
        rehab = number("last_major_rehab_year")
        before = rehab.lt(t) | frame.get("rehab_before_inspection", empty).eq(True)
        mask(["last_major_rehab_year"], before & known(rehab, "rehab_available_year", confirmed=True))
    report = dict(version=VERSION, as_of_year=int(origin), availability=availability, rows=len(frame),
                  traffic_primary=int(keep.sum()), traffic_supplemental=int(use.sum()),
                  traffic_unavailable=int((~(keep | use)).sum()),
                  traffic_disagreements=int((ok & also & diff).sum()),
                  lag_release_unknown=int(((use & supplemental_release.isna()) | (keep & release.isna())).sum()),
                  undated_structure=int((~dated).sum()), thickness_conflicts=int(conflict.sum()),
                  confirmed_maintenance_rows=int(seen.sum()))
    if invalid_release.any():
        report["invalid_release_rows"] = int(invalid_release.sum())
    return frame, report


def partial_components(frame, current, values):
    """Use an observed component with the planning loss scenario only in identification bounds."""
    if "horizon" not in frame:
        return values
    partial = frame.input_mode.eq("pci_fallback").to_numpy(bool)
    if not partial.any():
        return values
    from ..decision_v4_1 import load_config
    annual_losses = load_config()["annual_non_pci_loss"]
    observed = current.set_index("panel_row_id").reindex(frame.panel_row_id)
    horizon = frame.horizon.to_numpy(float)
    result = values.copy()
    for j, name in enumerate(SUBINDICES):
        if name == "pci_standard":
            continue
        col = name + "_t"
        if col not in observed:
            continue
        base = observed[col].to_numpy(float, na_value=np.nan)
        if name == "sri" and "pwi_t" in observed:
            base = np.where(np.isfinite(base), base, observed.pwi_t.to_numpy(float, na_value=np.nan))
        use = partial & ~np.isfinite(result[:, j]) & (base >= 0) & (base <= 100)
        result[use, j] = np.maximum(0., base[use] - horizon[use]*annual_losses.get(name, 0.))
    return result


@dataclass
class PlanningForecast:
    short: pd.DataFrame
    long: pd.DataFrame
    current: pd.DataFrame
    audit: dict


def fit_pair(source, origin, *, horizon=5, exclude_route=None, availability="lagged", score_training=False,
             validation_split=None):
    """Fit both arms without loading any cached model, including in route-held folds."""
    from .dynamic_features import build_causal_regional_panel
    from .adaptive_short_term import fit_and_predict_short_term
    from .adaptive_long_term import fit_and_predict_long_term
    from .universal_selector import _profile_points
    data, audit = prepare_evidence(source, origin, availability=availability)
    if validation_split is not None:
        if exclude_route is not None or score_training:
            raise ValueError("空间留出需单独验证。")
        train, query, audit["spatial_partition"] = validation_split(data)
        if (not train.index.intersection(query.index).empty or
                not set(zip(train.route_id, train.segment_id)).isdisjoint(zip(query.route_id, query.segment_id))):
            raise ValueError("空间留出与训练单元重叠。")
    else:
        train = data if exclude_route is None else data.loc[data.route_id.ne(exclude_route)]
    pairs, current, profile = build_causal_regional_panel(train, origin=origin)
    if validation_split is not None:
        _, current, _ = build_causal_regional_panel(query, origin=origin)
    elif exclude_route is not None:
        # A scoring-only pass on training routes provides earlier out-of-time
        # calibration labels without fitting any head on the held route.
        query = data if score_training else data.loc[data.route_id.eq(exclude_route)]
        _, current, _ = build_causal_regional_panel(query, origin=origin)
        if exclude_route in set(pairs.route_id):
            raise ValueError("留出路线进入训练集。")
    if current.empty or (not pairs.empty and pairs.after_eval_year.gt(origin).any()):
        raise ValueError("当前起报点没有可用单元，或标签越过了起报点。")
    natural = fit_and_predict_long_term(pairs, current, origin=origin, horizon_years=horizon)
    annual = fit_and_predict_short_term(pairs, current, profile, origin=origin)
    long = _profile_points(natural.forecasts, current, annual=False)
    short = _profile_points(annual.predictions, current, annual=True) if annual else pd.DataFrame()
    audit.update(training_pairs=len(pairs), prediction_units=len(current),
                 training_routes=sorted(map(str, pairs.route_id.unique())), holdout=exclude_route,
                 trained_through=int(pairs.after_eval_year.max()) if len(pairs) else None,
                 long_model=natural.selected_model, short_model=annual.selected_model if annual else None,
                 features=len(profile.feature_columns), calibration=annual.metrics.get("calibration_mode") if annual else None,
                 feature_sha256=sha256(json.dumps(profile.feature_columns).encode()).hexdigest(),
                 knowledge_kind="model_prediction")
    return PlanningForecast(short, long, current, audit)


def couple(long_path, annual, *, weight=0., loss_adjustments=None):
    """Connect a compatible natural first knot to successive nonnegative losses."""
    long = np.asarray(long_path, dtype=float)
    first = np.asarray(annual, dtype=float)
    if (not 0 <= weight <= 1 or long.ndim != 2 or not long.shape[1] or first.shape != (len(long),)
            or np.isinf(long).any() or np.isinf(first).any()):
        raise ValueError("首年权重或路径维度无效。")
    delta = np.zeros(long.shape[1]-1) if loss_adjustments is None else np.asarray(loss_adjustments, dtype=float)
    if delta.shape != (long.shape[1]-1,) or not np.isfinite(delta).all():
        raise ValueError("增量校正需覆盖各相邻年份。")
    anchor = np.where(np.isfinite(first), (1.-weight)*long[:,0]+weight*first, long[:,0])
    loss = np.maximum(0., -np.diff(long, axis=1) + delta)
    return np.clip(np.column_stack([anchor, anchor[:,None]-loss.cumsum(axis=1)]), 0., 100.)


def calibrate(rows, origin, *, exclude_route=None):
    """Fit a convex projection and a monotone reliability curve on earlier out-of-fold labels.

    The reliability curve concerns the NEXT OBSERVATION. It is not a probability
    that an untreated pavement would fail. Each spatial cluster has total mass one.
    """
    from sklearn.isotonic import IsotonicRegression
    keep = rows.target_year.le(origin)
    if exclude_route is not None:
        keep &= rows.route_id.ne(exclude_route)
    train = rows.loc[keep].dropna(subset=["observed", "raw", "annual", "long", "block", "length_m"])
    if (not train.raw.between(0.,1.).all() or not train.length_m.gt(0.).all()
            or not train[["observed","annual","long"]].apply(lambda col: col.between(0,100)).all().all()):
        raise ValueError("校准样本的概率、里程或评分无效。")
    stats = dict(observations=len(train), blocks=0, last_label=None, candidate_weight=0.,
                 knots=[0.,1.], probabilities=[0.,1.], reference="next_observation", calibrated=False)
    if train.empty:
        return stats
    groups = train.groupby(["route_id","block"])
    w = train.length_m / groups.length_m.transform("sum")
    d = train.annual - train.long
    denom = float((w*d*d).sum())
    alpha = np.clip(float((w*d*(train.observed-train.long)).sum()) / denom, 0., 1.) if denom else 0.
    stats.update(blocks=groups.ngroups, last_label=int(train.target_year.max()), candidate_weight=float(alpha))
    below = train.observed.le(90.).astype(float)
    if train.raw.nunique() >= 2 and below.nunique() >= 2 and groups.ngroups >= 2:
        iso = IsotonicRegression(y_min=0., y_max=1., out_of_bounds="clip").fit(train.raw, below, sample_weight=w)
        stats.update(knots=iso.X_thresholds_.tolist(), probabilities=iso.y_thresholds_.tolist(), calibrated=True)
    return stats


def calibrated_probability(probability, policy):
    raw = np.asarray(probability, dtype=float)
    if ((raw < 0) | (raw > 1)).any():
        raise ValueError("PQI 过线概率超出范围。")
    return np.interp(raw, policy["knots"], policy["probabilities"])


def measure(rows, predicted, *, probability=None):
    """Lane-metre evaluation against the next inspection, on exactly matched support."""
    p, y, w = (np.asarray(v, dtype=float) for v in (predicted, rows.observed, rows.length_m))
    if not len(y) or p.shape != y.shape or not np.isfinite(p+y+w).all() or not (w > 0).all():
        raise ValueError("评价必须使用公共的可评车道里程。")

    def metres(mask):
        return float(w[mask].sum())

    def avg(x, mask=None):
        if mask is None:
            return float(np.average(x,weights=w))
        return float(np.average(x[mask],weights=w[mask])) if mask.any() else None

    good, actual = p > 90, y > 90
    band = np.abs(rows.base.to_numpy(float) - 90.) <= 2.
    tp, fn, fp = metres(~good & ~actual), metres(good & ~actual), metres(~good & actual)
    result = dict(n=len(y), length_m=float(w.sum()), observed_good_m=metres(actual), predicted_good_m=metres(good),
                  false_good_m=fn, false_low_m=fp, cross_m=fn+fp, bias=float(avg(p-y)), mae=avg(np.abs(p-y)),
                  rate_error_pp=100*(fn-fp)/float(w.sum()), low_recall=tp/(tp+fn) if tp+fn else None,
                  low_precision=tp/(tp+fp) if tp+fp else None, band_m=metres(band), band_cross_m=metres(band & (actual!=good)),
                  band_mae=avg(np.abs(p-y),band), blocks=int(rows.groupby(["route_id","block"]).ngroups))
    if probability is not None:
        raw = np.asarray(probability, dtype=float)
        if not np.isfinite(raw).all() or not ((raw>=0.) & (raw<=1.)).all():
            raise ValueError("过线概率缺失或超界。")
        result["brier"] = avg((raw-(~actual).astype(float))**2)
        result["reliability"] = []
        for a,b in zip(RISK_BINS,RISK_BINS[1:]):
            mask = (raw >= a) & ((raw <= b) if b == 1. else (raw < b))
            if mask.any():
                result["reliability"].append(dict(lower=a, upper=b, length_m=metres(mask),
                                                  risk=avg(raw,mask), observed=avg(~actual,mask)))
        if "lo" in rows and "hi" in rows:
            lo, hi = rows.lo.to_numpy(float), rows.hi.to_numpy(float)
            valid = np.isfinite(lo+hi) & (hi >= lo)
            result.update(interval_coverage=avg((lo <= y) & (hi >= y),valid),
                          interval_width=avg(hi-lo,valid), interval_m=metres(valid))
    return result


def deployment_gate(trials, *, exposure_known):
    """A conservative, predeclared research gate. Never change a live project here."""
    failed = set()
    if not exposure_known:
        failed.add("unverified_interventions")
    if not {"temporal","route_holdout"} <= {t["scope"] for t in trials}:
        failed.add("insufficient_independent_folds")
    if len({t["arm"] for t in trials}) != 1:
        failed.add("missing_or_mixed_candidate")
    for t in trials:
        for k in ("mae","false_good_m","false_low_m","band_cross_m"):
            if t["candidate"][k] > t["long"][k] + 1e-10:
                failed.add(k)
        if t["candidate"]["length_m"] != t["long"]["length_m"]:
            failed.add("support_changed")
        regret = t.get("funding_regret_yuan")
        if regret is None or not np.isfinite(regret) or regret > 0.:
            failed.add("funding_risk")
    return dict(strategy="long" if failed else trials[0]["arm"], reasons=sorted(failed), comparisons=len(trials))


def shock_scenarios(blocks, scores, residuals, *, draws, seed, cutoff=90., target=88.):
    """Sample an entire historical error field per draw. Never toss independent unit coins.

    Use the observed route-year and kilometre-block residual where available, and
    the same year's route or network mean elsewhere. Reuse the field across
    horizons as a persistent shock sensitivity, without claiming calibrated coverage.
    """
    from ..decision_v4_1.assessment_v1 import Assessment
    values = np.asarray(scores, dtype=float)
    weights = blocks.length_m.to_numpy(float)
    if (values.ndim != 2 or len(values)!=len(weights) or not np.isfinite(values).all()
            or not (weights > 0.).all() or residuals.empty or draws < 1):
        raise ValueError("共同冲击需要完整的基准路径、历史残差和正里程。")
    rule = Assessment.compile("gt_gt", cutoff, target)
    # Express thresholds in measured millimetres, never a perturbed percentage.
    ticks = np.rint(weights*1000).astype(np.int64)
    need = round(rule.minimum(ticks.sum()/1000.,1000)*1000)
    grouped = residuals.assign(amount=residuals.residual*residuals.length_m)
    observed = {}
    keys = pd.MultiIndex.from_frame(blocks[["route_id","block"]])
    for year, rows in grouped.groupby("origin"):
        def pooled(names):
            q = rows.groupby(names)[["amount","length_m"]].sum()
            return q.amount / q.length_m
        default = float(np.average(rows.residual, weights=rows.length_m))
        route = blocks.route_id.map(pooled("route_id")).fillna(default).to_numpy(float)
        local = pooled(["route_id","block"]).reindex(keys).to_numpy(float)
        field = np.where(np.isfinite(local),local,route)
        observed[int(year)] = ticks @ (np.clip(values + field[:,None],0.,100.) > cutoff)
    years = sorted(observed)
    chosen = np.random.default_rng(seed).choice(years, size=draws)
    good = np.stack([observed[i] for i in chosen])
    passed = good >= need
    summary = []
    for t in range(values.shape[1]):
        q = np.percentile(good[:,t]*100./ticks.sum(), [10,50,90])
        summary.append(dict(horizon=t+1,p10=float(q[0]),p50=float(q[1]),p90=float(q[2]),
                            pass_frequency=float(passed[:,t].mean()),worst_shortfall_m=max(0,need-int(good[:,t].min()))/1000.))
    return dict(seed=seed, draws=draws, error_fields=years, assumption="persistent_observed_block_errors",
                years=summary, joint_pass_frequency=float(passed.all(axis=1).mean()), scenario_only=True)


def review_pair(adapter, panel, request):
    """One private in-memory generation per adapter, never the legacy frozen project cache."""
    from . import CONFIG_SHA256
    from ..decision_v4_1 import CONFIG_PATH
    from ..prediction_v3_1.panel_adapter import feature_columns
    origin = request.as_of_year
    source = panel.loc[panel.as_of_year.le(origin), feature_columns(panel)].copy()
    digest = sha256(json.dumps([VERSION, CONFIG_SHA256, sha256(CONFIG_PATH.read_bytes()).hexdigest(),
                                origin, adapter.project_id, adapter.data_version, adapter.parameter_version,
                                adapter.exclude_route_id, adapter.exclude_spatial_block_id,
                                list(source.columns)], sort_keys=True, default=str).encode())
    # Structured provenance columns may contain lists. Never include labels or future observations.
    for key in source:
        col = source[key]
        try:
            values = pd.util.hash_pandas_object(col,index=False)
        except TypeError:
            values = pd.util.hash_pandas_object(col.map(str),index=False)
        digest.update(values.to_numpy().tobytes())
    binding = digest.hexdigest()
    memo = getattr(adapter,"_assessment_cache",None)
    if memo is None or memo[0] != binding:
        result = fit_pair(source, origin)
        compare = {}
        if not result.short.empty:
            keep = result.short.pqi_point.notna()
            fields = ["segment_id","pqi_point","pqi_prob_le90_raw"]
            for sid, score, risk in result.short.loc[keep,fields].itertuples(index=False, name=None):
                if sid in compare:
                    raise ValueError("短期模型有重复单元，无法绑定路段。")
                compare[sid] = (float(score), float(risk) if np.isfinite(risk) else None)
        audit = dict(result.audit, strategy="long", first_year_weight=0., input_digest=binding,
                     decision="independent_review_only", risk_target="PQI<=90", risk_calibrated=False,
                     known_partial_scenario="annual_non_pci_loss")
        memo = adapter._assessment_cache = (binding, result.long, compare, audit)
    _, long, request.forecast_comparison, request.forecast_evidence = memo
    return long, request.forecast_evidence["long_model"]

