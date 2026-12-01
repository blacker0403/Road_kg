"""Export reproducible route A schematics for the thesis evidence package."""

from matplotlib import pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import configure_matplotlib_chinese


def draw(filename, nodes, edges, bounds):
    fig, ax = plt.subplots(figsize=(7.2, 3.35))
    fig.subplots_adjust(left=0, right=1, bottom=0, top=1)
    ax.set(xlim=bounds[:2], ylim=bounds[2:])
    ax.axis("off")
    boxes = {}
    labels = []
    for key, (x, y, w, h, label, highlight) in nodes.items():
        box = FancyBboxPatch((x - w / 2, y - h / 2), w, h,
            boxstyle="round,pad=0.03,rounding_size=0.09", linewidth=0.7,
            edgecolor="#2B596A" if highlight else "#7E96A1",
            facecolor="#E6F1F2" if highlight else "#F6F8FA", zorder=2)
        ax.add_patch(box)
        boxes[key] = box
        labels.append((box, ax.text(x, y, label, ha="center", va="center", fontsize=8.5,
                                   color="#1D3741", linespacing=1.35, zorder=3)))
    for origin, destination, *style in edges:
        ax.add_patch(FancyArrowPatch(nodes[origin][:2], nodes[destination][:2],
            patchA=boxes[origin], patchB=boxes[destination], shrinkA=2, shrinkB=2,
            arrowstyle="-|>", mutation_scale=8, color="#54707A", linewidth=0.85,
            linestyle="--" if style else "-", zorder=1))
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    for box, label in labels:
        text_bounds = label.get_window_extent(renderer)
        container = box.get_window_extent(renderer)
        assert container.contains(text_bounds.x0, text_bounds.y0)
        assert container.contains(text_bounds.x1, text_bounds.y1)
    out = find_project_root() / "results/research/research_delivery/figures"
    out.mkdir(parents=True, exist_ok=True)
    fig.savefig(out / f"{filename}.svg", bbox_inches="tight", pad_inches=0.12)
    fig.savefig(out / f"{filename}.pdf", bbox_inches="tight", pad_inches=0.12)
    fig.savefig(out / f"{filename}.png", bbox_inches="tight", pad_inches=0.12, dpi=600)
    plt.close(fig)


def main():
    chinese_font = configure_matplotlib_chinese()
    plt.rcParams.update({"font.family": [chinese_font, "Arial", "sans-serif"],
                         "svg.fonttype": "none", "pdf.fonttype": 42})
    draw("01_research_framework", {
        "fact": (1.0, 3.0, 1.8, 0.8, "工程原始档案", False),
        "norm": (1.0, 0.9, 1.8, 0.8, "规范原文与效期", False),
        "align": (3.2, 3.0, 2.0, 0.8, "RQ1 时空关联", True),
        "graph": (5.8, 3.6, 2.2, 0.8, "RQ2 图谱与派生", True),
        "case": (5.8, 2.3, 2.2, 0.8, "RQ3 两级案例检索", True),
        "clause": (5.8, 0.9, 2.2, 0.8, "RQ4 条款扩展", True),
        "fusion": (8.6, 2.3, 2.1, 0.8, "RQ5 多源融合", True),
        "trust": (11.4, 2.3, 2.3, 0.8, "RQ6 可信性评价", True),
    }, [("fact", "align"), ("align", "graph"), ("align", "case"), ("norm", "clause"),
        ("graph", "fusion"), ("case", "fusion"), ("clause", "fusion"), ("fusion", "trust")], (-0.1, 12.75, 0.2, 4.25))
    draw("02_stage_roadmap", {
        "a": (1.45, 3.5, 2.75, 0.9, "P0–P3\n审计、治理与本体", False),
        "b": (4.7, 3.5, 2.75, 0.9, "P4–P6\n规范、图谱与案例", False),
        "c": (7.95, 3.5, 2.75, 0.9, "P7–P9\n服务、初评与回归", False),
        "d": (11.2, 3.5, 2.75, 0.9, "P10\n评价协议及冻结", True),
        "e": (11.2, 1.4, 2.75, 0.9, "P11–P14\n各模块专项对照", True),
        "f": (7.95, 1.4, 2.75, 0.9, "P15\n融合与消融", True),
        "g": (4.7, 1.4, 2.75, 0.9, "P16\n继承题与受控扰动", True),
        "h": (1.45, 1.4, 2.75, 0.9, "P17\n论文组织与交接", True),
    }, list(zip("abcdefg", "bcdefgh")), (-0.1, 12.75, 0.4, 4.4))
    draw("03_data_evidence_flow", {
        "source": (1.22, 3.2, 2.28, 0.9, "只读源表与规范\n原文定位和哈希", False),
        "facts": (4.0, 3.78, 2.4, 1.25, "DuckDB 工程事实\n及其图谱和案例投影", True),
        "norms": (4.0, 2.00, 2.4, 0.76, "条款及文本索引", True),
        "request": (6.95, 4.95, 2.45, 0.65, "问题、粒度与截止日", False),
        "retrieval": (6.95, 3.2, 2.45, 0.9, "检索与规则校核\n范围和时间过滤", True),
        "evidence": (10.5, 3.2, 2.8, 0.9, "证据、缺项与冲突\n来源可回查", True),
        "review": (6.95, 0.6, 2.45, 0.65, "离线参考与扰动标签", False),
        "eval": (10.5, 0.6, 2.8, 0.76, "离线评估与逐题审计", False),
    }, [("source", "facts"), ("source", "norms"), ("request", "retrieval"), ("facts", "retrieval"),
        ("norms", "retrieval"), ("retrieval", "evidence"), ("evidence", "eval"), ("review", "eval", "dash")],
        (-0.1, 12.1, 0.05, 5.45))


if __name__ == "__main__":
    main()
