"""Write the Phase D audit only after verification. Never write to an upstream release."""
import argparse
import json
from pathlib import Path
import re

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.staging import parse_replay_args
from pavement_knowledge.research_v3_ui.audit import (
    OUTPUT, ROOT, UI, browser_audit, markup_audit, palette_audit, reconcile, seals,
)
from pavement_knowledge.research_v3_ui.repository import ResearchRepository


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n")


def result(log):
    content = log.read_text()
    end = next((s for s in reversed(content.splitlines()) if " in " in s and "passed" in s), "")
    if not end or "FutureWarning" in content:
        raise ValueError(f"Missing summary or FutureWarning present in {log.name}")
    failures = sorted(re.findall(r"^FAILED (tests/\S+)", content, flags=re.MULTILINE))
    counts = {k: int(v) for v, k in re.findall(r"(\d+) (passed|failed|error|warning|skipped)", end)}
    if counts.get("error") or counts.get("failed", 0) != len(failures):
        raise ValueError(f"Incomplete or inconsistent pytest summary in {log.name}")
    return dict(passed=counts["passed"], failures=failures, warnings=counts.get("warning", 0),
                skipped=counts.get("skipped", 0), future_warnings=0, summary=end)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, help="Pre-work {project-relative path: SHA-256} snapshot")
    parser.add_argument("--external", type=Path, help="Also render a separate A/B/C release (e.g. the synthetic fixture)")
    for key in ("prior", "ui", "joint", "full"):
        parser.add_argument("--" + key, type=Path, help="Log from the corresponding pytest invocation")
    args = parse_replay_args(parser)
    out = args.out / OUTPUT.relative_to(ROOT)
    published = OUTPUT / "manifest.json"
    path = out / "manifest.json"
    if args.before:
        before = json.loads(args.before.read_text())
    elif published.exists():
        before = json.loads(published.read_text())["protected"]["before_sha256"]
    else:
        before = {}
    repo = ResearchRepository()
    numeric = reconcile(repo)
    wcag, aria, js = palette_audit(), markup_audit(), browser_audit(repo)
    external = None
    if args.external:
        network = ResearchRepository(data_root=args.external)
        external = dict(routes=len(network.meta["routes"]), units=len(network.units),
                        grades=network.meta["highway_grades"], javascript=browser_audit(network))
    guard = seals(before, published=not args.before)
    tests = {k: result(v) for k, v in vars(args).items() if k in {"prior", "ui", "joint", "full"} and v}
    if not wcag["passed"] or not all(aria.values()) or any(tests.get(k, {}).get("failures") for k in ("ui", "joint")):
        raise RuntimeError("UI audit failed")
    checks = {k: v["checked"] for k, v in guard["core"].items()}
    unchanged = "prior" in tests and "full" in tests and tests["prior"]["failures"] == tests["full"]["failures"]
    failed = tests.get("full", {}).get("failures", [])
    summary = "\n".join(f"- {title}　{tests[key]['summary']}" for key, title in
                        [("prior", "开工前已知异常复现"), ("ui", "Phase D 专项"), ("joint", "阶段联合回归"),
                         ("full", "全仓回归")] if key in tests)
    names = [*UI.rglob("*"), Path(__file__).resolve(), ROOT / "scripts/research_v3_workbench.py",
             *(ROOT / "src/pavement_knowledge/research_v3_ui").glob("*.py"),
             *(ROOT / "tests/research_v3_ui").glob("*.*"), ROOT / "configs/research_v3_ui/workbench.yaml"]
    code = {str(p.relative_to(ROOT)): sha256(p) for p in names if p.is_file() and p.suffix in
            (".css", ".js", ".html", ".py", ".mjs", ".yaml")}
    meta = repo.network_meta()
    plan = repo.pareto_frontier()["selected"]
    rows = "、".join(f"{x['label']} {x['row_count']} 行" for x in repo.ledgers.items)
    muted = {p["background"]: p["ratio"] for p in wcag["pairs"] if p["foreground"] == "text-muted"}
    clean = repo.smaa_matrix(scenario=meta["scenarios"][-1], top_k=1)
    if js["status"] != "passed":
        browser_note = f"未运行页面渲染检查（{js['status']}）。"
    elif js.get("native_browser") == "unavailable":
        browser_note = ("当前进程无法启动原生无头浏览器。使用 jsdom、原生 Canvas 与对话框事件适配验证模块和交互。"
                        "该环境不计算 CSS 页面布局，未验证真实浏览器视口、原生模态行为或读屏器体验。")
    else:
        browser_note = "原生页面测试范围见清单。"
    if axe := js.get("axe"):
        browser_note += (f"axe-core {axe['version']} 通过 {axe['passed']} 条，发现 {axe['violations']} 条违规，"
                         f"未决 {len(axe['incomplete'])} 条。颜色对比度单独计算。")
    if external:
        browser_note += (f"另载入 {external['routes']} 条路线的外部目录，"
                         f"执行 {len(external['javascript']['checks'])} 项适用交互检查。")
    scope = "本次覆盖指定的自动检查，未进行完整 WCAG 认证。"
    report = f"""# Phase D · 只读养护研究台验收

## 范围与复现

- 服务入口为 [本地工作台](http://127.0.0.1:8780/research_v2/)。在仓库根目录运行 `.venv/bin/python -B scripts/research_v3_workbench.py`。页面、数据与计算全部在本机，未改变原服务。
- 以 `--data-root /外部发布目录` 切换路网，或用 `--config /路径/配置.yaml` 覆盖 [默认配置](../../../configs/research_v3_ui/workbench.yaml)。相对路径从数据根目录解析。外部路网使用独立 A、B、C 清单、同构表、检测包与工法配置。可显式指定 `paths.forecast` 和 `paths.envelope`。新工法通过 `rule_treatment` 绑定已逐字核验的适用规则。缺少自带规范时仅复用项目的规范快照与审核规则。可用 `standards_root` 指定独立审核资料根目录。
- [专项用例](../../../tests/research_v3_ui/test_research_v3_ui.py)在临时目录生成三条陌生路线，覆盖一级公路与高速公路、变长单元、含斜线标识、自定义工法、检测包和预算，调用真实筛查、SMAA 和 MILP。该测试验证接口与数值衔接，不代表真实外部路网验证。
- 所有业务请求均为只读。唯一 POST 仅将本次选择用于单个单元的内存推演，保留已有观测并报告假设值。检测成本按一次独立进场计。费用为参考情景，效益不作因果解释，研究方案不代替审批。

## 接口与数据来源

所有业务路径都在 `/api/v3_research/` 下。先读取 [健康检查](http://127.0.0.1:8780/api/v3_research/health) 和 [路网元数据](http://127.0.0.1:8780/api/v3_research/network_meta)。可用 `default_lane`、`default_gap_mode` 和 `default_budget_yuan` 构成首次查询。路网切换后须重新读取元数据。

| 方法与路径 | 输入和返回口径 |
|---|---|
| GET `health`、`network_meta` | 三阶段清单摘要、路网几何、工法与检测包目录、权重、情景以及可用方案组合 `plan_nodes` |
| GET `strip_map` | 必填 `route_id`，可按 `direction`、`lane` 筛选。与投资接口共用 `budget_yuan`、`gap_mode`、`route_cap` |
| GET `unit/{{segment_id}}` | 路径参数按 URL 编码。返回观测及条款来源、年度预测、五年轨迹、工法判定、费用和补测工单 |
| POST `counterfactual_voi` | JSON 包含字符串 `segment_id`、字符串数组 `selected_packages`、布尔值 `assume_pass`。返回 `knowledge_kind=counterfactual` 与原始判定前后的差值 |
| GET `smaa_matrix` | 以 `weight_regime`、`scenario`、`route_id` 和 `top_k` 选行，矩阵列始终对应本次比较池中的名次。按路线筛行不会重排全网名次 |
| GET `pareto_frontier` | 提供当前约束的预算节点、离散解、ε 网格、工法组成与匹配对照。核对 `requested_budget_yuan`、`budget_yuan` 和 `snapped` 可确认档位 |
| GET `ledgers`、`ledgers/{{ledger_id}}` | 列出固定台账，按 `offset`、`limit` 和可选 `sheet` 分页。`download=1` 下载原件。仅接受列表中的台账 ID |

未知路段或台账返回 404。参数类型错误、未知检测包、无归档的权重或约束组合返回 422。

## 数值与交互

- {len(meta['routes'])} 条路线、{meta['unit_count']:,} 个运营单元、{meta['candidate_count']:,} 个严格候选。预算和连片方式来自归档的 {len(repo.frontier)} 个主解。当前默认上限 {plan['budget_yuan']:,} 元，支出 {plan['total_cost_yuan']:,} 元，{plan['n_candidates']} 个需求单元和 {plan['n_transitions']} 个过渡单元组成 {plan['n_sections']} 段。
- 预算只取当前约束下可行节点。越界请求取最近节点，同距取较小值，响应同时返回请求值和实际节点。路线限额试算只提供有归档记录的档位。此时按同车道、相邻桩号与工法重建连续段，R 编号仅用于展示，未归档的对照和 ε 网格留空。基线 v2 按冻结重放的单元稳健策略逐个核对百米孤立状态。
- 每个可用指标以 20 个等概率中点表达。归档分位数间线性插值，尾部取最近端点。风险值使用模型输出。PCI 单指标模式不合成 PQI。五年阴影为不同删失修正估计的包络，独立于年度分块 CQR 带。
- 全样本直接读取 {len(meta['weight_regimes'])} 套名次矩阵。异常块隔离后有 {clean['pool_count']} 个候选，口径为 `{clean['basis']}`。如外部发布缺少年龄或交通量等原始准则，仅过滤原排名并标明口径。第一名未命中时单列前 K 名条件权重，不以零值代填。
- 台账固定于 Phase C 展示方案。{rows}。工作簿按各表数据行求和，保留合计行，去除标题与表头。所有下载由启动时的允许列表提供原始字节。
- 画布与矢量导出使用相同的米桩坐标，键盘方向键切换选段。五个图均可导出独立 SVG。所有脚本和样式均随页面提供，无外部 CDN。

### 全量数值复核

- 逐条回放 {numeric['screening']:,} 条原始工法筛查，核对判定、L2 核验、硬支持区间、建议符合度和折扣后支持度。检查 {numeric['pci_standard']:,} 组 PCI 与 {numeric['pqi']:,} 组 PQI 分位点及年度区间。
- 全部 {numeric['provenance_units']:,} 个单元都能追溯到起报年观测和筛查条款。其中 {numeric['units_with_events']:,} 个单元有规范触发事件，按单元、工法与规则去重后共 {numeric['triggered_rules']:,} 条。工法目录范围排除单列，未归为规范条款。
- 从 Phase C 的路网适配器重新构造隔离样本，与服务端 {len(numeric['clean_smaa_max_diff'])} 种权重的完整名次矩阵逐格比较，最大绝对差为 {max(numeric['clean_smaa_max_diff'].values()):g}。
- 核对 {numeric['isolated_replays']} 档 v2 孤立百米统计。对 {numeric['plan_replays']} 个主解及限额解按单元重计费用、长度与工法占比，每个施工段只计一次进场费。均与归档一致。

## 可访问性与隔离

- [配色明细](wcag_contrast_audit.json)共 {len(wcag['pairs'])} 组。普通文字按 4.5、图形及控件按 3.0 判定，比较前不取整。指定次要文字色在白底为 {muted['bg-surface']:.3f}∶1，在画布为 {muted['bg-canvas']:.3f}∶1。原工作室次要文字在白底为 {wcag['prior_muted_on_white']:.3f}∶1，原文件保持不变。
- HTML 与键盘静态检查 {sum(aria.values())}/{len(aria)} 项通过。Node 检查 {len(js['syntax'])} 个 ES 模块。渲染与交互检查 {len(js['checks'])} 项。{browser_note}{scope}
- [清单](manifest.json)记录 F0 的 {len(checks)} 份清单共 {sum(checks.values())} 项、{len(guard['frontend'])} 个锁定前端、{len(guard['additional'])} 份附加清单、三个上游阶段各 {guard['knowledge_v4_1']['checked']} / {guard['prediction_v3_1']['checked']} / {guard['decision_v3']['checked']} 个文件及开工前 {len(before)} 个独立文件摘要。全部 `drift=[]`。

## 测试

{summary or '本次未提供 pytest 日志。'}
{('全仓失败项与开工前复现项相同，未修改旧验收断言。' if unchanged and failed else '')}
{chr(10).join('- `' + name + '`' for name in failed)}

{('既有阻塞涉及 P0 标准文件数量、P4 旧资料摘要、P11 旧基准路径及当前运行环境无法分配 MPS 张量。' if unchanged and failed else '')}
具体命令和解释见 [进度记录](../../../docs/progress.md)。未启动外部模型、审批或派工。
"""
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "wcag_contrast_audit.json", wcag)
    (out / "ui_audit_v3_report.md").write_text(re.sub(r"\n{3,}", "\n\n", report), encoding="utf-8")
    outputs = {k: sha256(out / k) for k in ("wcag_contrast_audit.json", "ui_audit_v3_report.md")}
    write_json(path, dict(phase="D", version="research_v3_ui", read_only=True, external_model_calls=0,
                          drift=[], protected=guard, code_sha256=code, outputs_sha256=outputs, aria=aria,
                          contrast_passed=wcag["passed"], numerical_reconciliation=numeric,
                          javascript=js, external_network=external, tests=tests,
                          baseline_failures_match=unchanged))
    print(path, sha256(path))


if __name__ == "__main__":
    main()
