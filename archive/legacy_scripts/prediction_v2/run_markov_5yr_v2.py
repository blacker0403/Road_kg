"""Offline, paired rolling/LORO evaluation and five-year operational projections."""
import hashlib
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from catboost import CatBoostRegressor
from sklearn.linear_model import LogisticRegression

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.prediction.models.markov_chain import (
    FIT_MAINTENANCE_FLAG, MAINTENANCE_FLAG, CovariateGBDTMarkov, baseline_column,
    build_uncensored_horizon_cohorts, cutoff_maintenance_flag, encode_states, supports_baseline_mode,
)
from pavement_knowledge.prediction_v2 import DATA, META, OUT, POST, ROOT
from pavement_knowledge.prediction_v2.markov_v2 import (
    AUX, CONFIG, OUTPUT, PCI, SETTINGS, SPECS, V1, JointEvolution, SoftConstrainedMarkov,
    discarded_endpoint, forecast_history, rollout, structural_bounds, support,
)
from pavement_knowledge.prediction_v2.models_v2 import MAIN, PARAMS, TwoStageFullScoreGBDT
from pavement_knowledge.prediction_v2.panel_v2 import add_priors

MC3 = CovariateGBDTMarkov.name
MODELS = ("Persistence", "SoftConstrainedMarkov", "GaussianAnchor", "InflatedOrdinalAnchor")
LATE = "S6_HEHUIGUAN"
PANEL = DATA / "asphalt_panel_v2.parquet"
PANEL_MANIFEST = DATA / "panel_manifest_v2.json"
OP = DATA / "operational_2025_v2.parquet"
ARCHIVE = OUT / "predictions.parquet"
STATE_COLS = [f"state_{j}_prob" for j in range(PCI.n_states)]


SPATIAL = "non_causal_retrospective_spatial_only"
CAUSAL = "causal_origin_cutoff"
NO_HISTORY = "insufficient_historical_training_history"


def loro_features(history, base, cases, held_route, cutoff):
    """Recompute both sides from a physically truncated, route-excluded donor pool."""
    if history.after_eval_year.gt(cutoff).any() or history.route_id.eq(held_route).any():
        raise ValueError("Ineligible LORO donor")
    dates = ["after_eval_year", "evidence_year", "max_child_after_eval_year"]
    cases = cases[cases.route_id.ne(held_route) & cases[dates].le(cutoff).all(axis=1)]
    # add_priors uses positional donor IDs. Preserve the original keys on scored rows.
    donors = history.assign(panel_row_id=np.arange(len(history)))
    rows = pd.concat([history, base])
    priors = add_priors(rows, donors, cases, held_route)
    enriched = rows.drop(columns=priors.columns).join(priors)
    return enriched.loc[history.index], enriched.loc[base.index]


def anchors(base, history, archived, held_route):
    year = base.as_of_year.iloc[0]
    if held_route is None and year in (2022, 2023, 2024):
        return archived.loc[base.panel_row_id].set_axis(base.index)
    fit, prob = (history[history.partition == s] for s in ("fit", "prob"))
    model = TwoStageFullScoreGBDT().fit(fit, prob, diagnostics=False)
    pred = model.predict(base)
    quantile = CatBoostRegressor(loss_function="MultiQuantile:alpha=0.1,0.9", **PARAMS)
    quantile.fit(model.features.transform(fit), fit.target_delta_pci_standard)
    q = np.sort(quantile.predict(model.features.transform(base)), axis=1)
    pred[["pci_standard_raw_p10", "pci_standard_raw_p90"]] = np.clip(q+base.pci_standard_t.to_numpy()[:, None], 0, 100)
    return pred


