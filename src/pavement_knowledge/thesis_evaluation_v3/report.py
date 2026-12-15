"""Chapter-ready evidence tables. Values are read from the paired suite and reconciled releases."""
import pandas as pd

from pavement_knowledge.decision_v3 import load_config
from . import ROOT
from .figures import STEMS, one, select
from .prediction_stats import LOW


def _hits(r):
    n = int(r.n)
    return f"{round(r.reference_value*n)}/{n} → {round(r.value*n)}/{n}"


def _contrast(r, digits=5):
    return (f"{r.reference_value:.{digits}f} | {r.value:.{digits}f} | {r.delta:+.{digits}f} | "
            f"[{r.ci_low:+.{digits}f}, {r.ci_high:+.{digits}f}] | {r.paired_p_value:.6f}")


def _knowledge(f):
    neg = one(f, "recovered_NEG")
    hir = one(f, "l2_verified", stratum="HIR_missing_pssi")
    dual = one(f, "dual_l1")
    queues = select(f, "triage_units").set_index("stratum").value
    rehab = one(f, "rehab_screened")
    lines = [f"""## 第 3 章　筛查、补测与证据交付

### K1　哪些硬排除应当重新核查

按单元、工法和来源 ID 逐对关联。旧版 {neg.n:,.0f} 个 NEG 中，{neg.value:.0f} 对（{neg.value/neg.n:.2%}）恢复为分层状态，其中 {one(f, "old_NEG_to_BND_ADVISORY").value:.0f} 对为推荐条件偏离，{one(f, "old_NEG_to_POS_PRETREAT").value:.0f} 对需先行处治。恢复指规范效力重分类，尚无独立金标准可计算工程假阴性率。

缺 PSSI 的就地热再生组合中，L2 通过标志从 {hir.reference_value:.0f}/{hir.n:.0f} 降到 {hir.value:.0f}/{hir.n:.0f}。这是缺操作数时的逻辑审计。按各版本原生工法目录，至少两种 L1 备选的单元由 {dual.reference_value:.0f} 增至 {dual.value:.0f}，双 L2 仍为 {one(f, "dual_l2").value:.0f}。目录扩展与规则修正同时发生，不能将全部增量归给其中一项。

[全网分流表](../knowledge_v4_1/network_triage_queues_v4_1.csv)覆盖 {queues.sum():,.0f} 个不同单元。预防性候选 {queues.preventive_candidate:.0f} 个，修复复核 {queues.rehab_review_queue:.0f} 个，单指标低分补检 {queues.fallback_low_pci_inspection_queue:.0f} 个，常规监测 {queues.routine_monitoring:,.0f} 个。修复复核组的 {rehab.value:.0f} 个五项齐备单元分别经过四条已审核规则初筛，另 {rehab.n-rehab.value:.0f} 个需补齐检测。缺 L2 核心字段组合的硬支持度最高为 {one(f, "max_Bel_hard").value:.2f}，未将待核质量转给 L1。

### K2　共享动员费下的补测边界

同一路线同一检测包只付一次动员费。MILP 最大化期望硬不确定度消减量加新增双 L2 达标单元期望数。成本贪心逐步选取边际目标增量与边际费用比最高的单元和检测包，首次进场计入增量费用。单字段贪心保留原对照。各列依次列出 **MILP / 成本贪心 / 单字段贪心**。

| 预算（万元） | 实际支出（元） | 综合目标 | ΔU / 万元 | 期望新增双 L2 |
|---:|---:|---:|---:|---:|"""]
    for budget in sorted(f.loc[f.experiment.eq("Exp-K2"), "budget_yuan"].unique()):
        cells = []
        for key, fmt in [("spent_yuan", ",.0f"), ("objective", ".2f"),
                         ("delta_U_per_10000", ".2f"), ("expected_dual_unlocks", ".1f")]:
            r = one(f, key, budget_yuan=budget, reference="cost_aware_greedy")
            old = one(f, key, budget_yuan=budget, reference="single_field_greedy")
            cells.append(" / ".join(format(v, fmt) for v in (r.value, r.reference_value, old.reference_value)))
        lines.append(f"| {budget/10000:g} | "+" | ".join(cells)+" |")
    gain = select(f, "objective", reference="cost_aware_greedy").delta
    unseen = f[f.stratum.eq("knowledge_v4_unexposed") & f.model.eq("v4_1")]
    required = one(unseen, "required_groups")
    lines += [f"""
在 {len(gain)} 档预算中，组合方案的综合目标有 {gain.gt(1e-8).sum()} 档高于成本贪心，{gain.abs().le(1e-8).sum()} 档持平。末档组合方案每万元消减的不确定度较低，但期望新增双备选更多。价格、字段通过率及独立性均为研究假设。小数表示情景期望，未产生新的实测核验记录。

### K3　配对问题上的 PCST 打包

回归题来自 `archive/legacy_data/benchmark/four_modules_v2/answerer/formal.jsonl`，必需组来自 `archive/legacy_results/research/knowledge_v3/pure_increment_vs_budget_ablation.csv` 中固定预算的 E 记录。未暴露题来自 `archive/legacy_data/benchmark/knowledge_v4_unexposed/questions_v4.jsonl`。逐题重核 [Phase A 打包记录](../knowledge_v4_1/pcst_graph_ablation_v4_1.csv)。未暴露文件有 {one(unseen, "questions_in_file").value:.0f} 道题，其中 {one(unseen, "zero_target_controls").value:.0f} 道零目标控制题保留但不计分。**{required.value:.0f} 是必需证据组数，实际计分题数为 {required.n:.0f}**。

| 题集 | 版本 | 计分题 | D 命中 / 必需组 | E 命中 | D − E | 逐题损失组 | 锚点 / 千字符 | 双侧 p |
|---|---|---:|---:|---:|---:|---:|---:|---:|"""]
    changes = []
    for key, label in [("regression", "回归"), ("knowledge_v4_unexposed", "未暴露")]:
        for version in ["v3", "v4", "v4_1"]:
            g = f[f.stratum.eq(key) & f.model.eq(version)]
            r = one(g, "D_minus_E")
            lines.append(f"| {label} | {version.replace('_', '.')} | {r.n:.0f} | {one(g, 'D_hits').value:.0f} / "
                         f"{one(g, 'required_groups').value:.0f} | {one(g, 'E_hits').value:.0f} | {r.value:+.0f} | "
                         f"{one(g, 'lost_groups').value:.0f} | {one(g, 'anchors_per_1k').value:.3f} | {r.paired_p_value:.6f} |")
        r = one(f, "change_D_minus_E", stratum=key, model="v4_1", reference="v4")
        changes.append(f"{label}集 {r.delta:+.0f} 组（p = {r.paired_p_value:.6f}）")
    lines.append("\nD 启用图扩展与推理，E 直接检索。整题交换两者标签，保留同题内证据组间相关性。"
                 "v4.1 相对 v4 的同题 D−E 变化为"+"，".join(changes)+"。非挤出由 6,000 字符预算内的显式约束保证。"
                 "锚点包含条款、规则、案例与原始记录。该检验衡量证据交付，不能推断最终答案正确率。")
    return "\n".join(lines)


