"""Exp-D3. Compare five-year regional plans on an isolated input snapshot, without an Agent."""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from tempfile import TemporaryDirectory

from pavement_knowledge.agent_v5 import regional_library
from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v5.project_parameters import catalogue
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager

MODELS = dict(markov="马尔可夫", modified_s="修正 S", exponential="负指数", piecewise="分段折线")
STRATEGIES = dict(quality="达标优先", performance="改善优先", economy="节约资金",
                  net_benefit="净收益", low_carbon="低碳")
RATIOS = (0, .5, .8, 1, 1.2)
FILES = ("metadata.json", "management.json", "parameters.json", "units.parquet", "panel.parquet")
FONTS = ["PingFang HK", "Heiti TC", "STHeiti", "Arial Unicode MS", "DejaVu Sans"]


def synthetic(root, seed):
    """Scenario prices and impact coefficients are simulated, not engineering observations."""
    rng = Random(seed)
    rows = []
    for route, grade, direction in (("G01", "高速公路", "上行"),
                                     ("S03", "二级公路", "下行")):
        for i, end in enumerate((93, 91, 94, 72, 88)):
            loss = rng.uniform(.6, 1.45)
            for y in range(2021, 2026):
                lag = 2025-y
                flow = 15000 + rng.randrange(4000) - 350*lag
                rows.append(dict(路线编码=route, 单元编号=f"{route}-{i}", 方向=direction, 车道="行车道",
                                 起点桩号=1000*i, 终点桩号=1000*(i+1), 技术等级=grade, 路面类型="沥青",
                                 结构类别="桥梁" if i == 4 else "路基", 检测年份=y,
                                 PCI=round(end+lag*loss, 2), RQI=91+lag, RDI=89+lag, SRI=90+lag, PBI=92,
                                 PQI=round((79 if grade == "二级公路" else 89) + .7*lag - (14 if i == 3 else i%3), 2),
                                 交通年份=y, 日均交通量=flow, 重车交通量=flow//5))
    file = root / "synthetic.csv"
    write_csv(file, rows)
    rates, impacts = {}, {}
    for i, (tid, spec) in enumerate(sorted(catalogue().items())):
        rates[tid] = {k: spec[k] for k in ("price_lo", "price_mid", "price_hi", "setup_yuan")}
        impacts[tid] = dict(annual_user_saving_yuan_m2=10+i, disruption_yuan_m2=1.5,
                            construction_kg_m2=round(1.4+i*.24, 2), source="Exp-D3 合成情景")
    return confirm_and_ingest("synthetic", file, propose_schema_mapping(file), projects_root=root/"projects",
                              purpose="portfolio", parameters=dict(rates=rates, width_m=3.75,
                              planning=dict(cost_basis="mid", impacts=impacts, retention_percent=75)))


def copy_project(manager, src, project_id):
    """Copy only the planner's inputs, excluding raw attachments, sessions and saved libraries."""
    dest = manager.project_dir(project_id)
    if src.is_symlink() or not src.is_dir():
        raise ValueError("项目目录无效")
    dest.mkdir(parents=True)
    for name in FILES:
        path = src/name
        if path.is_symlink():
            raise ValueError("项目输入不可重定向")
        if path.is_file():
            copyfile(path, dest/name)
    for name in FILES:
        path = src/name
        if (path.is_symlink() or path.is_file() != (dest/name).is_file()
                or path.is_file() and digest(path) != digest(dest/name)):
            raise ValueError("复制期间项目已变化，请重新运行")
    return manager.get_project(project_id)


def digest(path):
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024*1024), b""):
            h.update(block)
    return h.hexdigest()


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def compare(manager, meta):
    def build(model, strategy, budget):
        return regional_library.build(manager, meta, horizon=5, decay_model=model,
                                      strategy=strategy, investment_yuan=budget)

    baseline, demands = build("markov", "quality", 0.)
    # V5 retains the least variable estimate across eligible windows on each unfunded reserve.
    reserve = [r["estimate_yuan"] for r in demands if r["status"] == "储备" and r["estimate_yuan"] is not None]
    cost = round(sum(reserve), 2)
    common = meta.parameters.planning.total_yuan
    if common is None:
        common = round(.8*cost, 2)
    results = {"Exp-D3a": [], "Exp-D3b": [], "Exp-D3c": []}
    yearly = []
    cases = ([("Exp-D3a", k, "quality", common, None) for k in MODELS]
             + [("Exp-D3b", "markov", k, common, None) for k in STRATEGIES]
             + [("Exp-D3c", "markov", "quality", round(cost*r, 2), r) for r in RATIOS])
    for exp, model, strategy, budget, ratio in cases:
        data, _ = build(model, strategy, budget)
        selected = next((x for x in data["alternatives"] if x["strategy"] == strategy and x["available"]), {})
        case = dict(experiment=exp, decay_model=model, strategy=strategy, budget_ratio=ratio, budget_yuan=budget)
        ok = data["selected_available"]
        results[exp].append(dict(**case, selected_available=ok, issue=data.get("issue"),
            projected_units=data["support"]["projected_units"], demand_count=data["demand_count"],
            scheduled_sections=data["scheduled_sections"], funded_units=data["counts"].get("拟安排", 0),
            reserve=data["counts"].get("储备", 0), pending=data["counts"].get("待核", 0),
            spend_yuan=data["spend_yuan"] if ok else None, pv_yuan=selected.get("pv_yuan"),
            carbon_t=selected.get("carbon_t"), improvement=selected.get("score_km_year"),
            net_benefit_yuan=selected.get("net_benefit_yuan"), closed_km_year=selected.get("closed_km_year")))
        for y in data["years"]:
            assessments = [a for a in data["assessments"] if a["year"] == y["year"]]
            assessed = sum(a["evaluated_m"] for a in assessments)
            passed = sum(a["passed_m"] for a in assessments)
            yearly.append(case | y | dict(selected_available=ok, spend_yuan=y["spend_yuan"] if ok else None,
                evaluated_m=assessed, qualified_percent=100*passed/assessed if assessed and ok else None))
    return dict(origin=baseline["origin"], unit_count=meta.unit_count, metric=baseline["metric"],
                estimated_demand_yuan=cost, priced_units=len(reserve), categories=baseline["categories"],
                common_budget_yuan=common, annual_caps=meta.parameters.planning.annual_yuan,
                training_pairs=baseline["support"]["training_pairs"], results=results, yearly=yearly)


