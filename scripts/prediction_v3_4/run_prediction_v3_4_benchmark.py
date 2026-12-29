"""Offline Plan 1 benchmark. Only the explicit cold-start audit uses a donor panel."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pandas as pd

from pavement_knowledge.core.forecast_primitives import winkler_score
from pavement_knowledge.prediction_v3_1 import PCI, SUBINDICES
from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import reliability
from pavement_knowledge.prediction_v3_1.panel_adapter import WEIGHTS
from pavement_knowledge.prediction_v3_3.annual_model_v3_3 import point_metrics
from pavement_knowledge.prediction_v3_3.appendix_c_benchmark import (
    LEGACY, anchored_curve, fit_age_curves, legacy,
)
from pavement_knowledge.prediction_v3_3.engineering_metrics import deterioration_capture
from pavement_knowledge.prediction_v3_3.model_selector import AGE, ANNUAL, _local_markov
from pavement_knowledge.prediction_v3_4 import CFG, CONFIG_SHA256, META, ROOT
from pavement_knowledge.prediction_v3_4.adaptive_long_term import (
    MARKOV, PERSISTENCE, STRATIFIED, compute_year1_coupling_gap,
)
from pavement_knowledge.prediction_v3_4.adaptive_short_term import (
    FULL, LITE, PORTABLE_PANEL, TRANSFER, _portable_bundle,
)
from pavement_knowledge.prediction_v3_4.dynamic_features import build_causal_regional_panel
from pavement_knowledge.prediction_v3_4.model_cache import cache_key, load_cached_forecast, save_cached_forecast
from pavement_knowledge.prediction_v3_4.universal_selector import (
    assess_project_maturity, run_universal_forecast, select_universal_model,
)

OUT = ROOT / "results/research/prediction_v3_4"
REFERENCE = OUT.with_name("prediction_v3_3")
SEED = 42
KEYS = ["route_id", "segment_id"]
TIERS = ("tier_1_base", "tier_2_engineering", "tier_3_rich_knowledge")
ENGINEERING = ["service_age_years", "traffic_year", "heavy_vehicle_veh_per_day",
               "surface_thickness_cm", "structure_category"]
RICH = ["distress_year", "has_alligator_crack", "prior_maint_count_lt_t",
        "years_since_prior_maint_lt_t", "environment_year", "annual_rainfall_mm"]
SHORT_CONTROLS = (AGE, "appendix_c_exponential_age", "appendix_c_piecewise_age",
                  "legacy_decay_modified_s", MARKOV, "persistence")
TIMES = ("fit_seconds", "cache_hit_seconds", "speedup")


def testbed(quick):
    """Generate all 160 trajectories first so quick is a nested, route-balanced subset."""
    rng = np.random.default_rng(SEED)
    n = 160
    route, j = np.divmod(np.arange(n), 40)
    age0 = rng.integers(1, 16, n)
    trucks = rng.uniform(1200, 6500, n) + 700*route
    thickness = rng.choice([12, 15, 18], n)
    last = np.where(rng.random(n) < .28, 2020-rng.integers(1, 5, n), 0)
    last = np.where(last < 2020-age0, 0, last)
    count = (last > 0).astype(int)
    pci = np.clip(101.8 - .62*age0 + 2*(last > 0) + rng.normal(0, 1.6, n), 0, 100).round(2)
    other = np.clip(100 - age0[:, None]*[.33, .43, .045, .52] + rng.normal(0, .6, (n, 4)), 0, 100)
    frames = []
    for year in range(2020, 2026):
        age = age0 + year-2020
        heavy = np.round(trucks*1.035**(year-2020))
        rain = 1100 + 200*route + rng.normal(0, 140, n)
        recent = year-last <= 2
        cracks = rng.random(n) < np.clip(.03 + .012*age + .11*(heavy > 5000) - .15*recent, .02, .65)
        frame = pd.DataFrame(dict(
            route_id=[f"EXT-{k+1}" for k in route], segment_id=[f"EXT-{k+1}-{s:02d}" for k, s in zip(route, j)],
            start_m=500*j, end_m=500*(j+1), direction_code="up", lane_code="1", as_of_year=year,
            available_year=year, highway_grade="expressway", pavement_type="asphalt",
            service_age_years=age, traffic_year=year, heavy_vehicle_veh_per_day=heavy,
            surface_thickness_cm=thickness, structure_category=np.where(thickness < 15, "thin", "thick"),
            distress_year=year, has_alligator_crack=cracks, prior_maint_count_lt_t=count.copy(),
            years_since_prior_maint_lt_t=np.where(last > 0, year-last, np.nan),
            environment_year=year, annual_rainfall_mm=rain, pci_standard_t=pci))
        for k, i in enumerate(SUBINDICES[1:]):
            frame[i+"_t"] = np.where(j % 5 == 0, np.nan, other[:, k])
        # A separate cement sentinel is never one of the asphalt evaluation units.
        sentinel = frame.iloc[:1].assign(segment_id="cement-check", pavement_type="cement")
        frames.extend([frame.loc[j < (20 if quick else 40)], sentinel])
        if year == 2025:
            break
        # Only evidence already observed in year t enters the transition to t+1.
        load = heavy/6000
        exposure = (.12 + .042*age + .42*load + .12*(rain > 1800)) * (15/thickness)
        loss = (exposure + cracks*(3.8 + 1.6*load)) * np.where(recent, .54, 1.)
        loss *= .82 + .4*rng.random(n) + .55*rng.pareto(3.2, n)
        stable = (~cracks) & (rng.random(n) < np.clip(.72 - .023*age - .16*load + .24*recent, .1, .9))
        loss[stable] = 0.
        # Occasional interventions and small positive survey variation give an up-state.
        repair = (pci < 87) & (rng.random(n) < .19)
        change = np.where(repair, .60*(99-pci), np.where(stable & (rng.random(n) < .13),
                                                        rng.uniform(.1, .9, n), -loss))
        pci = np.clip(np.round(pci+change, 2), 0, 100)
        other = np.clip(other + change[:, None]*[.10, .15, .02, .18] -
                        load[:, None]*[.20, .30, .02, .36] + rng.normal(0, .19, other.shape), 0, 100)
        last[repair] = year
        count[repair] += 1
    return pd.concat(frames, ignore_index=True)


def cached_run(source, origin, case, directory, *, transfer=False):
    """Exercise the dispatcher twice, including its real cache binding and validation."""
    binding = dict(project_dir=directory, project_id="synthetic", data_version=case, origin=origin,
                   allow_zero_shot_transfer=transfer)
    start = perf_counter()
    cold, curves = run_universal_forecast(source, metric="PCI", horizon_years=1, **binding)
    mid = perf_counter()
    hot, again = run_universal_forecast(source, metric="PCI", horizon_years=1, **binding)
    end = perf_counter()
    if cold["cache_hit"] or not hot["cache_hit"] or curves != again:
        raise ValueError(f"Cache replay mismatch for {case}")
    long, _ = run_universal_forecast(source, metric="PCI", horizon_years=4, **binding)
    cached = load_cached_forecast(**binding, strict=True)
    if not long["cache_hit"] or long["monotonic_violations"]:
        raise ValueError("Invalid cached natural forecast")
    annual = cached.short_term
    if not annual.empty:
        fallback = annual.input_mode.eq("pci_fallback")
        if (not annual.trained_through.le(origin).all() or not annual.target_year.eq(origin+1).all()
                or not annual.pqi_mean_forecast.isna().eq(fallback).all()
                or annual.loc[fallback, "joint_any_exceed_prob"].notna().any()):
            raise ValueError("Unexpected forecast cutoff or PCI-only output")
    audit = dict(case=case, origin=origin, **{k: cold[k] for k in (
        "data_maturity_tier", "feature_tier", "years_available", "training_pairs",
        "active_feature_count", "age_coverage_ratio")},
        short_term_model=cold["selected_model"], long_term_model=long["selected_model"],
        calibration_mode=cold.get("calibration_mode"), model_coverage_counts=long["model_coverage_counts"],
        ood_warning_level=cold.get("ood_warning_level"), ood_widen_factor=cold.get("ood_widen_factor"),
        donor_training_pairs=cold.get("donor_training_pairs"), cache_hit=hot["cache_hit"],
        fit_seconds=mid-start, cache_hit_seconds=end-mid, speedup=(mid-start)/(end-mid))
    if case == "L3":
        key = cache_key("synthetic", case, origin)
        path = directory / "models/prediction_v3_4" / key / "short_term.parquet"
        with path.open("ab") as stream:
            stream.write(b"tamper")
        try:
            load_cached_forecast(**binding, strict=True)
        except ValueError as error:
            if str(error) != "cache_sha256_mismatch":
                raise
        else:
            raise ValueError("Modified temporary cache accepted")
        audit["tamper_rejected"] = True
    if transfer:
        if not (cold["selected_model"] == TRANSFER and cold["training_pairs"] == 0
                and cold["donor_training_pairs"] > 0 and cold["trained_through"] <= origin
                and annual.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").all()
                and annual.ood_widen_factor.eq(1.25).all()):
            raise ValueError("Invalid cold-start transfer")
        # Reuse the fitted donor calibration to check the actual endpoints before/after clipping.
        digest = sha256(PORTABLE_PANEL.read_bytes()).hexdigest()
        bundle = _portable_bundle(min(origin, 2024), digest, json.dumps(CFG, sort_keys=True))
        current = build_causal_regional_panel(source, origin=origin)[1].assign(route_id="unseen")
        point = annual.set_index("panel_row_id", drop=False).loc[current.index]
        bounds = bundle.cqr.predict(current, point)
        median = point.pci_standard_q50
        for key in ("pci_standard_conformal_lo", "pci_standard_conformal_hi"):
            expected = (median + 1.25*(bounds[key]-median)).clip(0, 100)
            if not np.array_equal(point[key], expected):
                raise ValueError("Transfer interval widening mismatch")
        audit.update(widening_verified=True, donor_sha256=digest)
    return cached, audit


def endpoint(raw, query, step, indicator):
    """Join targets only at scoring time. Reuse the origin's PQI weights."""
    year = int(query.as_of_year.iloc[0]) + step
    observed = raw.loc[raw.as_of_year.eq(year) & raw.pavement_type.eq("asphalt")]
    values = query[KEYS].merge(observed, on=KEYS, how="left", validate="1:1")
    if indicator == PCI:
        return values.pci_standard_t.to_numpy()
    return (values[[i+"_t" for i in SUBINDICES]].to_numpy() * query[WEIGHTS].to_numpy()).sum(axis=1)


