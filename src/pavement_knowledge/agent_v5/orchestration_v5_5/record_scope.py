"""Bind explicit lists of extract labels to a project slice, never to row positions."""
from __future__ import annotations

from collections import Counter
import re

SOURCE_LABEL = re.compile(r"S[0-9]{3,}-R[0-9]+-Y(?:[0-9]{4}|NA)(?:-[0-9]+)?", re.I)
_ID = rf"(?:摘[0-9]+|{SOURCE_LABEL.pattern})"
_SET = re.compile(rf"{_ID}(?:(?:以及|和|、|与|及|至|到|[-—~]){_ID})*", re.I)
_COMMAND = re.compile(
    r"(?:^|(?<=[，,。；;：:\n]))(?:本次|本轮)?(?:请)?"
    r"(?:(?P<clear>取消行号限制|行号不限)|"
    r"(?:(?P<add>再加入|追加|补查|再补查)|(?P<set>(?:只|仅)(?:看|取|查|列出|统计|核对|核查|保留)|"
    r"(?:行号|范围)(?:限定为|改为|限于)|改查))(?=摘|S[0-9]{3,}-R))", re.I)
_TARGET = re.compile(r"(?:逐段|逐条|逐行)?(?:核对|核查|检查|统计|复核|列出)(?:这|上述|以上)"
                     r"([一二两三四五六七八九十]|\d{1,3})(?:个)?(?:段|条|行|单元)(?:记录|数据)?"
                     r"(?=$|的|是否|有无|所|[，,。；;])")
_LIMIT = 512


def _expand(expr):
    items = re.split(r"以及|和|、|与|及", expr)
    result = []
    for item in items:
        if SOURCE_LABEL.fullmatch(item):
            result.append(item.upper())
            continue
        bounds = item.split("摘")[1:]
        if any(len(n)>9 for n in bounds):
            return ()
        if len(bounds)==1:
            result.append(item)
        else:
            limits = re.findall(r"\d+", item)
            if len(limits)!=2 or any(s.startswith("0") for s in limits):
                return ()
            a,b = map(int,limits)
            if not 0 <= b-a < _LIMIT:
                return ()
            result.extend(f"摘{k}" for k in range(a,b+1))
        if len(result)>_LIMIT:
            return ()
    return tuple(dict.fromkeys(result))


def _referent(text):
    """A counted subject can refer to one unique earlier list in the same message."""
    groups = list(_SET.finditer(text))
    targets = list(_TARGET.finditer(text))
    if len(groups)!=1 or len(targets)!=1 or groups[0].end()>targets[0].start():
        return None
    group, target = groups[0], targets[0]
    if target.start()-group.end()>96 or any(k in text for k in ("假设","比如","举例","其余","其他路段","全表")):
        return None
    count = target[1].replace("两","二")
    n = int(count) if count.isdigit() else "一二三四五六七八九十".index(count)+1
    ids = _expand(group[0])
    return ids if n>=2 and len(ids)==n else None


def requested(turns):
    """None denotes no restriction. An empty tuple means a malformed explicit request."""
    selected = None
    for turn in turns:
        text = re.sub(r"\s+","",turn)
        commands = list(_COMMAND.finditer(text))
        if not commands:
            if selected is None:
                selected = _referent(text)
            continue
        for op in commands:
            if op["clear"]:
                selected = None
                continue
            m = _SET.match(text,op.end())
            if not m or text[m.end():].startswith(("到","至","或","及","与","和","、","-","—","~","摘")):
                selected = ()
                continue
            ids = _expand(m[0])
            if op["add"]:
                if selected is None:
                    continue
                ids = tuple(dict.fromkeys((*selected,*ids))) if selected and ids else ()
            selected = ids if len(ids)<=_LIMIT else ()
    return selected


def resolve(rows, ids):
    """Resolve uniqueness after applying authorized place, time and interval constraints."""
    counts = Counter(str(r.get("行号","")) for r in rows)
    unique = {v for v in ids if counts[v]==1}
    missing = [("行号",v if not counts[v] else v+"（重号，待核）") for v in ids if v not in unique]
    return [r for r in rows if str(r.get("行号","")) in unique], missing