def trace(rows, indicator, probs, expected, model, window, horizon):
    spec = SPECS[indicator]
    y = rows["observed_"+indicator].to_numpy(float)
    obs = encode_states(y, spec)
    err = probs.cumsum(axis=1)[:, :-1] - (obs[:, None] <= np.arange(spec.n_states-1))
    return rows[["panel_row_id", "segment_id", "route_id", "input_mode", "as_of_year"]].assign(
        window=window, horizon=horizon, target_year=rows.as_of_year+horizon, indicator=indicator,
        model=model, observed=y, expected=expected, mae=abs(y-expected), rps=(err**2).mean(axis=1),
        warning_rate=probs[:, spec.edges[:-1] <= (80 if indicator == "sri" else 90)].sum(axis=1),
        observed_warning_rate=(y < (80 if indicator == "sri" else 90)).astype(float),
        **dict(zip(STATE_COLS, probs.T)), **META, regime_tag=POST)


def mc3_predictions(history, flags, base, cohorts, window, route, design, fits):
    # v1 uses observed PQI at both ends. v2 also has a synthesized pqi_t.
    training = history.drop(columns=[MAINTENANCE_FLAG, "pqi_t"]).assign(**{FIT_MAINTENANCE_FLAG: flags})
    base = base.drop(columns="pqi_t")
    for indicator, spec in SPECS.items():
        col = baseline_column(training, indicator)
        usable = flags.eq(False) & np.isfinite(training[col]) & np.isfinite(training[f"target_{indicator}_t1"])
        model = CovariateGBDTMarkov(covariates=V1["covariates"], random_seed=V1["random_seed"])
        model.fit(training, indicator, spec)
        sources = training.loc[usable, "target_source_record_id"]
        if not len(sources) or model.origin_counts_.sum() != len(sources):
            raise ValueError("MC-3 training population mismatch")
        trained_through = training.loc[usable, "after_eval_year"].max()
        fits.append(dict(window=window, held_out_route=route, origin_year=base.as_of_year.iloc[0],
                         evaluation_design=design, model=model.name, indicator=indicator,
                         training_max_outcome_year=trained_through, training_rows=len(training),
                         usable_rows=len(sources), fitted_events=model.fitted_events_,
                         calibrated_events=model.calibrated_events_,
                         target_source_ids_sha256=hashlib.sha256("\n".join(sorted(sources)).encode()).hexdigest()))
        eligible = base[np.isfinite(base[col]) & supports_baseline_mode(base, indicator)]
        for h, probs in model.propagate(eligible, cohorts.keys()).items():
            cohort = cohorts[h].dropna(subset=["observed_"+indicator])
            idx = eligible.index.get_indexer(cohort.index)
            if (idx < 0).any():
                raise ValueError("MC-3 cohort mismatch")
            mass = probs[idx]
            yield trace(cohort, indicator, mass, mass @ model.state_means_, model.name, window, h).assign(
                evaluation_design=design, learning_status="available", training_max_outcome_year=trained_through)


def evaluate_fold(panel, archived, year, route, window, matrices, availability, mc3_fits):
    print("Evaluating", window, year, route or "", flush=True)
    evaluation = panel if not route else panel[panel.route_id == route]
    base = evaluation[evaluation.as_of_year == year]
    spatial = window == "B_spatial"
    cutoff = int(panel.after_eval_year.max()) if spatial else year
    history = forecast_history(panel, cutoff, route)
    design = SPATIAL if spatial else CAUSAL
    status = NO_HISTORY if history.empty else "available"
    trained_through = history.after_eval_year.max()
    availability.append(dict(window=window, origin_year=year, held_out_route=route,
                             evaluation_design=design, learning_status=status, training_rows=len(history),
                             training_max_outcome_year=trained_through))
    horizons = range(1, 2026-year)
    cohorts, _ = build_uncensored_horizon_cohorts(evaluation, year, horizons)
    chain = joint = forecasts = None
    if not history.empty:
        flags = cutoff_maintenance_flag(history, ROOT/V1["database_path"], cutoff)
        if spatial and not flags.eq(history[MAINTENANCE_FLAG]).all():
            raise ValueError("Terminal maintenance flags disagree")
        if spatial or window.startswith("A"):
            yield from mc3_predictions(history, flags, base, cohorts, window, route, design, mc3_fits)
        training = history[flags.eq(False)]
        chain, joint = fit_chain(training, route or window, matrices, year, design)
        if route:
            history, base = loro_features(history, base, pd.read_parquet(DATA/"p6_registry.parquet"), route, cutoff)
        forecasts = anchors(base, history, archived, route)
    full = base[base.input_mode == "full_5"]
    for model in (MODELS if not history.empty else ("Persistence",)):
        for h, probs, _, point, aux, pqi, draws in rollout(base, chain, joint, model, horizons, forecasts):
            for indicator, spec in SPECS.items():
                cohort = cohorts[h].dropna(subset=["observed_"+indicator])
                if indicator == "pci_standard":
                    idx = base.index.get_indexer(cohort.index)
                    mass, mean = probs[idx], point[idx]
                else:
                    idx = full.index.get_indexer(cohort.index)
                    if (idx < 0).any():
                        raise ValueError("Non-Full-5 unit reached PQI/SRI scoring")
                    codes = encode_states(draws[indicator][idx], spec)
                    mass = np.column_stack([(codes == j).mean(axis=1) for j in range(spec.n_states)])
                    mean = (pqi if indicator == "pqi" else aux[:, -1])[idx]
                    if model == "Persistence" and indicator == "pqi":
                        mean = cohort.eval_only_pqi_t.to_numpy(float)
                        mass = np.eye(spec.n_states)[encode_states(mean, spec)]
                yield trace(cohort, indicator, mass, mean, model, window, h).assign(
                    evaluation_design=design, learning_status=status,
                    training_max_outcome_year=np.nan if model == "Persistence" else trained_through)