def _prediction(f, names):
    low = one(f, "pci_standard_coverage", stratum=LOW)
    allrows = one(f, "pci_standard_coverage", stratum="all")
    post = one(f, "pci_standard_coverage", stratum="posthoc_fallback_Y_lt_tau")
    raw_brier = one(f, "brier", stratum="pci_fallback", reference="v3_1_raw")
    joint = one(f, "joint_5_pci_compression")
    ood = select(f, "unseen_mode_flags")
    s = [f"""## 第 4 章　概率、区间与跨路线迁移

训练及校准结果年不晚于 2024。2024→2025 已经解封，Phase B 首次评分后调整过历史 ACI 反馈口径，本次整改预先指定 Gaussian 为主模型，回退校准仅使用历史概率校准块。该回放属于解封后探索性评价。评价队列共 {allrows.n:,.0f} 个配对观测、{allrows.blocks:.0f} 个路线公里块。年度截断不能证明资料在当时已经可用。

### P1–P3　已知分层与事后诊断

预警事件为下一年 PCI 低于行内阈值，本队列均为 90。对数损失把概率夹在 10⁻¹² 与 1 − 10⁻¹² 之间，零概率漏报按裁剪前概率为零且事件发生计数。ECE 每次重新分箱。覆盖率用比例表示，宽度为指数分，区间和 p 值均针对新版减旧版。

| 指标与人群 | v3 | v3.1 | 差值 | 差值 95% 区间 | 双侧 p |
|---|---:|---:|---:|---:|---:|"""]
    for label, key, group in [
        ("Brier · 全部", "brier", "all"), ("对数损失 · 全部", "log_loss", "all"), ("ECE · 全部", "ece", "all"),
        ("零概率漏报 · 全部", "zero_probability_misses", "all"),
        ("Brier · PCI 回退", "brier", "pci_fallback"), ("ECE · PCI 回退", "ece", "pci_fallback"),
        ("对数损失 · PCI 回退", "log_loss", "pci_fallback"),
        ("零概率漏报 · PCI 回退", "zero_probability_misses", "pci_fallback"),
        ("PBI 覆盖", "pbi_coverage", "full_5"), ("PBI 宽度", "pbi_width", "full_5"),
        ("PCI 覆盖 · 全部", "pci_standard_coverage", "all"), ("PCI Winkler · 全部", "pci_standard_winkler", "all"),
        ("PCI 覆盖 · 已知低分回退", "pci_standard_coverage", LOW),
        ("PCI 宽度 · 已知低分回退", "pci_standard_width", LOW),
        ("PCI Winkler · 已知低分回退", "pci_standard_winkler", LOW),
        ("五项同时覆盖", "joint_5_coverage", "full_5"), ("联合框五项均宽", "joint_5_width", "full_5"),
        ("联合框 PCI 宽度", "joint_5_pci_width", "full_5"),
        ("联合框 PCI 全宽个数", "joint_5_pci_full_width_n", "full_5"),
        ("PQI 共形覆盖", "pqi_coverage", "full_5")]:
        r = one(f, key, stratum=group, reference="v3")
        s.append(f"| {label} | {_contrast(r, 2 if key.endswith(('_n','_misses')) else 5)} |")
    s.append(f"""
零概率漏报降为零，平均风险仍然偏低。全体平均预警概率为 {one(f, 'mean_risk', stratum='all').value:.2%}，实际低分占比为 {one(f, 'observed_event_rate', stratum='all').value:.2%}。PCI 回退组分别为 {one(f, 'mean_risk', stratum='pci_fallback').value:.2%} 和 {one(f, 'observed_event_rate', stratum='pci_fallback').value:.2%}。零概率漏报只检查预报恰为零的情形。回退组 Brier 差值的 95% 区间为 [{one(f, 'brier', stratum='pci_fallback', reference='v3').ci_low:+.5f}, {one(f, 'brier', stratum='pci_fallback', reference='v3').ci_high:+.5f}]，跨过零。运营名册中 {one(f, 'engineering_role_units', stratum='coarse_screening_and_inspection_trigger').value:,.0f} 个单指标或路线模式缺乏历史支持的单元仅供粗筛和触发补检。

同一 v3.1 模型校准前后，回退组 Brier 从 {raw_brier.reference_value:.5f} 升至 {raw_brier.value:.5f}，差值 95% 区间为 [{raw_brier.ci_low:+.5f}, {raw_brier.ci_high:+.5f}]。平均风险更接近观测比例并不保证逐单元概率误差更小。

起报时已知低分的回退组覆盖 {_hits(low)}，仅 {low.blocks:.0f} 块，宽度明显增加，Winkler 未见改善。总体覆盖 {_hits(allrows)}，新版高于最初方案 80% ± 2 个百分点的上边界，落在 Phase B 归档验收带 77.5%–82.5% 内。事后按次年实际低分筛选的回退组为 {_hits(post)}，仍有大量失覆盖。两种分母分别回答可部署的分层表现和已发生事件的失效诊断。

五项联合评价限 {joint.n:,.0f} 个次年五项齐备单元。联合框的 PCI 均宽压缩 {joint.value:.2%}（95% 区间 {joint.ci_low:.2%} 至 {joint.ci_high:.2%}）。五项均宽基本不变。全宽退化计数指 PCI 上下限为 [0, 100]。

### P3　联合分布的独立边际对照

[原始比较表](../prediction_v3_1/pqi_copula_comparison.csv)原生提供五种方案。旧版按封存分位网格还原，新版 Gaussian、Student-t、共单调、独立四组抽样的 SHA-256 和逐行输出均与 Phase B 一致。独立对照使用单位相关矩阵，与 Gaussian 共用对偶随机数。以下为未经共形修正的 q10–q90，CRPS 越低越好。

| 方案 | CRPS | 原始覆盖 | 均宽 | 预警 Brier |
|---|---:|---:|---:|---:|""")
    for model in ["v3_comonotonic", "comonotonic", "gaussian", "student_t", "independent"]:
        g = f[f.model.eq(model) & f.stratum.eq("archived_or_control")]
        cells = [format(one(g, "pqi_raw_"+k).value, ".6f") for k in ("crps", "coverage", "width", "brier")]
        s.append(f"| {model} | "+" | ".join(cells)+" |")
    s.append("\n| CRPS 配对 | 独立边际 | Copula | 差值 | 差值 95% 区间 | 双侧 p |\n|---|---:|---:|---:|---:|---:|")
    for model in ("gaussian", "student_t"):
        r = one(f, "pqi_raw_crps", model=model, reference="independent")
        s.append(f"| {model} | {_contrast(r, 6)} |")
    w = one(f, "loro_strict_wins")
    s.append(f"""
主方案 Gaussian 与独立边际的差异很小，区间跨零。Gaussian 相对 Student-t 的 CRPS 差为 {one(f, "pqi_raw_crps", model="gaussian", reference="student_t").delta:+.6f}。与旧版共单调比较得到的收益不能单独归功于相关结构。

### P4　留一路验证及五年敏感带

相对持续性 MAE 严格更低的路线由 {w.reference_value:.0f}/{w.n:.0f} 增至 {w.value:.0f}/{w.n:.0f}。按行核对供体折外权重、路线排除、资料截断和混合预测。改动包含 OOD 收缩、供体门控与持续性、K1、K1+K2abc 专家组合。旧标签虽含 K2d，截止年前其列无变异或全缺，不能据此主张案例先验有贡献。各机制没有逐项因果分解。

| 路线 | v3 MAE | v3.1 MAE | 差值 | 差值 95% 区间 | 双侧 p | 持续性 |
|---|---:|---:|---:|---:|---:|---:|""")
    for r in select(f, "loro_mae", reference="v3").itertuples():
        naive = one(f, "loro_mae", stratum=r.stratum, reference="Persistence")
        s.append(f"| {names.get(r.stratum, '微平均')} | {_contrast(r, 6)} | {naive.reference_value:.6f} |")
    k1 = one(f, "loro_mae", reference="ThreeState-K1", stratum="micro")
    gbdt = one(f, "loro_mae", reference="TwoStage+K1+K2abcd", stratum="micro")
    macro = one(f, "loro_macro_mae")
    omitted = select(f, "loro_mae_excluding_route")
    closest = omitted.loc[omitted.delta.abs().idxmin()]
    flags = "、".join(f"{names.get(r.stratum.split('/')[0], r.stratum)} {r.value:.0f}/{r.n:.0f}" for r in ood.itertuples())
    s.append(f"""
相对 K1 单模型的微平均差为 {k1.delta:+.5f}（p = {k1.paired_p_value:.6f}）。归档两阶段 GBDT 的微平均 MAE 为 {gbdt.reference_value:.5f}，门控相对它的差为 {gbdt.delta:+.5f}（p = {gbdt.paired_p_value:.6f}）。运营表中零历史支持的路线模式告警覆盖 {flags} 个单元。这是起报告警，与留一路评分分开。总表另列逐路线 RMSE。归档的门控留一路表只有点预测，无法从它计算分布 CRPS。

**路线层面的敏感性。** 将每条路线等权，MAE 从 {macro.reference_value:.5f} 变为 {macro.value:.5f}。枚举 {macro.resamples:.0f} 种整路符号组合，双侧 p = {macro.paired_p_value:.5f}。逐路从评价队列移除该路测试行，保留已有模型，微平均差介于 {omitted.delta.min():+.5f} 和 {omitted.delta.max():+.5f} 之间。移除 {names.get(closest.stratum, closest.stratum)} 后改善最小，差为 {closest.delta:+.5f}，公里块 95% 区间为 [{closest.ci_low:+.5f}, {closest.ci_high:+.5f}]。路线数少且各折共用部分供体，整路交换只作敏感性分析。按公里块获得的小 p 值不足以证明推广到另一条公路也能改善。

中等交通增长情景按每种方法的全网预警率取极差，方法包括未加权、稳定化 IPCW、P95/P99 截尾和双稳健估计。以下区间仅反映固定模型下运营名册的空间重采样。敏感带本身不能当作预测置信带，也不能解释为养护因果效应。

| 年 | 未加权 | 稳定化 | 最低 | 最高 | 带宽（百分点） | 带宽 95% 区间（百分点） |
|---|---:|---:|---:|---:|---:|---:|""")
    for r in select(f, "ipcw_warning_rate", model="stabilized_ipcw").itertuples():
        scenario, year = r.stratum.split("/")
        if scenario != load_config()["ipcw_scenario"]:
            continue
        lo, hi, width = [one(f, "ipcw_"+v, stratum=r.stratum) for v in ["min", "max", "bandwidth"]]
        s.append(f"| {year} | {r.reference_value:.3%} | {r.value:.3%} | {lo.value:.3%} | {hi.value:.3%} | "
                 f"{width.value*100:.3f} | [{width.ci_low*100:.3f}, {width.ci_high*100:.3f}] |")
    s.append("\n自然衰减链把向好转移并入原状态，剔除截止年内可辨认的疑似条带修补窗口，按路线设截距并约束路龄和重车系数非负。五种方法逐单元核验五年轨迹与交通情景顺序。无约束链仅作回放，两组差异同时包含删失口径和模型假设的改变。")
    s.append("\n| 2030 年交通增长 | 无约束 PCI | 自然衰减 PCI | 自然衰减预警率 |\n|---|---:|---:|---:|")
    for scenario, label in [("baseline", "基准"), ("medium", "中"), ("high", "高")]:
        tag = dict(model="stabilized_ipcw", stratum=scenario+"/2030")
        pci = one(f, "decay_pci_mean", **tag)
        risk = one(f, "decay_warning_rate", **tag)
        s.append(f"| {label} | {pci.reference_value:.4f} | {pci.value:.4f} | {risk.value:.3%} |")
    return "\n".join(s)


