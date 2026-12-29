"""Contextual, local-only retrieval. The sparse index and public embeddings are derived views."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from functools import lru_cache
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Protocol, Sequence

import numpy as np
from rank_bm25 import BM25Okapi
import yaml

from ..agent_v5 import ROOT, domain_search
from ..agent_v5.evidence_selector import _clean, _clause as _legacy_clause, _clauses as _legacy_clauses, _codes
from ..agent_v5.regional_materials import TOPICS
from .domain_adapter import DomainResult
from .feature_flags import FeatureFlags
from .guardrails import untrusted_source
from .schemas import canonical

_LOCK = RLock()
_DEFAULT_CACHE = Path.home() / "Library/Caches/RoadAgent/v6_embeddings"


class DenseProvider(Protocol):
    def encode(self, texts: Sequence[str]) -> np.ndarray: ...


class RerankerProvider(Protocol):
    def score(self, query: str, texts: Sequence[str]) -> Sequence[float]: ...


def _setting(key, default):
    if value := os.getenv(key):
        return Path(value).expanduser()
    config = ROOT / ".env"
    if config.is_file():
        for line in config.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and name.strip() == key and value.strip():
                return Path(value.split(" #", 1)[0].strip().strip("'\"")).expanduser()
    return default


def model_path(reranker=False):
    key, name = ("PK_RERANKER_MODEL", "bge-reranker-v2-m3") if reranker else ("PK_EMBEDDING_PATH", "bge-m3")
    return _setting(key, Path.home() / "MyModels" / name).resolve()


@lru_cache(maxsize=8)
def _fingerprint(files):
    digest = sha256(b"bge-m3:cls:l2:max512:v1")
    for path, *_ in files:
        digest.update(path.name.encode())
        with path.open("rb") as stream:
            digest.update(file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def _files(path):
    return tuple((p, p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(path.iterdir())
                 if p.suffix in {".safetensors", ".bin", ".json", ".model"} and p.is_file())


class LocalBGE:
    """One HF model per role, loaded only on demand. No remote code, hub or daemon."""
    def __init__(self, path, reranker=False):
        import torch
        from transformers import AutoModel, AutoModelForSequenceClassification, AutoTokenizer

        self.reranker = reranker
        self.device = "mps" if torch.backends.mps.is_available() else "cpu"
        self.dtype = torch.float16 if self.device == "mps" else torch.float32
        self.tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        cls = AutoModelForSequenceClassification if reranker else AutoModel
        self.model = cls.from_pretrained(path, local_files_only=True, dtype=self.dtype).to(self.device).eval()
        self.fingerprint = _fingerprint(_files(path))
        self.fallbacks = 0

    def _forward(self, texts, query):
        import torch
        pairs = ([query] * len(texts), texts) if query is not None else (texts,)
        inputs = self.tokenizer(*pairs, padding=True, truncation=True, max_length=512,
                                return_tensors="pt").to(self.device)
        with torch.inference_mode():
            def infer():
                out = self.model(**inputs)
                tensor = out.logits.flatten() if self.reranker else out.last_hidden_state[:, 0, :]
                return tensor.float().cpu().numpy()
            result = infer()
            if not np.isfinite(result).all() and self.dtype == torch.float16:
                self.model.float()
                self.dtype = torch.float32
                self.fallbacks += 1
                result = infer()
            if not np.isfinite(result).all():
                raise ArithmeticError("模型产生非有限输出")
            return result

    def _batches(self, texts, query=None):
        # Sort by length to limit padding on unified memory. Restore the original corpus order.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        with _LOCK:
            batches = [self._forward([texts[i] for i in order[start:start+16]], query)
                       for start in range(0, len(texts), 16)]
        return np.concatenate(batches)[np.argsort(order)]

    def encode(self, texts):
        return self._batches(texts)

    def score(self, query, texts):
        return self._batches(texts, query)


@lru_cache(maxsize=2)
def _local_model(path, files, reranker):
    return LocalBGE(path, reranker)


def _model(reranker=False):
    path = model_path(reranker)
    with _LOCK:
        return _local_model(path, _files(path), reranker)


def _unit_vectors(values, n):
    vectors = np.asarray(values, dtype=np.float32)
    if vectors.ndim != 2 or len(vectors) != n or not vectors.shape[1] or not np.isfinite(vectors).all():
        raise ValueError("向量维数或数值无效")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or not (norms > 0).all():
        raise ValueError("无效向量长度")
    return vectors / norms


def _vectors(provider, texts, query_vector, digest):
    # Private reports never populate the shared public-standards cache.
    fingerprint = getattr(provider, "fingerprint", None)
    if not digest or not fingerprint:
        return _unit_vectors(provider.encode(texts), len(texts))
    directory = _setting("PK_V6_EMBED_CACHE_DIR", _DEFAULT_CACHE).resolve()
    if directory.is_relative_to(ROOT.resolve()):
        raise ValueError("向量缓存只能位于仓库外")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = sha256(canonical([fingerprint, digest]).encode()).hexdigest()
    path = directory / (key + ".npy")
    with _LOCK:
        if path.is_file() and not path.is_symlink():
            try:
                data = np.load(path, allow_pickle=False)
                if (data.dtype == np.float32 and data.shape == (len(texts), len(query_vector))
                        and np.allclose(np.linalg.norm(data, axis=1), 1, atol=1e-4)):
                    return data
            except (OSError, ValueError, EOFError):
                pass
        data = _unit_vectors(provider.encode(texts), len(texts))
        if data.shape[1] != len(query_vector):
            raise ValueError("查询与语料向量维度不一致")
        with NamedTemporaryFile(dir=directory, delete=False) as temp:
            pending = Path(temp.name)
            try:
                np.save(temp, data, allow_pickle=False)
                temp.flush()
                os.fsync(temp.fileno())
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)
        return data


@lru_cache(maxsize=1)
def _aliases():
    taxonomy = yaml.safe_load((ROOT / "ontology/treatment_taxonomy.yaml").read_text(encoding="utf-8"))
    return {t["id"]: tuple(dict.fromkeys([t["standard_name"], t["standard_name"].removeprefix("普通"),
                                          *t.get("aliases", [])]))
            for t in taxonomy["treatments"] if t.get("review_status") == "approved"}


@lru_cache(maxsize=1)
def _tokenizer():
    import jieba
    tokenizer = jieba.Tokenizer()
    for term in sorted({s for aliases in _aliases().values() for s in aliases} |
                       {"微表处", "车辙", "预处理", "封层", "路况指数", "弯沉", "罩面", "冻融"}):
        tokenizer.add_word(term, freq=100000)
    return tokenizer


def _tokens(text):
    return [s.casefold() for s in _tokenizer().cut_for_search(text, HMM=False)
            if s and any(ch.isalnum() for ch in s)]


class _Corpus:
    def __init__(self, texts, *, public=False, bodies=None):
        self.texts = texts
        # Project FTS and vectors index the same headings and body as the persistent store.
        # Keep the contextual prefix for BM25 and reranking in both paths.
        self.bodies = texts if bodies is None else bodies
        self.digest = sha256(canonical(self.bodies).encode()).hexdigest() if public else None
        tokens = [_tokens(t) for t in texts]
        self.bm25 = BM25Okapi(tokens) if tokens else None
        fts_tokens = tokens if bodies is None else map(_tokens, bodies)
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        with self.db:
            self.db.execute("CREATE VIRTUAL TABLE docs USING fts5(terms)")
            self.db.executemany("INSERT INTO docs(rowid, terms) VALUES (?,?)",
                                ((i+1, " ".join(words)) for i, words in enumerate(fts_tokens)))

    def close(self):
        self.db.close()

    def rank(self, index, query, allowed, exact, top_k, issues):
        if not allowed or self.bm25 is None:
            return [], 0
        words = list(dict.fromkeys(_tokens(query)))
        def order(scores, positive=False):
            return sorted((i for i in allowed if not positive or scores[i] > 0), key=lambda i: (-scores[i], i))
        channels = {"exact": order(exact, True), "bm25": order(self.bm25.get_scores(words), True)}
        if words:
            # Quote every token. MATCH never interprets user-supplied FTS operators.
            expr = " OR ".join('"' + word.replace('"', '""') + '"*' for word in words)
            with _LOCK:
                hits = self.db.execute("SELECT rowid FROM docs WHERE docs MATCH ? ORDER BY rank, rowid", (expr,))
                channels["fts5"] = [i-1 for i, in hits if i-1 in allowed]
        if index.flags.enable_dense_retrieval:
            try:
                provider = index.dense_provider or _model()
                vector = _unit_vectors(provider.encode([query]), 1)[0]
                matrix = _vectors(provider, self.bodies, vector, self.digest)
                channels["dense"] = order(matrix @ vector)
            except Exception:
                issues.append(dict(code="dense_model_unavailable", message="本地向量不可用，保留稀疏检索。"))
        return _fused_rank(index, query, self.texts, channels, top_k, issues)


def _fused_rank(index, query, texts, channels, top_k, issues):
    scores, sources = defaultdict(float), defaultdict(list)
    for name, ranking in channels.items():
        for rank, i in enumerate(ranking, 1):
            scores[i] += 1 / (60 + rank)
            sources[i].append(name)
    ranked = sorted(scores, key=lambda i: (-scores[i], i))
    reranked = 0
    if ranked and index.flags.enable_reranker:
        try:
            head = ranked[:max(4*top_k, 20)]
            reranker = index.reranker_provider or _model(True)
            logits = np.asarray(reranker.score(query, [texts[i] for i in head]))
            if logits.shape != (len(head),) or not np.isfinite(logits).all():
                raise ValueError("重排结果无效")
            ranked[:len(head)] = [head[i] for i in np.argsort(-logits, kind="stable")]
            reranked = len(head)
        except Exception:
            issues.append(dict(code="reranker_unavailable", message="本地重排不可用，保留融合排序。"))
    return [(i, sources[i]) for i in ranked], reranked


def _prefix(row, parent):
    return (f"[{row['standard_code']} | 生效:{row['effective_year']} | {parent} > {row['section_title'] or ''} | "
            f"路面:{row['pavement_type']} | 表头:{'、'.join(row['table_headers'])} | "
            f"指标:{'、'.join(row['referenced_indicators'])}]")


def _rule_summary(rule):
    fields = ("rule_id", "source_clause_id", "treatment_id", "deontic_level", "rule_modality",
              "effective_year", "referenced_indicators")
    result = {k: rule[k] for k in fields if k in rule}
    ast = rule["conditions_ast"]
    conditions = []
    for item in ast["conditions"]:
        leaf = {k: item[k] for k in ("field", "operator", "grade_values", "unit", "deontic_level",
                                     "pretreatment_code", "resolved_by", "when", "l2_core_required", "value_from", "supersedes_codes") if k in item}
        if "value" in item:
            leaf["value" if isinstance(item["value"], list) else "threshold"] = item["value"]
        conditions.append(leaf)
    result["conditions_ast"] = dict(logic=ast["logic"], conditions=conditions)
    return result


def _verified(rule, root):
    return all(domain_search.check_span(s["source_locator"], s["raw_source_excerpt"], root)
               for s in [rule, *rule.get("source_spans", [])])


_QUARANTINED_CODES = {"JTG 5211-2024", "GD-ADMIN-MEASURES", "GD-APPENDIX-A-COST"}


def _searchable_v43(row):
    return (row["standard_code"] not in _QUARANTINED_CODES and row["review_status"] == "approved"
            and row.get("retrieval_tier") == "approved_normative" and row.get("verbatim_check_status") == "matched")


def _searchable_v42(row, include_pending):
    code = row["standard_code"]
    if code in _QUARANTINED_CODES:
        return False
    if row.get("verbatim_check_status") != "matched":
        return False
    if code in {"JTG 5210-2018", "JTG/T 5521-2019"}:
        return (include_pending and row["review_status"] == "pending_review"
                and row.get("retrieval_tier") == "verbatim_verified_pending_human_signoff")
    return row["review_status"] == "approved" and row.get("retrieval_tier") == "approved_normative"


class _Standards:
    def __init__(self, root=ROOT, *, corpus_version: str = "v4_1", corpus_path: Path | None = None,
                 include_verbatim_verified_pending: bool = False):
        self.root = root
        paths = {"v4_1": "data/processed/clauses.jsonl",
                 "v4_2": "data/knowledge_v4_2/normative_corpus_v4_2.jsonl",
                 "v4_3": "data/knowledge_v4_3/normative_corpus_v4_3.jsonl"}
        if corpus_version not in paths:
            raise ValueError(f"Unknown corpus version: {corpus_version}")
        if (type(include_verbatim_verified_pending) is not bool
                or include_verbatim_verified_pending and corpus_version != "v4_2"):
            raise ValueError("include_verbatim_verified_pending requires a boolean and v4_2 for opt-in")
        self.include_verbatim_verified_pending = include_verbatim_verified_pending
        self.corpus_version = corpus_version
        self.corpus_path = root / (corpus_path or paths[corpus_version])
        self.legacy = (root == ROOT and corpus_version == "v4_1"
                       and self.corpus_path.resolve() == (ROOT / paths["v4_1"]).resolve())
        content = self.corpus_path.read_bytes()
        self.corpus_sha256 = sha256(content).hexdigest()
        rows = list(map(json.loads, content.splitlines()))
        self.rows, self.quarantine = [], {}
        for row in rows:
            if corpus_version == "v4_3":
                searchable = _searchable_v43(row)
            elif corpus_version == "v4_2":
                searchable = _searchable_v42(row, include_verbatim_verified_pending)
            else:
                searchable = row["review_status"] == "approved"
            if searchable:
                self.rows.append(row)
            else:
                self.quarantine[row["id"]] = row["standard_code"]
        self.by_id = {r["id"]: r for r in self.rows}
        if (len(self.by_id) != len(self.rows) or self.by_id.keys() & self.quarantine.keys()
                or any(r["standard_code"] in {"JTG 5211-2024", "GD-ADMIN-MEASURES"} for r in self.rows)):
            raise ValueError("Ambiguous or quarantined normative corpus")
        self.normalized_ids = {_clean(key): key for key in (*self.by_id, *self.quarantine)}
        self.cards = domain_search._index(False)[0] if self.legacy else {
            c["id"]: dict(id=c["id"], standard=c["standard_code"], clause_number=c["clause_number"],
                          review_status=c["review_status"], valid_from=c["valid_from"],
                          text=c.get("verbatim_text", c["raw_text"]),
                          source_locator=c["page_or_location"]) for c in self.rows}
        if corpus_version in {"v4_2", "v4_3"}:
            for key, card in self.cards.items():
                card.update(retrieval_tier=self.by_id[key]["retrieval_tier"], verbatim_verified=True)
        self.edges, self.rules = defaultdict(list), defaultdict(list)
        self.source_years = {row["page_or_location"].partition("#")[0]: row["effective_year"] for row in self.rows}
        with (root / "ontology/clause_edge_reviews_v4.jsonl").open(encoding="utf-8") as stream:
            for e in map(json.loads, stream):
                if (e["review_status"] == "approved" and e["from_clause_id"] in self.by_id
                        and all(self._edge_span(s) for s in e.get("source_spans", []))):
                    self.edges[e["from_clause_id"]].append({k: e[k] for k in (
                        "edge_id", "from_clause_id", "relation_type", "to_id")})
        path = root / "ontology/rules/verified_standard_rules_v4_1.yaml"
        for rule in yaml.safe_load(path.read_text(encoding="utf-8"))["rules"]:
            key = rule["source_clause_id"]
            c = self.by_id.get(key)
            if (c and c["review_status"] == "approved" and rule["review_status"] == "active" and not rule["synthetic"]
                    and rule["standard_version"] == c["standard_code"] and rule["effective_year"] == c["effective_year"]
                    and rule["source_clause_number"] == c["clause_number"] and rule["raw_source_excerpt"] == c["raw_text"]
                    and _verified(rule, root)):
                self.rules[key].append(rule)
        self.inventory = dict(Counter(r["review_status"] for r in rows),
                              rules=sum(map(len, self.rules.values())), edges=sum(map(len, self.edges.values())))
        if corpus_version in {"v4_2", "v4_3"}:
            self.inventory["searchable"] = len(self.rows)
        texts = []
        self.footnotes = {}
        for row in self.rows:
            key, parent = row["id"], self.by_id.get(row["parent_clause_id"], {})
            if not self.legacy and corpus_version == "v4_1" and "start_line" in row:
                # Mounted legacy exports include page labels and blank separators in
                # their locators. Retain only the lines occupied by the quoted text.
                card = self.cards[key]
                path = row["page_or_location"].partition("#")[0]
                start, text = row["start_line"], card["text"]
                stop = start + text.count("\n")
                locator = f"{path}#L{start}-L{stop}"
                card["source_locator"] = locator
                if domain_search.check_span(locator, text + "  ", root):
                    card["text"] = text + "  "
            row["contextual_prefix"] = _prefix(row, parent.get("section_title") or parent.get("clause_number") or "")
            # A table's note may be a separate verified Markdown span outside its own line range.
            notes = {s: self.cards[key]["source_locator"] for s in row["table_footnotes"] if s in row["raw_text"]}
            for span in row.get("supplemental_spans", []):
                if span["kind"] == "table_note":
                    notes[span["raw_source_excerpt"]] = span["source_locator"]
            terms = []
            for rule in self.rules.get(key, []):
                terms.extend([rule["treatment_id"], *_aliases().get(rule["treatment_id"], ()), rule["deontic_level"]])
                terms.extend(c["field"] for c in rule["conditions_ast"]["conditions"])
                for span in rule.get("source_spans", []):
                    locator, text = span["source_locator"], span["raw_source_excerpt"]
                    if (locator.partition("#")[0] == rule["source_locator"].partition("#")[0]
                            and text.lstrip().startswith("注")):
                        notes[text] = locator
            self.footnotes[key] = notes
            texts.append("\n".join([row["contextual_prefix"], row["clean_text"], *notes, " ".join(dict.fromkeys(terms))]))
        self.corpus = _Corpus(texts, public=root == ROOT)
        if self.corpus.digest:
            # Bind both the exact source file and the contextual rendering to the cache.
            identity = [corpus_version, self.corpus_sha256, self.corpus.digest]
            if corpus_version == "v4_2":
                identity.append(include_verbatim_verified_pending)
            self.corpus.digest = sha256(canonical(identity).encode()).hexdigest()

    def _edge_span(self, span):
        locator, text = span["source_locator"], span["raw_source_excerpt"]
        if domain_search.check_span(locator, text, self.root):
            return True
        # Some reviewed line ranges include a final blank. Accept only the
        # unchanged excerpt at the same first line, verified against both ranges.
        card = self.cards.get(span["clause_id"])
        return bool(card and card["text"] == text
                    and card["source_locator"].partition("-L")[0] == locator.partition("-L")[0]
                    and domain_search.check_span(locator, text + "\n", self.root)
                    and domain_search.check_span(card["source_locator"], text, self.root))

    def eligible(self, key, year):
        row = self.by_id.get(key)
        return bool(row and (year is None or row["effective_year"] is not None and row["effective_year"] <= year))

    def evidence_year(self, rule, as_of_year=None):
        # A cross-standard supporting span can postdate the primary table. When querying
        # at as_of_year, retain primary/contemporary evidence and drop post-cutoff spans.
        primary_year = rule.get("effective_year")
        if primary_year is None:
            return None
        span_years = []
        for s in rule.get("source_spans", []):
            sy = self.source_years.get(s["source_locator"].partition("#")[0])
            if sy is None:
                if as_of_year is None:
                    return None
                continue
            if as_of_year is None or sy <= as_of_year:
                span_years.append(sy)
        return max([primary_year, *span_years])

    def _rule_verified_for_year(self, rule, as_of_year=None):
        if as_of_year is None:
            return _verified(rule, self.root)
        primary_year = rule.get("effective_year")
        if primary_year is None or primary_year > as_of_year:
            return False
        if not domain_search.check_span(rule["source_locator"], rule["raw_source_excerpt"], self.root):
            return False
        for s in rule.get("source_spans", []):
            sy = self.source_years.get(s["source_locator"].partition("#")[0])
            if sy is not None and sy <= as_of_year and not domain_search.check_span(
                    s["source_locator"], s["raw_source_excerpt"], self.root):
                return False
        return True

    def max_year(self, row):
        links = [row.get(k) for k in ("parent_clause_id", "prev_clause_id", "next_clause_id")]
        links.extend(e["to_id"] for e in row.get("related_edges", []))
        years = [row["effective_year"], *(self.by_id.get(k, {}).get("effective_year") for k in links if k),
                 *(r["evidence_year"] for r in row.get("matched_rules", []))]
        return None if None in years else max(years)

    def _anchor(self, key):
        card = self.cards.get(key)
        if (card and card.get("standard") and (card.get("review_status") == "approved"
                or self.include_verbatim_verified_pending and card.get("review_status") == "pending_review"
                and card.get("verbatim_verified") is True)
                and domain_search.check_span(card["source_locator"], card["text"], self.root)):
            return card

    def render(self, row, channels, year, include_rules, expand_edges, expand_neighbors, treatment):
        key = row["id"]
        card = self._anchor(key)
        if not card:
            return None
        answer = dict(clause_id=key, standard_code=row["standard_code"], clause_number=row["clause_number"],
                      clause_title=row["section_title"], effective_year=row["effective_year"], anchor_verified=True,
                      review_status=card["review_status"], retrieval_channels=channels, table_headers=row["table_headers"])
        if self.corpus_version in {"v4_2", "v4_3"}:
            answer.update(verbatim_verified=True, retrieval_tier=card["retrieval_tier"])
        links = ("parent_clause_id", "prev_clause_id", "next_clause_id")
        neighbors = []
        for name in links:
            other = row[name]
            if self.eligible(other, year):
                answer[name] = other
                if expand_neighbors and other not in neighbors:
                    neighbors.append(other)
        if expand_edges:
            answer["related_edges"] = [dict(e) for e in self.edges.get(key, ())
                if (self.eligible(e["to_id"], year) or (year is None and e["to_id"] not in self.quarantine
                    and e["to_id"] in self.cards and self.cards[e["to_id"]].get("review_status") == "approved"))
                and (self.corpus_version != "v4_3" or self._anchor(e["to_id"]))]
        if include_rules:
            answer["matched_rules"] = [_rule_summary(r) | {"evidence_year": self.evidence_year(r, year)}
                                       for r in self.rules.get(key, ())
                                       if (not treatment or r["treatment_id"] == treatment)
                                       and (year is None or (self.evidence_year(r, year) or 9999) <= year)
                                       and self._rule_verified_for_year(r, year)]
        if expand_neighbors:
            answer["neighbors"] = [dict(clause_id=k, clause_number=c["clause_number"], anchor_verified=True,
                                        source_locator=c["source_locator"],
                                        text=untrusted_source(c["text"], k, "verbatim_clause"))
                                   for k in neighbors if (c := self._anchor(k))]
            if self.corpus_version in {"v4_2", "v4_3"}:
                for neighbor in answer["neighbors"]:
                    source = self.cards[neighbor["clause_id"]]
                    neighbor.update(review_status=source["review_status"], verbatim_verified=True,
                                    retrieval_tier=source["retrieval_tier"])
        notes = {note: loc for note, loc in self.footnotes[key].items()
                 if (loc == card["source_locator"] and note in card["text"])
                 or domain_search.check_span(loc, note, self.root)}
        answer.update(table_footnotes=[untrusted_source(note, key, "table_footnote") for note in notes],
                      footnote_locators=list(notes.values()), contextual_prefix=row["contextual_prefix"],
                      tags=row["referenced_indicators"], kind="normative_clause", standard=card["standard"],
                      valid_from=card["valid_from"], source_locator=card["source_locator"],
                      excerpt=untrusted_source(card["text"][:160], key, "excerpt"),
                      text=untrusted_source(card["text"], key, "verbatim_clause"))
        return answer


@lru_cache(maxsize=6, typed=True)
def _standards(corpus_version="v4_1", include_verbatim_verified_pending=False):
    return _Standards(corpus_version=corpus_version,
                      include_verbatim_verified_pending=include_verbatim_verified_pending)


def _compact_code(code):
    return re.sub(r"\s+", "", _clean(code))


# Typed formula/table identifiers retain the sub-number and appendix prefix.
_SUBCLAUSE = re.compile(r"(式|表)\(?((?:\d+|[A-Z])(?:\.\d+)+(?:-\d+)?|\d{3})\)?(?![.\d-])")


def _clauses(query):
    """Keep explicit equation and table numbers separate from their parent clauses."""
    return {prefix + number for prefix, number in _SUBCLAUSE.findall(_compact_code(query))}


def _clause(row):
    match = _SUBCLAUSE.fullmatch(_compact_code(row["clause_number"] or ""))
    return "".join(match.groups()) if match else None


class KnowledgeIndex:
    def __init__(self, *, flags=None, dense_provider: DenseProvider | None = None,
                 reranker_provider: RerankerProvider | None = None, standards=None,
                 corpus_version: str = "v4_1", corpus_path: Path | None = None,
                 include_verbatim_verified_pending: bool = False):
        self.flags = flags or FeatureFlags()
        if standards is None and corpus_path is None and corpus_version == "v4_1":
            corpus_version = self.flags.default_corpus_version
        if corpus_version != "v4_1" or corpus_path is not None or include_verbatim_verified_pending is not False:
            if standards is not None:
                raise ValueError("Cannot select both an injected index and a corpus")
            standards = (_standards(corpus_version, include_verbatim_verified_pending) if corpus_path is None else
                         _Standards(corpus_version=corpus_version, corpus_path=corpus_path,
                                    include_verbatim_verified_pending=include_verbatim_verified_pending))
        self.standards = standards
        self.dense_provider = dense_provider
        self.reranker_provider = reranker_provider

    @property
    def inventory(self):
        return dict((self.standards or _standards()).inventory)

    @staticmethod
    def _flat(corpus, query, allowed, limit, direct):
        """Stage 1 lexical seeds, sharing the same edition, tenant and anchor checks."""
        from ..agent_v5.evidence_selector import search
        candidates = {corpus.rows[i]["id"]: corpus.rows[i] for i in sorted(allowed)}
        if corpus.legacy:
            seeds = [r["id"] for r in search(query, max(limit * 5, 25), 6000, include_cases=False)["cards"]]
        else:
            # A mounted snapshot must never fall through to the production corpus.
            words = _tokens(query)
            seeds = sorted(candidates, key=lambda k: -sum(candidates[k]["clean_text"].casefold().count(w)
                                                            for w in words))
        if direct:
            seeds.extend(candidates)
        rows = []
        for key in dict.fromkeys(seeds):
            if key not in candidates or not (card := corpus._anchor(key)):
                continue
            row = candidates[key]
            rows.append(dict(card, standard_code=card["standard"], clause_id=key, anchor_verified=True,
                             effective_year=row["effective_year"], clause_title=row["section_title"],
                             tags=row["referenced_indicators"],
                             excerpt=untrusted_source(card["text"][:160], key, "excerpt"),
                             text=untrusted_source(card["text"], key, "verbatim_clause")))
            if len(rows) >= limit:
                break
        return rows

    def lookup_normative_clauses(self, query, top_k=3, standard_code=None, treatment_id=None, as_of_year=None,
                                 include_rules=True, expand_edges=True, expand_neighbors=False):
        with _LOCK:
            corpus = self.standards or _standards()
        query = query.strip()
        if not query:
            raise ValueError("请提供检索词")
        normalized = _compact_code(query)
        codes = _codes(query)
        typed_numbers = corpus.corpus_version in {"v4_2", "v4_3"}
        subclauses = _clauses(query) if typed_numbers else set()
        numbers = subclauses or _legacy_clauses(query)
        if re.fullmatch(r"\d+(?:\.\d+)*", normalized):
            numbers.add(normalized)
        standard = _compact_code(standard_code) if standard_code else None
        # A promoted NORM_…_CLS_… ID must not collapse to its quarantined legacy suffix.
        ids = {corpus.normalized_ids.get(key, key)
               for key in re.findall(r"(?:NORM_[0-9A-F]+_)?CLS_[A-Z0-9_]+", _clean(query))}
        issues = []
        blocked = _QUARANTINED_CODES if corpus.corpus_version == "v4_3" else corpus.quarantine.values()
        quarantined = {_compact_code(c) for c in blocked}
        if (any(k in corpus.quarantine for k in ids) or standard in quarantined or
                any(code in normalized for code in quarantined)):
            issues.append(dict(code="standard_quarantined", message="指定版本存在冲突或待审条款，已隔离。"))
            if not (codes - quarantined) and not ids.intersection(corpus.by_id):
                return DomainResult([], dict(verified_anchors=0, as_of_year=as_of_year, reranked_count=0),
                                    knowledge_kind="normative_evidence", issues=issues)
        terms = {tid for tid, aliases in _aliases().items()
                 if any(_compact_code(a) in normalized for a in (tid, *aliases) if a)}
        if treatment_id:
            terms.add(treatment_id)
        indicators = set(re.findall(r"[A-Z]{2,6}", _clean(query)))
        allowed, exact = set(), {}
        for i, row in enumerate(corpus.rows):
            key, code = row["id"], _compact_code(row["standard_code"])
            # Formula-restored snapshots store the equation separately from its heading.
            if subclauses:
                number = _clause(row)
            else:
                number = _legacy_clause(row) if numbers else None
                if numbers and typed_numbers and row.get("clause_type") == "formula":
                    number = number.removeprefix("式(").removesuffix(")")
            if (not corpus.eligible(key, as_of_year) or ids and key not in ids or standard and standard != code
                    or codes and code not in codes or numbers and number not in numbers):
                continue
            treatments = {r["treatment_id"] for r in corpus.rules.get(key, ())}
            if treatment_id and treatment_id not in treatments:
                continue
            tags = {tag.removeprefix("IND_").removesuffix("_STD") for tag in row["referenced_indicators"]}
            exact[i] = (int(bool(ids or standard or codes or numbers)) + 3 * len(terms & treatments)
                        + len(indicators & tags))
            allowed.add(i)
        rows, reranked = [], 0
        if allowed and not self.flags.enable_contextual_normative:
            rows = self._flat(corpus, query, allowed, top_k, ids or codes or numbers or standard or treatment_id)
        elif allowed:
            ranked, reranked = corpus.corpus.rank(self, query, allowed, exact, top_k, issues)
            for i, channels in ranked:
                record = corpus.render(corpus.rows[i], channels, as_of_year, include_rules, expand_edges,
                                       expand_neighbors, treatment_id)
                if record:
                    rows.append(record)
                if len(rows) >= top_k:
                    break
        metrics = dict(verified_anchors=len(rows), as_of_year=as_of_year, reranked_count=reranked)
        if expand_edges and self.flags.enable_pcst_subgraph and any(corpus.edges.get(r["clause_id"]) for r in rows):
            from .evidence_graph import pack_normative_subgraph

            graph = pack_normative_subgraph([r["clause_id"] for r in rows], corpus, as_of_year=as_of_year,
                                            treatment_id=treatment_id)
            expanded = [n for n in graph["nodes"] if n["role"] == "expanded_edge"]
            metrics["evidence_subgraph"] = dict(
                node_count=len(graph["nodes"]), edge_count=len(graph["edges"]), expanded_count=len(expanded),
                used_chars=graph["used_chars"], packed_by=graph["packed_by"],
                edges=graph["edges"][:2])
            # Older snapshot consumers rely on exact lookups returning only the direct hits.
            if corpus.corpus_version == "v4_3":
                for node in expanded:
                    row = corpus.render(corpus.by_id[node["clause_id"]], ["pcst"], as_of_year, include_rules,
                                        False, False, treatment_id)
                    if row:
                        rows.append(dict(row, subgraph_role=node["role"], via_edge=node["via_edge"]))
                metrics["verified_anchors"] = len(rows)
        if rows:
            years = [corpus.max_year(r) for r in rows]
            metrics["max_effective_year"] = None if None in years else max(years)
        return DomainResult(rows, metrics, knowledge_kind="normative_evidence", issues=issues)

    def search_project_documents(self, project_dir, query="", kind=None, route=None, as_of_year=None,
                                 include_unknown_availability=False, list_only=False, top_k=5, *,
                                 region=None, segment_id=None):
        issues, rows, texts, eligible, excluded = [], [], [], [], 0
        from .material_prices import methods, price_pairs, related_terms
        snapshot = {}
        terms = _tokens(query) if query else []
        related = set(related_terms(query))
        requested = set(methods(query))
        for item, chunks in _materials(Path(project_dir), list_only):
            match = material_scope_match(item, route=route, region=region, segment_id=segment_id)
            if match is None or kind and item["kind"] != kind:
                continue
            year = item.get("available_year")
            if as_of_year is not None and any(y is not None and y > as_of_year for y in (year, item.get("source_year"))):
                continue
            if year is None and not include_unknown_availability:
                excluded += 1
                continue
            category = item["kind"]
            snapshot[item["id"]] = item
            guidance = TOPICS[category][-1]
            for i, part in enumerate(chunks):
                text = part.get("text") or ""
                locator = part.get("locator") or f"第 {i+1} 段"
                if not isinstance(text, str) or not isinstance(locator, str):
                    continue
                public_locator = locator if _LOCATOR.fullmatch(locator) else f"第 {i+1} 段"
                prefix = (f"[项目资料 | {TOPICS[category][0]} | {item.get('route_id') or item.get('region') or '项目'} | "
                          f"成文年:{item.get('source_year')} | 可用年:{year} | {public_locator}]")
                headings = part.get("section_path", [])
                headings = [s[:160] for s in headings[:10] if isinstance(s, str)] if isinstance(headings, list) else []
                search_text = "\n".join([prefix, *headings, text])
                matches = [t for t in dict.fromkeys(terms) if t in search_text.casefold() and t in _DOMAIN_WORDS]
                row = dict(doc_id=item["id"], kind=category, source_year=item.get("source_year"), available_year=year,
                           availability_status="known" if year is not None else "unknown",
                           locator=public_locator if not list_only else "目录", ocr=bool(part.get("ocr", item.get("ocr"))),
                           route_id=item.get("route_id"), region=item.get("region"), segment_id=item.get("segment_id"),
                           scope_match=match,
                           matched_terms=matches, topic_guidance=guidance, knowledge_kind="project_document",
                           filename=item.get("filename"), contextual_prefix=prefix)
                if not list_only:
                    if requested:
                        original = methods(text)
                        row["related_methods"] = [n for n in original if n in related]
                        row["direct_methods"] = [n for n in original if n in requested]
                    parent = part.get("parent_excerpt") or text
                    row.update(text=untrusted_source(text, item["id"], "project_document"), local_locator=locator,
                               section_path=headings, chunk_kind=part.get("chunk_kind", "paragraph"),
                               parent_excerpt=_parent_excerpt(parent, item["id"]),
                               vision_status=part.get("vision_status", "not_requested"))
                    eligible.append((item["id"], i, text, _document_body(part)[0]))
                rows.append(row)
                texts.append(search_text)
        if excluded:
            issues.append(dict(code="availability_unknown_excluded", message=f"已排除 {excluded} 份可用年份未知的资料。"))
        total, reranked = len(rows), 0
        if rows and query.strip() and not list_only:
            exact = [int(query.casefold() in t.casefold()) + len(r["matched_terms"])
                     + int(query.casefold() in (r.get("filename") or "").casefold())
                     + 2*len(r.get("direct_methods", ())) + len(r.get("related_methods", ()))
                     for t, r in zip(texts, rows, strict=True)]
            ranked, reranked = _rank_documents(self, Path(project_dir), query, eligible, texts, exact, top_k, issues)
            if requested:
                def priority(entry):
                    i = entry[0]
                    evidence = rows[i]
                    relevant = evidence["direct_methods"] or evidence["related_methods"]
                    prices = any(n in requested or n in related for n, _ in price_pairs(eligible[i][2]))
                    return not bool(relevant), not bool(evidence["direct_methods"]), not prices
                ranked.sort(key=priority)
            # A model call can take seconds. A concurrent withdrawal or scope change wins.
            live = {item["id"] for item, _ in _materials(Path(project_dir), True)
                    if snapshot.get(item["id"]) == item}
            total = sum(r["doc_id"] in live for r in rows)
            rows = [rows[i] | {"retrieval_channels": channels} for i, channels in ranked if rows[i]["doc_id"] in live]
        metrics = dict(eligible_count=total, as_of_year=as_of_year, list_only=list_only,
                       availability_unknown_excluded=excluded, reranked_count=reranked)
        return DomainResult(rows[:top_k], metrics, knowledge_kind="project_document", issues=issues)


def _parent_excerpt(text, key):
    # Bound the serialized value, including the wrapper and escaped markup.
    raw = text[:1200] if isinstance(text, str) else ""
    excerpt = untrusted_source(raw, key, "project_document")
    while len(excerpt) > 1500:
        raw = raw[:len(raw) // 2]
        excerpt = untrusted_source(raw, key, "project_document")
    return excerpt


def _document_body(part):
    headings = part.get("section_path") or []
    if not isinstance(headings, list) or not all(isinstance(h, str) for h in headings):
        headings = []
    text = part.get("text") or ""
    return (" > ".join(headings) + "\n" + text if headings else text), headings


def _rank_documents(index, project, query, eligible, texts, exact, top_k, issues):
    """Rank only live, in-scope children. Never use the public embedding cache for private text."""
    from .document_pipeline import search_index
    provider = None
    if index.flags.enable_dense_retrieval:
        try:
            provider = index.dense_provider or _model()
        except Exception:
            pass  # Local weights or the accelerator can be unavailable.
    try:
        persistent = search_index(project, query, eligible, dense_provider=provider)
    except (OSError, ValueError, sqlite3.Error, ImportError):
        persistent = None
    if persistent is None:
        # Read-only projects and damaged derived indexes remain searchable from verified source files.
        with closing(_Corpus(texts, bodies=[entry[3] for entry in eligible])) as corpus:
            return corpus.rank(index, query, set(range(len(texts))), exact, top_k, issues)
    if index.flags.enable_dense_retrieval and "dense" not in persistent:
        issues.append(dict(code="dense_model_unavailable", message="本地向量不可用，保留稀疏检索。"))
    words = list(dict.fromkeys(_tokens(query)))
    bm25 = BM25Okapi([_tokens(t) for t in texts]).get_scores(words)

    def positive(scores):
        return sorted((i for i, score in enumerate(scores) if score > 0), key=lambda i: (-scores[i], i))

    channels = dict(exact=positive(exact), bm25=positive(bm25), **persistent)
    return _fused_rank(index, query, texts, channels, top_k, issues)


def material_scope_match(item, *, route, region, segment_id):
    """Any conflicting bound excludes the material. Report the most specific matching level."""
    match = "project"
    for key, bound, level in (("route_id", route, "route"), ("region", region, "region"),
                              ("segment_id", segment_id, "segment")):
        if bound and item.get(key) is not None:
            if item[key] != bound:
                return None
            match = level
    return match


_LOCATOR = re.compile(
    r"(?:第\s*\d{1,8}(?:[–-]\d{1,8})?\s*(?:页|行|段|块)"
    r"(?:\s*·\s*(?:表格第\s*\d{1,8}(?:[–-]\d{1,8})?\s*行|第\s*\d{1,8}\s*段))?|图片|用户说明|视觉摘要)")
_DOMAIN_WORDS = frozenset("冻融 气候 排水 降雨 裂缝 翻浆 交通 重车 轴载 车辙 养护 检测 巡查 病害 规范 规划 预算 资金 施工 "
                          "渗水 微表处 桥面 维修 沥青 水泥 pqi pci rqi rdi sri".split())


@contextmanager
def _directory(path, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _read_json(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("资料索引须为普通文件")
        return json.load(stream)


def _write_material_json(folder, name, payload):
    """Publish a complete, private derived file relative to the original material directory."""
    folder = Path(folder)
    if folder.absolute() != folder.resolve() or name not in ("chunks_v2.json", "vision_summary.json"):
        raise ValueError("资料索引须位于当前项目内。")
    with _directory(folder) as fd:
        if name in os.listdir(fd) and not stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
            raise ValueError("资料索引须为普通文件。")
        tmp = ".partial-" + os.urandom(16).hex()
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(out, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
            os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            os.unlink(tmp, dir_fd=fd)
            raise
    return folder / name


def _materials(project, catalog):
    """Open each component relative to a pinned directory, including after a concurrent rename."""
    if project.absolute() != project.resolve():
        return
    try:
        with _directory(project) as root, _directory("materials", root) as materials:
            for key in sorted(os.listdir(materials)):
                if not re.fullmatch("[a-f0-9]{64}", key):
                    continue
                try:
                    with _directory(key, materials) as folder:
                        names = os.listdir(folder)
                        if "withdrawn" in names:
                            continue
                        item = _read_json(folder, "item.json")
                        if (not isinstance(item, dict) or item.get("id") != key or item.get("kind") not in TOPICS
                                or any(item.get(k) is not None and type(item[k]) is not int
                                       for k in ("source_year", "available_year"))):
                            continue
                        name = "chunks_v2.json" if "chunks_v2.json" in names else "text.json"
                        chunks = [{}] if catalog else _read_json(folder, name)
                        if (isinstance(chunks, list) and all(isinstance(c, dict) for c in chunks)
                                and "withdrawn" not in os.listdir(folder)):
                            yield item, chunks
                except (OSError, ValueError, TypeError):
                    continue
    except OSError:
        return