def fit_chain(training, fold, matrices, origin_year, design):
    chain = SoftConstrainedMarkov().fit(training)
    for i, name in enumerate(PCI.labels):
        matrices.append(dict(fold=fold, origin_year=origin_year, evaluation_design=design, origin=name, n=chain.counts[i].sum(),
                             training_max_outcome_year=training.after_eval_year.max(),
                             calibration_rate=chain.calibration_rate, intercept=chain.intercept,
                             age_slope=chain.slopes[0], traffic_slope=chain.slopes[1],
                             **dict(zip(PCI.labels, chain.matrix[i]))))
    return chain, JointEvolution(training)


def comparison(traces):
    cols = ["window", "evaluation_design", "learning_status", "horizon", "indicator", "model"]
    metrics = ["rps", "mae", "warning_rate", "observed_warning_rate"]
    for label, d in [("micro", traces), ("route_macro", traces),
                     ("macro_6", traces[traces.route_id != LATE])]:
        groups = d.groupby(cols)
        means = (groups[metrics].mean() if label == "micro" else
                 d.groupby(cols+["route_id"])[metrics].mean().groupby(level=cols).mean())
        year = groups.as_of_year.min().where(groups.as_of_year.nunique() == 1)
        yield means.assign(aggregation=label, origin_year=year, n=groups.size(), routes=groups.route_id.nunique(),
                           training_max_outcome_year=groups.training_max_outcome_year.max()).reset_index()


def anchor_diagnostics(pci):
    records = []
    for (window, mode), group in pci[pci.horizon == 1].groupby(["window", "input_mode"]):
        ref = group[group.model == "GaussianAnchor"].set_index("panel_row_id")
        if ref.empty:
            continue  # Persistence-only origin has no anchor comparison.
        for model, d in group.groupby("model"):
            p = d[STATE_COLS].to_numpy()
            gaussian = ref.loc[d.panel_row_id, STATE_COLS].to_numpy()
            actual = np.eye(PCI.n_states)[encode_states(d.observed, PCI)].mean(axis=0)
            records.append(dict(window=window, evaluation_design=d.evaluation_design.iloc[0], input_mode=mode, model=model, n=len(d),
                                year1_mae=d.mae.mean(), gaussian_mae=ref.mae.mean(),
                                tvd_vs_gaussian=abs(p-gaussian).sum(axis=1).mean()/2,
                                tvd_vs_observed=abs(p.mean(axis=0)-actual).sum()/2,
                                warning_rate=d.warning_rate.mean(), rps=d.rps.mean()))
    return pd.DataFrame(records)


