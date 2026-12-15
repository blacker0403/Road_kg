"""Reproduce the isolated 2025→2026 Phase 3 analysis."""
import json
import platform
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
import scipy

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.decision_v2 import CFG, CONFIG, META, OUT, ROOT
from pavement_knowledge.decision_v2.dataset import load_dataset, verify_inputs
from pavement_knowledge.decision_v2.pareto_portfolio import (
    CORRIDOR, MCKP, METHODS, RISK, URGENCY, prepare_options, run_portfolios,
)
from pavement_knowledge.decision_v2.smaa_mri import UNIFIED, run_smaa


def report(u, summary, frontier, eps):
    risk = frontier[frontier.objective == RISK]
    robust = risk[risk.strategy == MCKP].set_index("budget_yuan")
    optimistic = risk[risk.cost_regime == "optimistic_cost"].set_index("budget_yuan")
    corridor = risk[risk.strategy == CORRIDOR].set_index("budget_yuan")
    knee = int(robust.knee_budget_yuan.iloc[0])
    best = robust.loc[knee]
    knee_rows = frontier[frontier.budget_yuan.eq(knee)]
    other = knee_rows[knee_rows.objective.eq("benchmark")]
    urgency = knee_rows[knee_rows.strategy.eq(MCKP) & knee_rows.objective.eq(URGENCY)].iloc[0]
    zero_risk = (~u.dedicated_verification_queue & u.pci_standard_prob_lt90_cdf.eq(0)).sum()
    lines = [
        "# Phase 3 · 2026 年预防养护排序与预算敏感性",
        "",
        f"以 2025 年为基准，按参考价上限约束，风险覆盖曲线在 **{knee/1e4:g} 万元** 处出现网格拐点。"
        f"此时选中 {best.n_units} 个单元，上限费用 {best.cost_hi:,.2f} 元，"
        f"覆盖 {best[RISK]:,.2f} 风险加权平方米，占可计价池最大覆盖的 {best[RISK]/robust[RISK].max():.2%}。"
        f"同一预算下，三种贪心策略的最高覆盖为 {other[RISK].max():,.2f}，稳健优化高出 "
        f"{best[RISK]/other[RISK].max()-1:.2%}。",
        "",
        "本次为研究试算。金额仅含参考主体费用，未含前置与交通组织等费用。风险覆盖衡量入选单元的基线暴露，"
        "不估计施工带来的因果改善。结果不构成行政批复或施工放行。",
        "",
        "## 输入与规范核对",
        "",
        "已核验 9 份保护清单、H3 与 v3 清单及所用文件摘要。JTG/T 5310—2026 本地规范转录稿"
        "第 6.2、6.3 节和附录 D 已校验文字锚点。通过 H3 appendix_d 对照表 D.4.4 的 10 行"
        "分项、按表列分项复算的 MRI 和顺序。规范算例权重只作参照。",
        "",
        "388 个候选全部排序。310 个普通路基单元有 724 个互斥计价选项。另 56 个桥梁、6 个隧道、"
        "16 个结构待核路基转专项核查，保留排序。29 个相邻复查簇共 79 个单元，"
        f"含桥梁或未计价单元的簇数为 {u.loc[u.cluster_has_bridge | u.cluster_has_unpriced, 'cluster_id'].nunique()}。"
        "按单元与工法关联 v4 的 Bel、Pl、U、region。L1 证据充分度不能代替 L2 核验。",
        "",
        "## SMAA-2 排序",
        "",
        "每组 10,000 次，种子 42。按式 D.3.1 加权，正逆向极差在每个抽样和比较池内计算。"
        "现状采用 H3 原 PQI，式 D.4.3-1 分界 70，与 v2 高精度值相差至多 0.005。"
        "路龄按 15 年封顶再按式 D.4.3-4 缩放。证据分为各单元 POS_L1 的最大 Bel × 100。",
        "",
        "预测风险为逆向 PQI 分、正向 PCI 缺口 max(90−PCI,0) 分、100 × P(PCI<90) 的等权平均。"
        "前两项取 v3 分位网格线性插值，5% 与 95% 以外保持端点。单元间独立，同一单元的 PQI 与 PCI"
        "共用分位数，表示完全正秩相关情景。该依赖假设与等权合成均属研究设定。预测区间仍受 v3 校准局限影响。",
        "",
        "方向收费断面自然交通量作为 AADT 代理。164 条同年、219 条沿用 2024 年。缺失的广云 4 条"
        "按 [16631,17849]、云罗 S51 的 1 条按 [8933,9249] 辆/日独立均匀抽样，保留原空值。"
        "同年子集单独重算。安全分层按第 6.3.1 条设置研究情景，先排 95 个安全复核单元，再排 293 个普通单元。"
        "复核标记不等于已证实严重安全风险。",
        "",
        "有序组按权重下限 0.05 平移缩放后排序，区间组在下界平移单纯形上拒绝越界抽样，"
        "均匀组为 Dirichlet(1,…,1)。三因素消融保留现状、交通、路龄权重并降序重排、归一。"
        "同分随机分配名次。综合可接受度为各名次概率按 (n−r)/(n−1) 加权之和。"
        "中心权重为进入前 50 的条件均值，零次入选时留空。跨组相关系数按期望名次计算。",
        "",
        "| 统一池权重 | 前50稳定入选 | 争议 | 稳定暂缓 | 前100稳定入选 | 争议 | 稳定暂缓 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for regime, groups in summary["stability"][UNIFIED].items():
        counts = [groups[f"top{k}"].get(f"{label}_TOP{k}", 0) for k in (50, 100)
                  for label in ("CERTAIN", "CONTESTED", "CERTAIN_DEFER")]
        lines.append(f"| {regime} | " + " | ".join(map(str, counts)) + " |")
    lines += [
        "",
        "## 预算与风险覆盖",
        "",
        "参照第 6.2 节比较预算情景。各单元最多选择一种工法。三个目标分别最大化面积乘以"
        " PCI 低于 90 的概率、统一池有序组期望 MRI / 100、PCI 共形下界相对 90 的正缺口。"
        "三者分别求解，表内每行均同时评价三项目标。HiGHS 相对间隙目标为零。"
        "无 Bel 约束时同一单元的目标与工法无关，固定费用更高的备选为零。工法占比反映参考价格结构。",
        "",
        "三种贪心均按上限核算可行性，超支则跳过。S0 按现状 PQI 升序，S1 按算例去除恒定等级后的"
        "5∶3∶1 排序，缺失交通取区间上均匀分布的期望得分。两者取上限最便宜工法。"
        "S2 按紧迫度面积与最低中点费用之比降序。S3 对下限、中点、上限分别精确求解。"
        "翻转率按乐观和稳健方案共同入选单元中工法改变的比例计算。",
        "",
        f"### {knee/1e4:g} 万元预算下的目标取舍",
        "",
        "| 策略 | 单元数 | 费用上限（元） | 风险覆盖 m² | 紧迫度加权 m² |",
        "|---|---:|---:|---:|---:|",
    ]
    comparisons = [(r.strategy, r) for _, r in other.iterrows()]
    comparisons.extend([("S3 风险最优", best), ("S3 紧迫度最优", urgency), ("S3 连片风险最优", corridor.loc[knee])])
    for label, row in comparisons:
        lines.append(f"| {label} | {row.n_units} | {row.cost_hi:,.2f} | {row[RISK]:,.2f} | {row[URGENCY]:,.2f} |")
    lines += [
        "",
        f"风险最优组合中，就地热再生、Novachip、高韧超薄磨耗层分别占 "
        + "、".join(f"{best['share_'+method]:.2%}" for method in METHODS)
        + "。高韧超薄磨耗层与 Novachip 同时可选时，上限费用更高，当前目标没有给它额外效益。"
        "零占比不能作为工程性能较差的证据。",
        "",
        "### 预算敏感性",
        "",
        "| 预算万元 | 稳健覆盖 m² | 每增百万元覆盖 m² | 乐观按上限超支万元 | 工法翻转 | 连片覆盖损失 | 孤立百米数变化前→后 |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for b, r in robust.iterrows():
        c, a = corridor.loc[b], optimistic.loc[b]
        marginal = "—" if pd.isna(r.marginal_per_million) else f"{r.marginal_per_million:,.2f}"
        lines.append(f"| {b/1e4:g} | {r[RISK]:,.2f} | {marginal} | {a.worst_case_overrun_yuan/1e4:.2f} | "
                     f"{a.treatment_mix_flip_rate:.2%} | {c.price_of_contiguity_pct:.3f}% | "
                     f"{r.isolated_100m} → {c.isolated_100m} |")
    lines += [
        "",
        "连片方案对同一路段、方向、车道且桩号连续的可计价子簇整体选择，簇内各取最低上限费用工法。"
        "孤立百米指实际长度 100 米且两端均不接其他入选单元。独立优化连片与非连片模型，"
        "覆盖损失按两者最优值之差除以非连片最优值计算。孤立数对同目标并列解可能敏感。",
        "",
        "边际回报按相邻网格 ΔR/ΔB × 10⁶ 计算。离散 Kneedle 取归一化收益减归一化预算的最大点，"
        f"依赖网格范围。可计价池有 {zero_risk} 个单元的模型越界概率为零，不能据此排除现场风险。"
        "表中 on_budget_frontier 标记同策略、费用情景和目标下较低网格预算无法达到的覆盖值，保留饱和行用于核查。",
        "",
        f"按入选工法的单元等权平均 Bel 限制非空组合。4 个预算 × 5 档门槛中，{eps.feasible.sum()} 组可行。"
        f"无门槛最优解最低平均 Bel 为 {eps.loc[eps.epsilon.eq(0), 'mean_bel'].min():.6f}，"
        f"各预算内风险覆盖发生变化的有 {int((eps.groupby('budget_yuan')[RISK].nunique() > 1).sum())} 组预算。"
        "若原最优解已满足门槛，缩小可行域后它仍为最优解。未外推更高门槛下的结果。",
        "",
        "排序明细与专项队列保留单元、来源和区间。两张组合表的 selected_option_ids 可回查 H3 options.csv 的互斥备选ID。"
        "摘要清单记录输入、代码、运行环境与产物哈希。",
    ]
    return "\n".join(lines) + "\n"


def write_json(name, obj):
    (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def main():
    start = perf_counter()
    units, options, audit = load_dataset()
    rankings, summary = run_smaa(units)
    after_smaa = perf_counter()
    frontier, eps = run_portfolios(prepare_options(units, options, rankings))
    after_solver = perf_counter()
    queue = rankings[rankings.dedicated_verification_queue & rankings.scope.eq(UNIFIED)
                     & rankings.weight_regime.eq("W_ordinal")]
    assert len(rankings) == 3984 and len(queue) == 78 and len(frontier) == 180 and len(eps) == 20
    assert verify_inputs() == audit
    OUT.mkdir(exist_ok=True, parents=True)
    tables = {"smaa2_unit_rankings.csv": rankings, "pareto_budget_frontier.csv": frontier,
              "epistemic_pareto_frontier.csv": eps, "dedicated_verification_queue_78.csv": queue}
    for name, frame in tables.items():
        frame.to_csv(OUT / name, index=False)
    write_json("smaa2_stability_summary.json", summary)
    (OUT / "decision_v2_report.md").write_text(report(units, summary, frontier, eps))
    files = [*tables, "smaa2_stability_summary.json", "decision_v2_report.md"]
    code = [CONFIG, Path(__file__).resolve(), *sorted((ROOT / "src/pavement_knowledge/decision_v2").glob("*.py"))]
    manifest = dict(metadata=META, **audit, config=CFG, rows={k: len(v) for k, v in tables.items()},
                    environment=dict(python=platform.python_version(), numpy=np.__version__, pandas=pd.__version__,
                                     scipy=scipy.__version__), max_mip_gap=frontier.mip_gap.max(),
                    code_sha256={str(p.relative_to(ROOT)): sha256(p) for p in code},
                    outputs_sha256={name: sha256(OUT / name) for name in files},
                    seconds=dict(load_and_smaa=after_smaa-start, portfolios=after_solver-after_smaa,
                                 total_before_manifest=perf_counter()-start))
    write_json("manifest.json", manifest)
    print(json.dumps({k: manifest[k] for k in ("rows", "max_mip_gap", "seconds")}, indent=2))


if __name__ == "__main__":
    main()
