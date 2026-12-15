from contextlib import closing
from dataclasses import replace

import numpy as np
from qdrant_client import QdrantClient

from pavement_knowledge.knowledge_extraction.standard_graph import StandardGraph, text_windows
from pavement_knowledge.knowledge_extraction.standard_graph_sources import _scope_clause_ids
from pavement_knowledge.knowledge_extraction.standard_graph_store import _store_vectors, query_snapshot_vectors
from pavement_knowledge.knowledge_extraction.standards_parser import (
    STANDARD_SPECS,
    _parse_markdown_standard_clauses,
)


def test_scan_tables_keep_notes_and_adjacent_formulas_and_separate_commentary():
    path = "standard.md"
    spec = replace(STANDARD_SPECS[0], relative_path=path)
    text = r"""## 1 总则
1.0.1应符合表1.0.1和式（1.0.1-1）的规定。

$$
x=1\tag{1.0.1-1}
$$

$$
y=2\tag{1.0.1-2}
$$

式中：x——参数。

表1.0.1 表格
<table><thead><tr><th>指标</th><th>优</th></tr></thead><tbody><tr><td>PCI</td><td>≥90</td></tr></tbody></table>

<details>
<summary>扫描原表（PDF 第 7 页）</summary>

![扫描原表](table.jpg)

</details>

注：1．高速公路另有规定。

2.水泥路面另有规定。

附件

# 标准

条文说明

## 1 总则

1.0.1说明正文。
""".splitlines()
    clauses = _parse_markdown_standard_clauses(spec, "source", "hash", text, scan_annotations=True)
    records = {c["clause_number"]: c for c in clauses}
    assert records["式(1.0.1-1)"]["raw_text"].count("$$") == 2
    assert "式中" in records["式(1.0.1-2)"]["raw_text"]
    assert records["表1.0.1"]["table_headers"] == ["指标", "优"]
    assert len(records["表1.0.1"]["table_footnotes"]) == 2
    assert records["1.0.1(条文说明)"]["clause_type"] == "commentary"
    assert all(
        c["raw_text"] == "\n".join(text[c["start_line"] - 1 : c["end_line"]]).strip()
        for c in clauses
    )
    original_ids = {c["id"] for c in clauses}
    _scope_clause_ids(clauses, "same_name_different_content")
    current_ids = {c["id"] for c in clauses}
    assert not original_ids & current_ids
    assert records["式(1.0.1-1)"]["parent_clause_id"] == records["1.0.1"]["id"]


def test_encoder_relation_links_are_pending_and_cross_version_refs_use_the_explicit_edition():
    spec = replace(STANDARD_SPECS[0], relative_path="standard.md", id="STD_TEST", actual_code="JTG 5210-2018")
    source = dict(id=spec.id, standard_code=spec.actual_code, title="测试标准", file_sha256="hash",
                  relative_path=spec.relative_path, source_id="src", review_status="approved")
    doc = [
        "## 1 总则", "1.0.1公路技术状况指数MQI按要求计算。",
        "## 2 术语", "2.0.1公路技术状况指数 highway maintenance quality index", "用于综合评价。",
        "2.0.2路况总指数 overall condition index", "用于综合评价。",
        "## 3 方法", "3.0.1参照JTG 5210第1.0.1条。",
    ]
    clauses = _parse_markdown_standard_clauses(spec, "src", "hash", doc)
    for row in clauses:
        row["relative_path"] = spec.relative_path
    concepts = {"performance_indicators": [
        {"id": "IND_MQI", "indicator_code": "MQI", "name_cn": "公路技术状况指数"},
        {"id": "IND_RQI", "indicator_code": "RQI", "name_cn": "路面行驶质量指数"},
    ], "distress_types": []}
    graph = StandardGraph([source], clauses, [], concepts, {"treatments": []}, [])
    windows = text_windows(clauses, 180, 24)
    vocab = set(graph.encoder_inputs()) | {text for _, _, text in windows}
    vectors = {text: np.array([1., 0.]) for text in vocab}
    vectors["路面行驶质量指数"] = np.array([0., 1.])
    graph.add_encoder_candidates(vectors, windows, {
        "name": "fixture", "entity_similarity_min": .72, "entity_margin_min": .03,
        "relation_similarity_min": .58,
    })
    edges = list(graph.edges.values())
    candidates = [edge for edge in edges if edge["type"].startswith("CANDIDATE_")]
    assert {edge["type"] for edge in candidates} == {"CANDIDATE_ENTITY_LINK", "CANDIDATE_TERM_DEFINITION"}
    for edge in candidates:
        assert edge["review_status"] == "pending_review"
        assert edge["reasoning_enabled"] is False
        assert edge["source_sha256"] == "hash"
    reference = [e for e in edges if e["type"] == "REFERENCES"]
    assert len(reference) == 1
    assert graph.nodes[reference[0]["target"]]["labels"] == ["StandardReference"]
    assert any(e["type"] == "HAS_LOCAL_EDITION" and e["target"] == spec.id for e in edges)


def test_qdrant_payload_resolves_to_a_clause(tmp_path):
    row = {"id": "C1", "clean_text": "公路技术状况评价", "standard_code": "JTG 5210-2018",
           "clause_number": "1.0.1", "review_status": "pending_review", "clause_type": "text_clause",
           "page_or_location": "standard.md#L3-L3", "relative_path": "standard.md", "file_sha256": "abc"}
    windows = text_windows([row], 180, 24)
    vectors = {row["clean_text"]: np.array([1., 0.], dtype=np.float32)}
    _store_vectors(tmp_path, "normative_clauses", "snapshot", windows, vectors, 2)
    with closing(QdrantClient(path=str(tmp_path / "qdrant"))) as client:
        point = client.query_points("normative_clauses", query=[1., 0.]).points[0]
    assert (point.payload["snapshot_id"], point.payload["clause_id"], point.payload["locator"]) == (
        "snapshot", "C1", "standard.md#L3-L3",
    )


def test_snapshot_demo_search_keeps_one_chunk_per_clause_and_filters_version(tmp_path):
    base = {"review_status": "pending_review", "clause_type": "text_clause",
            "page_or_location": "standard.md#L3-L3", "relative_path": "standard.md", "file_sha256": "abc"}
    rows = [
        base | {"id": "C1", "clause_number": "4.0.1", "clean_text": "评定指标" * 30, "standard_code": "A"},
        base | {"id": "C2", "clause_number": "4.0.2", "clean_text": "表注", "standard_code": "A"},
        base | {"id": "C3", "clause_number": "4.0.3", "clean_text": "其他版本", "standard_code": "B"},
    ]
    windows = text_windows(rows, 20, 0)
    vectors = {text: np.array([.8, .6] if text == "表注" else [1., 0.], dtype=np.float32) for _, _, text in windows}
    collection = "normative_clauses"
    _store_vectors(tmp_path, collection, "snapshot", windows, vectors, 2)
    hits = query_snapshot_vectors(
        tmp_path, {"qdrant": {"collection": collection}}, [1., 0.], "A", limit=2, unique_clauses=True,
    )
    assert [h["clause_id"] for h in hits] == ["C1", "C2"]
    assert all(h["snapshot_id"] == "snapshot" and h["standard_code"] == "A" for h in hits)
