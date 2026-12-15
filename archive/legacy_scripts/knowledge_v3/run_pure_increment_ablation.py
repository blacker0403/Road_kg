"""Pairwise append-only and native 6,000-character knowledge delivery, plus the D1 supply audit."""
from collections import Counter, defaultdict
import json
import os
import re
import sys

import duckdb

from pavement_knowledge.evaluation.four_module import visible_request
from pavement_knowledge.knowledge_v3 import CONFIG, ROOT, SNAPSHOT, encode, read_jsonl
from pavement_knowledge.knowledge_v3.evaluator_v3 import OfflineEvaluatorV3
from pavement_knowledge.knowledge_v3.evidence_packer_v3 import pack_evidence_v3
from pavement_knowledge.knowledge_v3.experiments import (
    BENCH, CASES, COHORTS, DB, NEW, OUT, guard, hashes, load_new, read_csv, write_csv, write_json,
)
from pavement_knowledge.knowledge_v3.normative_snapshot_v3 import digest
from pavement_knowledge.retrieval.case_rankers import filter_eligible_case_candidates, run_case_ranker
from pavement_knowledge.retrieval.similarity import compare
from pavement_knowledge.retrieval.structured import rows

BUDGET = 6000
P13 = BENCH / "route_a/p13_case_queries.jsonl"
LABELS = ROOT / "results/research/case_retrieval/relevance_labels.jsonl"
REVIEW = BENCH / "four_modules_v2/reviewer"
GRAPH = OUT / "graph_ablation_g0_g3.csv"
ABLATION = OUT / "pure_increment_vs_budget_ablation.csv"
FUNNEL = OUT / "case_supply_funnel.csv"
REPORT = OUT / "knowledge_v3_experiment_report.md"


def cases_and_labels(core):
    cases = core.cases
    with duckdb.connect(str(DB), read_only=True) as db:
        grades = dict(db.execute("select case_id, case_quality_grade from maintenance_cases").fetchall())
    if grades != {k: c["case_quality_grade"] for k, c in cases.items()} or len(cases) != len(read_jsonl(CASES)):
        raise ValueError("Case JSONL and DuckDB disagree")
    cards = {r["候选代号"]: r["案例ID"] for r in read_jsonl(REVIEW / "case_sources.jsonl")}
    labels = defaultdict(dict)
    for r in read_jsonl(REVIEW / "case_ratings.jsonl"):
        if isinstance(r["grade"], int):
            labels[r["id"]][cards[r["card"]]] = r["grade"]
    for r in read_jsonl(LABELS):
        if isinstance(r["proxy_grade"], int):
            labels[r["query_id"]][r["candidate_case_id"]] = r["proxy_grade"]
    return cards, labels


