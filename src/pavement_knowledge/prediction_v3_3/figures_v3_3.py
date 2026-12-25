"""Print-ready P3 figures, computed entirely from the P1 and P2 empirical tables."""
import json
from pathlib import Path
import warnings

import matplotlib as mpl
from matplotlib import font_manager
from matplotlib.patches import Rectangle
import numpy as np
import pandas as pd
from PIL import Image

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.knowledge_v4_2.figures_v4_2 import (
    BLUE, DPI, FONT, HAIR, INK, MUTED, ORANGE, PLUM, TEAL, WHITE,
    _axis, _horizontal, _key, _matrix, _panel, _sheet, _validate,
)

STEMS = ("fig_p33_1_knowledge_ablation_and_loro", "fig_p33_2_mechanistic_multi_index_5yr",
         "fig_p33_3_appendix_c_and_horizon_backtest", "fig_p33_4_copula_and_engineering_capture")
ROUTES = {"G0422_XINBO": "新博", "G2518_YUNLUO": "云罗 G2518", "G80_GUANGYUN": "广云",
          "S14_XINYANG_EAST": "新阳东", "S14_XINYANG_WEST": "新阳西", "S51_YUNLUO": "云罗 S51",
          "S6_HEHUIGUAN": "河惠莞"}


def _scores(fig, box, values, fmt):
    """Highlight the minimum within each loss column, keeping separate numerical scales."""
    ax = _axis(fig, box, None)
    ax.set_xlim(0, len(values.columns))
    ax.set_ylim(len(values), 0)
    ax.set_xticks(np.arange(values.shape[1])+.5, values.columns)
    ax.xaxis.tick_top()
    ax.set_yticks(np.arange(len(values))+.5, values.index)
    ax.spines["bottom"].set_visible(False)
    best = values.min().to_numpy()
    for (i, j), value in np.ndenumerate(values.to_numpy()):
        winner = value == best[j]
        bg = TEAL if winner else ("#EAF2F6" if i % 2 == 0 else "#F7FAFB")
        ax.add_patch(Rectangle((j, i), 1, 1, facecolor=bg, edgecolor=WHITE))
        ax.text(j+.5, i+.5, format(value, fmt) if np.isfinite(value) else "—",
                color=WHITE if winner else INK, va="center", ha="center", fontsize=9.6)


def _ablation(out):
    labels = {"M0a-Persistence": "持平", "Base": "基础", "PlainTabular": "普通表格",
              "K1_v4_1": "K1 v4.1", "K1_v4_2_Physics": "K1 v4.2 物理",
              "K1_v4_2+K2_Filtered": "K1 + K2 筛选"}
    annual = pd.read_csv(out/"p1/ablation.csv").set_index("model").loc[list(labels)]
    loro = pd.read_csv(out/"p1/loro.csv")
    fig = _sheet("年度 PCI 预测与知识消融", f"2024 → 2025   /   解封后探索性评价     ·     {annual.n.iloc[0]:,} 个单元",
                 "蓝色  原年度回测，按单元汇总     ·     橙色  逐路线留出重训，七条路线等权平均     ·     误差单位为分")
    for x, title, metric in [(.044, "a    中位数预测  /  平均绝对误差 MAE", "q50_mae"),
                             (.518, "b    条件均值预测  /  均方根误差 RMSE", "mean_rmse")]:
        _panel(fig, x, .84, title)
        ax = _axis(fig, [x+.085, .512, .345, .276])
        a = annual[metric]
        b = loro.groupby("model")[metric].mean().loc[a.index]
        y = np.arange(len(a))
        ax.hlines(y, np.minimum(a, b), np.maximum(a, b), lw=2, color=HAIR)
        for scores, color, first in [(a, BLUE, True), (b, ORANGE, False)]:
            ax.scatter(scores, y, s=30, c=color, zorder=3)
            for pos, val in enumerate(scores):
                left = (a.iloc[pos] <= b.iloc[pos]) == first
                ax.annotate(f"{val:.4f}", (val, pos), (-8 if left else 8, 0), textcoords="offset points",
                            ha="right" if left else "left", va="center", color=color, fontsize=9)
        ax.set_yticks(y, labels.values())
        ax.set_ylim(len(a)-.5, -.5)
        ax.margins(x=.23)
    _panel(fig, .044, .409, "c    逐路线留出检验  /  RMSE")
    fig.text(.956, .409, "色阶  0–6 分     ·     深色对应较大误差", ha="right", va="center", color=MUTED)
    grid = loro.pivot(index="model", columns="held_route", values="mean_rmse").loc[list(labels), list(ROUTES)]
    _matrix(fig, [.129, .137, .827, .228], grid.rename(index=labels, columns=ROUTES), 0, 6, ".3f")
    return fig