def survival(pci):
    # A first missing transition is a censoring event, not grounds to shrink the denominator.
    roster = pd.read_parquet(ROOT/V1["trajectories_path"]).rename(columns={
        "evaluation_year":"year", "route_id":"route", "direction_code":"direction",
        "lane_code":"lane", "input_mode":"mode", "pci_standard":"pci"})
    records = []
    for (window, h), group in pci.groupby(["window", "horizon"]):
        # Derive membership from the origin roster, even if an entire route drops out.
        origin = (roster.groupby("route").year.transform("min") if window == "B_spatial"
                  else group.as_of_year.iloc[0])
        base = roster[roster.year.eq(origin)].set_index("segment_id")
        for scope in (["all", "fixed_6"] if window in ("B", "B_spatial") else ["all"]):
            b = base[(base.year+h <= 2025) & ((base.route != LATE) | (scope == "all"))]
            retained = b.index.isin(group.segment_id)
            x = pd.get_dummies(b[["route", "direction", "lane", "mode"]], dtype=float)
            x["pci_z"] = (b.pci-b.pci.mean())/b.pci.std(ddof=0)
            x["low"] = (b.pci < 90).astype(float)
            clf = LogisticRegression(max_iter=1000, tol=1e-9).fit(x, retained)
            raw = 1/clf.predict_proba(x)[retained, 1]
            live = b.index[retained]
            for method, weights in [("unweighted", np.ones_like(raw)), ("ipcw", raw),
                                    ("ipcw_p99", np.minimum(raw, np.quantile(raw, .99)))]:
                for model, rows in group.groupby("model"):
                    aligned = rows.set_index("segment_id").loc[live]
                    for tier, mask in [("all", np.ones(len(b), bool)), ("pci_lt90", (b.pci < 90).to_numpy()),
                                       ("pci_ge90", (b.pci >= 90).to_numpy())]:
                        kept = mask[retained]
                        w = weights[kept]
                        if not len(w):
                            continue
                        records.append(dict(window=window, evaluation_design=group.evaluation_design.iloc[0], horizon=h, scope=scope, method=method, model=model,
                            stratum=tier, baseline_n=mask.sum(), retained_n=len(w), retention_rate=len(w)/mask.sum(),
                            weighted_retained_mass=w.sum()/mask.sum(), ess=w.sum()**2/(w@w), max_weight=w.max(),
                            warning_rate=np.average(aligned.warning_rate[kept], weights=w),
                            observed_warning_rate=np.average(aligned.observed_warning_rate[kept], weights=w)))
    return pd.DataFrame(records)


