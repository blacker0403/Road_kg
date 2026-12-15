"""Render independent P8 figures directly from the reproducible metric tables."""

from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np

from .benchmark_builder import read_jsonl

INK = "#222C3D"
BLUE = "#34679B"
TEAL = "#1A796E"
ORANGE = "#A86235"
NEUTRAL = "#7C899A"
GRID = "#E3E9EF"
TEXT_LABELS = {"R0_bm25": "BM25", "R1_dense": "Dense", "R2_hybrid": "Hybrid"}
DIMENSIONS = {
    "condition": "技术状况",
    "distress": "病害",
    "structure": "结构",
    "traffic": "交通",
    "history": "服役与养护史",
    "semantic": "语义",
}
CASE_LABELS = {
    "C0_semantic": "C0 仅语义",
    "C1_condition": "C1 仅技术状况",
    "C2_condition_distress": "C2 加入病害",
    "C3_plus_structure": "C3 加入结构",
    "C4_plus_traffic_history": "C4 加入交通与养护史",
    "C5_all": "C5 六维",
    "equal_weights": "六维等权",
    "no_coverage_penalty": "取消覆盖率惩罚",
    "no_minimum_coverage": "取消最低覆盖阈值",
    "no_compatibility_filter": "取消构造兼容性过滤",
    "no_quality_filter": "取消质量分级过滤",
    "no_group_deduplication": "取消工程组去重",
} | {f"without_{key}": f"移除{label}" for key, label in DIMENSIONS.items()}
STATE_LABELS = {
    "applicable": "适用",
    "not_applicable": "不适用",
    "insufficient_information": "信息不足",
    "conflict": "冲突",
    "unanswered": "未输出",
}
ERROR_LABELS = {
    "fact_or_entity_mismatch": "事实或实体定位不符",
    "exact_provenance_path_missing": "缺少准确溯源路径",
    "necessary_condition_bypassed": "必要条件漏拦截",
    "rule_state_mismatch": "规则状态不符",
    "no_annotated_clause_in_top_k": "前10未命中标注条款",
    "no_reference_case_in_top_k": "前10未命中参考案例",
    "positive_unverified_in_reference_pool": "无标注正例题仍有返回",
    "edition_availability_mismatch": "版本时间边界不符",
    "strict_engineering_gate_failure": "历史截面可用性处理不符",
    "case_scope_violation": "案例越界",
}


def figure_config():
    fonts = {font.name for font in font_manager.fontManager.ttflist}
    family = next(
        (
            name
            for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei")
            if name in fonts
        ),
        None,
    )
    if not family:
        raise RuntimeError("A Chinese sans-serif font is required to export P8 figures")
    plt.rcParams.update(
        {
            "font.family": [family, "DejaVu Sans"],
            "font.size": 8,
            "axes.unicode_minus": False,
            "svg.fonttype": "none",
            "pdf.fonttype": 42,
            "text.color": INK,
            "axes.labelcolor": INK,
            "xtick.color": INK,
            "ytick.color": INK,
            "axes.spines.right": False,
            "axes.spines.top": False,
            "axes.edgecolor": NEUTRAL,
            "legend.frameon": False,
            "figure.facecolor": "white",
            "axes.titlelocation": "left",
        }
    )


def export(fig, folder, name):
    fig.canvas.draw()
    fig.savefig(folder / f"{name}.svg", bbox_inches="tight", pad_inches=0.12)
    fig.savefig(folder / f"{name}.pdf", bbox_inches="tight", pad_inches=0.12)
    fig.savefig(folder / f"{name}.png", dpi=600, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)


def axis(title, size=(5.55, 3.1)):
    fig, ax = plt.subplots(figsize=size, layout="constrained")
    ax.set_title(title, fontsize=10.5, fontweight="bold", pad=10)
    ax.set_axisbelow(True)
    return fig, ax


def text_plots(by_key, folder, cutoffs):
    def data(method, metric, k):
        return by_key["text", method, metric, k]

    metrics = {
        "precision": "Precision",
        "recall": "Recall",
        "mrr": "MRR",
        "ndcg": "nDCG",
    }
    n = data("R2_hybrid", "ndcg", 10)["n"]
    fig, ax = axis(f"回顾性规范检索对比（测试集 {n} 题）")
    ax.grid(axis="y", color=GRID)
    for i, (method, label) in enumerate(TEXT_LABELS.items()):
        ax.bar(
            np.arange(len(metrics)) + (i - 1) * 0.24,
            [data(method, key, 10)["mean"] for key in metrics],
            width=0.22,
            label=label,
            color=[NEUTRAL, BLUE, TEAL][i],
        )
    ax.set_xticks(range(len(metrics)), list(metrics.values()))
    ax.set_ylabel("Top-10 指标")
    ax.set_ylim(0, 1)
    ax.legend(loc="upper center", ncols=3)
    export(fig, folder, "01_text_comparison")

    fig, ax = axis(f"回顾性规范检索的 Top-K 变化（测试集 {n} 题）")
    for index, (method, label) in enumerate(TEXT_LABELS.items()):
        style = [("--", "s", NEUTRAL), ("-.", "^", BLUE), ("-", "o", TEAL)][index]
        ax.plot(
            cutoffs,
            [data(method, "ndcg", k)["mean"] for k in cutoffs],
            ls=style[0],
            marker=style[1],
            color=style[2],
            label=label,
            lw=1.75,
            ms=5,
        )
    ax.set(xlabel="K", ylabel="nDCG@K", ylim=(0, 1), xticks=cutoffs)
    ax.grid(axis="y", color=GRID)
    ax.legend(loc="upper center", ncols=3)
    export(fig, folder, "02_text_top_k")


