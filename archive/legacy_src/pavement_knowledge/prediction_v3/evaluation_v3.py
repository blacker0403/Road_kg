"""Row-matched point, quantile, interval and low-score warning evaluation."""
import numpy as np
import pandas as pd
from sklearn.metrics import auc, average_precision_score, precision_recall_curve

from pavement_knowledge.prediction_v2.models_v2 import MAIN, PERSIST, PCI, SUBINDICES, INDICES
from pavement_knowledge.prediction_v2.panel_v2 import GY
from . import CFG
from .three_state_model import qname
from .asymmetric_cqr import weighted_quantile


def winkler_score(y, lo, hi, alpha=.20):
    return np.subtract(hi, lo) + (2/alpha)*np.maximum(0, np.maximum(np.subtract(lo, y), np.subtract(y, hi)))


def pinball_loss(y, q, tau):
    e = np.subtract(y, q)
    return np.maximum(tau*e, (tau-1)*e)


def quantile_crps(y, quantile_matrix, taus):
    """Trapezoid approximation of twice the integrated pinball, flat exterior quantiles."""
    grid = np.r_[0., taus, 1.]
    q = np.pad(quantile_matrix, ((0, 0), (1, 1)), mode="edge")
    return 2*np.trapezoid(pinball_loss(np.asarray(y)[:, None], q, grid), grid, axis=1)


def downside_upside_miss_rates(y, lo, hi):
    y = np.asarray(y)
    lower, upper = y < lo, y > hi
    if y.ndim == 2:
        lower, upper = lower.any(axis=1), upper.any(axis=1)
    return lower.mean(), upper.mean()


def cohorts(rows):
    yield "unified", np.ones(len(rows), bool)
    yield "full_5", rows.eval_target_full_5.to_numpy(bool)
    yield "pci_fallback", rows.input_mode.eq("pci_fallback").to_numpy(bool)


def align_v2(rows, v2, model):
    part = v2[v2.model == model].set_index("panel_row_id")
    assert part.index.is_unique
    ids = rows.panel_row_id
    assert ids.is_unique and len(ids) == len(part) and ids.isin(part.index).all()
    aligned = part.loc[ids]
    np.testing.assert_array_equal(aligned.index, ids)
    np.testing.assert_array_equal(aligned.target_pci_standard_t1, rows.target_pci_standard_t1)
    return aligned.set_axis(rows.index)


def persistence_intervals(history, rows, point):
    """Constant half-width, learned on past interval blocks, separately by mode."""
    out = {}
    for mode in ("full_5", "pci_fallback"):
        hist = history[history.input_mode == mode]
        use = rows.input_mode.eq(mode).to_numpy()
        indices = INDICES if mode == "full_5" else (PCI,)
        errors = {i: abs(hist[f"target_{i}_t1"]-hist[i+"_t"]).to_numpy(float) for i in indices}
        if mode == "full_5":
            errors["joint_5"] = np.max([errors[i] for i in SUBINDICES], axis=0)
        for label, error in errors.items():
            valid = error[np.isfinite(error)]
            radius = weighted_quantile(valid, np.ones(len(valid)), CFG["alpha"])
            suffix = "joint" if label == "joint_5" else "conformal"
            for i in SUBINDICES if label == "joint_5" else (label,):
                for sign, tail in [(-1, "lo"), (1, "hi")]:
                    column = out.setdefault(f"{i}_{suffix}_{tail}", np.full(len(rows), np.nan))
                    column[use] = np.clip(rows[i+"_t"].to_numpy(float)[use]+sign*radius, 0, 100)
    return pd.DataFrame(out, index=rows.index).join(point[[i+"_forecast" for i in INDICES]])