def figures(out, study):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator

    teal, blue, ochre = "#00796B", "#325B8C", "#B36322"
    results = study["results"]

    def save(fig, name):
        fig.savefig(out/f"{name}.png", dpi=600)
        fig.savefig(out/f"{name}.svg", metadata={"Date": None})
        plt.close(fig)

    def panels():
        fig, axes = plt.subplots(1, 2, figsize=(8.4, 3.45), layout="constrained")
        fig.get_layout_engine().set(w_pad=.14, h_pad=.12, wspace=.06)
        for ax in axes:
            ax.set_axisbelow(True)
            ax.spines[["top", "right"]].set_visible(False)
            ax.tick_params(length=3, color="#899998")
        return fig, axes

    def value(row, field, scale=1):
        x = row[field]
        return float("nan") if x is None else x/scale

    with plt.rc_context({"font.sans-serif": FONTS, "font.family": "sans-serif", "font.size": 9,
                         "axes.unicode_minus": False, "axes.edgecolor": "#899998", "axes.linewidth": .65,
                         "text.color": "#183838", "axes.labelcolor": "#183838", "svg.hashsalt": "exp-d3"}):
        fig, axes = panels()
        for ax, key, labels, field, title, color in (
                (axes[0], "Exp-D3a", MODELS, "decay_model", "(a)  不同衰减模型", teal),
                (axes[1], "Exp-D3b", STRATEGIES, "strategy", "(b)  不同规划策略", blue)):
            rows = results[key]
            ax.set_title(title, loc="left", pad=12)
            values = [value(r, "improvement") for r in rows]
            bars = ax.barh([labels[r[field]] for r in rows], values, color=color, height=.55)
            ax.invert_yaxis()
            ax.grid(axis="x", color="#E2EAE8", lw=.7)
            ax.set_xlabel("五年累计改善量（分·公里·年）")
            ax.set_xlim(0, max([1.] + [x for x in values if x > 0])*1.28)
            ax.bar_label(bars, labels=[fmt(x) if x == x else "待核" for x in values], padding=4, fontsize=8)
        save(fig, "fig_5_3_five_year_decay_and_strategy")

        fig, axes = panels()
        rows = results["Exp-D3c"]
        x = [100*r["budget_ratio"] for r in rows]
        for ax, field, scale, title, ylabel, color in (
                (axes[0], "spend_yuan", 10000, "(a)  预算与安排支出", "金额（万元）", teal),
                (axes[1], "improvement", 1, "(b)  预算与路况改善", "五年累计改善量（分·公里·年）", ochre)):
            ax.set_title(title, loc="left", pad=12)
            ax.grid(axis="y", color="#E2EAE8", lw=.7)
            if field == "spend_yuan":
                ax.plot(x, [r["budget_yuan"]/scale for r in rows], "--", color=blue, lw=1.2, label="预算上限")
            ax.plot(x, [value(r, field, scale) for r in rows], "o-", color=color, ms=5, lw=1.8,
                    markeredgecolor="white", markeredgewidth=.8, label="安排支出")
            ax.set_xticks(x, [f"{v:g}%" for v in x])
            ax.set_xlabel("预算占可计价需求估额的比例")
            ax.set_ylabel(ylabel)
            ax.yaxis.set_major_locator(MaxNLocator(6))
            ax.set_ylim(bottom=0)
            if field == "spend_yuan":
                ax.legend(frameon=False, loc="upper left", fontsize=8)
            if all(r[field] is None for r in rows):
                ax.text(.5, .5, "无可用解", transform=ax.transAxes, ha="center")
        save(fig, "fig_5_4_five_year_budget_frontier")


