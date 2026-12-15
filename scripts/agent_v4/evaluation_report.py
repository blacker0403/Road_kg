"""Publish from the saved evaluation, without opening any agent, model or ledger."""
from collections import Counter
import csv
from itertools import chain
import json
import os
from tempfile import TemporaryDirectory

import numpy as np

from pavement_knowledge.agent_v4 import CONFIG
from pavement_knowledge.core.staging import independent_root

from .evaluation_inputs import RESULTS, read_lines, save, suite
from .evaluation_metrics import collect

NAMES = ("fig1_baseline_comparison", "fig2_generalizability_and_degradation",
         "fig3_dynamic_optimization_audit", "fig4_ablation_and_modes")
INK, MUTED, TEAL, GOLD, RED, GRID = "#173549", "#526b7b", "#007568", "#ac6117", "#a44035", "#dce6e9"


def figures(out, s, pairs, gen, audit, ablation, modes):
    with TemporaryDirectory() as cache:
        os.environ.setdefault("MPLCONFIGDIR", cache)
        import matplotlib as mpl
        mpl.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
        font_manager.findfont("PingFang SC", fallback_to_default=False)
        if os.environ["MPLCONFIGDIR"] == cache:
            del os.environ["MPLCONFIGDIR"]
    mpl.rcParams.update({"font.family": "PingFang SC", "font.size": 10, "axes.unicode_minus": False,
                         "text.color": INK, "axes.labelcolor": INK, "axes.titlecolor": INK,
                         "xtick.color": MUTED, "ytick.color": INK, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.spines.left": False, "axes.edgecolor": GRID,
                         "svg.fonttype": "path", "svg.hashsalt": "agent-v4-f8"})
    folder = out/"figures"
    folder.mkdir(exist_ok=True)

    def canvas(title, subtitle, height=4.8):
        fig = plt.figure(figsize=(11.5, height), facecolor="white")
        fig.text(.044, .935, title, weight="semibold", fontsize=16, va="center")
        fig.text(.045, .862, subtitle, color=MUTED, fontsize=9.6, va="center")
        return fig

    def finish(fig, num, note):
        fig.text(.045, .037, note, color=MUTED, fontsize=9)
        for ext in ("svg", "png"):
            fig.savefig(folder/(NAMES[num-1]+"."+ext), dpi=300, metadata={"Date": None} if ext == "svg" else {})
        plt.close(fig)

    def panel(ax, title, axis="x"):
        ax.set_title(title, loc="left", pad=11, fontsize=11.5, weight="semibold")
        ax.tick_params(length=0, pad=6, labelsize=9.5)
        ax.set_axisbelow(True)
        ax.grid(axis=axis, lw=.7, color=GRID)

    fig = canvas("相同题目上的任务完成率", "每行将一个基线与完整编排 B3 配对。圆点为点估计，横线为整题重采样的 95% 区间。")
    ax, delta = fig.add_axes([.155, .17, .378, .56]), fig.add_axes([.635, .17, .305, .56])
    panel(ax, "A    各组完成率（%）")
    panel(delta, "B    B3 减去同题基线（百分点）")
    labels = []
    ticks = list(reversed(range(len(pairs))))
    for y, base in zip(ticks, pairs, strict=True):
        pair = pairs[base]["task_completion_rate"]
        labels.append(f"{base}  对  B3\n{pair['n']} 题")
        for key, dy, color in (("left", .14, GOLD), ("right", -.14, TEAL), ("delta", 0, INK)):
            axis = delta if key == "delta" else ax
            x = 100*pair[key]
            lo, hi = 100*np.array(pair[key+"_ci95"])
            axis.plot([lo, hi], [y+dy]*2, color=color, lw=2.2, solid_capstyle="round")
            axis.scatter(x, y+dy, color=color, s=47, edgecolors="white", linewidth=.75, zorder=3)
            axis.text(hi+2, y+dy, f"{x:+.1f}" if key == "delta" else f"{x:.1f}", va="center", color=color, fontsize=9.3)
    ax.set(yticks=ticks, yticklabels=labels, ylim=(-.5, len(pairs)-.5), xlim=(0, 119), xticks=range(0, 101, 20))
    delta.set(yticks=[], ylim=ax.get_ylim(), xlim=(-5, 90), xticks=range(0, 81, 20))
    delta.axvline(0, color=MUTED, lw=.9)
    fig.text(.415, .758, "●  同题基线", color=GOLD, fontsize=9)
    fig.text(.502, .758, "●  B3", color=TEAL, fontsize=9)
    note = "B0、B1 只比较原生工具支持的证据任务。" if "B0" in pairs else ""
    finish(fig, 1, note + "B2、B3 包括全部多轮场景，每段会话全部轮次通过才计为完成。")

    tests = gen["experiments"]
    ladder = tests[7]["ladder"]
    fig = canvas("迁移能力与数据缺失的影响", "左侧为九项可复核的功能实验。右侧在同一组合成单元上逐步移除结构检测、历史面板和辅助指标。", 5.35)
    ax = fig.add_axes([.045, .135, .36, .635])
    ax.axis("off")
    ax.set_title("A    功能实验", loc="left", weight="semibold", fontsize=11.5)
    for i, t in enumerate(tests):
        y = .945-i*.109
        ax.text(.01, y, f"{i+1:02}", color=MUTED, va="center")
        ax.text(.115, y, t["name"], va="center")
        ax.text(.97, y, "通过" if t["passed"] else "未通过", ha="right", va="center", color=TEAL if t["passed"] else RED)
        ax.axhline(y-.053, color=GRID, lw=.6)
    for j, (label, key, color, limit) in enumerate([
            ("B    平均硬条件区间宽度  Pl − Bel", "mean_uncertainty", TEAL, 1.35),
            ("C    次年 PCI 共形区间均宽（分）", "mean_pci_width", GOLD, max(r["mean_pci_width"] for r in ladder)*1.35)]):
        ax = fig.add_axes([.51, .56-j*.39, .438, .196])
        panel(ax, label, "y")
        ys = [r[key] for r in ladder]
        ax.plot(range(4), ys, color=color, lw=2, marker="o", ms=6, mec="white")
        for i, v in enumerate(ys):
            ax.text(i, v+limit*.1, f"{v:.3f}" if j == 0 else f"{v:.2f}", color=color, ha="center", fontsize=9)
        ax.set(xlim=(-.28, 3.28), ylim=(0, limit), xticks=range(4), xticklabels=["完整", "缺弯沉", "无历史", "仅 PCI"])
    finish(fig, 2, "每档 16 个合成单元。无历史时切换至冻结迁移模型，仅 PCI 时不生成 PQI。实验尚未使用真实外省机构数据。")

    edits = audit["cases"][2]["edits"][:3]
    low = audit["infeasible"]
    fig = canvas("连续施工约束下的预算与支出", "全网同一口径，路面费含进场费，专项与补测另计。末行刻意压低预算，检验不可行诊断。")
    ax = fig.add_axes([.177, .18, .39, .54])
    panel(ax, "A    预算上限与方案支出（万元）")
    ax.set(xlim=(0, 570), ylim=(-.55, 3.55), yticks=[3, 2, 1, 0],
           yticklabels=["500 万  ·  重放", "473 万  ·  实时", "350 万  ·  禁 HIR", "1 万  ·  不可行"])
    for i, d in enumerate(edits):
        spend, budget = d["spend_yuan"]/1e4, d["budget_yuan"]/1e4
        ax.barh(3-i, budget, height=.48, color=GRID)
        ax.barh(3-i, spend, height=.29, color=TEAL)
        ax.text(spend+8, 3-i, f"{spend:.3f}".rstrip("0").rstrip("."), va="center", color=INK, fontsize=9)
    ax.scatter(1, 0, marker="x", color=RED, clip_on=False)
    ax.text(19, 0, f"最小可行预算 {low['minimum_feasible_budget_yuan']:,.0f} 元", va="center", color=RED)
    grid = fig.add_axes([.622, .18, .337, .54])
    grid.set(xlim=(0, 1), ylim=ax.get_ylim())
    grid.axis("off")
    grid.set_title("B    施工清单与复算", loc="left", fontsize=11.5, pad=11, weight="semibold")
    xloc = [.08, .32, .55, .85]
    for x, k, title in zip(xloc, ("n_candidates", "n_transitions", "n_sections", "recomputed_spend_error"),
                           ("需求", "过渡", "施工段", "误差（元）"), strict=True):
        grid.text(x, 3.46, title, ha="center", color=MUTED, fontsize=9)
        for i, row in enumerate(edits):
            grid.text(x, 3-i, str(row[k]), ha="center", va="center", fontsize=11)
        grid.text(x, 0, "—", ha="center", va="center", color=MUTED)
    for y in (.5, 1.5, 2.5):
        grid.axhline(y, color=GRID, lw=.7)
    finish(fig, 3, "灰条表示预算上限，绿色表示实际试算支出。不可行行没有入选清单，复算误差不适用。HIR 指就地热再生。")

    fig = canvas("编排、核验与执行模式", "左图比较同一题集的两种编排，末组单独比较核验关闭与开启时对错误草稿的拦截率。", 5.05)
    ax = fig.add_axes([.142, .195, .384, .545])
    panel(ax, "A    消融结果（%）")
    for i, key in enumerate(("task_completion_rate", "cross_layer_success_rate", "multi_turn_retention_rate",
                             "adversarial_rejection_rate")):
        for j, row in enumerate(r for r in ablation if r["metric"] == key):
            pos, color, value = 3-i+.15-j*.3, TEAL if j else GOLD, float(row["value"])*100
            ax.barh(pos, value, color=color, height=.225)
            ax.text(value+2, pos, f"{value:.1f}", va="center", color=color, fontsize=9)
    ax.set(yticks=[3, 2, 1, 0], yticklabels=["整题完成", "跨层成功", "多轮保持", "错误拦截"], xlim=(0, 120), xticks=range(0, 101, 20))
    fig.text(.315, .766, "■  B2 / 关闭", color=GOLD, fontsize=9)
    fig.text(.42, .766, "■  B3 / 开启", color=TEAL, fontsize=9)
    ax = fig.add_axes([.665, .483, .28, .257])
    panel(ax, "B    B3 回执数量")
    types = ("archived_query", "live_inference", "live_optimization", "counterfactual")
    counts = [modes[k] for k in types]
    ax.barh([3, 2, 1, 0], counts, color=INK, height=.49)
    ax.set(yticks=[3, 2, 1, 0], yticklabels=["归档查询", "本地推理", "本地优化", "反事实模式"],
           xlim=(0, max(counts)*1.18), xticks=[])
    for i, n in enumerate(counts):
        ax.text(n+1, 3-i, str(n), va="center", fontsize=9)
    live = s["live"]
    fig.text(.60, .347, "C    离线与 DeepSeek 同题比较", fontsize=11.5, weight="semibold")
    if live["status"] == "not_run":
        detail = "尚未进行真实调用，暂无配对估计。\n本地推理和优化均不占用模型额度。"
    elif live["complete_tasks"]:
        detail = (f"完整任务 {live['complete_tasks']} 道，含本地回退的端到端完成率\n"
                  f"离线 {live['matched_offline']['task_completion_rate']:.1%}     DeepSeek {live['metrics']['task_completion_rate']:.1%}")
    else:
        detail = "批次尚无完整任务，暂不计算配对差异。"
    fig.text(.60, .175, detail, color=MUTED, linespacing=1.65, fontsize=10)
    finish(fig, 4, "回执按 execution_mode 计数。反事实标志可与本地推理或优化同时出现。错误草稿来自独立扰动试验。")


