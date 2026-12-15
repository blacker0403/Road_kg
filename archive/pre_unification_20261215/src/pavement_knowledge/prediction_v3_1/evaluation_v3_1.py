"""Outcome-facing functions. None are used to select, fit, gate or recalibrate forecasts."""
import numpy as np
import pandas as pd

from pavement_knowledge.core.forecast_primitives import quantile_crps, winkler_score
from . import CFG, INDICES, PCI, SUBINDICES, qname
from .copula_joint_pqi import empirical_crps


def reliability(y, p, bins=10):
    if not np.isfinite(p).all() or np.any((p < 0) | (p > 1)):
        raise ValueError("Missing or invalid warning probabilities")
    group = np.minimum((p*bins).astype(int), bins-1)
    return np.abs(np.bincount(group, weights=p-y)).sum()/len(y)


def probability_losses(y, p):
    clipped = np.clip(p, 1e-12, 1-1e-12)
    return dict(brier=(p-y)**2, log_loss=-np.where(y, np.log(clipped), np.log1p(-clipped)))


def risk_metrics(rows, forecasts):
    y = (rows.target_pci_standard_t1.to_numpy() < rows.tau_crit.to_numpy()).astype(float)
    records = []
    for name, frame in forecasts.items():
        for suffix in (["cdf"] if name == "v3" else ["raw", "platt", "cdf"]):
            field = PCI+"_prob_"+("lt90" if name == "v3" else "lt_threshold")+"_"+suffix
            p = frame[field].to_numpy()
            for mode, idx in [("all", np.arange(len(y))), *rows.groupby("input_mode").indices.items()]:
                target, prob = y[idx], p[idx]
                losses = probability_losses(target, prob)
                records.append(dict(model=name, variant=suffix, mode=mode, n=len(idx),
                                    positives=int(target.sum()), zero_probability=int((prob == 0).sum()),
                                    zero_probability_misses=int(((target == 1) & (prob == 0)).sum()),
                                    mean_risk=prob.mean(), ece=reliability(target, prob),
                                    **{k: v.mean() for k, v in losses.items()}))
    return pd.DataFrame(records)


def interval_losses(rows, frame, label):
    if not rows.index.equals(frame.index):
        raise ValueError("Forecast population differs from scoring keys")
    joint = label == "joint_5"
    components, kind = (SUBINDICES, "joint") if joint else ([label], "conformal")
    y = rows[[f"target_{i}_t1" for i in components]].to_numpy(float)
    lo, hi = [frame[[f"{i}_{kind}_{side}" for i in components]].to_numpy(float) for side in ("lo", "hi")]
    valid = np.isfinite(y).all(axis=1)
    if label != PCI:
        valid &= rows.input_mode.eq("full_5").to_numpy()
    if (not np.isfinite((lo+hi)[valid]).all() or (lo[valid] > hi[valid]).any()
            or (lo[valid] < 0).any() or (hi[valid] > 100).any()):
        raise ValueError(f"Invalid interval for {label}")
    down, up = (y < lo).any(axis=1), (y > hi).any(axis=1)
    width = (hi-lo).mean(axis=1)
    losses = dict(coverage=(~(down | up)).astype(float), width=width, miss_down=down, miss_up=up,
                  winkler=width+10*np.maximum(0, np.maximum(lo-y, y-hi)).max(axis=1))
    if label in (PCI, "joint_5"):
        losses.update(pci_width=hi[:, 0]-lo[:, 0], full_width=(hi[:, 0]-lo[:, 0] == 100))
    if not joint:
        losses["mae"] = abs(frame[label+"_median_forecast"].to_numpy()-y[:, 0])
    return valid, losses


