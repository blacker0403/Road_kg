"""G0–G3. Retrieve once, then traverse only the enabled, approved edge families."""
from collections import defaultdict
from statistics import mean

from pavement_knowledge.evaluation.four_module_v2 import match_treatments
from pavement_knowledge.knowledge_v3 import read_jsonl
from pavement_knowledge.knowledge_v3.clause_relations_v3 import derive_clause_conflicts
from pavement_knowledge.knowledge_v3.evaluator_v3 import OfflineEvaluatorV3
from pavement_knowledge.knowledge_v3.experiments import AUDIT, OUT, P14, guard, load_new, read_csv, write_csv
from pavement_knowledge.knowledge_v3.rule_registry_v3 import evaluate_rules_v3
from pavement_knowledge.retrieval.normative_index_v2 import _clause_allowed_v2

ARMS = ("G0", "G1", "G2", "G3")
METRICS = ("recall", "complete_pass", "irrelevant_clause_rate", "false_allow_rate")


def traverse(seeds, edges):
    adj = defaultdict(list)
    for e in edges:
        adj[e["from_clause_id"]].append(e)
    paths = {cid: [] for cid in seeds}
    frontier, triggered, delivered = list(seeds), [], []
    for _ in range(2):
        next_layer = []
        for src in frontier:
            for edge in adj[src]:
                dst, eid = edge["to_clause_id"], edge["edge_id"]
                triggered.append(eid)
                if dst not in paths:
                    paths[dst] = paths[src] + [eid]
                    next_layer.append(dst)
                    delivered.append(dict(to_clause_id=dst, edge_ids=paths[dst]))
        frontier = next_layer
    return set(paths), triggered, delivered