def funnel_row(core, cohort, qid, query, text, cutoff, mode, level, cross, labels, profile=None):
    cases = list(core.cases.values())
    policy = core.settings["case_policy"]
    eligible, skipped = filter_eligible_case_candidates(query, cases, policy, level=level, cutoff=cutoff,
                                                        mode=mode, cross_road=cross)
    key = "decision_time_retrieval_features" if mode == "strict_as_of" else "retrospective_pre_state_features"
    supported = {}
    for c in eligible:
        comp = compare(query[key], c[key], core.settings, {})
        if comp["similarity"] is not None and comp["coverage"] >= policy["minimum_coverage"]:
            supported[c["case_id"]] = c["case_group_id"]
    ranked, _, inferred = run_case_ranker("E3-5", query, cases, core.settings, core.profiles, {}, query_text=text,
                                          level=level, cutoff=cutoff, mode=mode, cross_road=cross, limit=5)
    top = [x["case_id"] for x in ranked]
    if not set(top) <= supported.keys() or bool(top) != bool(supported):
        raise ValueError("Ranker and funnel diverged")
    judged = {cid: labels[cid] for cid in supported if cid in labels}
    positive = {cid for cid, grade in judged.items() if grade >= 2}
    rankable = bool(positive) and any(supported[a] != supported[b] and judged[a] != judged[b]
                                       for a in positive for b in judged)
    grades = Counter(c["case_quality_grade"] for c in cases)
    quality = sum(grades[g] for g in policy["allowed_grades"])
    same_level = len(cases) - skipped.get("level_or_grade", 0)
    isolated = same_level - skipped.get("self_or_related_group", 0)
    temporal = isolated - skipped.get("later_case", 0) - skipped.get("unavailable_at_cutoff", 0)
    return dict(cohort=cohort, query_id=qid, archetype=profile or inferred, level=level, mode=mode, cutoff=cutoff,
                cross_road=int(cross), total_cases=len(cases), grade_A=grades["A"], grade_B=grades["B"],
                grade_C=grades["C"], grade_D=grades["D"], quality_grade_filter=quality,
                same_level=same_level, exclude_same_parent_group_block=isolated, temporal_cutoff=temporal,
                compatible=len(eligible), comparability_support=len(supported), distinct_groups=len(set(supported.values())),
                candidate_available=int(bool(supported)),
                label_origin={"P13": "raw_workbook_proxy_rubric", "regression": "single_ai_seed",
                              "holdout": "unlabeled"}[cohort],
                judged_candidates=len(judged), supported_positive=len(positive),
                relevant_hit_denominator=int(bool(positive)), relevant_hit_at_5=int(bool(set(top) & positive)) if positive else None,
                ranking_denominator=int(rankable), expert_ranking_denominator=0, top5=top, skipped=skipped)


def case_features(result, public):
    data, target = result["engineering_facts"], result["target"]
    current = [i for i in data["inspection_history"] if i["evaluation_year"] == target["year"]
               and i["confidence_status"] == "verified_lane_unit"]
    features = dict(public)
    for i in current:
        if i["source_table_type"] == "PQI":
            features.update({"pre_"+k: i[k] for k in ("pci_standard", "rqi", "rdi", "sri", "pavement_type")})
        elif i["source_table_type"].endswith("PCI"):
            features["pre_distress_observation_status"] = i["distress_observation_status"]
    for field in ("structure_category", "base_category"):
        values = {s[field] for s in data["structures"] if s[field]}
        if len(values) == 1:
            features["pre_"+field] = values.pop()
    ids = {r["inspection_id"] for r in current}
    features["pre_distress_items"] = [{k: d[k] for k in ("distress_code", "severity", "unit", "measured_value")}
        for d in data["distress"] if d["inspection_id"] in ids and d["measured_value"] is not None
        and not d["is_patch_trace"] and d["severity"] and d["unit"]]
    return {k: v for k, v in features.items() if v is not None}


def questions(cards):
    for cohort, folder, split in COHORTS:
        source = BENCH / folder
        review = {q["id"]: q for q in read_jsonl(source / "reviewer/cases.jsonl")}
        for item in read_jsonl(source / f"answerer/{split}.jsonl"):
            q = review[item["id"]]
            assert item["question"] == q["question"]
            # One reference group per numbered provision. A table and body with the same number are alternatives.
            groups = []
            for c in q["clauses"]:
                if c["判分角色"] == "背景":
                    continue
                for number in c["条款"]:
                    suffix = "_" + number.replace("表", "").replace(".", "_").replace("-", "_")
                    matches = [cid for cid in c["索引ID"] if cid.endswith(suffix)]
                    groups.append(matches or c["索引ID"])
            if q["time_mode"] == "strict_as_of":
                groups.append(["time_unavailable"])
            else:
                groups.extend([[s["源记录"]] for s in q["source_rows"]])
            groups.extend([[rid] for rid in q.get("approved_rule_ids", [])])
            if q.get("seed_positive_cards"):
                groups.append([cards[c] for c in q["seed_positive_cards"]])
            yield cohort, item["id"], item["question"], {}, groups
    for q in load_new():
        groups = q["required_groups"] + [[x] for x in q.get("engineering_source_ids", []) + q.get("required_rule_ids", [])]
        yield "knowledge_v3_unexposed", q["query_id"], q["question"], q.get("request", {}), groups


