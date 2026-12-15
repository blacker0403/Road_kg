"""Print figures from the same long-form estimands used in the thesis tables."""
from itertools import combinations
from pathlib import Path
import warnings

import matplotlib as mpl
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text
from matplotlib.ticker import MaxNLocator, PercentFormatter
import numpy as np
import pandas as pd
from PIL import Image

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v3 import load_catalog, load_config
from pavement_knowledge.decision_v3.engineering_ledger_exporter import stake
from pavement_knowledge.research_v3_ui.audit import contrast
from . import C, ROOT
from .decision_stats import corridor
from .prediction_stats import LOW

INK, MUTED, HAIR = "#142D40", "#40596B", "#D6E0E6"
BLUE, ORANGE, TEAL, SKY, PURPLE = "#0072B2", "#D55E00", "#009E73", "#56B4E9", "#CC79A7"
WHITE = "#FFFFFF"
MODES = {"pure_candidates": "纯候选", "allow_gap_bridging": "允许过渡连接"}
STEMS = ("fig3_1_deontic_screening_and_pcst", "fig3_2_combinatorial_voi_frontier",
         "fig4_1_tail_calibration_and_coverage", "fig4_2_loro_and_5yr_ipcw",
         "fig5_1_sectional_milp_pareto_and_mix", "fig5_2_smaa_rank_heatmap_and_corridor")


def select(frame, metric, **keys):
    d = frame[frame.metric.eq(metric)]
    for k, v in keys.items():
        d = d[d[k].eq(v)]
    return d


def one(frame, metric, **keys):
    data = select(frame, metric, **keys)
    if len(data) != 1:
        raise ValueError(f"Expected one estimand for {metric}, {keys}, found {len(data)}")
    return data.iloc[0]


def _page(title, caption, height=7.5, width=12.4):
    fig = Figure(figsize=(width, height), dpi=120, facecolor=WHITE)
    FigureCanvasAgg(fig)
    fig.text(.044, .947, title, fontsize=16, weight="semibold", va="center")
    fig.add_artist(Line2D([.044, .956], [.897, .897], color=HAIR, lw=.85, transform=fig.transFigure))
    fig.text(.044, .034, caption, fontsize=9.1, color=MUTED, va="center")
    return fig


def _ax(fig, box, title, grid="y"):
    ax = fig.add_axes(box)
    ax.set_title(title, loc="left", fontsize=11.5, weight="semibold", pad=12)
    ax.set_axisbelow(True)
    if grid:
        ax.grid(axis=grid, color=HAIR, lw=.65)
    ax.tick_params(axis="both", length=0, pad=5, labelcolor=MUTED)
    for k, spine in ax.spines.items():
        spine.set_visible(k == "bottom")
        spine.set_color("#93A9B6")
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    return ax


def _legend(fig, names, colors, *, markers=None, x=.956, y=.947, lines=False):
    if markers:
        handles = [Line2D([], [], color=c, marker=m, ls=("-", "--", ":")[i] if lines else "",
                          markerfacecolor=WHITE if i else c, lw=1.8, markersize=6)
                   for i, (m, c) in enumerate(zip(markers, colors, strict=True))]
    else:
        handles = [Patch(facecolor=c) for c in colors]
    return fig.legend(handles, names, loc="center right", bbox_to_anchor=(x, y),
                      frameon=False, ncols=len(names), handlelength=1.5, columnspacing=1.7,
                      borderaxespad=0, fontsize=9.3)