def planning(panel, matrices, dropped_gy_segments):
    op = pd.read_parquet(OP)
    if (len(op) != 14090 or not op.segment_id.is_unique or not op.as_of_year.eq(2025).all()
            or op.segment_id.isin(dropped_gy_segments).any()):
        raise ValueError("Operational population changed")
    full = op.input_mode.eq("full_5").to_numpy()
    training = panel[panel.eval_only_has_t_or_t1_maint.eq(False)]
    chain, joint = fit_chain(training, "planning", matrices, 2025, "operational_forecast")
    summary = []
    lengths = op.segment_length_m.to_numpy()/1000
    cost = V1["cost_equivalent_scenario"]
    watch = PCI.labels.index(cost["watch_state"])
    refs = pd.read_parquet(ROOT/V1["cost_references_path"]).set_index("cost_ref_id")
    for key, ref in cost["references"].items():
        r = refs.loc[key]
        if not (r.review_status == "approved" and r.is_reference_only and r.pavement_type == "asphalt"
                and r.normalized_unit_status == "verified_yuan_per_m2" and r.treatment_id == ref["treatment_id"]
                and r.price_min == r.price_max == ref["yuan_per_m2"]):
            raise ValueError("Cost reference mismatch")
    writer = None
    try:
        for model in MODELS:
            for scenario, ix in SETTINGS["growth_index"].items():
                print("Planning", model, scenario, flush=True)
                growth = V1["traffic_growth_scenarios"][ix]
                for h, probs, scores, point, aux, pqi, draws in rollout(op, chain, joint, model, range(1, 6), op, growth):
                    tags = dict(model=model, scenario=scenario, traffic_growth=growth, horizon=h, target_year=2025+h,
                                **META, regime_tag="operational_forecast")
                    bounds = structural_bounds(scores[~full], probs[~full])
                    flags = support(op, training, h-1, growth)
                    rows = op[["segment_id", "route_id", "input_mode", "pqi_risk_status"]].assign(
                        **tags, **flags, pci_standard=point, prob_pci_lt90=probs[:, 4:].sum(axis=1),
                        **dict(zip(STATE_COLS, probs.T)))
                    rows.loc[full, [*AUX, "pqi", "prob_pqi_lt90"]] = np.column_stack((
                        aux, pqi, (draws["pqi"] < 90).mean(axis=1)))
                    rows.loc[~full, ["pqi_lt90_lower_bound", "pqi_lt90_upper_bound"]] = np.column_stack(bounds)
                    table = pa.Table.from_pandas(rows, preserve_index=False)
                    if writer is None:
                        writer = pq.ParquetWriter(OUTPUT/"planning_units.parquet", table.schema, compression="zstd")
                    writer.write_table(table)
                    watch_km = lengths @ probs[:, watch]
                    summary.append(dict(**tags, units=len(op), full_5=full.sum(), pci_mean=point.mean(),
                        full_5_pqi_mean=pqi.mean(), warning_rate=rows.prob_pci_lt90.mean(),
                        warning_lane_km=lengths @ rows.prob_pci_lt90, watch_lane_km=watch_km,
                        **{k:int(v.sum()) for k,v in flags.items()},
                        **{key+"_reference_yuan":watch_km*1000*cost["assumed_lane_width_m"]*ref["yuan_per_m2"]
                           for key,ref in cost["references"].items()}))
    finally:
        if writer:
            writer.close()
    return pd.DataFrame(summary)