def fmt(x):
    return "待核" if x is None else f"{x:,.2f}"


def report(study):
    a, b, c = study["results"].values()
    origin = study["origin"]
    lines = [f"# Exp-D3  {origin+1}—{origin+5} 年养护项目库对照实验", "",
             f"本次使用{'合成路网' if study['synthetic'] else '地区项目只读副本'}，起报年为 {origin} 年，"
             f"共 {study['unit_count']} 个评定单元。马尔可夫模型使用 {study['training_pairs']} 组训练配对。"
             f"规划指标为 {study['metric']}，随机种子为 {study['seed']}。", "",
             f"在零预算下，按马尔可夫模型和达标优先策略识别出 {study['priced_units']} 个可计价储备单元。"
             f"每个单元取可行窗口中最低的不含进场费估价，合计 {fmt(study['estimated_demand_yuan'])} 元。"
             "待核需求不计价，100% 预算仍可能不足以支付进场费。模型和策略对照采用相同的五年总额"
             f" {fmt(study['common_budget_yuan'])} 元，优先沿用项目设置，缺省取上述估额的 80%。逐年上限保持项目设置。", ""]
    if study["synthetic"]:
        lines += ["合成路网含高速公路和二级公路，采用目录中位价格、3.75 米宽度及模拟碳因子和用户费用。"
                  "结果用于验证规划流程，不能据此判断真实路网的预测精度或养护因果效果。", ""]
    for title, items, labels in (
            ("D3a  固定达标优先策略，改变衰减模型", a, [MODELS[r["decay_model"]] for r in a]),
            ("D3b  固定马尔可夫模型，改变规划策略", b, [STRATEGIES[r["strategy"]] for r in b]),
            ("D3c  固定马尔可夫模型与达标优先策略，改变预算", c, [f"{r['budget_ratio']:.0%}" for r in c])):
        lines += [f"## {title}", "", "| 组别 | 预算（元） | 施工段 | 支出（元） | 费用现值（元） | 改善量（分·公里·年） | 碳排放（吨） | 净收益现值（元） |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for name, r in zip(labels, items):
            values = [name, fmt(r["budget_yuan"]), str(r["scheduled_sections"]) if r["selected_available"] else "无可用解"]
            values += [fmt(r[k]) for k in ("spend_yuan", "pv_yuan", "improvement", "carbon_t", "net_benefit_yuan")]
            lines.append("| " + " | ".join(values) + " |")
        lines.append("")
    if all(r["improvement"] is not None for r in a):
        bounds = [r["improvement"] for r in a]
        lines += [f"同一预算下，四种衰减模型对应的累计改善量介于 {fmt(min(bounds))} 与 {fmt(max(bounds))} 分·公里·年之间。"
                  "模型同时改变无新增养护轨迹和可实施窗口，因此该差异不能直接解释为预测误差。", ""]
    if all(r["carbon_t"] is not None for r in (b[0], b[-1])):
        lines += [f"达标优先和低碳方案的排放分别为 {fmt(b[0]['carbon_t'])} 和 {fmt(b[-1]['carbon_t'])} 吨，"
                  f"累计改善量分别为 {fmt(b[0]['improvement'])} 和 {fmt(b[-1]['improvement'])} 分·公里·年。", ""]
    if all(r["improvement"] is not None for r in c[-2:]):
        lines += [f"预算由估额的 100% 提至 120% 时，安排支出变化 {fmt(c[-1]['spend_yuan']-c[-2]['spend_yuan'])} 元，"
                  f"累计改善量变化 {fmt(c[-1]['improvement']-c[-2]['improvement'])} 分·公里·年。", ""]
    lines += ["逐年轨迹中的达标路率按各组自身阈值计算，以可评定长度汇总。缺少可比参数时保留待核值。"
              "支出为研究情景估价，结果仅供工程复核。", "",
              "![图 5-3 衰减模型和策略对比](fig_5_3_five_year_decay_and_strategy.png)", "",
              "![图 5-4 五年预算前沿](fig_5_4_five_year_budget_frontier.png)", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--synthetic", action="store_true")
    mode.add_argument("--project-dir", type=Path)
    parser.add_argument("--project-id")
    parser.add_argument("--output-dir", type=Path, default=Path("/private/tmp/roadkg-exp-d3"))
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    if bool(args.project_id) != bool(args.project_dir):
        parser.error("--project-dir 与 --project-id 必须成对使用")
    out = args.output_dir.expanduser().resolve()
    repo = Path(__file__).resolve().parents[2]
    protected = ("src", "configs", "data", "databases", "docs/presentation", "archive", ".venv",
                 "results/research/thesis_evaluation_v3/blind_pack")
    if any(out.is_relative_to(repo/p) for p in protected):
        parser.error("输出目录不得位于受控资产内")
    with TemporaryDirectory(prefix="exp-d3-") as tmp:
        root = Path(tmp)
        manager = WorkspaceManager(root/"projects")
        if args.synthetic:
            meta = synthetic(root, args.seed)
        else:
            manager.project_dir(args.project_id)  # Validate before joining the supplied identifier.
            src = args.project_dir.expanduser()
            if not (src/"metadata.json").is_file():
                src = src/args.project_id
            if out.is_relative_to(src.resolve()):
                parser.error("输出目录必须独立于原项目")
            meta = copy_project(manager, src, args.project_id)
        study = dict(seed=args.seed, synthetic=args.synthetic, **compare(manager, meta))
        if not args.synthetic:
            study.update(data_version=meta.data_version, parameter_version=meta.parameter_version)
        out.mkdir(parents=True, exist_ok=True)
        # Generate everything before replacing prior outputs. Never follow an output file symlink.
        with TemporaryDirectory(dir=out) as staging:
            stage = Path(staging)
            for name, rows in zip(("a_decay_models", "b_strategies", "c_budget_frontier"), study["results"].values()):
                write_csv(stage/f"exp_d3{name}.csv", rows)
            write_csv(stage/"exp_d3_yearly_trajectories.csv", study["yearly"])
            (stage/"summary.json").write_text(json.dumps(study, indent=2, ensure_ascii=False, allow_nan=False)+"\n")
            (stage/"exp_d3_report.md").write_text(report(study))
            figures(stage, study)
            for file in stage.iterdir():
                file.replace(out/file.name)
    print(json.dumps({k: v for k, v in study.items() if k not in {"results", "yearly"}} |
                     {"cases": sum(map(len, study["results"].values())), "yearly_rows": len(study["yearly"])},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
