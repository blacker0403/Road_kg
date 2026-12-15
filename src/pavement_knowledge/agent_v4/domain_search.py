"""Local lexical seeds, two-hop evidence expansion and verbatim source checks."""
from collections import defaultdict
from functools import lru_cache
import json
import re

from rank_bm25 import BM25Okapi
import yaml

from pavement_knowledge.knowledge_v4_1.pcst_packer import pack_pcst
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span

from . import CONFIG, CORPUS, ROOT


def _terms(text):
    for word in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.lower()):
        if word.isascii() or len(word) == 1:
            yield word
        else:
            yield from (word[i:i+2] for i in range(len(word)-1))


def _rows(key):
    with CORPUS[key].open() as stream:
        yield from map(json.loads, stream)


@lru_cache(maxsize=2)
def _index(include_cases):
    cards, links = {}, defaultdict(dict)
    standards = {s["id"]: s for s in _rows("standards")}
    originals = {}
    for c in _rows("clauses"):
        if c["review_status"] != "approved":
            continue
        path = standards[c["standard_id"]]["relative_path"]
        start, text = c["start_line"], c["raw_text"]
        # Some processed ranges include a trailing blank line outside the excerpt.
        stop = start + text.count("\n")
        if path not in originals:
            originals[path] = (ROOT/path).read_text(encoding="utf-8-sig").splitlines()
        verbatim = "\n".join(originals[path][start-1:stop])
        if verbatim.rstrip() != text.rstrip():
            continue
        cards[c["id"]] = dict(id=c["id"], kind="normative_clause", text=verbatim,
                              standard=c["standard_code"], clause_number=c["clause_number"],
                              valid_from=c["valid_from"], review_status=c["review_status"],
                              source_locator=f"{path}#L{start}-L{stop}")
    # The processed inventory has conflicting editions. Index uncovered originals
    # as source text only, without elevating their review status to an active rule.
    covered = {s["relative_path"] for s in standards.values() if s["review_status"] == "approved"}
    for path in sorted(CORPUS["originals"].glob("*.md")):
        rel = str(path.relative_to(ROOT))
        if rel in covered:
            continue
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        i = 0
        while i < len(lines):
            start = i
            while i < len(lines) and lines[i].strip():
                i += 1
            text = "\n".join(lines[start:i])
            if text:
                loc = f"{rel}#L{start+1}-L{i}"
                cards[loc] = dict(id=loc, kind="source_excerpt", source_locator=loc, text=text,
                                  standard=path.stem, review_status="source_only")
            i += 1
    for key in ("treatments", "distress"):
        for c in _rows(key):
            if c["review_status"] != "approved":
                continue
            text = " ".join([c["standard_name"], *c["aliases"], c.get("purpose", c.get("typical_features", ""))])
            cards[c["id"]] = dict(id=c["id"], kind="domain_concept", text=text)
            for target in c["source_clause_ids"]:
                links[c["id"]][target] = "source_clause"
    doc = yaml.safe_load(CORPUS["rules"].read_text())
    for r in doc["rules"] + doc["references"]:
        is_rule = "rule_id" in r
        if is_rule and (r["review_status"] != "active" or r["synthetic"]):
            continue
        card = dict(id=r["id"], kind="rule" if is_rule else "normative_clause",
                    text=r["raw_source_excerpt"], source_locator=r["source_locator"])
        if is_rule:
            card.update(treatment_id=r["treatment_id"], deontic_level=r["deontic_level"],
                        standard=r["standard_version"], clause_number=r["source_clause_number"],
                        valid_from=r["valid_from"], review_status=r["review_status"])
            links[r["treatment_id"]][r["id"]] = "reviewed_rule"
            links[r["id"]][r["source_clause_id"]] = "grounded_in"
            links[r["source_clause_id"]][r["id"]] = "supports_rule"
        cards[r["id"]] = card
    for edge in _rows("edges"):
        if edge["review_status"] == "approved":
            for span in edge.get("source_spans", []):
                key = span["clause_id"]
                cards.setdefault(key, dict(id=key, kind="normative_clause", text=span["raw_source_excerpt"],
                                           source_locator=span["source_locator"], review_status="approved"))
            links[edge["from_clause_id"]][edge["to_id"]] = (edge["relation_type"], edge["edge_id"])
    if include_cases:
        for c in _rows("cases"):
            if c["case_level"] != "parent_corridor_case" or not c["eligible_for_formal_recommendation_retrieval"]:
                continue
            action = c["historical_action_and_post_observations"]
            text = f"历史案例 {action['reported_year']}年 {action['raw_measure_name']}，仅供类比"
            cards[c["case_id"]] = dict(id=c["case_id"], kind="historical_case", text=text,
                                        treatment_id=action["treatment_id"], confirmed_contract=c["is_confirmed_contract"],
                                        source_record_id=c["provenance"]["primary_source_record_id"])
            links[c["case_id"]][action["treatment_id"]] = "historical_use_only"
    tokens = [list(_terms(f"{c.get('standard', '')} {c['text']}")) for c in cards.values()]
    return cards, links, BM25Okapi(tokens)


def search(query, top_k, char_budget, include_cases):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Expected a nonempty query")
    cards, links, index = _index(include_cases)
    scores = index.get_scores(list(_terms(query)))
    ranked = sorted(((float(s), k) for s, k in zip(scores, cards) if s > 0), reverse=True)
    cfg = CONFIG["pcst"] | {"char_budget": char_budget}
    chosen, edges, prizes = {}, {}, {}

    def add(key, prize):
        c = cards.get(key)
        if not c or len(c["text"]) > char_budget:
            return False
        if "source_locator" in c and not check_span(c["source_locator"], c["text"]):
            return False
        chosen[key] = dict(c, anchor_verified="source_locator" in c)
        prizes[key] = prize
        return True

    for score, key in ranked:
        add(key, 1 + score)
        if len(chosen) >= top_k:
            break
    roots = frontier = list(chosen)
    for depth in range(cfg["hops"]):
        next_level = []
        for key in frontier:
            for target, relation in links[key].items():
                if target not in chosen and add(target, 2 / (1+depth)):
                    edges[key, target] = relation
                    next_level.append(target)
        frontier = next_level
    packed = pack_pcst(list(chosen.values()), edges, roots, cfg, prizes=prizes)
    packed["selected_edges"] = [list(e) for e in packed["selected_edges"]]
    packed["graph_edges"] = []
    for a, b in packed["selected_edges"]:
        if a is not None:
            link = edges[a, b]
            relation, edge_id = link if isinstance(link, tuple) else (link, None)
            packed["graph_edges"].append(dict(source=a, target=b, relation=relation, edge_id=edge_id))
    packed["seed_ids"] = roots
    packed["verified_anchors"] = [c["source_locator"] for c in packed["cards"] if c["anchor_verified"]]
    return packed
