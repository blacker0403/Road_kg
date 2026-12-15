"""One source of parent text for retrieval, graph expansion and citations."""

from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from pavement_knowledge.config import load_retrieval_settings
from pavement_knowledge.knowledge_extraction.standard_graph_sources import file_hash
from pavement_knowledge.knowledge_extraction.standards_parser import TRANSFORM_VERSION
from pavement_knowledge.retrieval.chunking import build_clause_chunks
from pavement_knowledge.retrieval.normative_index_v2 import load_v2_normative_corpus

from . import CONFIG, ROOT, SNAPSHOT, encode, read_jsonl, read_yaml
from .clause_relations_v3 import build_clause_relations_v3

BINDINGS = ("standard_edition_id", "source_file_sha256", "parser_version", "clause_id",
            "clause_content_sha256", "source_locator", "review_status", "valid_from", "valid_to")
FILES = ("clauses_v3.jsonl", "chunks_v3.jsonl", "graph_nodes_v3.jsonl", "graph_edges_v3.jsonl")


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _binding(row):
    return {key: row[key] for key in BINDINGS}


def _model_binding(config):
    model = Path(config["model"]) if config.get("model") else None
    files = {p.name: file_hash(p) for p in sorted(model.iterdir())
             if p.is_file() and p.suffix in (".safetensors", ".bin", ".json", ".model")} if model and model.is_dir() else {}
    return {"model": model.name if model else None, "version": digest(encode(files)) if files else None,
            "files_sha256": files, "config": {k: v for k, v in config.items() if k not in ("python", "model")},
            "status": "bound_not_executed" if files else "unavailable"}


def _table_notes(clause, lines):
    # Some manuscripts insert expanded OCR rows between a Markdown table and its note.
    for number in range(clause["end_line"] + 1, len(lines) + 1):
        text = lines[number - 1].strip()
        if not text or text.startswith(("表格行:", "表格行：")):
            continue
        if not re.match(r"^注\s*\d*\s*[:：]", text):
            break
        if text not in clause["table_footnotes"]:
            clause["table_footnotes"].append(text)
            clause.setdefault("additional_note_locators", []).append(f"{clause['relative_path']}#L{number}")


def parse_corpus(root):
    # This loader calls _parse_markdown_standard_clauses(guard_formula_boundaries=True)
    # and verifies each registered manuscript hash and every raw line span.
    standards, parsed = load_v2_normative_corpus(root)
    editions = {s["id"]: s for s in standards if s["relative_path"].startswith("data/standard/")}
    lines = {k: (root / s["relative_path"]).read_text("utf-8-sig").splitlines() for k, s in editions.items()}
    clauses = []
    for c in parsed:
        if c["standard_id"] not in editions:
            continue
        c.update(standard_edition_id=c["standard_id"], source_file_sha256=c["file_sha256"],
                 parser_version=TRANSFORM_VERSION + "+formula_guard", clause_id=c["id"],
                 clause_content_sha256=digest(c["raw_text"]), source_locator=c["page_or_location"],
                 valid_to=c.get("valid_to"))
        if c["clause_type"] == "table":
            _table_notes(c, lines[c["standard_id"]])
        clauses.append(c)
    return editions, clauses


def assert_content_parity(clauses, chunks, nodes):
    parents = {c["id"]: _binding(c) for c in clauses}
    if not parents or len(parents) != len(clauses) or len(nodes) != len(parents):
        raise ValueError("Empty, duplicate or missing clause/node")
    for records, key, field in ((clauses, "id", "raw_text"), (chunks, "parent_clause_id", "parent_text"),
                                (nodes, "id", "raw_text")):
        if {r[key] for r in records} != parents.keys():
            raise ValueError("Parent IDs differ across snapshot projections")
        for r in records:
            if (r[key] != r["clause_id"] or _binding(r) != parents[r[key]]
                    or digest(r[field]) != r["clause_content_sha256"]):
                raise ValueError(f"Parent text or binding mismatch: {r[key]}")
    return {"shared_ids": len(parents), "parity": 1.0, "mismatches": []}