def repack(result):
    return pack_evidence_v3(data=result["engineering_facts"], target=result["target"],
        rule_trace=result["rule_trace"], derived_assertions=result["derived_assertions"],
        conflicts=result["conflicts"], missingness=result["missing_information"],
        clauses=result["clauses"] + result["graph"]["neighbors"], retrieved_cases=result["cases"], char_budget=BUDGET)


def signature(card):
    return digest(encode({k: v for k, v in card.items() if k != "id"}))


def lock_modules(results):
    # A supplies the same normative seeds to all arms. E supplies facts and cases.
    modules = {1: [], 2: results["A"]["evidence"]["cards"], 3: [], 4: []}
    for c in results["E"]["evidence"]["cards"]:
        if c["kind"] != "normative_clause":
            modules[4 if c["kind"] == "historical_case" else 1].append(c)
    # Only D's extra reasoning cards and traversed neighbors may enter module 3.
    common = Counter(signature(c) for c in results["E"]["evidence"]["cards"])
    for c in results["D"]["evidence"]["cards"]:
        key = signature(c)
        if common[key]:
            common[key] -= 1
        else:
            modules[3].append(c)
    if any(common.values()):
        raise ValueError("D changed an E card before packing")
    for m, cards in modules.items():
        modules[m] = [dict(c, id=f"M{m}.{i}.{c['candidate_id']}") for i, c in enumerate(cards, 1)]
    return modules


def coverage(cards, groups):
    keys = set()
    for c in cards:
        if c["kind"] in ("rule", "historical_case"):
            keys.add(c["candidate_id"])
        elif c["kind"] == "normative_clause":
            keys.add(c["clause_id"])
        elif c["kind"] == "missingness":
            keys.add(c["state"])
        elif c["kind"] in ("inspection_history", "traffic", "structures", "maintenance_history"):
            keys.add(c["source_id"])
    return {"|".join(sorted(g)) for g in groups if keys.intersection(g)}


def delivery_rows(cohort, qid, groups, results):
    modules = lock_modules(results)
    required = sorted({"|".join(sorted(g)) for g in groups})
    pure, fixed = {}, {}
    for method, order in (("A", (2,)), ("C", (2, 1, 3)), ("E", (2, 1, 4)), ("D", (2, 1, 3, 4))):
        pure[method] = [c for m in order for c in modules[m]]
        fixed[method] = repack(results[method])
    # D cannot have C and E as literal prefixes at once. Preserve both counterfactual orderings.
    pure["D_after_E"] = pure["E"] + modules[3]
    for design, packs in (("pure_increment", pure), ("fixed_budget", fixed)):
        for variant, pack in packs.items():
            method = variant[0]
            base = {"A": None, "C": "A", "E": "A", "D": "C", "D_after_E": "E"}[variant]
            is_pure = design == "pure_increment"
            cards = pack if is_pure else pack["cards"]
            prev = packs.get(base, [])
            before = coverage(prev if is_pure or not base else prev["cards"], groups)
            hits = coverage(cards, groups)
            unlimited = coverage(results[method]["evidence"]["cards"], groups)
            e_hits = coverage(pure["E"] if is_pure else fixed["E"]["cards"], groups)
            yield dict(cohort=cohort, query_id=qid, design=design, method=method, variant=variant,
                base_method=base, budget=None if is_pure else BUDGET, used_chars=sum(len(c["text"]) for c in cards),
                card_ids=[c["id"] for c in cards], candidate_ids=[c["candidate_id"] for c in cards],
                card_hashes=[digest(encode(c)) for c in cards], dropped_due_to_budget=[] if is_pure else pack["dropped_due_to_budget"],
                required_groups=required, required_count=len(required), delivered_required=sorted(hits), hits=len(hits),
                recall=len(hits)/len(required) if required else None, complete_pass=int(len(hits)==len(required)) if required else None,
                new_required_evidence=sorted(hits-before) if base else [], lost_required_evidence=sorted(before-hits),
                required_evidence_delta=len(hits)-len(before) if base else None,
                budget_lost_required=[] if is_pure else sorted(unlimited-hits),
                delta_vs_pure=len(hits)-len(coverage(pure[method], groups)),
                delta_vs_E=len(hits)-len(e_hits) if method == "D" else None,
                gained_vs_E=sorted(hits-e_hits) if method == "D" else [],
                lost_vs_E=sorted(e_hits-hits) if method == "D" else [],
                case_cards=sum(c["kind"] == "historical_case" for c in cards))