def ablation_plot(by_key, folder):
    rows = [
        (method, by_key["case", method, "ndcg", 10])
        for method in CASE_LABELS
        if ("case", method, "ndcg", 10) in by_key
    ]
    n = rows[0][1]["n"]
    fig, ax = axis(f"案例检索消融（有标注正例的测试题 {n} 道）", (6.1, 5.9))
    ax.grid(axis="x", color=GRID)
    for i, (method, row) in enumerate(rows):
        center = row["mean"]
        color = (
            TEAL if method == "C5_all" else BLUE if method.startswith("C") else NEUTRAL
        )
        ax.barh(i, center, color=color, height=0.58)
        if row["ci_low"] is not None:
            ax.hlines(i, row["ci_low"], row["ci_high"], color=INK, linewidth=0.8)
        ax.text(1.025, i, f"{center:.3f}", ha="left", va="center", fontsize=7)
    ax.set_yticks(range(len(rows)), [CASE_LABELS[m] for m, _ in rows])
    ax.set_xticks([0, 0.25, 0.5, 0.75, 1])
    ax.set_xlim(0, 1.16)
    ax.invert_yaxis()
    ax.set_xlabel("nDCG@10（线段为按空间块 bootstrap 的 95% 区间）")
    export(fig, folder, "03_case_ablation")


def sensitivity_plots(rows, manifest, folder):
    values = {r["method"]: r["mean"] for r in rows}
    specs = manifest["variants"]["sensitivity"]
    spec = manifest["evaluation"]["sensitivity"]
    n = next(r["n"] for r in rows if r["method"] == "default")
    fig, ax = axis(f"案例覆盖阈值与惩罚指数（开发集 {n} 道有正例题）")
    thresholds = spec["coverage_thresholds"]
    exponents = spec["coverage_exponents"]
    z = np.array(
        [
            [
                values.get(
                    f"coverage_{threshold:.2f}_gamma_{exponent:.1f}", values["default"]
                )
                for exponent in exponents
            ]
            for threshold in thresholds
        ]
    )
    mesh = ax.imshow(
        z, cmap="PuBu", aspect="auto", vmin=0, vmax=max(0.01, float(np.max(z))) * 1.15
    )
    for row, col in np.ndindex(z.shape):
        ax.text(
            col,
            row,
            f"{z[row, col]:.3f}",
            ha="center",
            va="center",
            color="white" if z[row, col] > mesh.norm.vmax * 0.72 else INK,
            fontsize=8.5,
        )
    ax.set_yticks(range(len(thresholds)), [f"{value:.2f}" for value in thresholds])
    ax.set_xticks(range(len(exponents)), [f"{value:.1f}" for value in exponents])
    ax.set(xlabel="覆盖率惩罚指数 γ", ylabel="最低覆盖阈值")
    fig.colorbar(mesh, ax=ax, label="题均 nDCG@10", fraction=0.068, pad=0.035)
    export(fig, folder, "04_coverage_sensitivity")

    fig, ax = axis(f"案例单维权重扰动（开发集 {n} 道有正例题）", (5.6, 3.6))
    ax.grid(axis="x", color=GRID)
    weights = list(specs["default"]["weights"])
    y = np.arange(len(weights))
    for offset, factor, color in zip(
        [-0.16, 0.16], spec["weight_factors"], [BLUE, ORANGE]
    ):
        delta = [values[f"{key}_x{factor:.2f}"] - values["default"] for key in weights]
        ax.barh(y + offset, delta, height=0.29, color=color, label=f"权重乘 {factor:g}")
    ax.axvline(0, color=INK, lw=0.8)
    ax.set_yticks(y, [DIMENSIONS[key] for key in weights])
    ax.invert_yaxis()
    ax.set_xlabel("相对默认权重的 nDCG@10 差值")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.19), ncols=2)
    export(fig, folder, "05_weight_sensitivity")


def rule_plot(rules, folder):
    test = rules["test"]
    fig, ax = axis(f"规则四态混淆矩阵（测试集 {test['observed']} 题）", (5.25, 3.75))
    z = np.array(test["matrix"])
    color = ax.imshow(z, cmap="PuBu", aspect="auto", vmin=0, vmax=max(1, z.max()))
    for row, col in np.ndindex(z.shape):
        ax.text(
            col,
            row,
            str(z[row, col]),
            ha="center",
            va="center",
            fontsize=9,
            color="white" if z[row, col] > 0.65 * z.max() else INK,
        )
    ax.set_xticks(range(len(test["labels"])), [STATE_LABELS[x] for x in test["labels"]])
    ax.set_yticks(range(4), [STATE_LABELS[x] for x in test["labels"][:4]])
    ax.set(xlabel="规则引擎输出", ylabel="独立核对状态")
    fig.colorbar(color, ax=ax, label="问题数", fraction=0.07, pad=0.05)
    export(fig, folder, "06_rule_confusion")