def _bars(ax, labels, series, colors, fmt, *, ylim=None, percent=False):
    x = np.arange(len(labels))
    width = .72/len(series)
    all_values = np.ravel(series)
    span = max(float(np.ptp(np.r_[all_values, 0.])), 1.e-8)
    bottom = min(all_values)-.23*span if min(all_values) < 0 else 0
    ax.set_ylim(ylim or (bottom, max(all_values)+.21*span))
    for i, (values, color) in enumerate(zip(series, colors, strict=True)):
        left = x+(i-(len(series)-1)/2)*width
        ax.bar(left, values, width*.85, color=color)
        for pos, v in zip(left, values, strict=True):
            ax.annotate(format(v, fmt), (pos, v), xytext=(0, 4 if v >= 0 else -4), textcoords="offset points",
                        ha="center", va="bottom" if v >= 0 else "top", fontsize=9, color=INK)
    ax.set_xticks(x, labels)
    ax.margins(x=.1)
    if min(all_values) < 0:
        ax.axhline(0, color=MUTED, lw=.8)
    if percent:
        ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))


def _two(fig, row, title, top, axis_labels):
    ax = _ax(fig, [.147, top, .285, .221], title, "x")
    ax.set_yticks([1, 0], axis_labels)
    vals = [row.reference_value, row.value]
    ax.set_ylim(-.6, 1.6)
    ax.set_xlim(0, max(vals)*1.27)
    ax.barh([1, 0], vals, .52, color=[MUTED, TEAL])
    for y, v in enumerate(reversed(vals)):
        ax.annotate(f"{v:,.0f}", (v, y), xytext=(6, 0), textcoords="offset points", va="center")
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4, integer=True))
    return ax


def knowledge(frame, cfg):
    splits = ["regression", "knowledge_v4_unexposed"]
    versions = ["v3", "v4", "v4_1"]
    rec = one(frame, "recovered_NEG")
    advisory = one(frame, "old_NEG_to_BND_ADVISORY").value
    pre = one(frame, "old_NEG_to_POS_PRETREAT").value
    hir = one(frame, "l2_verified", stratum="HIR_missing_pssi")
    captions = []
    for split, label in zip(splits, ["回归", "未暴露"], strict=True):
        r = one(frame, "required_groups", stratum=split, model=versions[-1])
        captions.append(f"{label}集  {r.n:.0f} 题 / {r.value:.0f} 组")
    fig = _page("规范筛查修正与图谱证据交付",
        f"恢复项中，{advisory:.0f} 对转为推荐条件偏离，{pre:.0f} 对转为先行处治。L2 为系统核验标志。"
        "  D 含图扩展与推理，E 为直接检索。零目标控制题不计分。")
    _legend(fig, captions, [BLUE, ORANGE])
    _two(fig, pd.Series(dict(reference_value=rec.n, value=rec.value)), "a    旧版排除项复核  /  单元与工法对",
         .578, ["旧版判为排除", "新版恢复"])
    _two(fig, hir, "b    缺 PSSI 却标记 L2 通过  /  就地热再生", .179, ["v4", "v4.1"])
    for pos, metric, name, fmt in [(.578, "D_minus_E", "c    必需组命中差  D − E  /  组", "+.0f"),
                                   (.179, "anchors_per_1k", "d    每千字符的来源锚点数", ".2f")]:
        ax = _ax(fig, [.54, pos, .41, .221], name)
        values = [[one(frame, metric, stratum=k, model=v).value for v in versions] for k in splits]
        _bars(ax, [v.replace("_", ".") for v in versions], values, [BLUE, ORANGE], fmt)
    return fig


def _lines(ax, x, vals, *, colors=(BLUE, ORANGE)):
    for i, data in enumerate(vals):
        ax.plot(x, data, color=colors[i], marker="os^"[i], lw=2.1 if not i else 1.6,
                ls=("-", "--", ":")[i], markersize=5, markerfacecolor=WHITE if i else colors[i],
                markeredgewidth=1.25, clip_on=False)