def tracks(rows, forecasts):
    """Pre-outcome assignments use only the baseline. Outcome subsets stay in a separate file."""
    low = rows.pci_standard_t.lt(rows.tau_crit).to_numpy()
    fall = rows.input_mode.eq("pci_fallback").to_numpy()
    full = rows.input_mode.eq("full_5").to_numpy()
    known = {"all": np.ones(len(rows), bool), "full_5": full, "pci_fallback": fall,
             "full_5 & PCI_t < tau": full & low, "pci_fallback & PCI_t < tau": fall & low,
             "pci_fallback & PCI_t >= tau": fall & ~low, "full_5 & PCI_t >= tau": full & ~low}
    future_low = rows.target_pci_standard_t1.lt(rows.tau_crit).to_numpy()
    jump = (rows.target_pci_standard_t1-rows.pci_standard_t).abs().ge(2).to_numpy()
    posthoc = {mode+" & "+label: mask & event for mode, mask in list(known.items())[:3]
               for label, event in [("PCI_t1 < tau", future_low), ("abs_delta >= 2", jump)]}
    a, b = [], []
    for model, frame in forecasts.items():
        for indicator in (*INDICES, "joint_5"):
            valid, loss = interval_losses(rows, frame, indicator)
            for strata, table in [(known, a), (posthoc, b)]:
                for key, condition in strata.items():
                    if indicator != PCI and key.startswith("all"):
                        continue
                    use = valid & condition
                    if not use.any():
                        continue
                    record = dict(model=model, indicator=indicator, stratum=key, n=int(use.sum()),
                                  blocks=rows.spatial_block_id[use].nunique(), hits=int(loss["coverage"][use].sum()))
                    for metric, vals in loss.items():
                        if metric == "full_width":
                            record["pci_full_width_n"] = int(vals[use].sum())
                        else:
                            record[metric] = float(vals[use].mean())
                    table.append(record)
    return pd.DataFrame(a), pd.DataFrame(b)


def guard_ablation(rows, forecasts):
    """Hold the issued kernel and its historical controller fixed, remove only the envelope."""
    low = rows.input_mode.eq("pci_fallback") & rows.pci_standard_t.lt(rows.tau_crit)
    d = rows[low & rows.target_pci_standard_t1.notna()]
    old, new = (forecasts[key].loc[d.index] for key in ("v3", "v3_1"))
    spread = new.pci_persistence_radius*new.ood_widen_factor
    records = []
    for name, lo, hi in [
        ("v3", old.pci_standard_conformal_lo, old.pci_standard_conformal_hi),
        ("kernel", new.pci_kernel_lo, new.pci_kernel_hi),
        ("persistence", (d.pci_standard_t-spread).clip(0, 100), (d.pci_standard_t+spread).clip(0, 100)),
        ("envelope", new.pci_standard_conformal_lo, new.pci_standard_conformal_hi),
    ]:
        hits = d.target_pci_standard_t1.between(lo, hi)
        records.append(dict(model=name, n=len(d), blocks=d.spatial_block_id.nunique(), hits=hits.sum(),
                            coverage=hits.mean(), width=(hi-lo).mean(),
                            winkler=winkler_score(d.target_pci_standard_t1, lo, hi).mean()))
    return pd.DataFrame(records)


def bootstrap_pairs(blocks, pairs, *, resamples=2000, seed=42):
    """Paired cluster bootstrap of row means, with a two-sided centered-null test."""
    ids, unique = pd.factorize(blocks, sort=True)
    n = len(unique)
    if n == 0 or (ids < 0).any():
        raise ValueError("Need complete spatial blocks")
    count = np.bincount(ids)
    rng = np.random.default_rng(seed)
    weights = rng.multinomial(n, np.ones(n)/n, size=resamples)
    size = weights @ count
    result = []
    for metric, (old, new) in pairs.items():
        delta = np.asarray(new, float)-np.asarray(old, float)
        if not np.isfinite(delta).all() or len(delta) != len(ids):
            raise ValueError("Unpaired or incomplete bootstrap")
        diff = delta.mean()
        sampled = (weights @ np.bincount(ids, weights=delta))/size
        lo, hi = np.quantile(sampled, [.025, .975])
        p = (1+np.sum(abs(sampled-diff) >= abs(diff)))/(resamples+1) if n > 1 else np.nan
        result.append(dict(metric=metric, reference="v3", model="v3_1", n=len(ids), blocks=n,
                           block_km=1, delta=diff, ci_low=lo if n > 1 else np.nan, ci_high=hi if n > 1 else np.nan,
                           paired_p_value=p, seed=seed, resamples=resamples))
    return result


