"""Chapter 4. Score only the archived cohort. Reproduce the sealed PQI ensembles for paired CRPS."""
from hashlib import sha256
import json

import numpy as np
import pandas as pd

from pavement_knowledge.core.forecast_primitives import K2D, quantile_crps, winkler_score
from pavement_knowledge.prediction_v3_1 import DATA_V2, SUBINDICES, qname
from pavement_knowledge.prediction_v3_1.copula_joint_pqi import COPULAS, empirical_crps
from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import interval_losses, probability_losses
from pavement_knowledge.prediction_v3_1.forecast import fit_forecaster
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from . import B, P3, ROOT, unique_index
from .ablation_stats import BlockSample, permutation

PANEL = DATA_V2/"asphalt_panel_v2.parquet"
BASE = [P3/"selection_lock.json", P3/"predictions.parquet", B/"selection_lock.json", B/"predictions.parquet", PANEL]
LOW = "pci_fallback & PCI_t < tau"
NOTE = "按路线与起点公里块成对重采样，微平均，95% 百分位区间，中心化双侧 p 加一修正。"


def align(frame, target):
    x = unique_index(frame, "panel_row_id")
    if not target.index.is_unique or set(x.index) != set(target.index):
        raise ValueError("Unpaired panel_row_id")
    x = x.loc[target.index]
    for key in ["route_id", "segment_id", "spatial_block_id", "input_mode", "pci_standard_t",
                "target_pci_standard_t1", "as_of_year"]:
        if key in x and key in target:
            np.testing.assert_array_equal(x[key], target[key])
    return x


def _paired(suite, sample, exp, metric, stratum, x, y, sources, note, *, count=False, models=("v3", "v3_1")):
    x, y = np.asarray(x, float), np.asarray(y, float)
    agg = np.sum if count else np.mean
    suite.add(exp, metric, stratum, models[1], agg(y), sources, note+NOTE+(
        " 计数区间按原样本量乘重抽率差。" if count else ""), n=len(y), reference=models[0],
        before=agg(x), inference=sample.paired(x, y, count=count))


def _tail(suite, data, frames):
    y = (data.target_pci_standard_t1 < data.tau_crit).to_numpy(float)
    sources = BASE+[B/"probability_scores.csv"]
    scores = pd.read_csv(sources[-1]).query("variant == 'cdf'").set_index(["mode", "model"])
    for mode in ["all", *sorted(data.input_mode.unique())]:
        mask = data.input_mode.eq(mode).to_numpy() if mode != "all" else np.ones(len(data), bool)
        obs = y[mask]
        sample = BlockSample(data.spatial_block_id[mask], suite.cfg)
        probs = [f.pci_standard_prob_lt90_cdf.to_numpy()[mask] for f in frames]
        losses = [dict(**probability_losses(obs, p), mean_risk=p, zero_probability=p == 0,
                       zero_probability_misses=(p == 0) & (obs == 1)) for p in probs]
        note = "PCI 次年低于预警线。使用最终 CDF，对数损失按 1e−12 裁剪。"
        for metric in losses[0]:
            _paired(suite, sample, "P1", metric, mode, losses[0][metric], losses[1][metric],
                    sources, note, count=metric.startswith("zero"))
        (a, da), (b, db) = (sample.ece(obs, p, suite.cfg["ece_bins"]) for p in probs)
        suite.add("P1", "ece", mode, "v3_1", b, sources,
                  f"每次重抽均重算 {suite.cfg['ece_bins']} 个等宽分箱内的校准偏差绝对值，再按频数汇总。"+NOTE,
                  n=len(obs), reference="v3", before=a, inference=sample.interval(b-a, db-da))
        for row in suite.rows[-(len(losses[0])+1):]:
            for model, field in (("v3", "reference_value"), ("v3_1", "value")):
                np.testing.assert_allclose(row[field], scores.at[(mode, model), row["metric"]], atol=1e-11)
        for model in ("v3", "v3_1"):
            record = scores.loc[(mode, model)]
            if record.n != len(obs) or record.positives != obs.sum():
                raise ValueError("Tail-event denominator changed")
        suite.add("P1", "observed_event_rate", mode, "observed", obs.mean(), sources,
                  "次年 PCI 严格低于行内预警线的频率，与模型平均预警概率分开。", n=len(obs))
        raw = frames[1].pci_standard_prob_lt_threshold_raw.to_numpy()[mask]
        for metric, score in probability_losses(obs, raw).items():
            _paired(suite, sample, "P1", metric, mode, score, losses[1][metric], sources,
                    "同一尾部模型校准前后，区分尾部外推与概率映射的作用。", models=("v3_1_raw", "v3_1"))


