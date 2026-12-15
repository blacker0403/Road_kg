"""Unit tests for v2 parser formula-boundary guard, continuation table linking, chunking, and DomainTokenizer."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from pavement_knowledge.config import find_project_root
from pavement_knowledge.knowledge_extraction.standards_parser import (
    STANDARD_SPECS,
    _parse_markdown_standard_clauses,
    link_continuation_tables,
)
from pavement_knowledge.retrieval.chunking import DomainTokenizer, build_clause_chunks


def test_formula_boundary_guard_prevents_jtg5220_appendix_swallowing():
    root = find_project_root()
    spec = next(s for s in STANDARD_SPECS if s.id == "STD_JTG_5220_2020")
    lines = (root / spec.relative_path).read_text("utf-8").splitlines()
    clauses = _parse_markdown_standard_clauses(
        spec, "SRC", "hash", lines, guard_formula_boundaries=True
    )
    assert len(clauses) > 850
    max_formula_len = max(len(c["clean_text"]) for c in clauses if c["clause_type"] == "formula")
    assert max_formula_len < 2000
    assert any(c.get("clause_number", "").startswith("附录L") for c in clauses)
    assert any(c.get("clause_number", "").startswith("附录N") for c in clauses)


def test_continuation_table_linking_and_row_group_header_repetition():
    spec = replace(STANDARD_SPECS[0], relative_path="std.md", id="STD_TEST", actual_code="JTG 5421-2018")
    md = [
        "## 1 总则",
        "1.0.1 一般规定。",
        "表B.0.2 养护对策与结构层位",
        "| 养护对策 | 结构层位 | 材料 |",
        "| --- | --- | --- |",
    ] + [f"| 对策{i} | 上面层 | SMA-13 |" for i in range(1, 14)] + [
        "",
        "注：高速公路按规范执行。",
        "",
        "续表B.0.2",
        "| 养护对策 | 结构层位 | 材料 |",
        "| --- | --- | --- |",
        "| 对策14 | 下面层 | AC-20 |",
    ]
    clauses = _parse_markdown_standard_clauses(spec, "SRC", "hash", md, guard_formula_boundaries=True)
    link_continuation_tables(clauses)
    tables = [c for c in clauses if c["clause_type"] == "table"]
    assert len(tables) == 2
    assert tables[1]["continuation_of_clause_id"] == tables[0]["id"]
    assert tables[1]["id"] in tables[0]["continuation_clause_ids"]

    chunks = build_clause_chunks(
        clauses,
        text_target_chars=180,
        text_max_chars=220,
        text_overlap_chars=30,
        table_rows_per_chunk=5,
        include_section_headers=False,
    )
    assert not any(ch.clause_type == "section_header" for ch in chunks)
    main_tbl_chunks = [ch for ch in chunks if ch.parent_clause_id == tables[0]["id"]]
    assert len(main_tbl_chunks) == 3  # 13 rows / 5 per chunk
    for ch in main_tbl_chunks:
        assert "[标准: JTG 5421-2018" in ch.text
        assert "| 养护对策 | 结构层位 | 材料 |" in ch.text
        assert "注：高速公路按规范执行。" in ch.text


def test_domain_tokenizer_preserves_engineering_terms_and_standard_codes():
    root = find_project_root()
    tok = DomainTokenizer(root)
    tokens = tok.tokenize("按照JTG 5210-2018表4.0.2评估高韧超薄磨耗层的PCI和RQI指标")
    assert "jtg5210-2018" in tokens
    assert "表4.0.2" in tokens
    assert "高韧超薄磨耗层" in tokens
    assert "pci" in tokens
    assert "rqi" in tokens