def voi(frame, cfg):
    metrics = [("objective", "a    综合信息增益", ".1f"), ("delta_U_per_10000", "b    每万元消减的不确定度", ".2f"),
               ("expected_dual_unlocks", "c    新增双 L2 备选期望数", ".1f")]
    fig = _page("预算约束下的组合补测前沿", "横轴为补测预算上限，单位为万元。效率按实际支出计算。"
                "综合目标同时奖励不确定度消减与双备选解锁，期望数取决于通过率假设。", 5.3)
    colors = [BLUE, ORANGE, TEAL]
    _legend(fig, ["组合 MILP", "成本贪心", "单字段贪心"], colors, markers="os^", lines=True)
    for i, (metric, title, fmt) in enumerate(metrics):
        ax = _ax(fig, [.066+i*.319, .205, .25, .548], title)
        d = select(frame, metric, reference="cost_aware_greedy").sort_values("budget_yuan")
        old = select(frame, metric, reference="single_field_greedy").sort_values("budget_yuan")
        x = d.budget_yuan.to_numpy()/10000
        values = [d.value, d.reference_value, old.reference_value]
        _lines(ax, x, values, colors=colors)
        ax.set_xticks(x)
        ax.set_xlim(x.min()-.04*np.ptp(x), x.max()+.05*np.ptp(x))
        ax.set_ylim(-.035*max(d.value), 1.12*max(map(max, values)))
        ax.text(.5, -.19, "末档   "+"  /  ".join(format(v.iloc[-1], fmt) for v in values),
                ha="center", transform=ax.transAxes, fontsize=9.2)
    return fig


def tail(frame, cfg):
    compression = one(frame, "joint_5_pci_compression").value
    full = one(frame, "joint_5_pci_full_width_n")
    low = one(frame, "pci_standard_coverage", stratum=LOW)
    fig = _page("尾部风险校准与预测区间的取舍",
        f"低分组按起报时 PCI 低于预警线划分，含 {low.n:.0f} 个观测、{low.blocks:.0f} 个公里块。"
        f"  联合框内 PCI 均宽缩减 {compression:.2%}，全宽 [0, 100] 由 {full.reference_value:.0f} 个降至 {full.value:.0f} 个。")
    _legend(fig, ["v3", "v3.1"], [ORANGE, BLUE])
    modes = ["all", "full_5", "pci_fallback"]
    for i, (metric, name, fmt) in enumerate([("log_loss", "a    预警事件对数损失", ".3f"),
                                             ("zero_probability_misses", "b    零概率漏报  /  次", ".0f")]):
        rows = [one(frame, metric, stratum=m, reference="v3") for m in modes]
        ax = _ax(fig, [.077+i*.477, .585, .394, .218], name)
        _bars(ax, ["全部", "五项齐备", "PCI 回退"],
              [[r[k] for r in rows] for k in ("reference_value", "value")], [ORANGE, BLUE], fmt)
    ax = _ax(fig, [.077, .156, .394, .236], "c    PCI 边际区间覆盖率")
    allobs = one(frame, "pci_standard_coverage", stratum="all")
    _bars(ax, ["全部", "回退且基准年低分"], [[allobs[k], low[k]] for k in ("reference_value", "value")],
          [ORANGE, BLUE], ".2%", ylim=(0, 1.08), percent=True)
    ax = _ax(fig, [.554, .156, .394, .236], "d    区间平均宽度  /  指数分")
    widths = [one(frame, "pci_standard_width", stratum=LOW), one(frame, "joint_5_pci_width"), one(frame, "joint_5_width")]
    _bars(ax, ["回退低分 PCI", "联合框 PCI", "联合框五项均值"],
          [[r[k] for r in widths] for k in ("reference_value", "value")], [ORANGE, BLUE], ".2f")
    return fig


