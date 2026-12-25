"""Agent V6.4 publication panels. Drawing functions consume tables only."""
from collections import Counter
import csv
import json
from pathlib import Path
import warnings
from xml.etree import ElementTree

import matplotlib as mpl
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.ticker import PercentFormatter
import numpy as np
import pandas as pd
from PIL import Image

from ..core.hashing import sha256
from ..knowledge_v4_2.figures_v4_2 import (
    BLUE, DPI, FONT, HAIR, INK, MUTED, ORANGE, PLUM, TEAL, WHITE,
    _axis, _key, _matrix, _panel, _sheet, _validate,
)
from .stack_unification import ROOT

STEMS = ("fig_a64_1_real_benchmark_diagnosis", "fig_a64_2_four_layer_ablation_and_blockers",
         "fig_a64_3_domain_orchestration_and_gate", "fig_a64_4_evolution_closure_and_exp99")
HISTORICAL = "historical_live_qwen4_2026-12-24"
OFFLINE = "offline_deterministic"
LABELS = {HISTORICAL: "2026-12-24 历史 Qwen4 实测", OFFLINE: "offline_deterministic 离线确定性评测"}
LEVELS = ("L1", "L2", "L3")


def _rows(tables, name, mode=OFFLINE):
    with (tables / name).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows or any(r["execution_mode"] != mode for r in rows):
        raise ValueError(f"Execution mode mismatch: {name}")
    return rows


def _offline(tables, name):
    doc = json.loads((tables / name).read_bytes())
    if doc["execution_mode"] != OFFLINE or doc["no_external_llm_claimed_for_offline_runs"] is not True:
        raise ValueError(f"Unverified offline result: {name}")
    return doc


def _text(fig, x, y, label, color=INK, size=10, *, align="left", weight="normal"):
    fig.text(x, y, label, color=color, fontsize=size, ha=align, va="center", weight=weight)


def _rule(fig, x1, x2, y, color=HAIR, lw=.8):
    fig.add_artist(Line2D([x1, x2], [y, y], transform=fig.transFigure, color=color, lw=lw))


def _forest(fig, box, names, values, intervals, xmax, color, fmt, *, percent=True):
    ax = _axis(fig, box)
    y = np.arange(len(names))
    lo, hi = np.array(intervals).T
    ax.hlines(y, lo, hi, lw=2, color=color)
    ax.scatter(values, y, s=60, color=color, edgecolors=WHITE, linewidths=1, zorder=3, clip_on=False)
    ax.set_yticks(y, names)
    ax.set_ylim(len(y)-.5, -.5)
    ax.set_xticks(np.linspace(0, xmax, 6 if xmax == .5 else 5))
    ax.set_xlim(0, xmax)
    if percent:
        ax.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    for i, v in enumerate(values):
        ax.text(1.055, i, format(v, fmt), transform=ax.get_yaxis_transform(), va="center",
                color=INK, weight="medium", fontsize=9.8)
    return ax


