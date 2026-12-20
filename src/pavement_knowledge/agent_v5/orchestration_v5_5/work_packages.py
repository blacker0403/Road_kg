"""Conditional occupancy arithmetic for user-named jobs. No implicit site clearance."""
from __future__ import annotations

from graphlib import TopologicalSorter
from itertools import combinations
import re

from .worksheet import _fmt, _num


# Job labels and the evidence a reviewer must check before sharing a work window.
_JOBS = {
    "路面检测": (r"路面(?:补测|复测|检测|调查)", "测线及检测车辆轨迹、停靠点与隔离范围", "核点位记录、设备退场和测区清空"),
    "铺筑": (r"铺筑|加铺|摊铺", "施工带、运料车通道及机械回转区", "核成品保护、养生与移交条件"),
    "交安设施": (r"交安设施|安全设施|护栏|交安", "基础开挖、吊装半径及临时防护范围", "核防护连续性、锚固和移交记录"),
    "绿化": (r"绿化|修剪作业", "修剪边界、落枝区和清运车辆停靠点", "核残枝清运、视距和路肩恢复"),
    "排水": (r"排水", "沟槽、临时排水和开挖运输区", "核沟槽恢复、排水通畅及移交记录"),
    "标线": (r"标线", "施划车辆轨迹和未干燥区域", "核表面状态、干燥与复验"),
    "照明": (r"照明施工|照明维修|照明安装", "设备停靠、登高及回转范围", "核设备退场和电气复验"),
}
_TRADE = re.compile("|".join(job[0] for job in _JOBS.values()))
_TIME = re.compile(r"(?:施工|改造|调整|修剪|更换|工程|作业)?(?:需)?占道(?:时间|时长)?(.*)")
_HOURS = re.compile(r"(?:约|为|是|改为|调整为|更正为|[:：])?(\d{1,8}(?:\.\d{1,6})?)小时")


def _job(token):
    return next((name for name,(pattern,*_) in _JOBS.items() if re.fullmatch(pattern,token)),token)


def packages(text):
    if not re.search("工序|断道|交叉作业|共用窗口|并行|错开|协同施工",text):
        return {}
    times = {}
    for turn in text.splitlines():
        values = {}
        for clause in re.split(r"[，,；;。]",turn):
            for match in _TRADE.finditer(clause):
                name = _job(match[0])
                times.setdefault(name,None)
                if duration:=_TIME.fullmatch(clause[match.end():]):
                    hours = _HOURS.fullmatch(duration[1])
                    values.setdefault(name,set()).add(_num(hours[1]) if hours else None)
        for name, choices in values.items():
            times[name] = next(iter(choices)) if len(choices)==1 else None
    return times if len(times)>1 else {}


def compare(times, edges, out, notes):
    """Enumerate pairs against transitive prerequisites, even via an unpriced job."""
    graph = TopologicalSorter()
    for a,b in edges:
        graph.add(_job(b),_job(a))
    ancestors = {}
    for job in graph.static_order():
        prior = {_job(a) for a,b in edges if _job(b)==job}
        ancestors[job] = prior.union(*(ancestors[p] for p in prior))
    for name, hours in times.items():
        _, scope, handoff = _JOBS[name]
        out.append(dict(核查项="工序占道",专业作业=name,占道要求=scope,移交核对=handoff,
                        占道小时=hours,来源="委托时长假设" if hours is not None else "占道时长待核"))
    independent = []
    for a,b in combinations(times,2):
        t,u = times[a],times[b]
        known = t is not None and u is not None
        first = a if a in ancestors.get(b,()) else b if b in ancestors.get(a,()) else None
        if first:
            condition = f"受前置关系约束，先完成{first}及其移交，不排并行"
        else:
            independent.append(a+"与"+b)
            condition = "仅当占道边界和防护区不交叠、班组设备独立、运输与应急通道不冲突时另核"
        out.append(dict(核查项="工序组合",工序一=a,工序二=b,同作业面="作业范围或共用防护互相挤占时错开",
                        分区并行条件=condition,串行净小时=t+u if known else None,
                        分区并行净小时=max(t,u) if known and not first else None,
                        来源="两工序占道假设，未计其他工序、布撤与交接"))
    notes.append("、".join(times)+"分项列占道及移交要求。先核有前置关系的工序，同一冲突面错开。")
    if independent:
        notes.append("可另核分区并行的组合为"+"、".join(independent)+"，须有独立作业面、班组和通道。")
    if None not in times.values():
        notes.append(f"各项全串行净占道合计{_fmt(sum(times.values()))}小时。")
    notes.append("并行净时取两者较长值，另计布撤、转序和恢复时间。劳力工时不能直接换算占道工期。")
