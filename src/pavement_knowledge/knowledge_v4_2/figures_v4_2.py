"""K4.2 print figures. Draw only from the published tables, using the Phase E typography."""
import json
from pathlib import Path
import warnings

import matplotlib as mpl
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator, NullLocator, PercentFormatter, StrMethodFormatter
import numpy as np
import pandas as pd
from PIL import Image

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.thesis_evaluation_v3.figures import (
    HAIR, INK, MUTED, WHITE, _ax, _page, _validate, contrast,
)

BLUE, ORANGE, TEAL, PLUM = "#0068A1", "#B64900", "#007263", "#754685"
FONT = "PingFang SC"
DPI = 600
STEMS = ("fig_k42_1_empirical_network_profile", "fig_k42_2_spec_evolution_and_esal",
         "fig_k42_3_holistic_screening_and_voi", "fig_k42_4_pcst_fair_ablation_and_corpus")


def _sheet(title, note, footer):
    fig = _page(title, footer)
    fig.text(.956, .947, note, ha="right", va="center", color=MUTED, fontsize=10)
    fig.add_artist(Line2D([.044, .956], [.069, .069], color=HAIR, lw=.85, transform=fig.transFigure))
    return fig


def _panel(fig, x, y, label):
    fig.text(x, y, label, weight="semibold", va="center", fontsize=11.5)


def _axis(fig, box, grid="x"):
    ax = _ax(fig, box, "", grid)
    if grid == "x":
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
    return ax


def _matrix(fig, box, data, low, high, fmt, *, diverging=False):
    """Label vector cells directly, choosing a contrasting foreground per cell."""
    colors = [ORANGE, "#FBFAF5", BLUE] if diverging else ["#EAF3F8", "#91C6D9", BLUE, INK]
    cmap = mpl.colors.LinearSegmentedColormap.from_list("values", colors)
    values = data.to_numpy(dtype=float)
    ax = _axis(fig, box, None)
    mesh = ax.pcolormesh(values, cmap=cmap, vmin=low, vmax=high, edgecolors=WHITE, linewidth=1.3)
    ax.invert_yaxis()
    ax.set_xticks(np.arange(len(data.columns)) + .5, data.columns)
    ax.set_yticks(np.arange(len(data)) + .5, data.index)
    ax.spines["bottom"].set_visible(False)
    for (i, j), value in np.ndenumerate(values):
        bg = mpl.colors.to_hex(mesh.to_rgba(value)) if np.isfinite(value) else WHITE
        foreground = next(c for c in (INK, WHITE, "#000000") if contrast(c, bg) >= 4.5)
        label = format(value, fmt) if np.isfinite(value) else "—"
        ax.text(j+.5, i+.5, label, color=foreground, va="center", ha="center", fontsize=9.5,
                weight="medium")


def _horizontal(fig, box, labels, groups, colors, fmt, *, percent=False):
    ax = _axis(fig, box)
    y = np.arange(len(labels))
    width = .72 / len(groups)
    for i, (values, color) in enumerate(zip(groups, colors, strict=True)):
        centers = y + width * (i - (len(groups)-1)/2)
        ax.barh(centers, values, height=width*.82, color=color)
        for cy, val in zip(centers, values, strict=True):
            ax.annotate(format(val, fmt), (val, cy), (5, 0), textcoords="offset points", va="center",
                        fontsize=9.2, color=INK)
    ax.set_yticks(y, labels)
    ax.set_ylim(len(y)-.5, -.5)
    ax.set_xlim(0, max(map(max, groups)) * 1.22)
    if percent:
        ax.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    else:
        ax.xaxis.set_major_formatter(StrMethodFormatter("{x:,g}"))


def _key(fig, x, y, labels, colors):
    fig.legend([Patch(facecolor=c) for c in colors], labels, ncols=len(labels), frameon=False, fontsize=9,
               loc="center right", bbox_to_anchor=(x, y), handlelength=1.1, columnspacing=1.2, borderaxespad=0)