def natural_path(model, pairs, query, indicator, horizon):
    """Complete annual roster: all retention weights are one, for every arm."""
    x = query[indicator+"_t"].to_numpy()
    valid = np.isfinite(x)
    path = np.full((len(x), horizon), np.nan)
    t, y = indicator+"_t", "target_"+indicator+"_t1"
    history = pairs.dropna(subset=[t, y])
    a, b = history[t].to_numpy(), history[y].to_numpy()
    weights = np.ones(len(a))
    steps = np.arange(1, horizon+1)
    base = x[valid, None]
    if model == MARKOV:
        path[valid] = _local_markov(a, b, x[valid], horizon)
    elif model == "persistence":
        path[valid] = base
    elif model.startswith("legacy_decay_"):
        kind = model.removeprefix("legacy_decay_")
        path[valid] = legacy.curve(kind, base, steps, legacy.calibrate(kind, a, b, weights))
    else:
        kind = model.removeprefix("appendix_c_")
        params = fit_age_curves(history.service_age_years, a, b, weights)[kind]
        age = query.service_age_years.to_numpy()[valid, None]
        path[valid] = anchored_curve(kind, base, age, steps, params)
    return path


def control_forecast(model, panels, directory):
    """Empirical uncertainty for point-only controls, from forward residuals through 2024."""
    start = perf_counter()
    residuals = []
    for year in range(2021, 2025):
        pairs, query, _ = panels[year]
        center = natural_path(model, pairs, query, PCI, 1)[:, 0]
        if year < 2024:
            # The next origin is already observable within the 2024 development panel.
            following = panels[year+1][1]
            actual = query[KEYS].merge(following[KEYS+["pci_standard_t"]], on=KEYS, validate="1:1")
            residuals.append(actual.pci_standard_t.to_numpy()-center)
    draws = np.clip(center[:, None] + np.concatenate(residuals), 0., 100.)
    lo, hi = np.quantile(draws, [.1, .9], axis=1)
    forecast = query[KEYS].astype(str).assign(pci_standard_q50=center, pci_standard_mean_forecast=center,
        pci_standard_conformal_lo=lo, pci_standard_conformal_hi=hi,
        prob_lt_threshold=(draws < query.tau_crit.to_numpy()[:, None]).mean(axis=1))
    # These controls have no dispatcher entry. Time a real, integrity-checked table replay.
    binding = dict(project_dir=directory, project_id="point-control", data_version=model, origin=2024)
    save_cached_forecast(**binding, short_term=forecast, long_term=pd.DataFrame(), metadata={"model": model})
    mid = perf_counter()
    replay = load_cached_forecast(**binding, strict=True).short_term
    end = perf_counter()
    if not replay.equals(forecast.reset_index(drop=True)):
        raise ValueError("Point-control cache mismatch")
    return replay, dict(fit_seconds=mid-start, cache_hit_seconds=end-mid)