def verify_snapshot_v3(directory):
    manifest = json.loads((directory / "snapshot_manifest.json").read_text())
    for name in FILES:
        if file_hash(directory / name) != manifest["outputs_sha256"][name]:
            raise ValueError(f"Snapshot drift: {name}")
    clauses, chunks, nodes = (read_jsonl(directory / name) for name in FILES[:3])
    parity = assert_content_parity(clauses, chunks, nodes)
    if parity != manifest["content_parity"] or manifest["clauses"] != [_binding(c) for c in clauses]:
        raise ValueError("Manifest parent bindings differ")
    return manifest


def build_snapshot_v3(root=ROOT):
    directory = root / SNAPSHOT
    directory.parent.mkdir(parents=True, exist_ok=True)
    settings = load_retrieval_settings(root)
    split = settings["v2"]["chunking"] | read_yaml(root / CONFIG)["chunking"]
    split.pop("max_tokens", None)
    editions, clauses = parse_corpus(root)
    edges = build_clause_relations_v3(clauses, root)
    parents = {c["id"]: c for c in clauses}
    chunks = []
    for chunk in build_clause_chunks(clauses, **split):
        parent = parents[chunk.parent_clause_id]
        chunks.append(asdict(chunk) | _binding(parent) | {"parent_text": parent["raw_text"],
                      "additional_note_locators": parent.get("additional_note_locators", [])})
    nodes = [_binding(c) | {k: c[k] for k in ("id", "raw_text", "standard_code", "clause_number", "clause_type",
                                            "pavement_type", "maintenance_stage") if k in c} for c in clauses]
    parity = assert_content_parity(clauses, chunks, nodes)
    sources = [CONFIG, "configs/standard_graph.yaml", "configs/retrieval_weights.yaml",
               "data/processed/standards.jsonl", "data/processed/clauses.jsonl", "ontology/clause_edge_reviews.jsonl",
               "src/pavement_knowledge/knowledge_extraction/standards_parser.py",
               "src/pavement_knowledge/knowledge_extraction/standard_graph_sources.py",
               "src/pavement_knowledge/retrieval/normative_index_v2.py",
               "src/pavement_knowledge/retrieval/clause_graph.py", "src/pavement_knowledge/retrieval/chunking.py",
               "src/pavement_knowledge/knowledge_v3/clause_relations_v3.py",
               "src/pavement_knowledge/knowledge_v3/normative_snapshot_v3.py"]
    dictionary = {p: file_hash(root / p) for p in ("ontology/concept_dictionary.yaml", "ontology/treatment_taxonomy.yaml")}
    with TemporaryDirectory(dir=directory.parent) as tmp:
        stage = Path(tmp)
        for name, records in zip(FILES, (clauses, chunks, nodes, edges), strict=True):
            (stage / name).write_text("".join(encode(r) + "\n" for r in records), encoding="utf-8")
        manifest = dict(version=3, standards=editions, clauses=[_binding(c) for c in clauses],
                        inputs_sha256={str(p): file_hash(root / p) for p in sources},
                        outputs_sha256={name: file_hash(stage / name) for name in FILES},
                        guard_formula_boundaries=True, chunking=split, content_parity=parity,
                        embedding=_model_binding(settings["embedding"]), reranker=_model_binding(settings["reranker"]),
                        dictionary=dict(version=digest(encode(dictionary)), files_sha256=dictionary, jieba=version("jieba")),
                        counts=dict(standards=len(editions), clauses=len(clauses), chunks=len(chunks), nodes=len(nodes),
                                    edges=len(edges), edge_status=Counter(e["review_status"] for e in edges)))
        manifest["snapshot_id"] = digest(encode(manifest))
        (stage / "snapshot_manifest.json").write_text(encode(manifest) + "\n", encoding="utf-8")
        verify_snapshot_v3(stage)
        if directory.exists():
            if verify_snapshot_v3(directory) != manifest:
                raise FileExistsError("Immutable v3 snapshot differs from current inputs")
        else:
            stage.rename(directory)
    return manifest
