"""Summarize measured P15/P16 comparisons, keeping evaluation cohorts separate."""
from collections import Counter, defaultdict
from csv import DictReader
import json
from pathlib import Path

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.artifact_paths import recorded_artifact
from pavement_knowledge.evaluation.research_support import read_jsonl, sha256_file, write_csv, write_json


def csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(DictReader(f))


def obj(path):
    return json.loads(path.read_text("utf-8"))


def fmt(x, digits=3):
    return f"{float(x):.{digits}f}" if x not in (None, "") else "N/A"


def main():
    root = find_project_root()
    base = root / "results/research"
    out15, out16 = base / "knowledge_fusion", base / "credibility_and_robustness"
    report15 = out15 / "report.md"
    run15 = obj(out15 / "run_status.json")
    methods15 = csv(out15 / "fusion_efficiency.csv")
    paired15 = csv(out15 / "paired_differences.csv")
    diff15 = next(r for r in paired15 if r["method_a"]=="E5-5" and r["method_b"]=="E5-3"
                  and r["task_category"]=="pooled_diagnostic" and r["metric"]=="complete_pass")
    e53 = next(r for r in methods15 if r["method"] == "E5-3")
    e55 = next(r for r in methods15 if r["method"] == "E5-5")
    p95_reduction = 1-float(e55["p95_ms"])/float(e53["p95_ms"])
    report15.write_text(f"""# P15 自适应融合与阶段验收

同底层的固定融合 E5-3 是路由对照。E5-4 只打开路由，E5-5 额外开启证据键合并和规则引文配额，E5-6 依次关闭 KG、案例、规则、DK。E5-2 保持旧知识融合逻辑并应用相同输出上限。E5-0 和 E5-1 只用于规范检索题。SQL 替代为探索性结果，等信息量证据见 P12 的 SQL/Cypher 专项。

本轮为已有开发分区的诊断运行，覆盖 {run15['questions']} 题、{run15['observations']} 条观察，执行错误 {run15['execution_errors']} 条。首轮 `U` 代理等级转换错误在 `previous_runs/run_001/` 保留。修正后仅以已判定等级计算理想排序，未判定和池外返回仍逐条计数。两个底层策略均采用 8 条规范、5 个案例、15 条路径及 6,000 字规范原文上限。P14 人工审核未完成，E5-3 至 E5-6 复用 Hybrid，P13 排序采用 E3-5。

| 方法 | 查询数 | 参考证据通过率 | P50 ms | P95 ms | 均值后端调用数 | 均值证据重复率 |
|---|---:|---:|---:|---:|---:|---:|
""" + "\n".join(f"| {r['method']} | {r['n']} | {fmt(r['complete_pass'])} | {fmt(r['p50_ms'],1)} | {fmt(r['p95_ms'],1)} | {fmt(r['backend_calls'],2)} | {fmt(r['duplicate_evidence_rate'])} |"
        for r in methods15) + f"""

E5-5 相比 E5-3 的配对参考证据通过率差为 {fmt(diff15['mean_diff'])}，95% 组级 Bootstrap 区间 [{fmt(diff15['ci_low'])}, {fmt(diff15['ci_high'])}]，有效配对 {diff15['n_paired']} 题、{diff15['groups']} 组。P95 相对变化按降低计算为 {p95_reduction:.1%}。该通过率仅衡量相应阶段参考证据命中及指定拒绝，不包含外部工程专家的案例适宜度评判。时延是串行轮换执行、查询向量预编码之后的热查询耗时。表中某方法若只在规范题上运行，其 P95 不与跨题型方法直接对比。

API 已通过旧默认回归、前件真/假/未知输入检查。只匹配单个明确比较且具有同范围观测来源的条件前件，复杂前件保持待核。开发题结果用于解释质量和代价。独立 RQ5 检验保持待补，发布默认策略为 `legacy`。

[逐题结果](routing_observations.jsonl) · [分题型指标](metrics_by_task.csv) · [配对差值](paired_differences.csv) · [效率表](fusion_efficiency.csv) · [冻结输入](final_manifest.json)

复现 `uv run --frozen python scripts/experiments/evaluate_fusion.py`。已有本地 `.venv` 可直接使用 `.venv/Scripts/python.exe`。
""", encoding="utf8")

    # P15 report can be assembled while the later replay is still running.
    if not (out16 / "run_status.json").exists():
        return
    run16 = obj(out16 / "run_status.json")
    inherited = read_jsonl(root / "data/benchmark/research/inherited_query_registry.jsonl")
    raw = read_jsonl(root / "data/benchmark/research/raw_cell_benchmark.jsonl")
    literal = read_jsonl(out16 / "raw_cell_observations.jsonl")
    robust = read_jsonl(out16 / "robustness_observations.jsonl")
    derived = read_jsonl(out16 / "derived_regression.jsonl")
    methods16 = csv(out16 / "fusion_efficiency.csv")
    paired16 = csv(out16 / "paired_differences.csv")
    split_counts = Counter(q["split"] for q in inherited + raw)
    category_counts = Counter(q["task_category"] for q in inherited + raw)
    split_groups = defaultdict(set)
    for q in inherited + raw:
        split_groups[q["group_id"]].add(q["split"])
    literal_good = sum(r["correct"] for r in literal)
    archived = obj(base / "provenance/inherited_artifact_hashes.json")
    differences = [p for p, sha in archived.items() if sha256_file(recorded_artifact(root, p)) != sha]
    write_json(out16 / "benchmark_inventory.json", dict(registered=len(raw)+len(inherited), inherited=len(inherited),
        raw_cell_supplement=len(raw), split_counts=dict(split_counts), category_counts=dict(category_counts),
        declared_cross_split_groups=sorted(g for g,s in split_groups.items() if len(s)>1),
        full_independent_multisource_test="BLOCKED", independently_read_literal_test=len(literal),
        inherited_artifact_hashes_checked=len(archived), inherited_artifact_changes=differences))
    names = sorted({str(r.get("expected")) for r in derived} | {str(r.get("actual")) for r in derived})
    dk_counts = Counter((str(r.get("expected")), str(r.get("actual"))) for r in derived)
    confusion = []
    for expected in names:
        for actual in names:
            confusion.append(dict(expected=expected, actual=actual, count=dk_counts[expected,actual]))
    write_csv(out16 / "dk_state_confusion.csv", confusion)
    dk_macro = []
    for state in names:
        if state == "None":
            continue
        hits = dk_counts[state,state]
        retrieved = sum(dk_counts[g,state] for g in names)
        gold = sum(dk_counts[state,p] for p in names)
        dk_macro.append(2*hits/(retrieved+gold) if retrieved+gold else 0.)
    diff16 = next(r for r in paired16 if r["method_a"]=="E5-5" and r["method_b"]=="E5-3"
                  and r["task_category"]=="pooled_diagnostic" and r["metric"]=="complete_pass")
    m16 = {row["method"]: row for row in methods16}
    v3, v5 = m16["E5-3"], m16["E5-5"]
    compound_manifest = obj(out16 / "compound_manifest.json")
    compound_stats = csv(out16 / "compound_comparison.csv")
    compound_n = sum(compound_manifest['signed_denominators'].values())
    compound_counts = {method: sum(int(row["branch_matches"]) for row in compound_stats if row["method"] == method)
                       for method in ("legacy", "fixed", "adaptive")}
    unsupported = sum(int(row["unsupported_confirmations"]) for row in compound_stats if row["method"] == "legacy")
    (out16 / "validation_report.md").write_text(f"""# P16 可信性验证

共登记 {len(inherited)+len(raw)} 道题，开发分区 {split_counts['dev']}、测试分区 {split_counts['test']}。登记表由 {len(inherited)} 道继承专项题和 {len(raw)} 道新原表核对题组成。继承题用于复跑已知口径，部分关系、规范、案例标签存在同源、分组重叠或代理限制。总体工程独立主比较等待重新封存和盲审。独立原表取值核查与六项受控鲁棒性实验已实际完成。

新题以 12 份只读 Excel 的原表单元格为事实依据。先核实年份、管养路段、方向、车道、两端桩号、路面类型和文件哈希，再封存参考，最后从确定性解析与 DuckDB 读回。排除已有题目标的 240 个公里组。{literal_good}/{len(literal)} 道测试题的单元格值或空白、来源及道路单元均匹配。其中单一事实 21/21，历史年度值 28/28，档案 PSSI 空白 21/21。档案空白核验不能替代冲突识别，冲突由独立的 T5 受控测试考察。结果限于相同粒度及字段的有明确定位记录。[逐题](raw_cell_observations.jsonl) · [封存清单](raw_cell_freeze.json)

继承分区融合回归为 {run16['questions']} 题、{run16['observations']} 条方法观察，执行错误 {run16['execution_errors']} 条。E5-3 和 E5-5 在 {diff16['n_paired']} 道可配对题上的证据通过率均为 {fmt(v5['complete_pass'])}，差为 {fmt(diff16['mean_diff'])}，95% 组级 Bootstrap 区间 [{fmt(diff16['ci_low'])}, {fmt(diff16['ci_high'])}]。热 P95 为 {fmt(v3['p95_ms'],1)} 和 {fmt(v5['p95_ms'],1)} ms，计时分母 {run16['questions']}。多跳评分只统计整条有序节点元组的匹配，P12 的 SQL 元组用于投影回归。案例采用代理等级，单列排名和未判定比例。派生知识在 {len(derived)} 道继承题上正确 {sum(r.get('correct',False) for r in derived)} 道，涵盖本次有参考的状态，Macro-F1 {fmt(sum(dk_macro)/len(dk_macro) if dk_macro else None)}。[融合逐题](observations.jsonl) · [效率表](fusion_efficiency.csv) · [配对差值](paired_differences.csv) · [派生混淆](dk_state_confusion.csv)

T1—T6 保存 {len(robust)} 条逐条观察。T4 首轮发现 2 条时间闸门漏拦，修正后时间专项 12/12。T2 遮蔽必要条件的提示召回 7/7。T5 保留矛盾双方来源，T6 在 6 个库外或缺失情景下保留判断。历史工程可用性不足，现有严格历史测试评价拒绝和时间过滤。见[鲁棒性报告](robustness_report.md)及[初次错例](robustness_t4_first_pass.json)。

复合条件专项使用 2 个可回读的 RDI 原表来源与受控假设，三种方法共记录 {compound_manifest['observations']} 条观察。固定和自适应策略的前件和对外结论均在 {compound_n} 个探针上匹配。直接运行的旧引擎基线匹配 {compound_counts['legacy']}/{compound_n}，未知前件有 {unsupported} 次确定性结论。显式条件在服务层保留为假设结论，原 E5-2 基线继续用于历史对照。[复合条件汇总](compound_comparison.csv) · [连续前件首轮错例](compound_chained_antecedent_first_pass.json)

工程完整性核对了接管快照中的 {len(archived)} 个旧产物，发现 {len(differences)} 个变化。P14 回归零越界并保留待审关系。旧 14 项接口与 Demo 资源回放见 P17，全量测试日志见 `../provenance/final_pytest.log`。预注册的工程相关性、规范引用语义正确率、全任务证据覆盖率/完整通过率、严格历史正样本准确率等仍需相应新证据才能正式验收。各项缺口列于 [blockers.md](blockers.md)。

复现 `uv run --frozen python scripts/experiments/audit_source_questions.py`、`uv run --frozen python scripts/experiments/validate_credibility.py`、`uv run --frozen python scripts/experiments/evaluate_robustness.py` 和 `uv run --frozen python scripts/experiments/validate_compound_reasoning.py`。先生成原表参考，再运行融合回归用于纳入文件哈希。版本校验与历史实验代码位置见 [P17 复现手册](../research_delivery/reproducibility.md)。
""", encoding="utf8")
    (out16 / "blockers.md").write_text("""# P16 正式验收待补材料

| 缺项 | 对结果的影响 | 可以继续使用的证据 |
|---|---|---|
| 盲审的案例工程相关性及足量可用候选 | 案例主观相关性、工程组召回的正式评价和评审一致性待补。50 个查询中 42 个候选池为空 | 原表代理排序、组去重和缺失敏感性 |
| 条款关系逐条人工审核、JTG 5210-2018 正本 OCR 与适用范围核查 | 原 701 条投影挂起，组合规范独立增益和跨标准冲突定性待补 | 已获得[交通运输部正本](../standard_retrieval/resumed/official_source/source_record.md)，版本范围门禁、P14 同题预算回归和人工待审包已交付 |
| 面向新题冻结的多源参考、冲突判定及规范近重复复核 | P11 规则标签与样本构造、P12 SQL 自身对照、P14 同主题与规则候选耦合均限制主张。正式 RQ5/RQ6 尚无完整独立集 | 源单元格独立取值、图谱投影一致性、已知题融合回归与受控扰动 |
| 可核实的历史归档、检测报告或施工日期及原始工况测量 | 严格历史工程正样本准确率、确切施工顺序和真实工况适用性不可计分 | 日期门禁、拒绝和规则边界实验 |

标签先由未见输出的审核者冻结，再执行候选系统主比较，报告有效分母和版本。测试接触后的修复结果按回归归档。
""", encoding="utf8")


if __name__ == "__main__":
    main()
