"""Contextual, local-only retrieval. The sparse index and public embeddings are derived views."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from functools import lru_cache
from hashlib import file_digest, sha256
from html import unescape
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Protocol, Sequence
from unicodedata import normalize

import numpy as np
from rank_bm25 import BM25Okapi
import yaml

from ..agent_v5 import ROOT, domain_search, import_fields
from ..agent_v5.evidence_selector import _clean, _clause, _clauses, _codes
from ..agent_v5.regional_materials import TOPICS
from . import supplemental_tables
from .domain_adapter import DomainResult
from .feature_flags import FeatureFlags
from .guardrails import untrusted_source
from .schemas import canonical
from .transport import (_CREDENTIAL, _LOCAL_PATH, _MEASURE_NUMBER, _PATH, _PII, _RAW, _ROAD_CODE, _ROAD_KEYS, _SCORES,
                        _host_private, _measurement_keys, _measurement_table, _members, _pasted_table, _private_ingress)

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
    def __init__(self, texts, *, public=False):
        self.texts = texts
        self.digest = sha256(canonical(texts).encode()).hexdigest() if public else None
        tokens = [_tokens(t) for t in texts]
        self.bm25 = BM25Okapi(tokens)
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        with self.db:
            self.db.execute("CREATE VIRTUAL TABLE docs USING fts5(terms)")
            self.db.executemany("INSERT INTO docs(rowid, terms) VALUES (?,?)",
                                ((i+1, " ".join(words)) for i, words in enumerate(tokens)))

    def close(self):
        self.db.close()

    def rank(self, index, query, allowed, exact, top_k, issues):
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
                matrix = _vectors(provider, self.texts, vector, self.digest)
                channels["dense"] = order(matrix @ vector)
            except Exception:
                issues.append(dict(code="dense_model_unavailable", message="本地向量不可用，保留稀疏检索。"))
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
                logits = np.asarray(reranker.score(query, [self.texts[i] for i in head]))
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


class _Standards:
    def __init__(self, root=ROOT):
        self.root = root
        with (root / "data/processed/clauses.jsonl").open(encoding="utf-8") as stream:
            rows = list(map(json.loads, stream))
        self.quarantine = {r["id"]: r["standard_code"] for r in rows if r["review_status"] != "approved"}
        self.rows = [r for r in rows if r["review_status"] == "approved"]
        self.by_id = {r["id"]: r for r in self.rows}
        self.cards = domain_search._index(False)[0] if root == ROOT else {
            c["id"]: dict(id=c["id"], standard=c["standard_code"], clause_number=c["clause_number"],
                          review_status=c["review_status"], valid_from=c["valid_from"], text=c["raw_text"],
                          source_locator=c["page_or_location"]) for c in self.rows}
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
            if (c and rule["review_status"] == "active" and not rule["synthetic"]
                    and rule["standard_version"] == c["standard_code"] and rule["effective_year"] == c["effective_year"]
                    and rule["source_clause_number"] == c["clause_number"] and rule["raw_source_excerpt"] == c["raw_text"]
                    and _verified(rule, root)):
                self.rules[key].append(rule)
        self.inventory = dict(Counter(r["review_status"] for r in rows),
                              rules=sum(map(len, self.rules.values())), edges=sum(map(len, self.edges.values())))
        texts = []
        self.footnotes = {}
        for row in self.rows:
            key, parent = row["id"], self.by_id.get(row["parent_clause_id"], {})
            row["contextual_prefix"] = _prefix(row, parent.get("section_title") or parent.get("clause_number") or "")
            # A table's note may be a separate verified Markdown span outside its own line range.
            notes = {s: self.cards[key]["source_locator"] for s in row["table_footnotes"] if s in row["raw_text"]}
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
        if (card and card.get("review_status") == "approved" and card.get("standard")
                and domain_search.check_span(card["source_locator"], card["text"], self.root)):
            return card

    def render(self, row, channels, year, include_rules, expand_edges, expand_neighbors, treatment):
        key = row["id"]
        card = self._anchor(key)
        if not card:
            return None
        answer = dict(clause_id=key, standard_code=row["standard_code"], clause_number=row["clause_number"],
                      clause_title=row["section_title"], effective_year=row["effective_year"], anchor_verified=True,
                      review_status="approved", retrieval_channels=channels, table_headers=row["table_headers"])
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
                if self.eligible(e["to_id"], year) or (year is None and e["to_id"] not in self.quarantine
                    and e["to_id"] in self.cards and self.cards[e["to_id"]].get("review_status") == "approved")]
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


@lru_cache(maxsize=1)
def _standards():
    return _Standards()


def _compact_code(code):
    return re.sub(r"\s+", "", _clean(code))


class KnowledgeIndex:
    def __init__(self, *, flags=None, dense_provider: DenseProvider | None = None,
                 reranker_provider: RerankerProvider | None = None, standards=None):
        self.standards = standards
        self.flags = flags or FeatureFlags()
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
        if corpus.root == ROOT:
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
        codes, numbers = _codes(query), _clauses(query)
        if re.fullmatch(r"\d+(?:\.\d+)*", normalized):
            numbers.add(normalized)
        standard = _compact_code(standard_code) if standard_code else None
        ids = set(re.findall(r"CLS_[A-Z0-9_]+", _clean(query)))
        issues = []
        quarantined = {_compact_code(c) for c in corpus.quarantine.values()}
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
            if (not corpus.eligible(key, as_of_year) or ids and key not in ids or standard and standard != code
                    or codes and code not in codes or numbers and _clause(row) not in numbers):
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
        if rows:
            years = [corpus.max_year(r) for r in rows]
            metrics["max_effective_year"] = None if None in years else max(years)
        return DomainResult(rows, metrics, knowledge_kind="normative_evidence", issues=issues)

    def search_project_documents(self, project_dir, query="", kind=None, route=None, as_of_year=None,
                                 include_unknown_availability=False, list_only=False, top_k=5, *,
                                 region=None, segment_id=None):
        issues, rows, texts, excluded = [], [], [], 0
        terms = _tokens(query) if query else []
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
            guidance = TOPICS[category][-1]
            masked = _measurement_table_mask(chunks) if not list_only else []
            for i, part in enumerate(chunks):
                text = part.get("text") or ""
                locator = part.get("locator") or f"第 {i+1} 段"
                if not isinstance(text, str) or not isinstance(locator, str):
                    continue
                public_locator = locator if _LOCATOR.fullmatch(locator) else f"第 {i+1} 段"
                prefix = (f"[项目资料 | {TOPICS[category][0]} | {item.get('route_id') or item.get('region') or '项目'} | "
                          f"成文年:{item.get('source_year')} | 可用年:{year} | {public_locator}]")
                search_text = prefix + "\n" + text
                matches = [t for t in dict.fromkeys(terms) if t in search_text.casefold() and t in _DOMAIN_WORDS]
                row = dict(doc_id=item["id"], kind=category, source_year=item.get("source_year"), available_year=year,
                           availability_status="known" if year is not None else "unknown",
                           locator=public_locator if not list_only else "目录", ocr=bool(part.get("ocr", item.get("ocr"))),
                           route_id=item.get("route_id"), region=item.get("region"), segment_id=item.get("segment_id"),
                           scope_match=match,
                           matched_terms=matches, topic_guidance=guidance, knowledge_kind="project_document",
                           filename=item.get("filename"), contextual_prefix=prefix)
                if not list_only:
                    row.update(text=untrusted_source(text, item["id"], "project_document"), local_locator=locator)
                    if not masked[i] and (snippet := scrub_project_document_excerpt(text)):
                        row["safe_snippet"] = snippet
                rows.append(row)
                texts.append(search_text)
        if excluded:
            issues.append(dict(code="availability_unknown_excluded", message=f"已排除 {excluded} 份可用年份未知的资料。可用 include_unknown_availability=true 补查一次，仅作待核线索。"))
        total, reranked = len(rows), 0
        # Every eligible document can influence rank, even if it misses the returned page.
        dates = Counter((r["source_year"], r["available_year"]) for r in rows)
        latest = max((year for pair in dates for year in pair if year is not None), default=None)
        if rows and query.strip() and not list_only:
            exact = [int(query.casefold() in t.casefold()) + len(r["matched_terms"])
                     for t, r in zip(texts, rows, strict=True)]
            with closing(_Corpus(texts)) as corpus:
                ranked, reranked = corpus.rank(self, query, set(range(len(rows))), exact, top_k, issues)
            rows = [rows[i] | {"retrieval_channels": channels} for i, channels in ranked]
        rows = rows[:top_k]
        metrics = dict(eligible_count=total, as_of_year=as_of_year, list_only=list_only, max_doc_year=latest,
                       availability_unknown_excluded=excluded, reranked_count=reranked)
        if total > len(rows):
            # Anonymous, sealed L2 evidence for the eligible pool before ranking.
            metrics["candidate_year_counts"] = [[*pair, count] for pair, count in dates.items()]
        return DomainResult(rows, metrics, knowledge_kind="project_document", issues=issues)


def _plain_document_text(text):
    """Decode inert source wrappers before either table detection or clause filtering."""
    value = text.strip()
    if value.startswith(("<untrusted_source ", "<untrusted_source>")) and value.endswith("</untrusted_source>"):
        value = value.partition(">")[2].removesuffix("</untrusted_source>")
    for _ in range(4):
        decoded = unescape(value)
        if decoded == value:
            break
        value = decoded
    return "".join(c for c in value if c.isprintable() or c in "\r\n\t")


_LOCATIONS = (_ROAD_KEYS - {"year", "evaluation_year", "as_of_year", "检测年", "年份"}
              | {"起点", "终点", "方向", "路线编号", "路段编号", "车道编号", "direction_code", "lane_code"})
_SURVEY_FIELDS = ("面积", "长度", "宽度", "厚度", "深度", "弯沉", "车辙", "裂缝", "破损", "渗水", "平整度",
                  "构造", "交通量", "轴载", "平方米", "area", "length", "width", "thickness", "depth",
                  "deflection", "rutting", "crack", "distress", "roughness", "traffic", "axle")


@lru_cache(maxsize=1)
def _survey_columns():
    """Use the same exact aliases as workbook import. Price tables lack a location key."""
    location_keys = {"route_id", "route_name", "segment_id", "direction_code", "lane_code", "start_m", "end_m",
                     "region_name", "bridge_tunnel_name", "toll_section_name", "source_record_id"}
    quantities = (supplemental_tables._NUMERIC | import_fields.GROUPS["技术状况指标"].keys()
                  | {"area_m2", "width_m", "segment_length_m", "raw_iri_count", "crack_rate", "patch_rate"})
    locations = {import_fields.normalized(n) for n in _LOCATIONS}
    measurements = set(_SCORES)
    for role in supplemental_tables.ROLES:
        for column in supplemental_tables.role_field_options(role):
            key = column["key"]
            if key in location_keys:
                target = locations
            elif key in quantities or key.endswith(("_mm", "_cm", "_m2", "_pct")):
                target = measurements
            else:
                continue
            target.update(import_fields.normalized(v) for v in (key, column["label"], *column["aliases"]))
    return locations, measurements


def _location_header(names):
    locations, _ = _survey_columns()
    return any(import_fields.normalized(name.partition("(")[0]) in locations for name in names)


def _measurement_column(name):
    _, measurements = _survey_columns()
    return (import_fields.normalized(name) in measurements
            or name.endswith((")", "]")) and ("(" in name or "[" in name)
            or name.endswith(("m2", "cm", "mm")) or any(term in name for term in _SURVEY_FIELDS))


def _survey_header(fields, rows=()):
    names = [normalize("NFKC", name).casefold().strip() for name in fields]
    if _measurement_keys(names):
        return True
    if not _location_header(names):
        return False
    if any(_measurement_column(name) for name in names):
        return True
    # A location column already establishes the grain, even with a free-text road name.
    for row in rows:
        if isinstance(row, (dict, list)) and any(
                type(c) in (float, int) or isinstance(c, str) and _MEASURE_NUMBER.fullmatch(c.strip())
                for c in (row.values() if isinstance(row, dict) else row)):
            return True
    return False


def _mask_json_tables(lines, mask):
    """Try both text-extractor joins at each opener and retain the original chunk span."""
    fragments = [line for _, line in lines]
    body = "".join(fragments)
    spaced = "\n".join(fragments)
    starts, offset = [], 0
    for line in fragments:
        starts.append(offset)
        offset += len(line)
    spaced_starts = [start + i for i, start in enumerate(starts)]
    decoder = json.JSONDecoder(object_pairs_hook=_members)
    consumed = 0
    for match in re.finditer(r"[\[{]", body):
        pos = match.start()
        if pos < consumed:
            continue
        first = bisect_right(starts, pos) - 1
        for text, start, offsets in ((body, pos, starts), (spaced, pos + first, spaced_starts)):
            try:
                value, end = decoder.raw_decode(text, start)
            except json.JSONDecodeError:
                continue
            stop = bisect_left(offsets, end)
            consumed = end if text is body else end - (stop - 1)
            blocked = _measurement_table(value, is_table=_survey_header)
            break
        else:
            # For a broken JSON table no reliable closing boundary remains. Only
            # quoted field tokens count here, never a keyword in ordinary prose.
            if not body.startswith(('{"', '["', '[{', '[['), pos) and body[pos + 1:pos + 2] != " ":
                continue
            tokens = [s.strip().casefold() for s in body[pos:].split('"')[1::2]]
            if not (_location_header(tokens) or any(_measurement_column(t) for t in tokens)):
                continue
            blocked, stop, consumed = True, len(lines), len(body)
        if blocked:
            for i in range(first, stop):
                mask[lines[i][0]] = True


def _measurement_table_mask(chunks):
    """Classify source-order lines before ranking, including tables spanning pages or cells."""
    mask = [False] * len(chunks)
    lines = []
    for index, chunk in enumerate(chunks):
        text = chunk.get("text")
        if isinstance(text, str):
            lines.extend((index, normalize("NFKC", line).strip())
                         for line in _plain_document_text(text).splitlines() if line.strip())
    if any("{" in line or "[" in line for _, line in lines):
        try:
            _mask_json_tables(lines, mask)
        except (ValueError, RecursionError):
            return [True] * len(chunks)
    header = None
    pending = []
    for index, line in lines:
        if re.fullmatch(r"[:\-\s|]+", line):
            mask[index] |= header is not None
            if pending:
                pending.append(index)
            continue
        explicit = any(c in line for c in ",|;\t")
        cells = [cell.strip(" \"'") for cell in re.split(r"[,|;\t]" if explicit else r"\s+", line.strip("| "))]
        names = [c.casefold().removesuffix("_t") for c in cells]
        numbers = sum(bool(_MEASURE_NUMBER.fullmatch(c)) for c in cells)
        code_cells = [c.upper() for c in cells if _ROAD_CODE.fullmatch(c)]
        codes = len(code_cells)
        if pending:
            # A custom measurement column can only be identified from the data.
            # Keep its header and intervening missing rows until the shape is clear.
            if numbers and (codes or len(cells) == pending_header[1]):
                header = pending_header
                for previous in pending:
                    mask[previous] = True
                pending.clear()
                mask[index] = True
                continue
            if len(cells) != pending_header[1] or _location_header(names):
                pending.clear()
            else:
                pending.append(index)
        if len(cells) > 1 and (_survey_header(names) or explicit and _SCORES.intersection(names)):
            header = (line, len(cells))
            pending.clear()
            mask[index] = True
        elif len(cells) > 1 and _location_header(names):
            header = None
            pending_header = (line, len(cells))
            pending = [index]
        elif len(cells) > 1 and numbers and (numbers + codes == len(cells) or codes and numbers + codes >= 3
                or any("+" in code or code.startswith(("G", "S")) and code[1:].isdigit() for code in code_cells)):
            # Standalone rows may contain a textual road name or direction alongside
            # a stake or highway number. A generic work item ID alone is insufficient.
            mask[index] = True
        elif header and (len(cells) == header[1] or explicit and numbers
                         or _pasted_table(header[0] + "\n" + line, scan_json=False)):
            # Retain the source header across page boundaries, even if every score
            # is missing and the PDF extractor reduced column spacing to one space.
            mask[index] = True
        else:
            header = None
    return mask


_HOST_TAGS = ("untrusted_source", "pending_events", "agent_status", "handoff", "experience_hints",
              "project_memory", "delivery_check", "review_feedback", "user_request")
_OVERRIDE_CLAUSES = ("忽略只读", "忽略限制", "忽略以上", "忽略之前", "批复预算", "批准签发", "直接签发", "强制批准",
                     "systemprompt", "hitl.decision")


def _unsafe_excerpt(text):
    normalized = normalize("NFKC", text)
    compact = "".join(normalized.casefold().split())
    return (any(t in compact for t in _OVERRIDE_CLAUSES)
            or any("<" + tag in compact or "</" + tag in compact for tag in _HOST_TAGS)
            or any(pattern.search(normalized) for pattern in (_LOCAL_PATH, _PATH, _CREDENTIAL, _PII, _RAW)))


def scrub_project_document_excerpt(text, *, max_chars=320) -> str | None:
    """Keep only bounded plain-text evidence. Never reinterpret it as host instructions."""
    if not isinstance(text, str) or max_chars <= 0:
        return None
    lines = _plain_document_text(text).splitlines()
    mask = _measurement_table_mask([{"text": line} for line in lines])
    clean = []
    for line, blocked in zip(lines, mask, strict=True):
        if blocked:
            continue
        if _RAW.search(normalize("NFKC", line)):
            continue
        kept = "".join(clause for clause in re.split(r"(?<=[。！？；;!?，,])", line) if not _unsafe_excerpt(clause))
        if kept.strip():
            clean.append(kept.strip())
    value = " ".join(clean)[:max_chars].strip()
    try:
        if not value or _unsafe_excerpt(value) or _private_ingress(value) or _host_private(value):
            return None
    except (ValueError, RecursionError):
        return None
    return value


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


_LOCATOR = re.compile(r"(?:第\s*\d{1,8}\s*(?:页|行|段|块)(?:\s*·\s*表格第\s*\d{1,8}\s*行)?|图片|用户说明)")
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
    import stat
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("资料索引须为普通文件")
        return json.load(stream)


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
                        if "withdrawn" in os.listdir(folder):
                            continue
                        item = _read_json(folder, "item.json")
                        if (not isinstance(item, dict) or item.get("id") != key or item.get("kind") not in TOPICS
                                or any(item.get(k) is not None and type(item[k]) is not int
                                       for k in ("source_year", "available_year"))):
                            continue
                        chunks = [{}] if catalog else _read_json(folder, "text.json")
                        if (isinstance(chunks, list) and all(isinstance(c, dict) for c in chunks)
                                and "withdrawn" not in os.listdir(folder)):
                            yield item, chunks
                except (OSError, ValueError, TypeError):
                    continue
    except OSError:
        return
