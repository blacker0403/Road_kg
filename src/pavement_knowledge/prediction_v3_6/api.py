"""生产入口。自然轨迹、现场复检区间与条件养护情景分别交接。"""

from __future__ import annotations

import json
from dataclasses import asdict, replace

import numpy as np
import pandas as pd

from . import CFG, META
from ._shared import BLOCK, CORE, IDS, KEY, W
from .cache import CODE_SHA256, ForecastCache, cache_key
from .constrained_models import fit_conditional_head, fit_hard_tabular
from .contract import BANDS, MEDIANS, ForecastAudit, ForecastRequest, ForecastResult
from .dual_calibration import (
    anchored_residuals,
    apply_dual_cqr,
    collect_donor_loro_cross_year_residuals,
    collect_prequential_residuals,
    dual_shifts,
    point,
)
from .guarded_decay import build_two_stage_path, strict_tail
from .profile import DataConditionProfile, Vintage, build_profile, build_vintage
from .router import RoutingDecision, select_route


def _prepare(req: ForecastRequest) -> Vintage:
    if req.mode != "production_strict":
        raise ValueError("sealed_parity is reserved for the isolated replay runner")
    v = build_vintage(req.panel, req.origin, req.donors)
    if v.origin_roster.empty:
        raise ValueError("no units at forecast origin")
    if req.exclusions:
        # Exclude upstream of event voting, conditional support, and all calibration folds.
        def filter_blocks(p):
            return p.loc[~p[BLOCK].isin(req.exclusions)]

        eligible = build_vintage(
            filter_blocks(v.panel), req.origin, filter_blocks(v.donors)
        )
        v = replace(
            eligible,
            origin_roster=v.origin_roster,
            excluded_donor_rows=v.excluded_donor_rows,
        )
    return v


def inspect_project(
    request: ForecastRequest,
) -> tuple[DataConditionProfile, RoutingDecision]:
    """Compute the profile and routing decision without fitting a model."""
    profile = build_profile(_prepare(request), request.horizon)
    return profile, select_route(profile)


def _prior_forecasts(panel, engine, feature, seed, origin):
    years = sorted(panel.evaluation_year.unique())
    for year in years[1:]:
        t = int(year)
        if t >= origin or t + 1 not in years:
            continue
        prior = build_vintage(panel, t)
        g = prior.pairs
        eligible = g[g.natural_weight.gt(0)]
        if (
            len(eligible) < CFG["routing"]["min_pairs"]
            or eligible[BLOCK].nunique() < CFG["routing"]["min_blocks"]
        ):
            continue
        raw, _, _ = fit_hard_tabular(
            g,
            prior.origin_roster,
            engine,
            feature,
            observed_pairs=g,
            seed=seed,
            current_only=True,
        )
        yield t, raw


def _fit(v, route, req, cache=None, key=None):
    panel, pairs = (v.donors, v.donor_pairs) if route.use_donors else (v.panel, v.pairs)
    engine = route.annual_model if route.annual_model.startswith("Ensemble") else "B4"
    mode = route.calibration_mode
    args = (engine, route.feature)
    stored = cache.read("L2", key) if cache else None
    if stored:
        info = json.loads(stored["info"].iloc[0, 0])
        return stored["annual"], info

    first = cache.read("L1", key) if cache else None
    if first:
        raw, nat, obs = (first[k] for k in ("raw", "nat", "obs"))
    else:
        raw, nat, obs = fit_hard_tabular(
            pairs, v.origin_roster, *args, observed_pairs=pairs, seed=req.seed
        )
        if cache and not cache.read_only:
            cache.write("L1", key, {"raw": raw, "nat": nat, "obs": obs})

    flags = []
    years, errors = [], []
    if mode == "donor_loro_cross_year":
        *errors, years = collect_donor_loro_cross_year_residuals(
            panel,
            req.origin,
            *args,
            held_routes=v.origin_roster.route_id.unique(),
            seed=req.seed,
        )
    elif mode == "prequential_cross_year":
        prior = _prior_forecasts(panel, *args, req.seed, req.origin)
        *errors, years = collect_prequential_residuals(prior, panel, req.origin)
    if mode == "spatial_single_cycle" or not years or not len(errors[0]):
        if mode != "spatial_single_cycle":
            flags.append("cross_year_unavailable_spatial_fallback")
            mode = "spatial_single_cycle"
        errors = (
            *anchored_residuals(nat, nat.pqi_end),
            *anchored_residuals(obs, obs.pqi_end),
        )
        years = sorted({int(y) for f in (nat, obs) for y in f.end_year.unique()})
    nat_shift, obs_shift, fallback = dual_shifts(*errors)
    if fallback:
        flags.append("obs_fallback_to_nat")
    annual = apply_dual_cqr(raw, nat_shift, obs_shift)
    if not nat_shift[2]:
        flags.append("no_natural_residuals")
        annual[["pqi_q10_nat", "pqi_q90_nat"]] = np.nan
        if fallback:
            annual[["pqi_q10_obs", "pqi_q90_obs", "pqi_q10", "pqi_q90"]] = np.nan
    info = {
        "years": years,
        "mode": mode,
        "flags": flags,
        "nat": nat_shift[2],
        "obs": obs_shift[2],
        "shifts": [list(nat_shift[:2]), list(obs_shift[:2])],
    }
    if cache and not cache.read_only:
        cache.write(
            "L2",
            key,
            {"annual": annual, "info": pd.DataFrame({"json": [json.dumps(info)]})},
        )
    return annual, info


