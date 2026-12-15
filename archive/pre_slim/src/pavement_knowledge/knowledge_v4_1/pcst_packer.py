"""Rooted connected knapsack over complete evidence cards. Gold groups are scoring-only."""
from collections import defaultdict
import json
from math import isfinite
import re

import duckdb
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from pavement_knowledge.evaluation.four_module import visible_request
from pavement_knowledge.knowledge_v3 import ROOT, encode, read_jsonl
from pavement_knowledge.knowledge_v3.evaluator_v3 import OfflineEvaluatorV3
from pavement_knowledge.knowledge_v3.experiments import read_csv
from pavement_knowledge.knowledge_v3.normative_snapshot_v3 import digest
from pavement_knowledge.knowledge_v4.evidential_screening import registry_v4
from pavement_knowledge.retrieval.structured import rows


def pack_pcst(cards, edges, roots, config, *, protected=(), prizes=None):
    """Node keys are unique card ids. Edges are directed. Root links are implicit.

    Binary x chooses cards, binary y chooses one incoming arc per chosen card.
    Flow f on a paid arc supplies one unit to each selected node, ruling out disconnected cycles.
    """
    budget, ratio, cost = config["char_budget"], config["max_case_char_ratio"], config["edge_cost"]
    if not isfinite(budget) or budget < 0 or not 0 <= ratio <= 1 or not isfinite(cost) or cost < 0:
        raise ValueError("Invalid packing parameters")
    index = {card["id"]: i for i, card in enumerate(cards)}
    n = len(index)
    if n != len(cards):
        raise ValueError("Each card must have a unique id")
    if not n and protected:
        raise ValueError("No cards available to cover protected anchors")
    if not n:
        return dict(cards=[], used_chars=0, case_chars=0, selected_edges=[], objective=0.)
    arcs = sorted({(-1, index[key]) for key in roots} |
                  {(index[a], index[b]) for a, b in edges if a != b})
    m = len(arcs)
    lengths = [len(card["text"]) for card in cards]
    case = [lengths[i] if c["kind"] == "historical_case" else 0 for i, c in enumerate(cards)]
    if prizes is None:
        prizes = {c["id"]: config["kind_prizes"].get(c["kind"], config["base_prize"])
                  + config["clause_bonus"] * (c["kind"] == "normative_clause")
                  + config["exact_fact_bonus"] * (c.get("priority") == 1) for c in cards}
    obj = [-prizes[c["id"]] for c in cards] + [cost] * m + [0.] * m
    row_idx, col_idx, coefficients, lo, hi = [], [], [], [], []

    def add(terms, lower, upper):
        for j, coefficient in terms:
            row_idx.append(len(lo))
            col_idx.append(j)
            coefficients.append(coefficient)
        lo.append(lower)
        hi.append(upper)

    add(enumerate(lengths), 0, budget)
    add(((i, case[i] - ratio * lengths[i]) for i in range(n)), -np.inf, 0.)
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for k, (a, b) in enumerate(arcs):
        y, f = n+k, n+m+k
        incoming[b].append(y)
        outgoing[a].append(y)
        add([(f, 1), (y, -n)], -np.inf, 0)
        add([(y, 1), (f, -1)], -np.inf, 0)
        if a >= 0:
            add([(y, 1), (a, -1)], -np.inf, 0)
    for i in range(n):
        add([(i, -1)] + [(j, 1) for j in incoming[i]], 0, 0)
        add([(i, -1)] + [(j+m, 1) for j in incoming[i]] + [(j+m, -1) for j in outgoing[i]], 0, 0)
    for group in protected:
        add([(index[key], 1) for key in group], 1, np.inf)
    matrix = coo_matrix((coefficients, (row_idx, col_idx)), shape=(len(lo), len(obj))).tocsc()
    result = milp(obj, bounds=Bounds(0., [1.] * (n+m) + [float(n)] * m),
                  integrality=[1] * (n+m) + [0] * m, constraints=LinearConstraint(matrix, lo, hi),
                  options={"mip_rel_gap": 0.})
    if not result.success:
        raise RuntimeError(result.message)
    selected = [c for i, c in enumerate(cards) if result.x[i] > .5]
    tree = [(cards[a]["id"] if a >= 0 else None, cards[b]["id"])
            for k, (a, b) in enumerate(arcs) if result.x[n+k] > .5]
    reached = {None}
    for _ in range(len(tree)):
        reached.update(b for a, b in tree if a in reached)
    used = sum(len(c["text"]) for c in selected)
    case_chars = sum(len(c["text"]) for c in selected if c["kind"] == "historical_case")
    if (reached - {None} != {c["id"] for c in selected} or used > budget or case_chars > ratio * used + 1e-8
            or any(not reached.intersection(group) for group in protected)):
        raise RuntimeError("Invalid tree reconstruction")
    return dict(cards=selected, used_chars=used, case_chars=case_chars, selected_edges=tree, objective=-result.fun)