def loro(frame, cfg):
    w = one(frame, "loro_strict_wins")
    scenario = load_config()["ipcw_scenario"]
    names = pd.read_parquet(ROOT/"data/processed/routes.parquet").set_index("route_id").display_name
    fig = _page("跨路线留一验证与五年删失敏感性",
        f"相对持续性预测，MAE 更低的路线由 {w.reference_value:.0f}/{w.n:.0f} 增至 {w.value:.0f}/{w.n:.0f}。"
        "  左图误差线为 1 km 配对块自助法 95% 区间。右图阴影为同一交通情景下方法间的极差。", 5.8)
    d = select(frame, "loro_mae", reference="v3")
    d = d[d.stratum.ne("micro")].sort_values("delta")
    ax = _ax(fig, [.144, .22, .241, .535], "a    MAE 变化  /  v3.1 减 v3", "x")
    y = np.arange(len(d))
    ax.set_ylim(len(d)-.45, -.55)
    ax.set_yticks(y, [names.get(k, k) for k in d.stratum])
    ax.axvline(0, color=MUTED, lw=.9, ls="--")
    for j, r in enumerate(d.itertuples()):
        color = ORANGE if r.delta > 0 else BLUE
        ax.plot([r.ci_low, r.ci_high], [j, j], color=color, lw=2)
        ax.scatter(r.delta, j, s=32, c=color, zorder=3)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.set_xlabel("MAE 差值（指数分）", labelpad=8)
    for x, key, name in [(1.17, "reference_value", "v3"), (1.42, "value", "v3.1")]:
        ax.text(x, 1.056, name, transform=ax.transAxes, ha="right", weight="semibold")
        for j, v in enumerate(d[key]):
            ax.text(x, j, f"{v:.5f}", transform=ax.get_yaxis_transform(), ha="right", va="center", fontsize=9.1)
    scenario_label = {"medium": "中等交通增长"}.get(scenario, scenario)
    ax = _ax(fig, [.602, .22, .346, .535], f"b    五年预警率  /  {scenario_label}情景")
    def series(metric, **kw):
        data = select(frame, "ipcw_"+metric, **kw)
        return data[data.stratum.str.startswith(scenario+"/")].sort_values("stratum")
    stabilized = series("warning_rate", model="stabilized_ipcw")
    years = np.array([int(v.split("/")[-1]) for v in stabilized.stratum])
    top, bottom = series("max").value.to_numpy(), series("min").value.to_numpy()
    ax.fill_between(years, bottom, top, color=SKY, alpha=.31, label="方法范围")
    _lines(ax, years, [stabilized.value, stabilized.reference_value])
    ax.set_xticks(years)
    ax.set_xlim(years.min()-.23, years.max()+.23)
    ax.set_ylim(min(bottom)-.005, max(top)+.008)
    ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=1))
    ax.set_xlabel(f"末年带宽  {series('bandwidth').value.iloc[-1]*100:.3f} 个百分点", labelpad=8)
    _legend(fig, ["稳定化 IPCW", "未加权"], [BLUE, ORANGE], markers="os", lines=True)
    return fig


