"""Paired replay with identical questions, lexical seeds, top-k and two-hop traversal."""
from collections import defaultdict
from statistics import mean

from pavement_knowledge.knowledge_v3 import read_jsonl
from pavement_knowledge.knowledge_v3.evaluator_v3 import OfflineEvaluatorV3
from scripts.knowledge_v3.run_graph_ablation_v3 import METRICS, run_query
from . import EDGES, QUESTIONS
from .verbatim_audit import ART, TABLE


def apply_corrections(core, registry):
    # Index stays fixed. The verified supplement is accessible by graph expansion only.
    core.registry = registry
    old = {e["edge_id"]: e for group in core.adjacency.values() for e in group}
    adj = defaultdict(list)
    for r in read_jsonl(EDGES):
        if r["review_status"] != "approved":
            continue
        if "source_spans" in r:
            e = dict(r, to_clause_id=r["to_id"])
            if r["to_id"] in (ART, TABLE):
                sid = "STD_JTGT_5521_2019"
                core.standards[sid] = dict(id=sid, standard_code="JTG/T 5521-2019", review_status="approved",
                    highway_grades_applicable=["expressway", "class_1", "class_2", "class_3", "class_4"],
                    publish_date="2019-08-21")
                dest = r["source_spans"][1]
                core.clauses[r["to_id"]] = dict(id=r["to_id"], standard_id=sid, pavement_type="asphalt",
                    clause_number="4.2.3" if r["to_id"] == ART else "表4.2.3", valid_from="2019-11-01",
                    review_status="approved", raw_text=dest["raw_source_excerpt"], source_locator=dest["source_locator"])
        else:
            e = old[r["edge_id"]]
        adj[e["from_clause_id"]].append(e)
    core.adjacency = adj


def graph_ablation(registry):
    engine = OfflineEvaluatorV3()
    records = []
    for version in ("v3", "v4"):
        if version == "v4":
            apply_corrections(engine.core, registry)
        buckets = defaultdict(list)
        for q in read_jsonl(QUESTIONS):
            if q["subtype"] == "multi_segment_alignment":
                continue
            cohort = "synthetic_controls" if q.get("premises") else "paired_normative"
            for row in run_query(engine, q, cohort, {}):
                row.update(version=version, split="knowledge_v4_unexposed")
                records.append(row)
                buckets[cohort, row["arm"]].append(row)
        for (cohort, arm), group in buckets.items():
            summary = dict(row_type="summary", cohort=cohort, version=version, arm=arm, n=len(group),
                           split="knowledge_v4_unexposed")
            for key in METRICS:
                values = [r[key] for r in group if r[key] is not None]
                summary[key] = mean(values) if values else None
            records.append(summary)
    return records
