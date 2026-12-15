"""Render the five publication figures from sealed Pred-S3 result tables."""

from __future__ import annotations

import json
import warnings
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml
from matplotlib import font_manager
from matplotlib.ft2font import FT2Font
from matplotlib.lines import Line2D
from matplotlib.ticker import PercentFormatter

from pavement_knowledge.evaluation.research_support import sha256_file

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "configs/prediction/pred_s3_test_v1.yaml"
OUTPUT = ROOT / "results/research/performance_prediction/pred_s3_locked_test"
PCI = "pci_standard"
UNIFIED = "unified_all_pci"
PERSISTENCE = "M0a-Persistence"
TREE = "M1+K1"
NEURAL = "M3-KG-STMTN"
HYBRID = "M3+M1-Hybrid"
INK = "#202e39"
GRID = "#e0e7eb"
TEAL = "#007a78"
ORANGE = "#be5531"
BLUE = "#214f91"
PURPLE = "#70579b"
GRAY = "#657480"

PANELS = [
    (UNIFIED, PCI, "统一 PCI"), ("full_5", "pqi", "完整五项 PQI"), ("pci_fallback", PCI, "降级 PCI"),
    ("full_5", PCI, "PCI"), ("full_5", "rqi", "RQI"), ("full_5", "rdi", "RDI"),
    ("full_5", "pbi", "PBI"), ("full_5", "sri", "SRI"),
]
SHORT = {
    PERSISTENCE: "M0a", "M0b-StratifiedDrift": "M0b", "M0c-RidgeAR": "M0c", "M2-MaskedGRU": "M2-GRU",
    "M3-NoK3-NoK4": "M3 无 K3/K4", "M3-NoK3": "M3 无 K3", NEURAL: "M3-KG-STMTN", HYBRID: "M3+M1",
}
COLORS = {
    PERSISTENCE: GRAY, "M0b-StratifiedDrift": "#a4adb2", "M0c-RidgeAR": "#485862",
    "M1-Base": "#417984", TREE: TEAL, "M1+K1+K2": "#0b5158", "M2-MaskedGRU": "#ad8ebf",
    "M3-NoK3-NoK4": "#8469a8", "M3-NoK3": "#52428c", NEURAL: BLUE, HYBRID: ORANGE,
}
ROUTES = {
    "G0422_XINBO": "新博 G0422", "G2518_YUNLUO": "云罗 G2518", "G80_GUANGYUN": "广云 G80",
    "S14_XINYANG_EAST": "新阳东 S14", "S14_XINYANG_WEST": "新阳西 S14",
    "S51_YUNLUO": "云罗 S51", "S6_HEHUIGUAN": "河惠莞 S6",
}


def configure_fonts():
    candidates = ("PingFang SC", "PingFang HK", "Hiragino Sans GB", "Heiti TC", "STHeiti", "Arial Unicode MS",
                  "Songti SC", "Noto Sans CJK SC", "DejaVu Sans")
    installed = {entry.name for entry in font_manager.fontManager.ttflist}
    family = next(name for name in candidates if name in installed)
    font_path = Path(font_manager.findfont(font_manager.FontProperties(family=family), fallback_to_default=False))
    # Matplotlib loads the first face of an Apple font collection by default.
    face = FT2Font(str(font_path))
    plt.rcParams.update({
        "font.family": [face.family_name], "font.size": 10, "figure.facecolor": "white", "text.color": INK,
        "axes.labelcolor": INK, "axes.titlecolor": INK, "xtick.color": INK, "ytick.color": INK,
        "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#a9b6bf",
        "axes.titlelocation": "left", "axes.titlesize": 11, "axes.titlepad": 8, "axes.unicode_minus": False,
        "legend.frameon": False, "legend.fontsize": 9, "grid.color": GRID, "grid.linewidth": 0.7,
        "pdf.fonttype": 42, "svg.fonttype": "path", "svg.hashsalt": "Road_kg_Pred-S3",
        "figure.constrained_layout.h_pad": 0.06, "figure.constrained_layout.w_pad": 0.07,
    })
    return face.family_name, font_path


def _label(model):
    return SHORT.get(model, model)