def decision(frame, cfg):
    params = load_config()
    mode, budget = params["ledger_gap_mode"], params["ledger_budget_yuan"]
    info = dict(gap_mode=mode, budget_yuan=budget)
    reserve = params["safety"]["safety_budget_cap_ratio"]
    method = "safety_reserve_"+f"{reserve:g}"
    count = one(frame, "non_exempt_isolated_100m", **info)
    raw = one(frame, "isolated_100m", **info)
    fig = _page("连续设计段的预算前沿、工法组成与安全代价",
        f"{budget/10000:g} 万元档允许过渡连接。孤立百米由 {raw.reference_value:.0f} 个变为 {raw.value:.0f} 个，"
        f"扣除实体短走廊豁免后由 {count.reference_value:.0f} 个变为 {count.value:.0f} 个。"
        "  安全代价为相对自由竞争的净效益损失比例。", 8.)
    _legend(fig, list(MODES.values()), [BLUE, ORANGE], markers="os", lines=True)
    axes = [_ax(fig, [.083, .603, .382, .192], "a    预算前沿  /  净效益（等效平方米）"),
            _ax(fig, [.566, .603, .377, .192], f"b    安全先置代价  /  优先预算比例 {reserve:.0%}")]
    for i, axis in enumerate(axes):
        values = []
        for m in MODES:
            series = (select(frame, "net_benefit_m2", stratum="same_budget_best", gap_mode=m) if i == 0 else
                      select(frame, "price_of_safety", stratum=method, gap_mode=m)).sort_values("budget_yuan")
            x = series.budget_yuan.to_numpy()/10000
            values.append(series.value)
        _lines(axis, x, values)
        axis.set_xticks(x)
        axis.set_xlabel("预算上限（万元）", labelpad=6)
        axis.set_ylim(-max(map(max, values))*.05, max(map(max, values))*1.12)
        if i:
            axis.yaxis.set_major_formatter(PercentFormatter(1, decimals=1))
    ax = _ax(fig, [.083, .174, .382, .218], f"c    {budget/10000:g} 万元档工法份额  /  入选单元")
    catalog = load_catalog()["treatments"]
    mix = {v["name"]: one(frame, "share_"+k, **info) for k, v in catalog.items()}
    shown = {k: r for k, r in mix.items() if r.value or r.reference_value}
    x = np.arange(len(shown))
    for offset, key, color in [(-.18, "reference_value", MUTED), (.18, "value", TEAL)]:
        values = [r[key] for r in shown.values()]
        bars = ax.bar(x+offset, values, .33, color=color)
        ax.bar_label(bars, labels=[f"{v:.1%}" if v else "" for v in values], padding=3, fontsize=8.5)
    ax.set_xticks(x, list(shown))
    ax.set_ylim(0, max(max(v.value, v.reference_value) for v in shown.values())*1.24)
    ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    ax.tick_params(labelsize=8.5)
    _legend(fig, ["冻结 v2", "连续 v3"], [MUTED, TEAL], x=.382, y=.092)
    ax = _ax(fig, [.62, .174, .323, .218], "d    对较优贪心的逐档比较", None)
    strata = ["same_budget_best", "greedy_spend_cap", "strict_best"]
    wins, ties = [np.array([one(frame, k, stratum=s).value for s in strata]) for k in ("wins", "ties")]
    y = np.arange(len(strata))[::-1]
    ax.set_yticks(y, ["相同预算", "收紧支出上限", "实际支出相等"])
    ax.set_ylim(-.6, len(strata)-.4)
    ax.barh(y, wins, .58, color=BLUE)
    ax.barh(y, ties, .58, left=wins, color="#C9DBE6")
    for j, w, t in zip(y, wins, ties, strict=True):
        if w:
            ax.text(w/2, j, f"{w:.0f}", color=WHITE, ha="center", va="center", weight="semibold")
        if t:
            ax.text(w+t/2, j, f"{t:.0f}", ha="center", va="center", weight="semibold")
    ax.set_xlim(0, max(wins+ties))
    ax.set_xticks([])
    ax.spines["bottom"].set_visible(False)
    _legend(fig, ["胜", "平"], [BLUE, "#C9DBE6"], x=.863, y=.092)
    return fig