def _routes(out):
    data = pd.read_csv(out/"network_age_condition_profile.csv")
    routes = data.loc[data.evaluation_year.eq(2025)].sort_values(
        ["age_years", "route_id"], ascending=[False, True]).set_index("route_id")
    return data, routes


def _network(out):
    data, routes = _routes(out)
    gap = pd.read_csv(out/"patch_scissor_gap_analysis.csv")
    by_route = gap.loc[gap.scope.eq("h2_route")].set_index("route_id").loc[routes.index]
    fig = _sheet("路网技术状况与修补痕迹", f"2020–2025 年   /   {len(routes)} 条路线     ·     H2  {by_route.units.sum():,} 个单元",
                 f"a、b  沥青全表（2025 年含 H2 外 {routes.outside_h2_n.sum():,.0f} 条 PQI）   ·   路龄 = 2025 − 通车年"
                 "   ·   MQI 为方向级记录   ·   —  缺测   ·   修补占比按病害记录数计算")
    _panel(fig, .044, .84, "a    标准 PCI 年均值  /  路线与路龄     ·     色阶 90–100")
    _panel(fig, .53, .84, "b    2025 年各指标均值  /  标准 PCI     ·     色阶 80–100")
    timeline = data.pivot(index="route_id", columns="evaluation_year", values="pci_standard_mean").loc[routes.index]
    timeline.index = [f"{r.route_name}   {r.age_years:g} 年" for r in routes.itertuples()]
    metrics = routes[["pci_standard_mean", "rqi_mean", "rdi_mean", "sri_mean", "pssi_mean", "mqi_mean"]].copy()
    metrics.columns = ["PCI", "RQI", "RDI", "SRI", "PSSI", "MQI"]
    metrics.index = routes.route_name
    _matrix(fig, [.161, .503, .324, .287], timeline, 90, 100, ".1f")
    _matrix(fig, [.61, .503, .346, .287], metrics, 80, 100, ".1f")
    _panel(fig, .044, .393, "c    2025 年 H2 修补痕迹占比")
    _panel(fig, .53, .393, "d    2025 年 H2 平均 PCI 差值  /  修补口径 − 标准口径")
    _horizontal(fig, [.127, .143, .35, .208], routes.route_name, [by_route.patch_share], [TEAL], ".1%", percent=True)
    _horizontal(fig, [.61, .143, .346, .208], routes.route_name, [by_route.patch_gap_mean], [ORANGE], ".3f")
    return fig


def _spec(out):
    s = pd.read_csv(out/"spec_evolution_2019_2021_2026.csv")
    _, routes = _routes(out)
    loads = pd.read_csv(out/"esal_route_summary.csv").set_index("route_id").loc[routes.index]
    fig = _sheet("规范筛查范围与累计轴载情景", f"2025 年 H2   /   {len(s):,} 个单元     ·     {len(loads)} 条路线",
                 "工法路况条件与网级需求分列     ·     2026 年上界仅指 PCI、RQI、RDI 区间     ·     轴载为车型换算情景     ·     虚线为设计累计轴载")
    names = dict(fog="含砂雾封层", micro="微表处", composite="复合封层", thin="薄层罩面", ultrathin="超薄罩面")
    _panel(fig, .044, .84, "a    工法路况条件  /  单元")
    _key(fig, .565, .84, ["2019 强制", "2021 推荐"], [BLUE, ORANGE])
    counts = [[s[f"{key}_{year}"].eq("yes").sum() for key in names] for year in [2019, 2021]]
    _horizontal(fig, [.137, .507, .426, .277], list(names.values()), counts, [BLUE, ORANGE], ",d")
    _panel(fig, .608, .84, "b    2026 年网级需求  /  单元")
    bounds = [s[f"network_2026_{k}"].eq("yes").sum() for k in ("open", "closed")]
    _horizontal(fig, [.716, .507, .24, .277], ["上界开  < 90", "上界闭  ≤ 90"], [bounds], [TEAL], ",d")
    _panel(fig, .044, .395, "c    最近观测年分方向平均自然交通量（辆/日）")
    labels = [f"{r.route_name}   {r.traffic_year}" for r in loads.itertuples()]
    _horizontal(fig, [.148, .142, .288, .213], labels,
                [loads.natural_traffic_veh_per_day], [BLUE], ",.0f")
    _panel(fig, .495, .395, "d    累计 ESAL / 设计轴载    ·    基准值与情景区间（对数轴）")
    ax = _axis(fig, [.579, .142, .337, .213])
    y = np.arange(len(loads))
    lo, mid, hi = [loads[f"service_load_ratio_{k}"].to_numpy() for k in ("lo", "mid", "hi")]
    ax.set_xscale("log")
    ax.xaxis.set_minor_locator(NullLocator())
    ax.axvline(1, color=MUTED, ls="--", lw=1.1)
    ax.hlines(y, lo, hi, color=BLUE, lw=2.5)
    ax.plot(mid, y, "o", ms=6.2, color=ORANGE, mec=WHITE, mew=.8)
    for i, value in enumerate(mid):
        ax.text(1.02, i, f"{value:.3f}", va="center", fontsize=9.2, transform=ax.get_yaxis_transform())
    ax.set_yticks(y, routes.route_name)
    ax.set_ylim(len(loads)-.5, -.5)
    ax.set_xticks([.01, .03, .1, .3, 1, 3, 10], ["0.01", "0.03", "0.1", "0.3", "1", "3", "10"])
    ax.set_xlim(.007, 11)
    return fig