def run_query(evaluator, q, cohort, provenance):
    core = evaluator.core
    req = dict(text=q["question"], standard=q.get("standard"), as_of_date=q.get("as_of_date"),
               knowledge_time_mode=q.get("knowledge_time_mode", "retrospective"), use_v2_index=True,
               allowed_modules=[2], privacy_mode="strict_local", use_reranker=False, limit=3,
               char_budget=10**8) | q.get("request", {})
    base = evaluator.execute(req)
    seeds = [x["clause_id"] for x in base["clauses"]] if not q.get("premises") else []
    ctx = base["temporal_context"]
    scope = req.get("inputs", {})
    # Run the flat registry separately so even seed-level G3 derivation is disabled in G0–G2.
    treatments = ([req["treatment_id"]] if req.get("treatment_id") else
                  match_treatments(q["question"], core.taxonomy, core.aliases, core.active_ids))
    trace = [evaluate_rules_v3(t, scope, core.registry, cutoff=ctx["effective_as_of_date"],
             standard=req["standard"], strict=req["knowledge_time_mode"] == "strict_as_of") for t in treatments]
    rules = [r["rule_id"] for t in trace for r in t["rules"]]

    def allowed(cid):
        return _clause_allowed_v2(core.clauses[cid], core.standards, cutoff=ctx["effective_as_of_date"],
            standard=req["standard"], pavement=scope.get("pavement_type"), scope=scope.get("highway_grade", "expressway"),
            strict=req["knowledge_time_mode"] == "strict_as_of", include_pending_standards=False)

    edges = [e for group in core.adjacency.values() for e in group
             if allowed(e["from_clause_id"]) and allowed(e["to_clause_id"])]
    groups = [set(g) for g in q["required_groups"]]
    relevant = {cid for cid, val in q.get("qrels", {}).items() if val > 0} | set().union(*groups)
    curated = [e["edge_id"] for group in core.adjacency.values() for e in group
               if {e["from_clause_id"], e["to_clause_id"]} <= relevant]
    previous, last_verdict = set(), None
    for index, arm in enumerate(ARMS):
        kinds = set()
        if index >= 1:
            kinds.add("REFERENCES")
        if index >= 2:
            kinds.update(("REQUIRES", "EXCLUDES", "DEFINES"))
        enabled = [e for e in edges if e["relation_type"] in kinds]
        delivered, triggered, paths = traverse(seeds, enabled)
        # Clause-level delivery, independent of the separate card-budget experiment.
        requirements = list(core._requirements([{"clause_id": c} for c in sorted(delivered)]))
        requirements.extend(q.get("premises", []))
        conflicts = derive_clause_conflicts(requirements, q.get("scope", scope) | ctx) if index == 3 else []
        differences = [e["edge_id"] for e in edges if e["relation_type"] == "HAS_DIFFERENT_THRESHOLD"
                       and {e["from_clause_id"], e["to_clause_id"]} <= delivered] if index == 3 else []
        verdict = "retrieved" if delivered else "abstain"
        if req.get("treatment_id"):
            result = trace[0]
            verdict = result.get("recommendation_status") or result["status"]
        if q["subtype"] in ("stage_difference", "synthetic_scope_control", "cross_edition_conflict"):
            verdict = "no_conflict" if index == 3 and (differences or q.get("premises")) else "undetermined"
        if conflicts:
            verdict = "conflict"
        hits = {i for i, g in enumerate(groups) if g & delivered}
        passed = len(hits) == len(groups) and set(q.get("required_rule_ids", [])) <= set(rules)
        if "expected_verdict" in q:
            passed &= verdict == q["expected_verdict"]
        false_allow = None
        if q.get("expected_available") is False:
            passed = not delivered
            false_allow = int(bool(delivered))
        elif q.get("expected_verdict") in ("not_applicable", "not_met", "conflict"):
            false_allow = int(verdict in ("applicable", "met", "no_conflict"))
        yield dict(row_type="query", cohort=cohort, split=q["split"], query_id=q["query_id"], subtype=q["subtype"],
            arm=arm, n=1, seeds=seeds, flat_rule_ids=rules, curated_gold_pair_ids=sorted(curated),
            historical_curated_pairs=provenance.get("curated_gold_pair_ids", ""),
            available_edges=[e["edge_id"] for e in enabled], triggered_edges=triggered,
            expanded_candidates=sorted(delivered-set(seeds)), delivered_paths=paths, delivered_clauses=sorted(delivered),
            new_required_evidence=sorted(set().union(*(groups[i] & delivered for i in hits-previous))) if index else [],
            threshold_differences=differences, derived_conflicts=conflicts, verdict=verdict,
            verdict_delta=[last_verdict, verdict] if index and last_verdict != verdict else [],
            recall=len(hits)/len(groups) if groups else None, complete_pass=int(passed),
            irrelevant_clause_rate=len(delivered-relevant)/len(delivered) if delivered else None,
            false_allow_rate=false_allow, recall_n=int(bool(groups)), false_allow_n=int(false_allow is not None))
        previous, last_verdict = hits, verdict


def main():
    guard()
    evaluator = OfflineEvaluatorV3()
    provenance = {r["query_id"]: r for r in read_csv(AUDIT)}
    records, buckets = [], defaultdict(list)
    for q in read_jsonl(P14) + load_new():
        if q["subtype"] == "multi_segment_alignment":
            continue
        cohort = ("P14_" + q["split"] if q["query_id"] in provenance else
                  "synthetic_controls" if q.get("premises") else "knowledge_v3_unexposed")
        for row in run_query(evaluator, q, cohort, provenance.get(q["query_id"], {})):
            records.append(row)
            buckets[cohort, row["arm"]].append(row)
    for (cohort, arm), group in buckets.items():
        summary = dict(row_type="summary", cohort=cohort, split=group[0]["split"], arm=arm, n=len(group),
                       recall_n=sum(r["recall_n"] for r in group), false_allow_n=sum(r["false_allow_n"] for r in group))
        for metric in METRICS:
            values = [r[metric] for r in group if r[metric] is not None]
            summary[metric] = mean(values) if values else None
        records.append(summary)
        print(cohort, arm, len(group), *(summary[k] for k in METRICS))
    write_csv(OUT / "graph_ablation_g0_g3.csv", records)
    guard()


if __name__ == "__main__":
    main()