def _intervals(suite, data, frames):
    low = data.input_mode.eq("pci_fallback") & data.pci_standard_t.lt(data.tau_crit)
    future = data.input_mode.eq("pci_fallback") & data.target_pci_standard_t1.lt(data.tau_crit)
    check_files = [B/"known_stratum_coverage.csv", B/"posthoc_outcome_diagnostics.csv"]
    rows = unique_index(pd.concat([pd.read_csv(f) for f in check_files]), ["indicator", "stratum", "model"])
    pci_groups = [(name, data.input_mode.eq(name)) for name in sorted(data.input_mode.unique())]
    for indicator, strata in [
        ("pci_standard", [("all", True), *pci_groups, (LOW, low), ("posthoc_fallback_Y_lt_tau", future)]),
        ("pbi", [("full_5", True)]), ("joint_5", [("full_5", True)]), ("pqi", [("full_5", True)])]:
        (valid, a), (check, b) = (interval_losses(data, f, indicator) for f in frames)
        np.testing.assert_array_equal(valid, check)
        for label, condition in strata:
            mask = np.asarray(valid & condition)
            sample = BlockSample(data.spatial_block_id[mask], suite.cfg)
            posthoc = label.startswith("posthoc")
            source = BASE+[check_files[int(posthoc)]]
            archived = "pci_fallback & PCI_t1 < tau" if posthoc else label
            timing = "事后按次年结果筛选，仅作失效诊断。" if posthoc else "按起报时已知条件筛选，分项只用非缺失标签。"
            exp = {"pbi": "P1", "pci_standard": "P2"}.get(indicator, "P3")
            for metric in ["coverage", "width", "winkler"] + (
                    ["pci_width", "full_width"] if indicator == "joint_5" else []):
                name = "pci_full_width_n" if metric == "full_width" else metric
                for model, loss in [("v3", a), ("v3_1", b)]:
                    record = rows.loc[(indicator, archived, model)]
                    value = (np.sum if metric == "full_width" else np.mean)(loss[metric][mask])
                    np.testing.assert_allclose([mask.sum(), sample.k, value],
                                               [record.n, record.blocks, record[name]], rtol=1e-10, atol=1e-11)
                _paired(suite, sample, exp, indicator+"_"+name, label, a[metric][mask], b[metric][mask],
                        source, timing+("联合覆盖要求全五项同时命中，width 为五项均宽。" if indicator == "joint_5" else ""),
                        count=metric == "full_width")
            if indicator == "joint_5":
                x, y = a["pci_width"][mask], b["pci_width"][mask]
                compression = 1-y.mean()/x.mean()
                suite.add("P3", "joint_5_pci_compression", label, "v3_1", compression, source,
                          "1 − 新版联合框 PCI 均宽 / 旧版均宽。每次按配对块重算比值。"+NOTE,
                          n=len(x), inference=sample.interval(compression, 1-sample.means(y)/sample.means(x)))
    ablation = B/"low_fallback_ablation.csv"
    for r in pd.read_csv(ablation).itertuples():
        suite.add("P2", "low_component_coverage", LOW, r.model, r.coverage, [ablation],
                  "相同已知低分样本的核、持续性及二者包络分解，保留归档分母。", n=r.n)