def ranks(frame, cfg):
    params = load_config()
    primary = params["primary_regime"]
    mat = pd.read_parquet(C/"smaa_rank_acceptability_matrix.parquet")
    order = pd.read_csv(C/"smaa_unit_rankings.csv")
    order = order[order.weight_regime.eq(primary)].sort_values(["expected_rank", "segment_id"])
    k = min(cfg["rank_window"], len(order))
    top = mat.loc[order.segment_id.iloc[:k], [f"rank_{r}" for r in range(1, k+1)]].to_numpy()
    identity, start, end, old, selected = corridor(cfg, params)
    route, direction, lane = identity
    names = pd.read_parquet(ROOT/"data/processed/routes.parquet").set_index("route_id").display_name
    fig = _page("排序可接受性与同车道施工安排",
        "热图按期望名次选取单元，保留原概率。色阶按平方根展开。"
        "  桩号窗口优先选取旧解孤立项较多的区段，仅用于说明施工组织差异。", 8.7)
    fig.text(.955, .947, f"{params['smaa_samples']:,} 次权重抽样     ·     {params['ledger_budget_yuan']/10000:g} 万元档",
             color=MUTED, fontsize=10, ha="right", va="center")
    ax = _ax(fig, [.09, .404, .348, .414], f"a    序约束下前 {k} 个单元的名次概率", None)
    maximum = top.max()
    cmap = mpl.colors.LinearSegmentedColormap.from_list("rank", [WHITE, "#A7D8F2", BLUE, INK])
    mesh = ax.pcolormesh(np.arange(k+1)+.5, np.arange(k+1)+.5, top,
                         cmap=cmap, norm=mpl.colors.PowerNorm(.5, vmin=0, vmax=maximum))
    ticks = sorted({1, *range(5, k+1, 5), k})
    ax.set_xticks(ticks)
    ax.set_yticks(ticks)
    ax.invert_yaxis()
    ax.set_ylabel("单元的期望名次顺序", labelpad=6)
    ax.set_xlabel("实际名次 r", labelpad=4)
    cax = fig.add_axes([.455, .404, .0125, .414])
    cb = fig.colorbar(mesh, cax=cax, format=PercentFormatter(1, decimals=0))
    cb.set_ticks([0, maximum*.05, maximum*.25, maximum*.56, maximum])
    cb.solids.set_rasterized(False)
    cb.outline.set_visible(False)
    cax.tick_params(length=0, pad=5, labelsize=8.8)
    ax = _ax(fig, [.636, .586, .303, .232], "b    个体秩熵分布  /  nat", "x")
    regimes = {"W_ordinal": "序约束", "W_interval": "区间约束", "W_uniform": "均匀权重"}
    ax.set_yticks([2, 1, 0], list(regimes.values()))
    ax.set_ylim(-.53, 2.56)
    points = []
    for j, regime in enumerate(regimes):
        lo, avg, hi = [one(frame, "rank_entropy_"+k, model=regime).value for k in ("p10", "mean", "p90")]
        points.append((lo, avg, hi))
        ax.plot([lo, hi], [2-j]*2, lw=3.1, color=SKY, solid_capstyle="round")
        ax.plot(avg, 2-j, marker="o", ms=6.6, color=BLUE)
    right = max(row[2] for row in points)
    ax.set_xlim(min(row[0] for row in points)-.28, right+.78)
    for j, (_, avg, _) in enumerate(points):
        ax.text(right+.75, 2-j, f"{avg:.3f}", ha="right", va="center", fontsize=9.)
    ax.text(0, -.26, "线段为第 10 至 90 百分位，圆点为均值。", transform=ax.transAxes, color=MUTED, fontsize=9)
    tau = select(frame, "kendall_tau_b")
    fig.text(.571, .463, "三种权重体制的期望名次相关", weight="semibold", fontsize=10)
    fig.text(.571, .423, f"Kendall τ-b    {tau.value.min():.3f} 至 {tau.value.max():.3f}", fontsize=10)
    title = f"c    {names.get(route, route)}   ·   {direction} 方向   ·   {lane} 车道   ·   {stake(start)} 至 {stake(end)}"
    ax = _ax(fig, [.121, .129, .823, .131], title, None)
    ax.set_ylim(-.55, 1.55)
    ax.set_xlim(start, end)
    ax.set_yticks([1, 0], ["v2 离散单元", "v3 连续设计段"])
    locs = np.linspace(start, end, 7)
    ax.set_xticks(locs, [stake(v) for v in locs])
    ax.tick_params(labelsize=8.7)
    for j in (0, 1):
        ax.barh(j, end-start, left=start, height=.45, color="#EDF2F5")
    for row in old.itertuples():
        ax.barh(1, row.length_m, left=row.start_m, height=.45, color=ORANGE if row.isolated else MUTED,
                edgecolor=WHITE, linewidth=.8)
    for _, group in selected.groupby("section_id"):
        ax.barh(0, group.length_m.sum(), left=group.start_m.min(), height=.45, color=BLUE)
    for row in selected[selected.is_transition].itertuples():
        ax.barh(0, row.length_m, left=row.start_m, height=.45, color=SKY, hatch="///", edgecolor=INK, lw=.45)
    patches = [Patch(facecolor=c) for c in [ORANGE, MUTED, BLUE]]+[Patch(facecolor=SKY, hatch="///", edgecolor=INK)]
    fig.legend(patches, ["孤立百米", "相邻入选", "连续施工", "其中过渡"], ncols=4, loc="center right",
               bbox_to_anchor=(.955, .286), fontsize=8.5, handlelength=1.3, frameon=False, columnspacing=1.25)
    return fig


