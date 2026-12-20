"""Compare verified receipts on their own scales. No weights or composite utility."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import math
import re

SHEET = "工作单与情景试算"
TITLE = "可行方案分项差距"
_SPECS = {
    "候选比选": ("组合","核验","资源可行",(("效果",max,"效果单位"),("资源",min,"资源单位"),("负担",min,"负担单位"))),
    "年内交接": ("安排","核验","窗口内可行",(("余裕天数",max,"天"),("覆盖行数",max,"行"),("班组日",min,"班组日"))),
    "分期投资": ("方案","整套核验","逐年可行",(("累计支出",min,"金额单位"),("最低年度余额",max,"金额单位"),
                       ("覆盖行数",max,"行"),("占用天数",min,"天"))),
}
_CODE = re.compile(r"[甲乙丙丁戊己庚辛壬癸A-Z](?:\+[甲乙丙丁戊己庚辛壬癸A-Z])*")


def _number(v):
    return type(v) in (int,float) and math.isfinite(v)


def _annual(rows):
    groups = defaultdict(dict)
    for row in rows:
        name,year = row.get("方案"),row.get("年度")
        if type(year) is not int or year in groups[name] or not _number(row.get("余额")):
            return []
        groups[name][year]=row
    if len({frozenset(g) for g in groups.values()})!=1:
        return []
    result=[]
    for group in groups.values():
        if any(len({r.get(k) for r in group.values()})!=1 for k in ("整套核验","金额单位","覆盖行数","占用天数")):
            return []
        final=group[max(group)]
        lowest=min(r["余额"] for r in group.values())
        if (lowest>=0)!=(final.get("整套核验")=="逐年可行"):
            return []
        result.append(dict(final,最低年度余额=lowest))
    return result


@dataclass(frozen=True)
class Plan:
    axes: tuple[str,...]
    rows: tuple[dict,...]
    summaries: dict[str,str]
    condition: str

    def render(self, axis, ref):
        """The view may change. Feasibility, values and comparison sets never do."""
        if axis not in self.axes:
            axis=self.axes[0]
        ordered=[axis,*[k for k in self.axes if k!=axis]]
        return dict(complete=True,rows=[dict(r,依据=ref) for r in self.rows],warnings=[],
                    summary="".join(self.summaries[k] for k in ordered)+self.condition,
                    evidence=dict(row_count=len(self.rows),comparisons=len(self.axes)))


def prepare(requests,rows,info):
    kind=info.get("type")
    if kind=="候选比选":
        rows=[r for r in rows if r.get("类型")!="检测长度明细"]
    if kind not in _SPECS or not rows or len(rows)>4096 or any(info.get(k) for k in (
            "source_conflict","scope_conflict","selection_conflict","incomplete_comparison","mixed_effect_units","unmatched_count","available_unconfirmed")):
        return None
    if not info.get("comparison_members") and not any(k in "\n".join(requests) for k in ("比","取舍","优先","选择","建议","调整","重排","推荐")):
        return None
    if kind=="分期投资":
        rows=_annual(rows)
    label,state,passed,spec=_SPECS[kind]
    if len(rows)<2 or len({r.get(label) for r in rows})!=len(rows) or any(
            not _CODE.fullmatch(str(r.get(label,""))) or not r.get(state) for r in rows):
        return None
    eligible=[r for r in rows if r[state]==passed]
    if not eligible:
        return None
    out=[{"方案":r[label],"核验":r[state],
          **{k:r[k] for k in ("用户点选","指定基准","比较重点") if k in r}} for r in rows]
    notes={}
    for key,goal,unit in spec:
        if not all(_number(r.get(key)) or (
                key=="资源" and r.get(key) is None and r.get("增费待核") and r[state]!=passed) for r in rows):
            return None
        units={r.get(unit) if unit.endswith("单位") else unit for r in rows}
        if len(units)!=1 or not (u:=units.pop()) or u in ("混合待核","不可比"):
            return None
        best=goal(r[key] for r in eligible)
        names=[r[label] for r in eligible if r[key]==best]
        winners="、".join(names[:6])+("等" if len(names)>6 else "")
        notes[key]=f"按{key}，可行项中{winners}{'最高' if goal is max else '最低'}（{best}{u}）。"
        for raw,view in zip(rows,out,strict=True):
            view[key]=raw[key]
            view[key+"单位"]=u
            view[key+"距最优"]=(float(abs(Decimal(str(raw[key]))-Decimal(str(best))))
                              if raw[state]==passed else None)
    condition="按各维度分别比较，差距为与该项最优值的绝对差，不跨单位加总。"
    if selected:=info.get("selected") or info.get("baseline") or info.get("focus"):
        if not any(r[label]==selected for r in rows):
            return None
        condition+=f"保留指定的{selected}作为对照，不替换用户选择。"
    if kind=="分期投资":
        condition+="覆盖行数、支出与占用不代表工程收益。比较累计收益还需同段无干预轨迹、介入年份和逐年效果。"
    return Plan(tuple(notes),tuple(out),notes,condition)