def point_metrics(rows, forecasts):
    result = []
    for mode, mask in cohorts(rows):
        for i in INDICES if mode == "full_5" else (PCI,):
            y = rows[f"target_{i}_t1"].to_numpy(float)[mask]
            for name, frame in forecasts.items():
                kinds = ["mean", "median"] if i+"_mean_forecast" in frame else ["released"]
                for kind in kinds:
                    col = i+"_forecast" if kind == "released" else f"{i}_{kind}_forecast"
                    err = frame[col].to_numpy()[mask]-y
                    assert np.isfinite(err).all()
                    result.append(dict(mode=mode, indicator=i, model=name, estimator=kind, n=len(y),
                                       mae=abs(err).mean(), rmse=np.sqrt((err**2).mean()), bias=err.mean()))
    return result


def quantile_metrics(rows, forecasts):
    records = []
    grid = CFG["quantile_grid"]
    for mode, mask in cohorts(rows):
        for i in INDICES if mode == "full_5" else (PCI,):
            y = rows[f"target_{i}_t1"].to_numpy(float)[mask]
            for name, pred in forecasts.items():
                if name == PERSIST:
                    continue
                row = dict(mode=mode, indicator=i, model=name, n=len(y))
                if name == MAIN:
                    for pct in (10, 90):
                        row[f"pinball_{pct}"] = pinball_loss(y, pred[f"{i}_raw_p{pct}"].to_numpy()[mask], pct/100).mean()
                else:
                    q = pred[[qname(i, t) for t in grid]].to_numpy()[mask]
                    assert np.isfinite(q).all() and (np.diff(q, axis=1) >= -1e-12).all()
                    row["crps_grid"] = quantile_crps(y, q, grid).mean()
                    for t in (.1, .5, .9):
                        row[f"pinball_{int(t*100)}"] = pinball_loss(y, q[:, grid.index(t)], t).mean()
                records.append(row)
    return records


def region(rows, pred, mask, label):
    indices, suffix = (SUBINDICES, "joint") if label == "joint_5" else ([label], "conformal")
    y = rows[[f"target_{i}_t1" for i in indices]].to_numpy(float)[mask]
    lo, hi = [pred[[f"{i}_{suffix}_{tail}" for i in indices]].to_numpy()[mask] for tail in ("lo", "hi")]
    assert np.isfinite(y+lo+hi).all() and (lo <= hi).all()
    return y, lo, hi


def interval_metrics(rows, pred):
    result = []
    pci = rows.target_pci_standard_t1.to_numpy(float)
    jumps = abs(pci-rows.pci_standard_t.to_numpy(float)) >= 2
    for mode, mask in cohorts(rows):
        if mode == "unified":
            continue
        low, jump = pci[mask] < 90, jumps[mask]
        marginal = []
        for label in (*INDICES, "joint_5") if mode == "full_5" else (PCI,):
            y, lo, hi = region(rows, pred, mask, label)
            down, up = downside_upside_miss_rates(y, lo, hi)
            hit = ((lo <= y) & (y <= hi)).all(axis=1)
            violation = np.maximum(0, np.maximum(lo-y, y-hi)).max(axis=1)
            score = (hi-lo).mean(axis=1) + 2/CFG["alpha"]*violation
            row = dict(mode=mode, indicator=label, n=len(y), coverage=hit.mean(), width=(hi-lo).mean(),
                       miss_down=down, miss_up=up, winkler=score.mean(),
                       low_n=low.sum(), coverage_pci_lt90=hit[low].mean() if low.any() else np.nan,
                       low_hit_n=hit[low].sum(), low_miss_down_n=(y[low] < lo[low]).any(axis=1).sum(),
                       jump_n=jump.sum(), coverage_abs_delta_ge2=hit[jump].mean() if jump.any() else np.nan,
                       mean_component_winkler=winkler_score(y, lo, hi).mean())
            result.append(row)
            if label in SUBINDICES:
                marginal.append(row["winkler"])
            if label == "joint_5":
                row["mean_marginal_winkler_5"] = np.mean(marginal)
                for j, i in enumerate(SUBINDICES):
                    row[i+"_joint_width"] = (hi[:, j]-lo[:, j]).mean()
                    row[i+"_joint_coverage"] = ((lo[:, j] <= y[:, j]) & (y[:, j] <= hi[:, j])).mean()
            if label in (PCI, "joint_5"):
                row["pci_full_width_n"] = ((lo[:, 0] == 0) & (hi[:, 0] == 100)).sum()
    return result


