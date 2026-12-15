"""Structure-aware parent-child and table-row chunking + domain-dictionary tokenization."""

from __future__ import annotations

from dataclasses import dataclass
from html import unescape
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

import jieba
import yaml


_STD_CODE_RE = re.compile(
    r"(?:JTG(?:/T)?|JTJ|GB(?:/T)?)\s*[A-Z]?\d+(?:[-—]\d+){1,2}", re.IGNORECASE
)
_TABLE_REF_RE = re.compile(r"(?:续)?表\s*[A-Z]?\d+(?:[.\-—]\d+)*")
_CLAUSE_NUM_RE = re.compile(r"\b[A-Z]?\d+\.\d+\.\d+(?:-\d+)?\b")
_ALNUM_CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。；！？\n])")
_HTML_DETAILS_RE = re.compile(r"<details>.*?</details>", re.DOTALL | re.IGNORECASE)
_IMG_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


@dataclass(frozen=True)
class ClauseChunk:
    chunk_id: str
    parent_clause_id: str
    standard_id: str
    standard_code: str
    clause_number: str
    clause_type: str
    section_title: str
    chunk_index: int
    text: str
    raw_excerpt: str
    metadata: dict[str, Any]


def _plain_text(text: str) -> str:
    cleaned = _HTML_DETAILS_RE.sub("", text)
    cleaned = _IMG_MD_RE.sub("", cleaned)
    cleaned = re.sub(r"</t[hd]>", " | ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</tr>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</?[A-Za-z][^>\n]*>", "", cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in unescape(cleaned).splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _extract_table_structure(clause: Mapping[str, Any]) -> tuple[str, list[str], list[list[str]], list[str]]:
    """Return (caption, headers, data_rows, footnotes) for Markdown or HTML tables."""
    raw = clause.get("raw_text") or clause.get("clean_text") or ""
    stripped = _HTML_DETAILS_RE.sub("", raw)
    stripped = _IMG_MD_RE.sub("", stripped)
    footnotes = list(clause.get("table_footnotes") or [])
    headers = [str(h).strip() for h in (clause.get("table_headers") or []) if str(h).strip()]

    caption = ""
    first_line = stripped.splitlines()[0].strip() if stripped.splitlines() else ""
    if first_line and not first_line.startswith("|") and "<table" not in first_line.lower():
        caption = _plain_text(first_line)

    rows: list[list[str]] = []
    if "<table" in stripped.lower() or "<tr" in stripped.lower():
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", stripped, flags=re.DOTALL | re.IGNORECASE):
            cells = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", tr, flags=re.DOTALL | re.IGNORECASE)
            parsed_cells = [
                re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", c))).strip()
                for c in cells
            ]
            if any(parsed_cells):
                rows.append(parsed_cells)
    else:
        for ln in stripped.splitlines():
            s = ln.strip()
            if not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) or not c for c in cells):
                continue
            if any(cells):
                rows.append(cells)

    data_rows: list[list[str]] = []
    if rows:
        if not headers:
            headers = rows[0]
            data_rows = rows[1:]
        elif rows[0] == headers:
            data_rows = rows[1:]
        else:
            # Handle multi-line / slightly different normalization on header row
            norm_h = [re.sub(r"\s+", "", h) for h in headers]
            norm_r0 = [re.sub(r"\s+", "", c) for c in rows[0]]
            data_rows = rows[1:] if norm_r0 == norm_h else rows

    return caption, headers, data_rows, footnotes


def _format_table_block(
    caption: str,
    headers: list[str],
    rows: list[list[str]],
    footnotes: list[str],
) -> str:
    parts: list[str] = []
    if caption:
        parts.append(caption)
    if headers:
        parts.append("| " + " | ".join(headers) + " |")
        parts.append("| " + " | ".join(["---"] * len(headers)) + " |")
    for row in rows:
        parts.append("| " + " | ".join(row) + " |")
    if footnotes:
        parts.extend(footnotes)
    return "\n".join(parts).strip()