def experiment():
    evaluator = OfflineEvaluatorV3()
    core = evaluator.core
    cards, labels = cases_and_labels(core)
    with duckdb.connect(str(DB), read_only=True) as db:
        routes = rows(db, "select * from routes order by route_id")
    audit, delivery = [], []
    for q in read_jsonl(P13):
        case = core.cases[q["case_id"]]
        cutoff = min(q["as_of_date"], f'{case["retrospective_pre_state_features"]["decision_cutoff_year"]}-12-31')
        audit.append(funnel_row(core, "P13", q["query_id"], case, q["query_text"], cutoff, q["knowledge_time_mode"],
                                q["case_level"], q["cross_road"], labels[q["query_id"]], q["query_task_profile"]))
    for cohort, qid, text, params, groups in questions(cards):
        visible = visible_request(text, routes, core.taxonomy, core.concepts)
        mode = "strict_as_of" if visible["strict"] else "retrospective"
        request = dict(text=text, use_v2_index=True, use_reranker=False, privacy_mode="strict_local", limit=5,
                       clause_expansion_enabled=True, hops=2, char_budget=10**8, knowledge_time_mode=mode,
                       as_of_date=visible["cutoff"]) | params
        needs_cases = visible["needs_cases"] or re.search("可比工程|历史工程|其他路基", text)
        if needs_cases:
            facts = evaluator.execute(request, method="H1")
            features = case_features(facts, visible["public_features"])
            request.update(features=features, cross_road="跨路段" in text)
        results = {m: evaluator.execute(request, method=m) for m in "ACDE"}
        if any(r["cloud_calls"] or r["status"] != "ok" or r["evidence"]["dropped_due_to_budget"] for r in results.values()):
            raise RuntimeError(qid)
        if needs_cases:
            query = dict(retrospective_pre_state_features=features, decision_time_retrieval_features=features)
            row = funnel_row(core, cohort, qid, query, text, results["D"]["temporal_context"]["effective_as_of_date"],
                             mode, "unit_subcase", request["cross_road"], labels[qid])
            if row["top5"] != [c["case_id"] for c in results["D"]["cases"]]:
                raise ValueError(f"Case replay mismatch {qid}")
            audit.append(row)
        delivery.extend(delivery_rows(cohort, qid, groups, results))
    strata = defaultdict(list)
    for row in audit:
        strata[row["cohort"], row["archetype"], row["level"], row["mode"]].append(row)
    for group in strata.values():
        for row in group:
            row.update(stratum_n=len(group), candidate_availability_rate=sum(r["candidate_available"] for r in group)/len(group),
                       stratum_hit_n=sum(r["relevant_hit_denominator"] for r in group),
                       stratum_rank_n=sum(r["ranking_denominator"] for r in group))
    write_csv(ABLATION, delivery)
    write_csv(FUNNEL, audit)
    return delivery, audit