def annual_score(query, truth, forecast, model, timing, tier=""):
    aligned = query[KEYS].merge(forecast, on=KEYS, how="left", validate="1:1")
    median, mean, lo, hi, prob = (aligned[k].to_numpy() for k in (
        "pci_standard_q50", "pci_standard_mean_forecast", "pci_standard_conformal_lo",
        "pci_standard_conformal_hi", "prob_lt_threshold"))
    if not ((lo >= 0) & (lo <= hi) & (hi <= 100)).all():
        raise ValueError("Invalid PCI uncertainty interval")
    event = (truth < query.tau_crit.to_numpy()).astype(float)
    top = deterioration_capture(query.pci_standard_t, truth, median, fractions=(.1,))["0.1"]
    return dict(phase="short_term", origin=2024, trained_through=2024, target_year=2025, horizon=1,
                metric="PCI", model=model, feature_tier=tier, **point_metrics(truth, median, mean),
                uncertainty_source="native_cqr" if tier else "forward_residuals_2022_2024",
                coverage_80=np.mean((lo <= truth) & (truth <= hi)), interval_width=np.mean(hi-lo),
                winkler=winkler_score(truth, lo, hi, .2).mean(), brier=np.mean((event-prob)**2),
                ece=reliability(event, prob), zero_probability_misses=int(((event == 1) & (prob == 0)).sum()),
                top10_deterioration_capture=top["capture_at_k"], lift=top["lift"],
                fit_seconds=timing["fit_seconds"], cache_hit_seconds=timing["cache_hit_seconds"])


