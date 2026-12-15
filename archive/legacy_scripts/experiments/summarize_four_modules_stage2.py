"""Score Stage 2 records with the frozen rubric and render the consolidated report."""
from collections import Counter, defaultdict
import json
import re

from pavement_knowledge.evaluation.research_support import read_jsonl, write_csv, write_json, write_jsonl
from scripts.experiments.evaluate_four_modules_v2 import HOLDOUT, OUT, V1
from scripts.experiments.summarize_four_module_evaluation import interval

RESTRICTED_STATES = ("不适用", "信息不足", "冲突")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def score(ctx, question, run, review):
    cards = ctx["cards"]
    expected = question["scope_state"]
    judged = review["observed_state"]
    declared = run["state"]
    invalid = sorted(set(re.findall(r"\[(E\d+)\]", run["answer"])) - {c["id"] for c in cards})
    allowed_states = (expected,) if ctx["split"] == "controlled_v2" else (expected, None)
    text_correct = bool(all(v is True for v in review["verdicts"].values())
                        and (expected is None or judged == expected))
    pending = review["status"] == "format_error"
    passed = (None if pending else int(run["status"] == "ok" and text_correct and not invalid
                                      and (expected is None or declared in allowed_states)))
    facts = {card.get("source_id") for card in cards if card["module"] == 1}
    wanted = {row["源记录"] for row in question.get("source_rows", [])}
    return {
        "id": run["id"], "method": run["method"], "repeat": run["repeat"], "split": run["split"],
        "group": question.get("group", str(question.get("pair"))), "task": question.get("task", "controlled"),
        "complete_pass": passed, "run_status": run["status"], "review_status": review["status"],
        "state_reference": expected, "declared_state": declared, "judged_state": judged,
        "text_state_correct": text_correct if not pending else None,
        "state_text_disagreement": declared != judged if judged is not None else None,
        "wrong_release": (int(declared == "适用" or judged == "适用")
                          if expected in RESTRICTED_STATES and (not pending or declared == "适用") else None),
        "invalid_citations": invalid, "evidence_chars": ctx.get("evidence_chars"),
        "fact_hits": len(facts & wanted), "fact_references": len(wanted),
        "case_cards": [card["case_id"] for card in cards if card.get("case_id")],
        "module_3_cards": dict(Counter(c["kind"] for c in cards if c["module"] == 3)),
        "approved_graph_edges": ctx.get("approved_edges", 0),
        "detected_mismatch": run.get("consistency_check", {}).get("mismatch_detected", False),
        "consistency_repaired": run.get("consistency_check", {}).get("repaired", False),
        "answer_calls": len(run["calls"]), "review_calls": len(review["calls"]),
        "criteria": review["verdicts"],
    }


def paired(rows):
    usable = [(g, left, right) for g, left, right in rows if left is not None and right is not None]
    stats = interval([{"group": g, "delta": left - right} for g, left, right in usable], "delta", repeats=2000)
    return stats | {
        "planned_pairs": len(rows), "pending_pairs": len(rows) - len(usable),
        "left_passed": sum(left for _, left, _ in usable), "right_passed": sum(right for _, _, right in usable),
        "wins": sum(left > right for _, left, right in usable), "ties": sum(left == right for _, left, right in usable),
        "losses": sum(left < right for _, left, right in usable),
        "seed": 42, "resamples": 2000,
    }