def publish(tables, dropped_count):
    for name, frame in tables.items():
        frame.assign(**META, regime_tag="operational_forecast" if name == "planning_envelope" else POST).to_csv(
            OUTPUT/(name+".csv"), index=False)
    pci_micro = "indicator == 'pci_standard' and aggregation == 'micro'"
    causal = tables["exp_b_comparison"].query(pci_micro).sort_values(["origin_year", "horizon", "model"])
    b = tables["exp_b_retrospective_comparison"].query(pci_micro)
    plans = tables["planning_envelope"]
    for name, data, x, y, group, ylabel in [
        ("warning_calibration", causal[causal.window == "B"], "horizon", "warning_rate", "model", "PCI < 90 (%)"),
        ("warning_calibration_retrospective", b, "horizon", "warning_rate", "model", "PCI < 90 (%)"),
        ("planning_envelope", plans[plans.scenario == "medium"], "target_year", "warning_lane_km", "model",
         "PCI < 90 (lane-km, 3% growth)")]:
        fig, ax = plt.subplots(figsize=(7.2, 4.1), layout="constrained")
        for label, rows in data.groupby(group):
            ax.plot(rows[x], rows[y]*(100 if x == "horizon" else 1), marker="o", label=label)
        if x == "horizon":
            ax.set_title("LORO trained through 2021" if name == "warning_calibration"
                         else "Retrospective spatial transfer only (non-causal)")
            obs = data[data.model == "Persistence"]
            ax.plot(obs.horizon, 100*obs.observed_warning_rate, "k--", label="Observed")
        ax.set(xticks=sorted(data[x].unique()), ylabel=ylabel, xlabel="Horizon (years)" if x == "horizon" else "Year")
        ax.legend(fontsize=8, ncol=2)
        ax.grid(alpha=.2)
        fig.savefig(OUTPUT/(name+".png"), dpi=600)
        plt.close(fig)
    summary = tables["exp_b_retrospective_comparison"].query("horizon == 5 and indicator == 'pci_standard'")
    survival_rows = tables["survival_ipcw"].query("window == 'B2020' and horizon == 5 and stratum == 'all' and model == 'Persistence'")
    lines = ["# 五年预测与规划情景 v2", "", "全部预测为 model_prediction，advisory_only=True。历史指标统一标记 regime_tag=exploratory_post_unsealing，含 2024→2025。", "",
        f"广云 G80 有 {dropped_count} 个单元的 2020 年与 2025 年 PCI 相等且低于 100。仅丢弃其 2025 年观测，保留此前有效历史。"
        "实验 A、B、B_spatial 和单年复核均排除异常目标。留存分析将缺失或丢弃的终点视作删失，保留起点名册中的单元。", "",
        "MC-3 沿用 v1 的 CovariateGBDTMarkov、原表 PQI 和校准配置，在清洗后的 v2 面板上分指标重新拟合。"
        "实验 A 按起报年截断结果和养护证据，B_spatial 每折排除目标路线并使用截至 2025 年的其他路线数据。"
        "各折样本数和有效目标来源 ID 摘要见 mc3_fit_support.csv。", "",
        "## 实验 B · 按起报年截断的留一路回测", "",
        "2020 年起报时可用跃迁为 0。六路五年队列仅计算持续性，学习模型与锚定均为 insufficient_historical_training_history。"
        "2021 年统一起报，七路分别留一，使用其余路线截至 2021 年的跃迁拟合，最多评估四年。"
        "K2 训练及查询先验、概率校准、转移矩阵和联合残差均受同一截止年约束。年度截断不能证明实际入档日期。",
        "", "|起报年|年距|模型|单元|PCI RPS|MAE|预测预警|实测预警|", "|---|---|---|---:|---:|---:|---:|---:|"]
    for r in causal.itertuples():
        lines.append(f"|{int(r.origin_year)}|{r.horizon}|{r.model}|{r.n}|{r.rps:.4f}|{r.mae:.4f}|{r.warning_rate:.2%}|{r.observed_warning_rate:.2%}|")
    fourth = causal.query("window == 'B' and horizon == 4 and model == 'SoftConstrainedMarkov'").iloc[0]
    lines += ["", f"2021 年起报的第四年，软约束链预测预警率为 {fourth.warning_rate:.2%}，留存样本实测为 {fourth.observed_warning_rate:.2%}。"
              "训练只有一个年度的跃迁，跨年校准仍有明显偏差。", "",
              "## 附加空间回顾 · non_causal_retrospective_spatial_only", "",
        "B_spatial 按 v1 首年起报，使用其他路线至 2025 年的结果，含起报后的信息。此处的五年校准差异仅供空间迁移诊断，不能解释为前瞻性能。"
        "六条路线，按单元及路线等权分别汇总。预警率为 PCI < 90 的概率均值。", "",
        "|模型|汇总|RPS|MAE|预测预警|实测预警|", "|---|---|---:|---:|---:|---:|"]
    for r in summary.itertuples():
        if r.aggregation != "route_macro":
            lines.append(f"|{r.model}|{r.aggregation}|{r.rps:.4f}|{r.mae:.4f}|{r.warning_rate:.2%}|{r.observed_warning_rate:.2%}|")
    scores = summary[summary.aggregation == "micro"].set_index("model")
    soft = scores.loc["SoftConstrainedMarkov"]
    lines += ["", f"五年 PCI 微平均预警率从 MC-3 的 {scores.loc[MC3, 'warning_rate']:.2%} 降至软约束链的 {soft.warning_rate:.2%}，仍为留存实测的 {soft.warning_rate/soft.observed_warning_rate:.2f} 倍。该队列中 RPS 最低的是 {scores.rps.idxmin()}，MAE 最低的是 {scores.mae.idxmin()}。", "",
              "A1/A2/A3 从 2021/2022/2023 年起报，分别观察 4/3/2 年，按起报年截断养护证据。另列 2024 单年探索性复核。B_spatial 中 S6 从 2021 年起报，至 h=4。micro 和 route_macro 纳入当年有数据的全部路线，macro_6 固定排除 S6。沿用 v1 连续未标记养护队列、分档与归一化 RPS。PCI/PQI 预警线为 90，SRI 为 80。持续性保留原始评分。", "",
        "## 首年分布", "", "实验 A 及单年复核在 2022–2024 起报时使用 Batch 3B 归档。A1 与留一路折重拟合 TwoStageFullScoreGBDT。B_spatial 是单列的非因果回顾。以训练转移频率为先验，指数倾斜非满分档使条件均值一致，满分概率原样保留。高斯对照使用相同点值和原始分位区间，按 v1 截尾投影。TVD 为逐单元分布与高斯分布距离的均值，另列总体分布与观测的 TVD。", "",
        "|窗口|模式|模型|TVD 对高斯|TVD 对实测|首年 MAE|", "|---|---|---|---:|---:|---:|"]
    for r in tables["anchor_diagnostics"].itertuples():
        lines.append(f"|{r.window}|{r.input_mode}|{r.model}|{r.tvd_vs_gaussian:.4f}|{r.tvd_vs_observed:.4f}|{r.year1_mae:.4f}|")
    lines += ["", "## 校准与留存偏差", "", "按状态距离平滑转移计数，允许恢复。按起点状态控制模型年龄与重车量，独立 prob 空间块校准低分对数赔率截距。转移表列出校准前基矩阵和校准参数。年龄为模型变量，未核实施工年龄。", ""]
    low = tables["survival_ipcw"].query("window == 'B2020' and horizon == 5 and method == 'unweighted' and stratum == 'pci_lt90' and model == 'Persistence'").iloc[0]
    five = survival_rows[survival_rows.method == "unweighted"].iloc[0]
    lines.append(f"2020 年起报的六路队列在第 1–5 年固定使用同一起点名册，包括缺少首次跃迁的单元。"
                 f"第五年留存 {five.retained_n:,}/{five.baseline_n:,}（{five.retention_rate:.2%}），"
                 f"基准 PCI < 90 留存 {low.retained_n}/{low.baseline_n}（{low.retention_rate:.2%}）。"
                 "B_spatial 的 fixed_6 全程跟踪这六路，all 在前四年还包括 2021 年起报的 S6。")
    for r in survival_rows.itertuples():
        lines.append(f"- {r.method} 留存 {r.retained_n}/{r.baseline_n}，加权留存质量与基准人数之比 {r.weighted_retained_mass:.2%}，有效样本 {r.ess:.1f}，实测预警 {r.observed_warning_rate:.2%}。")
    lines += ["", "IPCW 使用起点路线、方向、车道、模式、标准化 PCI 与低分标记估计留存概率。加权质量比可能超过 1，另列原始留存率。加权预警依赖条件独立删失与正概率假设，仅作敏感性分析。", "",
        "## 2026–2030 情景", "", f"{plans.units.iloc[0]:,} 个运营单元 × {plans.model.nunique()} 个模型 × {plans.scenario.nunique()} 种情景 × {plans.horizon.nunique()} 年，共 {plans.units.sum():,} 行。基准与低增长共用 v1 的 0%，中、高分别 3%、5%。首年锚定后按年更新暴露。支持域按训练特征范围，缺交通量也标记并以训练中位数计算。冷启动为 S6 C/D 车道。Full-5 用 {SETTINGS['joint_draws']} 条联合轨迹，按训练五维自回归残差的 PCI 排名配对抽样，逐轨迹按 JTG 5210—2018 合成 PQI，点值由精确 PCI 期望与其余四项模拟均值合成。PCI 降级只给定离散 PCI 分布下、其余分项在 [0,100] 的风险界，可能为 [0,1]。情景差异不代表置信区间。S3 [90,92) 按假定宽 3.75 m 和 CREF_012/013 的 35/32 元每平方米计算参考等价费，不能作为结算或处治建议。"]
    (OUTPUT/"markov_5yr_v2_report.md").write_text("\n".join(lines)+"\n")