def bootstrap_comparison(rows, forecasts, loro, cfg=CFG):
    old, new = forecasts["v3"], forecasts["v3_1"]
    risk = (rows.target_pci_standard_t1 < 90).to_numpy(float)
    low = (rows.input_mode.eq("pci_fallback") & rows.pci_standard_t.lt(rows.tau_crit)).to_numpy()
    results = []
    for label, group, mask in [(PCI, "all", np.ones(len(rows), bool)), (PCI, "low_fallback", low),
                               ("joint_5", "full_5", None), ("pqi", "full_5", None)]:
        valid, before = interval_losses(rows, old, label)
        _, after = interval_losses(rows, new, label)
        use = valid if mask is None else valid & mask
        if not use.any():
            continue
        if label == PCI and group == "all":
            for frame, scores in [(old, before), (new, after)]:
                scores.update(probability_losses(risk, frame.pci_standard_prob_lt90_cdf.to_numpy()))
            y = rows.target_pci_standard_t1.to_numpy()
            before["loro_mae"] = abs(loro.v3_prediction.to_numpy()-y)
            after["loro_mae"] = abs(loro.prediction.to_numpy()-y)
        pairs = {k: (before[k][use], after[k][use]) for k in before
                 if k not in ["miss_down", "miss_up", "full_width"] and not (k == "pci_width" and label == PCI)}
        records = bootstrap_pairs(rows.spatial_block_id[use], pairs,
                                  resamples=cfg["bootstrap_resamples"], seed=cfg["seed"])
        results.extend(dict(indicator=label, stratum=group, **r) for r in records)
    return pd.DataFrame(results)


def pqi_comparison(rows, predictions, ensembles, cfg=CFG):
    records = []
    use = (rows.input_mode.eq("full_5") & rows.target_pqi_t1.notna()).to_numpy()
    y = rows.target_pqi_t1.to_numpy(float)[use]
    samples = cfg["copula"]["samples"]
    ranks = (np.arange(samples)+.5)/samples
    indices = np.flatnonzero(use)
    for name, frame in predictions.items():
        grid = cfg["quantile_grid"]
        q = frame[[qname("pqi", t) for t in grid]].to_numpy()[use]
        lo, hi = q[:, grid.index(.1)], q[:, grid.index(.9)]
        if not np.isfinite(q).all() or (np.diff(q, axis=1) < -1e-10).any():
            raise ValueError("Incomplete or crossing PQI distribution")
        crps = np.empty(len(y))
        for start in range(0, len(y), 256):
            sl = slice(start, start+256)
            # v3 published a flat-ended piecewise linear quantile function.
            draws = (np.array([np.interp(ranks, grid, knots) for knots in q[sl]])
                     if name == "v3_comonotonic" else ensembles[name][indices[sl]])
            crps[sl] = empirical_crps(draws, y[sl])
        records.append(dict(model=name, n=len(y), samples=samples, crps=crps.mean(),
                            crps_grid=quantile_crps(y, q, grid).mean(),
                            coverage=((lo <= y) & (y <= hi)).mean(), width=(hi-lo).mean(),
                            winkler=winkler_score(y, lo, hi).mean(), mean_bias=(frame.pqi_mean_forecast.to_numpy()[use]-y).mean(),
                            brier=((frame.pqi_prob_lt90_cdf.to_numpy()[use]-(y < 90))**2).mean()))
    return pd.DataFrame(records)


