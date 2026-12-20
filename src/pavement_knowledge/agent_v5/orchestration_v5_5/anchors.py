"""Read-only clause location and literal excerpt verification against local originals."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from .. import CORPUS, ROOT
from .tabular import SCORES

_CODE = re.compile(r"JTG\s*(?:[/_／]\s*T\s*)?[A-Z]?\s*\d{2,5}(?:\s*[-－—–]\s*\d{1,3})?\s*[-－—–]\s*\d{4}(?!\d)", re.I)
_CLAUSE = re.compile(r"(?:第\s*|条款?\s*[:：]?\s*)(\d+(?:\s*[.．]\s*\d+){1,4})(?![.．\d])")
_HEADER = re.compile(r"(?:随附文本|条(?:款|文)(?:原文|短摘录|摘录|节选)|第\s*[\d.． ]+\s*条(?:节选|摘录|原文)|规范摘录)")
_METRICS = (*SCORES, "IRI", "RD")
_TOPICS = ("裂缝", "坑槽", "养护历史", "桥梁", "路面调查", "结构承载能力", "预防养护",
           "技术状况评定", "路面损坏", "车辙", "专项检查", "抗滑", "弯沉", "路面平整度")


def _code(text):
    return re.sub(r"\s+", "", text.upper()).replace("_", "/").replace("／", "/").translate(
        str.maketrans({"—": "-", "–": "-", "－": "-"}))


def _clauses(text):
    return {re.sub(r"\s+", "", n).replace("．", ".") for n in _CLAUSE.findall(text)}


def _metrics(text):
    return [s for s in _METRICS if re.search(r"(?<![A-Z0-9])" + s + r"(?![A-Z0-9])", text.upper())]


def _heading(line):
    return _HEADER.search(line) or (_CODE.search(line) and _clauses(line))


def _excerpts(text):
    """Read marked short excerpts only. Table data and the question are never quotes."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if "|" in line or not _heading(line):
            continue
        match = re.search(r"(?:节选|摘录|原文)(?:（[^）]*）)?\s*[:：]\s*(.+)$", line)
        if match:
            quote = match[1]
        else:
            pieces = []
            for j in range(i+1, len(lines)):
                part = lines[j]
                if not part.strip() or "|" in part or _heading(part):
                    break
                pieces.append(part)
            quote = "\n".join(pieces)
        yield line, quote.strip().removeprefix("“").removesuffix("”")


def _stamp(path):
    stat = path.stat()
    return path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


@lru_cache(maxsize=4)
def _catalogue(standards_stamp, clauses_stamp):
    with standards_stamp[0].open(encoding="utf-8-sig") as stream:
        standards = {s["id"]: s for s in map(json.loads, stream)
                     if s.get("review_status") == "approved"
                     and s.get("has_filename_content_conflict") is False
                     and re.fullmatch(r"effective(?:_from_\d{4}_\d{2}_\d{2})?", s.get("validity_status", ""))
                     and s.get("claimed_standard_code", s["standard_code"]) == s["standard_code"]
                     and s.get("claimed_title", s["title"]) == s["title"]}
    rows = []
    with clauses_stamp[0].open(encoding="utf-8-sig") as stream:
        for c in map(json.loads, stream):
            s = standards.get(c.get("standard_id"))
            if (not s or c.get("review_status") != "approved" or c.get("clause_type") != "text_clause"
                    or c.get("standard_code") != s["standard_code"]
                    or c.get("claimed_standard_code", c["standard_code"]) != s["standard_code"]
                    or c.get("valid_from") != s.get("effective_date")
                    or c.get("file_sha256") != s.get("file_sha256")):
                continue
            rows.append((s, c))
    return rows


def _original(s, originals):
    """Re-read originals per call, even on inventory cache hits."""
    rel = Path(s["relative_path"])
    if rel.is_absolute() or ".." in rel.parts or rel.suffix != ".md":
        return None
    path = (ROOT / rel).resolve()
    if path.parent != CORPUS["originals"].resolve():
        return None
    if path not in originals:
        raw = path.read_bytes()
        originals[path] = hashlib.sha256(raw).hexdigest(), raw.decode("utf-8-sig").splitlines()
    digest, lines = originals[path]
    if digest != s["file_sha256"]:
        return None
    return rel, lines