def equal_width_coverage_curve(rows, forecasts, reference, multipliers=(.4, .6, .8, 1., 1.2, 1.5, 2.)):
    """Match realized mean widths after clipping. Labels enter only the final hit check."""
    result = []
    for mode, mask in cohorts(rows):
        if mode == "unified":
            continue
        for label in ("joint_5", PCI) if mode == "full_5" else (PCI,):
            _, ref_lo, ref_hi = region(rows, forecasts[reference], mask, label)
            for name, pred in forecasts.items():
                y, lo, hi = region(rows, pred, mask, label)
                # Preserve boundary atoms under contraction. In particular a score of
                # 100 must not be excluded by bisection returning 1 minus epsilon.
                center = np.where(hi == 100, hi, np.where(lo == 0, lo, (lo+hi)/2))
                down, up = center-lo, hi-center
                if name == PERSIST:
                    cols = [i+"_t" for i in (SUBINDICES if label == "joint_5" else (PCI,))]
                    center = rows[cols].to_numpy(float)[mask]
                    down = up = np.ones_like(y)
                for multiplier in multipliers:
                    target = multiplier*(ref_hi-ref_lo).mean()
                    left, right = 0., 200.
                    for _ in range(36):
                        scale = (left+right)/2
                        a, b = np.maximum(0, center-scale*down), np.minimum(100, center+scale*up)
                        if (b-a).mean() < target:
                            left = scale
                        else:
                            right = scale
                    if name == reference and multiplier == 1.:
                        a, b, scale = lo, hi, 1.
                    assert np.isclose((b-a).mean(), target, atol=1e-6)
                    result.append(dict(mode=mode, indicator=label, model=name, n=len(y), multiplier=multiplier,
                                       scale=scale, target_width=target, width=(b-a).mean(),
                                       coverage=((a <= y) & (y <= b)).all(axis=1).mean()))
    return result


def risk_metrics(rows, forecasts, direct):
    records = []
    for mode in ("full_5", "pci_fallback"):
        for i in (PCI, "pqi") if mode == "full_5" else (PCI,):
            y = rows[f"target_{i}_t1"].to_numpy(float)
            mask = rows.input_mode.eq(mode).to_numpy() & np.isfinite(y)
            truth = y[mask] < 90
            sources = {"RiskWarningModel": direct[f"prob_{i}_lt90"]}
            sources.update({name+"_cdf": pred[i+"_prob_lt90_cdf"] for name, pred in forecasts.items()})
            for name, values in sources.items():
                p = values.to_numpy()[mask]
                assert np.isfinite(p).all() and ((0 <= p) & (p <= 1)).all()
                row = dict(mode=mode, indicator=i, model=name, n=len(p), positives=truth.sum(),
                           brier=((p-truth)**2).mean())
                if truth.any():
                    precision, recall, _ = precision_recall_curve(truth, p)
                    row.update(pr_auc=auc(recall, precision), average_precision=average_precision_score(truth, p))
                    ranked = truth[np.argsort(-p, kind="stable")]
                    for k in (5, 10):
                        row[f"recall_top_{k}pct"] = ranked[:int(np.ceil(k*len(p)/100))].sum()/truth.sum()
                records.append(row)
    return records


