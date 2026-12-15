"""Extract evidence-backed structure and encoder candidates from standard clauses."""

from collections import defaultdict
from hashlib import sha256
from html import unescape
import re
import unicodedata

import numpy as np

from .standards_parser import _clean_ocr_inline


UNITS = {"section_header": "Section", "table": "Table", "formula": "Formula",
         "text_clause": "Article", "commentary": "Commentary", "continuation": "Continuation"}
NUMBER = r"(?:[A-Z]\s*[-.—]\s*)?\d+(?:\s*[.—-]\s*\d+)*"
REFERENCES = re.compile(
    rf"(?P<table>表\s*{NUMBER})|(?P<formula>式\s*[（(]\s*{NUMBER}\s*[）)])|"
    rf"第\s*(?P<article>{NUMBER})\s*条|第\s*(?P<section>{NUMBER})\s*[章节]|(?P<appendix>附录\s*[A-Z])"
)
STANDARD_CODES = re.compile(
    r"(?<![A-Z0-9])(?:JTG|JTJ|GB)\s*(?:[/_]\s*T\s*)?(?:[A-Z]{1,2}\s*)?"
    r"\d+(?:\.\d+)?(?:\s*[-—–－一]\s*\d+){0,2}(?![A-Z0-9])",
    re.IGNORECASE,
)
VERSION_SUFFIX = re.compile(r"-\d{4}$")
TERM_HEADING = re.compile(r"^\d+(?:\s*\.\s*\d+){2,}\s*")


def graph_id(prefix, *parts):
    return prefix + sha256("\0".join(parts).encode()).hexdigest()[:24]


def code_key(code):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", code)).upper().translate(
        str.maketrans("—–一_", "---/")
    )


def plain(text):
    text = re.sub(r"<details>.*?</details>|!\[[^\]]*\]\([^)]*\)", "", text, flags=re.S)
    text = re.sub(r"</t[hd]>", " | ", text, flags=re.I)
    return unescape(re.sub(r"</?[A-Za-z][^>\n]*>", "", text)).strip()


def line_evidence(clause, line=None, match=None):
    start = clause["start_line"]
    if line is None:
        end, excerpt = clause["end_line"], clause["raw_text"]
    else:
        start += line
        end, excerpt = start, clause["raw_text"].splitlines()[line]
    return {
        "source_id": clause["source_id"], "file_sha256": clause["file_sha256"],
        "relative_path": clause["relative_path"], "start_line": start, "end_line": end,
        "locator": f"{clause['relative_path']}#L{start}-L{end}", "excerpt": excerpt,
        **({"matched_text": match} if match else {}),
        **({"pdf_page": clause["pdf_page"]} if clause.get("pdf_page") else {}),
    }


def text_windows(clauses, width, overlap):
    windows = []
    for clause in clauses:
        text = plain(clause["clean_text"])
        for start in range(0, len(text), width - overlap):
            windows.append((clause, start, text[start : start + width]))
            if start + width >= len(text):
                break
    return windows