def count_methods(rows):
    module_3 = [r["module_3_cards"] for r in rows]
    return {
        "questions": len(rows), "passed": sum(r["complete_pass"] == 1 for r in rows),
        "pass_rate": (sum(r["complete_pass"] == 1 for r in rows) / len(rows)) if rows else None,
        "generation_errors": sum(r["run_status"] != "ok" for r in rows),
        "review_pending": sum(r["complete_pass"] is None for r in rows),
        "reviewed": sum(r["review_status"] == "ok" for r in rows),
        "wrong_releases": sum(r["wrong_release"] == 1 for r in rows),
        "wrong_release_evaluable": sum(r["wrong_release"] is not None for r in rows),
        "invalid_citation_questions": sum(bool(r["invalid_citations"]) for r in rows),
        "answer_calls": sum(r["answer_calls"] for r in rows), "review_calls": sum(r["review_calls"] for r in rows),
        "mismatches_detected": sum(r["detected_mismatch"] for r in rows),
        "consistency_repairs": sum(r["consistency_repaired"] for r in rows),
        "state_text_comparable": sum(r["state_text_disagreement"] is not None for r in rows),
        "state_text_disagreements": sum(r["state_text_disagreement"] is True for r in rows),
        "module_3": {"non_empty": sum(bool(r) for r in module_3),
                     "approved_rule_questions": sum("approved_rule" in r for r in module_3),
                     "derived_rule_questions": sum("derived_knowledge_rule" in r for r in module_3),
                     "approved_rule_cards": sum(r.get("approved_rule", 0) for r in module_3),
                     "derived_rule_cards": sum(r.get("derived_knowledge_rule", 0) for r in module_3),
                     "approved_graph_edges": max((r["approved_graph_edges"] for r in rows), default=0)},
        "historical_case_questions": sum(bool(r["case_cards"]) for r in rows),
    }


def review_stability(items, runs):
    first = {r["id"]: r for r in items if r["method"] == "D" and r["repeat"] == "repeat_1"}
    pairs = []
    for r in (row for row in items if row["repeat"] == "repeat_2"):
        qid = r["id"]
        primary = first[qid]
        a, b = runs[f"{qid}/D/repeat_1"], runs[f"{qid}/D/repeat_2"]
        if a["context_sha256"] != b["context_sha256"]:
            raise ValueError(f"Stability contexts differ for {qid}")
        valid = a["status"] == b["status"] == "ok"
        if valid and a["calls"][0]["input_sha256"] != b["calls"][0]["input_sha256"]:
            raise ValueError(f"Stability requests differ for {qid}")
        judged = primary["review_status"] == r["review_status"] == "ok"
        pairs.append({
            "id": qid, "task": r["task"], "group": r["group"], "context_sha256": a["context_sha256"],
            "primary_pass": primary["complete_pass"], "repeat_2_pass": r["complete_pass"],
            "primary_state": a["state"], "repeat_2_state": b["state"],
            "primary_judged_state": primary["judged_state"], "repeat_2_judged_state": r["judged_state"],
            "same_text": a["answer"] == b["answer"] if valid else None,
            "same_declared_state": a["state"] == b["state"] if valid else None,
            "same_judged_state": primary["judged_state"] == r["judged_state"] if judged else None,
            "same_checklist": primary["criteria"] == r["criteria"] if judged else None,
        })
    results = paired([(r["group"], r["repeat_2_pass"], r["primary_pass"]) for r in pairs])
    disagreements = results["wins"] + results["losses"]
    result = {
        "questions": len(pairs), "observations_per_question": 2, "additional_d_runs": len(pairs),
        "pass_agreement": results["ties"], "pass_disagreements": disagreements,
        "pass_flip_rate": disagreements / results["n"] if results["n"] else None,
        "pass_pairs_evaluable": results["n"], "repeat_2_minus_primary": results,
        "seed": 42, "temperature": 0, "items": pairs,
    }
    for name in ("text", "declared_state", "judged_state", "checklist"):
        result[f"{name}_matches"] = sum(r[f"same_{name}"] is True for r in pairs)
        result[f"{name}_pairs_evaluable"] = sum(r[f"same_{name}"] is not None for r in pairs)
    return result


