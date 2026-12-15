"""Source registry for the independent normative graph."""

from collections import defaultdict
from dataclasses import asdict
import hashlib
import re
from pathlib import Path

from pavement_knowledge.config import load_config
from pavement_knowledge.retrieval.text import read_lines

from .standards_parser import StandardSpec, _parse_markdown_standard_clauses


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_standard_sources(root, additions):
    processed = root / load_config(root=root).paths.processed_dir
    frozen = defaultdict(list)
    for clause in read_lines(processed / "clauses.jsonl"):
        frozen[clause["standard_id"]].append(clause)
    standards, clauses, quarantine, inputs = [], [], [], {}
    replacements = {item["id"]: item for item in additions}
    for standard in read_lines(processed / "standards.jsonl"):
        path = standard["relative_path"]
        if not path.endswith(".md"):
            continue
        if standard["has_filename_content_conflict"]:
            quarantine.append({
                "id": f"QUARANTINED_{standard['file_sha256']}",
                "legacy_id": standard["id"],
                "relative_path": path,
                "file_sha256": standard["file_sha256"],
                "standard_code": standard["standard_code"],
                "title": standard["title"],
                "claimed_standard_code": standard["claimed_standard_code"],
                "clause_count": len(frozen[standard["id"]]),
                "review_status": "quarantined",
                "reason": "filename_content_conflict",
            })
        elif standard["id"] in replacements:
            raise ValueError(f"Cannot add an edition over a verified registry entry: {path}")
        else:
            rows = frozen[standard["id"]]
            checked = _verify_lines(root, path, standard["file_sha256"], rows)
            inputs[path] = standard["file_sha256"]
            standards.append(standard)
            clauses.extend(checked)

    for item in additions:
        path = item["path"]
        data = (root / path).read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError(f"Manuscript changed since registration: {path}")
        if file_hash(root / item["official_pdf"]) != item["official_sha256"]:
            raise ValueError(f"Archived official PDF differs: {item['official_pdf']}")
        lines = data.decode("utf-8-sig").splitlines()
        front = " ".join(lines[:25])
        if item["title"] not in front or item["code"] not in front:
            raise ValueError(f"Manuscript cover differs from the registry: {path}")
        spec = StandardSpec(
            id=item["id"], relative_path=path, claimed_code=item["code"],
            claimed_title=item["title"], actual_code=item["code"], actual_title=item["title"],
            standard_level="industry_standard", publish_date=item["publish_date"],
            effective_date=item["effective_date"], publish_year=int(item["publish_date"][:4]),
            effective_year=int(item["effective_date"][:4]), supersedes_code=item["supersedes"],
            superseded_year=None, applicable_scope=item["scope"], highway_grades_applicable=item["highway_grades"],
            pavement_type="composite", validity_status="issued",
            review_status="pending_review", audit_note="official_source_spot_checked",
        )
        source_id = f"NORM_SRC_{item['sha256'][:20]}"
        rows = _parse_markdown_standard_clauses(
            spec,
            source_id,
            item["sha256"],
            lines,
            scan_annotations=True,
            guard_formula_boundaries=True,
        )
        checked = _verify_lines(root, path, item["sha256"], rows)
        _scope_clause_ids(checked, item["sha256"])
        for row in checked:
            row["pdf_page"] = item["verified_pdf_pages"].get(row["clause_number"])
            if row["clause_type"] == "table" and row["pdf_page"] is None:
                hint = re.search(r"<summary>.*?PDF 第 (\d+) 页", row["raw_text"])
                if hint:
                    row["pdf_page_hint"] = int(hint[1])
        inputs[path] = item["sha256"]
        inputs[item["official_pdf"]] = item["official_sha256"]
        assets = set(re.findall(r"!\[[^\]]*\]\(([^)]+)\)", "\n".join(lines)))
        missing = sorted(asset for asset in assets if "://" not in asset and not (root / path).parent.joinpath(asset).exists())
        notice = next(
            ({"source_id": source_id, "relative_path": path, "file_sha256": item["sha256"],
              "locator": f"{path}#L{index}-L{index}", "start_line": index, "end_line": index,
              "excerpt": line, "pdf_page": 2}
             for index, line in enumerate(lines[:45], 1) if "同时废止" in line),
            None,
        )
        props = asdict(spec)
        for key in ("actual_code", "actual_title"):
            del props[key]
        standards.append(props | {
            "standard_code": item["code"], "title": item["title"], "source_id": source_id,
            "file_sha256": item["sha256"], "valid_from": spec.effective_date,
            "clause_count": len(checked), "official_notice": item["official_notice"],
            "official_pdf": item["official_pdf"], "official_sha256": item["official_sha256"],
            "replacement_notice": notice, "missing_manuscript_images": missing,
        })
        clauses.extend(checked)

    for path in (processed / "standards.jsonl", processed / "clauses.jsonl"):
        label = path.relative_to(root) if path.is_relative_to(root) else path
        inputs[str(label)] = file_hash(path)
    return standards, clauses, quarantine, inputs


def _scope_clause_ids(clauses, digest):
    ids = {row["id"]: f"NORM_{digest[:16]}_{row['id']}" for row in clauses}
    for row in clauses:
        row["id"] = ids[row["id"]]
        for field in ("parent_clause_id", "prev_clause_id", "next_clause_id"):
            if row[field]:
                row[field] = ids[row[field]]


def _verify_lines(root, path, sha256, clauses):
    data = (root / path).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError(f"Current source differs from the registered SHA-256: {path}")
    lines = data.decode("utf-8-sig").splitlines()
    checked = []
    for clause in clauses:
        start, end = clause["start_line"], clause["end_line"]
        raw = "\n".join(lines[start - 1 : end]).strip()
        if not 1 <= start <= end <= len(lines) or raw != clause["raw_text"] or sha256 != clause["file_sha256"]:
            raise ValueError(f"Clause {clause['id']} does not match {path}#L{start}-L{end}")
        checked.append(clause | {"relative_path": path})
    return checked
