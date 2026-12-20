"""Constrain event assessments to the physical intersection before any review or model call."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re

from .scope import _INTERVAL, _station, _ROUTE, _DIRECTION
from .tabular import _number

TITLE = "事件范围与原表交集"
_GROUP = ("路线","管理段","地区","年份","方向","车道")
_BEFORE = re.compile(r"(?:事故|事件|中断|受损|受灾|封闭|水毁|塌方)(?:发生|影响)?(?:位置|区间|范围|路段|桩号|段)?(?:改为|更正为|调整为|为|是|在|位于|[:：])?$")
_AFTER = re.compile(r"(?:这|该)?(?:区间|路段|段路|段)?(?:发生了?|出现了?|出了?|突发|遭遇)?(?:交通事故|事故|中断|水毁|塌方)")
_PLACE = re.compile(r"(?:[GS]\d{1,6}|上行|下行|双向|全幅|左幅|右幅|[A-Z]车道|桩号|路段|公路|高速|的|\s)+$")
_POINT = re.compile(r"K\d+(?:\+\d+)?|\d+(?:\.\d+)?(?:千米|公里|米)")


@dataclass(frozen=True)
class Target:
    start: float
    end: float
    route: str
    directions: tuple[str, ...]


def _directions(q):
    if "双向" in q or "上下行" in q:
        return ("上行","下行")
    return tuple(dict.fromkeys(_DIRECTION.findall(q)))


def _target(requests):
    current = None
    for turn in requests:
        spans=set()
        q=turn.upper().strip()
        incomplete=False
        previous=None
        for match in _INTERVAL.finditer(q):
            a,u,b,v=match.groups()
            if not ("K" in a or "+" in a or u or v):
                continue
            before=re.split(r"[。；;，,]",q[:match.start()])[-1].replace(" ","")
            named=_BEFORE.search(_PLACE.sub("",before)) or _AFTER.match(q[match.end():].lstrip())
            if previous is not None and re.fullmatch(r"\s*(?:、|和|及|与|或|以及|还有)\s*",q[previous:match.start()]):
                incomplete=True
            if not named:
                continue
            previous=match.end()
            routes=_ROUTE.findall(before)
            directions=_directions(before)
            if len(set(routes))>1:
                incomplete=True
            try:
                spans.add(Target(_station(a,u or v),_station(b,v or u),
                                 routes[-1] if routes else current.route if current else "",
                                 directions or (current.directions if current else ())))
            except ValueError:
                incomplete=True
        if not spans:
            for point in _POINT.finditer(q):
                prefix=re.split(r"[。；;，,]",q[:point.start()])[-1].replace(" ","")
                if _BEFORE.search(_PLACE.sub("",prefix)) or _AFTER.match(q[point.end():]):
                    incomplete=True
                    break
        if incomplete:
            current=()
        elif spans:
            current=next(iter(spans)) if len(spans)==1 else ()
        if current and ("双向" in q or "上下行" in q or re.search(r"(?:事故|事件|中断)?方向(?:调整为|改为|更正为)",q)):
            current=Target(current.start,current.end,current.route,_directions(q))
    return current


def _union(spans):
    length=0
    right=None
    for lo,hi in sorted(spans):
        length+=max(0,hi-(lo if right is None else max(lo,right)))
        right=hi if right is None else max(hi,right)
    return round(length,6)


def intersect(requests,rows):
    """An extract may be available without being evidence for the incident."""
    target=_target(requests)
    if target is None:
        return None
    note="年度检测只说明历史状态。须核现场损毁、通行净宽、交通防护、应急通道和授权记录，不能据此放行。"
    if any("双向" in q or "左幅" in q and "右幅" in q for q in requests):
        note="双向分别核查，左、右幅与上、下行的对应关系须用路线资料确认。"+note
    if not target or target.start>=target.end:
        return [],None,dict(rows=[dict(核查事项="事件边界",状态="待核")],complete=False,warnings=[],
                            summary="事件起终点不唯一或顺序待核，暂停关联检测表。"+note,
                            evidence=dict(needs_review=True,matched=0))
    start,end,route=target.start,target.end,target.route
    records=[]
    spans=defaultdict(list)
    for row in rows:
        if route and str(row.get("路线","")).upper()!=route:
            continue
        if target.directions and row.get("方向") not in target.directions:
            continue
        a,b=(_number(row.get(k)) for k in ("起点m","终点m"))
        if a is None or b is None or a>=b:
            continue
        lo,hi=max(start,a),min(end,b)
        if lo<hi:
            spans[tuple(row.get(k) for k in _GROUP)].append((lo,hi))
            records.append(row)
    output=[]
    for key,intervals in spans.items():
        covered=_union(intervals)
        output.append(dict(zip(_GROUP,key),目标起点m=start,目标终点m=end,目标长度m=end-start,
                           原表覆盖m=covered,缺口m=round(end-start-covered,6),相交记录数=len(intervals),
                           核查事项="原表桩号交集",依据="同组相交长度取并集，指标保留原粒度"))
    if output:
        desc=f"原表相交{len(records)}条，分{len(output)}组逐年、分方向车道去重。"
        if len(output)==1:
            desc+=f"本组覆盖{output[0]['原表覆盖m']:g}米，缺口{output[0]['缺口m']:g}米。"
    else:
        desc="当前资料与目标无相交记录，不能将其他桩号的检测值用于本事件。"
        output.append(dict(核查事项="原表桩号交集",目标起点m=start,目标终点m=end,目标长度m=end-start,
                           原表覆盖m=0,缺口m=end-start,相交记录数=0,依据="所选资料未覆盖目标"))
    missing=[d for d in target.directions if not any(r.get("方向")==d for r in records)]
    if missing:
        desc+="、".join(missing)+"未见对应检测记录。"
    label=route+"、".join(target.directions)
    return records,(start,end),dict(rows=output,complete=False,warnings=[],
            summary=f"事件范围按{label}[{start:g}, {end:g})米核查，共{end-start:g}米。"+desc+note,
            evidence=dict(matched=len(records),needs_review=True,row_count=len(output)))