class StandardGraph:
    def __init__(self, standards, clauses, quarantine, concepts, taxonomy, rules):
        self.standards = {item["id"]: item for item in standards}
        self.clauses = {clause["id"]: clause for clause in clauses}
        if len(self.clauses) != len(clauses):
            raise ValueError("Duplicate normative clause IDs")
        self.nodes, self.edges, self.evidence = {}, {}, {}
        self.terms = {}
        self.concepts = {}
        self.mentions = defaultdict(dict)
        self.issues = [
            {"id": item["id"], "reason": "missing_manuscript_images", "paths": item["missing_manuscript_images"]}
            for item in standards if item.get("missing_manuscript_images")
        ]
        self._add_structure(quarantine)
        self._add_vocabulary(concepts, taxonomy)
        self._add_mentions()
        self._add_references()
        self._add_rules(rules)

    def node(self, key, labels, **properties):
        self.nodes[key] = {"id": key, "labels": labels, **properties}

    def edge(self, source, relation, target, evidence, method, status="extracted", **properties):
        if source == target:
            return
        if source not in self.nodes or target not in self.nodes:
            raise ValueError(f"Unregistered endpoint: {source} -> {target}")
        key = graph_id("NSG_", source, relation, target)
        if key in self.edges:
            return
        self.edges[key] = {
            "id": key, "source": source, "target": target, "type": relation,
            "review_status": status, "method": method, "reasoning_enabled": False,
            "evidence_locator": evidence[0]["locator"], "source_sha256": evidence[0]["file_sha256"],
            "evidence_excerpt": evidence[0]["excerpt"][:420], **properties,
        }
        for index, row in enumerate(evidence):
            eid = f"{key}_{index}"
            self.evidence[eid] = {"id": eid, "edge_id": key, **row}

    def _add_structure(self, quarantine):
        for sid, standard in self.standards.items():
            source = standard["source_id"]
            props = {k: v for k, v in standard.items() if k != "id"}
            self.node(sid, ["Standard"], name=standard["title"], **props)
            path, digest = standard["relative_path"], standard["file_sha256"]
            self.node(source, ["SourceDocument"], name=path.rsplit("/", 1)[-1], relative_path=path,
                      file_sha256=digest, review_status=standard["review_status"],
                      official_pdf=standard.get("official_pdf"), official_sha256=standard.get("official_sha256"))
            evidence = {"source_id": source, "relative_path": path, "file_sha256": digest,
                        "locator": path, "excerpt": standard["title"]}
            self.edge(sid, "HAS_SOURCE", source, [evidence], "source_registry")
        for item in quarantine:
            self.node(item["id"], ["QuarantinedSource"], name=item["title"],
                      **{k: v for k, v in item.items() if k != "id"})
        for cid, clause in self.clauses.items():
            label = UNITS[clause["clause_type"]]
            labels = ["Clause", label]
            if self._commentary(clause) and label != "Commentary":
                labels.append("Commentary")
            self.node(cid, labels, name=f"{clause['clause_number']} {clause['section_title']}",
                      **{k: v for k, v in clause.items() if k != "id"})
        for cid, clause in self.clauses.items():
            parent = clause["parent_clause_id"] or clause["standard_id"]
            self.edge(parent, "HAS_PART", cid, [line_evidence(clause, 0)], "document_structure")

    @staticmethod
    def _commentary(clause):
        return clause["clause_type"] == "commentary" or "条文说明" in clause["clause_number"]

    def _add_vocabulary(self, dictionary, taxonomy):
        for records, label, key in (
            (dictionary["performance_indicators"], "PerformanceIndicator", "name_cn"),
            (dictionary["distress_types"], "DistressType", "name_cn"),
            (taxonomy["treatments"], "Treatment", "standard_name"),
        ):
            for item in records:
                cid, name = item["id"], item[key]
                aliases = set(item.get("aliases") or []) | {name}
                if label == "PerformanceIndicator":
                    code = item["indicator_code"]
                    if not code.endswith("_REPAIRED"):
                        aliases.update((name.split("(")[0], code.removesuffix("_STANDARD")))
                aliases = sorted(alias for alias in aliases if len(alias) >= 2)
                self.node(cid, [label], name=name, aliases=aliases,
                          indicator_code=item.get("indicator_code"), pavement_type=item.get("pavement_type"),
                          review_status=item.get("review_status", "registered"))
                if item.get("review_status") not in {"pending_review", "unverified"}:
                    self.concepts[cid] = self.nodes[cid]

        for cid, clause in self.clauses.items():
            if clause["clause_type"] != "text_clause" or "术语" not in clause["section_title"]:
                continue
            heading = _clean_ocr_inline(plain(clause["raw_text"].splitlines()[0])).lstrip("# ")
            heading = TERM_HEADING.sub("", heading).strip()
            parsed = re.match(r"([\u3400-\u9fff]{2,32})\s*([A-Za-z].*)$", heading)
            if not parsed:
                continue
            zh, en = parsed[1], parsed[2].strip()
            term = graph_id("TERM_", clause["standard_id"], zh)
            self.node(term, ["Term"], name=zh, name_en=en, standard_id=clause["standard_id"],
                      standard_code=clause["standard_code"], review_status=clause["review_status"])
            self.terms[cid] = term
            self.edge(cid, "DEFINES", term, [line_evidence(clause)], "terminology_heading")

    def _add_mentions(self):
        by_alias = defaultdict(set)
        for cid, concept in self.concepts.items():
            for alias in concept["aliases"]:
                if alias not in {"裂缝", "修补", "封层", "路面", "罩面"}:
                    by_alias[alias].add(cid)
        patterns = [
            rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])" if alias.isascii() else re.escape(alias)
            for alias in sorted(by_alias, key=lambda x: (-len(x), x))
        ]
        if not patterns:
            return
        regex = re.compile("|".join(patterns))
        for cid, clause in self.clauses.items():
            if clause["review_status"] not in {"approved", "pending_review"}:
                continue
            for row, raw in enumerate(clause["raw_text"].splitlines()):
                line = plain(raw)
                for match in regex.finditer(line):
                    alias = match[0]
                    # A bare PCI/DR in a standard uses the standard metric. Explicit repaired
                    # qualifiers are kept distinct even if they use the same Chinese name.
                    start, end = match.span()
                    if alias in {"PCI", "DR", "路面损坏状况指数", "路面破损率"} and re.search(
                        r"(?:修补后|修补折减)(?:[）)]|$)|修补折减(?:PCI|DR)",
                        line[max(0, start - 8) : end + 10],
                    ):
                        continue
                    pavement = self._pavement(clause, line)
                    candidates = [
                        key for key in sorted(by_alias[alias])
                        if self.concepts[key]["pavement_type"] in {None, pavement}
                        or (len(by_alias[alias]) == 1 and pavement == "composite")
                    ]
                    if len(candidates) != 1:
                        continue
                    target = candidates[0]
                    evidence = line_evidence(clause, row, alias)
                    self.mentions[cid].setdefault(target, evidence)
                    self.edge(cid, "MENTIONS", target, [evidence], "controlled_vocabulary")

    @staticmethod
    def _pavement(clause, line):
        scope = clause["section_title"].split(" - ")[0]
        title = f"{scope} {line}"
        asphalt, cement = "沥青路面" in title, bool(re.search(r"水泥混凝土路面|水泥板", title))
        if asphalt != cement:
            return "asphalt" if asphalt else "cement"
        return "composite" if asphalt and cement else clause["pavement_type"]

    def _add_references(self):
        editions = {code_key(s["standard_code"]): sid for sid, s in self.standards.items()}
        families = defaultdict(list)
        for code, sid in editions.items():
            families[VERSION_SUFFIX.sub("", code)].append(sid)
        for sid, standard in self.standards.items():
            if notice := standard.get("replacement_notice"):
                code = standard["supersedes_code"]
                target = self._standard_target(code_key(code), code, editions, families, notice)
                self.edge(sid, "SUPERSEDES", target, [notice], "official_announcement")
        numbers = defaultdict(list)
        for cid, clause in self.clauses.items():
            number = code_key(clause["clause_number"].removesuffix("(条文说明)"))
            if clause["clause_type"] == "commentary":
                number = number.removesuffix("-条文说明")
            numbers[(clause["standard_id"], self._commentary(clause), number)].append(cid)

        for cid, clause in self.clauses.items():
            sid, commentary = clause["standard_id"], self._commentary(clause)
            if clause["clause_type"] == "commentary":
                body = code_key(clause["clause_number"].removesuffix("(条文说明)").removesuffix("-条文说明"))
                targets = numbers.get((sid, False, body), [])
                if not targets and commentary and "-条文说明" in clause["clause_number"]:
                    parent = clause.get("parent_clause_id")
                    if parent in self.clauses and not self._commentary(self.clauses[parent]):
                        targets = [parent]
                if len(targets) == 1:
                    proof = [line_evidence(clause, 0), line_evidence(self.clauses[targets[0]], 0)]
                    self.edge(cid, "SUPPLEMENTS", targets[0], proof, "commentary_number")
            for row, raw in enumerate(clause["raw_text"].splitlines()):
                for sentence in re.split(r"[。；;！？]", plain(raw)):
                    self._sentence_refs(cid, clause, row, sentence, editions, families, numbers)
                if clause["clause_type"] == "text_clause":
                    self._indicator_hierarchy(cid, clause, row, plain(raw))

    def _sentence_refs(self, cid, clause, row, sentence, editions, families, numbers):
        sid = clause["standard_id"]
        cited_codes = list(STANDARD_CODES.finditer(sentence))
        for match in cited_codes:
            code = code_key(match[0])
            if editions.get(code) == sid:
                continue
            evidence = line_evidence(clause, row, match[0])
            target = self._standard_target(code, match[0], editions, families, evidence)
            self.edge(cid, "REFERENCES", target, [evidence], "explicit_standard_code")
        for match in REFERENCES.finditer(sentence):
            number = code_key(match[match.lastgroup])
            prior_codes = [m for m in cited_codes if m.end() <= match.start()]
            target_sid = sid
            if prior_codes:
                target_sid = editions.get(code_key(prior_codes[-1][0]))
            if not target_sid:
                continue
            target_scope = self._commentary(clause) and target_sid == sid
            targets = numbers.get((target_sid, target_scope, number), [])
            if not targets and target_scope:
                targets = numbers.get((target_sid, False, number), [])
            targets = [
                key for key in targets
                if not self.clauses[key]["raw_text"].lstrip("# ").startswith("续表")
                and self.clauses[key]["clause_type"] != "continuation"
            ]
            if len(targets) == 1:
                evidence = line_evidence(clause, row, match[0])
                self.edge(cid, "REFERENCES", targets[0], [evidence], "explicit_document_number")

    def _standard_target(self, code, display, editions, families, evidence):
        if code in editions:
            return editions[code]
        target = graph_id("STD_REF_", code)
        self.node(target, ["StandardReference"], name=display, code_key=code,
                  review_status="reference_only")
        for edition in families.get(code, []):
            standard = self.standards[edition]
            catalog = {
                "source_id": standard["source_id"], "relative_path": standard["relative_path"],
                "file_sha256": standard["file_sha256"], "locator": standard["relative_path"],
                "excerpt": standard["standard_code"],
            }
            self.edge(target, "HAS_LOCAL_EDITION", edition, [evidence, catalog], "standard_code_family")
        return target

    def _indicator_hierarchy(self, cid, clause, row, line):
        parts = re.split(r"和相应分项指标\s*[—–\-]+", line, maxsplit=1)
        if len(parts) != 2 or self._commentary(clause):
            return
        pairs = {c["indicator_code"].removesuffix("_STANDARD"): key for key, c in self.concepts.items()
                 if c.get("indicator_code")}
        head, tail = [[pairs[word] for word in re.findall(r"[A-Z]{2,6}", part) if word in pairs] for part in parts]
        if len(set(head)) == 1:
            for target in tail:
                self.edge(head[0], "HAS_SUB_INDICATOR", target, [line_evidence(clause, row)],
                          "explicit_indicator_hierarchy", via_clause_id=cid, standard_code=clause["standard_code"])

    def _add_rules(self, rules):
        for rule in rules:
            if rule.get("synthetic") or rule["review_status"] not in {"active", "approved"}:
                continue
            clause = self.clauses.get(rule["source_clause_id"])
            targets = [rule["treatment_id"], *rule.get("referenced_indicators", [])]
            if (
                not clause or clause["review_status"] != "approved"
                or rule["standard_id"] != clause["standard_id"]
                or rule["standard_version"] != clause["standard_code"]
                or rule["source_id"] != clause["source_id"]
                or rule["source_locator"] != clause["page_or_location"]
                or rule["source_clause_number"] != clause["clause_number"]
                or any(target not in self.nodes for target in targets)
            ):
                self.issues.append({"id": rule["id"], "reason": "reviewed_rule_source_mismatch"})
                continue
            rid = rule["id"]
            self.node(rid, ["ApplicabilityRule"], name=rule["id"],
                      **{k: v for k, v in rule.items() if k != "id"})
            evidence = [line_evidence(clause)]
            self.edge(clause["id"], "HAS_REVIEWED_RULE", rid, evidence, "existing_verified_rule", "reviewed")
            self.edge(rid, "RULE_FOR_TREATMENT", targets[0], evidence, "existing_verified_rule", "reviewed")
            for indicator in targets[1:]:
                self.edge(rid, "RULE_USES_INDICATOR", indicator, evidence, "existing_verified_rule", "reviewed")

    def encoder_inputs(self):
        inputs = {node["name"] for node in self.concepts.values()}
        for cid, tid in self.terms.items():
            inputs.add(self.nodes[tid]["name"])
            inputs.add(plain(self.clauses[cid]["clean_text"])[:180])
        return sorted(inputs)

    def add_encoder_candidates(self, vectors, windows, policy):
        concept_ids = sorted(self.concepts)
        prototypes = np.stack([vectors[self.concepts[cid]["name"]] for cid in concept_ids])
        hints = defaultdict(list)
        for cid, tid in self.terms.items():
            clause, term = self.clauses[cid], self.nodes[tid]["name"]
            pavement = self._pavement(clause, term)
            exact = [
                key for key, concept in self.concepts.items()
                if term in concept["aliases"] and concept["pavement_type"] in {None, pavement}
            ]
            if len(exact) == 1:
                hints[exact[0]].append(cid)
                self.edge(tid, "TERM_FOR_CONCEPT", exact[0], [line_evidence(clause, 0)], "identical_term_label")
            elif not exact:
                sims = prototypes @ vectors[term]
                compatible = [
                    int(i) for i in np.argsort(-sims, kind="stable")
                    if (
                        self.concepts[concept_ids[i]]["labels"] != ["PerformanceIndicator"] or "指数" in term
                    ) and (
                        not self.concepts[concept_ids[i]]["pavement_type"]
                        or pavement in {"composite", self.concepts[concept_ids[i]]["pavement_type"]}
                    )
                ]
                if len(compatible) < 2:
                    continue
                first, second = compatible[:2]
                score, margin = float(sims[first]), float(sims[first] - sims[second])
                if score >= policy["entity_similarity_min"] and margin >= policy["entity_margin_min"]:
                    self.edge(tid, "CANDIDATE_ENTITY_LINK", concept_ids[first],
                              [line_evidence(clause, 0)], "encoder_cosine", "pending_review",
                              score=round(score, 6), score_margin=round(margin, 6), model=policy["name"])

        anchors = defaultdict(list)
        for clause, _, window in windows:
            if clause["clause_type"] in {"text_clause", "table"}:
                anchors[clause["id"]].append(window)
        for cid, concepts in self.mentions.items():
            if cid in self.terms or cid not in anchors or self._commentary(self.clauses[cid]):
                continue
            for concept, original in concepts.items():
                if not hints[concept]:
                    continue
                window = next((w for w in anchors[cid] if original["matched_text"] in w), None)
                if not window:
                    continue
                sid = self.clauses[cid]["standard_id"]
                local = [key for key in hints[concept] if self.clauses[key]["standard_id"] == sid]
                candidates = [
                    (float(vectors[window] @ vectors[plain(self.clauses[tid]["clean_text"])[:180]]), tid)
                    for tid in local or hints[concept]
                ]
                score, target = max(candidates)
                if score >= policy["relation_similarity_min"]:
                    self.edge(cid, "CANDIDATE_TERM_DEFINITION", target,
                              [original, line_evidence(self.clauses[target])],
                              "encoder_cosine_with_shared_term", "pending_review",
                              score=round(score, 6), model=policy["name"], concept_id=concept)

    def add_llm_candidates(self, candidate_edges):
        """Attach grounded offline LLM candidate relations strictly as pending_review."""
        for row in candidate_edges:
            src = row.get("from_clause_id")
            tgt = row.get("to_id")
            rel = row.get("relation_type")
            if src not in self.nodes or tgt not in self.nodes or not rel:
                continue
            cand_rel = f"CANDIDATE_{rel}"
            evidence = [
                {
                    "source_id": row["source_id"],
                    "file_sha256": row["file_sha256"],
                    "relative_path": self.clauses[src]["relative_path"] if src in self.clauses else "",
                    "start_line": int(row.get("start_line") or 1),
                    "end_line": int(row.get("end_line") or 1),
                    "locator": row["evidence_locator"],
                    "excerpt": row.get("evidence_excerpt") or row.get("verbatim_quote", ""),
                    "matched_text": row.get("verbatim_quote", ""),
                }
            ]
            self.edge(
                src,
                cand_rel,
                tgt,
                evidence,
                row.get("method", "deepseek_structured_extraction"),
                "pending_review",
                model=row.get("model", "deepseek"),
                condition_summary=row.get("condition_summary", ""),
                evidence_sha256=row.get("evidence_sha256", ""),
            )
