"""Publish an offline report and its six original, project-local plan ledgers together."""
from filecmp import cmp
from html import escape
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from . import ROOT, WORKSPACE
from .plan_ledgers import read_ledger
from .planning_inputs import treatment_names
from .synthesis import NOTE
from .receipt_audit import OOD, check_costs, has_ood

TITLE = "年度路面养护建议报告"
LABELS = ["施工段与备选工法", "安全优先复核", "桥隧专项核验", "现场补测", "质量验收核对", "预算与路线汇总"]
STYLE = """
:root{font:16px/1.7 system-ui,sans-serif;color:#152e39;background:#f3f6f5}
main{max-width:1040px;margin:2rem auto;background:white;padding:clamp(1rem,4vw,3rem);overflow-wrap:anywhere}
h1,h2{line-height:1.35}h2{margin-top:2rem;font-size:1.2rem;color:#126151}
small,footer{color:#465e66}article{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:.55rem;text-align:right;white-space:nowrap;border-bottom:1px solid #d7e2df}
th:first-child,td:first-child{text-align:left}th{background:#e3f1ed}a{color:#075e65}
.bar{height:1rem;border-radius:.2rem;background:#e4ece9;overflow:hidden}.bar b{display:block;height:100%;background:#147264}
footer{border-top:1px solid #ccd9d6;padding-top:1rem;margin-top:2rem}
@media(max-width:640px){body,main{margin:0}h1{font-size:1.55rem}table{font-size:.9rem}}
@media print{main{margin:0;padding:0}tr{break-inside:avoid}th,td{white-space:normal;font-size:9pt;padding:.2rem}}
"""


def _report(plan, sections, origin):
    m, p = plan.metrics, plan.params
    names = treatment_names()
    binding = f"{plan.project_id} · {plan.plan_id} · {plan.input_data_version}"
    scope = f"以 {origin} 年为基准，分析范围为 " + ("、".join(p["route_ids"]) if p["route_ids"] else "项目全网") + "。"
    if p.get("segment_ids"):
        scope += "限定单元为" + "、".join(p["segment_ids"]) + "。"
    budget, spend = m["budget_yuan"], m["spend_yuan"]
    lead = (f"路面预算 {budget:,.2f} 元，建议安排 {spend:,.2f} 元，结余 {budget-spend:,.2f} 元。"
            f"候选池共 {m['candidate_pool_size']} 个单元，其中 {m['feasible_candidates']} 个具备可行施工窗口。"
            f"选入 {m['n_candidates']} 个候选和 {m['n_transitions']} 个过渡单元，形成 {m['n_sections']} 个施工段。")
    if m["n_candidates"] == m["feasible_candidates"] and m["remaining_yuan"] > 0:
        lead += "具备可行窗口的候选已全部入选。对其余单元，应先核查工法证据和施工长度，再讨论追加投资。"
    pending = sum(m["pending_safety"].values())
    note = (f"已覆盖 {m['safety_covered']} 个安全复核单元，另有 {pending} 个需跟进。专项核验预留 {m['structure_reserve_yuan']:,.2f} 元，"
            f"VoI 检测包 {m['voi_cost_yuan']:,.2f} 元，均在路面预算外单列。"
            "施工前按台账复核弯沉、芯样和工程量，按 L2 结果调整 L1 备选，再进入 L3 设计。")
    weights = {"W_ordinal": "序权", "W_uniform": "均匀权重", "W_interval": "区间权重"}[m["weight_regime"]]
    cost = {"lo": "下限", "mid": "中位", "hi": "上限"}[p["cost_basis"]]
    gap = "允许连接过渡单元" if p["gap_mode"] == "allow_gap_bridging" else "仅连接候选单元"
    safety = "安全优先" if p["safety_policy"] == "mandatory_preempt" else "自由权衡"
    assumptions = (f"SMAA 排序采用{weights}，LCCA 采用{cost}参考价。连片施工{gap}，安全策略为{safety}，"
                   f"安全预留上限比例 {p['safety_budget_cap_ratio']:.1%}，抗滑权重增量 {p['skid_priority_tilt']:g}。"
                   "风险覆盖按模型情景计算，施工段费用由变动费和一次进场费组成。")
    for field, label in (("excluded_treatments", "排除"), ("allowed_treatments", "限定")):
        if p[field]:
            assumptions += label + "工法为" + "、".join(names.get(k, k) for k in p[field]) + "。"
    if m["input_modes"].get("pci_fallback"):
        assumptions += "辅助指标不足的单元仅预测 PCI，PQI 留空。"
    if has_ood(m):
        assumptions += f" {OOD}，跨路线预测缺少历史支持，需独立验证。"
    headings = ["路线", "施工段", "长度（米）", "变动费（元）", "进场费（元）", "合计（元）"]
    totals = [[route, str(len(g)), f"{g.length_m.sum():,.1f}", f"{g.var_cost_yuan.sum():,.2f}",
               f"{g.setup_yuan.sum():,.2f}", f"{g.total_cost_yuan.sum():,.2f}"] for route, g in sections.groupby("route_id")]
    methods = [[name, str(len(g)), f"{g.total_cost_yuan.sum():,.2f}", f"{g.total_cost_yuan.sum()/spend:.1%}" if spend else "—"]
               for name, g in sections.groupby("treatment_name")]
    details = [[s.section_id, f"{s.route_id} / {s.direction} / {s.lane}", s.station_range, s.treatment_name,
                names.get(s.backup_l1_treatment_id, s.backup_l1_treatment_id), s.backup_status,
                f"{s.total_cost_yuan:,.2f}"] for s in sections.fillna({"backup_l1_treatment_id": "待复核"}).itertuples()]
    md = [f"# {TITLE}", escape(binding), escape(scope), lead]
    html = [f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<title>{TITLE} · {escape(binding)}</title><style>{STYLE}</style><main><small>{escape(binding)}</small>'
            f'<h1>{TITLE}</h1><p>{escape(scope)}</p><p>{escape(lead)}</p><strong>预算使用率 {spend/budget:.1%}</strong>'
            f'<div class="bar"><b style="width:{spend/budget:.4%}"></b></div>']
    for title, header, rows in (("路线资金安排", headings, totals),
                                ("主选工法", ["工法", "施工段", "支出（元）", "占路面支出"], methods),
                                ("施工段建议", ["编号", "路线 / 方向 / 车道", "桩号", "主选", "L1 备选", "备选状态", "支出（元）"], details)):
        md.extend([f"## {title}", "\n".join([" | ".join(header), " | ".join(["---"]*len(header)),
                    *[" | ".join(escape(v).replace("|", "&#124;") for v in row) for row in rows]])])
        cells = [[f"<td>{escape(v)}</td>" for v in row] for row in rows]
        if rows is methods and spend:
            for row, values in zip(cells, rows, strict=True):
                row[-1] = f'<td style="background:linear-gradient(90deg,#d8eee8 {values[-1]},transparent 0)">{values[-1]}</td>'
        html.append(f"<h2>{title}</h2><article><table><thead><tr>" +
                    "".join(f"<th>{h}</th>" for h in header) + "</tr></thead><tbody>" +
                    "".join("<tr>"+"".join(row)+"</tr>" for row in cells) +
                    "</tbody></table></article>")
    for title, body in (("现场核验与补测", note), ("方法与研究情景假设", assumptions)):
        md.extend([f"## {title}", escape(body)])
        html.append(f"<h2>{title}</h2><p>{escape(body)}</p>")
    md.append("## 工程台账")
    html.append("<h2>工程台账</h2><ol>")
    for label, name in zip(LABELS, plan.ledgers, strict=True):
        md.append(f"- [{label}](ledgers/{name})")
        html.append(f'<li><a href="ledgers/{escape(name)}">{label}</a></li>')
    html.append(f"</ol><footer>{NOTE}</footer></main></html>")
    return "\n\n".join([*md, NOTE]) + "\n", "\n".join(html)