DEFINITIONS = {
    "task_completion_rate": "符合全部工具、参数、证据、状态、词组及核验条件的整题比例，多轮要求每轮通过",
    "tool_selection_accuracy": "调用工具集合与指定集合完全相同，且不含禁用工具的轮次比例",
    "parameter_extraction_accuracy": "指定参数的轮次中，所有指定值与实际回执一致的比例，单元素范围等价，数值容差 10⁻⁶",
    "cross_layer_success_rate": "预期跨至少两个 A 层的轮次中，完整通过的比例",
    "numeric_consistency_rate": "有数值检查或声明的轮次中，指定数值条件、声明路径、核验与适用的费用复算均通过的比例",
    "norm_citation_accuracy": "要求引用的轮次中，锚点逐字匹配且回答引用已审核标准及对应条号的比例",
    "fact_provenance_rate": "要求工程事实的轮次中，具有来源行和回执引用的比例。旧版按原生定位或快照凭据核对",
    "multi_turn_retention_rate": "同会话追问中，保留此前完整消息且本轮通过的比例，跨项目新会话首轮除外",
    "constraint_edit_accuracy": "指定编辑的追问中，参数、工具、状态和预期结果均成立的比例",
    "portfolio_feasibility_rate": "要求交付组合的轮次中，有非空认证解、无非豁免短段且清单账实相符的比例",
    "budget_recompute_max_error_yuan": "已交付方案中，台账变动费加进场费与回执支出的最大绝对差（元）",
    "budget_recompute_mean_error_yuan": "相同口径下的平均绝对差（元），先逐方案取整到分",
    "unsupported_claim_rate": "触发数值、版本、引用或项目绑定不一致的轮次比例，含退回本地前被检出的模型草稿",
    "false_block_rate": "剔除预期纠错及不可行诊断后，最终核验阻断的比例，作为误拦代理量",
    "mean_latency_ms": "每轮工具或编排耗时均值（毫秒），不含工作区初始化，旧版只计原生读取及投影",
    "mean_tool_calls": "每轮请求工具次数均值，包含命中复用的工具请求",
    "mean_llm_calls": "每轮已登记模型请求数均值，失败请求计入",
    "total_tokens": "有用量回执的模型 token 总数，未返回用量的行另计",
}