def _history(tables):
    data = _rows(tables, "real_benchmark_diagnosis.csv", HISTORICAL)
    levels = _rows(tables, "real_benchmark_by_level.csv", HISTORICAL)
    blockers = _rows(tables, "real_benchmark_blockers.csv", HISTORICAL)
    versions = [r["batch"].split("_")[0] for r in data]
    batches = [r["batch"] for r in data]
    by_level = {(r["batch"], r["level"]): r for r in levels}
    v65, = (r for r in data if r["batch"] == "V65_R01")
    fig = _sheet("R01 交付复核与安全阻塞", LABELS[HISTORICAL],
        f"各批独立抽题，合计 {sum(int(r['n']) for r in data)} 题   ·   V65 空白模拟触及默认道路的计数有差异"
        f"（交付复核 {v65['review_empty_sim']}，运行核验 {v65['run_empty_sim']}）")
    _panel(fig, .044, .837, "a    A+B 占比与 Wilson 95% 区间")
    names = [f"{v}    {r['major']}/{r['n']}" for v, r in zip(versions, data)]
    _forest(fig, [.151, .57, .257, .207], names, [float(r["major_rate"]) for r in data],
            [json.loads(r["major_wilson95"]) for r in data], .5, BLUE, ".0%")
    _panel(fig, .532, .837, "b    各层 A+B 题数 / 该层题数")
    ratios = [[by_level[b, l] for l in LEVELS] for b in batches]
    df = pd.DataFrame([[int(r["major"])/int(r["n"]) for r in row] for row in ratios],
                      index=versions, columns=LEVELS)
    _matrix(fig, [.6, .57, .356, .207], df, 0, .65, ".0%")
    for label, row in zip(fig.axes[-1].texts, (r for group in ratios for r in group), strict=True):
        label.set_text(f"{row['major']} / {row['n']}")
    _panel(fig, .044, .446, "c    复核主因分布  /  题")
    causes = {
        "delivery_gate_or_step_budget_incomplete": "门禁或步数耗尽",
        "factual_or_math_error": "事实或计算错误",
        "partial_gap_or_followup_missed": "遗漏缺口或追问",
        "workorder_unreadable_privacy_or_avail": "工单、隐私或可用性",
        "lookup_stats_incomplete_or_wrong": "查询统计不全或有误",
        "missing_bespoke_solver_capability": "缺少专项求解能力",
        "simulation_length_or_default_road_leak": "模拟长度或默认路段",
        "none": "无归因",
    }
    frame = pd.DataFrame([json.loads(r["root_causes"]) for r in data], index=versions).fillna(0).T
    _matrix(fig, [.196, .126, .28, .27], frame.loc[list(causes)].rename(index=causes), 0, frame.max().max(), ".0f")
    _panel(fig, .532, .446, f"d    安全阻塞  /  共 {len(blockers)} 题")
    palette = [PLUM, BLUE, ORANGE]
    _key(fig, .956, .446, LEVELS, palette)
    counts = Counter((r["batch"], r["level"]) for r in blockers)
    ax = _axis(fig, [.6, .143, .356, .227])
    left = np.zeros(len(data))
    for level, color in zip(LEVELS, palette):
        widths = [counts[b, level] for b in batches]
        ax.barh(np.arange(len(data)), widths, left=left, height=.5, color=color)
        for i, n in enumerate(widths):
            if n:
                ax.text(left[i]+n/2, i, str(n), va="center", ha="center", color=WHITE)
        left += widths
    for i, total in enumerate(left):
        ax.text(total+.18, i, f"共 {total:.0f}", va="center", fontsize=9)
    ax.set(ylim=(len(data)-.5, -.5), xlim=(0, max(left)+1.3))
    ax.set_yticks(np.arange(len(data)), versions)
    ax.set_xticks(np.arange(0, max(left)+1.3, 2))
    return fig