def report(delivery, audit):
    graph = read_csv(GRAPH)
    inventory = json.loads((NEW / "provenance_audit.json").read_text())
    counts = json.loads((NEW / "manifest.json").read_text())["counts"]
    def rate(x):
        return f"{float(x):.1%}" if x not in ("", None) else "—"

    def total(items, field):
        return sum(r[field] or 0 for r in items)

    def signed(n):
        return f"{n:+d}" if n else "0"

    lines = ["# 知识层受控消融与案例供给审计", "",
        "## 研究设计与题源隔离", "",
        f"本轮采用本地冻结快照，零外部模型调用。旧正式题 96 道、已接触留出题 24 道均作为回归材料。"
        f"新建 {sum(counts.values())} 道题，其中同车道跨年相邻路段题 {counts['multi_segment_alignment']} 道、"
        f"跨条款题 {counts['multi_clause']} 道、WP1 组合题 {counts['wp1_multi_clause']} 道、"
        f"跨阶段题 {counts['stage_difference']} 道、合成逻辑对照 {counts['synthetic_scope_control']} 道。", "",
        "对照旧两册、开发题、案例来源、P8—P16 题库与清单、P14 题源表。工程区块按路线和半开桩号区间划分，"
        "跨方向、跨车道排除。历史排除集还保守纳入同格式的分析分组编号，计数不代表实际里程。工程来源按 SREC 原表行去重，同一工作簿的其他行可以复用。", "",
        "| 核查对象 | 历史集合 | 新题集合 | 交集 |", "|---|---:|---:|---:|"]
    for key, name in (("segment_ids", "路段单元"), ("spatial_1km_blocks", "1 km 区块"),
                      ("engineering_source_ids", "工程来源行")):
        lines.append(f"| {name} | {inventory['legacy_counts'][key]} | {len(inventory['new'][key])} | {len(inventory['overlap'][key])} |")
    lines += ["", "仅对新题目标工程记录主张上述隔离。查询背景、标准、规则和已审核边属于共享材料。"
              "新规范题依据条文设计，用于机制检验，未做独立语义近重复审查。本轮运行后新题已经曝光。", "",
              "## G0—G3 等信息图扩展", "",
              "四组共用 v3 条款库、领域 BM25 前 3 个条款种子与同一组平面规则，按版本、时间和适用范围过滤。"
              "G0 不扩展，G1 启用 REFERENCES，G2 再启用 REQUIRES、EXCLUDES、DEFINES，最多两跳。"
              "G3 在交付条款上按工法、有效期、道路等级、路面类型、阶段及指标口径推导冲突。"
              "42 条审核边中 6 条是双向阈值差异，不能直接当作矛盾。只统计条款 ID 的交付，未核全文作答。", ""]
    for cohort in ("P14_dev", "P14_test", "knowledge_v3_unexposed"):
        subset = [r for r in graph if r["cohort"] == cohort and r["arm"] == "G0" and r["row_type"] == "query"]
        overlap = sum(bool(json.loads(r["curated_gold_pair_ids"])) for r in subset)
        lines.append(f"- {cohort} 的 {len(subset)} 题中，{overlap} 题的相关条款覆盖至少一条已审核边的两端。")
    lines += ["", "| 题集 | 组别 | 题数 | 触发题数 | 组召回率 | 完整通过率 | 非相关条款率 | 误放行率（分母） |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in graph:
        if r["row_type"] == "summary":
            triggered = sum(bool(json.loads(t["triggered_edges"])) for t in graph if t["row_type"] == "query"
                            and t["cohort"] == r["cohort"] and t["arm"] == r["arm"])
            lines.append(f"| {r['cohort']} | {r['arm']} | {r['n']} | {triggered} | {rate(r['recall'])} | "
                         f"{rate(r['complete_pass'])} | {rate(r['irrelevant_clause_rate'])} | "
                         f"{rate(r['false_allow_rate'])}（{r['false_allow_n']}） |")
    lines += ["", "组召回按题宏平均，组内任一条命中即可，空参考题不计。完整通过要求所有组命中，WP1 还须交付指定规则且判定正确，"
              "阶段题和逻辑题还须作出正确冲突判断。P14 沿用原题的可用性与条款组口径。非相关率仅在有交付时计，未标注条款按非相关计。"
              "误放行按 P14 不可用题仍返回条款、负向规则题给出通过或合成互斥题给出无冲突分别计量。未判定不计误放行，也不能完整通过。", "",
              "G2 在 P14 测试和新规范题均补充了必要依据。G3 未增加条款召回，新增通过来自跨阶段消歧。"
              "五条 WP1 规则在四组均可执行，天气和热修补条款没有直接审核边。合成对照只检验同域互斥边界与等号相容边界，"
              "不能据此认定现行规范存在实际冲突或已验证真实冲突检出率。", "",
              "## 模块纯增量与固定预算", "",
              "A 为条款，C 为事实、条款和推理，E 为事实、条款和案例，D 包含全部模块。纯增量固定 A 的种子卡、"
              "E 的事实和案例卡及 D 相对 E 增加的规则、派生、图邻居等卡片，保留每张卡的稳定 ID、顺序及 SHA-256。"
              "D 分别在 C 和 E 尾部追加，表中只计一次。固定预算使用各方法原生候选和优先级，按正文 6,000 字符逐张装入，"
              "放不下则跳过并记录候选 ID。两种设计均用前 5 个种子与两跳扩展。", "",
              "计分以原表行、必要条文、指定规则和已有正例案例组为单位，严格历史题核对时间不可用提示。"
              "同编号正文与表格按可替代定位处理，案例正例仅在旧题已有标注时计入。无外部证据目标的两道合成题保留逐题记录，"
              "不计入本表。表内为命中组数/必需组总数。预算损失对照同一方法未限长的原生候选。", "",
              "| 题集 | 设计 | A | C | E | D | D−C | D−E | D 完整题 | D 丢卡数 | D 必需组损失 |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for cohort in ("regression", "holdout", "knowledge_v3_unexposed"):
        for design in ("pure_increment", "fixed_budget"):
            subset = [r for r in delivery if r["design"] == design and r["cohort"] == cohort and r["required_count"]]
            methods = {m: [r for r in subset if r["variant"] == m] for m in "ACED"}
            hits = {m: total(group, "hits") for m, group in methods.items()}
            d = methods["D"]
            counts_text = " | ".join(f"{n}/{total(d, 'required_count')}" for n in hits.values())
            lines.append(f"| {cohort} | {design} | {counts_text} | {signed(hits['D']-hits['C'])} | "
                         f"{signed(hits['D']-hits['E'])} | {total(d,'complete_pass')}/{len(d)} | "
                         f"{sum(len(r['dropped_due_to_budget']) for r in d)} | {sum(len(r['budget_lost_required']) for r in d)} |")
    lines += ["", "回归集 D−E 的方向随预算改变。增加推理卡能补充必要依据，也会挤出低优先级事实。"
              "新工程题的 D 组在固定预算下仅交付当年目标行，上一年记录被挤出。纯增量 D−C 未增加已有参考组命中，"
              "案例覆盖及标签不足限制了这一比较。以上指标衡量证据交付，无法直接解释为答案正确率或工程决策效益。", "",
              "## D1 历史案例供给", "",
              f"JSONL 与只读 DuckDB 逐 ID 核对，共 {audit[0]['total_cases']:,} 条。"
              + "、".join(f"{g} 级 {audit[0]['grade_'+g]}" for g in "ABCD") + "。保留 A/B 级后按父或子层级匹配，"
              "排除同父、同组和关联空间块。按标注年与已知后测年截断，严格历史另需入档凭据。"
              "跨路段要求、工程兼容及 E3-5 加权支持度门槛在末端执行。区块去重、候选量和工程组量分别保留。", "",
              "下表为逐题存活候选数之和。同一案例可在多道题中出现，计量单位为查询与案例的配对。", "",
              "| 题集 | 起始 | 质量筛选 | 同层级 | 工程与区块排除后 | 时间截断后 | 工程兼容 | 支持度达标 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for cohort in ("P13", "regression", "holdout"):
        pool = [r for r in audit if r["cohort"] == cohort]
        stages = ("total_cases", "quality_grade_filter", "same_level", "exclude_same_parent_group_block",
                  "temporal_cutoff", "compatible", "comparability_support")
        lines.append(f"| {cohort} | " + " | ".join(f"{total(pool, k):,}" for k in stages) + " |")
    lines += ["", "| 题集 | 类型 | 查询数 | 有候选 | 可用率 | 已标正例命中@5 | 可评排序题 |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for cohort in ("P13", "regression", "holdout"):
        pool = [r for r in audit if r["cohort"] == cohort]
        for name in ("合计", *sorted({r["archetype"] for r in pool})):
            group = [r for r in pool if name == "合计" or r["archetype"] == name]
            available, denom = total(group, "candidate_available"), total(group, "relevant_hit_denominator")
            hit = f"{total(group, 'relevant_hit_at_5')}/{denom}" if denom else "—"
            lines.append(f"| {cohort} | {name} | {len(group)} | {available} | {rate(available/len(group))} | "
                         f"{hit} | {total(group, 'ranking_denominator')} |")
    lines += ["", "P13 采用原表代理标签，回归题采用既有单次 AI 种子评审。可评命中要求过滤后至少一个已标正例（等级≥2），"
              "可评排序还要求至少两个不同工程组存在有区分度的评级。池外案例未判定，表中命中仅指已标正例。"
              "留出题缺少案例相关性标签，独立工程师排序评价分母为 0。两道严格历史案例题均无可核实的候选。", "",
              "## 复核与复现", "",
              "双人盲审包位于 `data/benchmark/knowledge_v3_unexposed/human_blind_review/`。"
              "评级全部留空，尚无人工一致率或 κ。独立填写副本后，按仲裁协议先计算一致性再裁决。", "",
              "从仓库根目录按以下顺序运行。各清单记录输入输出 SHA-256，逐题 CSV 的数组列采用 JSON 编码。", "",
              "```sh", *[f".venv/bin/python scripts/knowledge_v3/{script}.py" for script in
                          ("build_unexposed_benchmark_v3", "run_graph_ablation_v3", "run_pure_increment_ablation")],
              "```", ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8")


def main():
    guard()
    delivery, audit = experiment()
    report(delivery, audit)
    inputs = {DB, CASES, NEW / "manifest.json", NEW / "questions.jsonl", NEW / "provenance_audit.json",
              OUT / "active_rules_v3.json", ROOT / CONFIG, ROOT / "configs/retrieval_weights.yaml",
              ROOT / "configs/research/protocol.yaml", ROOT / "configs/research/treatment_aliases_v2.yaml",
              ROOT / "ontology/concept_dictionary.yaml", ROOT / "ontology/treatment_taxonomy.yaml", P13, LABELS,
              *sorted((ROOT / SNAPSHOT).glob("*.json*")), *sorted((ROOT / "scripts/knowledge_v3").glob("*.py")),
              *sorted((ROOT / "src/pavement_knowledge/knowledge_v3").glob("*.py"))}
    for module in ("retrieval/case_rankers", "retrieval/similarity", "retrieval/structured", "retrieval/chunking",
                   "retrieval/normative_index_v2", "evaluation/four_module", "evaluation/four_module_v2"):
        inputs.add(ROOT / f"src/pavement_knowledge/{module}.py")
    check = guard()
    write_json(OUT / "manifest.json", dict(inputs_sha256=hashes(inputs), outputs_sha256=hashes([GRAPH, ABLATION, FUNNEL, REPORT]),
        cloud_calls=0, python_hash_seed=0, budget=BUDGET, protected_manifests=check,
        drift=[path for entry in check["manifests"].values() for path in entry["drift"]],
        delivery_rows=len(delivery), case_queries=len(audit), snapshot_id=json.loads(
            (ROOT / SNAPSHOT / "snapshot_manifest.json").read_text())["snapshot_id"]))
    print(f"{len(delivery)} delivery rows, {len(audit)} case queries, protected manifests intact")


if __name__ == "__main__":
    # Legacy similarity sums use set iteration, so pin the interpreter hash order before scoring.
    if os.environ.get("PYTHONHASHSEED") != "0":
        os.environ["PYTHONHASHSEED"] = "0"
        os.execv(sys.executable, [sys.executable, *sys.argv])
    main()