def _persistence_bands(pred, pairs, info, seed):
    """Baseline CQR uses its own zero-width raw forecast and historical errors."""
    mask = pairs.end_year.isin(info["years"])
    if info["mode"] == "spatial_single_cycle":
        from .constrained_models import split

        _, held = split(pairs.loc[pairs.natural_weight.gt(0)], seed)
        mask &= pairs[BLOCK].isin(held[BLOCK])
    diff = pairs.pqi - pairs.pqi_end
    a = diff[mask & pairs.natural_weight.gt(0)].to_numpy(float)
    b = diff[mask].to_numpy(float)
    nat, obs, _ = dual_shifts(a, -a, b, -b)
    if not nat[2]:
        return pred
    return apply_dual_cqr(
        pred.assign(pqi_q10_raw=pred.pqi_q50, pqi_q90_raw=pred.pqi_q50), nat, obs
    )


def _join(cur, pred, h, model, mode, flags):
    """Keep current units in source order, even without a complete vector of scores."""
    roster = cur[IDS + ["pavement_age", "pbi"]].copy()
    f = roster.merge(
        pred.drop(columns=[BLOCK, "segment_length_m"], errors="ignore"),
        on=KEY,
        how="left",
        validate="1:1",
    )
    f.attrs.clear()
    if "pbi_q50" not in f:
        f["pbi_q50"] = f.pbi
    component = f[MEDIANS[:4] + ["pbi_q50"]].to_numpy(float)
    lo = np.nansum(component * W, axis=1)
    f["pqi_bound_lo"] = lo.clip(0, 100)
    f["pqi_bound_hi"] = (lo + np.isnan(component) @ (100 * W)).clip(0, 100)
    f["pqi_reconciliation_gap"] = component @ W - f.pqi_q50
    for col in BANDS:
        if col not in f:
            f[col] = np.nan
    origin = int(cur.evaluation_year.iloc[0])
    return f.assign(
        origin=origin,
        target_year=origin + h,
        horizon=h,
        model=model,
        calibration_mode=mode,
        warning_flags="|".join(flags),
        probability_calibrated=False,
        **META,
    )


def _restore(payload):
    audit = json.loads(payload.pop("audit").iloc[0, 0])
    for k in ("cal_years", "warnings", "donor_routes"):
        audit[k] = tuple(audit[k])
    return ForecastResult(audit=ForecastAudit(**audit), **payload)


