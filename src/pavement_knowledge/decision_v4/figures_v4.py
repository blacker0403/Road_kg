"""Vector D3 panels from sealed D1/D2 tables, with shared P3.3 typography."""
import json
from pathlib import Path
import warnings

import matplotlib as mpl
from matplotlib import font_manager
import numpy as np
import pandas as pd
from PIL import Image

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.knowledge_v4_2.figures_v4_2 import (
    BLUE, DPI, FONT, HAIR, INK, MUTED, ORANGE, PLUM, TEAL, WHITE,
    _axis, _horizontal, _key, _matrix, _panel, _sheet, _validate,
)
from . import OUT, load_config
from .dynamic_sectional_milp import BASELINES, D2
from .ledgers_v4 import reference_plans

STEMS = ("fig_d4_1_copula_smaa_and_dominance", "fig_d4_2_dynamic_frontier_and_baselines",
         "fig_d4_3_epsilon_pareto_and_jtg5110_kpi", "fig_d4_4_robust_regret_and_evsi")


def _rank():
    stats = json.loads((OUT/"smaa_v4_vs_v3.json").read_text())["regimes"]
    rank = pd.DataFrame(stats).T.loc[["W_ordinal", "W_interval", "W_uniform"]]
    audit = pd.read_csv(OUT/"dominance_audit.csv")
    fig = _sheet("联合排序与工法支配关系", "SMAA-2   /   388 个候选单元     ·     每组 10,000 次抽样",
                 "共单调与高斯 Copula 的版本对比同时包含证据更新   ·   Novachip 与 UHPP 的费用及恢复参数相同，专属恢复率不可识别")
    _panel(fig, .044, .84, "a    两版前 50 名重合数  /  个")
    labels = ["序权重", "区间权重", "均匀权重"]
    _horizontal(fig, [.126, .548, .324, .227], labels,
                [rank.top_50_overlap.to_numpy(float)], [TEAL], ".0f")
    _panel(fig, .518, .84, "b    平均名次熵  /  nat")
    _key(fig, .956, .84, ["v3 共单调", "v4 高斯"], [BLUE, ORANGE])
    _horizontal(fig, [.602, .548, .344, .227], labels,
                [rank["mean_entropy_"+v].to_numpy(float) for v in ("v3", "v4")], [BLUE, ORANGE], ".3f")
    _panel(fig, .044, .44, "c    入选预算档数  /  共 12 档")
    _panel(fig, .518, .44, "d    v4 单一对手支配的最大区间占比")
    data = audit.pivot(index="name", columns="version", values="selected_cells").sort_values("v4", ascending=False)
    data.index = data.index.str.replace("UHPP高性能排水路面", "UHPP")
    _matrix(fig, [.162, .135, .287, .267], data, 0, 12, ".0f")
    v4 = audit[audit.version == "v4"].copy()
    v4["share"] = v4.section_dominators_including_setup.map(lambda s: max(json.loads(s).values(), default=0))/v4.legal_sections
    v4 = v4.sort_values("share", ascending=False)
    _horizontal(fig, [.626, .135, .316, .267], v4.name.str.replace("UHPP高性能排水路面", "UHPP"),
                [v4.share], [PLUM], ".1%", percent=True)
    return fig