def sensitivity(rows, forecasts):
    summary, bootstrap = [], []
    assert not (rows.route_id.eq(GY) & rows.eval_only_equal_non100).any()
    y = rows.target_pci_standard_t1.to_numpy(float)
    names, errors, scores = [], [], []
    for name, pred in forecasts.items():
        for kind in (["released"] if name in (PERSIST, MAIN) else ["mean", "median"]):
            col = PCI+"_forecast" if kind == "released" else f"{PCI}_{kind}_forecast"
            names.append((name, kind))
            errors.append(pred[col].to_numpy()-y)
            scores.append(winkler_score(y, pred.pci_standard_conformal_lo, pred.pci_standard_conformal_hi))
    err, wink = np.column_stack(errors), np.column_stack(scores)
    for sample, keep in [("all", np.ones(len(y), bool)), ("exclude_guangyun", rows.route_id.ne(GY).to_numpy()),
                         ("exclude_equal_non100", ~rows.eval_only_equal_non100.to_numpy(bool))]:
        for mode, mask in cohorts(rows):
            use = keep & mask
            for j, (name, kind) in enumerate(names):
                summary.append(dict(sample=sample, mode=mode, model=name, estimator=kind, n=use.sum(),
                                    mae=abs(err[use, j]).mean(), rmse=np.sqrt((err[use, j]**2).mean()),
                                    winkler=wink[use, j].mean()))
        for km in (1, 5, 10):
            keys = rows.route_id+"_"+(rows.start_stake_m//(1000*km)).astype(str)
            ids, blocks = pd.factorize(keys[keep], sort=True)
            n = len(blocks)
            rng = np.random.default_rng(CFG["seed"])
            w = rng.multinomial(n, np.full(n, 1/n), size=CFG["bootstrap_resamples"]).astype(float)
            sizes = w @ np.bincount(ids)
            for metric, vals in [("mae", abs(err[keep])), ("rmse", err[keep]**2), ("winkler", wink[keep])]:
                sums = np.zeros((n, vals.shape[1]))
                np.add.at(sums, ids, vals)
                sampled, actual = (w @ sums)/sizes[:, None], vals.mean(axis=0)
                if metric == "rmse":
                    sampled, actual = np.sqrt(sampled), np.sqrt(actual)
                for ref in (MAIN, PERSIST):
                    r = names.index((ref, "released"))
                    for j, (name, kind) in enumerate(names):
                        if kind == "released" or (metric == "winkler" and kind == "mean"):
                            continue
                        low, high = np.quantile(sampled[:, j]-sampled[:, r], [.025, .975])
                        bootstrap.append(dict(sample=sample, metric=metric, block_km=km, blocks=n, model=name,
                                              estimator=kind if metric != "winkler" else "interval", reference=ref,
                                              delta=actual[j]-actual[r], ci_low=low, ci_high=high,
                                              seed=CFG["seed"], resamples=len(w)))
    return summary, bootstrap


def historical_selection(records, models):
    data = pd.DataFrame(records)
    assert set(data.as_of_year) == {2022, 2023}
    keep = ((data["mode"] == "full_5") & (data.indicator == "joint_5")) | (
        (data["mode"] == "pci_fallback") & (data.indicator == PCI))
    eligible_mode = ((data.calibration == "forward_pooled") & (data.gamma == 1.)) | (
        (data.calibration == "forward_nexcp_weighted") & data.gamma.isin(CFG["gammas"]))
    data = data[keep & eligible_mode & data.model.isin(models) & data.alpha_split.isin(CFG["alpha_splits"])]
    keys = ["model", "calibration", "alpha_split", "gamma"]
    assert not data.duplicated([*keys, "as_of_year", "mode"]).any()
    assert np.isfinite(data[["coverage", "winkler"]].to_numpy()).all()
    table = data.groupby(keys, as_index=False).agg(
        mean_coverage=("coverage", "mean"), mean_winkler=("winkler", "mean"), cells=("coverage", "size"))
    assert len(table) == len(models)*len(CFG["alpha_splits"])*(1+len(CFG["gammas"]))
    assert (table.cells == 4).all()
    table["shortfall"] = (.78-table.mean_coverage).clip(lower=0)
    table["eligible"] = table.shortfall == 0
    return table.sort_values(["shortfall", "mean_winkler", *keys])


def split_history(panel, year):
    history = panel[panel.after_eval_year <= year]
    parts = tuple(history[history.partition == label] for label in ("fit", "prob", "interval"))
    assert sum(map(len, parts)) == len(history) and all(len(p) for p in parts)
    blocks = [set(p.spatial_block_id) for p in parts]
    assert sum(map(len, blocks)) == len(set.union(*blocks))
    assert (history.after_eval_year == history.as_of_year+1).all()
    return parts


def write_report(lock, elapsed, n, integrity):
    import json
    from . import OUT

    def table(file, cols, **filters):
        df = pd.read_csv(OUT/f"{file}.csv")
        for key, value in dict(as_of_year=2024, **filters).items():
            df = df[df[key].isin(value if isinstance(value, list) else [value])]
        lines = ["| " + " | ".join(cols) + " |", "|" + "---|"*len(cols)]
        for row in df[cols].itertuples(index=False, name=None):
            lines.append("| " + " | ".join("—" if pd.isna(v) else f"{v:.5f}" if isinstance(v, float)
                                           else str(v) for v in row) + " |")
        return "\n".join(lines)

    report = f"""# Phase 2b · Prediction v3

2024→2025 已解封，以下比较为探索性研究。锁定 **{lock['model']}**，校准方式为
`{lock['calibration']}`，分位组合为 `{lock['alpha_split']}`，γ={lock['gamma']}。
历史平均覆盖 {lock['mean_coverage']:.5f}，平均 Winkler {lock['mean_winkler']:.5f}。
2022、2023 两个起点各取五项联合与降级 PCI，四格等权。16 个候选中，平均覆盖至少 0.78 的按
平均 Winkler 从低到高选取，若无达标者则先按覆盖缺口排序。读取 2024 起点标签前写入 selection_lock.json。
两模型共用锁定的校准方式和参数。各模型全部 12 个组合见 calibration_sensitivity.csv。

## 统一 PCI

{table("model_comparison", ["model", "estimator", "n", "mae", "rmse", "bias"], mode="unified")}

{table("quantile_scores", ["model", "pinball_10", "pinball_50", "pinball_90", "crps_grid"], mode="unified")}

{table("bootstrap", ["model", "metric", "estimator", "reference", "delta", "ci_low", "ci_high"], sample="all", block_km=1, estimator=["median", "interval"])}

forecast 为中位数别名。三态概率经留块温度缩放，均值由条件 RMSE 头组合，分位数由独立的条件分位数头组合，
二者共享状态概率，有限网格积分与 RMSE 均值可能有差异。幅度从零线性插值到首个十分位，最高十分位以上保持常数。
CDF 按严格小于 90 的分位函数原像长度计算。连续分支使用残差网格。PQI 由 JTG 5210—2018
权重逐列合成，分位传播及网格风险采用同秩假设，未估计跨指标依赖。降级行仅输出 PCI。
分位数在点质量处可相等。quantile_scores.csv 给出 pinball 和有限网格梯形 CRPS 近似，v2 无中位数和完整网格。

## 区间

{table("interval_comparison", ["mode", "indicator", "model", "n", "coverage", "width", "miss_down", "miss_up", "winkler", "pci_full_width_n"], indicator=["joint_5", PCI])}

### 五项联合区间中的各项平均宽度

{table("interval_comparison", ["model", *[i+"_joint_width" for i in SUBINDICES]], indicator="joint_5")}

上表在同一联合阈值下逐项计量。pci_full_width_n 统计 PCI 两端恰为 0 和 100 的行数。
降级 PCI 仅使用边际区间。联合区间中的 PCI 仍可能因有限的逆分位校正量与大局部尺度相乘而覆盖整个物理域。

### 低分和大幅变化样本

低分按次年实测 PCI < 90 筛选，大幅变化按实测 |ΔPCI| ≥ 2 筛选。两组可重叠，联合覆盖要求五项同时命中。

{table("interval_comparison", ["mode", "indicator", "model", "low_n", "low_hit_n", "coverage_pci_lt90", "low_miss_down_n", "jump_n", "coverage_abs_delta_ge2"], indicator=["joint_5", PCI])}

### 按主模型原始平均宽度匹配

{table("equal_width", ["mode", "indicator", "model", "width", "coverage"], multiplier=1.)}

三态满分且恢复概率为零的行使用 [q20,100]，只计算 (q20−y)/s⁻。其余行取非对称上下标准化
误差的最大值作为一个有符号分数。尺度按各侧至中位数的距离计算，PCI、RQI、RDI、PBI、SRI、PQI
的下限依次为 0.5、0.2、0.3、0.02、0.5、0.2。负校正允许收缩，交叉时取两端凸包并裁剪到物理域。

每个起点在历史 prob 完整五项行上拟合各指标的连续经验 CDF。并列值按样本数保留秩质量，
在中秩两侧作窄线性插值，半宽取 1/n 和最近相异分数间距四分之一中的较小值。外侧用可逆有理函数延伸。
在互斥的 interval 块上将五个分位取最大值，
按 80% 共形分位得到 u★，再经各自逆 CDF 还原五个校正量。边际区间直接取单项分数的 80% 共形分位。
按 γ^(t−1−s) 加权，附加质量 1 的正无穷。风险切点只取当期历史 prob 块。模式和风险两级要求
有效样本数及权重和均至少 25，额外细分基准 PCI 时均至少 80，且目标秩须落在有限质量内，否则回退。
固定分组且分数可交换的等权情形下，联合事件等价于五项变换后最大分位不超过 u★（凸包只扩大集合），
取 ceil((n+1)×0.8) 秩至少覆盖 80%。时间漂移、空间相关、跨起点模型变化和时间衰减下
没有无条件 80% 保证，须看实测覆盖。两侧可能在不同指标同时越界。
边际 Winkler 为宽度加 10 倍越界距离，另报五项边际均分。联合诊断用平均宽度加 10 倍最大越界，
不主张它是严格适当的多元评分。非对称区间仍按同一中心 80% Winkler 比较。
持续性半宽来自历史 interval 绝对误差的 80% 共形分位。等宽曲线以 v3 平均宽度为基准，
在裁剪后匹配平均宽度，持续性以基准值为中心，其他模型固定已触及的物理端点，内部区间按中点缩放。

## PCI 低于 90 预警

{table("risk_warning", ["mode", "model", "positives", "pr_auc", "brier", "recall_top_5pct", "recall_top_10pct"], indicator=PCI)}

PR-AUC 用梯形积分，另报 AP。相同概率按面板顺序稳定排序。风险分类器使用与 v2 相同的完整特征。

## 七路留一 PCI

{table("loro_comparison", ["model", "estimator", "route_id", "mae", "rmse"], route_id=["micro", "macro"])}

每折重算训练、校准和查询的跨路先验。bootstrap.csv 使用 1/5/10 km 配对整块重采样 2,000 次，
差值方向为 v3 减参照，报告百分位区间。广云可疑记录已由 v2 面板剔除，敏感性在剩余样本上再排除。
Full-5 点预测与联合覆盖要求次年五项均实测。PCI 预警只需次年 PCI 已测，因此分母可不同。
年度截断不代表已证实当时入档。2025 起点用截至 2025 年的标签重新拟合，{n} 行预测通过 pickle
回放（绝对容差 1e−7、相对容差 0）。运行至完整性复核耗时 {elapsed:.2f} 秒。
"""
    (OUT/"pred_v3_report.md").write_text(report)
    (OUT/"verification.json").write_text(json.dumps(dict(**integrity, seconds=elapsed, operational_rows=n,
                                                       replay_atol=1e-7, replay_rtol=0), indent=2))