def long_scores(raw, panel, cached, gaps):
    pairs, query, _ = panel
    results = []
    models = [*SHORT_CONTROLS[:3], "appendix_c_sun_s_curve",
              *["legacy_decay_"+k for k in LEGACY], MARKOV, "persistence"]
    targets = {i: np.column_stack([endpoint(raw, query, h, i) for h in range(1, 5)])
               for i in (PCI, "pqi")}
    for model in models:
        if model == AGE:
            # Use the dispatcher's actual v3.4 five-component path, including PBI.
            paths = {}
            for i in (PCI, "pqi"):
                table = cached.long_term.pivot(index=KEYS, columns="horizon", values=i)
                paths[i] = table.loc[pd.MultiIndex.from_frame(query[KEYS]), [1, 2, 3, 4]].to_numpy()
        else:
            paths = {i: natural_path(model, pairs, query, i, 4) for i in SUBINDICES}
            paths["pqi"] = sum(paths[i]*query[w].to_numpy()[:, None]
                               for i, w in zip(SUBINDICES, WEIGHTS, strict=True))
        for i, metric in ((PCI, "PCI"), ("pqi", "PQI")):
            base = query[i+"_t"].to_numpy()
            mask = np.isfinite(base)
            if not (np.isfinite(paths[i]) == mask[:, None]).all():
                raise ValueError("Unexpected endpoint support")
            levels = paths[i][mask]
            rises = np.diff(levels, axis=1, prepend=base[mask, None]) > 1e-9
            for k, center in enumerate(levels.T):
                row = dict(phase="long_term", origin=2021, trained_through=2021, target_year=2022+k,
                           horizon=k+1, metric=metric, model=model, feature_tier="",
                           **point_metrics(targets[i][mask, k], center, center),
                           monotonic_rises=int(rises[:, k].sum()))
                if model == AGE and k == 0:
                    row["year1_coupling_gap"] = gaps[metric]["mean_gap"]
                results.append(row)
    if any(r["monotonic_rises"] for r in results):
        raise ValueError("A natural path rises above its previous score")
    return results


