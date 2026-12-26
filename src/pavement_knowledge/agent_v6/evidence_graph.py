"""In-memory evidence navigation and a separate, approved-only online PCST projection."""
from __future__ import annotations

from functools import cached_property, lru_cache
import re
from typing import TYPE_CHECKING

from ..core.io import read_yaml
from ..knowledge_v4_1 import load_config, pcst_packer

if TYPE_CHECKING:
    from .knowledge_index import _Standards


_INDICATORS = ("PCI", "PQI", "RQI", "RDI", "SRI", "PBI", "PWI", "PSSI")
_INDICATOR_PATTERN = re.compile(r"(?<![A-Z])(?:" + "|".join(_INDICATORS) + r")(?![A-Z])")
_CLAUSE_ID = re.compile(r"(?<![A-Z0-9_])(?:NORM_[0-9A-F]+_)?CLS_[A-Z0-9_]+")
_ENTITIES = {
    "distress": {"alligator_crack": ("龟裂",), "longitudinal_crack": ("纵向裂缝", "纵缝"),
                 "transverse_crack": ("横向裂缝", "横缝"), "block_crack": ("块状裂缝", "块裂"),
                 "pothole": ("坑槽", "坑洞"), "raveling": ("松散", "剥落")},
    "structure": {"bridge": ("桥梁", "桥面", "桥涵"), "tunnel": ("隧道",), "subgrade": ("路基",)},
    "environment_risk": {"freeze_thaw": ("冻融",), "high_rainfall": ("多雨", "强降雨", "降雨量大"),
                         "soft_subgrade": ("软土", "软基", "软弱路基")},
}
_CLAUSE_FIELDS = ("standard_code", "clause_number", "effective_year")


def _clause(row):
    return {"clause_id": row["id"], **{k: row[k] for k in _CLAUSE_FIELDS}}


class EmbeddedKnowledgeGraph:
    """A query-owned view. Only the reviewed clause adjacency is needed on the hot path.

    Navigation links, taxonomy mentions and local citations never grant expansion rights.
    The full graph is materialized lazily, without adding anything to the corpus cache.
    """

    def __init__(self, corpus: _Standards, *, project_docs=(), local_cases=()):
        self.corpus = corpus
        self._citations = []
        for prefix, records in (("doc", project_docs), ("case", local_cases)):
            for item in records:
                key = item[prefix + "_id"]
                citations = list(item.get("clause_ids", ()))
                if item.get("clause_id"):
                    citations.append(item["clause_id"])
                entities = [item.get(k) for k in ("treatment_id", "pre_structure_category", "structure_category")]
                for field in ("indicators", "distress_codes", "risk_tags"):
                    entities.extend(item.get(field, ()))
                if text := item.get("text"):
                    # Project-document hits can carry only a wrapped quotation. Keep IDs, never the quote.
                    text = re.sub(r"^<untrusted_source [^>]*>", "", text)
                    citations.extend(corpus.normalized_ids[k] for k in _CLAUSE_ID.findall(text.upper())
                                     if k in corpus.normalized_ids)
                    entities.extend(self._mentions(text))
                self._citations.append((prefix, key, citations, entities))

    def eligible(self, key, year=None):
        corpus = self.corpus
        if key in corpus.quarantine or not corpus.eligible(key, year):
            return False
        row = corpus.by_id[key]
        return (row["review_status"] == "approved" and
                (corpus.corpus_version == "v4_1" or
                 row.get("retrieval_tier") == "approved_normative" and row.get("verbatim_check_status") == "matched"))

    def approved_from(self, key, year=None):
        """_Standards already checks review decisions and supporting spans on load."""
        if self.eligible(key, year):
            for edge in self.corpus.edges.get(key, ()):
                target = edge["to_id"]
                if (edge.get("review_status", "approved") == "approved" and edge["from_clause_id"] == key
                        and target != key and self.eligible(target, year)):
                    yield dict(edge_id=edge["edge_id"], from_id=key, to_id=target, relation_type=edge["relation_type"])

    @property
    def approved_edges(self):
        return tuple(e for key in self.corpus.edges for e in self.approved_from(key))

    @cached_property
    def _concepts(self):
        nodes = {key: dict(id=key, kind="indicator") for key in _INDICATORS}
        aliases = {}
        for kind, concepts in _ENTITIES.items():
            for key, names in concepts.items():
                nodes[key] = dict(id=key, kind=kind, aliases=names)
                aliases[key] = names
        taxonomy = read_yaml(self.corpus.root / "ontology/treatment_taxonomy.yaml")
        for treatment in taxonomy["treatments"]:
            key, name = treatment["id"], treatment["standard_name"]
            names = tuple(dict.fromkeys([name, name.removeprefix("普通"), *treatment.get("aliases", ())]))
            nodes[key] = dict(id=key, kind="treatment", aliases=names, review_status=treatment["review_status"])
            if treatment["review_status"] == "approved":
                aliases[key] = names
        return nodes, aliases

    def _mentions(self, text, indicators=()):
        tags = set(_INDICATOR_PATTERN.findall(text.upper()))
        tags.update(t.removeprefix("IND_").removesuffix("_STD") for t in indicators)
        yield from sorted(tags.intersection(_INDICATORS))
        for entity, names in self._concepts[1].items():
            if any(name and name in text for name in names):
                yield entity

    @cached_property
    def _view(self):
        corpus = self.corpus
        nodes = {k: dict(id=k, kind="normative_clause", **_clause(r))
                 for k, r in corpus.by_id.items() if self.eligible(k)}
        nodes.update(self._concepts[0])
        links = list(self.approved_edges)

        def link(start, end, relation):
            if end in nodes and start != end:
                links.append(dict(from_id=start, to_id=end, relation_type=relation))

        for key, row in corpus.by_id.items():
            if key not in nodes:
                continue
            for field in ("parent", "prev", "next"):
                link(key, row.get(field + "_clause_id"), field.upper())
            for tag in self._mentions(row["clean_text"], row["referenced_indicators"]):
                link(key, tag, "MENTIONS")
            for rule in corpus.rules.get(key, ()):
                rid, tid = rule["rule_id"], rule["treatment_id"]
                nodes[rid] = dict(id=rid, kind="rule", source_clause_id=key, treatment_id=tid,
                                  effective_year=rule["effective_year"], deontic_level=rule["deontic_level"])
                nodes.setdefault(tid, dict(id=tid, kind="treatment", aliases=()))
                link(key, rid, "SUPPORTS_RULE")
                link(rid, tid, "APPLIES_TO")
        for prefix, source, citations, entities in self._citations:
            key = f"{prefix}:{source}"
            nodes[key] = dict(id=key, kind="project_document" if prefix == "doc" else "local_case")
            for target in dict.fromkeys(citations):
                if self.eligible(target):
                    link(key, target, "CITES")
            for entity in dict.fromkeys(entities):
                if entity in nodes and nodes[entity]["kind"] in {*_ENTITIES, "indicator", "treatment"}:
                    link(key, entity, "MENTIONS")
        return nodes, tuple(links)

    @property
    def nodes(self):
        return self._view[0]

    @property
    def edges(self):
        return self._view[1]

    def neighbors(self, key, relation_type=None):
        return tuple(dict.fromkeys(e["to_id"] for e in self.edges if e["from_id"] == key
                                   and (relation_type is None or e["relation_type"] == relation_type)))