def _panel(frame, mode=UNIFIED, indicator=PCI, regime="all_operational"):
    return frame.loc[frame["mode"].eq(mode) & frame["indicator"].eq(indicator) & frame["regime"].eq(regime)]


def _dots(ax, labels, data, xlabel, *, references=True):
    ordered = data.set_index("model").loc[labels]
    y = np.arange(len(ordered))
    colors = [COLORS[name] for name in ordered.index]
    if references:
        ax.axvline(ordered.at[PERSISTENCE, "mae"], color=GRAY, lw=0.8, ls="--", alpha=0.7)
    ax.hlines(y, ordered["mae_ci_low"], ordered["mae_ci_high"], colors=colors, lw=1.4)
    ax.scatter(ordered["mae"], y, color=colors, s=24, zorder=3)
    ax.set(xlabel=xlabel, yticks=y, yticklabels=[_label(name) for name in labels], ylim=(len(y) - 0.35, -0.65))
    ax.tick_params(axis="y", length=0, labelsize=9)
    ax.grid(axis="x")
    ax.set_axisbelow(True)


def performance(metrics, models):
    fig = plt.figure(figsize=(12.4, 8.7), layout="constrained")
    fig.suptitle("2024→2025 锁定测试的双模式预测误差", fontsize=16, fontweight="semibold")
    top, bottom = fig.subfigures(2, 1, height_ratios=[1, 1])
    top.suptitle("（a）总体与分模式   ·   点为 MAE，线为 1 km 空间块 Bootstrap 95% 区间", x=.11, ha="left")
    bottom.suptitle("（b）完整五项标签的分项误差   ·   各面板横轴独立，虚线为持续性 MAE", x=.11, ha="left")
    for section, panels in ((top, PANELS[:3]), (bottom, PANELS[3:])):
        for j, (ax, (mode, index, title)) in enumerate(zip(section.subplots(1, len(panels)), panels)):
            selected = _panel(metrics, mode, index)
            _dots(ax, models, selected, "MAE（分）")
            ax.set_title(f"{title}  ·  n={int(selected['n'].iat[0]):,}")
            if j:
                ax.tick_params(labelleft=False)
    return fig


def ablation(metrics, bootstrap):
    fig, (left, right) = plt.subplots(1, 2, figsize=(12.2, 4.7), layout="constrained",
                                      gridspec_kw={"width_ratios": [1, 1.35]})
    fig.suptitle("知识增量与自然演变下的跃升率", fontsize=16, fontweight="semibold")
    pairs = [
        ("K1 · 统一 PCI", TREE, "M1-Base", UNIFIED, PCI),
        ("K2 · 统一 PCI", "M1+K1+K2", TREE, UNIFIED, PCI),
        ("K2 · 完整五项 PQI", "M1+K1+K2", TREE, "full_5", "pqi"),
        ("K4 · 降级 PCI", "M3-NoK3", "M3-NoK3-NoK4", "pci_fallback", PCI),
        ("K4 · 统一 PCI", "M3-NoK3", "M3-NoK3-NoK4", UNIFIED, PCI),
        ("K3 · 完整五项 PQI", NEURAL, "M3-NoK3", "full_5", "pqi"),
    ]
    for i, (title, model, ref, mode, index) in enumerate(pairs):
        rows = _panel(bootstrap, mode, index)
        row = rows.loc[rows["model"].eq(model) & rows["reference"].eq(ref) & rows["error"].eq("mae")].iloc[0]
        color = TEAL if row.ci_low > 0 else ORANGE if row.ci_high < 0 else GRAY
        left.hlines(i, row.ci_low, row.ci_high, color=color, lw=2)
        left.scatter(row.error_reduction, i, color=color, s=32, zorder=3)
    left.axvline(0, color=GRAY, ls="--", lw=1)
    left.set(title="（a）成对误差变化与 95% 区间", xlabel="相对基线的 MAE 降幅（分）",
             yticks=np.arange(len(pairs)), yticklabels=[p[0] for p in pairs], ylim=(len(pairs) - .4, -.6))
    left.tick_params(axis="y", length=0)
    left.grid(axis="x")
    natural = _panel(metrics, regime="natural_evolution")
    for row in natural.itertuples():
        color = COLORS[row.model]
        y1, y2 = row.positive_jump_gt_1_rate, row.positive_jump_gt_2_rate
        right.vlines(row.mae, y2, y1, color=color, lw=1, alpha=.65)
        right.scatter(row.mae, y1, s=34, color=color, marker="o", zorder=3)
        right.scatter(row.mae, y2, s=35, color=color, marker="^", zorder=3)
    annotated = {TREE: ((45, 5), "left"), NEURAL: ((-23, -4), "right"),
                 "M3-NoK3": ((-3, -27), "center"), HYBRID: ((35, -17), "left")}
    for name, (offset, alignment) in annotated.items():
        row = natural.loc[natural["model"].eq(name)].iloc[0]
        right.annotate(_label(name), (row.mae, row.positive_jump_gt_2_rate),
                       xytext=offset, textcoords="offset points", ha=alignment, color=COLORS[name], fontsize=9,
                       arrowprops={"arrowstyle": "-", "lw": .7, "color": COLORS[name], "alpha": .72})
    right.set(title="（b）自然演变 · 统一 PCI", xlabel="MAE（分）", ylabel="预测正向跃升占比")
    right.yaxis.set_major_formatter(PercentFormatter(1))
    right.grid(axis="y")
    right.legend(handles=[Line2D([], [], marker=marker, color=GRAY, ls="none", label=label)
                          for marker, label in (("o", ">1 分"), ("^", ">2 分"))], loc="upper right")
    right.margins(x=.12, y=.14)
    return fig


