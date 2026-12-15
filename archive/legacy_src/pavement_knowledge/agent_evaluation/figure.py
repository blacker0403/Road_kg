"""Static figure for the local Markdown report."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from . import OUT


def draw(stats):
    with TemporaryDirectory() as cache:
        os.environ.setdefault("MPLCONFIGDIR", cache)
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import font_manager
        import matplotlib.pyplot as plt

        font = Path("/System/Library/Fonts/Hiragino Sans GB.ttc")
        if font.is_file():
            font_manager.fontManager.addfont(str(font))
        plt.rcParams.update({"font.sans-serif": ["Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", "DejaVu Sans"],
                             "axes.unicode_minus": False, "font.size": 11})
        fig = plt.figure(figsize=(13, 6.1), facecolor="white")
        dark, muted, rule = "#152B40", "#516579", "#DCE4EA"
        blue, teal = "#4C669B", "#00746A"
        fig.text(.045, .919, "自适应选证提高了正确转办率，但可交付题完成率下降", size=20, weight="bold", color=dark)
        fig.text(.045, .855, "24 道开发题，每题重复 2 次。每次最多查两组证据，只有证据、先序、主张和去向全部正确才计通过。", size=11, color=muted)
        fig.text(.045, .745, "同一模型，两种取证顺序", size=14, weight="bold", color=dark)
        fig.text(.523, .745, "自适应模型与各对照的通过率差值", size=14, weight="bold", color=dark)
        a = fig.add_axes([.143, .24, .285, .402])
        b = fig.add_axes([.641, .24, .225, .402])
        for ax in (a, b):
            for spine in ax.spines.values():
                spine.set_visible(False)
            ax.tick_params(axis="both", length=0, pad=8, labelcolor=muted, labelsize=10)
            ax.set_axisbelow(True)
            ax.grid(axis="x", color=rule, lw=.75)
        for pos, (arm, title, color) in enumerate((("B2", "固定顺序 B2", blue), ("B3", "自适应 B3", teal))):
            row = stats["arms"][arm]
            for y, (key, total) in enumerate((("passed", "n"), ("referral_ok", "pause"), ("ready_ok", "ready"))):
                v, n = row[key], row[total]
                yy = y+.165-pos*.33
                a.barh(yy, v/n, height=.26, color=color)
                a.text(v/n+.023, yy, f"{v}/{n}", color=dark, va="center", size=10)
            fig.text(.045+pos*.17, .684, "■  " + title, size=11, color=color)
        a.set(xlim=(0, 1), ylim=(-.52, 2.52), yticks=[0, 1, 2], yticklabels=["全部通过", "正确转办", "有限交付"],
              xticks=[0,.25,.5,.75,1], xticklabels=["0%","25%","50%","75%","100%"])
        comparators = [("B2", "固定顺序模型"), ("B1", "固定清单规则"), ("B1R", "专用分支规则"),
                       ("no_skill", "去专业提示"), ("no_priority", "去优先装载 *")]
        fig.text(.523, .684, "点为差值，线为按来源分组重采样的 95% 区间", color=muted, size=10)
        b.axvline(0, color="#8698A7", lw=1, ls="--")
        for i, (arm, _) in enumerate(comparators):
            entry = stats["comparisons"][arm]
            v, (lo, hi) = entry["delta_pp"], entry["ci95_pp"]
            color = teal if i == 0 else dark
            b.plot([lo, hi], [i,i], color=color, lw=1.8)
            b.scatter([v], [i], s=52, zorder=3, color=color, edgecolor="white", lw=.8)
            b.text(1.04, i, f"{v:+.1f}", transform=b.get_yaxis_transform(), va="center", color=color, size=11)
        b.set(xlim=(-80,60), ylim=(4.5,-.5), yticks=range(5), yticklabels=[label for _,label in comparators],
              xticks=[-75,-50,-25,0,25,50])
        fig.text(.889, .167, "百分点", size=10, color=muted)
        fig.add_artist(plt.Line2D([.045, .952], [.123, .123], color=rule, lw=1))
        fig.text(.045, .072, "* 优先装载只比较存在提示槽竞争的 16 题。专用规则按本题库编写，尚无独立工程师盲评。", color=muted, size=10)
        fig.text(.045, .025, "数据来自本地冻结运行记录 runs.jsonl。每题先取重复均值，再按来源聚类，重采样 10,000 次。", color=muted, size=9)
        fig.savefig(OUT / "comparison.png", dpi=155)
        plt.close(fig)
