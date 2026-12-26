"""Reproduce the owner's bounded v4.2 signoff and an inactive cross-standard review queue."""
from collections import Counter, defaultdict
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from unicodedata import normalize

from pavement_knowledge.agent_v5 import domain_search
from pavement_knowledge.core.hashing import digest, sha256 as file_sha256
from pavement_knowledge.core.io import ROOT, encode
from pavement_knowledge.knowledge_v4_2.normative_corpus import (
    APPROVED, ASSESS, BASIS, EDGES, PENDING, QUARANTINE, QUARANTINED, RECYCLE,
)

INPUT = Path("data/knowledge_v4_2/normative_corpus_v4_2.jsonl")
SIGNOFF = Path("ontology/normative_signoff_v4_3.jsonl")
OUTPUT = Path("data/knowledge_v4_3/normative_corpus_v4_3.jsonl")
AUDIT = Path("results/research/knowledge_v4_3/normative_v4_3_audit.json")
QUEUE = AUDIT.with_name("pending_clause_edges_v4_3.csv")
# This authorization applies to these exact bytes, never to a future batch of similar size.
AUTHORIZED_SHA256 = "20b1d8babe33ed8ea4ad1b65835b73a5fc529515b82d6f45e1014f35f404d801"
REVIEWER = "project_owner_hut"
REVIEWED_AT_UTC = "2026-12-26T14:19:59Z"
SCAN = {"JTG/T 5310-2026", ASSESS, "JTG 5142-2019", "JTG 5421-2018"}
# Two H20 references use the OCR dash 一. Preserve the literal reading in the CSV.
STANDARD = re.compile(r"(?<![A-Z/])JTG\s*(/T)?\s*([A-Z]\d{2}|\d{4})(?:\s*[-一]\s*(\d{4}))?(?!\d)")
NUMBER = re.compile(r"[\s)》]*(?:中\s*)?(附录\s*[A-Z]|(?:表|式|第)?\s*\(?(?:\d+|[A-Z])(?:\s*\.\s*\d+)+(?:-\d+)?)")
INDICATOR = re.compile(r"(?<![A-Z])(?:PCI|PQI|RQI|RDI|SRI|PBI|PWI|PSSI)(?![A-Z])")


def _require(ok, detail):
    if not ok:
        raise ValueError(f"v4.3 normative audit failed: {detail}")


def _verify(row, root, hashes):
    key, path, raw = row["id"], row["relative_path"], row["raw_text"]
    if path not in hashes:
        source = root / path
        _require(source.parent == root / "data/standard" and source.suffix == ".md" and source.is_file(),
                 f"source {path}")
        hashes[path] = file_sha256(source)
    _require(row["clause_id"] == key and row["claimed_standard_code"] == row["standard_code"]
             and row["source_file_sha256"] == row["file_sha256"] == hashes[path]
             and row["clause_content_sha256"] == digest(raw), f"source checksum {key}")
    loc = f"{path}#L{row['start_line']}-L{row['end_line']}"
    _require(row["verbatim_check_status"] == "matched" and row["source_locator"] == row["page_or_location"] == loc
             and domain_search.check_span(loc, row.get("verbatim_text", raw), root), f"anchor {key} at {loc}")
    for span in row.get("supplemental_spans", []):
        loc = span["source_locator"]
        _require(loc.partition("#")[0] == path and domain_search.check_span(loc, span["raw_source_excerpt"], root),
                 f"supplemental anchor {key} at {loc}")


def _sign(rows, root):
    signed, hashes = [], {}
    counts = defaultdict(lambda: dict(total=0, approved_normative=0, quarantined=0, signed_off_count=0))
    _require(len({r["id"] for r in rows}) == len(rows) == 3298, "source inventory")
    for row in rows:
        code, tier = row["standard_code"], row["retrieval_tier"]
        count = counts[code]
        count["total"] += 1
        if code in QUARANTINE:
            _require(tier == QUARANTINED and row["review_status"] in QUARANTINE[code]
                     and row["verbatim_check_status"] == "not_checked", row["id"])
            count[QUARANTINED] += 1
            continue
        _verify(row, root, hashes)
        if tier == PENDING:
            _require(code in (ASSESS, RECYCLE) and row["review_status"] == "pending_review"
                     and row["verification_basis"] == BASIS, row["id"])
            binding = {k: row[k] for k in ("clause_id", "standard_code", "clause_number", "source_locator",
                                           "clause_content_sha256")}
            signed.append(dict(binding, reviewer=REVIEWER, reviewed_at_utc=REVIEWED_AT_UTC,
                               decision="approved", verification_basis=BASIS))
            row.update(review_status="approved", retrieval_tier=APPROVED, signed_off_by=REVIEWER,
                       prior_retrieval_tier=tier, reviewed_at_utc=REVIEWED_AT_UTC)
            count["signed_off_count"] += 1
        else:
            _require(tier == APPROVED and row["review_status"] == "approved", row["id"])
        count[APPROVED] += 1
    _require(Counter(s["standard_code"] for s in signed) == {ASSESS: 256, RECYCLE: 19}, "signoff scope")
    for code, expected in QUARANTINE.items():
        _require(Counter(r["review_status"] for r in rows if r["standard_code"] == code) == expected, code)
    return signed, dict(counts), hashes