def _pqi(suite, data, old, lock):
    # No raw draws were released. Require byte-identical replays BEFORE doing row-level inference.
    cfg, cutoff = lock["config"], lock["cutoff"]
    adapter = PanelForecastAdapter(cfg)
    history = adapter.adapt(PANEL, cutoff=cutoff)
    query = adapter.adapt(PANEL, origin=cutoff)
    if not query.index.equals(data.index) or history.after_eval_year.max() > cutoff:
        raise ValueError("Frozen PQI replay order or date mismatch")
    bundle, *_ = fit_forecaster(history, cutoff=cutoff, cfg=cfg)
    _, margins = bundle.model.predict_marginals(query)
    np.testing.assert_allclose(bundle.copula.corr, lock["copula_correlation"], atol=1e-12, rtol=0)
    use = (data.input_mode.eq("full_5") & data.target_pqi_t1.notna()).to_numpy()
    y = data.target_pqi_t1.to_numpy()[use]
    grid = cfg["quantile_grid"]
    cols = [qname("pqi", t) for t in grid]
    sources = BASE+[B/"pqi_copulas.parquet", B/"pqi_copula_comparison.csv",
                    ROOT/"src/pavement_knowledge/prediction_v3_1/copula_joint_pqi.py"]
    archive = pd.read_parquet(sources[-3])
    released = pd.read_csv(sources[-2]).set_index("model")
    sample = BlockSample(data.spatial_block_id[use], suite.cfg)
    losses = {}
    old_name = "v3_comonotonic"
    if (cfg["copula"]["primary"] != "gaussian" or set(lock["ensemble_sha256"]) != set(COPULAS)
            or set(released.index) != {old_name, *COPULAS} or set(archive.family) != set(COPULAS)):
        raise ValueError("Missing Gaussian primary or native Copula comparison")
    for family in [old_name, *sorted(lock["ensemble_sha256"])]:
        if family == old_name:
            frame = old
            q = frame[cols].to_numpy()[use]
            ranks = (np.arange(lock["samples"])+.5)/lock["samples"]
            draws = np.array([np.interp(ranks, grid, knots) for knots in q])
        else:
            frame, draws = bundle.copula.synthesize(query, margins, family, return_draws=True)
            if sha256(draws).hexdigest() != lock["ensemble_sha256"][family]:
                raise ValueError("PQI ensemble SHA-256 mismatch: "+family)
            stored = align(archive[archive.family.eq(family)], data)
            pd.testing.assert_frame_equal(frame, stored[frame.columns], check_exact=True)
            if family == cfg["copula"]["primary"]:
                pd.testing.assert_frame_equal(frame, data[frame.columns], check_exact=True)
            q, draws = frame[cols].to_numpy()[use], draws[use]
        lo, hi = q[:, grid.index(.1)], q[:, grid.index(.9)]
        losses[family] = dict(crps=empirical_crps(draws, y), crps_grid=quantile_crps(y, q, grid),
            coverage=((lo <= y) & (y <= hi)).astype(float), width=hi-lo, winkler=winkler_score(y, lo, hi),
            mean_bias=frame.pqi_mean_forecast.to_numpy()[use]-y,
            brier=(frame.pqi_prob_lt90_cdf.to_numpy()[use]-(y < 90))**2)
        del draws
        for metric, values in losses[family].items():
            np.testing.assert_allclose(values.mean(), released.at[family, metric], atol=1e-11, rtol=1e-10)
            note = "直接核对 Phase B 五组原表。v3 使用归档分位网格，四种新版抽样逐字节命中封存哈希。"
            suite.add("P3", "pqi_raw_"+metric, "archived_or_control", family,
                      released.at[family, metric], sources, note+" 区间为原始 q10–q90，非共形带。", n=len(y))
    for ref in [old_name, "comonotonic", "independent", "student_t"]:
        for family in ("gaussian", "student_t"):
            if ref == family:
                continue
            for metric in losses[ref]:
                _paired(suite, sample, "P3", "pqi_raw_"+metric, "paired_ensembles", losses[ref][metric],
                        losses[family][metric], sources, "有限等权样本 CRPS，原始 q10–q90。"
                        "主模型为 Gaussian，独立对照使用单位相关矩阵和相同的对偶随机数。",
                        models=(ref, family))