def _decision(f, names, settings):
    cfg = load_config()
    mode, budget = cfg["ledger_gap_mode"], cfg["ledger_budget_yuan"]
    case = dict(gap_mode=mode, budget_yuan=budget)
    eps = settings["signal_tolerance"]
    score = "net_benefit_m2"
    data = select(f, score)
    s = [f"""## 第 5 章　连片施工与预算权衡

### D1　同目标、同上限与同账单

沿用 Phase C 的净效益目标、路线上限、实体边界、各工法最短施工长度和已承诺安全选项。逐档由入选单元与同工法起点重建费用和得分。严格等支出再求解时，用同一费用向量同时施加上界和下界，即 Σ 单元变动费 × x + Σ 进场费 × z = 对照实际账单。相对 MIP 间隙设为 0，得分绝对差不超过 {eps:g} 计平。归档的支出上限仍允许节余。

| 对照 | 同预算胜 / 平 / 负 | 严格等支出胜 / 平 / 负 |
|---|---:|---:|"""]

    def counts(series):
        d = series.delta
        return f"{(d > eps).sum()} / {(abs(d) <= eps).sum()} / {(d < -eps).sum()}"

    for name, group in data[data.stratum.eq("same_budget")].groupby("reference"):
        exact = data[data.stratum.eq("strict_equal_spend") & data.reference.eq(name)]
        s.append(f"| {name} | {counts(group)} | {counts(exact)} |")
    s.append(f"| 每档较优贪心 | {counts(data[data.stratum.eq('same_budget_best')])} | "
             f"{counts(data[data.stratum.eq('strict_best')])} |")
    cap = data[data.stratum.eq("greedy_spend_cap")]
    savings = []
    for r in cap[cap.delta.gt(eps)].itertuples():
        cost = one(f, "total_cost_yuan", stratum=r.stratum, budget_yuan=r.budget_yuan, gap_mode=r.gap_mode)
        mode_name = "纯候选" if r.gap_mode == "pure_candidates" else "允许过渡"
        savings.append(f"{mode_name} {r.budget_yuan/10000:g} 万元档节余 {-cost.delta:,.2f} 元，净效益增 {r.delta/r.reference_value:.3%}")
    affected = "、".join(f"{names.get(r.stratum, r.stratum)} {r.value:.0f} 条"
                          for r in select(f, "blocked_by_route").itertuples())
    raw = one(f, "isolated_100m", **case)
    net = one(f, "non_exempt_isolated_100m", **case)
    ratios = cfg["safety"]["safety_budget_cap_ratio"]
    signal = one(f, "safety_coverage", stratum="all_signals")
    feasible = one(f, "safety_coverage", stratum="feasible_skid_windows")
    safety = one(f, "price_of_safety", stratum=f"safety_reserve_{ratios:g}", **case)
    active = one(f, "safety_covered", stratum=f"safety_reserve_{ratios:g}", **case)
    evidence = one(f, "n_candidates", stratum="evidence_0", **case)
    recovery = [one(f, score, stratum="recovery_ci", model=k, **case).value for k in ("lo", "hi")]
    def work(metric, tier):
        return one(f, metric, stratum=tier, **case).value
    mandatory, reserve = "selected_section_mandatory", "reserve_candidate_voi"
    grid = "、".join(f"{b/10000:g}" for b in cfg["budget_grid_yuan"])
    s.append(f"""
把预算压至较优贪心账单时为 {counts(cap)}。{"。".join(savings)}。严格等支出时对较优贪心的胜、平、负分别为 {counts(data[data.stratum.eq('strict_best')])}。预算上限为 {grid} 万元，每档计算两种连片模式。不同预算点共享候选池，不作为独立统计样本。旧版缺 250 万元档，该档仅做本版对照。历史对照未逐档归档同一设备的求解耗时，本次不作速度比较。详见 [逐案等式解与入选键](strict_equal_spend_certificates.csv)。

decision_v2_objective_replay 在本期约束和费用下重放旧目标，再用共同净效益计分。另用 [原始离散解](../decision_v3/frozen_v2_replay.csv)比较碎片化和工法结构。原始解只有主体上限，缺少本期进场与连续性约束，不能直接作为同成本可行解。{budget/10000:g} 万元允许连接时，原始孤立百米由 {raw.reference_value:.0f} 降至 {raw.value:.0f}，剔除实体短走廊豁免后由 {net.reference_value:.0f} 降至 {net.value:.0f}。工法份额以入选单元数为分母，含过渡段。

本版有 {one(f, 'priced_methods').value:.0f} 种可计价工法。允许过渡时，严格正域与扩展四区在相同零阈值下分别选入 {evidence.reference_value:.0f} 和 {evidence.value:.0f} 个需求单元。扩展方案保留推荐偏离与先行处治条件，仍需 L2 复核。展示档由 {one(f, 'plan_candidates').value:.0f} 个需求单元和 {one(f, 'plan_transitions').value:.0f} 个过渡单元组成 {one(f, 'plan_sections').value:.0f} 段，支出 {one(f, 'plan_spend').value:,.2f} 元。就地热再生不享受短走廊豁免，也不计为恢复抗滑。

微表处 PCI 恢复率 0.365 借用超级微表处估计，普通微表处没有独立的严格工程样本。HET-P 取 0.902，来自 5 个工程簇，寿命“6 年以上”按 6 年保守计。两项恢复率同时取区间下、上端重新优化时，净效益分别为 {recovery[0]:,.2f} 和 {recovery[1]:,.2f} 等效平方米。这是参数情景范围，不代表工程效益置信区间。

[补测工单](../decision_v3/ledgers/04_field_testing_workorder.csv)优先覆盖全部 {work("test_units", mandatory):.0f} 个入选单元，含过渡单元，必测 {work("test_packages", mandatory):.0f} 包、{work("test_spend", mandatory):,.0f} 元。其中 {one(f, 'hir_rap_units').value:.0f} 个就地热再生单元均列 RAP 试验。再从 Phase A 的 MILP 选择中补入储备候选 {work("test_packages", reserve):.0f} 包、{work("test_spend", reserve):,.0f} 元。普通路基中缺连续抗滑窗口的 {one(f, 'spot_remediation_units').value:.0f} 个信号转入日常局部处治复核。

### D2　安全、路线均衡和同块隔离

[JTG/T 5310—2026 第 6.3.1 条原文](../../../data/standard/JTG_T%205310-2026%20公路养护决策技术规范.md#L600-L602)要求优先考虑严重影响安全的项目。{ratios:.0%} 是第一阶段的研究预算参数。安全代价定义为 1 − 优先净效益 / 自由竞争净效益。展示档该值为 {safety.value:.4%}，覆盖信号数从自由竞争的 {active.reference_value:.0f} 个变为 {active.value:.0f} 个。有可行连续抗滑窗口的覆盖为 {round(feasible.value*feasible.n)}/{feasible.n:.0f}，全部复核信号为 {round(signal.value*signal.n)}/{signal.n:.0f}。信号入选不能证明隐患已经消除。

按路线及起点公里重建 H1 异常掩码。{affected}记录落在 {one(f,'anomaly_blocks').value:.0f} 个块，其中 {one(f,'pending_blocks').value:.0f} 块含严格候选，另转 {one(f,'pending_candidates').value:.0f} 个单元复测。下表各路线含零支出。路线约束以**预算上限**为分母，份额按**实际支出**归一。Gini 用各路线两两支出绝对差之和除以两倍路线数与总支出的乘积。

| 情景 | 候选池 | 入选需求 | 试算支出（元） | 净效益（等效平方米） | 路线 Gini |
|---|---:|---:|---:|---:|---:|""")
    models = ["Scenario-Full", "cap_0.5", "cap_0.4", "Scenario-Block-Clean"]
    for model in models:
        pool = "Scenario-Full" if model.startswith("cap") else model
        vals = [one(f, metric, model=model, **case).value for metric in ["n_candidates", "total_cost_yuan", score, "route_gini"]]
        s.append(f"| {model} | {one(f,'pool_size',model=pool,**case).value:.0f} | {vals[0]:.0f} | "
                 f"{vals[1]:,.2f} | {vals[2]:,.3f} | {vals[3]:.4f} |")
    s.append("\n| 路线 | 全量 | 上限 50% | 上限 40% | 同块隔离 |\n|---|---:|---:|---:|---:|")
    for rid in sorted(select(f, "route_share").stratum.unique()):
        cells = [f"{one(f, 'route_share', model=m, stratum=rid, **case).value:.2%}" for m in models]
        s.append(f"| {names.get(rid,rid)} | "+" | ".join(cells)+" |")
    s.append("""
隔离后重新计算排名和项目选择，候选池与可花费总额同时变化。上述差额是数据质量敏感性，不能当作工程损失估计。

完整 SMAA-2 归档矩阵按行、列核对概率和，名次熵为 −Σ bᵢʳ ln bᵢʳ，零项贡献为 0。按抽样整数计数恢复期望名次和并列，再计算 Kendall τ-b。

| 体制 | 熵均值（nat） | P10 | 中位数 | P90 |
|---|---:|---:|---:|---:|""")
    for model in cfg["weight_regimes"]:
        values = [f"{one(f,'rank_entropy_'+k,model=model).value:.4f}" for k in ("mean", "p10", "median", "p90")]
        s.append(f"| {model} | "+" | ".join(values)+" |")
    s.append("\n"+"，".join(f"{r.stratum} 与 {r.model} 的 τ-b 为 {r.value:.4f}"
                                for r in select(f, "kendall_tau_b").itertuples())+"。总体秩相关较高仍允许个别单元排名不稳。")
    loc = one(f, "corridor_start_m").stratum.split("/")
    s.append(f"\n图 5-2 的 {names.get(loc[0],loc[0])} {loc[1]} 方向 {loc[2]} 车道按旧解孤立项较多优先选窗。"
             f"窗内旧解有 {one(f,'corridor_old_isolated').value:.0f} 个孤立百米。新解长度 "
             f"{one(f,'corridor_length_m').value:.0f} 米，含过渡 {one(f,'corridor_transition_m').value:.0f} 米。"
             "该对照片段仅描述排程。")
    return "\n".join(s)