def display(s, name):
    value = s[name]
    if value is None:
        return "—"
    n = s["denominators"][name]
    if name.endswith(("_rate", "_accuracy")):
        return f"{round(n*value)}/{n}（{value:.1%}）"
    return f"{value:,.2f}" if name != "total_tokens" else f"{value:,.0f}"


def delta_text(pair):
    lo, hi = pair["delta_ci95"]
    return f"{pair['delta']*100:+.1f} [{lo*100:+.1f}, {hi*100:+.1f}]"


def live_section(out, live):
    if live["status"] == "not_run":
        return ("**尚未运行真实 DeepSeek。** 离线试验没有外部请求。模拟传输仅用于检验配额与报表流程，"
                "没有可报告的在线效果、令牌消耗或配对差异。")
    text = (f"本批累计记录 {live['attempted_turns']} 轮，已归集 {live['tracked_calls']} 次请求。"
            f"账本总行数 {live['ledger_rows']}，其中其他或未归集记录 {live['other_ledger_rows']} 行。"
            f"模型成稿 {live['live_syntheses']} 轮，发起请求后本地回退 {live['fallback_turns']} 轮，"
            f"纯本地处理 {live['local_turns']} 轮。已知用量 {live['total_tokens']:,} tokens，"
            f"另有 {live['tokens_missing_rows']} 行未返回用量。请求状态为 `{live['outcomes']}`。\n\n"
            "下表按相同完整题比较端到端交付，包括可识别的本地回退。中断重跑保留全部费用，仅取最后一段完整会话计分。"
            "真实成稿比例和系统完成率应分开解释。")
    if live["complete_tasks"]:
        pair = json.loads((out/"evaluation/live_paired_bootstrap.json").read_text())["task_completion_rate"]
        text += (f"同题完成率差为 {delta_text(pair)} 个百分点，方括号内为 95% 区间。\n\n"
                 "|指标|同题离线|DeepSeek 模式|\n|---|---:|---:|\n" +
                 "\n".join(f"|{k}|{display(live['matched_offline'], k)}|{display(live['metrics'], k)}|" for k in DEFINITIONS))
    return text+"\n\n[逐轮响应与调用行](evaluation/live_deepseek_results.jsonl) · [配对估计](evaluation/live_paired_bootstrap.json)"