def _json(out, name):
    return json.loads((out/f"{name}.json").read_text(encoding="utf-8"))


def _screening(out):
    k1 = _json(out, "exp_k1_plus")["summary"]["preventive"]
    k2 = _json(out, "exp_k2_plus")
    fig = _sheet("分层核验与组合补测", f"Exp-K1+   /   {k1['units']:,} 个预防候选   ·   {k1['pairs']:,} 对     |     Exp-K2+   /   4 类补测包",
                 "L2 待核项变化  " + f"{k1['changed_missing']:,} 对     ·     统一按 v4.2 经验贝叶斯与车辙情景回评     ·     预算分层可重叠     ·     先验仅用于补测估值")
    _panel(fig, .044, .84, "a    预防候选核验项  /  工法对")
    _key(fig, .454, .84, ["触发", "非否决且待核"], [BLUE, ORANGE])
    fields = ("bridge_load_check_passed", "dual_point_coring_completed", "tunnel_clearance_verified")
    counts = [[k1[k][f] for f in fields] for k in ("triggered_pairs", "active_pending_pairs")]
    _horizontal(fig, [.136, .544, .318, .233], ["桥梁荷载验算", "双点取芯", "隧道净空核验"],
                counts, [BLUE, ORANGE], ",d")
    _panel(fig, .044, .422, "b    H2 运营单元 2025 年 PSSI 留出检验  /  Brier 分数")
    calibration = k2["calibration"]
    thresholds = calibration["thresholds"]
    priors = {"constant_global_rate": "全局常数", "beta_only": "仅 Beta", "empirical_bayes": "经验贝叶斯"}
    scores = pd.DataFrame({f"≥ {k}": [values[p]["brier"] for p in priors] for k, values in thresholds.items()},
                          index=priors.values())
    _matrix(fig, [.136, .173, .318, .189], scores, 0, .1, ".5f")
    fig.text(.136, .097, f"训练  {calibration['train_rows']:,} 条     ·     留出  {calibration['heldout_rows']:,} 条",
             fontsize=9, color=MUTED)
    _panel(fig, .506, .84, "c    同尺度信息增益  /  预算上限（万元）")
    ax = _axis(fig, [.568, .544, .385, .225], "y")
    frontier = pd.DataFrame(k2["frontier"]).pivot(index="budget_yuan", columns="method", values="primary_objective")
    budgets = frontier.index.to_numpy()/10000
    curves = [("constant_global_rate", "全局常数", INK, "s", "-"),
              ("v4.2_empirical_bayes_physical", "经验贝叶斯", TEAL, "o", "-"),
              ("v4.1_uniform_p05", "v4.1 均匀", BLUE, "^", "--"),
              ("cost_aware_greedy", "成本贪心", ORANGE, "D", "-."),
              ("single_field_greedy", "单字段贪心", PLUM, "v", ":")]
    for method, label, color, marker, style in curves:
        pooled = method == "constant_global_rate"
        ax.plot(budgets, frontier[method], label=label, color=color, marker=marker, ls=style,
                lw=1.6, markersize=8 if pooled else 4.6, markerfacecolor=WHITE if pooled else color)
    ax.set_xticks(budgets, [f"{b:g}" for b in budgets])
    ax.set_ylim(0, 1.08 * frontier.max().max())
    fig.legend(*ax.get_legend_handles_labels(), ncols=3, loc="upper left", bbox_to_anchor=(.539, .493),
               fontsize=8.8, frameon=False, handlelength=1.8, columnspacing=1.6, borderaxespad=0)
    _panel(fig, .506, .372, "d    补测支出占比变化  /  v4.2 减 v4.1（百分点）")
    shifts = pd.DataFrame(k2["budget_shift"]).pivot(index="stratum", columns="budget_yuan", values="delta_share_pp")
    labels = {"alligator": "龟裂", "no_or_low_pssi": "历史 PSSI 低或缺测",
              "bridge_or_tunnel": "桥隧相交", "older": "长路龄"}
    shifts = shifts.loc[list(labels)].rename(index=labels)
    shifts.columns = [f"{b:g} 万" for b in budgets]
    bound = shifts.abs().max().max()
    _matrix(fig, [.627, .143, .329, .179], shifts, -bound, bound, "+.1f", diverging=True)
    return fig