def calibration_and_tail(metrics, intervals, models, case_model):
    fig = plt.figure(figsize=(13.6, 5.5), layout="constrained")
    fig.suptitle("80% 预测区间与高风险尾部误差", fontsize=16, fontweight="semibold")
    coverage, risk = fig.subfigures(1, 2, width_ratios=[1, 1.17])
    coverage.suptitle(f"（a）{_label(case_model)} 区间质量", x=.12, ha="left")
    risk.suptitle("（b）自然演变尾部 · 统一 PCI", x=.14, ha="left")
    a, b = coverage.subplots(1, 2)
    subset = intervals.loc[intervals["model"].eq(case_model) & intervals["nominal_coverage"].eq(.8)]
    ordered = pd.concat([_panel(subset, mode, index) for mode, index, _ in PANELS], ignore_index=True)
    y = np.arange(len(PANELS))
    for axis, metric, title in ((a, "picp", "经验覆盖率"), (b, "mpiw", "平均区间宽度（分）")):
        for delta, (method, color, marker, label) in zip((-.14, .14), (
            ("raw", GRAY, "o", "原始"), ("conformal", TEAL, "s", "校准后"),
        )):
            scores = ordered.loc[ordered["method"].eq(method), metric].to_numpy()
            axis.plot(scores, y + delta, marker=marker, color=color, lw=0, markersize=4.8, label=label)
        axis.set(xlabel=title, yticks=y, yticklabels=[p[2] for p in PANELS], ylim=(len(y) - .4, -.6))
        axis.tick_params(axis="y", length=0, labelleft=axis is a)
        axis.grid(axis="x")
    a.axvline(.8, color=ORANGE, ls="--", lw=1, label="80% 名义覆盖")
    a.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    coverage.legend(*a.get_legend_handles_labels(), loc="outside lower center", ncols=3)
    c, d = risk.subplots(1, 2)
    tail = _panel(metrics, regime="natural_evolution").set_index("model").loc[models]
    y = np.arange(len(models))
    for axis, metric, label in ((c, "mae_tail", "尾部 MAE（分）"), (d, "skill_tail", "相对持续性 Skill")):
        axis.scatter(tail[metric], y, c=[COLORS[name] for name in models], s=25, zorder=3)
        axis.axvline(tail.at[PERSISTENCE, metric], color=GRAY, ls="--", lw=1)
        axis.set(xlabel=label, yticks=y, yticklabels=[_label(name) for name in models], ylim=(len(y) - .4, -.6))
        axis.tick_params(axis="y", length=0, labelleft=axis is c, labelsize=9)
        axis.grid(axis="x")
    d.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    return fig