def route_exchange(differences, cfg):
    """Enumerate all sign patterns when there are fewer of them than the MC budget."""
    d = np.asarray(differences, float)
    if 2**len(d) > cfg["permutations"]:
        return permutation(d, cfg)
    signed = np.zeros(1)
    for delta in d:
        signed = np.concatenate([signed+delta, signed-delta])
    # Count the observed pattern in the exact distribution, without a Monte Carlo correction.
    threshold = abs(signed[0])
    return dict(test="exact_route_sign_exchange", resamples=len(signed),
                paired_p_value=np.mean(abs(signed) >= threshold))


def _loro(suite, data, lock, old_model):
    sources = [P3/"loro_predictions.parquet", B/"loro_predictions.parquet", B/"loro_comparison.csv",
               B/"donor_gate.csv", B/"donor_oof.parquet", PANEL, P3/"selection_lock.json", B/"selection_lock.json",
               ROOT/"src/pavement_knowledge/prediction_v3_1/ood_route_gate.py",
               ROOT/"archive/legacy_src/pavement_knowledge/prediction_v2/models_v2.py", P3/"loro_comparison.csv"]
    old = align(pd.read_parquet(sources[0], filters=[("model", "=", old_model), ("estimator", "=", "median")]), data)
    gbdt = "TwoStage+K1+K2abcd"
    frozen = align(pd.read_parquet(sources[0], filters=[("model", "=", gbdt), ("estimator", "=", "released")]), data)
    new = align(pd.read_parquet(sources[1]), data)
    history = pd.read_parquet(PANEL, filters=[("after_eval_year", "<=", lock["cutoff"])], columns=K2D)
    donors = pd.read_parquet(sources[4], columns=["held_route", "route_id", "after_eval_year", "as_of_year", "trained_through"])
    if (history.nunique().gt(1).any() or donors.held_route.eq(donors.route_id).any()
            or donors.after_eval_year.gt(lock["cutoff"]).any() or donors.trained_through.gt(donors.as_of_year).any()):
        raise ValueError("Reassess K2d availability or donor leakage")
    weights = new[["weight_persistence", "weight_k1", "weight_k2"]].to_numpy()
    experts = new[["pci_standard_t", "k1_median_forecast", "k2_median_forecast"]].to_numpy()
    np.testing.assert_allclose(weights.sum(axis=1), 1, atol=1e-12)
    np.testing.assert_allclose((weights*experts).sum(axis=1), new.prediction, atol=1e-12)
    y = data.target_pci_standard_t1.to_numpy()
    errors = {"v3": abs(old.prediction.to_numpy()-y), "v3_1": abs(new.prediction.to_numpy()-y),
              gbdt: abs(frozen.prediction.to_numpy()-y),
              **{key: abs(experts[:, i]-y) for i, key in enumerate(["Persistence", "ThreeState-K1", "ThreeState-K1+K2abcd"])}}
    baseline = pd.read_csv(sources[-1])
    recorded = unique_index(pd.concat([pd.read_csv(sources[2]), baseline[baseline.model.eq(gbdt)]]),
                            ["model", "route_id"])
    routes = sorted(data.route_id.unique())
    note = ("留一路。供体折外门控与 OOD 收缩混合持续性、K1 和 K1+K2abc。归档标签 K2abcd，"
            "历史 K2d 无变异或全缺，不能归因于案例增益。TwoStage 为原档的两阶段 GBDT。")
    means = {}
    for route in routes+["micro"]:
        mask = data.route_id.eq(route).to_numpy() if route != "micro" else np.ones(len(y), bool)
        sample = BlockSample(data.spatial_block_id[mask], suite.cfg)
        means[route] = {k: x[mask].mean() for k, x in errors.items()}
        for model, error in errors.items():
            np.testing.assert_allclose(means[route][model], recorded.at[(model, route), "mae"], atol=1e-10)
            if model != "v3_1":
                _paired(suite, sample, "P4", "loro_mae", route, error[mask], errors["v3_1"][mask],
                        sources, note, models=(model, "v3_1"))
                squared = [error[mask]**2, errors["v3_1"][mask]**2]
                rmse = np.sqrt([loss.mean() for loss in squared])
                np.testing.assert_allclose(rmse, [recorded.at[(k, route), "rmse"] for k in (model, "v3_1")],
                                           rtol=1e-10, atol=1e-11)
                draws = [np.sqrt(sample.means(loss)) for loss in squared]
                suite.add("P4", "loro_rmse", route, "v3_1", rmse[1], sources,
                          note+" 每次重抽后对均方误差开方，再作差。"+NOTE, n=int(mask.sum()),
                          reference=model, before=rmse[0], inference=sample.interval(rmse[1]-rmse[0], draws[1]-draws[0]))
        for idx, model in enumerate(["persistence", "K1", "K1+K2abc"]):
            suite.add("P4", "mean_gate_weight", route, model, weights[mask, idx].mean(), sources, note, n=int(mask.sum()))
    table = pd.DataFrame(means).T.loc[routes]
    wins = table.lt(table.Persistence, axis=0).sum()
    suite.add("P4", "loro_strict_wins", "routes", "v3_1", wins.v3_1, sources, note+" 严格低于持续性才计胜。",
              reference="v3", before=wins.v3, n=len(routes))
    suite.add("P4", "loro_macro_mae", "routes", "v3_1", table.v3_1.mean(), sources,
              note+" 逐路等权。对整条路线的 MAE 差翻转符号，检验依赖路线层面的交换性，折间训练集重叠，仅作敏感性分析。",
              reference="v3", before=table.v3.mean(), n=len(routes),
              inference=route_exchange(table.v3_1-table.v3, suite.cfg))
    for omit in routes:
        use = data.route_id.ne(omit).to_numpy()
        sample = BlockSample(data.spatial_block_id[use], suite.cfg)
        _paired(suite, sample, "P4", "loro_mae_excluding_route", omit, errors["v3"][use], errors["v3_1"][use],
                sources, "剔除所列路线的测试行再汇总已归档的留一路误差，不再拟合模型。")
    op = B/"operational_ood.csv"
    for row in pd.read_csv(op).itertuples():
        if row.route_mode_hist_support == 0:
            suite.add("P4", "unseen_mode_flags", row.route_id+"/"+row.input_mode, "v3_1",
                      row.units*int(row.ood_warning_level == "HIGH_UNSEEN_ROUTE_MODE"), [op],
                      "运营时路线与模式的历史支持数为零。告警数不作为留一路精度。", n=row.units)