def graph_plot(out, folder):
    rows = read_jsonl(out / "observations.jsonl")
    sample = next((r for r in rows if r.get("graph_paths") and r["exact_path"]), None)
    if not sample:
        return
    path = next(
        p
        for p in sample["graph_paths"]
        if len(p["nodes"]) == 3
        and p["nodes"][0] == sample["returned_segment_id"]
        and set(p["nodes"][1:]).issubset(sample["evidence_found"])
    )
    fig, ax = axis(f"真实检测来源子图（{sample['query_id']}）", (6.9, 2.1))
    ax.axis("off")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    for index, (name, identity, x) in enumerate(
        zip(
            ["道路单元", f"PQI 检测 · {sample['actual']:.2f}", "Excel 源记录"],
            path["nodes"],
            [0.16, 0.50, 0.84],
        )
    ):
        if index == 0:
            prefix, start, end = identity.rsplit("_", 2)
            identity = f"{prefix}_\n{start}_{end}"
        ax.text(
            x,
            0.58,
            f"{name}\n{identity}",
            ha="center",
            va="center",
            fontsize=7,
            color=INK,
            bbox=dict(
                boxstyle="round,pad=.65",
                fc="#EDF5FA" if index != 1 else "#E7F4ED",
                ec=BLUE,
                lw=0.8,
            ),
        )
    for index, relation in enumerate(path["relations"]):
        x = 0.33 + index * 0.34
        ax.annotate(
            "",
            xy=(x + 0.066, 0.54),
            xytext=(x - 0.066, 0.54),
            arrowprops=dict(arrowstyle="->", lw=1.0, color=INK),
        )
        ax.text(x, 0.71, relation, ha="center", fontsize=6.2)
    source_tail = sample["expected_locator"].split("#sheet=")[-1]
    ax.text(0.50, 0.18, "原表定位  " + source_tail, ha="center", fontsize=7.4)
    export(fig, folder, "07_verified_subgraph")


def error_plot(errors, folder):
    histogram = Counter(
        r["failure"]
        for r in errors
        if r["split"] == "test" and r["knowledge_time_mode"] == "retrospective"
    )
    if not histogram:
        return
    fig, ax = axis(
        "回顾性测试的失败与待核实返回", (5.7, max(2.1, 0.39 * len(histogram) + 0.95))
    )
    ax.grid(axis="x", color=GRID)
    categories, counts = zip(*histogram.most_common())
    bars = ax.barh(
        [ERROR_LABELS[x] for x in categories], counts, color=BLUE, height=0.56
    )
    ax.bar_label(bars, fontsize=7, padding=3)
    ax.set_xlim(0, max(counts) * 1.23)
    ax.set_xlabel("问题数")
    ax.invert_yaxis()
    export(fig, folder, "08_test_errors")


def fusion_plot(by_key, folder):
    systems = [
        "R2_hybrid",
        "R3_plus_kg",
        "R4_plus_case",
        "R5_plus_kg_case",
        "R6_plus_rules",
    ]
    heads = ["Hybrid", "+ KG", "+ Case", "+ KG + Case", "+ Rules"]
    rows = [by_key["fusion", method, "complete_task", None] for method in systems]
    counts = [r["n"] for r in rows]
    denominator = (
        str(counts[0]) if len(set(counts)) == 1 else "/".join(map(str, counts))
    )
    fig, ax = axis(f"完整证据任务命中（回顾性测试 {denominator} 题）")
    vals = [r["mean"] if r["mean"] is not None else np.nan for r in rows]
    bars = ax.bar(heads, vals, color=[NEUTRAL, BLUE, BLUE, BLUE, TEAL], width=0.61)
    ax.bar_label(
        bars,
        labels=[f"{val:.1%}" if np.isfinite(val) else "未执行" for val in vals],
        fontsize=7,
        padding=3,
    )
    ax.set(ylim=(0, 1.05), ylabel="完整命中率")
    export(fig, folder, "09_fusion_evidence")


def plot_all(root, out, records, rules, errors, manifest):
    figure_config()
    folder = out / "figures"
    folder.mkdir(exist_ok=True)
    by_key = {
        (r["task"], r["method"], r["metric"], r.get("k")): r
        for r in records
        if r["split"] == "test"
        and r["knowledge_time_mode"] == "retrospective"
        and r["scope"] == "all"
    }
    dev = [
        r
        for r in records
        if r["task"] == "sensitivity_dev"
        and r["metric"] == "ndcg"
        and r["scope"] == "all"
        and r.get("k") == 10
    ]
    text_plots(by_key, folder, manifest["evaluation"]["top_k"])
    ablation_plot(by_key, folder)
    sensitivity_plots(dev, manifest, folder)
    rule_plot(rules, folder)
    graph_plot(out, folder)
    error_plot(errors, folder)
    fusion_plot(by_key, folder)
