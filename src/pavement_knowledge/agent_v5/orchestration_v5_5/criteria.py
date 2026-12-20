"""Bind a supplied numerical criterion to an observation, never to an authorization.

Apart from a labelled below-threshold sensitivity, a comparison requires both
its operand and its operator. Ordinal grades cannot supply a numerical limit.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import operator
import re

from .diagnosis import _basis, _score, _year
from .scenario_checks import _result
from .tabular import SCORES, _metrics, _number, _text
from .worksheet import _replay

TITLE="逐段判据与分向需求"
_PHYSICAL=("构造深度","摩擦系数")
EXTRA_FIELDS=frozenset((*_PHYSICAL,*(m+"单位" for m in (*_PHYSICAL,*SCORES))))
_LOC=("行号","原表行号","文件物理行号","年份","路线","管理段","地区","方向","车道","起点m","终点m","长度m","技术等级")
_OP={"低于":operator.lt,"不高于":operator.le,"不低于":operator.ge,"高于":operator.gt,
     "<":operator.lt,"≤":operator.le,"≥":operator.ge,">":operator.gt,"<=":operator.le,">=":operator.ge}
_VALUE=r"(\d{1,3}(?:\.\d{1,8})?)(?![\d.%％])"
_BOUND=re.compile(r"("+"|".join(SCORES)+r")(?:值|得分)?("+"|".join(_OP)+r")"+_VALUE)
_LIMIT=re.compile(r"阈值(?:口径)?(?:统一为|采用|按|取|为|改为|调整为|下调至|上调至|定为|=)"+_VALUE)
_MEASURE=re.compile(r"("+"|".join(SCORES)+r")(?:值)?(?:为|=|是)"+_VALUE)
_GRADE=re.compile(r"([一二三四]级公路|高速公路)")
_DIRECTIONS={"上行","下行"}


@dataclass(frozen=True)
class Bound:
    metric: str
    comparison: str
    limit: Decimal

    def check(self, score):
        if score is None:
            return None
        if not self.comparison:
            return None if score==self.limit else score<self.limit
        return _OP[self.comparison](score,self.limit)


def _conditions(turns):
    chosen={}
    pending=False
    metrics=set()
    for turn in turns:
        explicit=[]
        for clause in re.split("[，,。；;]",turn):
            if any(k in clause for k in ("假设","按","要求","阈值","条件","触发","判据","筛","标准","规定","以")):
                explicit.extend(_BOUND.findall(clause))
        limits=set(_LIMIT.findall(turn))
        named={m for m in _metrics(turn) if m in SCORES}
        if not metrics:
            metrics=named
        if explicit:
            values={Bound(m,op,Decimal(v)) for m,op,v in explicit}
            combined={m for m in named if m not in {b.metric for b in values}}
            pending=(len(values)!=len({b.metric for b in values}) or bool(limits)
                     or any(m+op in turn for m in combined for op in _OP))
            chosen={b.metric:b for b in values} if not pending else {}
            metrics={b.metric for b in values}
            continue
        if not limits:
            if "阈值" in turn and any(k in turn for k in ("改为","调整为","取消","停用","下调","上调")):
                chosen={}
                pending=True
            continue
        # A decision limit can be separate from its measurement. Bind by an
        # explicit field, or a single quantified score, never by list order.
        quantified={m for m,_ in _MEASURE.findall(turn)}
        adjacent={m for m in SCORES if m+"阈值" in turn}
        scope=adjacent or quantified or named or metrics
        metrics=scope
        pending=len(scope)!=1 or len(limits)!=1
        if pending:
            chosen={}
            continue
        field,=scope
        old=chosen.get(field)
        chosen={field:Bound(field,old.comparison if old else "",Decimal(limits.pop()))}
    return {} if pending or any(b.limit>100 for b in chosen.values()) else chosen


def _directions(rows,items,metric):
    groups=defaultdict(list)
    for r,item in zip(rows,items,strict=True):
        a,b=(_number(r.get(k)) for k in ("起点m","终点m"))
        if (a is None or b is None or not 0<=a<b or _year(r) is None
                or not _text(r.get("路线")) or _text(r.get("方向")) not in _DIRECTIONS):
            item["双向需求"]="方向或位置待核"
            continue
        key=tuple(_text(r.get(k))for k in ("项目ID","project_id","路线","管理段","地区","车道"))
        groups[key,_year(r),a,b].append((r,item))
    for group in groups.values():
        by={_text(r["方向"]):(r,d) for r,d in group}
        if len(by)!=len(group):
            status="同向记录不唯一"
        elif len(by)==1:
            status="缺"+next(iter(_DIRECTIONS-set(by)))+"，不能比较"
        elif len({_basis(r,metric) for r,_ in group})!=1:
            status="口径待核"
        elif any(d["条件命中"] is None for _,d in group):
            status="有缺测或边界待核"
        else:
            hit=[k for k,(_,d) in by.items() if d["条件命中"]]
            status="仅"+hit[0]+"命中" if len(hit)==1 else ("两向均命中" if hit else "两向均未命中")
        for _,item in group:
            item["双向需求"]=status


def analyze_criteria(original,rows,*,followups=(),instructions=""):
    text=_replay(original,followups).upper().replace(" ","")
    turns=text.splitlines()
    acceptance="验收" in text and any(k in text for k in ("达标","合格","等级","验收标准","验收限值","验收指标","逐段判断"))
    demand=any(k in text for k in ("中修需求","分向需求","双向需求","养护需求","措施需求","触发中修","决策阈值","养护阈值"))
    if (not rows or not (acceptance or demand) or "撤销对象待核" in text
            or any(k in turns[-1] for k in ("只列出","仅摘录","取消阈值","不用阈值","不再筛选"))):
        return _result([],[],[])
    bounds=_conditions(turns)
    if demand and not acceptance and len(bounds)!=1:
        if "阈值" in text and ("方向" in text or "双向" in text or "分向" in text):
            return _result([],[],["分向需求的指标、阈值或适用边界待核，保留原表，不指定命中段。"])
        return _result([],[],[])
    if acceptance:
        physical=[k for k in _PHYSICAL if k in text]
        listed=[m for m in _metrics(text) if m in SCORES]
        fields=physical or listed
    else:
        fields=list(bounds)
    if not fields or len(rows)*len(fields)>50000:
        return _result([],[],["单项未明确或清单过长，请按检测项目和路段分开复核。"] if fields else [])
    levels=set(_GRADE.findall(text))
    level=next(iter(levels)) if len(levels)==1 and acceptance else ""
    output=[]
    notes=[]
    warnings=[]
    per_field=defaultdict(list)
    for row in rows:
        grade=_text(row.get("技术等级"))
        scope=("技术等级不符，核适用范围" if level and grade and level!=grade else
               "技术等级待核" if level and not grade else "同名等级，仍核适用范围" if level else "按所给记录")
        for m in fields:
            bound=bounds.get(m)
            unit=_text(row.get(m+"单位")) or ("分" if m in SCORES else "")
            value=_score(row,m) if m in SCORES else _number(row.get(m))
            score=Decimal(str(value)) if value is not None else None
            flag=bound.check(score) if bound else None
            note=("缺单项实测" if score is None else "缺可用限值或单位" if not bound else
                  "等值端点待核" if flag is None else "满足试算条件" if flag else "未满足试算条件")
            item={k:row[k] for k in _LOC if k in row}
            item.update(核查项="单项验收复核" if acceptance else "分段需求初筛",判据指标=m,原测值=value,
                        原表等级=row.get("原表"+m+"等级"),单位=unit or None,范围核查=scope,
                        判据来源="用户给定条件试算" if bound else "待核验收文件",
                        判据界值=bound.limit if bound else None,
                        比较方式=(bound.comparison or "低于界值试算，等值待核") if bound else None,
                        原分减界值=score-bound.limit if bound and score is not None else None,
                        条件命中=flag,单项判定=note)
            output.append(item)
            per_field[m].append(item)
    directional=any(k in text for k in ("双向","方向","分向","上下行","对向"))
    for m,items in per_field.items():
        n=sum(x["原测值"] is not None for x in items)
        hits=sum(x["条件命中"] is True for x in items)
        unknown=sum(x["条件命中"] is None for x in items)
        if b:=bounds.get(m):
            op=b.comparison or "低于"
            notes.append(f"按{m}{op}{b.limit}分的委托条件试算，命中{hits}条，未命中{len(items)-hits-unknown}条，待核{unknown}条。")
            if not b.comparison:
                notes.append("未明确端点，暂按低分侧试筛，等值另核。按低分触发时降低阈值不会增加命中段。")
            if demand and directional:
                _directions(rows,items,m)
                missing={z["双向需求"] for z in items if z["双向需求"].startswith("缺")}
                if missing:
                    notes.append("、".join(sorted(missing))+"。按已有方向单列，不能据此推定对向需求。")
            if unknown:
                warnings.append("缺测、单位不符或端点未定的记录不计入未命中。")
        else:
            notes.append(f"{m}有值{n}条，缺单项值{len(items)-n}条，{unknown}条未能判定。")
    if acceptance:
        if physical:
            notes.append("PQI可并列作综合参考，不能替代单项实测。须有同批次检测值、单位、方法及经核实的换算或验收限值。")
        if level:
            mismatch=sum(bool(_text(r.get("技术等级"))) and _text(r.get("技术等级"))!=level for r in rows)
            notes.append(f"按{level}核对，原表技术等级不同的有{mismatch}条。")
        warnings.append("原表等级和用户试算条件均不能代替验收判据。按合同适用版本逐项核准限值、方向和抽检范围后再作认定。")
    else:
        warnings.append("仅为条件筛查，不据此确定实际工法。")
    return _result(output,notes,warnings)