def _reference_text(row):
    # Omit file links and HTML markup, retaining the visible subscript and table text.
    raw = row.get("verbatim_text", row["raw_text"])
    text = re.sub(r"!\[[^\]]*\]\([^\n]*?\)|<[^>]*>", "", raw)
    return normalize("NFKC", text).translate(str.maketrans("—–", "--"))


def _pending_edges(rows, approved):
    """Exact citation when unique, otherwise keep the literal code. Shared metrics are only clues."""
    targets, calculations = defaultdict(list), defaultdict(list)
    for row in rows:
        if row["retrieval_tier"] != APPROVED:
            continue
        targets[row["standard_code"], row["clause_number"]].append(row)
        if row["standard_code"] == ASSESS and row["clause_type"] == "text_clause":
            text = _reference_text(row)
            for match in INDICATOR.finditer(text):
                if re.match(r"\s*应按式", text[match.end():]):
                    calculations[match[0]].append(row)

    candidates = {}

    def offer(source, to_id, code, number, relation, cited, indicator=""):
        pair = source["id"], to_id
        if pair in approved or pair in candidates or code in QUARANTINE:
            return
        candidates[pair] = dict(
            edge_id="P43_" + digest(encode(pair))[:20], from_clause_id=source["id"], to_id=to_id,
            relation_type=relation, review_status="pending_review", from_standard_code=source["standard_code"],
            from_clause_number=source["clause_number"], to_standard_code=code, to_clause_number=number,
            indicator=indicator, reference=cited, source_locator=source["source_locator"],
            clause_content_sha256=source["clause_content_sha256"])

    for row in rows:
        code = row["standard_code"]
        if code not in SCAN or row["retrieval_tier"] != APPROVED:
            continue
        text = _reference_text(row)
        for match in STANDARD.finditer(text):
            family = f"JTG{match[1] or ''} {match[2]}"
            target = family + ("-" + match[3] if match[3] else "")
            if family == code.rsplit("-", 1)[0]:
                continue
            suffix = NUMBER.match(text, match.end())
            number = re.sub(r"[\s第(]", "", suffix[1]) if suffix else ""
            hits = targets.get((target, number), ())
            # A missing edition, missing number or ambiguous appendix must not pick an arbitrary clause.
            to_id = hits[0]["id"] if len(hits) == 1 else "STD_REF:" + target + ("#" + number if number else "")
            offer(row, to_id, target, number, "REFERENCES", text[match.start():suffix.end() if suffix else match.end()])
        if code != ASSESS:
            for token in sorted(set(INDICATOR.findall(text))):
                hits = calculations.get(token, ())
                if len(hits) == 1:
                    dest = hits[0]
                    offer(row, dest["id"], ASSESS, dest["clause_number"], "SHARES_INDICATOR", token, token)
    return [candidates[key] for key in sorted(candidates)]


def _publish(root, files):
    """Validate all destinations before the first write. Publish the audit last."""
    for name in files:
        path = root / name
        _require(path.resolve() == path and (not path.exists() or path.is_file() and path.stat().st_nlink == 1),
                 f"linked destination {name}")
    for name, payload in files.items():
        path = root / name
        if path.is_file() and path.read_bytes() == payload:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            try:
                handle.write(payload)
                handle.flush()
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)


def build_normative_corpus(root=ROOT):
    root = Path(root).resolve()
    data = (root / INPUT).read_bytes()
    input_sha = sha256(data).hexdigest()
    _require(input_sha == AUTHORIZED_SHA256, "unauthorized v4.2 source digest")
    rows = list(map(json.loads, data.splitlines()))
    signed, counts, sources = _sign(rows, root)
    edges = (root / EDGES).read_bytes()
    approved = {(e["from_clause_id"], e["to_id"]) for e in map(json.loads, edges.splitlines())
                if e["review_status"] == "approved"}
    _require(len(approved) == 44, "approved edge inventory")
    pending = _pending_edges(rows, approved)
    _require(pending, "empty review queue")
    csv_text = StringIO(newline="")
    writer = csv.DictWriter(csv_text, fieldnames=list(pending[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(pending)
    queue = csv_text.getvalue().encode()
    signoff = "".join(encode(r) + "\n" for r in signed).encode()
    output = "".join(encode(r) + "\n" for r in rows).encode()
    tiers = Counter(r["retrieval_tier"] for r in rows)
    _require(tiers == {APPROVED: 3091, QUARANTINED: 207}, "output inventory")
    report = dict(corpus_version="v4_3", total=len(rows), approved_normative=tiers[APPROVED],
                  quarantined=tiers[QUARANTINED], verbatim_matched=tiers[APPROVED], mismatches=0,
                  signed_off_by=REVIEWER, signed_off_count=len(signed), by_standard=counts,
                  input_sha256=input_sha, signoff_sha256=sha256(signoff).hexdigest(),
                  output_sha256=sha256(output).hexdigest(), source_files_sha256=sources,
                  approved_edges_sha256=sha256(edges).hexdigest(), approved_edge_count=len(approved),
                  pending_edges_sha256=sha256(queue).hexdigest(), pending_edge_count=len(pending),
                  pending_by_relation=dict(Counter(e["relation_type"] for e in pending)))
    audit = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    _publish(root, {SIGNOFF: signoff, OUTPUT: output, QUEUE: queue, AUDIT: audit})
    return report


if __name__ == "__main__":
    print(encode(build_normative_corpus()))