def check_staging(out, release=RESULTS):
    """Report copies may contain results, but must not write through to the release."""
    out = independent_root(out)
    if out.is_relative_to(release.resolve()):
        raise FileExistsError("The Agent V4 release is sealed. Use --out <staging_dir> with an independent copy.")
    for name in ("manifest.json", "agent_v4_report.md", "figures", "evaluation", "optimization_audit", "ablation"):
        target = out/name
        for path in chain([target], target.rglob("*")):
            if path.is_symlink() or (path.is_file() and path.stat().st_nlink > 1):
                raise FileExistsError(f"Use an independent --out copy without linked outputs: {path}")


def rebuild(out):
    check_staging(out)
    ev = out/"evaluation"
    limits = CONFIG["llm_usage"]
    s = json.loads((ev/"summary_metrics.json").read_text())
    pairs = json.loads((ev/"paired_bootstrap.json").read_text())["comparisons"]
    gen = json.loads((ev/"generalizability_9_experiments.json").read_text())
    audit = json.loads((out/"optimization_audit/acceptance_7_cases.json").read_text())
    with (out/"ablation/orchestration_ablation.csv").open(encoding="utf-8-sig") as f:
        ablation = list(csv.DictReader(f))
    rows = [r for r in read_lines(ev/"offline_results.jsonl") if r["baseline"] == "B3"]
    modes = Counter(mode for r in rows for mode in r["modes"])
    figures(out, s, pairs, gen, audit, ablation, modes)
    tasks = suite()
    singles = [r for r in rows if r["turn_count"] == 1]
    grouped = collect(rows)
    multi = [rs for rs in grouped.values() if len(rs) > 1]
    complete = lambda rs: sum(all(r["completed"] for r in x) for x in rs)
    success = lambda rs: sum(r["completed"] for r in rs)
    arms, live = s["baselines"], s["live"]
    effect = pairs["B2"]["task_completion_rate"]
    _, case2, case3, trace, missing, accounting, external = audit["cases"]
    changes = case3["edits"]
    years = s["historical_case_support"]["by_year"]
    failed = [f"|{r['task_id']} · {r['turn']}|{r['category']}|{', '.join(r['failed'])}|" for r in rows if not r["completed"]]
    def image(i):
        name = "figures/"+NAMES[i-1]
        return f"![图 {i}]({name}.png)\n\n[图 {i} 矢量版]({name}.svg)"
    regression = [r for r in singles if r["provenance"] == "regression_from_v3"]
    held = [r for r in singles if r["provenance"] == "frozen_holdout_v4"]
    writing = [
        "# Agent V4 道路养护辅助决策评测",
        f"完整编排 B3 通过 **{complete(grouped.values())}/{len(grouped)}** 道整题，其中单轮 {success(singles)}/{len(singles)}，"
        f"多轮 {complete(multi)}/{len(multi)}。与单步 B2 相比，完成率差为 **{delta_text(effect)} 个百分点**"
        f"（配对 95% 区间）。七项验收通过 {audit['passed']}/7，泛化实验通过 {gen['passed']}/9。",
        "结果衡量指定问题能否获得满足条件的结构化证据与交付。自然语言未逐项复述的数字可以在工具回执中核验。"
        "开放文本只检查主题、形式、证据及状态边界，仍需独立道路工程师判断专业质量。",
        "## 1　架构与工具接入",
        "LangGraph 依次装载会话、规划、调用工具、核验并保存。独立工具可并行，依赖任务根据上一轮返回的单元继续查询。"
        "预算、工法与路线分别决定哪些中间计算失效。项目与版本绑定、只读访问和金额复算由本地接口执行。",
        "|层|已有能力与本次验证|\n|---|---|\n"
        "|A1|从登记快照扩展到六类工程事实、原表定位、本地语料及两跳证据。空项目不装载工程库。|\n"
        "|A2|接入 Phase A 的规范效力、硬条件信念区间及组合 VoI，区分 L1 初筛与 L2 核验。|\n"
        "|A3|接入 Phase B 年度共形预测和五年 IPCW 包络。外地路网可使用冻结迁移模型，单指标输入关闭 PQI。|\n"
        "|A4|接入 Phase C 的 SMAA-2、八年 LCCA 和安全优先连片 MILP，按实际参数重算非网格预算。|\n"
        "|A5|绑定方案版本，核查施工段、台账和方案差异，导出年度建议。|",
        "[架构](architecture.md) · [接入前差距](integration_gap_audit.md) · [11 个工具](tool_capability_matrix.csv)",
        "## 2　题集、比较范围与方法",
        f"冻结 [84 道单轮题](../../../configs/agent_v4/eval_tasks_v4.jsonl) 覆盖 16 类，"
        f"[20 个多轮场景](../../../configs/agent_v4/eval_scenarios_v4.jsonl) 共 {len(rows)-len(singles)} 轮。"
        f"单轮中 V3 能力回归题通过 {success(regression)}/{len(regression)}，V4 内部留出题通过 {success(held)}/{len(held)}。"
        "回归题沿用 V3 研究问题或工具切片，措辞可有变化。留出仅指本轮内部另拟和冻结，未做独立出题或外部封存。",
        "运行时只接收用户话语、项目和会话。题库中的 `__empty__` 映射到原生 `empty`。每题独立工作区，"
        "切换项目时新建绑定会话。工程项目按模板确认字段映射。预期工具、禁用工具、证据类型、数值和约束均由事后评分器读取。"
        "正式运行前回查同车道来源，订正 T004 录入值为 94.40（SREC_087165）。",
        ("B0 调用 V2.2 的 `Workspace.run(detail/methods)`，B1 调用 `ToolRegistryV3.execute` 的底册、证据筛查、"
        "年度预测和稳健排序。适配层只投影明确单元、工具请求及 K 值，未给旧版构造对话策略。"
        "底册分值与来源、工法至少两种备选及待核项、有效预测区间和实际候选池内前 K 名按工具原生字段核验。"
        "版本间不要求模型数值相同。旧版不可比项记录原因，不进入分母。"
         if "B0" in arms else "本轮只比较 B2 与 B3，未运行归档基线。"),
        "B2 复用 V4 规划器和核验器，每轮独立、至多一个工具、无追问记忆。B3 使用完整的多轮编排。"
        "按题号配对，只保留同一指标双方均可评价的观察。整题有放回抽样 1,000 次，随机种子 42，同一会话的轮次一起抽取，"
        "取第 2.5 和 97.5 百分位。小样本、零宽区间及共享数据源限制外推。",
        "|比较|可比题数|基线完成率|B3 同题完成率|差值及 95% 区间（百分点）|\n|---|---:|---:|---:|---:|\n" +
        "\n".join(f"|{b} 与 B3|{p['n']}|{p['left']:.1%}|{p['right']:.1%}|{delta_text(p)}|"
                  for b, values in pairs.items() for p in [values["task_completion_rate"]]),
        image(1), "## 3　离线指标与失败去向",
        "破折号表示无可评价观察。时间受机器负载、首次载入和缓存影响。旧版原生读取与 V4 整轮延迟不能直接用于推断加速比。",
        "|指标|" + "|".join(arms) + "|程序口径|\n|---|" + "---:|" * len(arms) + "---|\n" +
        "\n".join(f"|`{key}`|" + "|".join(display(arm, key) for arm in arms.values())+f"|{label}|" for key, label in DEFINITIONS.items()),
        f"离线共 {len(rows)} 轮，通过 {success(rows)} 轮。下表给出 B3 未完成的轮次。",
        "|题号与轮次|类别|未满足条件|\n|---|---|---|\n"+"\n".join(failed),
        f"历史案例受资料范围限制。可供正式检索的 {sum(years.values())} 条工程区间案例仅覆盖 "
        + "、".join(f"{y} 年（{years[y]} 条）" for y in sorted(years)) +
        "。其中没有 T014 指定的 2021 年案例，也没有 T021 所需的稀浆封层案例。两题按原条件保留未完成，"
        "不能据此归因于检索算法。历史卡片按来源与指定年份核验，逐轮记录的 `case_hits` 保留工法和原表记录 ID。"
        "T012 取回就地热再生，T013 取回超级微表的历史类比。两题均在工具回执中取得案例，"
        "自然语言回复没有列出具体案例。类比结果不能证明普通微表处适用。",
        "T018 和 T020 缺少要求的关联证据。现有离线规划器对高、低增长情景及逐年轨迹支持不足，"
        "不能用默认中增长终点代替用户指定的全路径。错误 PCI 阈值和铣刨问答未覆盖必要概念。"
        "M04 的 NC-1 限定本地工法后未生成非空方案，按预设交付目标计失败，保留工具返回的放宽建议。",
        "[逐轮记录与不支持原因](evaluation/offline_results.jsonl) · [基线表](evaluation/baseline_comparison.csv) · "
        "[汇总与分母](evaluation/summary_metrics.json) · [全部配对区间](evaluation/paired_bootstrap.json)",
        "## 4　七项验收与动态优化",
        "|编号|验收目标|结果|\n|---:|---|---|\n" + "\n".join(
            f"|{c['id']}|{c['name']}|{'通过' if c['passed'] else '未通过'}|" for c in audit["cases"]),
        "|改动|需求|过渡|施工段|支出（元）|复算差（元）|复用阶段|\n|---|---:|---:|---:|---:|---:|---|\n"+
        "\n".join(f"|{r['message']}|{r['n_candidates']}|{r['n_transitions']}|{r['n_sections']}|{r['spend_yuan']:,.2f}|"
                  f"{r['recomputed_spend_error']:.2f}|{', '.join(r['reused']) or '无'}|" for r in changes),
        f"500 万重放的单元和施工段与 Phase C 归档一致。473 万使用本地求解器，MIP 间隙 {case2['mip_gap']:.1f}。"
        f"禁用就地热再生后，350 万上限未用满。另以 1 万元尝试，当前约束下最小非空窗口需 "
        f"{audit['infeasible']['minimum_feasible_budget_yuan']:,.0f} 元，未发布空白施工方案。",
        f"在 `{trace['segment_id']}`，从检测来源定位到初筛、次年模型预测、全网期望名次 "
        f"{trace['layers']['smaa']['expected_rank']:.2f} 和施工段 {trace['layers']['portfolio']['section_id']}。"
        f"就地热再生 L1 的 [Bel, Pl] 为 [{missing['interval'][0]:.3f}, {missing['interval'][1]:.3f}]。"
        f"弯沉与取芯仍待核验，单元补测组合情景费用 {missing['spent_yuan']:,.0f} 元。",
        f"473 万方案在求解当轮导出。按回复中的六个具名字段、工具回执、工作台方案和台账接口、[六份 CSV](optimization_audit/ledgers/) "
        f"完成 {accounting['numeric_comparisons']:,} 次数值比对，差异 {accounting['numeric_mismatches']} 处。"
        "原生前五张为 CSV，第六张为 XLSX，取首张汇总表转为 CSV。数值比对覆盖这些表的 API 数值单元格，未把其他工作表计入。",
        "[500 万重放](optimization_audit/case1_500w_replay.json) · [473 万本地求解](optimization_audit/case2_473w_live.json) · "
        "[七项验收明细](optimization_audit/acceptance_7_cases.json)", image(3),
        "## 5　九项泛化实验",
        "|实验|结果|核查范围|\n|---|---|---|\n"+"\n".join(
            f"|{t['id']}. {t['name']}|{'通过' if t['passed'] else '未通过'}|{detail}|" for t, detail in zip(gen["experiments"], (
                "工程库断开，空项目不读工程表", "临时根目录启动服务，默认资料路径不可用", "两种文件格式经人工指定的合成字段映射确认后试排",
                "工程事实、预测、补测预算与路面预算", "首轮排序返回的首位单元成为下一轮事实查询参数", "五次独立请求各调用一个指定层的工具",
                "开放讨论、预测、再讨论、优化、导出", "相同单元逐步遮蔽，观测区间宽度及 PQI 可用性", "同名 G80 路线和单元并发查询，拒绝跨项目绑定"), strict=True)),
        "合成地区工法借用已审核母工法的规则，使用独立项目名称和价格。"+ " ".join(
            f"{d['name']}覆盖 {len(d['routes'])} 条路线、{d['units']} 个单元，单价 {d['price']:.2f} 元/平方米。"
            for d in external["imports"]) + " " + gen["research_gap"],
        f"硬条件宽度按四档共有的 {gen['experiments'][7]['shared_unit_method_pairs']} 个单元与工法配对求均值。"
        "缺弯沉时部分工法变得更不确定，无历史时使用迁移模型，仅 PCI 时联合评分停止。"
        "两种模型的校准样本和输入不同，不能据此建立缺测与误差的因果关系。[九项记录与四档数值](evaluation/generalizability_9_experiments.json)",
        image(2), "## 6　消融与失效保护",
        "对同一真实回执分别扰动支出、余额、旧方案回执和旧版本标识。关闭核验时直接透传，开启后按错误类别记录。"
        "缓存关闭组对完全相同的四组约束逐次全量重算，开启组按依赖失效。比较逐段清单与实际求解调用，耗时只作描述。",
        "|组件|设置|样本数|指标|值|均时（毫秒）|复用阶段次数|求解调用|\n|---|---|---:|---|---:|---:|---:|---:|\n"+
        "\n".join(f"|{r['component']}|{r['mode']}|{r['n']}|{r['metric']}|{float(r['value']):.3f}|"
                  f"{round(float(r['mean_latency_ms']), 1) if r['mean_latency_ms'] else '—'}|{r['reused_stages'] or '—'}|{r['solver_calls'] or '—'}|"
                  for r in ablation),
        "[消融表](ablation/orchestration_ablation.csv) · [数值与过期方案扰动](ablation/verifier_probes.json)",
        image(4), "## 7　离线与 Live DeepSeek",
        live_section(out, live),
        f"预先分层选择 {s['live_stratified']['single']} 道单轮题和 {s['live_stratified']['multi']} 个场景。联调额度按 SQLite 已预留行累计，"
        f"上限 {limits['evaluation_max_calls']} 次，包含失败请求。首个单次冒烟请求使用空项目问答，优先调用成稿。完整批次和显式重建均从保存记录更新图文。",
        "## 8　复现与解释边界",
        "在仓库根目录使用独立 Agent 环境，设 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42`。"
        "[评测入口](../../../scripts/agent_v4/run_agent_v4_evaluation.py) 拒绝用离线评测覆盖已发布的 Live 结果。"
        "新离线批次使用 `--offline-full --out <新目录>`，复跑 B0、B1 时另加 `--with-legacy-baselines`。"
        "使用 `--rebuild-report --out <独立副本目录>` 从已有结果重建图文和清单，"
        "所列成绩仍属于原评测批次。真实联调需另行授权并显式选择 `--live-llm --live-limit N`。"
        "F8 沿用 `llm_usage_v4.sqlite3`，工作台和 CLI 共用 `interactive_llm_usage_v4.sqlite3`。"
        f"V4 总额度 {limits['max_calls']} 次，交互上限 {limits['max_calls']-limits['evaluation_max_calls']} 次，两库分别计数。",
        "题集与测试由内部开发流程构造。pytest 通过说明软件断言成立，AI 交叉复核也不能替代独立工程师盲审。"
        "规范应用仍需复核项目条件，历史记录仅作类比，情景单价不代表结算价，模型风险和规划收益没有因果含义。"
        "本文不构成行政批复、工程签发或现场派工。"
    ]
    paths = [out/"agent_v4_report.md"] + [f for name in ("evaluation", "figures", "ablation", "optimization_audit")
                                         for f in (out/name).rglob("*") if f.is_file() and not f.name.startswith(".")]
    review = out/"cross_review/round3_final_review.md"
    if review.is_file():
        paths.append(review)
        writing.append("[第三轮交叉审查与整改验证](cross_review/round3_final_review.md)记录了 11 项修复。"
                       "本报告保留整改前的评测数据，未用修复后的回归测试重新计分。")
    (out/"agent_v4_report.md").write_text("\n\n".join(writing)+"\n")
    save(out/"manifest.json", dict(artifacts=sorted(str(p.relative_to(out)) for p in paths),
         benchmark=dict(single=len(singles), multi=len(multi), turns=len(rows), passed=complete(grouped.values())),
         baselines={k: dict(comparable_n=v["comparable_n"], task_completion_rate=v["task_completion_rate"])
                    for k, v in arms.items()}, acceptance_passed=audit["passed"], generalizability_passed=gen["passed"],
         offline_llm_calls=sum(r["llm_calls"] for r in rows), live_status=live["status"], live_calls=live.get("tracked_calls", 0)))