@lru_cache(maxsize=1)
def _pcst_config():
    return load_config()["pcst"]


def pack_normative_subgraph(seeds, corpus, *, char_budget=3200, as_of_year=None, max_hops=2, treatment_id=None):
    """Maximize v4.1 card prizes minus arc costs, charging the entire verified quotation.

    Only direct hits can attach to the virtual root. Forward BFS layers bound every
    selected path, even in cycles. Rules influence relevance through their own source
    clauses and cannot introduce an unreviewed shortcut between standards.
    """
    if type(max_hops) is not int or max_hops not in (1, 2):
        raise ValueError("max_hops must be 1 or 2")
    if type(char_budget) is not int or char_budget < 0:
        raise ValueError("char_budget must be a nonnegative integer")
    graph = corpus if isinstance(corpus, EmbeddedKnowledgeGraph) else EmbeddedKnowledgeGraph(corpus)
    corpus = graph.corpus
    cfg = _pcst_config() | {"char_budget": char_budget}
    cards, depths, arcs, prizes, metadata = {}, {}, {}, {}, {}

    def add(key, depth):
        if not graph.eligible(key, as_of_year) or not (anchor := corpus._anchor(key)):
            return False
        text = anchor["text"]
        if len(text) > char_budget:
            if depth == 0:
                metadata[key] = dict(_clause(corpus.by_id[key]), role="seed", via_edge=None, metadata_only=True)
            return False
        cards[key] = dict(id=key, kind="normative_clause", text=text)
        depths[key] = depth
        prize = cfg["base_prize"] + cfg["clause_bonus"]
        if depth == 0:
            prize += cfg["exact_fact_bonus"]
        if treatment_id and any(r["treatment_id"] == treatment_id and corpus._rule_verified_for_year(r, as_of_year)
                                for r in corpus.rules.get(key, ())):
            prize += cfg["kind_prizes"]["rule"]
        prizes[key] = prize
        return True

    if isinstance(seeds, str):
        seeds = [seeds]
    keys = dict.fromkeys(s if isinstance(s, str) else s.get("clause_id", s.get("id")) for s in seeds)
    roots = [key for key in keys if add(key, 0)]
    frontier = roots
    for depth in range(1, max_hops + 1):
        following = []
        for start in frontier:
            for edge in graph.approved_from(start, as_of_year):
                target = edge["to_id"]
                if target not in depths and add(target, depth):
                    following.append(target)
                if depths.get(target) == depth:
                    arcs.setdefault((start, target), edge)
        frontier = following

    # Protect every seed when feasible. Otherwise let PCST select the best feasible roots.
    protected = [[k] for k in roots] if sum(len(cards[k]["text"]) for k in roots) <= char_budget else [roots]
    packed = pcst_packer.pack_pcst(list(cards.values()), arcs, roots, cfg, protected=protected, prizes=prizes)
    edges = [arcs[a, b] for a, b in packed["selected_edges"] if a is not None]
    incoming = {e["to_id"]: e["edge_id"] for e in edges}
    for card in packed["cards"]:
        key = card["id"]
        metadata[key] = dict(_clause(corpus.by_id[key]), role="expanded_edge" if depths[key] else "seed",
                             via_edge=incoming.get(key))
    return dict(nodes=list(metadata.values()), edges=edges, used_chars=packed["used_chars"],
                objective=float(packed["objective"]), packed_by="pcst", hop_limit=max_hops)
