"""Build the local V4.2 corpus. A verified quotation is not an approved engineering rule."""
from collections import Counter, defaultdict
from os.path import abspath
from pathlib import Path
import re

from pavement_knowledge.core.hashing import digest, sha256
from pavement_knowledge.core.io import SNAPSHOT, encode, read_jsonl, read_yaml, write_json
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import LOCATOR, audit, check_span

from . import ANCHORS, ROOT
from .verbatim_audit_v4_2 import audit_v4_2

CORPUS = ROOT / "data/knowledge_v4_2/normative_corpus_v4_2.jsonl"
AUDIT = ROOT / "results/research/knowledge_v4_2/normative_corpus_audit.json"
V3 = SNAPSHOT / "clauses_v3.jsonl"
LEGACY = Path("data/processed/clauses.jsonl")
RULES = Path("ontology/rules/verified_standard_rules_v4_1.yaml")
EDGES = Path("ontology/clause_edge_reviews_v4.jsonl")
RECYCLING = Path("data/standard/JTG_T 5521-2019 公路沥青路面再生技术规范_节选核验.md")
# An independently fixed source digest prevents self-certifying changed excerpts.
EXCERPT_SHA = "bd6bae94afd2744ea68c7dea1a9fa2b117bf97f5fe123cd81fbb4fea3b18974b"
BASIS = "verbatim_markdown_audit_v4_2"
ASSESS, RECYCLE = "JTG 5210-2018", "JTG/T 5521-2019"
APPROVED = "approved_normative"
PENDING = "verbatim_verified_pending_human_signoff"
QUARANTINED = "quarantined"
QUARANTINE = {"GD-ADMIN-MEASURES": {"pending_review": 56}, "JTG 5211-2024": {"conflict": 141},
              "GD-APPENDIX-A-COST": {"pending_review": 9, "conflict": 1}}
PROTECTED = ("data/raw", "data/standard", "data/processed", "data/operational_inputs", "databases",
             "ontology", "configs/thesis_evaluation_v3", "results/research/thesis_evaluation_v3/blind_pack",
             "results/research/knowledge_v4_1", "src/pavement_knowledge/knowledge_v4_1",
             "configs/knowledge_v4_1", ".env", "pyproject.toml", "uv.lock")


def _require(condition, key):
    if not condition:
        raise ValueError(f"V4.2 normative corpus mismatch: {key}")


def _recycling(root):
    """Separate numbered clauses and tables from PDF page labels and commentary."""
    path = root / RECYCLING
    _require(sha256(path) == EXCERPT_SHA, RECYCLING)
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    starts, page = [], None
    for n, line in enumerate(lines, 1):
        if line.startswith("## PDF 第 "):
            page = int(line.split()[3])
        if m := re.match(r"^(表 )?(\d+\.\d+\.\d+(?:-\d+)?)", line):
            starts.append((n, page, bool(m[1]), m[2]))
    rows = []
    for n, page, table, number in starts:
        end = n
        while end < len(lines) and not lines[end].startswith(("## ", "**条文说明**")):
            if re.match(r"^(表 )?\d+\.\d+\.\d+", lines[end]):
                break
            end += 1
        while not lines[end-1]:
            end -= 1
        block = lines[n-1:end]
        raw = "\n".join(block)
        locator = f"{RECYCLING}#L{n}-L{end}"
        key = "CLS_JTGT_5521_2019_" + number.replace(".", "_").replace("-", "_")
        parent = key.rsplit("_", 1)[0] if "-" in number else key
        if table:
            key += "_TABLE"
        headers = next(([s.strip() for s in line.strip("|").split("|")] for line in block if line.startswith("|")), [])
        _require(bool(headers) == table and check_span(locator, raw, root), locator)
        rows.append(dict(
            id=key, clause_id=key, clause_type="table" if table else "text_clause",
            clause_number=("表" if table else "") + number, parent_clause_id=parent if table else None,
            prev_clause_id=rows[-1]["id"] if rows else None, next_clause_id=None,
            standard_code=RECYCLE, claimed_standard_code=RECYCLE, standard_id="STD_JTGT_5521_2019",
            standard_edition_id="STD_JTGT_5521_2019", effective_year=2019, valid_from="2019-11-01", valid_to=None,
            pavement_type="asphalt", applicable_scope="公路沥青路面再生技术规范（节选核验）",
            section_title=block[0] if table else f"公路沥青路面再生技术规范 {number}",
            raw_text=raw, clean_text="\n".join(filter(None, block)), table_headers=headers,
            table_footnotes=[line for line in block if line.startswith("[注]")],
            referenced_indicators=[f"IND_{s}" for s in ("PSSI", "PCI") if s in raw],
            source_id=f"NORM_SRC_{EXCERPT_SHA[:20]}", relative_path=str(RECYCLING), pdf_page=page,
            start_line=n, end_line=end, source_locator=locator, page_or_location=locator,
            source_file_sha256=EXCERPT_SHA, file_sha256=EXCERPT_SHA, clause_content_sha256=digest(raw),
            knowledge_kind="normative_clause", review_status="pending_review", verification_basis=BASIS,
            retrieval_tier=PENDING, verbatim_check_status="matched",
            transform_version="knowledge_v4_2", parser_version="numbered_excerpt_v4_2"))
        if len(rows) > 1:
            rows[-2]["next_clause_id"] = key
    return rows