def _verified(s, c, originals):
    original = _original(s, originals)
    if not original:
        return None
    rel, lines = original
    start = c["start_line"]
    raw = c["raw_text"].rstrip()
    end = start + raw.count("\n")
    if not raw or not 1 <= start <= end <= len(lines) or end > c["end_line"]:
        return None
    if "\n".join(lines[start-1:end]).rstrip() != raw:
        return None
    # A clause number can recur in a separate explanatory appendix.
    if not re.match(r"^\s*(?:#+\s*)?" + re.escape(c["clause_number"]).replace(r"\.", r"\s*\.\s*") + r"(?![\d.])", raw):
        return None
    if any(line.strip() == "条文说明" for line in lines[:start-1]):
        earlier = re.compile(r"^\s*" + re.escape(c["clause_number"]) + r"(?![.\d])")
        if any(earlier.match(line) for line in lines[:start-1]):
            return None
    return f"{rel.as_posix()}#L{start}-L{end}"


def _date_ok(s, c, as_of):
    published, effective = date.fromisoformat(s["publish_date"]), date.fromisoformat(s["effective_date"])
    return (published <= effective <= as_of and (not s.get("superseded_year") or as_of.year < s["superseded_year"])
            and (not c.get("valid_to") or as_of <= date.fromisoformat(c["valid_to"])))


def _find(question, heading, quote, catalogue):
    codes = {_code(s) for s in _CODE.findall(question + "\n" + heading)}
    numbers = _clauses(question) | _clauses(heading)
    titles = {_CODE.sub("", t).strip() for t in re.findall("《([^》]+)》", heading + "\n" + question)
              if _CODE.search(t) or re.search("规范|标准|规程|办法", t)}
    titles.discard("")
    if heading and (not _CODE.search(heading) or not _clauses(heading) or not 8 <= len(quote) <= 1500):
        return []
    if len(codes) > 1 or len(numbers) > 1 or len(titles) > 1:
        return []
    if re.search("JTG", question + heading, re.I) and not codes:
        return []
    at = re.search(r"(?:截至|按|核实|在)?(20\d{2})年(?:度)?(?:时|当时)?适用", question)
    as_of = date(int(at[1]), 12, 31) if at else date.today()
    topics = [t for t in _TOPICS if t in question] + _metrics(question)
    if not numbers and not topics:
        return []
    found, originals = [], {}
    for s, c in catalogue:
        if codes and _code(s["standard_code"]) not in codes:
            continue
        if numbers and c["clause_number"] not in numbers:
            continue
        if titles and s["title"] not in titles:
            continue
        if heading and quote not in c["raw_text"]:
            continue
        if not numbers and not any(t in c["raw_text"] for t in topics):
            continue
        try:
            locator = _verified(s, c, originals) if _date_ok(s, c, as_of) else None
        except (OSError, KeyError, ValueError, TypeError):
            continue
        if locator:
            found.append((s, c, locator))
            if len(found) >= 4:
                break
    if numbers and len(found) != 1:
        return []
    return found


def _edition(question, catalogue):
    codes = {_code(code) for code in _CODE.findall(question)}
    if len(codes) != 1 or _clauses(question) or _metrics(question) or any(t in question for t in _TOPICS):
        return None
    if re.search("条款|条文|节选|摘录|依据|适用", question):
        return None
    standards = {s["id"]: s for s, _ in catalogue if _code(s["standard_code"]) in codes}
    if len(standards) != 1:
        return None
    s = next(iter(standards.values()))
    titles = {_CODE.sub("", title).strip() for title in re.findall("《([^》]+)》", question)}
    if titles - {"", s["title"]}:
        return None
    try:
        if not _date_ok(s, {}, date.today()) or not _original(s, {}):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {"类型": "版本定位", "标准": s["standard_code"], "标题": s["title"],
            "生效日期": s["effective_date"], "位置": s["relative_path"]}