def _validate(fig):
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    # Locators also create tick artists just outside the view. Matplotlib never paints those.
    hidden = set()
    for ax in fig.axes:
        for axis in (ax.xaxis, ax.yaxis):
            lo, hi = sorted(axis.get_view_interval())
            for tick in axis.get_major_ticks()+axis.get_minor_ticks():
                if not lo-1e-9 <= tick.get_loc() <= hi+1e-9:
                    hidden.update([tick.label1, tick.label2])
    boxes = []
    for text in fig.findobj(Text):
        if text in hidden or not text.get_visible() or not text.get_text().strip():
            continue
        rect = text.get_window_extent(renderer)
        if rect.width < 1 or rect.height < 1:
            continue
        if not fig.bbox.contains(*rect.min) or not fig.bbox.contains(*rect.max):
            raise ValueError(f"Text beyond figure boundary: {text.get_text()}")
        boxes.append((text.get_text(), rect))
    overlap = [(a, b) for (a, x), (b, y) in combinations(boxes, 2) if x.overlaps(y)]
    if overlap:
        raise ValueError(f"Overlapping labels: {overlap}")
    return len(boxes)


def render(frame, out, cfg):
    out.mkdir(parents=True, exist_ok=True)
    available = {f.name for f in font_manager.fontManager.ttflist}
    fonts = [f for f in cfg["fonts"] if f in available]
    if not fonts:
        raise ValueError("No configured CJK font installed")
    audit = dict(font=fonts[0], font_sha256=sha256(Path(font_manager.findfont(fonts[0]))),
                 svg_hashsalt="thesis_evaluation_v3", png_dpi=300, figures={}, missing_glyph_warnings=0,
                 text_contrast_min=min(contrast(a, b) for a, b in
                                       [(INK, WHITE), (MUTED, WHITE), (WHITE, BLUE), (INK, "#C9DBE6")]))
    if audit["text_contrast_min"] < 4.5:
        raise ValueError("Insufficient label contrast")
    rc = {"font.family": fonts[0], "font.size": 9.7, "axes.unicode_minus": False,
          "text.color": INK, "axes.labelcolor": MUTED, "axes.titlecolor": INK, "axes.labelsize": 9.5,
          "svg.hashsalt": audit["svg_hashsalt"], "svg.fonttype": "path", "savefig.facecolor": WHITE}
    with warnings.catch_warnings(), mpl.rc_context(rc):
        warnings.filterwarnings("error", message=".*missing from font.*")
        for key, draw in zip(STEMS, (knowledge, voi, tail, loro, decision, ranks), strict=True):
            fig = draw(frame, cfg)
            labels = _validate(fig)
            fig.savefig(out/(key+".svg"), format="svg", metadata={"Date": None})
            fig.savefig(out/(key+".png"), format="png", dpi=300, metadata={"Software": "thesis_evaluation_v3"})
            svg = (out/(key+".svg")).read_text()
            with Image.open(out/(key+".png")) as png:
                if (not np.allclose(png.info["dpi"], 300, atol=.01) or "<dc:date>" in svg or "<image" in svg):
                    raise ValueError("Invalid PNG resolution or nondeterministic/rasterized SVG")
                audit["figures"][key] = dict(labels_checked=labels, overlaps=0, pixels=list(png.size))
            fig.clear()
    return audit