def _split_text_sentences(
    body: str,
    target_chars: int,
    max_chars: int,
    overlap_chars: int,
) -> list[str]:
    text = body.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    units: list[str] = []
    for para in text.splitlines():
        p = para.strip()
        if not p:
            continue
        sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(p) if s.strip()]
        for sent in sents:
            if len(sent) <= max_chars:
                units.append(sent)
            else:
                step = max(1, target_chars - overlap_chars)
                for pos in range(0, len(sent), step):
                    units.append(sent[pos : pos + max_chars])
                    if pos + max_chars >= len(sent):
                        break

    chunks: list[str] = []
    current: list[str] = []
    cur_len = 0
    for unit in units:
        u_len = len(unit) + (1 if current else 0)
        if current and cur_len + u_len > max_chars:
            chunks.append("\n".join(current))
            # Build overlap tail from trailing units
            tail: list[str] = []
            tail_len = 0
            for prev in reversed(current):
                if tail_len + len(prev) > overlap_chars and tail:
                    break
                tail.insert(0, prev)
                tail_len += len(prev) + 1
            current = tail
            cur_len = sum(len(x) + 1 for x in current)
        current.append(unit)
        cur_len += u_len
        if cur_len >= target_chars:
            chunks.append("\n".join(current))
            tail = []
            tail_len = 0
            for prev in reversed(current):
                if tail_len + len(prev) > overlap_chars and tail:
                    break
                tail.insert(0, prev)
                tail_len += len(prev) + 1
            current = tail if len(tail) < len(current) else []
            cur_len = sum(len(x) + 1 for x in current)

    if current:
        joined = "\n".join(current)
        if not chunks or joined != chunks[-1]:
            chunks.append(joined)
    return chunks


def build_clause_chunks(
    clauses: Iterable[Mapping[str, Any]],
    *,
    text_target_chars: int = 450,
    text_max_chars: int = 550,
    text_overlap_chars: int = 80,
    table_rows_per_chunk: int = 6,
    include_section_headers: bool = False,
) -> list[ClauseChunk]:
    """Convert parsed clauses into context-enriched parent-child chunks."""
    all_chunks: list[ClauseChunk] = []
    for clause in clauses:
        ctype = str(clause.get("clause_type") or "text_clause")
        if ctype == "section_header" and not include_section_headers:
            continue

        std_id = str(clause.get("standard_id") or "")
        std_code = str(clause.get("standard_code") or "")
        cnum = str(clause.get("clause_number") or "")
        sec_title = str(clause.get("section_title") or "")
        cid = str(clause["id"])
        header_prefix = f"[标准: {std_code} | 章节: {sec_title} | 条款: {cnum}]\n"

        bodies: list[str] = []
        if ctype == "table":
            caption, headers, data_rows, footnotes = _extract_table_structure(clause)
            full_table = _format_table_block(caption, headers, data_rows, footnotes)
            if not full_table:
                full_table = _plain_text(str(clause.get("clean_text") or clause.get("raw_text") or ""))
            if len(full_table) <= text_max_chars or not data_rows:
                bodies = _split_text_sentences(full_table, text_target_chars, text_max_chars, text_overlap_chars) if len(full_table) > text_max_chars * 2 else [full_table]
            else:
                step = max(1, int(table_rows_per_chunk))
                for start in range(0, len(data_rows), step):
                    grp = data_rows[start : start + step]
                    bodies.append(_format_table_block(caption, headers, grp, footnotes))
        elif ctype == "formula":
            plain_formula = _plain_text(str(clause.get("clean_text") or clause.get("raw_text") or ""))
            if len(plain_formula) <= text_max_chars * 2:
                bodies = [plain_formula]
            else:
                bodies = _split_text_sentences(plain_formula, text_target_chars, text_max_chars, text_overlap_chars)
        else:
            plain_body = _plain_text(str(clause.get("clean_text") or clause.get("raw_text") or ""))
            bodies = _split_text_sentences(plain_body, text_target_chars, text_max_chars, text_overlap_chars)

        for idx, body in enumerate(bodies):
            if not body.strip():
                continue
            full_text = header_prefix + body.strip()
            all_chunks.append(
                ClauseChunk(
                    chunk_id=f"{cid}#c{idx:03d}",
                    parent_clause_id=cid,
                    standard_id=std_id,
                    standard_code=std_code,
                    clause_number=cnum,
                    clause_type=ctype,
                    section_title=sec_title,
                    chunk_index=idx,
                    text=full_text,
                    raw_excerpt=body.strip(),
                    metadata={
                        "clause_id": cid,
                        "chunk_id": f"{cid}#c{idx:03d}",
                        "standard_id": std_id,
                        "standard_code": std_code,
                        "clause_number": cnum,
                        "clause_type": ctype,
                        "section_title": sec_title,
                        "pavement_type": clause.get("pavement_type", "composite"),
                        "review_status": clause.get("review_status", "pending_review"),
                        "valid_from": clause.get("valid_from"),
                        "valid_to": clause.get("valid_to"),
                        "locator": clause.get("page_or_location"),
                        "source_id": clause.get("source_id"),
                        "pdf_page": clause.get("pdf_page"),
                        "continuation_of_clause_id": clause.get("continuation_of_clause_id"),
                    },
                )
            )
    return all_chunks


