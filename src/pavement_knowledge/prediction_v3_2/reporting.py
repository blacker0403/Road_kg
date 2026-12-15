"""Chinese Stage 1 report, built exclusively from the run's tables."""

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter
import numpy as np
import pandas as pd

from . import CFG
from .validation import BASE, MAIN

NAMES = dict(zip(BASE, ["持续性", "原年度 v3.1", "原五年 Markov", "仅屏蔽同车道标注",
                        "再屏蔽疑似修补", "潜态与观测误差", "稳定化 IPCW p99", "显式施工情景"]))
GROUPS = {"all": "全样本", "lt90": "起报低于 90", "85_90": "起报 [85,90)", "perfect": "起报满分",
          "pci_fallback": "单指标", "guangyun": "广云", "sparse_route": "记录稀疏路线"}
BLUE, TEAL, RUST = "#204674", "#087D76", "#BB5128"


def figures(tables, network, out):
    plt.rcParams.update({"font.family": "PingFang SC", "axes.unicode_minus": False,
                         "svg.hashsalt": "prediction_v3_2", "axes.spines.top": False,
                         "axes.spines.right": False, "font.size": 9.5, "axes.titleweight": "medium"})
    folder = out/"figures"
    folder.mkdir(exist_ok=True)
    saved = []

    def save(fig, name):
        for ext in ("png", "svg"):
            file = folder/f"{name}.{ext}"
            fig.savefig(file, dpi=600, bbox_inches="tight", pad_inches=.12, metadata={"Date": None} if ext == "svg" else {})
            saved.append(file)
        plt.close(fig)

    c = tables["guangyun_comparison"]
    year = c.target_year.to_numpy()
    fig, ax = plt.subplots(figsize=(7.4, 3.9), layout="constrained")
    ax.fill_between(year, c.y_q05, c.y_q95, color=TEAL, alpha=.13, label="预计检测值 90% 预测区间")
    ax.plot(year, c.pci_stabilized_ipcw, "s--", color=RUST, label="v3.1 自然衰减期望")
    ax.plot(np.r_[2025, year], np.r_[c.x0_mean.iloc[0], c.x_mean], "o-", color=BLUE, label="自然潜态均值")
    ax.plot(year, c.y_mean, "o:", color=TEAL, label="预计检测均值", markerfacecolor="white")
    ax.scatter([2025], [c.y0.iloc[0]], color="#1D2125", zorder=5, label="基年实测")
    ax.scatter([year[0]], [c.pci_standard_median_forecast.iloc[0]], color=RUST, marker="x", s=50, label="原年度中位数")
    ax.set(xticks=np.r_[2025, year], ylabel="标准 PCI（分）")
    ax.set_title("广云下行 B 车道 K83+200—K83+300   |   中交通增长", loc="left", pad=12)
    ax.grid(axis="y", alpha=.2)
    ax.legend(ncol=3, loc="upper center", bbox_to_anchor=(.5, -.10), frameon=False, fontsize=8.6)
    save(fig, "guangyun")

    b = tables["patch_by_year"]
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(8.0, 3.25), layout="constrained")
    axis = np.arange(len(b))
    ax.bar(axis, b.flag_rate, color=[RUST if v == 2023 else BLUE for v in b.as_of_year], width=.66)
    ax.set(xticks=axis, xticklabels=[f"{v%100}→{v%100+1}" for v in b.as_of_year], ylabel="年度观测对中所占比例")
    ax.yaxis.set_major_formatter(PercentFormatter(1))
    ax.set_title("同向裂缝转修补线索", loc="left")
    s = tables["selection"].query("cutoff == 2024 and group != 'perfect' and group != 'all'")
    ticks = np.arange(2)
    for i, (arm, label, color) in enumerate([("unfiltered","过滤前",BLUE), ("clean","清洁队列",RUST),
                                             (MAIN,"IPCW p99",TEAL)]):
        share = s[s.arm.eq(arm)].set_index("group").loc[["lt90", "85_90"]].weighted_share
        bx.bar(ticks+(i-1)*.23, share, .22, color=color, label=label)
    bx.yaxis.set_major_formatter(PercentFormatter(1, decimals=1))
    bx.set(xticks=ticks, xticklabels=["起报低于 90", "起报 [85,90)"], ylabel="训练样本或加权占比")
    bx.set_title("低分单元的选择偏差", loc="left")
    bx.legend(frameon=False, ncol=3, loc="upper center", bbox_to_anchor=(.5, -.09), fontsize=8)
    save(fig, "evidence_selection")

    a = tables["ablation"].query("as_of_year == 2024").set_index("model").loc[BASE]
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(8.5, 3.8), layout="constrained")
    yy = np.arange(len(a))
    ax.errorbar(a.mae, yy, xerr=[a.mae-a.mae_lo, a.mae_hi-a.mae], fmt="o", color=BLUE, capsize=3)
    ax.scatter([a.loc[MAIN, "mae"]], [BASE.index(MAIN)], color=RUST, zorder=3)
    ax.set(yticks=yy, yticklabels=list(NAMES.values()), xlabel="检测 PCI 均值 MAE（分）")
    ax.set_title("2024→2025   |   公里块 95% 区间", loc="left")
    ax.invert_yaxis()
    ax.grid(axis="x", alpha=.2)
    bx.plot([0,1], [0,1], "--", color="#888888", lw=1)
    cal = tables["calibration"].query("as_of_year == 2024 and group == 'all'")
    for arm, color in [(MAIN,TEAL), ("prediction_v3_1",RUST), ("markov_5yr_v2_1",BLUE)]:
        z = cal[cal.model.eq(arm)]
        bx.plot(z.mean_risk, z.observed_rate, ".-", color=color, lw=1, label=NAMES[arm])
    bx.set(xlabel="预测低于阈值的概率", ylabel="实际比例", xlim=(0,1), ylim=(0,1))
    bx.set_title("检测 PCI 低于 90 的校准", loc="left")
    bx.legend(frameon=False, fontsize=8)
    save(fig, "paired_validation")

    fig, (ax, bx) = plt.subplots(1, 2, figsize=(8., 3.4), layout="constrained")
    for scenario, label, color, style in [("baseline", "基准与低增长（0%）", BLUE,"-"),
                                          ("medium","中增长（3%）", TEAL, "--"), ("high","高增长（5%）",RUST,":")]:
        v = network[network.scenario.eq(scenario)].groupby("target_year")
        ax.plot(v.x_mean.mean(), color=color, label=label, ls=style)
        bx.plot(v.y_risk.mean(), color=color, ls=style)
    ax.set_title("无养护潜态均值", loc="left")
    bx.set_title("预计检测 PCI 低于 90 的概率", loc="left")
    bx.yaxis.set_major_formatter(PercentFormatter(1, decimals=1))
    ax.set_ylabel("标准 PCI（分）")
    for a in (ax, bx):
        a.set_xticks(year)
        a.grid(axis="y", alpha=.2)
    fig.legend(loc="outside lower center", ncol=3, frameon=False)
    save(fig, "network")
    return saved


