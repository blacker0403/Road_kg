"""Compare user-supplied statements with immutable, already scoped source rows."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from itertools import combinations
import re

from .diagnosis import _SITE, _basis, _score, _year
from .reconcile import _PAIR, _ROUTES, _register_turns
from .scenario_checks import _count, _result
from .scope import _station
from .tabular import SCORES, _number, _text
from .worksheet import _fmt, _refs

TITLE = "补充陈述与原表对照"
_PERIOD = re.compile(r"(?<![A-Z0-9+])((?:19|20|21)\d{2})(?:年?(?:至|到|—|-)((?:19|20|21)\d{2}))?年")
_SCORE = re.compile(rf"(?<![A-Z])({'|'.join(SCORES)})(?:值)?(?:为|是|=|：|:)?"
                    r"([+-]?\d{1,10}(?:\.\d{1,10})?)(分|点|%|％|毫米|米)?(?=$|[，,、。；;及和与])")
_STRUCTURE = re.compile(r"构造物(?:栏|类型)?(?:由(?:桥梁|路基|涵洞|隧道))?(?:应|需)?"
                        r"(?:更正为|改为|修正为|应为|实际为)(桥梁|路基|涵洞|隧道|桥涵|桥面)")
_SIZE = re.compile(r"(?:这|其余|剩余|上述|共)([一二两三四五六七八九十]|\d{1,4})个?(?:路)?段")
_STATUS = (
    ("未纳入检测计划", r"未纳入(?:常规)?检测计划", "核年度计划和实际检测台账，计划外仍可能有专项检测"),
    ("未测", r"未检测|未测|没有检测", "核缺测原因和补测窗口，保留断点"),
    ("未归档", r"未归档|尚未入档", "向检测单位索取原始记录，归档状态不能代判是否实测"),
    ("计划补测", r"(?:计划|预计|拟于|安排|将于).{0,16}补测|年(?:才能|将|拟)补测", "核补测日期与报告，补测不能回填历史年度"),
    ("可调档待取证", r"可调档|可以调档|已具备.{0,20}(?:数据|记录)|已有连续(?:数据|记录)", "调档后按年度、桩号和分项核连续性，再做跨年筛查"),
)
_LOCATION = "补齐唯一原表行号或路线、管理段、方向、车道和起终桩号"
_VERIFY = "核对原始检测表、车道、路面、设备标定和评分版本"


def _site(row):
    return tuple(_text(row.get(k)) for k in ("项目ID", "project_id", *_SITE[:-2])) + tuple(
        _number(row.get(k)) for k in _SITE[-2:])


def _scope(text, rows):
    """Intersect explicit references. A reference to an absent row never means all rows."""
    if re.search("上下行|双向|反方向|另一方向|对向", text):
        return []
    selected = rows
    refs = _refs(text, "") - {""}
    if refs:
        selected = [r for r in rows if _text(r.get("行号")) in refs]
        if len(selected) != len(refs) or {_text(r.get("行号")) for r in selected} != refs:
            return []
    for field, values in (("路线", _ROUTES.findall(text)), ("方向", re.findall("上行|下行|全幅", text)),
                          ("车道", re.findall(r"(?:车道([A-Z0-9])|([A-Z0-9])车道)", text))):
        if values:
            names = {"".join(x) for x in values}
            if len(names) > 1:
                return []
            selected = [r for r in selected if _text(r.get(field)).upper() in names]
    if re.search(r"K\d", text):
        pairs = _PAIR.findall(text)
        if len(pairs) != 1 or any("+" not in s for s in pairs[0]):
            return []
        span = tuple(_station(s, None) for s in pairs[0])
        selected = [r for r in selected if _site(r)[-2:] == span]
    return selected


def _source(row):
    return {**{k: row[k] for k in (*_SITE, "行号", "文件物理行号") if k in row},
            "原表行号": row.get("原表行号") or row.get("行号"), "原表年份": _year(row)}


def _entry(kind, year, metric, value, row=None):
    return dict(核查项=kind, 陈述年份=year, 指标=metric, 来源="用户口述待核", 陈述值=value,
                **(_source(row) if row is not None else dict(指代范围="未唯一定位")))


def _periods(question, history, year, field, value):
    """Two disjoint windows, one observation per year. Only the final year is provisional."""
    windows = {(int(a), int(b)) for a, b in _PERIOD.findall(question) if b}
    pairs = [(x, y) for x, y in combinations(sorted(windows), 2) if x[1] < y[0] and y[1] == year]
    if len(pairs) != 1:
        return {}
    (a, b), (c, d) = pairs[0]
    if not a <= b < c <= d == year or d-a > 100 or year in history:
        return {}
    scores = {y: _score(r, field) for y, r in history.items()}
    if any(scores.get(y) is None for y in (*range(a, b+1), *range(c, d))):
        return {"时段核查": "指定窗口原表缺年或缺分，不算完整期均值"}
    before = sum(Decimal(str(scores[y])) for y in range(a, b+1))/(b-a+1)
    after = (sum(Decimal(str(scores[y])) for y in range(c, d)) + value)/(d-c+1)
    return dict(时段核查=f"{a}–{b}年与{c}–{d}年逐年等权，后期含待核口述",
                时段原表行号="、".join(str(history[y].get("行号", "待核")) for y in (*range(a, b+1), *range(c, d))),
                前期原表均值分=round(before, 6), 后期条件均值分=round(after, 6),
                条件均值差分=round(after-before, 6))


def _scores(question, text, rows):
    matches = list(_SCORE.finditer(text))
    if not matches or not re.search("补充|口述|检测数据|检测记录|实测值", text):
        return []
    header = text[:matches[0].start()]
    periods = list(dict.fromkeys(_PERIOD.findall(text)))
    if not periods or re.search("假设|推演|预测|目标|阈值|预计|计划", header):
        return []
    year = int(periods[0][0]) if len(periods) == 1 and not periods[0][1] else None
    selected = _scope(text, rows)
    sites = {_site(r) for r in selected}
    source = None
    history = {}
    if year and len(sites) == 1:
        site = next(iter(sites))
        prior = [r for r in rows if _site(r) == site and (_year(r) or 0) <= year]
        history = {_year(r): r for r in prior}
        if (prior and None not in history and len(prior) == len(history) and
                _text(prior[0].get("方向")) and _text(prior[0].get("路线")) and
                None not in site[-2:] and site[-2] < site[-1]):
            source = history[max(history)]
    out = []
    counts = Counter(m[1] for m in matches)
    for m in matches:
        field, raw, unit = m.groups()
        value = Decimal(raw)
        item = _entry("补充分项", year, field, value, source)
        item.update(陈述单位=unit or "分", 条件差额分=None, 影响="未唯一定位或同年记录冲突，暂不算差",
                    待补项=_LOCATION+"及检测年份")
        out.append(item)
        if source is None:
            item["候选行数"] = len(selected)
            continue
        old = _score(source, field)
        item.update(原表值=source.get(field), 待补项=_VERIFY,
                    时点="同年对照" if year in history else "晚于原表基期，原表未见该年")
        if year > date.today().year:
            item.update(时点="未来年份", 影响="不作为已完成检测，核对年份与数据性质")
            continue
        surfaces = set(re.findall("沥青|水泥", header))
        if (counts[field] != 1 or old is None or not 0 <= value <= 100 or unit not in (None, "分", "点")
                or len({_basis(r, field) for r in history.values()}) != 1
                or surfaces and surfaces != set(re.findall("沥青|水泥", _text(source.get("路面"))))
                or re.search("口径不同|更换设备|评分版本变化|口径变更", text)):
            item.update(影响="分项重复、缺值、越界或口径待核，未算差")
            continue
        diff = value - Decimal(str(old))
        if year in history:
            impact = "同年口述与原表冲突，核版本" if diff else "同年数值相符，来源仍待核"
        else:
            impact = "同址同口径条件下" + ("上升" if diff > 0 else "下降" if diff < 0 else "持平")
        item.update(条件差额分=diff, 影响=impact, **_periods(question, history, year, field, value))
    return out


def _targets(text, selected):
    """Bind a group only when its size, corridor and references agree."""
    sizes = {_count(n) for n in _SIZE.findall(text)}
    sites = {_site(r) for r in selected}
    if (not selected or len({s[:-2] for s in sites}) != 1 or sizes and sizes != {len(sites)}
            or not _text(selected[0].get("方向")) or not _text(selected[0].get("路线"))
            or len(sites) > 1 and not (sizes or "其余" in text or "全部" in text or "摘" in text)):
        return []
    return selected


def _structures(text, rows):
    change = _STRUCTURE.search(text)
    if not change:
        return []
    selected = _targets(text, _scope(text, rows))
    years = _PERIOD.findall(text)
    if len(years) == 1 and not years[0][1]:
        selected = [r for r in selected if _year(r) == int(years[0][0])]
    if len({_year(r) for r in selected}) > 1 or len({_site(r) for r in selected}) != len(selected):
        selected = []
    out = []
    for row in selected or [None]:
        item = _entry("构造物更正", _year(row) if row else None, "构造物", change[1], row)
        item.update(原表值=row.get("构造物") if row else None, 待补项="核构造物台账、编号、起终桩号及跨段边界",
                    影响="候选范围，不能逐段改类" if len(selected) != 1 else "核实后重查分组和工法适用性")
        if row:
            item.update({f"原表{k}": row[k] for k in SCORES if k in row})
        else:
            item["待补项"] += "，" + _LOCATION+"及年份"
        out.append(item)
    return out


def _inventory(text, rows):
    if not _PERIOD.search(text) or not any(re.search(pattern, text) for _, pattern, _ in _STATUS):
        return []
    out = []
    selected = rows
    period = []
    for clause in re.split("[，,；;。]", text):
        if not clause:
            continue
        if "其余" in clause or "剩余" in clause:
            excluded = {_site(r) for r in selected}
            corridors = {s[:-2] for s in excluded}
            selected = [r for r in rows if _site(r)[:-2] in corridors and _site(r) not in excluded] if len(corridors) == 1 else []
            selected = _targets(clause, _scope(clause, selected))
        elif re.search(r"摘\d|K\d", clause):
            selected = _scope(clause, rows)
        elif _ROUTES.search(clause) or re.search(r"上行|下行|全幅|车道|双向|反方向|另一方向|对向", clause):
            selected = _scope(clause, selected)
        if years := _PERIOD.findall(clause):
            period = []
            if len(years) == 1:
                start, end = years[0]
                if 0 <= int(end or start)-int(start) <= 100:
                    period = range(int(start), int(end or start)+1)
        status = next(((label, action) for label, pattern, action in _STATUS if re.search(pattern, clause)), None)
        if not status or any(q in clause for q in ("是否", "能否", "？", "?")):
            continue
        label, action = status
        candidates = defaultdict(list)
        for row in _targets(clause, selected):
            candidates[_site(row)].append(row)
        for year in period or [None]:
            for records in candidates.values() or [[]]:
                usable = [r for r in records if year and _year(r) and _year(r) <= year]
                latest = max(map(_year, usable), default=None)
                refs = [r for r in usable if _year(r) == latest]
                source = refs[0] if len(refs) == 1 else None
                metrics = [k for k in SCORES if k in clause]
                item = _entry("检测资料状态", year, "、".join(metrics) or "检测记录", label, source)
                item.update(影响="原表已有同年记录，需对照批次" if source and latest == year else "未新增原表观测",
                            待补项=action if source else _LOCATION+"及年度，"+action)
                if year and year > date.today().year:
                    item.update(时点="未来年份", 影响="待届时核实，无本轮实测依据")
                out.append(item)
    return out


def _conflicts(out):
    """Keep competing versions visible without deriving a difference from either."""
    groups = defaultdict(list)
    for item in out:
        if "指代范围" not in item and item["核查项"] != "检测资料状态":
            groups[item["陈述年份"], item["指标"], _site(item)].append(item)
    for group in groups.values():
        if len({(r["陈述值"], r.get("陈述单位")) for r in group}) > 1:
            for item in group:
                item.update(影响="补充陈述相互冲突，核对有效版本")
                if item["核查项"] == "补充分项":
                    item["条件差额分"] = None
                    for k in ("时段核查", "时段原表行号", "前期原表均值分", "后期条件均值分", "条件均值差分"):
                        item.pop(k, None)


def analyze_claims(question, rows, *, followups=(), instructions=""):
    """No attachment instructions, imputations, source changes or cross-direction fallback."""
    out, notes, warnings = [], [], []
    for turn in _register_turns(followups):
        for sentence in re.split(r"[。\n]", re.sub(r"[ \t]+", "", turn.upper())):
            out.extend(_scores(question, sentence, rows))
            out.extend(_structures(sentence, rows))
            out.extend(_inventory(sentence, rows))
    if out:
        _conflicts(out)
        warnings.append("补充陈述均为用户口述待核，原表和实测统计保留不变。")
    kinds = {item["核查项"] for item in out}
    if "补充分项" in kinds:
        diffs = [f"{r['指标']}{_fmt(r['条件差额分'])}分" for r in out if r.get("条件差额分") is not None]
        if diffs:
            notes.append("若同址、同车道且评分口径一致，口述减原表同年或最近前期为"+"、".join(diffs)+"。")
        warnings.append("口径一致性待原始分项和评分版本复核，缺项或冲突见对照表。")
    if "构造物更正" in kinds:
        notes.append("更正会影响构造物分组和工法核查，原表评分不变。须核构造物界桩，不能由局部构造物推定整段类别或改判等级。")
    if "检测资料状态" in kinds:
        totals = Counter(r["陈述值"] for r in out if r["核查项"] == "检测资料状态")
        notes.append("检测资料按段年登记"+"、".join(f"{k}{n}项" for k, n in totals.items())+"。调档前不算衰减，计划补测不回填历史。")
    return _result(out, notes, warnings)
