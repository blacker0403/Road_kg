"""Compare independently stored spans to the cited edition and inclusive Markdown lines."""
from hashlib import sha256
import re
from unicodedata import normalize

from pavement_knowledge.knowledge_v3 import SNAPSHOT, encode, read_jsonl, read_yaml
from pavement_knowledge.knowledge_v3.rule_registry_v3 import SUPPLEMENT
from . import EDGES, ROOT, RULES

REF = "CLS_JTGT_5142_01_2021_0075_5_1_5"
ART = "CLS_JTGT_5521_2019_4_2_3"
TABLE = ART + "_TABLE"
HIR = "RULE_JTGT5142_2021_HIR_COND"
FIXES = {"CEDG_d99f8e910678", "CEDG_910933f29240"}
EXCERPT = "data/standard/JTG_T 5521-2019 公路沥青路面再生技术规范_节选核验.md"


def normalized(s):
    return "".join(normalize("NFKC", s).split())


def check_span(locator, excerpt, root=ROOT):
    match = re.fullmatch(r"(data/standard/[^/]+\.md)#L([1-9]\d*)(?:-L([1-9]\d*))?(?: \(p\.\d+\))?", locator)
    if not match or not (root / match[1]).is_file():
        return False
    lines = (root / match[1]).read_text("utf-8-sig").splitlines()
    lo, hi = int(match[2]), int(match[3] or match[2])
    return (1 <= lo <= hi <= len(lines) and bool(normalized(excerpt))
            and normalized(excerpt) in normalized("".join(lines[lo-1:hi])))


def audit(rules_path=RULES, edges_path=EDGES, root=ROOT):
    nodes = {c["id"]: c for c in read_jsonl(root / SNAPSHOT / "clauses_v3.jsonl")}
    old = {e["edge_id"]: e for e in read_jsonl(root / SNAPSHOT / "graph_edges_v3.jsonl")
           if e["review_status"] == "approved"}
    rules = read_yaml(rules_path)["rules"]
    supplement = read_yaml(root / SUPPLEMENT)["rules"]
    reviews = [e for e in read_jsonl(edges_path) if e["review_status"] == "approved"]
    results, curated = [], []
    expected = {key: (old[key]["from_clause_id"], REF) for key in FIXES}
    expected.update({"V4_REFERENCE_" + cid: (REF, cid) for cid in (ART, TABLE)})
    locators = {ART: EXCERPT + "#L105-L105", TABLE: EXCERPT + "#L107-L115",
                REF: nodes[REF]["relative_path"] + "#L494-L494"}

    def verify(item):
        return check_span(item["source_locator"], item["raw_source_excerpt"], root)

    def record(kind, key, spans, binding):
        failures = [s["source_locator"] for s in spans if not verify(s)]
        results.append(dict(kind=kind, id=key, passed=bool(binding and not failures),
                            binding_ok=bool(binding), mismatches=failures,
                            locators=[s["source_locator"] for s in spans]))

    for r in rules + supplement:
        spans = [r, *r.get("source_spans", [])]
        if "source_clause_id" in r:
            c = nodes.get(r["source_clause_id"], {})
            binding = (c.get("standard_code") == r["standard_version"]
                       and c.get("clause_number") == r["source_clause_number"]
                       and r["source_locator"] == locators.get(c.get("id"), c.get("source_locator", "").split(" (p.")[0])
                       and normalized(r["raw_source_excerpt"]) == normalized(c["raw_text"]))
            if r["id"] == HIR:
                binding &= (r["rule_modality"] == "recommendation"
                            and [s["source_locator"] for s in spans] == [locators[k] for k in (REF, ART, TABLE)]
                            and [s.get("clause_id") for s in spans[1:]] == [ART, TABLE])
        else:
            path, line = r["source_locator"].split("#L")
            binding = any(c["relative_path"] == path and c["standard_code"] == r["standard_version"]
                          and c["start_line"] <= int(line) <= c["end_line"]
                          and r["clause"].startswith("第" + c["clause_number"] + "条") for c in nodes.values())
        record("rule", r["id"], spans, binding)
    for e in reviews:
        key = e["edge_id"]
        if key in expected:
            spans = e.get("source_spans", [])
            binding = (e["relation_type"] == "REFERENCES" and (e["from_clause_id"], e["to_id"]) == expected[key]
                       and [s["clause_id"] for s in spans] == list(expected[key])
                       and all(s["source_locator"] == (locators.get(s["clause_id"]) or
                               nodes[s["clause_id"]]["source_locator"]) for s in spans)
                       and sha256(encode(spans).encode()).hexdigest() == e["evidence_sha256"])
        else:
            binding = key in old and old[key]["review_receipt"] == e
            spans = [dict(source_locator=nodes[k]["source_locator"], raw_source_excerpt=nodes[k]["raw_text"])
                     for k in (e["from_clause_id"], e["to_id"]) if k in nodes]
            binding &= len(spans) == 2
            if key in old:
                original = old[key]
                literal = check_span(original["evidence_locator"], original["matched_excerpt"], root)
                if original["audit_method"] == "line_verified_normative_rule_and_conflict_curation":
                    if not literal:
                        curated.append(key)
                else:
                    binding &= literal
        record("edge", key, spans, binding)

    legacy = read_yaml(root / "ontology/rules/verified_standard_rules.yaml")["rules"]
    bad = nodes[old[sorted(FIXES)[0]]["to_clause_id"]]
    negatives = [dict(id=k, source_locator=bad["source_locator"], claim=old[k]["matched_excerpt"],
                      matched=check_span(bad["source_locator"], "结构强度", root)) for k in sorted(FIXES)]
    negatives += [dict(id=r["id"], source_locator=bad["source_locator"], claim=r["raw_source_excerpt"],
                       matched=check_span(bad["source_locator"], "结构强度", root))
                  for r in legacy if "4.1.2" in r["raw_source_excerpt"]]
    alternatives = dict(source_locator="data/standard/JTG 5110-2023 公路养护技术标准.md#L733",
                        raw_source_excerpt="且每类养护需求单元的备选方案不应少于2个。")
    record("comparison_target", "JTG 5110-2023 5.3.1", [alternatives], True)
    inventory = ({r["id"] for r in rules} == {r["id"] for r in legacy} | {HIR}
                 and {e["edge_id"] for e in reviews} == old.keys() | expected.keys()
                 and len({(r["kind"], r["id"]) for r in results}) == len(results))
    failed = [r["id"] for r in results if not r["passed"]]
    return dict(passed=inventory and not failed and not any(x["matched"] for x in negatives),
                inventory_ok=inventory, rules=len(rules)+len(supplement), approved_edges=len(reviews),
                checks=results, failed=failed, legacy_negative_controls=negatives,
                legacy_curated_nonverbatim=sorted(curated),
                interpretation_warnings={r["id"]: r["audit_note"] for r in rules if "audit_note" in r},
                legacy_nonverbatim=[r["id"] for r in legacy if not verify(r)],
                excerpt_sha256=sha256((root / EXCERPT).read_bytes()).hexdigest(),
                scope="NFKC、去空白，保留数字、标点、单位和比较符。旧边核对原签核及两端全文，策展说明不作引文。")
