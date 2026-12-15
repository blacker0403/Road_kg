"""Reproduce F0 using only archived forecasts, their panels and the two raw workbooks."""

import json
from pathlib import Path

import pandas as pd
import yaml

from pavement_knowledge.audits import f0_diagnostics as f0
from pavement_knowledge.audits.manifest_guard import (
    MARKOV, PROTECTED, S3, S4, sha256, verify_all_protected_manifests,
)

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results/research/design_audit_f0"
PANEL = Path("data/prediction/asphalt_panel_v1.parquet")
TRAJ = Path(S4).parent / "segment_trajectories_2020_2025.parquet"
TEST = Path(S3).parent / "test_predictions.parquet"
MC = Path(MARKOV).parent / "validation_predictions.parquet"
CONFIG = Path("configs/prediction/markov_5yr_v1.yaml")


def report(summary):
    raw = summary["duplicates"]
    lines = [
        "# F0｜路面性能预测的基线、删失与预警审计",
        "",
        "本次事后诊断只重评冻结预测。唯一新拟合的模型用于估计留存概率。"
        "以下差值均为模型减持续性，误差越小越好。主要发现是，一年 PCI 的大误差有所收敛，"
        "平均绝对误差的优势受样本构成影响。五年结果随指标和路线权重而变。低分预警需单独评价。",
        "",
        "## 1　广云跨年同值及一年预测敏感性",
        "",
        f"七条路线逐对核查 2020—2025 年的同一单元。广云 2020、2025 年匹配 {raw['raw_matched']:,} 个，"
        f"其中 {raw['trajectory_non100']} 个规范 PCI 相同且低于 100。原表按路线、路面类型、方向、车道和起终桩号对齐，"
        f"AP 列同分位置与轨迹一致。其中 {raw['raw_r_an_exact']} 个的 R–AN 共 23 列病害与修补值逐格相同"
        f"（空白与零分开）。若含满分，向量相同共 {raw['raw_r_an_exact_including_full_marks']} 个。",
        "",
        "|评定年|工作表|创建者|创建时间（UTC）|修改时间（UTC）|",
        "|---|---|---|---|---|",
    ]
    for year, meta in raw["workbooks"].items():
        lines.append(f"|{year}|{meta['sheet_title']}|{meta['creator']}|{meta['created']}|{meta['modified']}|")
    lines += [
        "",
        "原表前五行为表头，C 列记载评定年份，未见独立检测日期列。文件时间来自 docProps/core.xml，"
        "不能据此确定检测时间或同值成因。建议比对原始检测记录和导出日志。河惠莞缺 2020 年，相关组合保留空均差。",
        "",
        "|统一 PCI 样本|单元数|持续性 MAE|M3 MAE|M3 差值|Hybrid RMSE|",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, group in zip(("全部", "剔除广云", "剔除全网跨年同分"), summary["sensitivity"]):
        lines.append(f"|{name}|{group['n']:,}|{group['persistence']:.4f}|{group['m3']:.4f}|"
                     f"{group['m3'] - group['persistence']:+.4f}|{group['hybrid_rmse']:.4f}|")
    lines += [
        "",
        f"第三组按全网 2020 与 2025 年非满分 PCI 相同剔除 {sum(raw['exact_by_route'].values())} 个单元，"
        "含两条云罗路线各 1 个。此分组使用终点信息，仅作敏感性分析。两次剔除后 M3 的 MAE 排序均反转。",
        "",
        "## 2　与持续性基线配对比较",
        "",
        "按路线和原 1 km 桩号块整数分桶，方向与车道随块共同抽取。每次有放回抽取原块数，"
        "在相同行上重算两方的微平均及差值。下表为 2,000 次配对重采样的 95% 百分位区间（种子 42）。"
        "宏平均先分路线计算指标再等权平均，胜场按严格小于计。各区间未校正多重比较。",
        "",
        "|一年统一 PCI，M3 相对持续性|块数|ΔMAE [95% CI]|ΔRMSE [95% CI]|",
        "|---|---:|---:|---:|",
    ]
    for r in summary["m3_multiscale"]:
        lines.append(f"|{r['block_km']} km|{r['blocks']}|{interval(r, 'mae')}|{interval(r, 'rmse')}|")
    m = summary["m3_multiscale"][0]
    lines += [
        "",
        f"M3 的七路宏平均 MAE 为 {m['model_macro_mae']:.4f}，持续性为 {m['persistence_macro_mae']:.4f}。"
        f"M3 在 {m['route_wins_mae']}/7 条路线的 MAE、{m['route_wins_rmse']}/7 条路线的 RMSE 更小。"
        "三种块长下 MAE 差值区间均跨零，RMSE 差值区间均低于零。",
        "",
        "五年持续性将全部概率赋给起点状态，连续预测直接沿用起点评分。按原配置的含下界分档，"
        "PCI、PQI、SRI 分别为 7、6、5 态。点质量 RPS 为状态序号绝对差除以状态数减一。"
        "逐行匹配 MC-3，A1—A3 按起报折统计，A3 的锚定匹配队列单列。实验 B 按留出路线合并，"
        "河惠莞从 2021 年起报，只能评至第 4 年。下表为第 5 年，区间采用 1 km 块。",
        "",
        "|指标|单元数|持续性 RPS|MC-3 RPS|ΔRPS [95% CI]|持续性 MAE|MC-3 MAE|",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for i, label in [(f0.PCI, "PCI"), ("pqi", "PQI"), ("sri", "SRI")]:
        r = summary["b5"][i]
        lines.append(f"|{label}|{r['n']:,}|{r['persistence_rps']:.4f}|{r['model_rps']:.4f}|"
                     f"{interval(r, 'rps')}|{r['persistence_mae']:.4f}|{r['model_mae']:.4f}|")
    b, ex = summary["b5"][f0.PCI], summary["b5_no_guangyun"]
    rates = summary["retention_5y"]
    annual = summary["annual_natural"]
    high, low, all_rows = rates["pci_ge90"], rates["pci_lt90"], rates["all"]
    uw, w, cap = (summary["ipcw"][k] for k in ("unweighted", "ipcw", "ipcw_p99"))
    lines += [
        "",
        f"剔除广云后 PCI 微平均 ΔRPS 仍为 {interval(ex, 'rps')}。六路等权时排序改变，"
        f"MC-3 为 {b['model_macro_rps']:.4f}，持续性为 {b['persistence_macro_rps']:.4f}，"
        f"MC-3 在 {b['route_wins_rps']}/6 条路线胜出。五年微平均优势限于 PQI、SRI，不能推广到全部指标。",
        "",
        "## 3　五年队列的选择偏差",
        "",
        "各起报年从当年实测名册出发，逐年检查连续跃迁。首次缺测、养护标记或标记未知即退出，"
        "分别计数。单有终点观测不能保证入组。自然组要求沿途各年自然演变标记均为真。",
        "",
        f"合并五个年度的相邻跃迁，标为自然演变的 {annual['natural_n']:,} 条中，"
        f"{annual['jump_gt2_n']:,} 条 PCI 上升超过 2 分（{annual['jump_gt2_rate']:.2%}）。"
        f"起点低于 90 的 {annual['natural_low_n']:,} 条中，{annual['recovered_n']:,} 条次年回到 90 及以上"
        f"（{annual['recovery_rate']:.2%}）。同一单元可贡献多个年度，两个事件可重叠。",
        "",
        f"2020 年 {all_rows['baseline_n']:,} 个单元中，{int(all_rows['maintenance_n']):,} 个因养护标记退出，"
        f"留存 {all_rows['retained_n']:,} 个（{all_rows['retention_rate']:.2%}），逐单元及终点评分与实验 B 一致。"
        f"基准 PCI ≥ 90 留存 {high['retained_n']:,}/{high['baseline_n']:,}（{high['retention_rate']:.2%}），"
        f"低于 90 仅留存 {low['retained_n']}/{low['baseline_n']}（{low['retention_rate']:.2%}）。"
        f"后者有 {int(low['recovered_n'])} 个回到 90 及以上。自然组有 {int(all_rows['jump_gt2_n'])} 个"
        f"五年净升幅超过 2 分（{all_rows['jump_gt2_rate']:.2%}）。记录缺漏、检测波动等均有可能，不能据此确认施工或因果效果。",
        "",
        "以 2020 年路线、方向、车道、输入模式、标准化 PCI 和低于 90 的标记拟合 L2 逻辑回归（C=1），"
        "留存者权重取五年留存概率的倒数。年度可见性不保证当时实际入档。"
        f"权重最小值、中位数、P99、最大值依次为 {w['weight_min']:.3f}、{w['weight_median']:.3f}、"
        f"{w['weight_p99']:.3f}、{w['weight_max']:.3f}。上截 {int(cap['truncated_n'])} 个权重后，"
        f"有效样本量从 {w['ess']:.1f} 增至 {cap['ess']:.1f}。",
        "",
        f"留存样本末年 PCI 低于 90 的比例为 {uw['warning_rate']:.2%}，IPCW 加权为 {w['warning_rate']:.2%}，"
        f"P99 截断后为 {cap['warning_rate']:.2%}。低分组留存稀少，估计依赖模型设定、正留存概率和给定协变量后独立删失等假设，"
        "只用于说明选择偏差的敏感程度。",
        "",
        "## 4　预警召回与区间覆盖",
        "",
        "Hybrid 按严格低于 90 预警。工作量为需复核单元占可评分单元的比例。分母为零时相应指标留空。"
        "统一 PCI 含 1 条五项输入齐全但次年目标不全的记录，Full-5 要求目标齐全。降级模式不输出 PQI。",
        "",
        "|范围|判据|命中/实测低分|召回率|精确率|F1|工作量|",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in summary["hybrid_warnings"]:
        label = "PQI" if r["indicator"] == "pqi" else "PCI"
        rule = "点值" if r["method"] == "point" else "区间下界"
        lines.append(f"|{r['mode']} {label}|{rule}|{r['tp']:.0f}/{r['positives']:.0f}|{r['recall']:.2%}|"
                     f"{r['precision']:.2%}|{r['f1']:.3f}|{r['workload']:.2%}|")
    tail, joint = summary["hybrid_tail"], summary["hybrid_joint"]
    lines += [
        "",
        f"Hybrid 的标称 80% PCI 区间在统一样本覆盖 {tail['coverage']:.2%}，"
        f"实际 PCI 低于 90 时为 {tail['coverage_pci_lt90']:.2%}，"
        f"年度绝对变化至少 2 分时为 {tail['coverage_abs_delta_ge2']:.2%}。"
        f"Full-5 五个分项同时落入各自闭区间的比例为 {joint['covered_n']:,.0f}/{joint['n']:,}"
        f"（{joint['coverage']:.2%}）。单项边际覆盖不能保证低分组或联合覆盖。"
        "下界筛查可提高召回，但降级车道约半数需复核，部署前应结合可用复核能力独立验证。",
        "",
        "## 复核信息",
        "",
        "九份保护清单在运行前后均通过核验。S1、S2 分别有 4、6 条历史输入版本记录，"
        "逐项比对 S4 登记的原哈希和 S3 锁定哈希。未重训预测模型，未更改封存结果。"
        "六张 CSV 保存分组指标，summary.json 保存表头、模型系数及关键结果，manifest.json 记录输入与输出指纹。",
    ]
    return "\n".join(lines) + "\n"


def interval(row, metric):
    return (f"{row['delta_' + metric]:+.4f} "
            f"[{row[metric + '_ci_low']:+.4f}, {row[metric + '_ci_high']:+.4f}]")


def dump(name, data):
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def summarize(raw, sens, scales, mc, censor, fit, warnings, config):
    comparisons = []
    unified = sens.loc[sens["mode"].eq("unified")]
    for sample in ("all", "exclude_guangyun", "exclude_equal_non100"):
        score = unified.loc[unified["sample"].eq(sample)].set_index("model")
        comparisons.append(dict(sample=sample, n=int(score.n.iloc[0]), persistence=score.at[f0.PERSIST, "mae"],
                                m3=score.at[f0.NEURAL, "mae"], hybrid_rmse=score.at[f0.HYBRID, "rmse"]))
    m3 = scales.loc[scales["mode"].eq("unified") & scales.model.eq(f0.NEURAL)]
    b5 = mc.loc[mc.experiment.eq("B") & mc.horizon.eq(5) & mc.cohort.eq("uncensored")]
    five = censor.loc[censor.horizon.eq(5)].replace({float("nan"): None})
    counts = ["natural_n", "natural_low_n", "recovered_n", "jump_gt2_n"]
    annual = censor.loc[censor.horizon.eq(1) & censor.stratum.eq("all"), counts].sum().astype(int).to_dict()
    annual["recovery_rate"] = annual["recovered_n"] / annual["natural_low_n"]
    annual["jump_gt2_rate"] = annual["jump_gt2_n"] / annual["natural_n"]
    hy = warnings.loc[warnings.model.eq(f0.HYBRID)]
    screening = hy.loc[hy.method.isin(["point", "conformal_p10"])
                       & (hy.indicator.eq(f0.PCI) | hy["mode"].eq("full_5"))]
    tail = hy.loc[hy["mode"].eq("unified") & hy.indicator.eq(f0.PCI) & hy.method.eq("point")]
    joint = hy.loc[hy.indicator.eq("joint_5")]
    return dict(
        duplicates=raw, sensitivity=comparisons, m3_multiscale=m3.to_dict("records"),
        state_spaces=config["state_spaces"], b5=b5.loc[b5["sample"].eq("all")].set_index("indicator").to_dict("index"),
        b5_no_guangyun=b5.loc[b5["sample"].eq("exclude_guangyun") & b5.indicator.eq(f0.PCI)].to_dict("records")[0],
        retention_5y=five.loc[five.analysis.eq("retention")].dropna(axis=1, how="all").set_index("stratum").to_dict("index"),
        ipcw=five.loc[five.analysis.ne("retention")].dropna(axis=1, how="all").set_index("analysis").to_dict("index"),
        annual_natural=annual, ipcw_fit=fit, hybrid_warnings=screening.to_dict("records"), hybrid_tail=tail.to_dict("records")[0],
        hybrid_joint=joint.dropna(axis=1).to_dict("records")[0],
    )


def main():
    before = verify_all_protected_manifests(ROOT)
    if not before["all_intact"]:
        raise RuntimeError(before)
    raw_paths = []
    for year in (2020, 2025):
        path, = (ROOT / "data/raw/广云").glob(f"*沥青*PCI{year}.xlsx")
        raw_paths.append(path)
    inputs = [*PROTECTED, PANEL, TRAJ, TEST, MC, CONFIG, *raw_paths, Path(__file__),
              "src/pavement_knowledge/prediction/models/markov_chain.py",
              "src/pavement_knowledge/audits/__init__.py", "src/pavement_knowledge/audits/manifest_guard.py",
              "src/pavement_knowledge/audits/f0_diagnostics.py", "uv.lock"]
    hashes = {str((ROOT / p).relative_to(ROOT)): sha256(ROOT / p) for p in inputs}
    config = yaml.safe_load((ROOT / CONFIG).read_text(encoding="utf-8"))
    trajectories = pd.read_parquet(ROOT / TRAJ)
    panel = pd.read_parquet(ROOT / PANEL, columns=[
        "panel_row_id", "segment_id", "route_id", "spatial_block_id", "lane_code", "direction_code",
        "input_mode", "as_of_year", "split", "eval_target_full_5", f0.MAINT, f0.NATURAL,
        "pci_standard_t", "eval_only_pqi_t", "sri_t", *[f"target_{i}_t1" for i in (*f0.SUBINDICES, "pqi")],
    ])
    dup, flagged, raw = f0.duplicates(trajectories, raw_paths)
    locked = f0.locked_rows(ROOT / TEST, panel)
    sens = f0.sensitivity(locked, flagged)
    scales = f0.multiscale(locked)
    mc, five = f0.markov_comparison(ROOT / MC, panel, config)
    censor, fit = f0.retention(trajectories, panel, five)
    warnings = f0.warnings_and_coverage(locked)
    tables = {
        "guangyun_duplicate_audit.csv": dup, "s3_guangyun_sensitivity.csv": sens,
        "s3_persistence_multiscale_bootstrap.csv": scales, "markov_5yr_persistence_comparison.csv": mc,
        "censoring_retention_ipcw.csv": censor, "warning_recall_and_tail_coverage.csv": warnings,
    }
    summary = summarize(raw, sens, scales, mc, censor, fit, warnings, config)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        table.to_csv(OUT / name, index=False)
    dump("summary.json", summary)
    (OUT / "f0_audit_report.md").write_text(report(summary), encoding="utf-8")
    after = verify_all_protected_manifests(ROOT)
    if before != after or any(sha256(ROOT / p) != digest for p, digest in hashes.items()):
        raise RuntimeError("F0 input or protection change during run")
    outputs = {name: sha256(OUT / name) for name in [*tables, "summary.json", "f0_audit_report.md"]}
    dump("manifest.json", dict(stage="F0", inputs_sha256=hashes, outputs_sha256=outputs,
                               protected_before=before, protected_after=after,
                               bootstrap=dict(seed=f0.SEED, repeats=f0.REPEATS, confidence=.95)))
    print(f"F0 complete: {len(outputs)} outputs + manifest, {len(PROTECTED)} seals intact. {OUT}")


if __name__ == "__main__":
    main()