def export_report(state, manager, output_dir):
    pid = state.latest_plan_id
    plan = state.plan_registry.get(pid)
    meta = manager.get_project(state.project_id)
    if not plan or plan.project_id != state.project_id or plan.input_data_version != meta.data_version:
        raise ValueError("没有与当前项目数据版本匹配的活动方案。")
    files = []
    m = plan.metrics
    for i, name in enumerate(plan.ledgers, 1):
        frame, path, saved = read_ledger(manager, state.project_id, pid, i)
        if path.name != name or saved != plan or (i < 6 and len(frame) != m["rows"][path.stem]):
            raise ValueError("方案版本或台账行数不匹配。")
        if "route_id" in frame and not set(frame.route_id) <= set(plan.params["route_ids"] or meta.route_ids):
            raise ValueError("台账超出方案路线范围。")
        if i == 1:
            sections = frame
            if not check_costs(m, sections.to_dict("records")):
                raise ValueError("施工段费用复核失败。")
        if i == 2 and (frame.covered.sum() != m["safety_covered"] or not frame.pavement_budget_yuan.eq(m["budget_yuan"]).all()):
            raise ValueError("安全复核台账与方案不匹配。")
        if i in (3, 4):
            column, total = ("reserve_yuan", "structure_reserve_yuan") if i == 3 else ("total_cost_yuan", "voi_cost_yuan")
            if abs(frame[column].sum() - m[total]) >= 1e-4:
                raise ValueError("专项或补测费用与方案不匹配。")
        if i == 5 and set(frame.section_id) != set(sections.section_id):
            raise ValueError("质量核验清单的施工段与方案不匹配。")
        if i == 6 and list(frame["方案值"][:2]) != [m["budget_yuan"], m["spend_yuan"]]:
            raise ValueError("预算工作簿与方案不匹配。")
        files.append(path)
    base = Path(output_dir).expanduser().resolve()
    dest = base / state.project_id / pid
    protected = any(dest.is_relative_to(ROOT / k) for k in ("data", "databases", "results/research", "archive"))
    if dest.resolve() != dest or (protected and not dest.is_relative_to(WORKSPACE["results"])):
        raise ValueError("请使用独立的导出目录。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    md, html = _report(plan, sections, max(meta.years))
    with TemporaryDirectory(dir=dest.parent) as tmp:
        out = Path(tmp)
        (out / "ledgers").mkdir()
        for path in files:
            copyfile(path, out / "ledgers" / path.name)
        (out / "annual_report.md").write_text(md, encoding="utf-8")
        (out / "annual_report.html").write_text(html, encoding="utf-8")
        if dest.exists():
            for path in out.rglob("*"):
                target = dest / path.relative_to(out)
                if target.is_symlink() or (path.is_file() and (not target.is_file() or not cmp(path, target, shallow=False))):
                    raise ValueError("目标目录已有不同版本，请另选目录。")
        else:
            out.rename(dest)
    return dict(project_id=state.project_id, plan_id=pid, markdown=str(dest / "annual_report.md"),
                html=str(dest / "annual_report.html"), ledgers=[str(dest / "ledgers" / f.name) for f in files])
