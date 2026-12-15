import hashlib
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from qdrant_client import QdrantClient, models
from rank_bm25 import BM25Okapi


def read_lines(path):
    with path.open(encoding="utf8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def tokens(text):
    words = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.lower())
    return [
        token
        for word in words
        for token in (
            [word]
            if word.isascii() or len(word) == 1
            else [word[i : i + 2] for i in range(len(word) - 1)]
        )
    ]


def encode(texts, cfg):
    if not texts:
        return np.empty((0, 0), dtype=np.float32)
    if cfg.get("persistent", True) and Path(str(cfg["model"])).is_dir():
        try:
            from .model_client import get_model_client

            client = get_model_client(cfg)
            return client.encode(
                texts,
                batch_size=int(cfg.get("batch_size", 16)),
                max_tokens=int(cfg.get("max_tokens", 512)),
            )
        except Exception:
            if cfg.get("persistent_strict"):
                raise
    with TemporaryDirectory() as folder:
        task = Path(folder) / "texts.json"
        output = Path(folder) / "result.npy"
        task.write_text(json.dumps(texts, ensure_ascii=False), encoding="utf8")
        subprocess.run(
            [
                cfg["python"],
                str(Path(__file__).with_name("embedding_worker.py")),
                cfg["model"],
                str(task),
                str(output),
                str(cfg["batch_size"]),
                str(cfg["max_tokens"]),
            ],
            check=True,
        )
        return np.load(output)


def semantic_text(row):
    fields = [
        row.get(k)
        for k in (
            "pre_pavement_type",
            "pre_structure_category",
            "pre_base_category",
            "pre_wearing_material_code",
            "pre_base_material_code",
        )
    ]
    terms = [
        d.get("distress_name_cn") or d["distress_code"]
        for d in row.get("pre_distress_items", [])
    ]
    return " ".join(str(v) for v in fields + sorted(set(terms)) if v and v != "unknown")


def _index_signature(manifest):
    embedding = {
        key: value
        for key, value in manifest["embedding"].items()
        if key not in ("python", "model")
    }
    return {**manifest, "embedding": embedding}