def _snapshot(root):
    rows = read_jsonl(root / V3)
    sources = {}
    for row in rows:
        code, path = row["standard_code"], row["relative_path"]
        if code in QUARANTINE:
            row.update(retrieval_tier=QUARANTINED, verbatim_check_status="not_checked", quarantine_source=str(V3))
            continue
        if path not in sources:
            sources[path] = (root / path).read_text(encoding="utf-8-sig").splitlines()
        lines = sources[path]
        start, raw = row["start_line"], row["raw_text"]
        # The snapshot can include a blank separator after the final quoted line.
        end = start + raw.count("\n")
        _require(end <= row["end_line"] and not any(lines[end:row["end_line"]]), row["id"])
        locator = f"{path}#L{start}-L{end}"
        if locator != row["source_locator"]:
            row["snapshot_source_locator"] = row["source_locator"]
        row.update(end_line=end, source_locator=locator, page_or_location=locator,
                   retrieval_tier=PENDING if code == ASSESS else APPROVED, verbatim_check_status="matched")
        if code == ASSESS:
            _require(check_span(locator, raw, root), locator)
            row["verification_basis"] = BASIS
        # Two inherited quotes omit Markdown hard breaks. Preserve their original
        # raw_text and checksum, with an exact display copy for verbatim retrieval.
        if row["id"] in {"CLS_JTG_5110_2023_0066_3_5_2", "CLS_JTG_5142_2019_0275_8_6_8"}:
            row["verbatim_text"] = raw + "  "
        locators = row.get("additional_note_locators", [])
        for loc, note in zip(locators, row["table_footnotes"] if locators else [], strict=True):
            match = LOCATOR.fullmatch(loc)
            line = lines[int(match[2])-1]
            _require(match[1] == path and line in (note, note + "  "), loc)
            row.setdefault("supplemental_spans", []).append(
                dict(kind="table_note", source_locator=loc, raw_source_excerpt=line))
        # The V3 parser deliberately dropped the repeated flattened table rows.
        # Retain them as supporting lines, not as duplicate searchable clauses.
        if code == "JTG 5421-2018" and row["clause_number"] == "表5.5.2-2":
            row.setdefault("supplemental_spans", []).append(dict(
                kind="expanded_table_rows", source_locator=f"{path}#L596-L599",
                raw_source_excerpt="\n".join(lines[595:599])))
    # Do not assign the conflicting edition's old source locations to the new 5210.
    rows.extend(c | dict(quarantine_source=str(LEGACY), retrieval_tier=QUARANTINED, verbatim_check_status="not_checked")
                for c in read_jsonl(root / LEGACY) if c["standard_code"] in ("JTG 5211-2024", "GD-APPENDIX-A-COST"))
    return rows