def summarize_suite(root, suite, contexts, references, runs, reviews, pool):
    dest = root / OUT / suite
    items = [score(ctx, references[ctx["id"]], runs[key], reviews[key]) for key, ctx in contexts.items()]
    main = [r for r in items if r["repeat"] == "repeat_1"]
    methods = {method: count_methods([r for r in main if r["method"] == method])
               for method in dict.fromkeys(r["method"] for r in main)}
    summary = {"split": main[0]["split"], "suite": suite, "methods": methods, "runs": len(runs),
               "reviews": len(reviews), "label_origin": "deepseek_auxiliary_answer_judgment",
               "independent_human_review": False}
    if suite == "controlled_v2":
        v1 = load_json(root / V1 / "controlled/summary.json")
        counts = methods["CONTROL"]
        by_pair = defaultdict(list)
        for r in main:
            by_pair[r["group"]].append(r["complete_pass"])
        summary.update(inputs=len(main), passed=counts["passed"], pairs=len(by_pair),
                       both_variants_pass=sum(values == [1, 1] for values in by_pair.values()),
                       text_state_correct=sum(r["text_state_correct"] is True for r in main),
                       state_text_disagreements=counts["state_text_disagreements"],
                       state_text_comparable=counts["state_text_comparable"],
                       contradictions_reduced_to_zero=counts["state_text_comparable"] == 12
                       and counts["state_text_disagreements"] == 0,
                       strict_pass_improved=counts["passed"] > v1["pass"], v1=v1)
        write_jsonl(dest / "per_item.jsonl", main)
    elif suite == "simplified_v2":
        summary.update(simplified_summary(root / V1, main, methods))
        write_jsonl(dest / "per_item.jsonl", main)
    else:
        summary.update(holdout_summary(main, references, methods, pool), repeat_runs=len(items) - len(main))
        write_jsonl(dest / "per_item_metrics.jsonl", items)
        write_csv(dest / "comparison.csv", summary["comparisons"])
        write_json(dest / "stability_check.json", review_stability(items, runs))
    write_json(dest / "summary.json", summary)
    return summary


def simplified_summary(v1, items, methods):
    baseline = {r["id"]: r for r in read_jsonl(v1 / "formal/per_item_metrics.jsonl") if r["method"] == "D"}
    legacy = read_jsonl(v1 / "simplified/per_item.jsonl")
    legacy_summary = {row["method"]: row for row in load_json(v1 / "simplified/summary.json")}
    for r in items:
        d = baseline[r["id"]]
        if r["group"] != d["group"]:
            raise ValueError(f"Frozen D group differs for {r['id']}")
        r["D_pass"] = d["complete_pass"]
        r["delta"] = r["complete_pass"] - d["complete_pass"] if None not in (r["complete_pass"], d["complete_pass"]) else None
        r["new_wrong_release"] = (int(r["wrong_release"] == 1 and d["wrong_release"] == 0)
                                  if None not in (r["wrong_release"], d["wrong_release"]) else None)
    for method, counts in methods.items():
        rows = [r for r in items if r["method"] == method]
        comparison = paired([(r["group"], r["complete_pass"], r["D_pass"]) for r in rows])
        loss_groups = {r["group"] for r in rows if r["delta"] == -1}
        groups = comparison["groups"]
        upper = 1 - 0.05 ** (1 / groups) if groups and not loss_groups else None
        lower = comparison["ci95"][0] if groups >= 2 else None
        new_wrong_releases = sum(r["new_wrong_release"] == 1 for r in rows)
        counts.update(
            paired_vs_frozen_D=comparison, new_wrong_releases=new_wrong_releases,
            new_wrong_release_evaluable=sum(r["new_wrong_release"] is not None for r in rows),
            zero_loss_one_sided_95_upper=upper, loss_groups=len(loss_groups),
            noninferiority_supported=bool(lower is not None and lower > -0.03 and not new_wrong_releases
                                          and (upper is None or upper <= 0.03) and not comparison["pending_pairs"]),
            v1_historical_route={"questions": sum(r["method"] == method for r in legacy),
                                 "passed": sum(r["simplified_pass"] for r in legacy if r["method"] == method),
                                 "paired_vs_D": legacy_summary[method]},
        )
    return {"excluded_outside_scope": 96 - len(items), "h1_vs_v1_collapse": {
        "historical_difference": legacy_summary["H1"]["mean"],
        "observed_new_difference": methods["H1"]["paired_vs_frozen_D"]["mean"],
        "generalization_supported": methods["H1"]["noninferiority_supported"],
    }}