def run_unified_forecast(request: ForecastRequest) -> ForecastResult:
    """L1 stores held-out predictions, L2 the calibrated annual anchor, L3 the complete handover."""
    key = cache_key(request)
    cache = (
        ForecastCache(request.cache_dir, request.cache_read_only)
        if request.cache_dir
        else None
    )
    hit = cache.read("L3", key) if cache else None
    if hit:
        return _restore(hit)
    v = _prepare(request)
    route = select_route(build_profile(v, request.horizon))
    cur = v.origin_roster
    pairs = v.donor_pairs if route.use_donors else v.pairs
    if (pairs.natural_weight * pairs.maint_weight).ne(0).any():
        raise ValueError("overlapping treatment and natural support")
    tail, guard, guarded, markov = strict_tail(pairs, cur, request.horizon)
    flags = list(route.warnings)
    if any(d.get("hierarchy_rejected_rows", 0) for d in guard.values()):
        flags.append("eb_step_guard_triggered")
    if any(
        d.get("guarded_fallback_reason") == "excessive_step_loss"
        for d in guard.values()
    ):
        flags.append("excessive_step_loss")
    if any(
        d.get("guarded_fallback_reason") == "narrow_age_support" for d in guard.values()
    ):
        flags.append("narrow_age_guard_triggered")
    x = cur[CORE].to_numpy(float)
    persistence = point(cur, x, cur.pqi.to_numpy(float))
    local = point(cur, markov[:, :, 0])
    local["pqi_q50"] = np.fmin(local.pqi_q50, cur.pqi).where(local.pqi_q50.notna())
    local["pqi_mean"] = local.pqi_q50
    references = {
        "B1_persistence": persistence,
        "Local_Markov": local,
        "B2_modified_s_guarded": point(
            cur, guarded[:, :4, 0], guarded[:, :, 0] @ W
        ).assign(pbi_q50=guarded[:, 4, 0]),
    }
    if route.annual_model in references:
        raw = references[route.annual_model].copy()
        info = {
            "mode": route.calibration_mode,
            "nat": 0,
            "obs": 0,
            "years": [],
            "flags": [],
        }
        tail = (
            x[:, :, None] - markov
            if route.annual_model == "Local_Markov"
            else np.zeros_like(tail)
        )
    else:
        raw, info = _fit(v, route, request, cache, key)
    flags.extend(info["flags"])
    if "non_stationary_jump_warning" in flags and info["years"]:
        references["B1_persistence"] = _persistence_bands(
            persistence, pairs, info, request.seed
        )
    if "B4-H" in route.comparators:
        b4 = replace(route, annual_model="B4-H", feature="F0")
        references["B4-H"], _ = _fit(v, b4, request)
    conditional = pd.DataFrame()
    if request.treatment is not None:
        conditional = fit_conditional_head(v.pairs, cur, v.panel, request.treatment)
        if conditional.empty:
            flags.append("conditional_support_unavailable")
        else:
            conditional = conditional.assign(
                origin=request.origin,
                target_year=request.origin + 1,
                horizon=1,
                version=META["version"],
            )
    flags = tuple(dict.fromkeys(flags))
    knots = build_two_stage_path(raw, tail, cur)
    annual = _join(cur, knots[0], 1, route.annual_model, info["mode"], flags)
    if (
        annual[MEDIANS].to_numpy(float) > cur[CORE + ["pqi"]].to_numpy(float) + 1e-9
    ).any():
        raise ValueError("natural anchor increased")
    path_cols = [
        *IDS,
        *MEDIANS,
        "pbi_q50",
        "pqi_bound_lo",
        "pqi_bound_hi",
        "pqi_reconciliation_gap",
        "origin",
        "target_year",
        "horizon",
        "model",
        "calibration_mode",
        "warning_flags",
        "knowledge_kind",
        "version",
        "config_sha256",
    ]
    paths = pd.concat(
        [
            _join(cur, f, h, route.model, info["mode"], flags)[path_cols]
            for h, f in enumerate(knots, 1)
        ],
        ignore_index=True,
    )
    refs = [
        _join(
            cur,
            references[name],
            1,
            name,
            info["mode"] if "pqi_q10_obs" in references[name] else "point_only",
            flags,
        )
        for name in route.comparators
    ]
    comparators = pd.concat(refs, ignore_index=True) if refs else pd.DataFrame()
    nat = pairs.loc[pairs.natural_weight.gt(0)]
    audit = ForecastAudit(
        origin=request.origin,
        horizon=request.horizon,
        roster_n=len(cur),
        train_max_year=int(nat.end_year.max()) if len(nat) else None,
        cal_max_year=max(info["years"], default=None),
        cal_years=tuple(info["years"]),
        calibration_mode=info["mode"],
        natural_n=len(nat),
        maintenance_n=int(pairs.maint_weight.sum()),
        n_cal_nat=info["nat"],
        n_cal_obs=info["obs"],
        model=route.model,
        scenario=route.scenario,
        validation_status=route.validation_status,
        warnings=flags,
        donor_routes=tuple(sorted(v.donors.route_id.unique()))
        if route.use_donors
        else (),
        excluded_donor_rows=v.excluded_donor_rows,
        guard=guard,
        cache_key=key,
        code_sha256=CODE_SHA256,
        seed=request.seed,
        data_version=request.data_version,
        feature=route.feature,
    )
    annual["validation_status"] = audit.validation_status
    annual["cal_max_year"] = audit.cal_max_year
    annual["train_max_year"] = audit.train_max_year
    annual["obs_fallback_to_nat"] = "obs_fallback_to_nat" in flags
    result = ForecastResult(annual, paths, audit, conditional, comparators)
    if cache and not cache.read_only:
        payload = {
            "annual": annual,
            "paths": paths,
            "conditional": conditional,
            "comparators": comparators,
            "audit": pd.DataFrame(
                {"json": [json.dumps(asdict(audit), allow_nan=False)]}
            ),
        }
        cache.write("L3", key, payload)
    return result


def natural_paths_for_planning(
    source: ForecastRequest | ForecastResult,
) -> pd.DataFrame:
    """Only natural medians enter optimization. A cache miss never writes in planning mode."""
    if isinstance(source, ForecastRequest):
        source = run_unified_forecast(
            replace(source, cache_read_only=True, treatment=None)
        )
    return source.paths.copy()
