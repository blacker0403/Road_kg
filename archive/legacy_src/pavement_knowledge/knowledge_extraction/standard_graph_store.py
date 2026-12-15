"""Build and publish an independently versioned Neo4j/Qdrant standard graph."""

from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

from neo4j import GraphDatabase
from qdrant_client import QdrantClient, models
import yaml

from pavement_knowledge.config import load_retrieval_settings
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, _serialize_neo4j_prop
from pavement_knowledge.retrieval.chunking import build_clause_chunks
from pavement_knowledge.retrieval.text import encode, read_lines

from .standard_graph import StandardGraph, graph_id, text_windows
from .standard_graph_sources import file_hash, read_standard_sources


EXPORTS = ("nodes.jsonl", "edges.jsonl", "evidence.jsonl", "quarantine.jsonl")


def load_settings(root):
    return yaml.safe_load((root / "configs/standard_graph.yaml").read_text("utf-8"))


def build_snapshot(root):
    settings = load_settings(root)
    retrieval = load_retrieval_settings(root)
    embedding = dict(retrieval["embedding"])
    v2_chunk_cfg = retrieval.get("v2", {}).get("chunking", {})
    policy = settings["encoder"]
    split = {
        "text_target_chars": int(v2_chunk_cfg.get("text_target_chars", 450)),
        "text_max_chars": int(v2_chunk_cfg.get("text_max_chars", 550)),
        "text_overlap_chars": int(v2_chunk_cfg.get("text_overlap_chars", 80)),
        "table_rows_per_chunk": int(v2_chunk_cfg.get("table_rows_per_chunk", 6)),
        "include_section_headers": bool(v2_chunk_cfg.get("include_section_headers", False)),
        "max_tokens": int(v2_chunk_cfg.get("max_tokens", 512)),
    }
    embedding["max_tokens"] = split["max_tokens"]
    standards, clauses, quarantine, inputs = read_standard_sources(root, settings["additional_standards"])
    llm_edges_path = root / "results/standard_graph/llm_candidate_edges.jsonl"
    llm_candidate_edges = read_lines(llm_edges_path) if llm_edges_path.is_file() else []
    vocabulary_paths = (
        "ontology/concept_dictionary.yaml",
        "ontology/treatment_taxonomy.yaml",
        "ontology/rules/verified_standard_rules.yaml",
    )
    concepts, taxonomy, rules = [yaml.safe_load((root / path).read_text("utf-8")) for path in vocabulary_paths]
    for path in vocabulary_paths + (
        "configs/standard_graph.yaml",
        "src/pavement_knowledge/knowledge_extraction/standards_parser.py",
        "src/pavement_knowledge/knowledge_extraction/standard_graph_sources.py",
        "src/pavement_knowledge/knowledge_extraction/standard_graph.py",
        "src/pavement_knowledge/retrieval/chunking.py",
        "src/pavement_knowledge/retrieval/embedding_worker.py",
    ):
        inputs[path] = file_hash(root / path)
    if llm_edges_path.is_file():
        inputs["results/standard_graph/llm_candidate_edges.jsonl"] = file_hash(llm_edges_path)

    model = Path(embedding["model"])
    weights = sorted(model.glob("*.safetensors")) or sorted(model.glob("pytorch_model*.bin"))
    if not weights:
        raise FileNotFoundError(f"No local encoder weights in {model}")
    model_files = weights + sorted(
        path for path in model.iterdir() if path.is_file() and (
            path.name in {"config.json", "special_tokens_map.json", "sentencepiece.bpe.model", "vocab.txt"}
            or path.name.startswith("tokenizer")
        )
    )
    runtime = json.loads(subprocess.check_output(
        [embedding["python"], "-c",
         "import importlib.metadata as m, json, platform, torch; "
         "print(json.dumps({'python': platform.python_version(), 'torch': m.version('torch'), "
         "'transformers': m.version('transformers'), 'tokenizers': m.version('tokenizers'), "
         "'device': 'cuda' if torch.cuda.is_available() else 'cpu'}))"],
        text=True,
    ))
    signature = {
        "schema_version": 1,
        "inputs_sha256": inputs,
        "encoder": policy | {
            "pooling": "normalized_cls",
            "files_sha256": {path.name: file_hash(path) for path in model_files},
            "batch_size": embedding["batch_size"], "max_tokens": embedding["max_tokens"],
            "runtime": runtime,
        },
        "split": split,
    }
    snapshot_id = graph_id("normative_", json.dumps(signature, sort_keys=True, ensure_ascii=False))
    base = root / settings["snapshots"]
    output = base / snapshot_id
    if output.is_dir():
        verify_snapshot(output)
        return output
    base.mkdir(parents=True, exist_ok=True)
    graph = StandardGraph(standards, clauses, quarantine, concepts, taxonomy, rules["rules"])
    windows = text_windows(clauses, retrieval["text"]["chunk_chars"], retrieval["text"]["overlap_chars"])
    v2_chunks = build_clause_chunks(
        clauses,
        text_target_chars=split["text_target_chars"],
        text_max_chars=split["text_max_chars"],
        text_overlap_chars=split["text_overlap_chars"],
        table_rows_per_chunk=split["table_rows_per_chunk"],
        include_section_headers=split["include_section_headers"],
    )
    texts = list(dict.fromkeys([ch.text for ch in v2_chunks] + [text for _, _, text in windows] + graph.encoder_inputs()))
    print(f"BGE-M3: {len(texts)} distinct texts, {len(v2_chunks)} structure-aware Qdrant chunks", flush=True)
    embeddings = encode(texts, embedding)
    vectors = dict(zip(texts, embeddings, strict=True))
    graph.add_encoder_candidates(vectors, windows, policy)
    if llm_candidate_edges:
        graph.add_llm_candidates(llm_candidate_edges)

    with TemporaryDirectory(dir=base) as folder:
        staged = Path(folder) / snapshot_id
        staged.mkdir()
        collection = "normative_clauses"
        _store_v2_chunks(staged, collection, snapshot_id, v2_chunks, clauses, vectors, embeddings.shape[1])
        chunk_rows = [
            {
                "chunk_id": ch.chunk_id,
                "clause_id": ch.parent_clause_id,
                "standard_code": ch.standard_code,
                "clause_number": ch.clause_number,
                "clause_type": ch.clause_type,
                "review_status": graph.clauses[ch.parent_clause_id]["review_status"],
                "locator": ch.metadata.get("locator"),
                "pdf_page": ch.metadata.get("pdf_page"),
                "text": ch.text,
            }
            for ch in v2_chunks
        ]
        (staged / "chunks.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in chunk_rows),
            "utf-8",
        )
        outputs = zip(EXPORTS, (graph.nodes.values(), graph.edges.values(), graph.evidence.values(), quarantine))
        for filename, rows in outputs:
            (staged / filename).write_text(
                "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows), "utf-8"
            )
        manifest = signature | {
            "snapshot_id": snapshot_id, "standards": len(standards),
            "clauses_by_standard": dict(Counter(c["standard_code"] for c in clauses)),
            "nodes": len(graph.nodes), "edges": len(graph.edges), "evidence": len(graph.evidence),
            "nodes_by_label": dict(Counter(label for node in graph.nodes.values() for label in node["labels"])),
            "edges_by_type": dict(Counter(edge["type"] for edge in graph.edges.values())),
            "issues": graph.issues, "quarantined_sources": len(quarantine),
            "qdrant": {"collection": collection, "vectors": len(v2_chunks), "dimension": embeddings.shape[1]},
            "exports_sha256": {filename: file_hash(staged / filename) for filename in EXPORTS},
        }
        (staged / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")
        try:
            staged.rename(output)
        except OSError:
            if not output.is_dir():
                raise
            verify_snapshot(output)
    return output


def _store_v2_chunks(directory, collection, snapshot_id, chunks, clauses_list, vectors, dimension):
    clause_map = {c["id"]: c for c in clauses_list}
    with closing(QdrantClient(path=str(directory / "qdrant"))) as client:
        client.create_collection(collection, vectors_config=models.VectorParams(
            size=dimension, distance=models.Distance.COSINE
        ))
        client.upload_collection(
            collection_name=collection,
            ids=range(len(chunks)),
            vectors=(vectors[ch.text] for ch in chunks),
            payload=(
                {
                    "snapshot_id": snapshot_id,
                    "chunk_id": ch.chunk_id,
                    "clause_id": ch.parent_clause_id,
                    "standard_code": ch.standard_code,
                    "clause_number": ch.clause_number,
                    "review_status": clause_map[ch.parent_clause_id]["review_status"],
                    "clause_type": ch.clause_type,
                    "relative_path": clause_map[ch.parent_clause_id]["relative_path"],
                    "pdf_page": ch.metadata.get("pdf_page"),
                    "file_sha256": clause_map[ch.parent_clause_id]["file_sha256"],
                    "locator": ch.metadata.get("locator"),
                    "start_char": 0,
                    "text": ch.text,
                }
                for ch in chunks
            ),
            wait=True,
        )
        if client.count(collection, exact=True).count != len(chunks):
            raise RuntimeError("Stored Qdrant count differs from the source chunk count")


def _store_vectors(directory, collection, snapshot_id, windows, vectors, dimension):
    with closing(QdrantClient(path=str(directory / "qdrant"))) as client:
        client.create_collection(collection, vectors_config=models.VectorParams(
            size=dimension, distance=models.Distance.COSINE
        ))
        client.upload_collection(
            collection_name=collection, ids=range(len(windows)),
            vectors=(vectors[text] for _, _, text in windows),
            payload=(
                {"snapshot_id": snapshot_id, "clause_id": clause["id"], "standard_code": clause["standard_code"],
                 "clause_number": clause["clause_number"], "review_status": clause["review_status"],
                 "clause_type": clause["clause_type"], "relative_path": clause["relative_path"],
                 "pdf_page": clause.get("pdf_page"), "file_sha256": clause["file_sha256"],
                 "locator": clause["page_or_location"], "start_char": start, "text": text}
                for clause, start, text in windows
            ), wait=True,
        )
        if client.count(collection, exact=True).count != len(windows):
            raise RuntimeError("Stored Qdrant count differs from the source chunk count")


def verify_snapshot(directory):
    manifest = json.loads((directory / "manifest.json").read_text("utf-8"))
    if directory.name != manifest["snapshot_id"]:
        raise ValueError("Snapshot directory differs from its manifest ID")
    for filename in EXPORTS:
        if file_hash(directory / filename) != manifest["exports_sha256"][filename]:
            raise ValueError(f"Snapshot export differs from manifest: {filename}")
    if not (directory / "qdrant" / "meta.json").is_file():
        raise FileNotFoundError("Missing snapshot Qdrant data")
    return manifest


def search_snapshot(root, directory, query, standard_code=None):
    manifest = verify_snapshot(directory)
    embedding = load_retrieval_settings(root)["embedding"]
    for name, expected in manifest["encoder"]["files_sha256"].items():
        if file_hash(Path(embedding["model"]) / name) != expected:
            raise ValueError(f"Search encoder differs from snapshot: {name}")
    embedding["max_tokens"] = manifest["encoder"]["max_tokens"]
    vector = encode([query], embedding)[0].tolist()
    return query_snapshot_vectors(directory, manifest, vector, standard_code)


def query_snapshot_vectors(directory, manifest, vector, standard_code=None, *, limit=8, unique_clauses=False):
    filters = models.Filter(must=[models.FieldCondition(
        key="standard_code", match=models.MatchValue(value=standard_code)
    )]) if standard_code else None
    with closing(QdrantClient(path=str(directory / "qdrant"))) as client:
        points = client.query_points(
            collection_name=manifest["qdrant"]["collection"], query=vector, query_filter=filters,
            limit=limit * 5 if unique_clauses else limit, with_payload=True,
        ).points
    hits = []
    seen = set()
    for point in points:
        clause = point.payload["clause_id"]
        if unique_clauses and clause in seen:
            continue
        seen.add(clause)
        hits.append({"score": point.score, **point.payload})
        if len(hits) == limit:
            break
    return hits


def _group_rows(nodes, edges, evidence):
    node_groups, edge_groups, proof = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in evidence:
        proof[row["edge_id"]].append(row)
    for row in nodes:
        labels = row["labels"]
        if any(not re.fullmatch(r"[A-Z][A-Za-z]*", label) for label in labels):
            raise ValueError("Invalid normative node label")
        props = {k: _serialize_neo4j_prop(v) for k, v in row.items() if k not in {"id", "labels"}}
        node_groups[tuple(labels)].append({"id": row["id"], "props": props})
    for row in edges:
        relation = row["type"]
        if not re.fullmatch(r"[A-Z][A-Z_]*", relation):
            raise ValueError("Invalid normative relation type")
        props = {k: _serialize_neo4j_prop(v) for k, v in row.items() if k not in {"id", "type", "source", "target"}}
        if not proof[row["id"]]:
            raise ValueError(f"Missing graph evidence: {row['id']}")
        props["evidence_json"] = json.dumps(proof[row["id"]], ensure_ascii=False)
        edge_groups[relation].append({k: row[k] for k in ("id", "source", "target")} | {"props": props})
    return node_groups, edge_groups


def _publish(tx, manifest, nodes, edges):
    snapshot = manifest["snapshot_id"]
    # Serialize publications and commit the current pointer together with all graph data.
    tx.run("MERGE (g:NormativeCatalog {id:'normative'}) SET g.snapshot_id=$sid", sid=snapshot).consume()
    for labels, rows in nodes.items():
        tx.run(
            f"UNWIND $rows AS row MERGE (n:NormativeNode {{snapshot_id:$sid, id:row.id}}) "
            f"SET n:{':'.join(labels)} SET n += row.props", rows=rows, sid=snapshot,
        ).consume()
    for relation, rows in edges.items():
        written = tx.run(
            "UNWIND $rows AS row "
            "MATCH (a:NormativeNode {snapshot_id:$sid, id:row.source}) "
            "MATCH (b:NormativeNode {snapshot_id:$sid, id:row.target}) "
            f"MERGE (a)-[r:{relation} {{id:row.id}}]->(b) SET r += row.props RETURN count(r) AS written",
            rows=rows, sid=snapshot,
        ).single(strict=True)["written"]
        if written != len(rows):
            raise ValueError(f"Missing endpoints or duplicate rows for {relation}")
    counts = tx.run(
        "MATCH (n:NormativeNode {snapshot_id:$sid}) "
        "OPTIONAL MATCH (n)-[r]->(:NormativeNode {snapshot_id:$sid}) "
        "RETURN count(DISTINCT n) AS nodes, count(r) AS edges", sid=snapshot,
    ).single(strict=True).data()
    if counts != {key: manifest[key] for key in ("nodes", "edges")}:
        raise ValueError(f"Neo4j graph does not match snapshot counts: {counts}")
    return {"snapshot_id": snapshot, **counts}


def publish_snapshot(root, directory):
    manifest = verify_snapshot(directory)
    nodes, edges, evidence, _ = [read_lines(directory / name) for name in EXPORTS]
    nodes_by_label, edges_by_type = _group_rows(nodes, edges, evidence)
    database = load_settings(root)["database"]
    config = Neo4jConfig.from_env(root)
    if not re.fullmatch(r"[a-z][a-z0-9-]+", database) or database in {"neo4j", "system", config.database}:
        raise ValueError("Choose a dedicated Normative Neo4j database in configs/standard_graph.yaml")
    if urlparse(config.uri).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("The normative graph must be published to a loopback Neo4j instance")
    if not config.has_configured_credentials():
        raise ValueError("Configure local Neo4j credentials in .env")
    with GraphDatabase.driver(config.uri, auth=(config.user, config.password)) as driver:
        with driver.session(database="system") as system:
            system.run(f"CREATE DATABASE `{database}` IF NOT EXISTS WAIT 30 SECONDS").consume()
        with driver.session(database=database) as session:
            if session.run(
                "MATCH (n) WHERE NOT n:NormativeNode AND NOT n:NormativeCatalog RETURN n.id LIMIT 1"
            ).peek() is not None:
                raise ValueError(f"{database} contains unrelated data")
            session.run(
                "CREATE CONSTRAINT normative_node IF NOT EXISTS FOR (n:NormativeNode) "
                "REQUIRE (n.snapshot_id, n.id) IS UNIQUE"
            ).consume()
            session.run(
                "CREATE CONSTRAINT normative_catalog IF NOT EXISTS FOR (n:NormativeCatalog) REQUIRE n.id IS UNIQUE"
            ).consume()
            result = session.execute_write(_publish, manifest, nodes_by_label, edges_by_type)
    return {"database": database, **result}