def _retrieval(out):
    k3a = _json(out, "exp_k3a_pcst_fair_ablation")
    k3b = _json(out, "exp_k3b_corpus_retrieval")
    splits = [k3a["splits"][s] for s in ("regression", "knowledge_v4_unexposed")]
    fig = _sheet("图谱证据打包与规范条款检索",
                 f"Exp-K3a   /   {k3a['char_budget']:,} 字符     |     Exp-K3b   /   {k3b['queries']} 题",
                 f"整题配对     ·     Bootstrap 95% 区间（{k3a['bootstraps']:,} 次）     ·     双侧精确 p 值     ·     单条款 ID 命中     ·     "
                 f"隔离泄漏  {k3b['quarantine_leakage_count']}     ·     MPS / FP16")
    _panel(fig, .044, .84, "a    必需证据组召回率")
    _key(fig, .483, .84, [f"{name} {s['required_count']} 组" for name, s in zip(("回归", "未暴露"), splits)],
         [BLUE, ORANGE])
    methods = {"Direct-E": "Direct-E", "Greedy-v4": "Greedy-v4",
               "PCST-Unconstrained": "PCST 无约束", "PCST-Monotonic": "PCST 单调保护"}
    _horizontal(fig, [.154, .526, .324, .25], list(methods.values()),
                [[s["methods"][m]["recall"] for m in methods] for s in splits], [BLUE, ORANGE], ".1%", percent=True)
    _panel(fig, .044, .414, "b    召回率差  /  PCST 单调保护减对照（百分点）")
    ax = _axis(fig, [.178, .141, .201, .22])
    ax.axvline(0, lw=1, color=MUTED)
    labels = []
    for i, s in enumerate(splits):
        for j, ref in enumerate(["Direct-E", "PCST-Unconstrained"]):
            c, = (r for r in s["contrasts"] if r["reference"] == ref and r["method"] == "PCST-Monotonic")
            y = i*2 + j
            labels.append(("回归", "未暴露")[i] + "  ·  " + methods[ref])
            color = (BLUE, ORANGE)[i]
            lo, hi = np.multiply(c["delta_recall_ci95"], 100)
            ax.hlines(y, lo, hi, lw=2.2, color=color)
            ax.plot(100*c["delta_recall"], y, "o", ms=6, color=color, mec=WHITE, mew=.7)
            ax.text(1.06, y, f"p = {c['exact_p_value']:.5f}", va="center", fontsize=9.2,
                    transform=ax.get_yaxis_transform())
    ax.set_yticks(np.arange(len(labels)), labels)
    ax.set_ylim(len(labels)-.5, -.5)
    ax.set_xlim(-12, 55)
    ax.set_xticks([-10, 0, 10, 20, 30, 40, 50])
    versions = ("v4_1", "v4_2_approved", "v4_2")
    arm_labels = {"v4_1": "v4.1", "v4_2_approved": "v4.2 仅已审", "v4_2": "v4.2 含待签"}
    sizes = [k3b["corpora"][v]["corpus_size"] for v in versions]
    _panel(fig, .513, .84, f"c    条款检索  /  {sizes[0]:,} · {sizes[1]:,} · {sizes[2]:,} 条")
    rows = {}
    for version in versions:
        for mode, name in zip(("sparse", "hybrid", "reranked"), ("稀疏", "混合", "重排"), strict=True):
            values = k3b["metrics"][version][mode]
            metrics = ("recall_at_1", "recall_at_3", "recall_at_5", "recall_at_10", "mrr_at_10", "ndcg_at_3")
            rows[f"{arm_labels[version]}  {name}"] = [values[k] for k in metrics]
    columns = ["R@1", "R@3", "R@5", "R@10", "MRR@10", "nDCG@3"]
    _matrix(fig, [.628, .506, .328, .285], pd.DataFrame.from_dict(rows, orient="index", columns=columns), 0, 1, ".3f")
    _panel(fig, .513, .414, "d    v4.2 分规范重排命中题数")
    by_code = k3b["metrics"]["v4_2"]["reranked"]["by_standard"]
    names = ["JTG 5210-2018", "JTG 5220-2020", "JTG/T 5521-2019", "JTG 5142-2019", "JTG 5421-2018"]
    head = [f"前 {n} 位" for n in (1, 3, 5, 10)]
    hits = {f"{key}   ({by_code[key]['queries']} 题)":
            [round(by_code[key][f"recall_at_{n}"] * by_code[key]["queries"]) for n in (1, 3, 5, 10)]
            for key in names}
    _matrix(fig, [.676, .141, .28, .22], pd.DataFrame.from_dict(hits, orient="index", columns=head), 0, 9, "g")
    return fig