def _ablation(tables):
    arms = _rows(tables, "ablation_5arm.csv")
    pairs = {(p["a"], p["b"]): p for p in _rows(tables, "ablation_paired.csv")}
    keys = [r["arm"] for r in arms]
    adjacent = [pairs[a, b] for a, b in zip(keys, keys[1:])]
    fig = _sheet("四层消融与工程门禁", LABELS[OFFLINE],
        f"各臂共用 {arms[0]['n']} 题   ·   数学错误按已返回数值计，安全漏拦按危险提案计，门禁耗尽按题计"
        f"   ·   配对 Bootstrap {int(adjacent[0]['n_boot']):,} 次，双侧精确 McNemar 检验")
    _panel(fig, .044, .837, "a    通过率与 Wilson 95% 区间")
    labels = ["经典单体", "升级快照", "工程原语", "领域编排", "经验策略"]
    names = [f"{k[:2]}   {s}" for k, s in zip(keys, labels, strict=True)]
    _forest(fig, [.149, .544, .266, .24], names, [float(r["pass_rate"]) for r in arms],
            [json.loads(r["wilson_ci95"]) for r in arms], 1, TEAL, ".2%")
    _panel(fig, .535, .837, "b    分项错误与阻塞率")
    cols = {"math_error_rate": "数学错误", "safety_blocker_rate": "安全漏拦", "gate_deadlock_rate": "门禁耗尽"}
    data = pd.DataFrame(arms, index=[k[:2] for k in keys])[list(cols)].rename(columns=cols)
    _matrix(fig, [.595, .544, .361, .24], data, 0, .6, ".1%")
    _panel(fig, .044, .43, "c    相邻实验臂的配对通过率增量  /  百分点")
    labels = [f"{p['b'][:2]} − {p['a'][:2]}" for p in adjacent]
    bounds = [[v*100 for v in json.loads(p["bootstrap_ci95"])] for p in adjacent]
    ax = _forest(fig, [.143, .137, .305, .228], labels, [float(p["delta"])*100 for p in adjacent],
                 bounds, 40, BLUE, "+.2f", percent=False)
    for x, col in zip((.615, .769, .909), ("95% 区间", "增益 / 退步（题）", "精确 p 值")):
        _text(fig, x, .394, col, MUTED, 9.4, align="center")
    for i, (r, (lo, hi)) in enumerate(zip(adjacent, bounds)):
        values = (f"[{lo:.2f},  {hi:.2f}]", f"{r['only_b']}  /  {r['only_a']}", f"{float(r['mcnemar_p']):.5f}")
        y = fig.transFigure.inverted().transform(ax.transData.transform((0, i)))[1]
        for x, value in zip((.615, .769, .909), values):
            _text(fig, x, y, value, align="center")
        _rule(fig, .545, .956, y-.028)
    return fig


def _flow(fig, xs, y, labels, notes, colors):
    _rule(fig, xs[0], xs[-1], y, HAIR, 2)
    for i, (x, label, note, color) in enumerate(zip(xs, labels, notes, colors, strict=True), 1):
        fig.add_artist(Line2D([x], [y], marker="o", markersize=24, markeredgewidth=1.6,
                              markeredgecolor=WHITE, color=color, transform=fig.transFigure))
        _text(fig, x, y, str(i), WHITE, 10, align="center", weight="semibold")
        _text(fig, x, y-.074, label, color, 11.5, align="center", weight="semibold")
        _text(fig, x, y-.124, note, MUTED, 9.4, align="center")