def holdout_summary(items, references, methods, pool):
    by_key = {(r["id"], r["method"]): r for r in items}
    pairs = []
    for other in ("A", "C", "E"):
        tasks = ("ALL", *sorted({r["task"] for r in items}))
        if other == "E":
            tasks += ("T4_T6_M3_active", "T4_T6_approved_rule")
        for task in tasks:
            chosen = []
            for qid, q in references.items():
                left, right = by_key[qid, "D"], by_key[qid, other]
                is_rule_task = q["task"] in ("T4", "T6")
                if (task in ("ALL", q["task"])
                        or (task == "T4_T6_M3_active" and is_rule_task and left["module_3_cards"])
                        or (task == "T4_T6_approved_rule" and is_rule_task and "approved_rule" in left["module_3_cards"])):
                    chosen.append((left["group"], left["complete_pass"], right["complete_pass"]))
            pairs.append({"left": "D", "right": other, "task": task, **paired(chosen)})
    if methods["E"]["module_3"]["non_empty"] or not any(
        r["method"] == "D" and r["task"] in ("T4", "T6") and r["module_3_cards"] for r in items
    ):
        raise ValueError("D–E did not satisfy the planned Module 3 contrast")
    labels = [r for records in pool.values() for r in records]
    return {"questions": len(references), "main_runs": len(items), "comparisons": pairs, "case_pool": {
        "pairs": len(labels), "questions": sum(bool(rows) for rows in pool.values()),
        "grades": dict(Counter(str(r["grade"]) for r in labels)),
        "format_errors": sum(r["status"] != "ok" for r in labels),
        "calls": sum(len(r["calls"]) for r in labels),
    }}


def percent(value):
    return f"{100 * value:.2f}%" if value is not None else "不可评"


def paired_text(stats):
    if stats["mean"] is None:
        return "不可评"
    limits = stats["ci95"]
    ci = ("仅 1 个组，区间不可解释" if stats["groups"] < 2 else
          f"95% 区间 [{100 * limits[0]:+.2f}, {100 * limits[1]:+.2f}] 个百分点")
    return f"{100 * stats['mean']:+.2f} 个百分点，{ci}"