class DomainTokenizer:
    """Jieba-backed tokenizer seeded with pavement engineering ontology terms and standard codes."""

    def __init__(self, root: Path | None = None) -> None:
        self._tokenizer = jieba.Tokenizer()
        self._tokenizer.initialize()
        if root is not None:
            self._load_ontology_terms(root)

    def _load_ontology_terms(self, root: Path) -> None:
        terms: set[str] = {
            "微表处", "普通微表处", "超级微表处", "含砂雾封层", "雾封层", "碎石封层", "纤维封层",
            "超薄罩面", "高韧超薄磨耗层", "超粘磨耗层", "功能性罩面", "结构性补强", "就地热再生",
            "预防养护", "修复养护", "应急养护", "公路技术状况指数", "路面技术状况指数",
            "路面损坏状况指数", "路面行驶质量指数", "路面车辙深度指数", "路面抗滑性能指数",
            "路面结构强度指数", "路面破损率", "纵向裂缝", "横向裂缝", "块状裂缝", "龟裂",
            "水泥混凝土路面", "沥青路面", "条文说明", "交通荷载等级", "V形摊铺箱",
        }
        concept_path = root / "ontology/concept_dictionary.yaml"
        if concept_path.is_file():
            concepts = yaml.safe_load(concept_path.read_text("utf-8")) or {}
            for group in ("performance_indicators", "distress_types"):
                for item in concepts.get(group, []):
                    name = str(item.get("name_cn") or "").split("(")[0].strip()
                    if len(name) >= 2:
                        terms.add(name)
                    for alias in item.get("aliases") or []:
                        a = str(alias).strip()
                        if len(a) >= 2:
                            terms.add(a)
        tax_path = root / "ontology/treatment_taxonomy.yaml"
        if tax_path.is_file():
            taxonomy = yaml.safe_load(tax_path.read_text("utf-8")) or {}
            for item in taxonomy.get("treatments", []):
                name = str(item.get("standard_name") or "").strip()
                if len(name) >= 2:
                    terms.add(name)
                for alias in item.get("aliases") or []:
                    a = str(alias).strip()
                    if len(a) >= 2:
                        terms.add(a)
        for term in sorted(terms):
            self._tokenizer.add_word(term, freq=20000)

    def tokenize(self, text: str) -> list[str]:
        if not text:
            return []
        tokens: list[str] = []
        # Preserve explicit domain identifiers intact before word segmentation
        for m in _STD_CODE_RE.finditer(text):
            tokens.append(re.sub(r"\s+", "", m.group(0)).lower())
        for m in _TABLE_REF_RE.finditer(text):
            tokens.append(re.sub(r"\s+", "", m.group(0)).lower())
        for m in _CLAUSE_NUM_RE.finditer(text):
            tokens.append(m.group(0).lower())
        for m in _ALNUM_CODE_RE.finditer(text):
            tok = m.group(0).lower()
            if len(tok) >= 2:
                tokens.append(tok)

        for seg in self._tokenizer.cut(text, cut_all=False):
            s = seg.strip().lower()
            if not s or re.fullmatch(r"[\W_]+", s):
                continue
            if re.fullmatch(r"\d+", s) and len(s) > 4:
                continue
            tokens.append(s)
        return tokens