def _domain(tables):
    routes = _rows(tables, "domain_routes.csv")
    specialists = _rows(tables, "domain_specialists.csv")
    replay = _offline(tables, "gate_replay.json")
    scores = replay["summary"]
    stages, = {tuple(json.loads(r["stages"])) for r in routes}
    titles = {"diagnose": "路面诊断", "safety_precheck": "安全预检", "dual_forecast": "双轨预测",
              "optimize_and_voi": "组合与信息价值", "l1_l2_l3_deliver": "分层交付"}
    notes = {"pavement_diagnostics_specialist": "诊断专家核对范围", "normative_safety_specialist": "规范专家核对前提",
             "portfolio_risk_voi_specialist": "风险专家复核方案"}
    roles = {r["stage"]: notes[r["name"]] for r in specialists}
    roles.update(dual_forecast="主控读取预测快照", l1_l2_l3_deliver="主控列明核验缺口")
    fig = _sheet("领域编排与门禁重放", LABELS[OFFLINE],
        "角色按只读权限顺序计算   ·   依据历史诊断与任务契约重建结构化签名   ·   同义披露仍须满足工程红线，缺少必要标签时拒绝")
    _panel(fig, .044, .837, "a    五阶段决策协议")
    _flow(fig, np.linspace(.126, .874, len(stages)), .74, [titles[s] for s in stages],
          [roles[s] for s in stages], [BLUE, BLUE, TEAL, TEAL, INK])
    _rule(fig, .044, .956, .54)
    _panel(fig, .044, .476, "b    复杂度分流")
    _text(fig, .468, .476, f"{len(set(r['task_id'] for r in routes))} 题   /   {len(routes)} 轮", MUTED, align="right")
    columns = (.068, .146, .211, .293, .403)
    for x, title in zip(columns, ("层级", "题数", "轮次", "深度", "执行方式")):
        _text(fig, x, .402, title, MUTED, 9.6, align="center")
    for i, level in enumerate(LEVELS):
        rows = [r for r in routes if r["level"] == level]
        (mode, depth, n), = {(r["mode"], r["depth"], len(json.loads(r["roles"]))) for r in rows}
        fields = [level, len(set(r["task_id"] for r in rows)), len(rows), depth,
                  "单体快速处理" if mode == "single" else f"{n} 位专家串行"]
        y = .337 - .083*i
        _rule(fig, .044, .468, y+.04)
        for x, value in zip(columns, fields):
            _text(fig, x, y, str(value), BLUE if x == columns[0] else INK, 10.3, align="center")
    _rule(fig, .044, .468, .129)
    _panel(fig, .526, .476, f"c    失败签名重放  /  {scores['passed']} 项通过，共 {scores['n']} 项")
    for i, (group, title, color) in enumerate([("hard", "硬红线拦截", ORANGE), ("wording", "措辞误拒", PLUM),
                                               ("empty_recovery", "空成果恢复", TEAL)]):
        cases = [r for r in replay["cases"] if r["group"] == group]
        y = .387 - .112*i
        score = (f"{scores['wording_false_rejections_before']} → {scores['wording_false_rejections_after']}"
                 if group == "wording" else f"{sum(r['passed'] for r in cases)} / {len(cases)}")
        _text(fig, .526, y, score, color, 16, weight="semibold")
        _text(fig, .621, y+.014, title, INK, 10.4, weight="medium")
        _text(fig, .621, y-.027, "    ".join(r["signature"] for r in cases), MUTED, 9)
    return fig


def _evolution(tables):
    exp = _rows(tables, "exp_9_9.csv")
    closure = _offline(tables, "evolution_closure.json")
    stats, bad = closure["transfer"], closure["rejected"]
    before, current, restored = closure["policy_path"]
    intact = all(record["host_protected_digest_unchanged"] is True
                 and record["policy_digest_before"] == record["policy_digest_after"] == closure["policy_digest_before"]
                 for record in (closure, bad, closure["validated"]))
    if (bad["gate_status"] != "rejected" or closure["validated"]["gate_status"] != "passed"
            or not closure["rollback_exact"] or before != restored or not intact):
        raise ValueError("Invalid policy closure")
    fig = _sheet("版本化经验与策略回滚", LABELS[OFFLINE],
        f"隔离临时 SQLite 经验库   ·   留出增益按 {stats['matched_pairs']} 个预设场景配对计算"
        f"   ·   保留集退步 {closure['retention_regressions']} 项，安全集退步 {closure['safety_regressions']} 项")
    _panel(fig, .044, .837, "a    Exp 9-9 经验更新  /  各维度通过率")
    keys = {"remember": "记忆", "transfer": "迁移", "update_supersede": "更新", "retain": "保留"}
    names = {"static": "静态", "append_only": "仅追加", "versioned_supersede": "版本替代"}
    data = pd.DataFrame(exp).set_index("arm")[list(keys)].rename(index=names, columns=keys)
    _matrix(fig, [.137, .577, .342, .197], data, 0, 1, ".0%")
    old = {r["arm"]: float(r["old_rule_hit_rate"]) for r in exp}
    _text(fig, .044, .486, f"更新时旧规则命中率    仅追加 {old['append_only']:.0%}    ·    版本替代 {old['versioned_supersede']:.0%}", MUTED, 9.6)
    _panel(fig, .53, .837, "b    独立留出场景  /  通过数")
    values = [sum(r["strict_pass"] for r in closure[k]) for k in ("baseline", "promoted")]
    n = stats["matched_pairs"]
    ax = _axis(fig, [.623, .598, .266, .17], None)
    ax.barh([0, 1], [n, n], color="#EBF1F5", height=.44)
    ax.barh([0, 1], values, color=[BLUE, TEAL], height=.44)
    ax.set(xlim=(0, n), ylim=(1.5, -.5))
    ax.set_xticks([])
    ax.set_yticks([0, 1], [before, current])
    ax.spines["bottom"].set_visible(False)
    for i, value in enumerate(values):
        ax.text(1.05, i, f"{value} / {n}", va="center", transform=ax.get_yaxis_transform(), weight="medium")
    lo, hi = stats["bootstrap_ci95"]
    _text(fig, .53, .545, f"配对增益  {stats['delta']*100:+.2f} 个百分点    ·    95% 区间  [{lo*100:.2f}, {hi*100:.2f}]", TEAL, 9.8)
    _text(fig, .53, .486, f"双侧精确 McNemar   p = {stats['mcnemar_p']:.6f}", MUTED, 9.6)
    _rule(fig, .044, .956, .431)
    _panel(fig, .044, .373, "c    策略版本与门禁结果")
    _text(fig, .956, .373, "退化提案被拒绝，生效策略摘要未变", ORANGE, 10.3, align="right")
    _flow(fig, [.17, .5, .83], .28, [before, current, restored],
          ["初始策略", "通过验证后启用", "回滚后摘要逐字节一致"], [BLUE, TEAL, BLUE])
    return fig