def robustness(rolling, loro, core, routes):
    fig, (a, b) = plt.subplots(1, 2, figsize=(12.8, 5.5), layout="constrained")
    fig.suptitle("年度滚动起点与高速公路留一路泛化", fontsize=16, fontweight="semibold")
    trajectory = _panel(rolling).pivot(index="origin", columns="model", values="mae")
    route_scores = _panel(loro.loc[loro["scope"].eq("route")]).pivot(index="route_id", columns="model", values="mae")
    markers = ("o", "s", "^", "D", "P", "v")
    for marker, name in zip(markers, core):
        a.plot(trajectory.index, trajectory[name], marker=marker, color=COLORS[name], lw=1.65,
               markersize=6, label=_label(name))
    a.set(title="（a）三个扩展训练窗 · 统一 PCI", ylabel="MAE（分）", xticks=[2022, 2023, 2024],
          xticklabels=["2022→2023", "2023→2024", "2024→2025"])
    a.grid(axis="y")
    subset = [name for name in core if name != "M2-MaskedGRU"]
    y = np.arange(len(routes))
    for delta, name in zip(np.linspace(-.29, .29, len(subset)), subset):
        b.scatter(route_scores.loc[routes, name], y + delta, color=COLORS[name],
                  marker=markers[core.index(name)], s=31, zorder=3)
    b.set(title="（b）七路留出测试 · 统一 PCI", xlabel="MAE（分）", yticks=y,
          yticklabels=[ROUTES[r] for r in routes], ylim=(len(y) - .35, -.65))
    b.grid(axis="x")
    b.tick_params(axis="y", length=0)
    fig.legend(*a.get_legend_handles_labels(), loc="outside lower center", ncols=6)
    return fig


def attribution_and_cases(attribution, cases, case_model):
    fig = plt.figure(figsize=(13.1, 6.6), layout="constrained")
    fig.suptitle("工程特征归因与两段实际百米轨迹", fontsize=16, fontweight="semibold")
    left, right = fig.subfigures(1, 2, width_ratios=[1.2, 1])
    left.suptitle("（a）M1+K1 · PCI 特征族", x=.14, ha="left")
    right.suptitle(f"（b）{_label(case_model)} · PCI 点预测与 80% 区间", x=.12, ha="left")
    picked = attribution.loc[attribution["feature"].isna() & attribution["indicator"].eq(PCI)]
    normalized = picked.pivot(index=["method", "family"], columns="mode", values="importance")
    labels = {"base": "基础特征", "k1_total": "K1 合计", "distress_anatomy": "病害构成",
              "pavement_structure": "路面结构", "traffic_service_age": "交通与服役年限", "maintenance_history": "养护历史"}
    y = np.arange(len(labels))
    axes = left.subplots(1, 2)
    for ax, (method, title) in zip(axes, [
        ("catboost_prediction_values_change", "CatBoost 内置贡献"),
        ("test_grouped_permutation_delta_mae", "联合置换 ΔMAE（分）"),
    ]):
        values = normalized.loc[method].loc[list(labels)]
        for delta, (mode, label, color) in zip((-.16, .16), (("full_5", "完整五项", TEAL),
                                                            ("pci_fallback", "PCI 降级", BLUE))):
            ax.barh(y + delta, values[mode], color=color, height=.28, label=label)
        ax.axvline(0, color=GRAY, lw=.7)
        ax.set(xlabel=title, yticks=y, yticklabels=list(labels.values()), ylim=(len(y)-.4, -.6))
        ax.tick_params(axis="y", length=0, labelleft=ax is axes[0])
        ax.grid(axis="x")
        ax.set_axisbelow(True)
    left.legend(*axes[0].get_legend_handles_labels(), loc="outside lower center", ncols=2)
    trajectories = right.subplots(2, 1, sharex=True)
    for ax, (mode, title) in zip(trajectories, (("full_5", "完整五项主车道"), ("pci_fallback", "PCI 降级外侧车道"))):
        subset = cases.loc[cases["prediction_mode"].eq(mode)].sort_values("year")
        prediction = subset.loc[subset["forecast"].notna()].iloc[0]
        ax.plot(subset["year"], subset["observed_pci"], color=BLUE, marker="o", lw=1.55, ms=4.5, label="实测 PCI")
        ax.errorbar(prediction.year + .15, prediction.forecast,
                    yerr=[[prediction.forecast - prediction.p10], [prediction.p90 - prediction.forecast]],
                    fmt="D", markersize=4.4, color=ORANGE, capsize=3.8, lw=1.5, label="2025 预测及区间")
        ax.set(title=f"{title}   ·   {ROUTES[prediction.route_id]}\n{prediction.segment_id}",
               ylabel="PCI（分）", xlim=(2019.78, 2025.38))
        ax.title.set_fontsize(9.5)
        ax.grid(axis="y")
        ax.margins(y=.18)
    trajectories[-1].set(xticks=range(2020, 2026), xlabel="评价年")
    right.legend(*trajectories[0].get_legend_handles_labels(), loc="outside lower center", ncols=2)
    return fig