def reference():
    """Reconcile the four released files without rebuilding any real-road forecasts."""
    sources = {}

    def read(name):
        data = (REFERENCE / name).read_bytes()
        sources[name] = sha256(data).hexdigest()
        return data

    matrix = json.loads(read("model_selection_matrix.json"))
    annual, horizons, coupling = (pd.read_csv(BytesIO(read(name)), engine="pyarrow")
        for name in ("annual_ablation_and_loro.csv", "horizon_backtest.csv", "year1_coupling_audit.csv"))
    frozen = assess_project_maturity(seed_snapshot=True)
    chosen = []
    for h in (1, 4):
        request = dict(horizon_years=h, traffic_growth="baseline")
        name, = [r["selected_model"] for r in matrix["rules"] if r["request"] == request]
        if name != select_universal_model(h, maturity=frozen)["selected_model"]:
            raise ValueError("L0 route disagrees with release matrix")
        chosen.append(name)
    arm = matrix["evidence"][ANNUAL]["arm"]
    deployed, = annual[annual.model.eq(arm)].to_dict("records")
    for key, value in matrix["evidence"][ANNUAL]["clean"].items():
        if value != deployed[key]:
            raise ValueError("Annual results disagree with release matrix")
    selected = horizons[horizons.indicator.isin([PCI, "pqi"]) & horizons.scenario.eq("fixed")]
    gap = coupling[coupling.model.eq(AGE) & ((coupling.indicator.eq(PCI) & coupling.stratum.eq("all")) |
                                           (coupling.indicator.eq("pqi") & coupling.stratum.eq("full_5")))]
    routing = dict(case="L0", data_maturity_tier=frozen.data_maturity_tier, feature_tier="frozen",
                   short_term_model=chosen[0], long_term_model=chosen[1])
    return dict(source_sha256=sources, evaluation=matrix["evaluation"], annual=deployed,
                persistence=annual[annual.model.eq("M0a-Persistence")].iloc[0].to_dict(),
                horizons=selected.to_dict("records"), year1_coupling_gap=gap.to_dict("records")), routing


def benchmark(quick, directory):
    builtin, frozen = reference()
    raw = testbed(quick)
    train = raw[raw.as_of_year <= 2024]
    panels = {t: build_causal_regional_panel(train[train.as_of_year <= t], origin=t) for t in range(2021, 2025)}
    pairs, query, profile = panels[2024]
    if (profile.excluded_cement_rows != 5 or not query.pavement_type.eq("asphalt").all()
            or not pairs.pavement_type.eq("asphalt").all() or not query.input_mode.eq("pci_fallback").any()):
        raise ValueError("Invalid synthetic testbed exclusions")
    for t, (history, q, _) in panels.items():
        if history.after_eval_year.max() != t or len(history) != len(q)*(t-2020):
            raise ValueError("Unexpected training cutoff or incomplete roster")
    bed = dict(routes=int(query.route_id.nunique()), segments=len(query), years=sorted(raw.as_of_year.unique().tolist()),
               pci_fallback_units=int(query.input_mode.eq("pci_fallback").sum()),
               excluded_cement_rows=profile.excluded_cement_rows, training_pairs=len(pairs),
               zero_change_pairs=int(pairs.pci_standard_t.eq(pairs.target_pci_standard_t1).sum()),
               ceiling_pairs=int(pairs.pci_standard_t.eq(100).sum()))
    scores, ladder, gaps = [], [frozen], []
    truth = endpoint(raw, query, 1, PCI)
    for tier, drop in zip(TIERS, (RICH+ENGINEERING, RICH, []), strict=True):
        case = "L3" if tier == TIERS[-1] else tier
        cached, audit = cached_run(train.drop(columns=drop), 2024, case, directory)
        if audit["feature_tier"] != tier or audit["short_term_model"] != FULL:
            raise ValueError("Feature tier did not activate")
        scores.append(annual_score(query, truth, cached.short_term, FULL, audit, tier))
    ladder.append(audit)
    for model in SHORT_CONTROLS:
        forecast, times = control_forecast(model, panels, directory)
        scores.append(annual_score(query, truth, forecast, model, times))
    early, audit = cached_run(train[train.as_of_year <= 2021], 2021, "L2", directory)
    ladder.append(audit)
    for origin, run in ((2024, cached), (2021, early)):
        for metric in ("PCI", "PQI"):
            gap = compute_year1_coupling_gap(run.short_term, run.long_term, metric=metric)
            gaps.append(dict(origin=origin, target_year=origin+1, annual_model=run.metadata["short"][0], **gap))
    scores.extend(long_scores(raw, panels[2021], early, {g["metric"]: g for g in gaps if g["origin"] == 2021}))
    cold = train.loc[train.as_of_year.eq(2024)].drop(columns=RICH+ENGINEERING+[i+"_t" for i in SUBINDICES[1:]])
    for transfer in (False, True):
        case = "L1_transfer" if transfer else "L1"
        ladder.append(cached_run(cold, 2024, case, directory, transfer=transfer)[1])
    mixed = train.copy()
    mixed.loc[mixed.start_m.mod(2000).eq(0), "service_age_years"] = np.nan
    _, audit = cached_run(mixed, 2024, "mixed_age", directory)
    ladder.append(audit)
    expected = [(ANNUAL, AGE), (FULL, AGE), (LITE, AGE), (PERSISTENCE, PERSISTENCE),
                (TRANSFER, PERSISTENCE), (FULL, STRATIFIED)]
    if ([(a["short_term_model"], a["long_term_model"]) for a in ladder] != expected
            or set(audit["model_coverage_counts"]) != {AGE, MARKOV}):
        raise ValueError("Maturity ladder routing mismatch")
    return bed, builtin, scores, ladder, gaps