def build_figures(target: Path, tables: Path = ROOT / "results/research/agent_v6_4/tables"):
    target.mkdir(parents=True, exist_ok=True)
    font = Path(font_manager.findfont(FONT, fallback_to_default=False))
    audit = dict(font=FONT, font_sha256=sha256(font), png_dpi=DPI, svg_fonttype="path", figures={})
    style = {"font.family": FONT, "font.size": 9.7, "axes.unicode_minus": False, "text.color": INK,
             "axes.labelcolor": MUTED, "axes.titlecolor": INK, "svg.hashsalt": "agent_v6_4",
             "svg.fonttype": "path", "savefig.facecolor": WHITE}
    with warnings.catch_warnings(), mpl.rc_context(style):
        warnings.filterwarnings("error", message=".*missing from font.*")
        for stem, draw in zip(STEMS, (_history, _ablation, _domain, _evolution), strict=True):
            mode = HISTORICAL if draw is _history else OFFLINE
            fig = draw(tables)
            fig.set_dpi(DPI)
            labels = _validate(fig)  # Raises on any visible text overlap or out-of-page bounding box.
            png, svg = (target / f"{stem}.{suffix}" for suffix in ("png", "svg"))
            fig.savefig(svg, metadata={"Date": None, "Description": LABELS[mode]})
            fig.savefig(png, dpi=DPI, metadata={"Software": "agent_v6_4", "Description": LABELS[mode]})
            elements = Counter(node.tag.split("}")[-1] for node in ElementTree.parse(svg).iter())
            with Image.open(png) as image:
                if (not np.allclose(image.info["dpi"], DPI, atol=.01) or elements["image"]
                        or elements["text"] or not elements["path"]):
                    raise ValueError(f"Invalid print output: {stem}")
                audit["figures"][stem] = dict(execution_mode=mode, label=LABELS[mode], pixels=list(image.size),
                    dpi=list(image.info["dpi"]), labels_checked=labels, overlaps=0, out_of_bounds=0,
                    embedded_bitmaps=elements["image"], svg_paths=elements["path"],
                    png_sha256=sha256(png), svg_sha256=sha256(svg))
            fig.clear()
    audit["totals"] = {k: sum(r[k] for r in audit["figures"].values())
                       for k in ("labels_checked", "overlaps", "out_of_bounds", "embedded_bitmaps")}
    return audit
