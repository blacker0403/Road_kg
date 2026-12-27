import pytest

from pavement_knowledge.knowledge_eval import eval_k2_normative as k2


@pytest.fixture(scope="module")
def two_hop():
    query = next(q for q in k2.load_suite() if q["query_id"] == "HOP-01")
    return query, k2.EmbeddedKnowledgeGraph(k2._standards("v4_3"))


def test_flat_nodes_and_oracle_paths_are_scored_separately(two_hop):
    q, graph = two_hop
    flat = next(k2.packing_rows(q, graph, q["gold"], "end_to_end", set()))
    assert flat["arm"] == k2.RERANK and flat["missing_edge_ids"] == q["edge_ids"]
    assert (flat["node_complete_rate"], flat["edge_chain_hit_rate"]) == (1, 0)
    _, greedy, pcst = k2.packing_rows(q, graph, [q["seed_clause_id"]], "oracle_seed", set())
    for row in (greedy, pcst):
        assert row["missing_edge_ids"] == []
        assert (row["node_complete_rate"], row["edge_chain_hit_rate"]) == (1, 1)
    summary = k2.pack_summary([flat, pcst])
    assert (summary["node_complete_rate"], summary["edge_chain_hit_rate"]) == (1, 0.5)


@pytest.mark.parametrize("defect", ["missing_edge", "reversed", "wrong_id", "missing_node"])
def test_chain_requires_every_directed_edge_and_node(two_hop, monkeypatch, defect):
    q, graph = two_hop
    approved = {e["edge_id"]: e for e in graph.approved_edges}
    first, second = [approved[eid] for eid in q["edge_ids"]]
    ids, edges = q["gold"], [first, second]
    if defect == "missing_edge":
        edges = [first]
    elif defect == "reversed":
        edges[1] = dict(second, from_id=second["to_id"], to_id=second["from_id"])
    elif defect == "wrong_id":
        edges[1] = dict(second, edge_id=first["edge_id"])
    else:
        ids = ids[:-1]
    chars = sum(len(graph.corpus._anchor(key)["text"]) for key in ids)
    monkeypatch.setattr(k2, "pack", lambda *_: (ids, edges, chars))
    _, _, row = k2.packing_rows(q, graph, [q["seed_clause_id"]], "oracle_seed", set())
    assert row["node_complete_rate"] == (defect != "missing_node")
    assert row["missing_edge_ids"] == ([] if defect == "missing_node" else [second["edge_id"]])
    assert row["edge_chain_hit_rate"] == 0