def audit_corpus(rows, root=ROOT):
    """Verify source matches independently of human review and the two retrieval scopes."""
    root = Path(root)
    active, counts, hashes, coverage = {}, defaultdict(Counter), {}, defaultdict(set)
    ids, hard_breaks = set(), []
    for row in rows:
        key, code, status = row["id"], row["standard_code"], row["review_status"]
        _require(key not in ids, key)
        ids.add(key)
        counts[code][status] += 1
        if code in QUARANTINE:
            _require(row.get("retrieval_tier") == QUARANTINED and row.get("verbatim_check_status") == "not_checked"
                     and status in QUARANTINE[code], key)
            continue
        expected = ("pending_review", PENDING) if code in (ASSESS, RECYCLE) else ("approved", APPROVED)
        _require((status, row.get("retrieval_tier")) == expected and row.get("verbatim_check_status") == "matched", key)
        _require(row["clause_id"] == key and row["claimed_standard_code"] == code, key)
        active[key] = row
        path, raw = row["relative_path"], row["raw_text"]
        if path not in hashes:
            hashes[path] = sha256(root / path)
        _require(row["source_file_sha256"] == row["file_sha256"] == hashes[path]
                 and row["clause_content_sha256"] == digest(raw), key)
        quote = row.get("verbatim_text", raw)
        if quote != raw:
            _require(code not in (ASSESS, RECYCLE) and quote == raw + "  ", key)
            hard_breaks.append(key)
        if code in (ASSESS, RECYCLE):
            _require(row.get("verification_basis") == BASIS, key)
        locator = f"{path}#L{row['start_line']}-L{row['end_line']}"
        _require(locator == row["source_locator"] == row["page_or_location"], key)
        for span in [dict(source_locator=locator, raw_source_excerpt=quote), *row.get("supplemental_spans", [])]:
            loc, txt = span["source_locator"], span["raw_source_excerpt"]
            _require(check_span(loc, txt, root) and loc.partition("#")[0] == path, loc)
            first = int(LOCATOR.fullmatch(loc)[2])
            for k in range(first, first + txt.count("\n") + 1):
                coverage[path, k].add(key)

    for key, row in active.items():
        _require(all(not row[k] or row[k] in active for k in
                     ("parent_clause_id", "prev_clause_id", "next_clause_id")), key)

    def joined(span):
        loc, raw = span["source_locator"], span["raw_source_excerpt"]
        match = LOCATOR.fullmatch(loc)
        owners = set()
        for n, line in enumerate(raw.split("\n"), int(match[2])):
            if line:
                members = coverage[match[1], n]
                _require(members, f"{loc} line {n}")
                owners.update(members)
        _require(owners, loc)
        return sorted(owners)

    verification = audit(root / RULES, root)
    _require(verification["passed"], verification["failed"])
    rules = read_yaml(root / RULES)["rules"]
    for rule in rules:
        key = rule["source_clause_id"]
        _require(key in active and active[key]["retrieval_tier"] == APPROVED and key in joined(rule)
                 and active[key]["raw_text"] == rule["raw_source_excerpt"],
                 rule["id"])
        for span in rule.get("source_spans", []):
            joined(span)
    edges = read_jsonl(root / EDGES)
    edge_blanks = []
    for edge in edges:
        ends = {edge["from_clause_id"], edge["to_id"]}
        _require(edge["review_status"] == "approved" and ends <= active.keys(), edge["edge_id"])
        for span in edge.get("source_spans", []):
            key, loc, text = span["clause_id"], span["source_locator"], span["raw_source_excerpt"]
            _require(key in ends and text == active[key]["raw_text"] and key in joined(span), loc)
            if not check_span(loc, text, root):
                # One reviewed envelope ends with a blank separator (L648).
                _require(check_span(loc, text + "\n", root) and
                         loc.partition("-L")[0] == active[key]["source_locator"].partition("-L")[0], loc)
                edge_blanks.append(loc)
    ext = audit_v4_2(root=root)
    _require(ext["passed"], ext["failed"])
    links = {key: joined(span) for key, span in ext["anchors"].items()}
    _require((len(rules), len(edges), len(links)) == (37, 44, 16)
             and len({e["edge_id"] for e in edges}) == len(edges), "join inventory")
    tiers = Counter(c["retrieval_tier"] for c in rows)
    _require(tiers == {APPROVED: 2816, PENDING: 275, QUARANTINED: 207}
             and all(counts[code] == expected for code, expected in QUARANTINE.items()), "source inventories")
    _require((counts[ASSESS]["pending_review"], counts["JTG 5220-2020"]["approved"],
              counts[RECYCLE]["pending_review"]) == (256, 908, 19), "standards inventory")
    return dict(corpus_version="v4_2", total=len(rows), approved=tiers[APPROVED], mismatches=0,
                by_retrieval_tier=dict(tiers), verbatim_matched=len(active),
                by_standard=dict(counts), by_status=dict(Counter(c["review_status"] for c in rows)),
                verified_5210=counts[ASSESS]["pending_review"], verified_5521=counts[RECYCLE]["pending_review"],
                rules=len(rules), edges=len(edges), anchors=len(links), anchor_clause_ids=links,
                markdown_hard_break_cards=hard_breaks, edge_trailing_blank_envelopes=edge_blanks,
                markdown_hard_break_notes=sum(s["kind"] == "table_note" and s["raw_source_excerpt"].endswith("  ")
                                              for r in rows for s in r.get("supplemental_spans", [])),
                inputs_sha256=hashes | {str(p): sha256(root / p) for p in
                                       (V3, LEGACY, RULES, EDGES, ANCHORS.relative_to(ROOT))},
                quarantine_sources={code: str(V3 if code == "GD-ADMIN-MEASURES" else LEGACY) for code in QUARANTINE})


def _destination(path, root):
    """Check both names and targets, even when the caller supplies a different source root."""
    guards = {Path(str(base / part).casefold()) for base in (ROOT, Path(abspath(root)), root.resolve())
              for part in PROTECTED}
    resolved = path.resolve()
    for name in (abspath(path), resolved):
        target = Path(str(name).casefold())
        _require(not any(target.is_relative_to(base) for base in guards), "frozen corpus destination")
    # A multiply linked file may be another name for a frozen inode.
    _require(not resolved.exists() or resolved.is_file() and resolved.stat().st_nlink == 1,
             "frozen corpus destination")
    return resolved


def build_normative_corpus(root=ROOT, *, corpus_path=None, audit_path=None):
    root = Path(root)
    out = _destination(Path(corpus_path) if corpus_path else root / CORPUS.relative_to(ROOT), root)
    report = _destination(Path(audit_path) if audit_path else root / AUDIT.relative_to(ROOT), root)
    _require(str(out).casefold() != str(report).casefold(), "identical output paths")
    rows = _snapshot(root) + _recycling(root)
    summary = audit_corpus(rows, root)
    data = "".join(encode(row) + "\n" for row in rows)
    summary["sha256"] = digest(data)
    for path in (out, report):
        path.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(data, encoding="utf-8")
    write_json(report, summary)
    return summary


if __name__ == "__main__":
    print(encode(build_normative_corpus()))