def main():
    started = perf_counter()
    config = yaml.safe_load(CONFIG_PATH.read_text("utf-8"))
    manifest_path = OUTPUT / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    if manifest["stage"] != "Pred-S3" or manifest["settings"] != json.loads(json.dumps(config)):
        raise ValueError("Figures require the matching Pred-S3 evaluation manifest")
    names = ["test_model_comparison", "test_paired_bootstrap", "test_interval_calibration",
             "rolling_origin_stability", "loro_route_generalization", "test_feature_attribution", "test_case_trajectories"]
    source = {}
    for name in names:
        path = OUTPUT / f"{name}.csv"
        if sha256_file(path) != manifest["outputs_sha256"][path.name]:
            raise ValueError(f"Evaluation table hash changed: {path.name}")
        source[name] = pd.read_csv(path)
    specs = config["figures"]
    models = list(config["models"])
    metrics = source["test_model_comparison"]
    case_model = specs["case_model"]
    family, font = configure_fonts()
    build = (
        (performance, (metrics, models)),
        (ablation, (metrics, source["test_paired_bootstrap"])),
        (calibration_and_tail, (metrics, source["test_interval_calibration"], models, case_model)),
        (robustness, (source["rolling_origin_stability"], source["loro_route_generalization"],
                      config["core_models"], config["loro"]["routes"])),
        (attribution_and_cases, (source["test_feature_attribution"], source["test_case_trajectories"], case_model)),
    )
    fig_dir = OUTPUT / specs["directory"]
    if fig_dir != OUTPUT / "figures":
        raise ValueError("Figures require the declared Pred-S3 figures directory")
    fig_dir.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=OUTPUT) as staging, warnings.catch_warnings():
        warnings.filterwarnings("error", message=r"Glyph .* missing from font")
        warnings.filterwarnings("error", message=r"constrained_layout not applied.*")
        staging = Path(staging)
        for stem, (builder, args) in zip(specs["stems"], build, strict=True):
            fig = builder(*args)
            try:
                for ext in specs["formats"]:
                    metadata = {"CreationDate": None, "ModDate": None} if ext == "pdf" else {"Date": None} if ext == "svg" else {}
                    fig.savefig(staging / f"{stem}.{ext}", dpi=specs["dpi"], metadata=metadata)
            finally:
                plt.close(fig)
        figures = sorted(staging.iterdir())
        hashes = {str((fig_dir / p.name).relative_to(OUTPUT)): sha256_file(p) for p in figures}
        manifest["outputs_sha256"].update(hashes)
        manifest["inputs_sha256"][str(Path(__file__).resolve().relative_to(ROOT))] = sha256_file(Path(__file__))
        manifest["figures"] = {
            "outputs": sorted(hashes), "dpi": specs["dpi"], "font_family": family,
            "font_file": font.name, "font_sha256": sha256_file(font), "matplotlib": matplotlib.__version__,
            "missing_glyph_warnings": 0,
        }
        manifest["timings_seconds"]["figure_export_seconds"] = perf_counter() - started
        (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")
        for path in figures:
            path.replace(fig_dir / path.name)
        (staging / "manifest.json").replace(manifest_path)
    print(f"Exported {len(hashes)} figure files at {specs['dpi']} DPI (PNG), using {family}. Missing glyph warnings: 0.")


if __name__ == "__main__":
    main()