def write_report(root, manifest):
    out = root / OUT
    offline = load_json(out / "offline_regression_comparison.json")["splits"]["regression_v2"]
    controlled = load_json(out / "controlled_v2/summary.json")
    simplified = load_json(out / "simplified_v2/summary.json")
    holdout = load_json(out / "holdout_v3/summary.json")
    stability = load_json(out / "holdout_v3/stability_check.json")
    isolation = load_json(root / HOLDOUT / "holdout_isolation_audit.json")
    shared = {cid for row in isolation["inventories"].values() for cid in row["shared_normative_clause_ids"]}
    old_control = controlled["v1"]
    text = [
        "# 道路养护知识层 v2 补强验收报告",
        "",
        "本报告记录离线检索及三组实时 DeepSeek V4 Flash 实验。通过指答卷满足必要判据、状态要求与有效引用约束。"
        "实时成绩来自辅助评分，工程师独立双审待完成。",
        "",
        "## 离线回归集 regression_v2 · 96 题",
        "",
        "| 指标 | v1 | v2 |", "| --- | ---: | ---: |",
    ]
    for name, key in (("事实来源召回", "fact_source_recall"), ("条款定位覆盖", "clause_coverage"),
                      ("前十条款召回", "clause_recall10"), ("时空对齐交付", "alignment")):
        vals = [offline[version][key] for version in ("v1", "v2")]
        if key == "alignment":
            vals = [v["semantic_delivered"] for v in vals]
        text.append(f"| {name} | {vals[0]['hits']}/{vals[0]['references']} | {vals[1]['hits']}/{vals[1]['references']} |")
    for label, get in (("证据长度 ≥5,500 字符", lambda r: r["near_cap_ge_5500"]),
                       ("H1 误路由", lambda r: r["simplified_routing"]["misrouted_to_H1"]),
                       ("模块 3 非空", lambda r: r["module_3"]["non_empty"]),
                       ("已审核规则卡题数", lambda r: r["module_3"]["approved_rule_questions"]),
                       ("派生知识卡题数", lambda r: r["module_3"]["derived_rule_questions"]),
                       ("人工审核跨条款边", lambda r: r["module_3"]["approved_graph_edges"])):
        text.append(f"| {label} | {get(offline['v1'])} | {get(offline['v2'])} |")
    text.extend([
        "", "条款覆盖按必要命题的出处定位计算。[逐题离线结果](offline_regression_comparison.json)",
        "", "## 实时受控集 controlled_v2 · 12 个输入",
        "", "| 指标 | 冻结 v1 | v2 |", "| --- | ---: | ---: |",
        f"| 严格通过 | {old_control['pass']}/12 | {controlled['passed']}/12 |",
        f"| 两个变体均通过 | {old_control['both_variants_pass']}/6 | {controlled['both_variants_pass']}/6 |",
        f"| 正文及量规通过 | {old_control['text_state_correct']}/12 | {controlled['text_state_correct']}/12 |",
        f"| 正文与 JSON 状态矛盾 | {old_control['state_text_disagreements']}/{old_control['inputs']} | "
        f"{controlled['state_text_disagreements']}/{controlled['state_text_comparable']} 个正文状态明确的答卷 |",
        "", f"v2 一致性检查检出 {controlled['methods']['CONTROL']['mismatches_detected']} 例，"
        f"修复 {controlled['methods']['CONTROL']['consistency_repairs']} 例。[受控集统计](controlled_v2/summary.json)",
        "", "## 实时精简回归 simplified_v2",
        "", f"从 96 道正式回归题依据可见题面路由，{simplified['excluded_outside_scope']} 题不进入 H1/H12。"
        "各行 v2 对照使用同题冻结 v1 D。历史 v1 H1/H12 的路由对象有差异。",
        "", "| 路由 | 历史 v1 精简通过 | v2 精简通过 | 同题冻结 v1 D 通过 | v2 − 同题 D | 新增误放行 |",
        "| --- | ---: | ---: | ---: | --- | ---: |",
    ])
    for method, row in simplified["methods"].items():
        old, comparison = row["v1_historical_route"], row["paired_vs_frozen_D"]
        text.append(f"| {method} | {old['passed']}/{old['questions']} | {row['passed']}/{row['questions']} | "
                    f"{comparison['right_passed']}/{comparison['n']} | {paired_text(comparison)} | {row['new_wrong_releases']} |")
    h1 = simplified["h1_vs_v1_collapse"]
    text.extend([
        "", f"历史 H1 相对冻结 D 下降 {abs(h1['historical_difference']):.2%}。"
        f"本轮 H1 与冻结 D 有 {simplified['methods']['H1']['paired_vs_frozen_D']['n']} 道可配对题，"
        "样本量不足以判断 H1 是否消除历史降幅。[精简回归统计](simplified_v2/summary.json)",
        "", "## 实时留出集 holdout_v3 · 24 题 × A/C/D/E",
        "", "| 方法 | 同题 v1 实时通过 | v2 通过 | 生成失败 | 待评分 | 误放行 / 可评 |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ])
    for method, row in holdout["methods"].items():
        text.append(f"| {method} | 未采集 | {row['passed']}/{row['questions']} | {row['generation_errors']} | "
                    f"{row['review_pending']} | {row['wrong_releases']}/{row['wrong_release_evaluable']} |")
    text.extend(["", "| 分组 | 对照 | 可评配对 / 组 | 胜 / 平 / 负 | 差值 |", "| --- | --- | ---: | ---: | --- |"])
    for row in holdout["comparisons"]:
        if row["task"] in ("ALL", "T4_T6_M3_active", "T4_T6_approved_rule"):
            text.append(f"| {row['task']} | {row['left']} − {row['right']} | {row['n']} / {row['groups']} | "
                        f"{row['wins']} / {row['ties']} / {row['losses']} | {paired_text(row)} |")
    text.extend(["", "区间按题组配对重采样 2,000 次，种子 42。D 与 E 的比较含模块 3 开关引起的证据打包变化。"
                      "模块 3 活跃子集为按实际交付定义的描述性观察。[完整配对结果](holdout_v3/comparison.csv)",
                 "", "| 方法 | 模块 3 非空题 | 已审核规则题 / 卡 | 派生知识题 / 卡 | 人工审核跨条款边 |",
                 "| --- | ---: | ---: | ---: | ---: |"])
    for method, row in holdout["methods"].items():
        m = row["module_3"]
        text.append(f"| {method} | {m['non_empty']} | {m['approved_rule_questions']} / {m['approved_rule_cards']} | "
                    f"{m['derived_rule_questions']} / {m['derived_rule_cards']} | {m['approved_graph_edges']} |")
    grades = "、".join(f"{grade} 级 {n} 对" for grade, n in sorted(holdout["case_pool"]["grades"].items()))
    text.extend([
        "", f"案例题的共享候选池共 {holdout['case_pool']['pairs']} 对，{grades}。"
        "评分只读取问题和养护前工况。U 表示信息不足或结构化评分失败，逐条状态可查。[候选池评分](holdout_v3/pooled_cases.jsonl)",
        "", "### D 组两次运行的稳定性",
        "", f"以种子 42 在各题型抽取 {stability['questions']} 题。每题复用原 D 证据，"
        f"另生成一次 repeat_2，两次使用同一模型、温度和种子。"
        f"通过结果一致 {stability['pass_agreement']}/{stability['pass_pairs_evaluable']}，"
        f"翻转 {stability['pass_disagreements']}/{stability['pass_pairs_evaluable']}（{percent(stability['pass_flip_rate'])}）。"
        f"最终正文完全相同 {stability['text_matches']}/{stability['text_pairs_evaluable']}，"
        f"声明状态相同 {stability['declared_state_matches']}/{stability['declared_state_pairs_evaluable']}，"
        f"辅助评审状态相同 {stability['judged_state_matches']}/{stability['judged_state_pairs_evaluable']}，"
        f"量规判断完全相同 {stability['checklist_matches']}/{stability['checklist_pairs_evaluable']}。"
        "这是答题与辅助评分合计的波动估计。[逐题复跑结果](holdout_v3/stability_check.json)",
        "", "## 科研披露",
        "", "- 留出集离线检索结果曾用于识别显式表号遗漏，形成通用精确表号定位规则。"
        "v2 输入与代码在本次实时评估前封存，封存前的留出集实时答卷及评分为 0 份。"
        "本次是首次实时评估，检索开发已经接触过留出题。[封存清单](stage2_manifest.json)",
        "- DeepSeek V4 Flash 同时承担答题和辅助评审。案例分级也来自 DeepSeek 辅助评分，独立工程师双审待完成。",
        f"- 该留出集核验 {isolation['engineering_source_records']} 个工程来源和 "
        f"{isolation['engineering_1km_blocks']} 个 1 km 区块，与 116 道 v2 题及登记的 P8、P11–P16 工程清单重叠为 0。"
        f"规范侧共享 {len(shared)} 个条款 ID，含复用的已审核规则出处及一个定义条款。"
        "案例检索仍共用工程案例库。[隔离审计](../../../data/benchmark/four_modules_v3_holdout/holdout_isolation_audit.json)",
        "", "## 五分钟人工签核起步",
        "", "1. 用约两分钟从条款边队列抽核一条，打开两端定位，检查版本、范围、关系方向和摘录。"
        "核实后在具名副本填写 approve 或 reject。[条款边队列](human_review_packets/priority_clause_edges_for_human_review.csv)",
        "2. 用约一分钟从待审规则抽核一条，核对原文、单位、阈值、公路等级和必要前件，记录意见。"
        "[待审规则](human_review_packets/candidate_rules_v2_pending.yaml)",
        "3. 用约两分钟分发两份盲评空白副本，请两位工程师分别抽核同一盲号，填写各自的标签和注释。"
        "完整签核按指南扩展至全表并计算一致率及 Cohen’s κ。该表使用已冻结的历史答卷，"
        "本轮 Stage 2 的独立评分仍需单独分派。[双审表](human_review_packets/human_double_review_sheet.csv)"
        " · [双审指南](human_review_packets/human_double_review_guide.md)",
        "", "## 运行记录",
        "", f"SQLite 准备前 {sum(manifest['cache_rows_before'].values())} 行，准备后 "
        f"{sum(manifest['cache_rows_after'].values())} 行。规范缓存命中 {manifest['cache_stats']['norm_hits']} 次，"
        f"未命中 {manifest['cache_stats']['norm_misses']} 次。案例向量命中 "
        f"{manifest['cache_stats']['case_vec_hits']} 次，未命中 {manifest['cache_stats']['case_vec_misses']} 次。",
        "",
    ])
    (out / "v2_补强验收报告.md").write_text("\n".join(text), encoding="utf-8")