class TextIndex:
    def __init__(self, processed, directory, config, build=False):
        self.cfg = config
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        corpus = processed / "clauses.jsonl"
        self.clauses = {c["id"]: c for c in read_lines(corpus)}
        self.standards = {s["id"]: s for s in read_lines(processed / "standards.jsonl")}
        self.chunks = []
        self.ids = []
        width = config["text"]["chunk_chars"]
        stride = width - config["text"]["overlap_chars"]
        for key, clause in self.clauses.items():
            text = clause["clean_text"]
            for start in range(0, len(text), stride):
                self.chunks.append(text[start : start + width])
                self.ids.append(key)
                if start + width >= len(text):
                    break
        self.bm25 = BM25Okapi([tokens(t) for t in self.chunks])
        manifest = directory / "manifest.json"
        digest = hashlib.sha256(corpus.read_bytes()).hexdigest()
        cases_path = processed / "maintenance_cases.jsonl"
        model_dir = Path(config["embedding"]["model"])
        with (model_dir / "pytorch_model.bin").open("rb") as weights:
            weights_hash = hashlib.file_digest(weights, "sha256").hexdigest()
        signature = dict(
            version=config["version"],
            corpus_sha256=digest,
            model_weights_sha256=weights_hash,
            cases_sha256=hashlib.sha256(cases_path.read_bytes()).hexdigest(),
            embedding=config["embedding"],
            split=config["text"],
            clauses=len(self.clauses),
            chunks=len(self.ids),
        )
        signature = _index_signature(signature)
        previous = json.loads(manifest.read_text("utf8")) if manifest.is_file() else None
        compatible = previous is not None and _index_signature(previous) == signature
        if not compatible and not build:
            raise ValueError("Rebuild P7 index for current corpus/model")

        # Existing collections were named using the original manifest, including paths.
        collection_signature = previous if compatible else signature
        self.db = QdrantClient(path=str(directory / "qdrant"))
        self.name = (
            "clauses_"
            + hashlib.sha256(
                json.dumps(collection_signature, sort_keys=True).encode()
            ).hexdigest()[:16]
        )
        if build and (
            not compatible
            or not self.db.collection_exists(self.name)
            or self.db.count(self.name).count != len(self.ids)
            or not all(
                (directory / name).exists()
                for name in ("case_semantics.npy", "case_semantics.json")
            )
        ):
            case_terms = sorted(
                {
                    semantic_text(c["retrospective_pre_state_features"])
                    for c in read_lines(cases_path)
                }
                - {""}
            )
            texts = list(dict.fromkeys(self.chunks + case_terms))
            vectors = encode(texts, config["embedding"])
            lookup = dict(zip(texts, vectors))
            if not self.db.collection_exists(self.name):
                self.db.create_collection(
                    self.name,
                    vectors_config=models.VectorParams(
                        size=vectors.shape[1], distance=models.Distance.COSINE
                    ),
                )
            self.db.upload_collection(
                self.name,
                ids=range(len(self.ids)),
                vectors=np.stack([lookup[t] for t in self.chunks]),
                payload=({"clause": key} for key in self.ids),
            )
            np.save(
                directory / "case_semantics.npy",
                np.stack([lookup[t] for t in case_terms]),
            )
            (directory / "case_semantics.json").write_text(
                json.dumps(case_terms, ensure_ascii=False), encoding="utf8"
            )
        if (
            not self.db.collection_exists(self.name)
            or self.db.count(self.name).count != len(self.ids)
        ):
            self.db.close()
            raise ValueError("Rebuild P7 index for current corpus/model")
        if not compatible:
            manifest.write_text(json.dumps(signature, indent=2), encoding="utf8")
        self.semantic = dict(
            zip(
                json.loads((directory / "case_semantics.json").read_text("utf8")),
                np.load(directory / "case_semantics.npy"),
            )
        )
        self.cache = {}

    def vector(self, text):
        if text not in self.cache:
            self.cache[text] = encode([text], self.cfg["embedding"])[0]
        return self.cache[text]

    def search(
        self,
        query,
        cutoff=None,
        standard=None,
        pavement=None,
        scope="expressway",
        limit=5,
        strict=False,
        method="hybrid",
    ):
        if method not in ("bm25", "dense", "hybrid"):
            raise ValueError(f"Unknown text retrieval method: {method}")
        allowed = set()
        for k, c in self.clauses.items():
            s = self.standards.get(c["standard_id"], {})
            if (
                c["review_status"] != "approved"
                or s.get("review_status") != "approved"
                or scope not in (s.get("highway_grades_applicable") or [])
            ):
                continue
            if standard and standard not in (s["id"], s["standard_code"]):
                continue
            if pavement and c["pavement_type"] not in (pavement, "composite"):
                continue
            if cutoff and (
                not c.get("valid_from")
                or c["valid_from"] > cutoff
                or (c.get("valid_to") and c["valid_to"] < cutoff)
                or (
                    s.get("superseded_year") and s["superseded_year"] <= int(cutoff[:4])
                )
            ):
                continue
            if strict and (not s.get("publish_date") or s["publish_date"] > cutoff):
                continue
            allowed.add(k)
        if not allowed:
            return []
        depth = max(limit, self.cfg["text"]["candidates"])
        lexical, dense = [], []
        if method in ("bm25", "hybrid"):
            scores = self.bm25.get_scores(tokens(query))
            lexical = [
                self.ids[i]
                for i in np.argsort(-scores, kind="stable")
                if self.ids[i] in allowed and scores[i] > 0
            ]
        if method in ("dense", "hybrid"):
            filt = models.Filter(
                must=[
                    models.FieldCondition(
                        key="clause", match=models.MatchAny(any=sorted(allowed))
                    )
                ]
            )
            points = self.db.query_points(
                self.name,
                query=self.vector(query).tolist(),
                query_filter=filt,
                limit=depth,
            ).points
            dense = [p.payload["clause"] for p in points]
        ranks = {}
        for channel, ranking in (
            ("bm25", lexical),
            ("dense", dense),
        ):
            for rank, k in enumerate(list(dict.fromkeys(ranking))[:depth], 1):
                ranks.setdefault(k, {})[channel] = rank
        merged = [
            (sum(1 / (self.cfg["text"]["rrf_k"] + rank) for rank in v.values()), k, v)
            for k, v in ranks.items()
        ]
        return [
            dict(
                id=k,
                rrf=score,
                ranks=v,
                standard=self.clauses[k]["standard_code"],
                locator=self.clauses[k]["page_or_location"],
                raw_text=self.clauses[k]["raw_text"],
                source_id=self.clauses[k]["source_id"],
            )
            for score, k, v in sorted(merged, reverse=True)[:limit]
        ]