def loro_comparison(rows, predictions):
    records = []
    for name, col in [("Persistence", "pci_standard_t"), ("v3", "v3_prediction"), ("ThreeState-K1", "k1_median_forecast"),
                      ("ThreeState-K1+K2abcd", "k2_median_forecast"), ("v3_1", "prediction")]:
        errors = predictions[col]-rows.target_pci_standard_t1
        if errors.isna().any():
            raise ValueError("Incomplete cross-route predictions")
        local = []
        for route, idx in rows.groupby("route_id").groups.items():
            e = errors.loc[idx].to_numpy()
            local.append(dict(model=name, route_id=route, n=len(e), mae=abs(e).mean(), rmse=np.sqrt((e*e).mean())))
        records.extend(local)
        records.append(dict(model=name, route_id="micro", n=len(errors),
                            mae=abs(errors).mean(), rmse=np.sqrt((errors**2).mean())))
        records.append(dict(model=name, route_id="macro", n=len(local),
                            **pd.DataFrame(local)[["mae", "rmse"]].mean().to_dict()))
    return pd.DataFrame(records)


def compare_to_release(rows, predictions, loro, copulas, reference, reference_loro, ensembles, cfg=CFG):
    def align(source):
        if not source.panel_row_id.is_unique or set(source.panel_row_id) != set(rows.index):
            raise ValueError("Reference population mismatch")
        result = source.set_index("panel_row_id").loc[rows.index]
        for name in ["segment_id", "route_id", "target_pci_standard_t1", "input_mode", "pci_standard_t"]:
            np.testing.assert_array_equal(rows[name], result[name])
        return result

    old = align(reference)
    paired = loro.assign(v3_prediction=align(reference_loro).prediction)
    for frame in [paired, predictions, *copulas.values()]:
        if not frame.index.equals(rows.index):
            raise ValueError("Prediction ordering changed")
    forecasts = {"v3": old, "v3_1": predictions}
    known, post = tracks(rows, forecasts)
    control = predictions.assign(pci_standard_conformal_lo=predictions.pci_equal_block_lo,
                                 pci_standard_conformal_hi=predictions.pci_equal_block_hi)
    equal, _ = tracks(rows, {"equal_blocks": control})
    diagnostic = pd.concat([equal, known[known.model.eq("v3_1")].assign(model="network_units")])
    return {"known_stratum_coverage": known, "posthoc_outcome_diagnostics": post,
            "aci_weight_ablation": diagnostic[diagnostic.indicator.eq(PCI)],
            "low_fallback_ablation": guard_ablation(rows, forecasts),
            "probability_scores": risk_metrics(rows, forecasts),
            "pqi_copula_comparison": pqi_comparison(rows, {"v3_comonotonic": old, **copulas}, ensembles, cfg),
            "loro_comparison": loro_comparison(rows, paired),
            "bootstrap": bootstrap_comparison(rows, forecasts, paired, cfg)}


def _table(frame, columns):
    lines = ["| " + " | ".join(columns) + " |", "|"+"---|"*len(columns)]
    for row in frame[columns].itertuples(index=False, name=None):
        lines.append("| "+" | ".join("—" if pd.isna(x) else f"{x:.6f}" if isinstance(x, float)
                                      else str(x) for x in row)+" |")
    return "\n".join(lines)