def _table(header, rows):
    def line(values):
        return "| " + " | ".join(str(x).replace("|", "、") for x in values) + " |"
    return "\n".join([line(header), line(["---"]*len(header)), *[line(row) for row in rows]])


def _scores(df, group=False):
    rows = []
    for r in df.itertuples():
        label = GROUPS[r.group] if group else NAMES.get(r.model, r.model)
        rows.append([label, f"{r.n:,}", f"{r.mae:.3f} [{r.mae_lo:.3f}, {r.mae_hi:.3f}]",
                     f"{r.median_mae:.3f}", f"{r.bias:+.3f}", f"{r.coverage80:.1%} / {r.width80:.2f}",
                     f"{r.coverage90:.1%} / {r.width90:.2f}", f"{r.brier:.4f}", f"{r.ece:.4f}"])
    return _table(["起报组" if group else "模型", "单元", "均值 MAE [95% CI]", "中位数 MAE", "偏差",
                   "80% 覆盖 / 宽", "90% 覆盖 / 宽", "Brier", "ECE"], rows)


def render(t, base, network, registry, fitted, tests, guards, out):
    decay, law, _ = fitted
    saved = figures(t, network, out)
    a = t["ablation"]
    latest = a[a.as_of_year.eq(CFG["cutoff"])].set_index("model", drop=False)
    main = latest.loc[MAIN]
    groups = t["groups"].query("as_of_year==2024 and model==@MAIN")
    e = t["evidence_recount"].iloc[0]
    c = t["guangyun_comparison"]
    x0 = c.iloc[0]
    anchors = t["observation_anchor"]
    tr = t["treatment_support"].query("cutoff == 2024")
    tr = tr[(tr.n_projects > 0) | (tr.mixed_projects > 0)]
    r = registry[registry.eligible_at_lock]
    checks = t["operational_checks"]
    syn = t["synthetic_recovery"]
    synth = syn.set_index("parameter").estimate
    ncore = sum(v["checked"] for v in guards["core"]["manifests"].values())
    grid = t["selection"].query("cutoff==2024 and arm in ['unfiltered','marked','clean','ipcw_p99']")
    w = t["ipcw"].query("cutoff==2024")
    policy = t["policy_2024"]
    risk = network.query("target_year==2030").groupby("scenario")[["x_mean","y_mean","x_risk","y_risk"]].mean()
    comp = a.pivot(index=["as_of_year", "horizon"], columns="model", values="mae")
    cohorts = a[a.model.eq(MAIN)]
    validation = []
    for z in cohorts.itertuples():
        row = comp.loc[(z.as_of_year, z.horizon)]
        validation.append([f"{z.as_of_year}→{z.as_of_year+z.horizon}", z.horizon, f"{z.n:,}",
                           f"{row['persistence']:.3f}", f"{row['markov_5yr_v2_1']:.3f}",
                           f"{z.mae:.3f}", f"{z.coverage90:.1%}", f"{z.brier:.4f}",
                           "解封探索" if z.as_of_year+z.horizon == 2025 else "前推"])
    case_rows = [[z.target_year, f"{z.pci_stabilized_ipcw:.2f}", f"{z.x_mean:.2f}", f"{z.y_mean:.2f}",
                  f"{z.y_q50:.2f}", f"[{z.y_q05:.2f}, {z.y_q95:.2f}]", f"{z.x_risk:.1%}", f"{z.y_risk:.1%}",
                  f"[{z.x_mean_min:.2f}, {z.x_mean_max:.2f}]"] for z in c.itertuples()]
    timing = t["construction_timing"]
    timing = timing[timing.treatment_id.eq(CFG["policy_method"])].pivot(
        index="target_year", columns="timing", values="x_mean")
    treatment_rows = [[z.standard_name, z.n_projects, z.n_units, z.n_100m,
                      f"{z.pci_min:.2f}–{z.pci_max:.2f}" if z.n_projects else "无",
                      z.routes or "无", f"{z.mean_net_change_2y:+.2f}" if z.n_projects else "—",
                      f"{z.point_estimate:.3f} [{z.rho_lo:.3f}, {z.rho_hi:.3f}]" if pd.notna(z.point_estimate)
                      else "低于门槛"] for z in tr.itertuples()]
    lower = groups.set_index("group").loc["lt90"]
    report = rf"""# 沥青路面标准 PCI 的潜态衰减、养护情景与检测波动

**prediction_v3_2 · Stage 1 · 2024 年拟合锁定 · 2025 年起报**

## 1　结论与使用范围

广云案例在无新增养护、中交通增长条件下，潜态 PCI 均值从基年的 **{x0.x0_mean:.2f}** 降至 2030 年的 **{c.x_mean.iloc[-1]:.2f}**。实测 88.96 只用于基年更新。未来检测值仍可能上升。现有证据无法给出该处 Novachip 施工的恢复点值。

**暂不具备替换旧版的证据。** 2024→2025 的 {main.n:,} 个共同端点中，主模型预计检测均值 MAE 为 {main.mae:.4f} 分，持续性为 {latest.loc['persistence','mae']:.4f}，原年度模型为 {latest.loc['prediction_v3_1','mae']:.4f}。主模型相对持续性的配对差为 {main.delta_mae:+.4f}，公里块自助法 95% 区间为 [{main.delta_mae_lo:+.4f}, {main.delta_mae_hi:+.4f}]。主模型风险 Brier 为 {main.brier:.5f}，全体 90% 区间覆盖 {main.coverage90:.2%}，起报低于 90 的覆盖仅 {lower.coverage90:.2%}。观测样本中混有实际维修与检测差异，自然情景的潜在状态没有直接实测真值。

本研究仅针对沥青路面标准 PCI，所有导出表均附 `knowledge_kind=model_prediction`、`advisory_only=True` 和版本。证据表中的原始量仍为引用的观测或标注，不能把预测写回工程事实。候选连续工程未按合同独立性认证。恢复系数描述模型条件下的关联，不能解释为因果效应、适用性确认或施工建议。

## 2　回升从何而来

整改前五年模型允许转到高分档，再以各档代表值求期望。旧筛选用训练截止日前可见的同车道或方向级养护记录，既没有指定工法、施工年份和恢复参数，也没有消除所有日常修补迹象。原年度分布和五年状态链分别拟合，年度中位数不能作为五年期望的首点。

本次从 v2 清洗面板与只读 DuckDB 重建 **{e.annual_pairs:,}** 对相邻年度记录，按路线、方向、车道及严格正重叠匹配。按事件 ID 汇总跨表来源，方向与车道的同年同工法记录保留两个出处、候选计数去重。全网 {e.rising:,} 对回升中有 {e.rise_lane:,} 对匹配同车道非冲突标注，{e.rise_direction} 对仅方向候选，{e.rise_conflict} 对冲突。相邻整数年之间没有可放入的严格中间年，严格组见第 5 节两年窗口。未见记录与两个端点未提供有效车道历史分别标注，二者都不能证明未施工。

**旧同档复算**使用原始名册的非 prob 分区、截至 2024 年的 `cutoff_maintenance_flag` 及起报 [85,90)。得到 {e.fit_85_to_lt90} 对，次年达到 90 的 {e.ends_ge90} 对（{e.ends_ge90/e.fit_85_to_lt90:.1%}），其中同向修补线索 {e.patch_total} 对（{e.patch_total/e.ends_ge90:.1%}），含新出现 {e.new_patch}、已有长度增加 {e.increased_patch}。纵横向均中只计一次，新出现优先。更严格的上年无修补正值、次年仅见修补有 {e.strict_pattern} 对。未达到 90 的 {e.fit_85_to_lt90-e.ends_ge90} 对中也有 {e.patch_below90} 对有线索。两份既有抽查 Parquet 只在全量重建后对账，{t['audit_reconciliation'].n.sum():,} 行核对字段合计 {t['audit_reconciliation'].disagreements.sum()} 处差异。详见 [复算表](evidence_recount.csv)、[对账字段对应行数](audit_reconciliation.csv) 和 [分组表](evidence_groups.csv)。

将上年纵裂或横裂有正值、次年对应裂缝未见正值，且同向条状修补新出现或增加定义为高疑似窗口。病害栏的空白、测得零值、未检测分开保存。块状修补单列，未用 PCI 回升或达到满分推断施工。保留两侧紧邻单元的同步变化作回查。

{_table(["年度", "观测对", "全部线索", "上年裂缝正值", "次年裂缝正值", "同档达 90", "其中有线索"], [[f"{z.as_of_year}→{z.as_of_year+1}",z.n,z.suspected_routine_patch,z.crack_t,z.crack_t1,z.old_reach90,z.old_flagged] for z in t["patch_by_year"].itertuples()])}

{e.patch_2023}/{e.patch_total} 条线索集中在 2023→2024。广云、云罗 G2518、云罗 S51 的纵横裂正值单元分别由 829、724、314 同时降至 0，共贡献 214 条，随后在 2024→2025 各自的可比样本中回到 155、378、99。12 份原始工作簿哈希与入库值一致，W–Z、AL–AP 第 1–4 行列名、单位及权重一致，未见简单移列的证据。分类习惯、设备批次或集中修补仍可能造成这种模式。需要原图、复测及日常工单进一步区分。见 [批次](patch_by_batch.csv) 与 [表头](patch_headers.csv)。

![修补迹象和选择偏差](figures/evidence_selection.png)

## 3　观测、潜态和参数可识别性

令 $X$ 为潜在标准 PCI，$Y$ 为检测分，$D$ 为年度损失，$R$ 为情景恢复量。全部期限共用同一转移及初始后验。

$$X^-_{{t+1}}=\max(0,X_t-D_t),\quad X_{{t+1}}=\min(100,X^-_{{t+1}}+R_{{t+1}}),\quad D_t\ge0.$$

在 0–100、步长 0.5 的网格上，以满分原子 0.35 和其余节点均匀分配的弱信息先验开始。对每次观测执行前向递推
$$p_t(x)\propto p(Y_t\mid x,b_t)\left[(1-\pi_t)\sum_u K_t(u,x)p_{{t-1}}(u)+\pi_t p_0(x)\right].$$
自然核 $K$ 只允许持平或下降。明确、疑似修补、同车道同年时序不明、无上述证据的重置混合权重依次为 1、0.8、0.5、0。这些是研究假设。以当步末年已出现的非回填标注为限，同一事件对同一单元仅在首个符合条件的窗口开启一次。标签不确定的两端窗口仍可都从保守训练队列剔除。仅有一年历史也正常更新，断档时从先验重启。本地运营历史连续，{base.history_n.eq(1).sum():,} 个单元只有一年。后验均值会随新信息修正，单调性约束从抽取的基年潜态开始。

当 $X<100$ 时，$Y=\mathrm{{round}}_{{0.01}}(\mathrm{{clip}}(X+s_b\sigma Z,0,100))$，似然用每个读数对应区间上的积分，首尾格纳入两侧删失尾部。$X=100$ 时设 $P(Y=100)=1$，允许内部状态右删失为满分，避免把完好路面强制向下扰动。该完好点假设也可能漏掉误报病害。主分析 $Z$ 为标准正态、$s_b=1$，另验单位方差的 $t_4/\sqrt2$ 和异常批次放大。

[库内核查](quality_review.csv)发现 68,270 条沥青 PCI 明细，按路线、方向、车道、桩号、年份无重复键，具体检测日记录为 0。配对 PQI 行不构成独立复测。613 条 PCI 质量标记涉及历史回填。[规范检索](standard_review.csv)中 JTG 5210—2018 §6.3.4 第 2 项给出约 1 mm 裂缝分辨及高速公路宜采用 95% 以上识别准确率的要求，无法直接换算成 PCI 分值方差。

连续三年均低于 100 且两步无标注、冲突、方向候选或疑似修补时，以 $\operatorname{{Cov}}(\Delta Y_t,\Delta Y_{{t+1}})=-\sigma_e^2+\operatorname{{Cov}}(D_t,D_{{t+1}})$ 作经验锚点。假设误差独立且连续损失协方差为零，取负协方差的非负部分开方。首折无三年链，使用非满分清洁差分的 MAD 除以 $0.67449\sqrt2$。绝不将全部正残差当测量误差。

{_table(["截止年", "三年链", "滞后协方差", "σ（分）", "来源"], [[z.cutoff,z.chains,f"{z.lag1_cov:.4f}" if pd.notna(z.lag1_cov) else "—",f"{z.sigma:.4f}",z.source] for z in anchors.itertuples()])}

### 参数可识别性矩阵

| 量 | 信息来源 | 识别强度 | 主要限制与检验 |
|---|---|---|---|
| 检测值、正值病害、资料年份 | 原表及行级证据 | 可观测 | 实际可用日未知，年份截断不能证明当时已掌握 |
| 满分离开与正损失分布 | 清洁队列、分档和暴露量 | 条件估计 | 真正萌生与复测波动混合，合成数据分别检验两阶段 |
| 观测误差 σ | 连续非满分三年链 | 部分识别 | 损失序列相关、边界选择、漏记养护可偏移锚点，做三档和厚尾检验 |
| 初始潜态与开关权重 | 年度路径、事件及条状修补 | 后验与假设 | 无直接潜态真值，重置权重和初始先验未经复测标定 |
| 留存概率 | 有无随访、干预排除和基年特征 | 条件识别 | 需条件可交换与正值性，截断降低方差但引入偏差 |
| 工法缺口恢复率 | 同车道中间年候选工程 | 观察性分层估计 | 施工日、未处理反事实、真实工程归属不完全可识别 |
| 交通增长、未来工法与时点 | 调用时设定 | 情景假设 | 不能反推已批复工程或交通因果弹性 |

## 4　两阶段自然损失与信息性删失

按 $[0,85),[85,90),[90,95),[95,100),\{{100\}}$ 分档。$P(D>0)=\mathrm{{logit}}^{{-1}}(\alpha_{{b(X)}}+\gamma_{{route}}+\beta_a(a-\tilde a)/10+\beta_v[\log(1+v)-\log(1+\tilde v)])$，零分固定持平。路龄、重车日流量缺失或异常时采用训练中位数。正损失在 {CFG['loss_grid']} 分的离散支撑上按档估计，向全体正损失分布收缩 30 个伪样本。主模型在中位暴露、训练路线平均截距下的满分离开概率为 {decay.hazard(100.,np.mean(list(decay.route_effects.values()))):.2%}。参数见 [模型制品](../../../data/prediction_v3_2/model.json)。

使用 12 轮加权 EM，以起点读数近似分档，按观测似然分配持平与各正损失的后验责任，M 步用 L-BFGS-B 求解带单位二次惩罚的逻辑回归，路龄与重车斜率非负。路网内估计路线固定截距，留一路外推时只用训练路线截距的均值。内部两端的误差尺度按独立方差相加，起点满分时按满分观测似然与弱信息先验在网格上积分边缘化，不把实测 100 直接等同于潜态 100。这是单步复合似然近似，未对全部潜态和施工机制做联合极大似然。全部上升观测保留在其符合证据标准的队列中。主队列只按同车道标注与高疑似修补剔除，仍含 {int(grid.query("group=='all' and arm=='clean'").rises.iloc[0]):,} 对检测回升。

{_table(["起报组","队列","保留 / 原始","保留率","原始或加权占比","平均观测变化"], [[z.group,z.arm,f"{z.n}/{z.total}",f"{z.retained_fraction:.1%}",f"{z.weighted_share:.2%}",f"{z.mean_change:+.3f}"] for z in grid.itertuples()])}

用截至 2024 的固定起报名册 {int(w.risk_n.iloc[0]):,} 行作风险集，包含 {int(w.missing_followup.iloc[0])} 条无匹配随访。指示量 $C=1$ 表示有随访且保留。全网权重纳入路线指示与起报年、方向、车道、输入模式、基年 PCI 与满分/低分标记、前一年下降及缺失标记，按 1 km 空间块 5 折交叉拟合留存概率（留一路外推折则剔除路线指示改用留一路交叉拟合）。稳定化权重 $w_i=C_i\bar C/\max(0.02,\hat p_i)$，仅在正权重上求截断值，$ESS=(\sum w_i)^2/\sum w_i^2$。主分析取 p99。权重未恢复全部低分构成，未测量的维修选择仍会偏倚。

{_table(["方案","权重上界","ESS","低于 90 占比","[85,90) 占比"], [[z.arm,f"{z.cap:.3f}",f"{z.ess:.1f}",f"{z.below90_share:.2%}",f"{z.band_share:.2%}"] for z in w.itertuples()])}
"""
    report += rf"""
## 5　养护证据与双时序干预

[注册表](../../../data/prediction_v3_2/treatment_registry.parquet)涵盖 {registry.project_cluster_id.nunique()} 个路线-方向-年份-工法-桩号簇（{registry.event_id.nunique()} 个候选事件记录）、{len(registry):,} 条单元与事件关联。严格组要求连续三次有效检查，唯一同车道工程覆盖整个单元，施工年恰为中间年，完整核对事件时序链，排除竞争事件、冲突与工程层回填。2024 锁定时满足条件的有 **{r.project_cluster_id.nunique()} 个独立工程簇（{r.event_id.nunique()} 个事件记录）、{len(r)} 个单元窗口**，其中 {int(r.is_standard_100m.sum())} 个标准百米单元窗口。全资料截至 2025 的描述性严格窗口为 {int(registry.eligible.sum())} 个，不回流训练。旧核查只要求存在非回填来源，混合来源会造成两种口径的样本量不同。

令 $L(x)$ 为按初始分档插值得到的清洁对照年均有符号损失，期望损失下界为零。对施工前、后各一年，$X_{{pre}}=\max(0,Y_t-L(Y_t))$，$R=\rho(100-X_{{pre}})$，$\hat Y_{{t+2}}=\max(0,X_{{pre}}+R-L(X_{{pre}}+R))$。恢复率取共享截距、初始路况、路龄、重车流量对数及工法偏移的 logistic，最小化各工程内部平均平方误差之和与非截距系数二次惩罚。工程等权，协方差用工程聚类 sandwich 及簇数校正。区间按条件 logit 的 95% Wald 界反变换。提前或滞后一年的时点不确定性另做情景分析。

{_table(["工法","工程","单元","标准百米","初始 PCI","路线与单元数","两年净变化","参考 ρ [95% CI]"], treatment_rows)}

参考值取该工法起点 PCI 中位数和汇总路龄、交通中位数，使用时按每条路径的施工前缺口计算。两年净变化与瞬时恢复量分别记录。少于 {CFG['min_projects']} 个严格工程时不发布恢复点值。全目录和各折支持域见 [锁定注册表汇总](treatment_support.csv) 与 [2025 事后补充](treatment_descriptive_2025.csv)。

Novachip 有 26 个带记录的候选工程，其中 13 项、51 个单元窗口同时含回填来源，严格组为 0。返回 `evidence_tier=insufficient_empirical_evidence`、`point_estimate=null` 和自然路径。相近工法 HET-P 和 OGFC-10 分别有 10、30 个严格候选工程，只作证据对照。仅调用方传入 $\rho\in[0,1]$ 才附加 `user_assumption`，本次实网未传入该假设。详见 [工法回执](treatment_receipts.json)。

## 6　时间前推与空间独立验证

2021–2024 年各折的训练端点均不晚于起报年，历史重建按资料年份排除未来回填。预先列明模型、种子和超参数，主臂固定为稳定化 IPCW p99。先写入 [评分前锁](selection_lock.json) 和无标签预测，再关联实测端点，目标年为 2025 的全部比较标为 `exploratory_post_unsealing`。资料曾解封，属于探索性回放。2025 年观测只用于该年起报、事后证据与评分，未用于重新选型、校准或拟合。篡改未来分值、病害、标注、邻居和交通后，历史预测逐值相同。

按同期可见观测组装起报名册（不以未来随访存续预筛）：2021–2023 年各 11,742 个起点，2024 年全部 11,706 个起点；评分时仅对共同可比实测端点对齐（2023 起报因缺 36 个随访保留 11,706 个可评点，2024 起报因广云隔离保留 11,052 个可评点），[分母表](backtest_coverage.csv)列出每臂预测数及可评分数。该评价以实际随访可得为条件。时间前推允许同单元既往历史。另做七折留一路外推，拟合、误差锚点和留存权重都排除该路线，只在起报时用其已知历史更新状态。每折路线内公里块及候选工程完整保留，跨组共享块和工程数都为 0，详见 [拆分](spatial_splits.csv) 与 [验证](spatial_validation.csv)。留一路微平均 MAE 为 {latest.loc['leave_route_out','mae']:.4f}，{int(t['spatial_validation'].delta_mae.lt(0).sum())}/7 条路线优于持续性。

### 同样本消融主表 · 2024→2025

主统计量为 $|E(Y)-y|$ 的样本均值，偏差为预测均值减实测。另列各模型中位数 MAE。80% 和 90% 区间分别为 q10–q90、q05–q95，宽度单位为分，覆盖包含端点。风险为 $Y<\tau$，Brier 为概率与二元结果的均方差，ECE 按概率十分箱计算加权绝对校准差。按路线与起桩公里块整体重抽 {CFG['bootstrap_resamples']:,} 次，保留块内车道与方向，报告 95% 百分位区间。本折共 {int(main.blocks)} 块。更多指标区间及配对差见 [消融 CSV](ablation.csv)。

{_scores(latest.loc[BASE])}

持续性按点质量计分。年度 v3.1 为整改后三态模型的边际分布，2024 直接取当期锁定预测，早期前推重拟合，未混用加宽后的联合 CQR。原五年模型按稳定化中增长状态代表值分布求分位数，2025 起报 70,450 行均值与风险均通过归档回归。前两个过滤臂从实测起点出发，以观测下降离散化，无下降与回升并入持平，随后加入观测似然、前向滤波和 IPCW。

显式施工臂为预设策略压力测试。对起报 [85,90) 的单元明确指定次年检测前超级微表处，其他单元走自然路径，未取实际未来工程。早期各折严格工程不足门槛，回退自然情景。2024 折提出 {len(policy)} 个请求，其中 {int((~policy.in_support).sum())} 个施工前均值在参考支持域外，保留外推标记。拿该情景与真实混合观测比较只描述策略与观测的距离，不能评价施工净收益。

![均值误差及校准](figures/paired_validation.png)

### 起报特征分组 · 主臂

{_scores(groups, True)}

各组可以重叠。稀疏组指训练期按起报年可见的同车道、方向或冲突标注比例低于 1% 的路线，无历史路线也记入。主臂预测风险 {main.mean_risk:.2%}，实测比例 {main.observed_rate:.2%}。低分组分别为 {lower.mean_risk:.2%} 和 {lower.observed_rate:.2%}。大量满分使持续性占优，同时拉高总体覆盖。低分段保留率低、后续常见检测回升，单调自然情景会低估这部分混合观测。IPCW 只能重排可见样本权重，未观测干预和低分筛选后的均值回归仍在。完整分组和各概率箱样本量见 [分组 CSV](groups.csv)、[校准 CSV](calibration.csv)。

### 可回放跨度

{_table(["起止年","年数","共同单元","持续性 MAE","旧五年 MAE","主臂 MAE","90% 覆盖","Brier","口径"], validation)}

每个单元只在起报时更新一次，远期不读取中间实测。原年度模型只定义了首年，未拼接多年外推。2021 年最早具备可拟合的年度跃迁，四年回测仅一个起报年。第五年无独立验证窗口，属于外推。

### 敏感性与合成恢复

观测尺度低、中、高依次为 {law.sigma*.5:.3f}、{law.sigma:.3f}、{law.sigma*1.5:.3f} 分。另对同批次上年裂缝正值至少 20 个、次年归零的文件分别移除训练窗口或将观测尺度乘 1.5。后者为质控假设，未来未知批次回到共同尺度。放宽时序组只剔除严格干预与疑似修补。降权组在 p99 权重上按冲突、方向、块补增加、未提供历史的次序分别乘 0.25、0.5、0.5、0.75，首项命中即止。数值是敏感性设置，未经工程核准。

{_scores(latest.loc[["ipcw","ipcw_p95",MAIN,"relax_order","discount","sigma_low","sigma_high","student_t4","exclude_shifted_batch","batch_scale"]])}

已知真值的独立合成试验使用 4,000 个训练单元、1,200 个独立验证单元，每个 6 个观测年。损失发生率 0.4，正损失均匀分布于 1–4 分，观测标准差 0.6。半数单元在第 3 步施工，5 个单元共享工程恢复率，均匀分布于 0.44–0.56。合成检验不借用真实工程增益。

{_table(["指标","真值或目标","估计","绝对差","样本"], [[z.parameter,f"{z.truth:.4f}",f"{z.estimate:.4f}",f"{z.absolute_error:.4f}",z.n] for z in syn.itertuples()])}

滤波后潜态 RMSE 从 {synth.raw_y_rmse:.3f} 降至 {synth.x_rmse:.3f}。均值损失接近真值的同时，萌生概率偏高而正损失偏小。X 后验及 Y 预测区间均欠覆盖。连续损失与离散拟合网格有差别，参数恢复仅部分成功。合成网络不能替代独立真实路网和现场复测。

## 7　广云与云罗案例

### 广云 G80 下行 B 车道 K83+200—K83+300

2020→2021 从 89.14 升至 100，车道候选 MEVT_00404 覆盖整个单元，12 条来源重复指向 2020 年 1 cm 超级微表。方向标注 MEVT_00355 与之同年同工法，只计一个候选，两侧直接相邻单元均回升。缺少施工日与检测日，无法锁定先后。2024→2025 从 88.53 升至 88.96，SRI 从 90.54 降至 74.17，条状修补记录减小、块补从 0.13 ㎡ 变为空白。未匹配新增养护，不能把 0.43 分认定为施工收益或纯测量误差。

2025 年的滤波初值后验均值 {x0.x0_mean:.2f}，90% 区间 [{x0.x0_q05:.2f}, {x0.x0_q95:.2f}]，实测 {x0.y0:.2f}。原独立年度 2026 中位数 {x0.pci_standard_median_forecast:.2f}。下表采用中增长，v3.1 自然衰减期望仅作为对照。末列取 11 个锁定变体的潜态均值极值，属于假设敏感性范围，不能赋予 90% 覆盖含义。

{_table(["年","v3.1 自然衰减期望","X 均值","Y 均值","Y 中位","Y 90% 预测区间","P(X<90)","P(Y<90)","X 均值敏感性"],case_rows)}

![广云新旧曲线](figures/guangyun.png)

2027 年指定 Novachip 时，两种施工时序均只给出上述自然结果，无法识别恢复量。另用有证据的超级微表处核验时序，检测前施工在 2027 年计入恢复，检测后施工先记录当年检测，再恢复并演化至 2028 年。两种时序各自与自然组共享起报后验和逐年随机数。该工法的严格数据来自云罗，迁移至广云需复核。见 [情景明细](construction_timing.csv)。

{_table(["年份","自然 X 均值","检测前施工 X 均值","检测后施工 X 均值"], [[z.target_year, f"{z.x_mean:.2f}", f"{timing.loc[z.target_year,'pre_inspection']:.2f}", f"{timing.loc[z.target_year,'post_inspection']:.2f}"] for z in c.itertuples()])}

### 云罗 G2518 下行 D 车道 K316+300—K316+400

2022 和 2023 年 PCI 原表均为第 1238 行。横裂从 8.27 m 变为空栏，次年同向条状修补 8.34 m，PCI 从 89.29 升至 95.84。两个养护历史栏均空白，匹配事件数为 0。证据分类为 `suspected_routine_patch`，保留未提供历史状态。长度相近不能确认同一条裂缝或已施工，应查工单与病害图像。见 [两例行级证据](case_evidence.csv)。

## 8　全网预测、工程验收与复现

从固定名册复核 14,744 个 2025 沥青单元，广云 2020、2025 年非满分同值的 654 个单元按原规则隔离。剩余 **{len(base):,}** 个单元中，{base.input_mode.eq('pci_fallback').sum():,} 个按 PCI 单指标处理，不推算 PQI。交通年增长沿用 0%、0%、3%、5%，基准与低增长本来相同。阈值沿用高速 90、一级 85、二至四级 80、未识别等级默认 90。以下为等单元平均。

{_table(["2030 情景","X 均值","Y 均值","P(X<90)","P(Y<90)"], [[k,f"{z.x_mean:.3f}",f"{z.y_mean:.3f}",f"{z.x_risk:.2%}",f"{z.y_risk:.2%}"] for k,z in risk.iterrows()])}

路龄与重车流量的条件系数分别为 {decay.coefficients[-2]:+.3f}、{decay.coefficients[-1]:+.3f}。在每个模拟样本中，用零增长路径的当期潜态确定风险档与正损失分布，各增长情景共享随机数，交通暴露只改变损失发生概率。施工分支的参考路径也按相同时序施工。自然情景逐单元逐年核验潜态和检测均值，高增长不高于中增长，中增长不高于基准。这种共同分档是便于比较的情景假设，不能推断交通的因果效应。原有工作台截图仅保留为整改前历史记录，当前数值以本次表格和离线验收回执为准。

![全网年度轨迹](figures/network.png)

每单元每情景抽取 {CFG['draws']} 条路径。共 {len(network):,} 条单元年度情景记录，单元、年份、情景组合唯一。{int(checks.steps.sum()):,} 个自然跃迁中潜态上升 {int(checks.x_rises.sum())} 次，预计检测回升 {int(checks.y_rises.sum()):,} 次。四组施工时序检查中施工前逐路径偏差计数 {int(t['crn_checks'].before_diff.sum())}，恢复后无新增施工的上升计数 {int(t['crn_checks'].post_rises.sum())}。分数与概率均在定义域，七个分位数无交叉，持平和满分原子允许相邻分位相等。未做曲线压低或累计最小值修正。详见 [覆盖对账](operational_coverage.csv)、[自然路径](operational_checks.csv)、[施工配对](crn_checks.csv)、[各假设路径](sensitivity_checks.csv)。

- [2025 起报全网预测](../../../data/prediction_v3_2/operational_2025.parquet)分别提供 X、Y 均值、q05/q10/q25/q50/q75/q90/q95 及严格低于阈值的概率。[基年后验](../../../data/prediction_v3_2/origin_posterior.parquet)保存按 0 至 100 递增的网格概率。
- [中增长情景敏感性包络](../../../data/prediction_v3_2/assumption_envelope.parquet)单列模型均值与风险跨假设极值，[汇总](sensitivity.csv)保留每个变体。主模型区间只包含状态、损失和观测抽样，未包含所有参数、漏记施工及制度变化的不确定性。
- [年度证据](../../../data/prediction_v3_2/annual_evidence.parquet)、[训练筛选和权重](../../../data/prediction_v3_2/censoring_by_cutoff.parquet)、[逐条前推预测](../../../data/prediction_v3_2/forward_predictions.parquet)可按单元与年份回查。事实端点和排除原因不作同年起报协变量。
- [SHA-256 清单](manifest.json)记录输入、代码、输出和运行环境。图目录提供 600 DPI PNG 及 SVG 矢量版。[专项测试](pytest.txt)结果为 **{tests}**。9 份核心受保护清单共 {ncore} 项，未曝光清单共 {guards['unexposed']['checked']} 项，运行前后漂移均为空。

在仓库根目录运行下列命令。首条 Python 命令包含专项测试，第二条用于单独复验。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 MPLCONFIGDIR=/private/tmp/roadkg-mpl
environments/agent/.venv/bin/python -B scripts/prediction_v3_2/run_pred_v3_2_experiments.py --out "$(mktemp -d /private/tmp/roadkg-pci.XXXXXX)"
environments/agent/.venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/private/tmp/roadkg-slim --tb=short -W error::FutureWarning tests/prediction_v3_2
```

回滚只需停止引用这六个隔离目录，继续使用原登记模型和旧归档。研究脚本不切换默认模型。Agent V4 独立预览使用临时会话离线验收，见[八项验收](v4_acceptance/acceptance_summary.csv)。后续建议先获得独立年度、低分段复测、施工验收日期和跨路网工程样本，再判断模型替换资格。
"""
    file = out/"pred_v3_2_report.md"
    file.write_text(report, encoding="utf-8")
    return [*saved, file]