def write_report(folder, f, general, graphics, forms, settings):
    names = pd.read_parquet(ROOT/"data/processed/routes.parquet").set_index("route_id").display_name.to_dict()
    a, b, c, d = [general["phase_"+letter] for letter in "abcd"]
    lines = [f"""# Phase E　道路养护知识推理、概率预测与投资决策评价

**研究结论。** 分层筛查纠正了缺项核验，回放样本的零概率漏报降至零，连片设计减少了非豁免孤立段。低分回退组的区间显著加宽，独立边际对照削弱了 Copula 优势的解释，跨路线误差改善集中于少数路线。严格等账单时，连片方案对较优贪心有 {one(f, "wins", stratum="strict_best").value:.0f} 档胜、{one(f, "ties", stratum="strict_best").value:.0f} 档平、{one(f, "losses", stratum="strict_best").value:.0f} 档负。两位独立专家尚未评分。

## 范围与实验索引

| 章节 | 实验 | 比较与估计量 | 图 |
|---|---|---|---|
| 第 3 章 | Exp-K1 | 规范效力重分类、就地热再生（HIR）和双 L2 核验 | 3-1 |
| 第 3 章 | Exp-K2 | 装备动员与检测包预算下的组合 VoI、成本贪心和单字段贪心 | 3-2 |
| 第 3 章 | Exp-K3 | 整题置换、图扩展 D 与直接检索 E 的命中差和锚点密度 | 3-1 |
| 第 4 章 | Exp-P1 | 尾部概率、零概率漏报与 PBI 稳定性 | 4-1 |
| 第 4 章 | Exp-P2 | 已知低分层和事后低分层的覆盖、均宽及 Winkler 评分 | 4-1 |
| 第 4 章 | Exp-P3 | 联合框压缩、PQI 分布与独立边际对照 | 4-1 |
| 第 4 章 | Exp-P4 | 逐路留一（LORO）与五年逆概率删失加权（IPCW）敏感性 | 4-2 |
| 第 5 章 | Exp-D1 | 同目标、同预算、严格等支出和施工连续性 | 5-1、5-2 |
| 第 5 章 | Exp-D2 | 安全优先、路线均衡、同块隔离和 SMAA-2 名次稳定性 | 5-1、5-2 |

[总表](ablation_master_summary.csv)和[统计记录](statistical_tests.json)含相同的 {len(f):,} 条估计量，每项标明方法与来源。对照与新版按稳定 ID 对齐。整题配对置换 {settings['permutations']:,} 次，空间块自助抽样 {settings['bootstrap']:,} 次，种子均为 {settings['seed']}。同一路线起桩公里块内所有方向和车道共同重抽，保留块内所有行，按行汇总。95% 区间为自助分布的百分位数。自助检验在中心化零假设下比较 |Δ* − Δ| 与 |Δ|，整题置换直接比较符号翻转后统计量和观测值的绝对值。两者的双侧 p 均为 (1 + 达到或超过观测绝对值的次数) / (B + 1)。整路穷举直接取极端情况占比。计数的自助差按原分母折算。多重比较未经调整，按探索性证据解释。

工程事实与封存清单只读。参考单价和寿命仅用于情景计算，模型预测与恢复曲线均不能替代实测、因果识别或工程签认。全过程无外部调用、无对话评价。""",
        _knowledge(f), _prediction(f, names), _decision(f, names, settings),
        f"""## 跨路网四层联测

[可复核审计](generalizability_master_audit.json)记录 {len(general['routes'])} 条未见路线、{len(general['grades'])} 类等级、{general['units']} 个变长单元，长度 {', '.join(map(str,general['lengths_m']))} 米。合成网络与中间发布只在本机临时目录运行，读写审计结束后删除。复用已审核的规范体系和 A–D 计算程序。本地路线名册仅用于排除同名和检查混入。

| 层次 | 实际运行 | 关键核对 |
|---|---|---|
| A | 数据适配、分等级筛查、组合 VoI | {a['pairs']} 个单元工法对，{len(a['packages'])} 个定制检测包，{len(a['frontier'])} 个方法预算组合 |
| B | 另建 {b['donor_routes']} 条合成供体路线，{b['training_rows']:,} 条留存跃迁拟合与前推校准 | 目标路线入训 {b['target_training_rows']} 行，{b['unseen_modes']} 条零支持告警，{b['pci_intervals']} 个 PCI 区间，{b['pqi_forecasts']} 个 PQI 预测 |
| C | 三组权重、双模式 MILP、{len(c['budget_tiers'])} 档自定义预算与六张台账 | {c['candidates']} 个候选，{c['special_assets']} 个专项，{c['pocket_units']} 个物理短走廊单元，非豁免短段 {c['non_exempt_short_sections']} 个 |
| D | YAML 指向临时发布，FastAPI TestClient 进程内访问 | {d['calls']['strip_map']} 条车道、{d['calls']['unit']} 个单元详情、{d['calls']['counterfactual_voi']} 次正反假设、{d['calls']['ledger_download']} 次逐字节下载核对，原路网 ID 混入 {d['foreign_route_matches']} 个 |

目标网络没有未来实测标签。供体历史滚动校准不能替代目标网络覆盖率。新路网没有历史 PCST 基准与旧版计划，对应表只保留字段。联测证明数据可传递、约束可执行、数值可回显，真实外部预测精度和工程适用性仍需独立验收。

## 论文图与独立盲评

图中文字使用 {graphics['font']}，最小文字对比度 {graphics['text_contrast_min']:.2f}∶1。逐图校验标签边界、重叠、字形、SVG 矢量输出及 300 DPI 栅格元数据。"""]
    for i, (stem, label) in enumerate(zip(STEMS, ("筛查与图谱交付", "补测效率前沿", "尾部与覆盖", "留一路与五年预警",
                                                "连片组合与安全代价", "名次概率与走廊"), strict=True)):
        lines.append(f"- 图 {i//2+3}-{i%2+1}　{label}　[SVG](figures/{stem}.svg) · [PNG](figures/{stem}.png)")
    lines.append(f"""
**空白专家盲评包冻结于整改前基线。** 本次构建仅核对原有文件摘要和空白状态，未重建、改写、填写或解盲。原题面与排程不覆盖本次整改后的新方案，不能用作新版独立验证结果。

[双高工评审规程](blind_pack/expert_blind_review_protocol.md)配套[轨 A](blind_pack/track_a_normative_voi_blind.xlsx)与[轨 B](blind_pack/track_b_sectional_plan_blind.xlsx)，含同名 CSV 和明细镜像。各方案按配对独立匿名。轨 A 共 {forms['track_a']['pairs']} 个不同的真实百米底稿，限缺 PSSI 者。原严格候选五项均齐备且没有完整双 L2 或 L3 设计确认材料，故三个任务层级与两种资料模式、两种结构假设交叉，每格五题。回退为主动遮蔽，结构与补充证据为明确题设。两版仅接收各自支持的字段，均以相同三种工法和价格目录重算。该设计检验情景判断，不能用来估计各类现场状况的发生率。

轨 B 共 {forms['track_b']['pairs']} 对路线与预算。{forms['track_b']['detail_rows']} 条明细含桩号、路况、病害与收费区间方向交通量，按观测及病害来源 ID 校验。历史方案按原选项 ID 逐项回查，保留各自账单口径。评审可见的排程与费用差异可能提示系统身份，需登记破盲情况。每种格式合计 {sum(x['blank_input_cells_per_format'] for x in forms.values())} 个专家输入格，均为空白。密钥与种子由协调人隔离保管。仅在两位专家独立回收、冻结并授权后，方可按规程分析一致性、配对差异及效应量。没有任何真实专家统计结果。

[复现清单](manifest.json)记录环境、构建命令、源文件与全部输出摘要。发布要求两次独立构建逐字节一致，且 F0、未暴露集与 A–D 守卫均通过。""")
    (folder/"thesis_evaluation_v3_report.md").write_text("\n\n".join(lines)+"\n", encoding="utf-8")