def _ipcw(suite):
    paths = [B/"markov_ipcw_sensitivity.csv", ROOT/"data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet",
             ROOT/"data/prediction_v3_1/operational_2025_v3_1.parquet"]
    keys = ["route_id", "segment_id"]
    obs = unique_index(pd.read_parquet(paths[2], columns=keys+["spatial_block_id", "input_mode", "pci_standard_t",
                       "ood_warning_level", "engineering_role"]), keys).sort_index()
    coarse = obs.input_mode.eq("pci_fallback") | obs.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE")
    expected = np.where(coarse, "coarse_screening_and_inspection_trigger", "full_5_decision_grade")
    np.testing.assert_array_equal(obs.engineering_role, expected)
    for role, n in obs.engineering_role.value_counts().items():
        suite.add("P4", "engineering_role_units", role, "v3_1", n, [paths[2]],
                  "单指标或未见路线与模式组合只用于粗筛和触发补检。", n=len(obs))
    sample = BlockSample(obs.spatial_block_id, suite.cfg)
    env = pd.read_parquet(paths[1])
    summary = pd.read_csv(paths[0])
    replay = B/"unconstrained_replay.csv"
    old = unique_index(pd.read_csv(replay), ["method", "scenario", "target_year"])
    if summary.rises.any() or (summary[["beta_age", "beta_heavy"]] < 0).any().any():
        raise ValueError("Invalid natural decay law")
    for method, group in summary.groupby("method"):
        scores = env.pivot(index=keys+["horizon"], columns="scenario", values="pci_"+method).sort_index()
        if (scores.isna().any().any() or scores.groupby(level=keys).diff().gt(1e-9).any().any()
                or (scores.high > scores.medium+1e-9).any() or (scores.medium > scores.baseline+1e-9).any()):
            raise ValueError("Natural trajectory rose across horizons or exposure")
        first = scores.xs(1, level="horizon")
        if first.gt(obs.pci_standard_t+1e-9, axis=0).any().any():
            raise ValueError("Natural trajectory rose at first horizon")
        for row in group[group.horizon.eq(group.horizon.max())].itertuples():
            ref = old.loc[(method, row.scenario, row.target_year)]
            np.testing.assert_allclose(scores.xs(row.horizon, level="horizon")[row.scenario].mean(), row.pci_mean)
            for field in ("pci_mean", "warning_rate", "rises"):
                suite.add("P4", "decay_"+field, f"{row.scenario}/{row.target_year}", method,
                          getattr(row, field), [*paths, replay],
                          "原无约束链与自然衰减链对照。后者剔除截止年内疑似条带修补并施加单调约束，差异不可单独归因。",
                          reference="unconstrained_replay", before=ref[field], n=len(obs))
    baseline = "naive_unweighted"
    for (scenario, year), frame in env.groupby(["scenario", "target_year"]):
        tag = f"{scenario}/{year}"
        frame = unique_index(frame, ["route_id", "segment_id"]).sort_index()
        if not frame.index.equals(obs.index):
            raise ValueError("IPCW roster mismatch")
        rows = summary[(summary.scenario == scenario) & (summary.target_year == year)].set_index("method")
        risks = {k: frame["risk_"+k].to_numpy() for k in rows.index}
        values = np.array([v.mean() for v in risks.values()])
        np.testing.assert_allclose(values, rows.warning_rate, atol=1e-11)
        draws = np.column_stack([sample.means(v) for v in risks.values()])
        note = "固定已拟合转移链，对运营名册按公里块重抽。条件区间不含重新估计模型的不确定性。"
        for method, x in risks.items():
            if method != baseline:
                _paired(suite, sample, "P4", "ipcw_warning_rate", tag, risks[baseline], x, paths,
                        note, models=(baseline, method))
        for metric, value in [("min", values.min()), ("max", values.max()), ("bandwidth", np.ptp(values))]:
            suite.add("P4", "ipcw_"+metric, tag, "censoring_envelope", value, paths,
                      note+" 按各方法全网均值取极值。敏感带为极差，非置信带，不对非负极差作对称零检验。",
                      n=len(obs), inference=sample.interval(value, np.ptp(draws, axis=1), test=False)
                      if metric == "bandwidth" else None)


def predictions(suite):
    lock = json.loads(BASE[2].read_text())
    year = lock["cutoff"]
    model = json.loads(BASE[0].read_text())["model"]
    new = unique_index(pd.read_parquet(BASE[3]), "panel_row_id")
    target = pd.read_parquet(PANEL, filters=[("as_of_year", "=", year)],
        columns=["panel_row_id", "segment_id", *[f"target_{i}_t1" for i in (*SUBINDICES, "pqi")]])
    truth = align(target, new)
    data = new.join(truth.drop(columns="segment_id"), validate="1:1")
    old = align(pd.read_parquet(BASE[1], filters=[("model", "=", model), ("as_of_year", "=", year)]), data)
    blocks = data.route_id+"_KM"+(data.start_stake_m//1000).astype(int).astype(str).str.zfill(4)
    if not data.spatial_block_id.eq(blocks).all() or not data.tau_crit.eq(90).all():
        raise ValueError("Archived fixed-90 event or 1 km clusters changed")
    _tail(suite, data, (old, new))
    _intervals(suite, data, (old, new))
    _loro(suite, data, lock, model)
    _ipcw(suite)
    _pqi(suite, data, old, lock)
