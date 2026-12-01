"""Render Route A diagnostic figures directly from recorded evidence and denominators."""
from csv import DictReader

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import configure_matplotlib_chinese, read_jsonl
import matplotlib.pyplot as plt
import numpy as np


TASK_NAMES = {
    "multi_hop": "多跳路径", "multi_source": "多源关联", "normative_clause": "规范条款",
    "similar_case": "相似案例", "historical_state": "历史观测", "missing_conflict": "档案缺项",
    "single_fact": "单项事实", "derived_knowledge": "派生知识",
}


def load(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(DictReader(f))


def save(fig, directory, name):
    directory.mkdir(parents=True, exist_ok=True)
    fig.savefig(directory / f"{name}.pdf", bbox_inches="tight", pad_inches=.12)
    fig.savefig(directory / f"{name}.svg", bbox_inches="tight", pad_inches=.12)
    fig.savefig(directory / f"{name}.png", dpi=600, bbox_inches="tight", pad_inches=.12)
    plt.close(fig)


def plot_fusion(stage):
    rows = load(stage / "fusion_efficiency.csv")
    metrics = load(stage / "metrics_by_task.csv")
    plotted = [r for r in rows if r["method"] in {"E5-2", "E5-3", "E5-4", "E5-5"}]
    fig, ax = plt.subplots(figsize=(6.2, 3.35), layout="constrained")
    for index, r in enumerate(plotted):
        x, y = float(r["p95_ms"]), float(r["complete_pass"])
        ax.scatter(x, y, color="#236D75" if r["method"] == "E5-5" else "#6D8093", s=32)
        n_scored = sum(int(m["n"]) for m in metrics if m["method"] == r["method"] and m["metric"] == "complete_pass")
        ax.annotate(f'{r["method"]}  (n={n_scored})', (x,y), xytext=(6, 5 if index%2==0 else -13),
                    textcoords="offset points", fontsize=8)
    ax.set(title="融合的证据通过率与热查询耗时", xlabel="查询 P95（ms）", ylabel="参考证据通过率", ylim=(0,1.02))
    ax.margins(x=.27)
    ax.grid(axis="y", color="#E3E9EF")
    save(fig, stage / "figures", "fusion_quality_efficiency")

    tasks = ["multi_source", "multi_hop", "normative_clause", "similar_case"]
    methods = [r["method"] for r in rows if r["method"].startswith("E5-") and r["method"] not in ("E5-0", "E5-1")]
    data = {(r["method"],r["task_category"]): r for r in metrics if r["metric"]=="required_channel_recall"}
    grid = np.full((len(tasks),len(methods)),np.nan)
    for i, task in enumerate(tasks):
        for j, method in enumerate(methods):
            row = data.get((method, task))
            if row and row["mean"]:
                grid[i,j] = float(row["mean"])
    fig, ax = plt.subplots(figsize=(8.5, 3.5), layout="constrained")
    cmap = plt.get_cmap("YlGnBu").with_extremes(bad="#E9EDF0")
    im = ax.imshow(grid, cmap=cmap, vmin=0, vmax=1, aspect="auto")
    for i, task in enumerate(tasks):
        for j, method in enumerate(methods):
            value = grid[i,j]
            n = data.get((method, task),{}).get("n",0)
            ax.text(j,i, f"{value:.2f}\nn={n}" if np.isfinite(value) else "N/A", ha="center", va="center",
                    color="white" if value > .65 else "#233448", fontsize=8)
    ax.set(xticks=range(len(methods)), xticklabels=methods, yticks=range(len(tasks)),
           yticklabels=[TASK_NAMES[k] for k in tasks], title="题型所需通道的调用率及模块消融")
    ax.tick_params(axis="x", labelrotation=25)
    fig.colorbar(im, ax=ax, label="所需通道调用率")
    save(fig, stage / "figures", "fusion_routing_ablation")


def plot_sources(stage, root):
    metrics = load(stage / "raw_cell_metrics.csv")
    fig, ax = plt.subplots(figsize=(5.7,3.2), layout="constrained")
    labels = [TASK_NAMES[r["task_category"]] for r in metrics]
    n = [int(r["n"]) for r in metrics]
    values = [float(r["mean"]) * count for r,count in zip(metrics,n)]
    ax.barh(labels, n, color="#E5EDF1", height=.45)
    ax.barh(labels, values, color="#2A7882", height=.45)
    for i,(v,total) in enumerate(zip(values,n)):
        ax.text(v+.35,i,f"{v:.0f}/{total}",va="center")
    ax.set(xlim=(0,max(n)+6), xlabel="值及定位均吻合的题数 / 可计分题数", title="档案单元格核查结果")
    save(fig, stage / "figures", "raw_cell_verification")

    records = read_jsonl(root / "data/benchmark/research/inherited_query_registry.jsonl")
    records += read_jsonl(root / "data/benchmark/research/raw_cell_benchmark.jsonl")
    task_names = list(TASK_NAMES)
    dev = [sum(q["task_category"]==k and q["split"]=="dev" for q in records) for k in task_names]
    test = [sum(q["task_category"]==k and q["split"]=="test" for q in records) for k in task_names]
    fig, ax = plt.subplots(figsize=(6.4, 4.2), layout="constrained")
    ax.barh([TASK_NAMES[k] for k in task_names], dev, color="#B9CCDA", label="开发分区")
    ax.barh([TASK_NAMES[k] for k in task_names], test, left=dev, color="#236D75", label="测试分区")
    ax.set(xlabel="登记题数", title="路线 A 题目登记与分区")
    ax.legend(loc="lower right", fontsize=8)
    save(fig, stage / "figures", "benchmark_distribution")


if __name__ == "__main__":
    family = configure_matplotlib_chinese()
    plt.rcParams.update({"font.family": "sans-serif", "font.sans-serif": [family, "Arial", "DejaVu Sans"],
                         "svg.fonttype": "none", "pdf.fonttype": 42})
    root = find_project_root()
    base = root / "results/research"
    plot_fusion(base / "knowledge_fusion")
    plot_sources(base / "credibility_and_robustness", root)
