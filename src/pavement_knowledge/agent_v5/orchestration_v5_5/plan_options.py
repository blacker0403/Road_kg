"""Compare declared annual-plan alternatives. A proposal is never evidence of membership."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re

from .row_selection import compile_selection
from .scenario_checks import _count
from .tabular import _normalize, _PREDICATE
from .worksheet import _fmt


_OPTION = re.compile(r"方案[一二三四五六七八九甲乙丙丁戊己庚辛壬癸A-Z0-9]")
_ALL = re.compile(r"(?:为|按|将)?(?:全部|全量|所有)([一二三四五六七八九十两]|\d{1,4})?(?:个)?(?:区段|路段|段|记录)?")
_QUOTE = re.compile(r"(?<![.\d\-−])(\d{1,9}(?:\.\d{1,6})?)(人日|万元|元)(?![/／每])")
_BASIS = re.compile(r"每(?:个)?(?:路段|区段|段)|逐段单价|合计|共计|共|总计|总额")
_IDS = ("行号","原表行号","文件物理行号","年份","路线","管理段","地区","方向","车道","起点m","终点m")


@dataclass(frozen=True)
class Quote:
    value: Decimal
    per_segment: bool
    members: frozenset[int] | None

    def calculate(self, members, unit):
        source = f"{_fmt(self.value)}{unit}"
        if members is None:
            return None, source+"，范围待核"
        if self.per_segment:
            return self.value*len(members), f"每段{source} × {len(members)}段"
        if members != self.members:
            return None, f"原范围合计{source}，新范围另核"
        return self.value, "本范围合计"+source


def _offers(line):
    labels = list(_OPTION.finditer(line))
    for i,match in enumerate(labels):
        body = line[match.end():labels[i+1].start() if i+1<len(labels) else None]
        yield match[0], re.split("[。；;\n]",body)[0]


def _prices(body, members):
    """Carry a common per-segment basis within one quoted list; an explicit total resets it."""
    terms = defaultdict(list)
    # A restated old value and a new assignment are not two competing quotes.
    body = re.sub(r"(?:由|从)\d+(?:\.\d+)?(?:人日|万元|元)(?=改为|调整为|更正为)", "", body)
    invalid = set()
    for section in re.split("[，,、]",body):
        if not any(verb in section for verb in ("调整为","改为","更正为")):
            continue
        amounts = list(_QUOTE.finditer(section))
        for label,key in (("费用","万元"),("资源占用","万元"),("工时","人日")):
            if label in section and not any((m[2]=="人日")==(key=="人日") for m in amounts):
                invalid.add(key)
    for match in _QUOTE.finditer(body):
        number, unit = match.groups()
        bases = _BASIS.findall(body[:match.start()])
        per = bool(bases and bases[-1].startswith(("每","逐段")))
        amount = Decimal(number) / (10000 if unit=="元" else 1)
        key = "人日" if unit=="人日" else "万元"
        terms[key].append(Quote(amount,per,members))
    return {**{k:v[0] if len(v)==1 else None for k,v in terms.items()}, **dict.fromkeys(invalid)}


def _unique(data):
    """Only a nonoverlapping, once-observed cohort can support segment charges."""
    if len({r["行号"] for r in data})!=len(data) or len({r.get("年份") for r in data})!=1:
        return False
    groups = defaultdict(list)
    for r in data:
        left,right = r.get("起点m"),r.get("终点m")
        if not all(r.get(k) for k in ("年份","路线","方向")) or None in (left,right) or left>=right:
            return False
        groups[tuple(r.get(k) for k in ("路线","管理段","地区","方向","车道"))].append((left,right))
    for spans in groups.values():
        spans.sort()
        if any(a[1]>b[0] for a,b in zip(spans,spans[1:])):
            return False
    return True


def compare_enrollment(text, rows, out, notes, warnings):
    if not rows or "年度计划" not in text or "补入" not in text or "方案" not in text:
        return
    lines = text.upper().splitlines()
    full = [(name,m[1]) for name,body in _offers(lines[0]) if (m:=_ALL.match(body))]
    if len(full)!=1:
        return
    base, declared = full[0]
    columns = {}
    data = [_normalize(r,i,columns) for i,r in enumerate(rows,1)]
    all_ids = frozenset(range(len(data)))
    valid = (_unique(data) and (not declared or _count(declared)==len(data))
             and all(r.get("knowledge_kind")!="model_prediction" for r in rows)
             and all(len({r.get(k) for r in rows})<=1 for k in ("项目ID","project_id")))
    prices = defaultdict(dict)
    for turn,line in enumerate(lines):
        plan = compile_selection("\n".join(lines[:turn+1]),_PREDICATE)
        states = [plan.state(r) for r in data]
        selected = frozenset(i for i,state in enumerate(states) if state is True)
        subset = selected if valid and None not in states and plan.restricted and not plan.issue else None
        for name,body in _offers(line):
            members = all_ids if name==base else subset if name==plan.owner else None
            prices[name].update(_prices(body,members))
    if plan.issue or not plan.owner or plan.owner==base or not plan.restricted:
        return
    if not valid:
        warnings.append("记录数或段年身份未闭合，先复核重叠、方向、年份与区段总数，暂不据记录数计费。")
    arms = []
    for name, ids in ((base,all_ids),(plan.owner,selected)):
        unknown = 0 if name==base else states.count(None)
        length = [data[i].get("长度m") for i in ids]
        known = [Decimal(str(x)) for x in length if x is not None and x>0]
        item = dict(核查项="方案覆盖核算",方案=name,来源="委托假设",覆盖段数=len(ids),待核段数=unknown,
                    记录覆盖率=(Decimal(100*len(ids))/len(data)).quantize(Decimal(".01"),rounding=ROUND_HALF_UP),
                    覆盖长度m=sum(known,Decimal()) if len(length)==len(known) and valid else None,
                    已知长度小计m=sum(known,Decimal()) if known else None)
        ratio = item.pop("记录覆盖率")
        item["记录覆盖率%"] = ratio if unknown < len(data) else None
        if unknown or item["覆盖长度m"] is None:
            warnings.append(f"{name}有范围或长度待核，已知记录与缺项分列。")
        parts = [f"{name}匹配{len(ids)}/{len(data)}条" if unknown<len(data) else f"{name}所有记录均待核"]
        for key,unit in (("工时","人日"),("费用","万元")):
            quote = prices[name].get(unit)
            amount, basis = quote.calculate(ids if valid and not unknown else None,unit) if quote else (None,"缺唯一报价")
            item[key+unit],item[key+"依据"] = amount,basis
            parts.append(f"{_fmt(amount)}{unit}" if amount is not None else key+"待核")
            if amount is None:
                warnings.append(f"{name}{key}待核，{basis}。")
        notes.append("，".join(parts)+"。")
        arms.append(item)
    whole,partial = arms
    deltas = []
    for measure,unit in (("费用","万元"),("工时","人日")):
        key = measure+unit
        delta = (partial[key]-whole[key] if None not in (partial[key],whole[key]) else None)
        partial[measure+"减全量"+unit] = delta
        deltas.append(delta)
    if None in deltas:
        notes.append("报价或范围待核，不能按段数减少直接认定节省工时或经费。")
    else:
        cost, labour = deltas
        notes.append(f"{plan.owner}比{base}费用差{cost:+f}万元，工时差{labour:+f}人日。")
        if cost>=0 and labour>=0:
            notes.append(f"费用和工时均未节省，覆盖优先可核{base}。")
        elif cost<=0 and labour<=0 and selected:
            notes.append(f"资源受限可先核{plan.owner}，同时登记延后段。")
        else:
            notes.append("分别核对可用经费、工时上限和延后段风险。")
    out.extend(arms)
    for i,row in enumerate(data):
        status = rows[i].get("年度计划纳入状态")
        reported = status in ("已纳入","未纳入")
        next_step = ("复核计划版本、方向和起讫桩，避免重复补入" if status=="已纳入" else
                     "复核同段计划原件，确认遗漏后提出补入建议" if status=="未纳入" else
                     "索取年度计划原件，按路线、方向、车道和起讫桩复核")
        out.append(dict(核查项="年度计划逐段核对",方案=plan.owner,来源=row["行号"],
                        **{k:row.get(k) for k in _IDS},本轮拟补入={True:"是",False:"否",None:"待核"}[states[i]],
                        纳入状态="原列"+status if reported else "待核",核对建议=next_step))
    warnings.append("拟补入范围只作情景，实际遗漏须对照生效计划，未将原表缺项视为计划外。")