def analyze_anchors(question: str, rows: list[dict], *, instructions: str = "") -> dict:
    """Return local locations and metric-name intersections, never a rule or engineering decision."""
    excerpts = list(_excerpts(instructions))
    if not excerpts and re.search("所附节选|随附条文|附件条款|附件原文|随附的.{0,30}节选", question):
        excerpts = [("附件节选", instructions.strip() if "|" not in instructions else "")]
    intent = bool(excerpts or _CODE.search(question) or _clauses(question)
                  or re.search("(?:查询|查找|检索|查阅|核对|查一下|(?<!审)查(?:关于|相关|规范|标准|条文|条款)?).{0,30}(?:条文|规范|标准|条款)|(?:规范|条款|条文).{0,12}(?:出处|依据|检索|定位)", question))
    result = dict(applicable=intent, summary="", rows=[], warnings=[], complete=False, evidence={})
    if not intent:
        return result
    try:
        catalogue = _catalogue(_stamp(CORPUS["standards"]), _stamp(CORPUS["clauses"]))
    except (OSError, ValueError, KeyError, TypeError):
        catalogue = []
    if not excerpts and (edition := _edition(question, catalogue)):
        result.update(complete=True, rows=[edition], evidence={"verified": 0, "editions": 1, "excerpts": 0},
                      summary=f"本地版本《{edition['标准']} {edition['标题']}》自{edition['生效日期']}施行，原件 {edition['位置']}。")
        return result
    headers = {str(k).strip().upper() for row in rows for k in row}
    fields = [s for s in _METRICS if s in headers or s + "值" in headers]
    compare = bool(re.search("名称|表头|字段核对|逐一比对|指标对照", question))
    verified = 0
    shared, seen, statements = set(), set(), []
    for heading, quote in excerpts or [("", "")]:
        found = _find(question, heading, quote, catalogue)
        if not found:
            result["warnings"].append("未取得版本、审核状态及原文均一致的唯一依据。")
        for hit in found or [None]:
            if hit:
                standard, clause, locator = hit
                verified += 1
                entry = {"类型": "逐字核验" if heading else "条款定位", "标准": standard["standard_code"],
                         "标题": standard["title"], "条款": clause["clause_number"], "位置": locator,
                         "生效日期": standard["effective_date"]}
                scope = "附件节选逐字匹配" if heading else "核准正文定位"
                statements.append(f"{scope}《{entry['标准']} {entry['标题']}》第{entry['条款']}条，"
                                  f"{entry['生效日期']}起施行，位置 {locator}。")
                text = quote if heading else clause["raw_text"]
            else:
                entry = {"类型": "仅附件文字" if heading else "未定位"}
                statements.append("仅附件文字，未核准为规范条款。" if heading else "未定位到可核验条款。")
                text = quote
            named = set(_metrics(text))
            seen.update(named)
            shared.update(named.intersection(fields))
            if compare and fields and text:
                yes = [f for f in fields if f in named]
                no = [f for f in fields if f not in named]
                statements.append(f"原文字母代码交集为{'、'.join(yes) or '无'}，未出现的表头为{'、'.join(no) or '无'}。")
                result["rows"].extend({**entry, "指标": f, "文字中出现": "是" if f in named else "否"} for f in fields)
            elif hit or heading:
                result["rows"].append(entry)
    if compare and not fields:
        result["warnings"].append("未取得可匹配的表头指标。")
    if verified:
        statements.append("定位结果仅供原文核对，项目适用性另核。")
    result["summary"] = "".join(statements)
    result["complete"] = verified > 0 and not result["warnings"]
    result["evidence"] = {"verified": verified, "excerpts": len(excerpts), "metrics": sorted(seen),
                          "shared": sorted(shared), "not_named": sorted(set(fields) - seen) if verified or any(q for _, q in excerpts) else []}
    return result