def _mechanistic(out):
    s = pd.read_csv(out/"p2/mechanistic_summary.csv")
    by_group = pd.read_csv(out/"p2/mechanistic_2030.csv")
    base = s.loc[s.scenario.eq("baseline")]
    n = base.groupby("indicator").n.first()
    fig = _sheet("机理模型的五年自然衰减与荷载响应", f"PCI  {n['pci_standard']:,} 个单元     ·     其余指标  {n['pqi']:,} 个单元",
                 "基准与低增长均为 0%     ·     高增长为年度 ESAL 每年增加 5%     ·     阴影为五种删失估计量的逐单元上下限均值     ·     主估计为稳定化 IPCW")
    _panel(fig, .044, .84, "a    基准情景均值  /  分     ·     色阶 70–100")
    grid = base.pivot(index="indicator", columns="target_year", values="stabilized_ipcw")
    labels = {"pci_standard": "PCI", "rqi": "RQI", "rdi": "RDI", "sri": "SRI", "pbi": "PBI", "pqi": "PQI"}
    _matrix(fig, [.106, .505, .366, .284], grid.loc[list(labels)].rename(index=labels), 70, 100, ".2f")
    _panel(fig, .52, .84, "b    基准 PCI  /  五种删失估计量的敏感性范围")
    ax = _axis(fig, [.575, .505, .38, .277], "y")
    pci = base.loc[base.indicator.eq("pci_standard")].sort_values("target_year")
    ax.fill_between(pci.target_year, pci.mean_band_min, pci.mean_band_max, color="#B9DEEB")
    ax.plot(pci.target_year, pci.stabilized_ipcw, color=BLUE, lw=2, marker="o", ms=5)
    ax.set_xticks(pci.target_year)
    groups = {"subgrade": "路基", "bridge": "桥梁", "tunnel": "隧道", "semi_rigid_base": "半刚性基层",
              "rigid_base": "刚性基层", "composite_base": "复合基层"}
    drops = by_group.loc[by_group.indicator.eq("pci_standard")].set_index("level").baseline_minus_high
    for x, title, names, color in [(.044, "c    分路线", ROUTES, BLUE), (.52, "d    分结构与基层", groups, TEAL)]:
        _panel(fig, x, .403, title+"  /  2030 年基准 PCI − 高增长 PCI")
        values = drops.loc[list(names)].sort_values(ascending=False).rename(index=names)
        _horizontal(fig, [x+.085, .139, .348, .218], values.index, [values], [color], ".4f")
    return fig


def _appendix(out):
    data = pd.read_csv(out/"p2/appendix_summary.csv")
    d = data.loc[~data.scenario.eq("medium") | data.model.eq("prediction_v3_2")]
    names = {"persistence": "持平", "legacy_decay_modified_s": "旧修正 S", "legacy_decay_exponential": "旧指数",
             "legacy_decay_piecewise": "旧分段", "appendix_c_modified_s_age": "路龄修正 S",
             "appendix_c_exponential_age": "路龄指数", "appendix_c_piecewise_age": "路龄分段",
             "appendix_c_sun_s_curve": "孙立军 S", "markov_5yr_v2_1": "Markov",
             "prediction_v3_2": "v3.2 中增长", "mechanistic_multi_index_v3_3": "机理模型"}
    fig = _sheet("附录 C 路龄曲线与多步回测", "2021、2022、2023 年起报     ·     9 个窗口     ·     2025 年为解封后评价",
                 "各起报窗口等权     ·     各预测期可用窗口数依次为 3、3、2、1     ·     Markov 与机理模型采用基准情景     ·     —  仅预测 PCI")
    _panel(fig, .044, .84, "a    九窗口误差均值  /  绿色标记各列最小值")
    columns = ["pci_standard", "pqi"]
    table = d.pivot_table(index="model", columns="indicator", values=["mae", "rmse"])
    table = table.loc[list(names), [(m, i) for i in columns for m in ("mae", "rmse")]].rename(index=names)
    table.columns = ["PCI MAE", "PCI RMSE", "PQI MAE", "PQI RMSE"]
    _scores(fig, [.14, .14, .338, .60], table, ".4f")
    for i, y, title in [("pci_standard", .518, "b    PCI"), ("pqi", .144, "c    PQI")]:
        _panel(fig, .526, y+.321, title+"  /  RMSE")
        ax = _axis(fig, [.57, y, .386, .249], "y")
        curves = d[d.indicator.eq(i)].pivot_table(index="horizon", columns="model", values="rmse")
        for model, color, marker, style in [("persistence", MUTED, "s", "--"), ("legacy_decay_modified_s", PLUM, "^", ":"),
                                             ("mechanistic_multi_index_v3_3", ORANGE, "D", "-."),
                                             ("appendix_c_modified_s_age", TEAL, "o", "-")]:
            ax.plot(curves.index, curves[model], color=color, marker=marker, ls=style,
                    label=names[model], markersize=4.5, lw=1.75)
        ax.set_xticks(curves.index, [f"{h} 年" for h in curves.index])
    fig.legend(*ax.get_legend_handles_labels(), ncols=4, loc="center right", bbox_to_anchor=(.959, .839),
               frameon=False, fontsize=8.8, handlelength=1.45, columnspacing=1., borderaxespad=0)
    return fig