def anchor(c):
    """A distinct addressable source. Repeated cards from the same source count once."""
    kind = c["kind"]
    if kind == "normative_clause":
        return c["clause_id"]
    if kind in ("rule", "historical_case"):
        return c["candidate_id"]
    if kind == "missingness":
        return c["state"]
    if kind in ("inspection_history", "traffic", "structures", "maintenance_history"):
        return c.get("source_id")
    return None


def pack_result(result, baseline, cfg):
    cards = result["evidence"]["cards"]
    clauses = {c["clause_id"]: c["id"] for c in cards if c["kind"] == "normative_clause"}
    seeds = {c["clause_id"] for c in result["clauses"]}
    # A virtual request root connects only direct retrievals. Every expanded clause
    # must retain a path of approved edges from a lexical seed.
    roots = [c["id"] for c in cards if c["kind"] != "normative_clause" or c["clause_id"] in seeds]
    edges = [(clauses[e["from_clause_id"]], clauses[e["to_clause_id"]]) for e in result["graph"]["edges"]]
    by_anchor = defaultdict(list)
    for c in cards:
        if key := anchor(c):
            by_anchor[key].append(c["id"])
    # Retain at least one card for every distinct E anchor. No labels enter packing.
    preserve = {anchor(c) for c in baseline} - {None}
    if not preserve <= by_anchor.keys():
        raise ValueError("D changed the direct retrieval pool")
    return pack_pcst(cards, edges, roots, cfg, protected=[by_anchor[key] for key in sorted(preserve)])


def _greedy(cards, budget):
    selected, used = [], 0
    for c in cards:  # candidates are already ordered by the native v3 priority
        if used + len(c["text"]) <= budget:
            selected.append(c)
            used += len(c["text"])
    return selected


def _correct_v4(core):
    from pavement_knowledge.knowledge_v4.graph_ablation import apply_corrections

    original = set(core.clauses)
    apply_corrections(core, registry_v4())
    # The v4 clause-only replay supplied two graph-only excerpts, not lexical chunks.
    # Make them addressable by OfflineEvaluatorV3 without changing its BM25 corpus.
    for cid in sorted(core.clauses.keys() - original):
        c = core.clauses[cid]
        core.by_parent[cid].append(dict(c, clause_id=cid, chunk_id=cid+"#v4",
            standard_code=core.standards[c["standard_id"]]["standard_code"], text=c["raw_text"]))


