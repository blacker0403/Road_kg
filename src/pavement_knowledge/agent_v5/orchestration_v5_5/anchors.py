"""Read-only clause location and literal excerpt verification against local originals."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from .. import CORPUS, ROOT
from .tabular import SCORES, _text, _number
from .diagnosis import _score

EXCERPT_FIELDS = frozenset({"养护类型","设计单元编号","专项数据调查","病害层位","病害成因","泛油面积㎡","泛油面积m2"})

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


def _crosswalk(question, quote, rows, label, output, statements, warnings):
    """Show what an attached excerpt actually mentions beside the original fields.

    This is a local evidence review. No conditions from an excerpt are activated
    as rules, and the excerpt cannot create an action or an approved citation.
    """
    if not rows or not quote:
        return
    inventory = any(k in question for k in ("指标类别","缺失类别","指标项","指标清单","应检项目"))
    if inventory:
        # A positive match for a method-only statement. Longer passages may
        # carry additional obligations, even without Latin indicator codes.
        methods = re.fullmatch(
            r"(?:(?:路面|沿线设施|公路|桥涵|隧道|路基)(?:技术状况)?(?:调查|检测)?)?"
            r"(?:可|宜|应)?采用(?:人工调查|自动化检测)(?:(?:或|和|、)(?:人工调查|自动化检测))?(?:方式|方法)?[。.]?",
            quote.strip())
        if methods:
            statements.append("所给节选只说明调查方式，未列出可逐项核对的指标清单。"
                              "原表缺值与规范要求缺项分开记录，不能据此认定类别缺失或全部覆盖。")
            warnings.append("请补齐适用对象和规定应检项目的原文。")
            for field in SCORES:
                if any(field in row for row in rows):
                    valid = sum(_score(row,field) is not None for row in rows)
                    output.append({"类型":label,"核对事项":"指标类别与调查方式","指标":field,
                                   "有效记录数":valid,"未取得有效值数":len(rows)-valid,"类别要求":"未能据此确定"})
    if "泛油" in quote and "面积" in quote and "泛油" in question:
        base = sum("沥青" in _text(r.get("路面")) for r in rows)
        areas = sum(any((v:=_number(r.get(k))) is not None and v>=0 for k in ("泛油面积㎡","泛油面积m2")) for r in rows)
        statements.append(f"摘录中{base}条标有沥青路面，{areas}条有明确的泛油面积。路面类型只能对应描述对象，"
                          "检测区间长度和综合评分不能换算为泛油面积。")
    design = "设计单元" in quote and "修复养护" in quote and "设计单元" in question
    investigation = "专项" in quote and "病害" in quote and any(k in question for k in ("大中修","发展速率","病害成因","支撑"))
    if design or investigation:
        metrics = [m for m in _metrics(question) if m in SCORES]
        if len(rows)>1000:
            warnings.append("逐段条文对照请将范围收窄至一千条以内。")
            return
        missing = pending = 0
        for r in rows:
            item = {"类型":label, "核对事项":"随件与原表字段",
                    **{k:r[k] for k in ("行号","原表行号","年份","路线","方向","车道","起点m","终点m","路面") if k in r}}
            bad = [m for m in metrics if _score(r,m) is None]
            item.update({m:r.get(m) for m in metrics})
            item["指标缺项"] = "、".join(bad) or ("无" if metrics else "未指定指标")
            missing += bool(bad)
            if design:
                kind, unit = _text(r.get("养护类型")), _text(r.get("设计单元编号"))
                item.update(养护类型=kind or "待核",设计单元编号=unit or "待核",
                            设计单元前提=("原表列为修复养护，核设计依据" if kind=="修复养护" and unit
                                       else "原表列作其他类型，需核决定文件" if kind and unit
                                       else "待核养护类型决定和设计单元划分"))
                pending += not (kind and unit)
            if investigation:
                for f in ("专项数据调查","病害层位","病害成因"):
                    item[f] = _text(r.get(f)) or "待核"
            output.append(item)
        statements.append(f"按原表逐段核对{len(rows)}条，其中{missing}条存在所查指标缺项。")
        if design:
            statements.append(f"随件前提是已确定为修复养护的设计单元。{pending}条缺少可核的类型或单元标识。"
                              "路面材质和评分齐全不能替代设计单元划分、养护类型决定及技术设计文件。")
            if pending:
                warnings.append("设计单元适用前提待核。")
        if investigation:
            statements.append("同址可比评分的年变化只反映评分趋势，不能换算为病害面积或深度发展速度。"
                              "应对照随件所列专项调查、病害层位、成因和趋势，核实后方能比较处治范围。")
            if "未开展" in question or "尚未开展" in question:
                statements.append("按补充说明，未开展专项检测的分项按未检测处理，不列为漏填，不计算跨期速率。")
            warnings.append("评分变化只能作为复核线索，不能独立支撑大中修选型。")
    if "中断交通" in quote and "分流" in quote and "观察清单" in question:
        statements.append("节选中的分流针对中断交通时的交通组织，未给出计划清单的进退准则。"
                          "建议边界外低等级或缺测记录先列观察项，避免直接排除造成漏查。由计划岗登记，"
                          "检测岗在下一轮编制前复测，出现安全线索时立即提请现场复核。核实属计划范围后转入评估，"
                          "经复核排除风险或确认重复的，留存依据后移出。未收到边界外明细，暂不指认具体路段。")


def analyze_anchors(question: str, rows: list[dict], *, instructions: str = "") -> dict:
    """Return local locations and metric-name intersections, never a rule or engineering decision."""
    excerpts = [item for doc in instructions.split("〔独立随件分隔〕") for item in _excerpts(doc)]
    marked = bool(excerpts)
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
    for index,(heading, quote) in enumerate(excerpts or [("", "")],1):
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
            if marked and heading and 0 < len(quote) <= 1500:
                entry.update(随件序号=index,随件原文=quote)
                numbers, codes = _clauses(heading), _CODE.findall(heading)
                if len(numbers)==1:
                    entry["随件标称条款"] = next(iter(numbers))
                if len(codes)==1:
                    entry["随件标称版本"] = codes[0]
                statements.append(f"随件节选{index}原文见核对表。")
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
            if "随件原文" in entry:
                _crosswalk(question,quote,rows,entry["类型"],result["rows"],statements,result["warnings"])
    if compare and not fields:
        result["warnings"].append("未取得可匹配的表头指标。")
    if verified:
        statements.append("定位结果仅供原文核对，项目适用性另核。")
    result["summary"] = "".join(statements)
    result["complete"] = verified > 0 and not result["warnings"]
    result["evidence"] = {"verified": verified, "excerpts": len(excerpts), "metrics": sorted(seen),
                          "shared": sorted(shared), "not_named": sorted(set(fields) - seen) if verified or any(q for _, q in excerpts) else []}
    return result