def _copula(out):
    scores = pd.read_csv(out/"p2/copula_summary.csv")
    contrasts = pd.read_csv(out/"p2/copula_bootstrap.csv")
    stats = json.loads((out/"p1/engineering.json").read_text(encoding="utf-8"))
    names = {"independent": "独立", "global_gaussian": "全局高斯", "regime_gaussian": "分状态高斯",
             "regime_student_t": "分状态 t", "comonotonic": "共单调"}
    n = scores.groupby("stratum").n.first()
    fig = _sheet("联合风险预测与 PCI 劣化捕获", f"完整指标  {n['all']:,} 个单元     ·     受损  {n['damaged']:,} 个单元",
                 "CRPS 评价 PQI，Brier 评价任一指标低于阈值的概率     ·     区间为 1 km 空间块配对重抽样 2,000 次的 95% 区间     ·     2024 → 2025 解封后评价")
    _panel(fig, .044, .84, "a    联合预测损失  /  绿色标记各列最小值")
    grid = scores.pivot(index="family", columns="stratum", values=["pqi_crps", "joint_brier"])
    grid = grid.loc[list(names), [(key, group) for key in ("pqi_crps", "joint_brier")
                                   for group in ("all", "damaged")]].rename(index=names)
    grid.columns = ["全体 CRPS", "受损 CRPS", "全体 Brier", "受损 Brier"]
    _scores(fig, [.126, .508, .363, .22], grid, ".6f")
    _panel(fig, .529, .84, "b    全体损失差 × 10⁵  /  分状态高斯减参照")
    ax = _axis(fig, [.662, .508, .209, .25])
    ax.axvline(0, lw=1, color=MUTED)
    rows = contrasts.loc[contrasts.stratum.eq("all") & contrasts.metric.isin(["pqi_crps", "joint_brier"])]
    labels = []
    for j, r in enumerate(rows.itertuples()):
        color = BLUE if r.metric == "pqi_crps" else ORANGE
        labels.append(("CRPS" if r.metric == "pqi_crps" else "Brier")+"  /  "+names[r.reference])
        ax.hlines(j, r.ci_low*1e5, r.ci_high*1e5, lw=2, color=color)
        ax.plot(r.delta*1e5, j, "o", ms=6, color=color, mec=WHITE, mew=.7)
        ax.text(1.05, j, f"p = {r.paired_p_value:.4f}", transform=ax.get_yaxis_transform(), va="center", fontsize=9)
    ax.set_yticks(np.arange(len(rows)), labels)
    ax.set_ylim(len(rows)-.5, -.5)
    rank = stats["deterioration"]
    k = [f"前 {float(f):.0%}" for f in rank]
    for x, title, metric, fmt in [(.044, "c    劣化捕获率", "capture_at_k", ".1%"), (.529, "d    提升倍数", "lift", ".2f")]:
        _panel(fig, x, .394, title+f"  /  {next(iter(rank.values()))['n']:,} 个单元")
        _key(fig, x+.427, .394, ["中位数降幅", "期望降幅"], [BLUE, TEAL])
        vals = [[source[f][metric] for f in rank] for source in (rank, stats["deterioration_expected_drop"])]
        _horizontal(fig, [x+.068, .14, .359, .209], k, vals, [BLUE, TEAL], fmt, percent=metric == "capture_at_k")
    return fig


def build_figures(results_dir: Path) -> dict:
    """Validate text geometry, font availability, PNG density and outlined vector output."""
    out = Path(results_dir)
    target = out/"figures"
    target.mkdir(parents=True, exist_ok=True)
    font = Path(font_manager.findfont(FONT, fallback_to_default=False))
    audit = dict(font=FONT, font_sha256=sha256(font), png_dpi=DPI, figures={})
    style = {"font.family": FONT, "font.size": 9.7, "axes.unicode_minus": False,
             "text.color": INK, "axes.labelcolor": MUTED, "axes.titlecolor": INK,
             "svg.hashsalt": "prediction_v3_3", "svg.fonttype": "path", "savefig.facecolor": WHITE}
    with warnings.catch_warnings(), mpl.rc_context(style):
        warnings.filterwarnings("error", message=".*missing from font.*")
        for stem, draw in zip(STEMS, (_ablation, _mechanistic, _appendix, _copula), strict=True):
            fig = draw(out)
            labels = _validate(fig)
            png, svg = (target/f"{stem}.{ext}" for ext in ("png", "svg"))
            fig.savefig(svg, metadata={"Date": None})
            fig.savefig(png, dpi=DPI, metadata={"Software": "prediction_v3_3"})
            with Image.open(png) as image:
                if not np.allclose(image.info["dpi"], DPI, atol=.01) or "<image" in svg.read_text(encoding="utf-8"):
                    raise ValueError(f"Invalid resolution or rasterized SVG: {stem}")
                audit["figures"][stem] = dict(pixels=list(image.size), labels_checked=labels, overlaps=0,
                                              embedded_bitmaps=0, png_sha256=sha256(png), svg_sha256=sha256(svg))
            fig.clear()
    return audit