def _frontier():
    f = pd.read_csv(D2/"dynamic_frontier.csv").query("horizon == 5").sort_values("budget_yuan")
    m = pd.read_csv(D2/"matched_spend_v4.csv")
    fig = _sheet("五年预算前沿与等支出比较", "2026–2030   /   年度等额上限     ·     不跨年重复实施",
                 "横轴为五年预算上限（万元）   ·   胜场按同额管养支出的增益差大于 0 统计   ·   限时可行解计入比较，逐次界见求解记录")
    x = f.budget_yuan/1e4
    for pos, title, values, color in [
            (.044, "a    累计性能增益  /  m²·年", f.gain, BLUE),
            (.519, "b    管养单位实际安排金额  /  万元", f.spend/1e4, TEAL)]:
        _panel(fig, pos, .84, title)
        ax = _axis(fig, [pos+.067, .55, .357, .225], "y")
        ax.plot(x, values, color=color, marker="o", lw=2.2, ms=6)
        ax.set_xticks(x, [f"{v:,.0f}" for v in x], fontsize=8.5)
        ax.margins(x=.065, y=.25)
        for i, (v, y) in enumerate(zip(x, values)):
            ax.annotate(f"{y:,.0f}", (v, y), (0, 9 if i else -14), textcoords="offset points", ha="center", fontsize=8.8)
    _panel(fig, .044, .437, "c    严格等支出胜场数")
    _key(fig, .492, .437, ["年度 12 组", "五年 5 组"], [BLUE, TEAL])
    _panel(fig, .541, .437, "d    五年同额增益差  /  m²·年")
    names = ["规范 MRI 排序", "逐年优化", "走廊贪心", "单元贪心"]
    counts = m.assign(win=m.gain_delta > 1e-6).pivot_table(index="strategy", columns="horizon", values="win", aggfunc="sum")
    _horizontal(fig, [.131, .143, .333, .241], names, [counts.loc[list(BASELINES), h] for h in [1, 5]], [BLUE, TEAL], "d")
    d = m[m.horizon == 5].groupby("strategy").gain_delta.agg(["min", "mean", "max"]).loc[list(BASELINES)]
    ax = _axis(fig, [.626, .143, .322, .241])
    y = np.arange(len(names))
    ax.hlines(y, d["min"], d["max"], color=PLUM, lw=2)
    ax.scatter(d["mean"], y, color=PLUM, edgecolors=WHITE, s=48, zorder=3)
    ax.set_yticks(y, names)
    ax.set_ylim(len(names)-.5, -.5)
    ax.set_xlim(left=0)
    fig.text(.956, .437, "范围与均值", ha="right", va="center", color=MUTED)
    return fig


def _epsilon():
    cfg = load_config()
    e = pd.read_csv(D2/"epsilon_pareto_v4.csv")
    k = pd.read_csv(D2/"jtg5110_kpi_2026_2030.csv")
    k = k[k.plan_id == reference_plans(cfg)[5]].sort_values("year")
    fig = _sheet("多目标前沿与路网绩效区间", "ε 约束   /   1,000 万元     ·     KPI   /   2,000 万元",
                 "上排为 70%、90%、98% 增益下限下的 12 次优化，重合点叠绘   ·   下排按车道里程加权，5,456 个仅 PCI 单元的 PQI 取值界为 [0, 100]")
    _key(fig, .956, .842, ["最低 PVC", "最低碳排", "最低 RUC", "最高增益"], [BLUE, TEAL, PLUM, ORANGE])
    _panel(fig, .044, .842, "a    性能与管养费用     /     b    碳排放与使用者费用")
    for left, xs, ys, xlabel, ylabel in [
            (.132, e.agency_pvc/1e4, e.gain, "管养费用现值（万元）", "性能增益（m²·年）"),
            (.609, e.carbon/1000, e.ruc/1e4, "碳排放（t CO₂e）", "使用者费用变化（万元）")]:
        ax = _axis(fig, [left, .565, .34, .218], "both")
        for key, color, marker in zip(("min_agency_pvc", "min_carbon", "min_ruc", "max_gain"),
                                      (BLUE, TEAL, PLUM, ORANGE), ("o", "s", "^", "D")):
            mask = e.objective == key
            ax.scatter(xs[mask], ys[mask], marker=marker, c=color, s=52, ec=WHITE, lw=.65, zorder=3)
        ax.margins(x=.09, y=.12)
        ax.set(xlabel=xlabel, ylabel=ylabel)
    _panel(fig, .044, .446, "c    PQI 优等率（%）     /     d    平均 PQI（分）")
    _key(fig, .956, .446, ["累计已处理", "全网 Manski 界", "规范目标"], [TEAL, "#B9DEEB", ORANGE])
    cohort, full = (k[k.scope == s] for s in ("treated_to_date", "full_network"))
    for x, metric in [(.109, "excellent_pct"), (.586, "mean_pqi")]:
        ax = _axis(fig, [x, .137, .359, .249], "y")
        ax.fill_between(full.year, full[metric+"_lo"], full[metric+"_hi"], color="#B9DEEB", alpha=.78)
        ax.plot(cohort.year, cohort[metric+"_known"], color=TEAL, lw=2, marker="o", ms=5)
        ax.axhline(full[metric+"_target"].iloc[0], color=ORANGE, lw=1.6, ls="--")
        ax.set_xticks(cohort.year)
        ax.set_ylim(55, 103)
    return fig