def report(bed, builtin, scores, ladder, gaps):
    """Keep the two populations separate, and show both errors for every horizon."""
    short = [r for r in scores if r["phase"] == "short_term"]
    long = [r for r in scores if r["phase"] == "long_term"]
    rich, persistence = short[2], short[-1]
    lines = []

    def table(headers, rows):
        def fmt(x):
            if x is None:
                return "—"
            return f"{x:.6f}" if isinstance(x, float) else str(x)

        lines.extend(["| " + " | ".join(headers) + " |", "|" + "---|"*len(headers)])
        lines.extend("| " + " | ".join(map(fmt, row)) + " |" for row in rows)
        lines.append("")

    lines.extend([
        "# 地区 v3.4 · 无养护自然衰减预测横向比较", "",
        f"**地区合成试验**　种子 {SEED}，{bed['routes']} 条虚拟高速公路，{bed['segments']} 个沥青单元，"
        f"每个单元 500 m，2020—2025 年共六次观测。{bed['pci_fallback_units']} 个单元只有 PCI。"
        f"截至 2024 年共有 {bed['training_pairs']} 对相邻年记录，其中 {bed['zero_change_pairs']} 对 PCI 持平，"
        f"{bed['ceiling_pairs']} 对起点满分。每年另设 1 个水泥探针，截至 2024 年排除 {bed['excluded_cement_rows']} 条。", "",
        "路龄、重车流量、结构厚度、龟裂、降雨和既往养护共同影响模拟劣化，另有 Pareto 重尾扰动、满分截断及少量回升。"
        "前两节只使用合成样本。内置七路的解封后实测结果单列于第三节。所有预测仅供研究，不构成独立真实外部验证。", "",
        "## 1　首年无养护 PCI 预测 · 2024→2025", "",
        "三组特征均使用 `regional_three_state_v3_4`。训练、校准的结果年份均不晚于 2024。"
        "三态模型估计历史回升概率，主预测用非回升样本拟合 IPCW 加权损失分布。"
        "评分仍使用全部模拟观测终点，包含回升。该误差不能直接验证无养护反事实或养护净效应。"
        "MAE 评价中位数，RMSE 评价条件均值。确定性对照的两项误差都使用原曲线点值。单位为分，耗时为秒。", "",
    ])
    table(["模型或特征层", "n", "MAE", "RMSE", "80% 覆盖率", "区间宽度", "Winkler", "冷启动", "缓存命中"],
          [[r["feature_tier"] or r["model"], *[r[k] for k in ("n", "q50_mae", "mean_rmse", "coverage_80",
            "interval_width", "winkler", "fit_seconds", "cache_hit_seconds")]] for r in short])
    table(["模型或特征层", "Brier", "ECE", "零概率漏报数", "前 10% 劣化捕获率", "提升倍数"],
          [[r["feature_tier"] or r["model"], *[r[k] for k in ("brier", "ece", "zero_probability_misses",
            "top10_deterioration_capture", "lift")]] for r in short])
    lines.extend([
        f"富知识层相对持平的 MAE 和 RMSE 分别降低 {1-rich['q50_mae']/persistence['q50_mae']:.2%} 和 "
        f"{1-rich['mean_rmse']/persistence['mean_rmse']:.2%}，前 10% 捕获率为 {rich['top10_deterioration_capture']:.2%}。"
        f"其名义 80% 区间覆盖率为 {rich['coverage_80']:.2%}，ECE 为 {rich['ece']:.6f}。"
        "点误差、检查排序和概率校准应分别判断。", "",
        "风险事件为下一年 PCI < 90。ECE 采用 10 个等宽概率箱。以中位数预测降幅排序，检查名额为样本数的 10% 向上取整，"
        "以真实最大正降幅为目标集，边界并列按比例计入，提升倍数相对于等概率抽查。", "",
        "自然衰减模型使用校准风险概率和非对称 CQR。六个点预测对照另用 2021→2022、2022→2023、2023→2024 的逐轮前推残差，"
        "将合并残差加到当期点值并截入 [0,100]，以经验分布的 10% 和 90% 分位数及低于阈值的频率作辅助比较。"
        "曲线本身没有概率头。Winkler 按名义失覆盖率 0.20 计分，越低越好。", "",
        "地区模型计时覆盖选择器冷启动和同请求热读取，包含双期限预测与缓存。对照计时覆盖 PCI 曲线拟合、残差估计、"
        "结果写入及单表复读，其中路龄曲线调用共用的四曲线标定函数。两类计时对应不同工作量。", "",
        "## 2　自然衰减与观测终点 · 2021 年固定起报", "",
        "仅用 2020→2021 配对标定。按起报时五项权重合成 PQI，缺分项单元仍参加 PCI 比较。"
        "各单元均保留到下一年，名册留存权重均为 1。地区修正 S 曲线另按大幅回升删失并作评分段逆概率加权。"
        "表中每格为 **MAE / RMSE**（分），h=1 至 4 对应 2022 至 2025 年。"
        "从起报实测值开始，逐步上升超过 1e-9 分计一次。Sun 曲线是另列的文献对照。", "",
    ])
    for metric in ("PCI", "PQI"):
        data = [r for r in long if r["metric"] == metric]
        lines.extend([f"### {metric}（n = {data[0]['n']}）", ""])
        rows = []
        for name in dict.fromkeys(r["model"] for r in data):
            group = [r for r in data if r["model"] == name]
            rows.append([name, *[f"{r['q50_mae']:.6f} / {r['mean_rmse']:.6f}" for r in group],
                         sum(r["monotonic_rises"] for r in group)])
        table(["模型", "h=1", "h=2", "h=3", "h=4", "上升次数"], rows)
        means = pd.DataFrame(data).groupby("model")[["q50_mae", "mean_rmse"]].mean()
        lines.extend([f"四期等权平均的最低 MAE 为 {means.q50_mae.min():.6f} 分（`{means.q50_mae.idxmin()}`），"
                      f"最低 RMSE 为 {means.mean_rmse.min():.6f} 分（"
                      + "、".join(f"`{m}`" for m in means.index[np.isclose(means.mean_rmse, means.mean_rmse.min(),
                                                                        rtol=0, atol=1e-10)]) + "）。", ""])
    lines.extend(["### 首年衔接", "",
        "同一批单元的首年差值等于修正 S 曲线首年均值减去一年期自然衰减均值。2021 年只具备 L2 支持，2024 年使用 L3 富知识层。"
        "差值衡量两种无养护预测方法的偏差，后续曲线维持原锚点。", ""])
    table(["起报年", "指标", "n", "年度均值", "自然均值", "平均差", "平均绝对差", "落入年度区间比例"],
          [[g[k] for k in ("origin", "metric", "n", "annual_mean", "natural_mean", "mean_gap", "mean_abs_gap",
                           "within_annual_cqr")] for g in gaps])
    real = builtin["annual"]
    lines.extend(["## 3　内置七路 v3.3 实测与地区 v3.4 合成结果分列", "",
        f"年度选择矩阵指定 `{real['model']}`。内置多年结果按各期窗口数加权，即九个起报与终点组合等权。"
        "两组样本和窗口不同，表内只作架构与量纲核对，不合并误差。", ""])
    compare = []
    for label, record in (("七路实测 · L0 年度", real), ("七路实测 · 持平", builtin["persistence"]),
                          ("地区合成 · L3 年度", rich), ("地区合成 · 持平", persistence)):
        compare.append([label, "PCI", "2024→2025", record["n"], record["q50_mae"], record["mean_rmse"]])
    for i, metric in ((PCI, "PCI"), ("pqi", "PQI")):
        real_age = [r for r in builtin["horizons"] if r["indicator"] == i and r["model"] == AGE]
        synth_age = [r for r in long if r["metric"] == metric and r["model"] == AGE]
        compare.append(["七路实测 · L0 修正 S", metric, "九窗", sum(r["endpoints"] for r in real_age),
            *[np.average([r[k] for r in real_age], weights=[r["windows"] for r in real_age]) for k in ("mae", "rmse")]])
        compare.append(["地区合成 · L2 修正 S", metric, "2021 起报四窗", sum(r["n"] for r in synth_age),
            *[np.mean([r[k] for r in synth_age]) for k in ("q50_mae", "mean_rmse")]])
    table(["来源与模型", "指标", "时间", "终点数（单元×窗口）", "MAE", "RMSE"], compare)
    lines.extend(["内置 2025→2026 首年差值另见下表。这两组数值均为预测，未用 2026 年观测评分。", ""])
    table(["指标", "分层", "n", "平均差", "平均绝对差"],
          [[r[k] for k in ("indicator", "stratum", "n", "mean_gap", "mean_absolute_gap")]
           for r in builtin["year1_coupling_gap"]])
    lines.extend(["只读来源为 `results/research/prediction_v3_3/` 下的 "
                  + "、".join(f"`{f}`" for f in builtin["source_sha256"]) + "。文件摘要随 JSON 保存。", "",
                  "## 4　统一选择与缓存", ""])
    table(["样例", "起报年", "年度模型", "多年模型", "本地配对", "冷启动 s", "命中 s", "加速倍数"],
          [[r.get(k) for k in ("case", "origin", "short_term_model", "long_term_model", "training_pairs", *TIMES)]
           for r in ladder])
    counts = ladder[-1]["model_coverage_counts"]
    lines.extend([
        f"混合路龄中，{counts[AGE]} 个单元使用修正 S，{counts[MARKOV]} 个缺龄单元使用 Markov。"
        "L0 仅核对冻结选择矩阵。地区缓存复读与初次预测一致，临时 L3 缓存被改写后，严格读取因 SHA-256 不符拒绝加载。", "",
        f"L1 默认持平。仅显式迁移核验读取截至 2024 年的匿名供体配对（{ladder[-2]['donor_training_pairs']} 对），"
        "标记 `HIGH_UNSEEN_ROUTE_MODE`，已逐单元核对以中位数为中心放宽 1.25 倍、再截入物理范围的区间端点。"
        "供体未参与前两节训练或评分。", "",
        "精确数值见 [横向比较](horizontal_comparison.csv) 和 [成熟度核验](maturity_ladder_audit.csv)。"
        "[结构化摘要](benchmark_summary.json) 保留未舍入的分数和路由。表内实测耗时随机器负载变化，不参与确定性比较。", "",
    ])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--quick", action="store_true", help="Use the first 20 of 40 asphalt units on each route")
    args = parser.parse_args()
    out = args.out.resolve()
    protected = (REFERENCE, ROOT/"results/research/thesis_evaluation_v3/blind_pack",
                 *(ROOT/p for p in ("databases", "data", "src", "app", "configs", "tests", "archive", ".venv", ".git")))
    if any(out.is_relative_to(p) for p in protected):
        parser.error("Choose an output directory outside protected project assets")
    if CFG["seed"] != SEED:
        raise ValueError("Expected v3.4 seed 42")
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as tmp:
        stage = Path(tmp)
        bed, builtin, scores, ladder, gaps = benchmark(args.quick, stage)

        def deterministic(rows):
            return [{k: v for k, v in row.items() if k not in TIMES} for row in rows]

        summary = dict(**META, synthetic_external_testbed=True, independent_real_external_validation=False,
                       seed=SEED, quick=args.quick, config_sha256=CONFIG_SHA256, testbed=bed,
                       horizontal_comparison=deterministic(scores), maturity_ladder_audit=deterministic(ladder),
                       year1_coupling_gap=gaps, built_in_reference=builtin,
                       timing_files=["horizontal_comparison.csv", "maturity_ladder_audit.csv"])
        pd.DataFrame(scores).to_csv(stage/"horizontal_comparison.csv", index=False)
        audit = pd.DataFrame(ladder)
        audit["model_coverage_counts"] = audit.model_coverage_counts.map(
            lambda counts: json.dumps(counts, sort_keys=True), na_action="ignore")
        audit.to_csv(stage/"maturity_ladder_audit.csv", index=False)
        (stage/"benchmark_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2,
            allow_nan=False, default=lambda x: x.item())+"\n", encoding="utf-8")
        (stage/"prediction_v3_4_report.md").write_text(report(bed, builtin, scores, ladder, gaps), encoding="utf-8")
        for path in stage.iterdir():
            if path.is_file():
                path.replace(out/path.name)
        print(f"{out}: {bed['segments']} asphalt segments, {len(scores)} scores, {len(ladder)} routing cases")


if __name__ == "__main__":
    main()