def main():
    guard = verify_all_protected_manifests(ROOT)
    if not guard["all_intact"] or len(guard["manifests"]) != 9:
        raise RuntimeError(guard)
    OUTPUT.mkdir(exist_ok=True, parents=True)
    manifest = json.loads(PANEL_MANIFEST.read_text())
    if sha256(PANEL) != manifest["sha256"][str(PANEL.relative_to(ROOT))]:
        raise ValueError("Panel does not match its exclusion audit")
    dropped_gy_segments = set(manifest["audit"]["dropped_guangyun_segment_ids"])
    panel = pd.read_parquet(PANEL)
    if not np.array_equal(panel.panel_row_id, panel.index):
        raise ValueError("Unexpected panel key alignment")
    if discarded_endpoint(panel.segment_id, panel.after_eval_year, dropped_gy_segments).any():
        raise ValueError("Discarded 2025 outcome in training panel")
    archived = pd.read_parquet(ARCHIVE, filters=[("model", "=", MAIN)]).set_index("panel_row_id")
    if not archived.index.is_unique or not archived.segment_id.eq(panel.loc[archived.index, "segment_id"]).all():
        raise ValueError("Forecast IDs do not match the v2 panel")
    matrices, availability, mc3_fits = [], [], []
    folds = [(year, None, f"A{year-2020}" if year < 2024 else "2024") for year in range(2021, 2025)]
    for route, d in panel.groupby("route_id"):
        first = int(d.as_of_year.min())
        if first == 2020:
            folds.append((2020, route, "B2020"))
        folds.extend([(2021, route, "B"), (first, route, "B_spatial")])
    traces = pd.concat([d for year, route, window in folds for d in evaluate_fold(
        panel, archived, year, route, window, matrices, availability, mc3_fits)], ignore_index=True)
    if discarded_endpoint(traces.segment_id, traces.target_year, dropped_gy_segments).any():
        raise ValueError("Discarded 2025 observation in validation cohort")
    causal = traces[traces.evaluation_design == CAUSAL]
    learned = causal[causal.model != "Persistence"]
    if not learned.training_max_outcome_year.le(learned.as_of_year).all():
        raise ValueError("An origin-cutoff forecast used later outcomes")
    traces.to_parquet(OUTPUT/"validation_predictions.parquet", index=False, compression="zstd")
    metrics = pd.concat(comparison(traces), ignore_index=True)
    pci = traces[traces.indicator == "pci_standard"]
    tables = {"exp_a_comparison":metrics[metrics.window.str.startswith("A")],
              "exp_b_comparison":metrics[metrics.window.isin(["B2020", "B"])],
              "exp_b_retrospective_comparison":metrics[metrics.window == "B_spatial"],
              "fold_availability":pd.DataFrame(availability), "mc3_fit_support":pd.DataFrame(mc3_fits),
              "anchor_diagnostics":anchor_diagnostics(pci), "survival_ipcw":survival(pci),
              "planning_envelope":planning(panel, matrices, dropped_gy_segments), "transition_support":pd.DataFrame(matrices)}
    publish(tables, len(dropped_gy_segments))
    guard = verify_all_protected_manifests(ROOT)
    if not guard["all_intact"]:
        raise RuntimeError(guard)
    inputs = [CONFIG, ROOT/SETTINGS["reference"], PANEL_MANIFEST, PANEL, OP, ARCHIVE, DATA/"p6_registry.parquet",
              ROOT/"src/pavement_knowledge/prediction/models/markov_chain.py",
              ROOT/V1["database_path"], ROOT/V1["trajectories_path"], ROOT/V1["cost_references_path"], Path(__file__).resolve(),
              ROOT/"src/pavement_knowledge/prediction_v2/markov_v2.py"]
    manifest = {**META, "regime_tag":POST, "settings":SETTINGS, "protected":guard,
                "traffic_growth_scenarios":V1["traffic_growth_scenarios"], "cost_scenario":V1["cost_equivalent_scenario"], "states":V1["state_spaces"],
                "inputs_sha256":{str(p.relative_to(ROOT)):sha256(p) for p in inputs},
                "outputs_sha256":{p.name:sha256(p) for p in sorted(OUTPUT.iterdir())
                                  if p.is_file() and p.name != "manifest.json"}}
    (OUTPUT/"manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False)+"\n")
    print("Batch 4 complete", OUTPUT, flush=True)


if __name__ == "__main__":
    main()
