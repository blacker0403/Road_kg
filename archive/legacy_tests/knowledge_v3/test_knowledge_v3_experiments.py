"""Batch 3A artifact checks, including independent replay against source and native packing."""
from collections import Counter, defaultdict
import json
import runpy

import duckdb
import pytest

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.knowledge_v3 import ROOT, SNAPSHOT, read_jsonl
from pavement_knowledge.knowledge_v3.evaluator_v3 import OfflineEvaluatorV3
from pavement_knowledge.knowledge_v3.experiments import (
    AUDIT, CASES, DB, NEW, OUT, P14, load_new, read_csv,
)
from scripts.knowledge_v3.build_unexposed_benchmark_v3 import legacy_inventory


def test_isolation_recomputed_from_legacy_records_and_duckdb():
    audit = json.loads((NEW / "provenance_audit.json").read_text())
    assert set(audit["p14_items"]) == {r["query_id"] for r in read_csv(AUDIT)} == {
        r["query_id"] for r in read_jsonl(P14)}
    new = defaultdict(set)
    with duckdb.connect(str(DB), read_only=True) as db:
        legacy = legacy_inventory(db)
        for q in load_new():
            if q["subtype"] != "multi_segment_alignment":
                continue
            refs = q["references"]
            assert len(refs) == 4 and len({r["evaluation_year"] for r in refs}) == 2
            assert len({r["segment_id"] for r in refs}) == 2
            for r in refs:
                sid, route, lane, left, right, year, value = db.execute("""
                    select segment_id,i.route_id,i.lane_code,i.start_stake_m,i.end_stake_m,
                           i.evaluation_year,i.rqi from inspections i join segment_inspection_mapping m
                    using(inspection_id) where i.source_record_id=? and m.confidence_status='verified_lane_unit'
                """, [r["source_record_id"]]).fetchone()
                assert (sid, lane, year, value) == (r["segment_id"], q["request"]["lane_code"], r["evaluation_year"], r["rqi"])
                new["segment_ids"].add(sid)
                new["engineering_source_ids"].add(r["source_record_id"])
                new["spatial_1km_blocks"].update(f"{route}:{k}" for k in range(int(left)//1000, (int(right)-1)//1000+1))
    assert new.keys() == legacy.keys()
    for k, values in new.items():
        assert values and legacy[k] and values.isdisjoint(legacy[k])
        assert sorted(values) == audit["new"][k] and audit["overlap"][k] == []
        assert sorted(legacy[k]) == audit["legacy"][k]


def test_blank_dual_packet_and_synthetic_kappa():
    packet = NEW / "human_blind_review"
    expected = {r["query_id"]: r["question"] for r in load_new()}
    for name in "AB":
        sheet = read_csv(packet / f"blind_review_sheet_engineer_{name}.csv")
        assert len(sheet) == len(expected)
        assert {r["query_id"]: r["question"] for r in sheet} == expected
        assert all(r[k] == "" for r in sheet for k in ("rating", "evidence_rating", "answer", "source_locator", "notes"))
    score = runpy.run_path(str(packet / "cohen_kappa_scorer.py"))["score"]
    assert score(dict(a=1, b=1, c=0, d=0, e=""), dict(e=1, d=0, c=1, b=1, a=1)) == dict(
        n=4, unpaired=1, agreement_rate=0.75, cohen_kappa=0.5)
    assert score({"x": ""}, {"x": ""})["agreement_rate"] is None
    assert score({"x": 1}, {"x": 1})["cohen_kappa"] is None
    assert score({"x": 0, "y": 1}, {"x": 1, "y": 0})["cohen_kappa"] == -1
    with pytest.raises(ValueError):
        score({"x": 0}, {"y": 0})


def test_graph_equal_information_approved_paths_and_causal_trace():
    graph = read_csv(OUT / "graph_ablation_g0_g3.csv")
    edges = {e["edge_id"]: e for e in read_jsonl(ROOT / SNAPSHOT / "graph_edges_v3.jsonl")
             if e["review_status"] == "approved"}
    assert len(edges) == 42
    assert {"available_edges", "triggered_edges", "expanded_candidates", "delivered_paths", "new_required_evidence",
            "verdict_delta", "recall", "complete_pass", "irrelevant_clause_rate", "false_allow_rate"} <= graph[0].keys()
    runs = defaultdict(list)
    kinds = set()
    for r in graph:
        if r["row_type"] == "summary":
            assert int(r["n"]) == sum(t["cohort"] == r["cohort"] and t["arm"] == r["arm"]
                                      and t["row_type"] == "query" for t in graph)
            continue
        runs[r["query_id"]].append(r)
        triggered = set(json.loads(r["triggered_edges"]))
        assert triggered <= set(json.loads(r["available_edges"])) <= edges.keys()
        types = {edges[e]["relation_type"] for e in triggered}
        if r["arm"] == "G0":
            assert not triggered and not json.loads(r["available_edges"])
        if r["arm"] == "G1":
            assert types <= {"REFERENCES"}
        if r["subtype"] == "multi_clause" and r["arm"] == "G2":
            assert triggered
            kinds.update(types)
        for path in json.loads(r["delivered_paths"]):
            chain = [edges[e] for e in path["edge_ids"]]
            assert set(path["edge_ids"]) <= triggered
            assert chain[0]["from_clause_id"] in json.loads(r["seeds"])
            assert all(a["to_clause_id"] == b["from_clause_id"] for a, b in zip(chain, chain[1:]))
            assert chain[-1]["to_clause_id"] == path["to_clause_id"]
    assert kinds == {"REFERENCES", "REQUIRES", "EXCLUDES", "DEFINES"}
    assert len(runs) == 40 + sum(q["subtype"] != "multi_segment_alignment" for q in load_new())
    for group in runs.values():
        assert [r["arm"] for r in group] == ["G0", "G1", "G2", "G3"]
        assert len({(r["seeds"], r["flat_rule_ids"]) for r in group}) == 1
        assert group[2]["delivered_clauses"] == group[3]["delivered_clauses"]
        for prev, cur in zip(group, group[1:]):
            new = set(json.loads(cur["delivered_clauses"])) - set(json.loads(prev["delivered_clauses"]))
            assert set(json.loads(cur["new_required_evidence"])) <= new


def test_scope_controls_and_all_wp1_rules():
    graph = [r for r in read_csv(OUT / "graph_ablation_g0_g3.csv") if r["row_type"] == "query"]
    g3 = {r["query_id"]: r for r in graph if r["arm"] == "G3"}
    wp1 = {r["rule_id"] for r in json.loads((OUT / "active_rules_v3.json").read_text())["rules"] if "method" in r}
    tested = set()
    for q in load_new():
        if "expected_verdict" not in q:
            continue
        r = g3[q["query_id"]]
        assert r["verdict"] == q["expected_verdict"]
        if q["subtype"] == "stage_difference":
            assert json.loads(r["threshold_differences"]) and not json.loads(r["derived_conflicts"])
        if q["subtype"] == "synthetic_scope_control":
            assert bool(json.loads(r["derived_conflicts"])) == (q["expected_verdict"] == "conflict")
        if q.get("required_rule_ids"):
            assert set(q["required_rule_ids"]) <= set(json.loads(r["flat_rule_ids"]))
            tested.update(q["required_rule_ids"])
    assert tested == wp1 and len(tested) == 5


def test_append_only_and_budget_accounting():
    groups = defaultdict(dict)
    for r in read_csv(OUT / "pure_increment_vs_budget_ablation.csv"):
        groups[r["cohort"], r["query_id"]][r["design"], r["variant"]] = r
    assert Counter(k[0] for k in groups) == {"regression": 96, "holdout": 24, "knowledge_v3_unexposed": len(load_new())}
    dropped = 0
    for group in groups.values():
        pure = {m: r for (design, m), r in group.items() if design == "pure_increment"}
        assert set(pure) == {"A", "C", "E", "D", "D_after_E"}
        cards = {m: list(zip(json.loads(r["card_ids"]), json.loads(r["card_hashes"]), strict=True))
                 for m, r in pure.items()}
        for m, base in (("C", "A"), ("E", "A"), ("D", "C"), ("D_after_E", "E")):
            assert cards[m][:len(cards[base])] == cards[base]
            assert not json.loads(pure[m]["lost_required_evidence"])
        assert all(cid.startswith("M4.") for cid, _ in cards["D"][len(cards["C"]):])
        assert all(cid.startswith("M3.") for cid, _ in cards["D_after_E"][len(cards["E"]):])
        assert sorted(cards["D"]) == sorted(cards["D_after_E"])
        for m in "ACDE":
            fixed = group["fixed_budget", m]
            assert int(fixed["used_chars"]) <= int(fixed["budget"]) == 6000
            lost = json.loads(fixed["dropped_due_to_budget"])
            dropped += len(lost)
            assert int(fixed["delta_vs_pure"]) == int(fixed["hits"]) - int(pure[m]["hits"])
            if m == "D":
                assert int(fixed["delta_vs_E"]) == len(json.loads(fixed["gained_vs_E"])) - len(json.loads(fixed["lost_vs_E"]))
    assert dropped > 0


def test_native_fixed_budget_replay():
    q = next(q for q in load_new() if q["subtype"] == "multi_segment_alignment")
    record = next(r for r in read_csv(OUT / "pure_increment_vs_budget_ablation.csv")
                  if r["query_id"] == q["query_id"] and r["design"] == "fixed_budget" and r["method"] == "D")
    request = dict(text=q["question"], char_budget=6000, use_v2_index=True, limit=5, use_reranker=False,
                   clause_expansion_enabled=True, hops=2, privacy_mode="strict_local", **q["request"])
    native = OfflineEvaluatorV3().execute(request, method="D")["evidence"]
    assert json.loads(record["candidate_ids"]) == [c["candidate_id"] for c in native["cards"]]
    assert json.loads(record["dropped_due_to_budget"]) == native["dropped_due_to_budget"] != []


def test_case_funnel_sources_stages_and_denominators():
    grades = Counter(c["case_quality_grade"] for c in read_jsonl(CASES))
    assert grades.total() == 4764 and grades["A"] == 0
    funnel = read_csv(OUT / "case_supply_funnel.csv")
    assert Counter(r["cohort"] for r in funnel) == {"P13": 50, "regression": 22, "holdout": 6}
    for r in funnel:
        assert int(r["total_cases"]) == grades.total()
        assert all(int(r["grade_"+g]) == grades[g] for g in "ABCD")
        stages = [int(r[k]) for k in ("total_cases", "quality_grade_filter", "same_level",
                  "exclude_same_parent_group_block", "temporal_cutoff", "compatible", "comparability_support", "distinct_groups")]
        assert stages == sorted(stages, reverse=True)
        assert int(r["quality_grade_filter"]) == grades["A"] + grades["B"]
        assert int(r["ranking_denominator"]) <= int(r["relevant_hit_denominator"]) <= int(r["candidate_available"])
        assert int(r["candidate_available"]) == bool(stages[-1])
        if r["mode"] == "strict_as_of":
            assert not stages[-1]
        if r["cohort"] == "holdout":
            assert r["relevant_hit_denominator"] == r["ranking_denominator"] == "0"


def test_all_seals_and_experiment_hashes():
    result = verify_all_protected_manifests(ROOT)
    assert result["all_intact"] and len(result["manifests"]) == 9
    assert all(item["drift"] == [] for item in result["manifests"].values())
    for directory in (NEW, OUT):
        manifest = json.loads((directory / "manifest.json").read_text())
        assert manifest["cloud_calls"] == 0
        for name, expected in (manifest["inputs_sha256"] | manifest["outputs_sha256"]).items():
            assert sha256(ROOT / name) == expected, name