def write_figures(out):
    """Return metadata for the caller's manifest. SVG has outlined glyphs and no embedded bitmaps."""
    out = Path(out)
    directory = out/"figures"
    directory.mkdir(parents=True, exist_ok=True)
    font_path = Path(font_manager.findfont(FONT, fallback_to_default=False))
    audit = dict(font=FONT, font_sha256=sha256(font_path), png_dpi=DPI, figures={})
    rc = {"font.family": FONT, "font.size": 9.7, "axes.unicode_minus": False, "text.color": INK,
          "axes.labelcolor": MUTED, "axes.titlecolor": INK, "svg.hashsalt": "knowledge_v4_2",
          "svg.fonttype": "path", "savefig.facecolor": WHITE}
    with warnings.catch_warnings(), mpl.rc_context(rc):
        warnings.filterwarnings("error", message=".*missing from font.*")
        for name, plot in zip(STEMS, (_network, _spec, _screening, _retrieval), strict=True):
            fig = plot(out)
            labels = _validate(fig)
            png, svg = (directory/f"{name}.{ext}" for ext in ("png", "svg"))
            fig.savefig(svg, format="svg", metadata={"Date": None})
            fig.savefig(png, format="png", dpi=DPI, metadata={"Software": "knowledge_v4_2"})
            with Image.open(png) as image:
                if not np.allclose(image.info["dpi"], DPI, atol=.01) or "<image" in svg.read_text(encoding="utf-8"):
                    raise ValueError(f"Unexpected raster or print resolution: {name}")
                audit["figures"][name] = dict(pixels=list(image.size), labels=labels, png_sha256=sha256(png),
                                              svg_sha256=sha256(svg))
            fig.clear()
    return audit