def acceptance(tables, operations, cfg=CFG):
    coverage = tables["known_stratum_coverage"]
    risk = tables["probability_scores"].query("mode == 'all' and variant == 'cdf'").set_index("model")
    loro = tables["loro_comparison"].pivot(index="route_id", columns="model", values="mae")
    routes = loro.drop(index=["macro", "micro"])
    widths = coverage.query("indicator == 'joint_5' and stratum == 'full_5'").set_index("model")
    overall = coverage.query("indicator == 'pci_standard' and stratum == 'all' and model == 'v3_1'").iloc[0]
    low = coverage[(coverage.indicator == PCI) & (coverage.stratum == "pci_fallback & PCI_t < tau")
                   & (coverage.model == "v3_1")].iloc[0]
    reduction = 1-widths.loc["v3_1", "pci_width"]/widths.loc["v3", "pci_width"]
    wins = int((routes.v3_1 < routes.Persistence).sum())
    unseen = operations.route_mode_hist_support.eq(0)
    rule = cfg["acceptance"]
    target, tol = 1-cfg["cqr"]["alpha"], rule["pci_coverage_tolerance"]
    checks = dict(pci_coverage=bool(target-tol <= overall.coverage <= target+tol),
                  low_fallback=bool(low.coverage >= rule["low_fallback_min"]),
                  joint_coverage=bool(widths.loc["v3_1", "coverage"] >= rule["joint_min"]),
                  no_full_width=bool(widths.loc["v3_1", "pci_full_width_n"] == 0),
                  joint_width=bool(reduction >= rule["joint_width_reduction_min"]),
                  nonzero_risk=bool(risk.loc["v3_1", "zero_probability_misses"] == 0),
                  loro_route_wins=bool(wins/len(routes) >= rule["loro_win_fraction_min"]),
                  loro_macro=bool(loro.loc["macro", "v3_1"] < loro.loc["macro", "v3"]),
                  loro_micro=bool(loro.loc["micro", "v3_1"] < loro.loc["micro", "v3"]),
                  unseen_modes=bool(operations.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").equals(unseen)))
    for metric in ["brier", "log_loss", "ece"]:
        checks[metric] = bool(risk.loc["v3_1", metric] < risk.loc["v3", metric])
    return dict(checks=checks, passed=all(checks.values()), joint_pci_width_reduction=reduction,
                pci_coverage=overall.coverage, low_fallback_coverage=low.coverage, criteria=rule,
                joint_coverage=widths.loc["v3_1", "coverage"], p_zero_misses=int(risk.loc["v3_1", "zero_probability_misses"]),
                route_wins=wins, routes=len(routes), unseen_units=int(unseen.sum()),
                v3_route_wins=int((routes.v3 < routes.Persistence).sum()))


def report(tables, operations, summary, markov, external, lock, protected):
    known, post = tables["known_stratum_coverage"], tables["posthoc_outcome_diagnostics"]
    risk, boot = tables["probability_scores"], tables["bootstrap"]
    comparison = tables["loro_comparison"].pivot(index="route_id", columns="model", values="mae").reset_index()
    shown = known[known.indicator.eq(PCI) | (known.indicator.isin(["joint_5", "pqi"]) & known.stratum.eq("full_5"))]
    outcomes = post[post.indicator.eq(PCI)]
    control = tables["aci_weight_ablation"]
    control = control[control.stratum.isin(["all", "pci_fallback & PCI_t < tau"])]
    overall = shown[(shown.stratum == "all") & (shown.model == "v3_1")].iloc[0]
    old = shown[(shown.stratum == "all") & (shown.model == "v3")].iloc[0]
    fallback = risk[(risk.model == "v3") & (risk["mode"] == "pci_fallback")].iloc[0]
    checks = "、".join(k for k, passed in summary["checks"].items() if not passed) or "无"
    unseen = operations[operations.ood_warning_level != "NORMAL"].groupby(
        ["route_id", "input_mode", "ood_warning_level"], as_index=False).agg(
            n=("segment_id", "size"), support=("route_mode_hist_support", "first"),
            W1=("ood_distance", "first"), energy=("energy_distance", "first"))
    years = sorted(markov.target_year.unique())
    medium = markov[markov.scenario.eq("medium") & markov.target_year.isin([years[0], years[-1]])]
    core = protected["core"]["manifests"]
    return f"""# Phase B · 年度路况分布预测与五年删失敏感性

主模型为 ThreeState-K1-POT，主合成采用 {lock['copula']}。2024→2025 已在前序研究解封，本次比较为
`exploratory_post_unsealing`。训练、幅度尾部、概率映射、Copula、共形校准、OOD 参考、嵌套留一路和
马尔可夫转移均只用截至 {lock['cutoff']} 年的结果。2025 运营快照仅供起报，未将该年的跃迁标签用于重训。
预测标记为 `model_prediction`、`advisory_only=True`，年度截断不证明原始资料当时已实际入档。

**未通过的预设数值检查**　{checks}。判据见 [acceptance.json](acceptance.json)。联合区间 PCI 平均宽度相对 v3
下降 {summary['joint_pci_width_reduction']:.2%}。逐路线 MAE 严格低于持续性的路线从
{summary['v3_route_wins']}/{summary['routes']} 变为 {summary['route_wins']}/{summary['routes']}，相等不计胜。
总体 PCI 覆盖 {overall.hits:,}/{overall.n:,}（{overall.coverage:.4%}），验收带为 77.5% 至 82.5%，按未舍入数值判断。
相对 v3，平均宽度变化 {overall.width-old.width:+.4f} 分，Winkler 变化 {overall.winkler-old.winkler:+.4f} 分，二者越低越好。

## 1　预测时可知的分层

低分按起报年 PCI 与本行阈值判定。全量 PCI 包含所有有 PCI 标签的样本，联合指标只评价五项次年实测齐全的单元。
宽度和 Winkler 使用原始分值单位。联合 width 是五项均宽，pci_width 单列 PCI 宽度，联合 Winkler 用均宽加
10 倍最大越界距离，仅作描述。分层全表见 [known_stratum_coverage.csv](known_stratum_coverage.csv)。

{_table(shown, ["model", "indicator", "stratum", "n", "blocks", "hits", "coverage", "width", "pci_width", "winkler", "pci_full_width_n"])}

### 历史 ACI 反馈口径复核

首次冻结使用等公里块反馈。评分后核查历史抽样发现，整块切分使各路线及模式的入样比例不同。
本次保留首次算法为 equal_blocks 对照，另按历史年度全网单元口径复算 network_units。两者使用相同
的训练折、核、名义水平与更新步长。复算不把 2025 结果送入任何模型或控制器。该变更发生在首次评分后，
两个版本的比较均需在新的年度或外部路网上验证。逐层对照见 [aci_weight_ablation.csv](aci_weight_ablation.csv)。

{_table(control, ["model", "stratum", "n", "hits", "coverage", "width", "winkler"])}

### 低分降级组的覆盖与代价

下表固定同一批已知低分单元和已拟合的历史校准器，分解最终区间。kernel 为核加权 CQR，
persistence 以基准 PCI 为中心、用同一组核权重校准绝对变化量。envelope 取覆盖两者的最小闭区间。
多覆盖的单元伴随区间扩宽，不能把全部增益归因于核加权。见 [low_fallback_ablation.csv](low_fallback_ablation.csv)。

{_table(tables["low_fallback_ablation"], ["model", "n", "blocks", "hits", "coverage", "width", "winkler"])}

## 2　事后结果诊断

以下按次年结果或实测变化量筛选，只描述失效模式。不能将这两组覆盖解释为推断时的条件覆盖。
完整结果见 [posthoc_outcome_diagnostics.csv](posthoc_outcome_diagnostics.csv)。

{_table(outcomes, ["model", "stratum", "n", "hits", "coverage", "miss_down", "miss_up"])}

## 3　概率与尾部

{_table(risk, ["model", "variant", "mode", "n", "positives", "zero_probability", "zero_probability_misses", "mean_risk", "brier", "log_loss", "ece"])}

下降和回升幅度的十分位之间作单调 PCHIP，零至首十分位线性连接。超过 q90 时按标准化超额估计 GPD 形状，
约束在 [0,0.25]，样本不足取指数极限。尺度为 (q90−q75)/ln(2.5) 与配置下限的较大者。严格小于阈值的概率
保留零变化点质量。稀疏幅度按方向以 n/(n+50) 收缩至经验分位，若幅度恒定则直接使用经验分布。
[branches.csv](branches.csv) 区分理论收缩权重、实际树权重和尾部样本量。
raw 是尾部模型，platt 是独立 prob 空间块上的正斜率对数赔率校准。五指标模式按早期前推 prob 对数损失估计历史发生率的混合权重。
降级模式用截至起报年的历史前推 prob 分数校准，正则系数 {lock['config']['tail']['fallback_logit_penalty']:g}，把个体校准概率视为 {lock['config']['tail']['kappa_0']:g} 个先验样本的均值，再与本路线降级组历史 prob 事件数合并。未见路线沿用合并映射。此法会减小同一路线内的风险差异。
仅 PCI 或未见路线与模式组合标为 coarse_screening_and_inspection_trigger，用于初筛及触发补测。其余五指标行标为 full_5_decision_grade。
ECE 使用十个等宽分箱，对数损失统一按 1e−12 裁剪。
v3 参照只取其 selection_lock 选定模型，同一行只计一次。
v3 降级组的 {int(fallback.zero_probability):,} 是全部零概率样本，其中实际低于阈值的为
{int(fallback.zero_probability_misses):,} 行。须区分尾部模型相对旧版的改进和在新尾部上再校准的增益。

## 4　区间与 PQI

每个区块年度以 1/n 分摊单元质量，乘年度衰减、基准分距阈值的高斯核、预测退化风险核和跨模式借用系数。
同一 1 km 块跨年合并计算有效块数，预测时排除自己的历史块。按两侧局部尺度对齐残差，满分三态使用
[q20,100]。以 1/有效块数修正目标概率，有限秩饱和时取局部最大值并逐行标记。基准低分的降级单元同时
包含同核校准的持续性区间，独立列出附加半径。ACI 只在完整的前期年度结束后更新。
对每一历史年度，按路线及输入模式分层，将实际发出区间的失覆盖率乘该层在当年有支持总体中的单元占比，
合计得到 e，更新 α ← clip(α + η·(α₀ − e), 0.01, 0.49)。见 [aci_history.csv](aci_history.csv)
与 [rolling_validation.csv](rolling_validation.csv)。前者按年度总体组成加权，后者直接报告留出样本。
联合框对五项双侧学生化分数取最大值，使用全体完整块的时间加权分位数，单独设置保守的起始错误率，
不对单项逆 CDF 作乘法放大。权重与时间漂移会破坏可交换性，实际覆盖不能外推为分布无关保证。

{_table(tables["pqi_copula_comparison"], ["model", "n", "crps", "crps_grid", "coverage", "width", "winkler", "mean_bias", "brier"])}

在历史 prob 五项齐全的 {lock['pit_rows']:,} 行，按中点 PIT 排秩、正态化并用 Ledoit–Wolf 收缩相关矩阵。
同一组边际下用 {lock['samples']:,} 个对偶样本比较独立边际、Gaussian、Student-t 和同秩传播，另列已归档 v3 同秩结果。
crps 为等权样本的精确经验 CRPS。v3 只发布了分位网格，按其线性插值、常值端尾在同样数量的中点秩上重建。
crps_grid 另对全部方法按同一公开网格计算两倍 pinball 的梯形积分。表中区间均为原始 q10–q90。
主结果另有边际共形 PQI 区间。JTG 5210—2018 第 7.4.3 条及表 7.4.3（本地核验文本第 596–628 行）
规定高速和一级沥青的 PCI、RQI、RDI、PBI、SRI 权重依次为 0.35、0.30、0.15、0.10、0.10。
原表允许 SRI 与 PWI 二选一，PBI 独立。需求中的 RQI 0.40、SRI 或 PBI 0.10 已另列为可选研究情景，
不归入标准主结果。降级行不输出 PQI。K1 均值沿用条件均方误差头，PQI 均值来自逐抽样合成。

## 5　跨路线与运营分布偏移

{_table(comparison, ["route_id", "Persistence", "v3", "ThreeState-K1", "ThreeState-K1+K2abcd", "v3_1"])}

每个外层目标路线均从全部历史拟合中移除。内层再去掉一个供体，以更早年度重训，逐折重建 K2c/d。
门控按满分、专家预测方向、上期变化与邻近差异分组，最小化供体路线等权 MAE，按独立块数与
目标协变量偏移向持续性收缩。门控与常规同路预测分开评价。只有一条路线时 LORO 无供体，保留持续性。
[donor_gate.csv](donor_gate.csv) 列出供体和年度界限。

{_table(unseen, ["route_id", "input_mode", "ood_warning_level", "n", "support", "W1", "energy"])}

共 {len(operations):,} 行运营预测。支持数取历史 prob 与 interval 中的路线模式行数。W1 为历史标准化协变量及
缺失指示的平均一维 Wasserstein 距离，Energy 为多变量能量距离。阈值由历史路线、模式、年度组的 95 分位数
乘配置系数获得。未见组合单独告警并保守扩宽。外部合成面板含 {external['routes']} 条路线、{external['rows']}
个待预测单元，另有 {external['single_route_rows']} 行单路线验证。将本地冻结模型直接迁移到合成网络，
未见路线模式告警 {external['frozen_transfer']['unseen_route_modes']} 行，合成 PQI
{external['frozen_transfer']['pqi_forecasts']} 行。合成验证只检验接口、可用性和数值行为。

## 6　配对不确定性

{_table(boot, ["indicator", "stratum", "metric", "blocks", "delta", "ci_low", "ci_high", "paired_p_value"])}

按路线与起点 1 km 块整体有放回重采样 {lock['bootstrap_resamples']:,} 次，共用索引，差值为 v3.1 减 v3。
微平均以抽中块的总行数为分母，95% 区间为百分位区间，双侧 p 值来自以观察差值为中心的零假设重采样
并加一修正。单块不报告显著性。小样本和相邻块依赖限制解释，未作多重比较校正。

## 7　五年马尔可夫敏感性

{_table(medium, ["method", "target_year", "units", "at_risk_n", "retained_n", "ess", "max_weight", "pci_mean", "warning_rate", "warning_lane_km"])}

中增长按年 3%，完整四种交通情景见 [markov_ipcw_sensitivity.csv](markov_ipcw_sensitivity.csv)。
固定历史起点名册，下一年无匹配、已有养护标注或纵横裂消失并同向条状修补新增或增长的跃迁按截止年删失。
疑似修补共 {int(markov.patch_windows.iloc[0]):,} 个窗口，仅用两端已检测记录。线索不证明实际施工。
将向好转移质量折回本档，按累计概率约束相邻状态的随机序，原档保留单元起始 PCI。主链各期均值上升共 {int(markov.rises.sum())} 次。
[无约束回放](unconstrained_replay.csv)独立保留原删失口径、可回升转移和无界暴露系数。
用路线、方向、车道、输入模式、等级、年度和原始 PCI 及状态作为协变量，
按空间块交叉拟合留存倾向与结局模型，比较原始、稳定 IPCW、95/99 分位缩尾及
m(X) + R/π(X)·(Y−m(X)) 增广转移计数。出现负质量时先投影到非负域再平滑，记录被移除质量。
共同的路龄和重车系数用带路线固定截距的 L-BFGS-B 非负拟合，分别为 {markov.beta_age.iloc[0]:.6f} 和 {markov.beta_heavy.iloc[0]:.6f}。
各方法分别估计转移计数和留块预警率。边界零系数表示情景可能相同，不能由此识别因果效应。
ESS 为拟合留存样本的权重有效量。逐年包络是删失假设的敏感性范围，受条件独立删失和正值性假设限制，
不代表置信区间、养护因果效果或 2030 年实测。

## 8　复现与隔离

9 份 F0 清单合计 {sum(v['checked'] for v in core.values())} 个登记项、{len(protected['frontend'])} 个前端文件及
附加交付清单已核验。先写入 [selection_lock.json](selection_lock.json) 固定方法、参数及无标签预测哈希，
再以行键核对原始标签和已发布对照。使用 Agent 环境运行
`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl environments/agent/.venv/bin/python -B scripts/prediction_v3_1/run_pred_v3_1_experiments.py --verify-replay --out "$(mktemp -d /private/tmp/roadkg-b.XXXXXX)"`，
独立重建结果后逐文件对比 SHA-256。最终复现状态、代码与数据版本见 [manifest.json](manifest.json)。
"""
