"""Read-only funding scenarios. Conserve the adjustable pool, keep locked amounts unknown."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
import re

from .diagnosis import _score
from .scenario_checks import _result, _count
from .worksheet import _num, _replay, _fmt

_VALUE = r"(?:约|为|是|按|改为|调整为|变更为|上限|约为|[:：])*(\d{1,10}(?:\.\d{1,6})?)"
_ORDER = re.compile(r"(PCI|PQI|RQI|RDI|PBI|SRI)(?:值|评分)?(从低到高|从高到低|升序|降序|最低|最高)")
_SITE = ("路线","管理段","地区","方向","车道")


def _parameter(text, name, unit):
    """A later explicit value replaces the same parameter. Conflicting values stay unresolved."""
    pat = re.compile(f"(?:{name})"+_VALUE+unit)
    for turn in reversed(text.splitlines()):
        found=list(pat.finditer(turn))
        if any(re.match(r"(?:或|还是|至|到|[-~—])\d",turn[m.end():]) for m in found):
            return None
        values = {_num(m[1]) for m in found}
        if values:
            return next(iter(values)) if len(values)==1 else None
    return None


def _apportion(yuan, lengths):
    """Largest remainder in cents. Break sub-cent ties by original input order."""
    total=sum(lengths)
    scaled=Fraction(yuan*100)
    if scaled.denominator!=1 or total<=0:
        raise ValueError
    parts=[divmod(scaled*Fraction(x)/Fraction(total),1) for x in lengths]
    cents=[n for n,_ in parts]
    spare=int(scaled)-sum(cents)
    for i in sorted(range(len(parts)),key=lambda i:-parts[i][1])[:spare]:
        cents[i]+=1
    return [Decimal(x)/100 for x in cents]


def _lengths(rows):
    if len({row.get("年份") for row in rows})!=1 or any(
            not all(row.get(k) for k in ("路线","方向","年份")) for row in rows):
        raise ValueError
    grouped=defaultdict(list)
    lengths=[]
    for row in rows:
        lo,hi,length=(_num(row.get(k)) for k in ("起点m","终点m","长度m"))
        if length<=0 or hi-lo!=length:
            raise ValueError
        lengths.append(length)
        grouped[tuple(row.get(k) for k in _SITE)].append((lo,hi))
    for spans in grouped.values():
        spans.sort()
        if any(a[1]>b[0] for a,b in zip(spans,spans[1:])):
            raise ValueError
    return lengths


def _pool(text, rows):
    total=_parameter(text,r"可?调剂(?:资金)?(?:总额|总额度|资金池|额度)","万元")
    if total is None or not rows:
        return _result([],[],["调剂资金总额或分段范围待核，未以总预算替代。"])
    try:
        lengths=_lengths(rows)
        weighted=_apportion(total*10000,lengths)
    except ValueError:
        return _result([],[],["先核年度、同向重复区间、桩差和调剂金额精度，不以重叠里程分摊。"])
    orders=next((p for t in reversed(text.splitlines()) if (p:=_ORDER.findall(t))),[])
    field,order=orders[0] if len(set(orders))==1 else ("","")
    scores=[_score(r,field) if field else None for r in rows]
    priority=[None]*len(rows)
    reason="按长度分配可维持每米同额，分项优先会集中资金。"
    limitations=["已锁定额需逐段核对原批复及不可动用支出，不从调剂池反推。"]
    if None not in scores and not any(x in text for x in ("每段上限","最低保障","每段至少","单段不超过")):
        top=(max if order in ("从高到低","降序","最高") else min)(scores)
        priority=_apportion(total*10000,[x if s==top else 0 for x,s in zip(lengths,scores)])
        reason+=f"按{field}{order}，假设无单段上限且首档能用完额度，首档同分按长度分。此为集中分配情景。"
    else:
        limitations.append("分值、排序方向或各段额度约束待核，优先情景暂不分配。")
    out=[]
    for r,score,base,first in zip(rows,scores,weighted,priority):
        origin={k:r.get(k) for k in ("行号","原表行号","年份",*_SITE,"起点m","终点m","长度m")}
        out.append(dict(核查项="分段调剂",来源="委托假设与检测表",**origin,比较指标=field,评分=score,
                        调剂池元=total*10000,按长度均摊元=base,优先情景元=first,
                        优先减均摊元=first-base if first is not None else None,已锁定元=None))
    return _result(out,[f"可调剂{_fmt(total)}万元。"+reason+"缺逐段需求上限时，优先复核长度分配，核实特殊需求后再调剂。"],limitations)


def _pressure(text):
    cap=_parameter(text,"总预算(?:额度)?","万元")
    extra=_parameter(text,"新增投入|追加投入|新增费用|新增资金需求","万元")
    cut=_parameter(text,"缩减|压缩|削减|减少","%")
    growth=_parameter(text,"涨价系数|涨价率|涨幅|价格上涨","%")
    if None in (cap,extra,cut,growth) or not 0<cut<=100:
        return _result([],[],["需分别核原总额、新增投入、面积压减比例及延期涨幅，未代填缺项。"])
    bound=cap*cut/100
    gap=max(Decimal(0),extra-bound)
    price=extra*growth/100
    out=[dict(核查项="面积压减",来源="委托假设",压减比例百分数=cut,等比例可释放上界万元=bound,
              未弥补下界万元=gap,实际释放万元=None,损失面积="受调整工程面积之和×压减比例"),
         dict(核查项="延期",来源="委托假设",当年所需释放万元=extra,临界涨价额万元=price,
              临界次年费用万元=price+extra,实际释放万元=None,损失面积="本期推迟，跨期计划面积保留")]
    notes=[f"若原计划已占满预算，新增缺口{_fmt(extra)}万元。面积与可变成本线性时，压减最多释放{_fmt(bound)}万元，"
           f"仍缺至少{_fmt(gap)}万元。固定成本不随面积同比下降。",
           f"若延期能净释放{_fmt(extra)}万元，按等额可延期基价试算，次年需{_fmt(extra+price)}万元，另加管理、保通和临时维修费用。"
           "仅在延期可控、净释放足够且次年资金可落实时优先核延期，否则另筹缺口。"]
    return _result(out,notes,["待核各段面积、可变费用、已承诺支出和可延期净额。"])


def _survey(text,rows):
    """Compare independent score orderings. A tie across the limit is not a selection."""
    capacities=re.findall(r"(?:窗口|覆盖|容纳|安排)(?:总计)?(?:只够|最多|可)?(?:覆盖|安排)?([一二两三四五六七八九十\d]+)段",text)
    price=_parameter(text,"每段(?:补测|检测)?(?:费用|单价|费)","万元")
    budget=_parameter(text,"(?:检测|补测)(?:经费|预算)","万元")
    if not capacities or not price or not rows:
        return _result([],[],[])
    limit=_count(capacities[-1])
    if budget is not None:
        limit=min(limit,int(budget//price))
    requested=[k for k in ("RDI","PBI","SRI","PSSI","PWI","RQI","PCI","PQI") if k in text]
    missing=[(r,[k for k in requested if _score(r,k) is None]) for r in rows]
    pending=[(r,m) for r,m in missing if m]
    if not pending:
        return _result([],["所查指标均有分值，未按缺测安排费用。"],[]) if requested else _result([],[],[])
    if len({tuple(r.get(k) for k in ("年份",*_SITE,"路面","技术等级")) for r,m in pending})>1:
        return _result([],[],["补测对象跨年、跨方向或路面口径不同，先核各组可分名额。"])
    slots=min(limit,len(pending))
    cost=slots*price
    notes=[f"缺项候选{len(pending)}段，按每段{_fmt(price)}万元，窗口和已知资金约束下最多排{slots}段，计划费用{_fmt(cost)}万元。"]
    warnings=[] if budget is not None else ["经费上限未核，暂按可用名额试算。"]
    out=[]
    for key,goal in (("PCI","优先排查表面损坏"),("PQI","优先排查综合低值")):
        if any(_score(r,key) is None for r,m in pending):
            continue
        levels=defaultdict(list)
        for row,fields in pending:
            levels[_score(row,key)].append((row,fields))
        taken=0
        for score,group in sorted(levels.items()):
            quota=max(0,slots-taken)
            tied=0<quota<len(group)
            for row,fields in group:
                origin={k:row.get(k) for k in ("行号","原表行号","年份",*_SITE,"起点m","终点m")}
                out.append(dict(核查项="补测顺序",来源="检测表与委托费用",**origin,待核指标="、".join(fields),
                                排序指标=key,评分=score,优先位次=1+taken,窗口内=None if tied else quota>0,
                                同分待选名额=quota if tied else 0,计划费用万元=cost,每段万元=price,目标=goal))
            taken+=len(group)
        heads="、".join(str(r.get("行号","待核")) for r,_ in levels[min(levels)][:6])
        notes.append(f"{goal}时按{key}低值在前，首档{heads}。")
    warnings.append("先追档，确认未测再占用名额。同分跨界时按现场风险和可用窗口复核。不同排序互为备选，专项状态须实测，费用只计一次。")
    return _result(out,notes,warnings)


def funding_choices(question,rows,*,followups=(),instructions=""):
    text=re.sub(r"[ \t]","",_replay(question,followups))
    if "补测" in text and "窗口" in text and ("顺序" in text or "优先" in text):
        return _survey(text,rows)
    if "调剂" in text and "长度" in text and ("均摊" in text or "比例" in text) and "优先" in text:
        return _pool(text,rows)
    if "总预算" in text and "面积" in text and any(k in text for k in ("延期","推迟","延后")) and "%" in text:
        return _pressure(text)
    return _result([],[],[])