def _risk():
    r = pd.read_csv(D2/"robust_comparison.csv")
    info = json.loads((D2/"evpi_evsi_summary.json").read_text())
    p = pd.read_csv(D2/"evpi_evsi_packages.csv").sort_values(["evsi_yuan", "package_id"], ascending=[False, True])
    fig = _sheet("鲁棒策略与补测信息价值", f"48 个联合情景     ·     完全信息价值  {info['evpi_yuan']/1e4:.2f} 万元",
                 f"二元检测信号采用研究先验   ·   EVSI 与 D-S 排名相关系数 {info['spearman']:.3f}，前三重合 {info['overlap']}/3   ·   计入全覆盖检测成本后，净值为正的补测包 {info['net_positive_packages']}/{len(p)}")
    _panel(fig, .044, .841, "a    后悔值  /  万元")
    _key(fig, .471, .841, ["最坏", "尾部均值"], [BLUE, TEAL])
    _panel(fig, .519, .841, "b    鲁棒代价  /  期望净值损失比例")
    labels = ["名义期望", "Minimax", "CVaR 90%"]
    _horizontal(fig, [.137, .547, .333, .235], labels,
                [r.worst_regret_yuan/1e4, r.cvar_regret_yuan/1e4], [BLUE, TEAL], ".2f")
    _horizontal(fig, [.615, .547, .328, .235], labels, [r.por_pct/100], [ORANGE], ".2%", percent=True)
    fig.axes[-1].set_xticks(np.arange(6)/100)
    names = {"PKG_FWD": "弯沉检测", "PKG_CORING": "取芯", "PKG_LASER_SURFACE": "激光路表",
             "PKG_RAP_LAB": "再生料试验", "PKG_BRIDGE_LOAD": "桥梁荷载", "PKG_TUNNEL_CLEARANCE": "隧道净空"}
    _panel(fig, .044, .435, "c    样本信息价值 EVSI  /  元")
    _panel(fig, .519, .435, "d    D-S 补测信息价值  /  目标函数值")
    for left, key, color in [(.137, "evsi_yuan", TEAL), (.615, "ds_voi", PLUM)]:
        _horizontal(fig, [left, .139, .33, .24], p.package_id.map(names), [p[key]], [color], ",.0f" if key == "evsi_yuan" else ".2f")
    return fig


def build_figures(target):
    target.mkdir(parents=True, exist_ok=True)
    font = Path(font_manager.findfont(FONT, fallback_to_default=False))
    audit = dict(font=FONT, font_sha256=sha256(font), png_dpi=DPI, figures={})
    style = {"font.family": FONT, "font.size": 9.7, "axes.unicode_minus": False, "text.color": INK,
             "axes.labelcolor": MUTED, "axes.titlecolor": INK, "svg.hashsalt": "decision_v4",
             "svg.fonttype": "path", "savefig.facecolor": WHITE}
    with warnings.catch_warnings(), mpl.rc_context(style):
        warnings.filterwarnings("error", message=".*missing from font.*")
        for stem, draw in zip(STEMS, (_rank, _frontier, _epsilon, _risk), strict=True):
            fig = draw()
            fig.set_dpi(DPI)
            labels = _validate(fig)
            png, svg = target/(stem+".png"), target/(stem+".svg")
            fig.savefig(svg, metadata={"Date": None})
            fig.savefig(png, dpi=DPI, metadata={"Software": "decision_v4"})
            with Image.open(png) as im:
                if not np.allclose(im.info["dpi"], DPI, atol=.01) or "<image" in svg.read_text():
                    raise ValueError(stem)
                audit["figures"][stem] = dict(pixels=list(im.size), labels_checked=labels, overlaps=0,
                    out_of_bounds=0, embedded_bitmaps=0, png_sha256=sha256(png), svg_sha256=sha256(svg))
            fig.clear()
    return audit