def _requests(engine, cfg):
    from scripts.knowledge_v3.run_pure_increment_ablation import case_features

    core = engine.core
    with duckdb.connect(core.db_path, read_only=True) as db:
        routes = rows(db, "SELECT * FROM routes ORDER BY route_id")
    references = {r["query_id"]: json.loads(r["required_groups"]) for r in read_csv(ROOT / cfg["regression_reference"])
                  if r["cohort"] == "regression" and r["design"] == "fixed_budget" and r["method"] == "E"}
    for split, path in [("knowledge_v4_unexposed", cfg["questions"]), ("regression", cfg["regression_questions"])]:
        for q in read_jsonl(ROOT / path):
            text = q["question"]
            v = visible_request(text, routes, core.taxonomy, core.concepts)
            req = dict(text=text, use_v2_index=True, use_reranker=False, privacy_mode="strict_local",
                       limit=cfg["seed_limit"], clause_expansion_enabled=True, hops=cfg["hops"],
                       char_budget=10**8, knowledge_time_mode="strict_as_of" if v["strict"] else "retrospective",
                       as_of_date=v["cutoff"]) | q.get("request", {})
            if v["needs_cases"] or re.search("可比工程|历史工程|其他路基", text):
                facts = engine.execute(req, method="H1")
                req.update(features=case_features(facts, v["public_features"]), cross_road="跨路段" in text)
            if split == "regression":
                qid = q["id"]
                groups = [g.split("|") for g in references[qid]]
            else:
                qid = q["query_id"]
                groups = q["required_groups"] + [[x] for x in q.get("engineering_source_ids", [])
                                                  + q.get("required_rule_ids", [])]
            yield split, qid, req, groups


def _score(cards, groups):
    keys = {anchor(c) for c in cards} - {None}
    return {"|".join(sorted(g)) for g in groups if keys.intersection(g)}


def graph_ablation(config):
    cfg = config["pcst"]
    engine = OfflineEvaluatorV3()
    requests = list(_requests(engine, cfg))
    records = []
    for graph_version in ("v3", "v4"):
        if graph_version == "v4":
            _correct_v4(engine.core)
        for split, qid, request, groups in requests:
            e, d = (engine.execute(request, method=m) for m in ("E", "D"))
            if any(r["cloud_calls"] or r["status"] != "ok" or r["evidence"]["dropped_due_to_budget"]
                   for r in (e, d)):
                raise RuntimeError(f"Incomplete local retrieval: {qid}")
            budget = cfg["char_budget"]
            baseline = _greedy(e["evidence"]["cards"], budget)
            candidates = d["evidence"]["cards"]
            variants = {graph_version: dict(cards=_greedy(candidates, budget), selected_edges=[])}
            if graph_version == "v4":
                variants["v4_1"] = pack_result(d, baseline, cfg)
            # Scoring starts only after every packing decision for this graph is fixed.
            e_hits, available = _score(baseline, groups), _score(candidates, groups)
            required = {"|".join(sorted(g)) for g in groups}
            edges = {(e["from_clause_id"], e["to_clause_id"]): e["edge_id"] for e in d["graph"]["edges"]}
            by_id = {c["id"]: c for c in candidates}
            for version, packed in variants.items():
                cards = packed["cards"]
                hits = _score(cards, groups)
                used = sum(len(c["text"]) for c in cards)
                case = sum(len(c["text"]) for c in cards if c["kind"] == "historical_case")
                anchors = len({anchor(c) for c in cards if c["kind"] != "missingness"} - {None})
                records.append(dict(split=split, query_id=qid, version=version, char_budget=budget,
                    used_chars=used, case_chars=case, case_char_ratio=case / used if used else 0.,
                    required_count=len(required), D_hits=len(hits), E_hits=len(e_hits), delta_vs_E=len(hits)-len(e_hits),
                    lost_vs_E=sorted(e_hits-hits), gained_vs_E=sorted(hits-e_hits), delivered_required=sorted(hits),
                    not_retrieved=sorted(required-available), lost_to_budget=sorted(available-hits),
                    recall=len(hits)/len(required) if required else None, anchors=anchors,
                    anchors_per_1k=1000*anchors/used if used else 0.,
                    required_per_1k=1000*len(hits)/used if used else 0.,
                    candidate_graph_sha256=digest(encode([candidates, d["graph"]["edges"]])),
                    seed_ids=[c["clause_id"] for c in d["clauses"]],
                    selected_ids=[c["id"] for c in cards], candidate_ids=[c["candidate_id"] for c in cards],
                    selected_edges=packed["selected_edges"],
                    selected_graph_edge_ids=[edges[by_id[a]["clause_id"], by_id[b]["clause_id"]]
                                             for a, b in packed["selected_edges"] if a is not None],
                    cloud_calls=d["cloud_calls"]))
    return records
