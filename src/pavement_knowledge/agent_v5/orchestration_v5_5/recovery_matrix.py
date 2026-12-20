"""Bind parallel user lists by position, then compare segment × method hypotheses."""
from __future__ import annotations

from decimal import Decimal
from dataclasses import dataclass
import re

from .worksheet import _num, _fmt

_N = r"\d+(?:\.\d+)?"
_K = r"K\d{1,7}(?:\+\d{1,3})?"
_BOUNDS = re.compile(rf"({_K})(?:至|到|—|－|-|~)({_K})(?![\d+.])")
_DATA = re.compile(r"(PCI|RQI|PQI)分别(?:为|是|改为|调整为)([^，,。；;\n]+)")
_GAIN = re.compile(r"(PCI|RQI|PQI)分别(?:提升|提高|恢复)(?:为|了)?([^，,。；;\n]+)")
_PRICE = re.compile(r"(?:费用|造价|单价)分别(?:为|改为|调整为)?每公里([^，,。；;\n]+)")
_NAMES = re.compile(r"(?:备选措施为|工法分别为|方案分别为|候选工法为|实施过|采用过|措施分别为)([^，,。；;\n]+)")


@dataclass(frozen=True)
class Method:
    name: str
    gain: Decimal
    rate: Decimal


def _number_km(station):
    km, _, metres = station[1:].partition("+")
    return _num(km) + _num(metres or "0") / 1000


def _locations(text, n):
    # K12 could denote 12 m or 12 km. A declared enclosing distance can disambiguate.
    spans, declared = [], []
    for m in _BOUNDS.finditer(text):
        a, b = map(_number_km, m.groups())
        length = re.match(rf"(?:共|长|全长)({_N})公里", text[m.end():])
        if length:
            if _num(length[1]) == b-a:
                declared.append((a, b))
            elif "+" not in m[0]:
                raise ValueError("总长与桩号不符")
        else:
            spans.append((m[0], a, b))
    if len(spans) != n or len(set(spans)) != n or any(a >= b for _, a, b in spans):
        raise ValueError("区段和指标数量或边界不符")
    for label, a, b in spans:
        known = label.count("+") == 2 or any(left <= a < b <= right for left, right in declared)
        yield label, b-a if known else None


def _methods(text):
    labels = re.sub(r"[一二三四五六七八九十\d]+种(?:措施|工法|方案)$", "", _NAMES.findall(text)[-1]).split("、")
    metric, gains = _GAIN.findall(text)[-1]
    gains = [re.sub(r"(?:个?点|分)$", "", x) for x in gains.split("、")]
    costs = _PRICE.findall(text)[-1].split("、")
    if len(set(labels)) != len(labels) or not 2 <= len(labels) <= 24:
        raise ValueError("方法数量不明")
    methods = []
    for name, gain, cost in zip(labels, gains, costs, strict=True):
        price = re.fullmatch(rf"({_N})(万(?:元)?|元)", cost)
        if not price or not re.fullmatch(r"[\w-]{1,18}", name) or _num(gain) > 100:
            raise ValueError("方法参数不明")
        methods.append(Method(name, _num(gain), _num(price[1]) / (10000 if price[2] == "元" else 1)))
    return metric, methods


def recovery_matrix(text, out, notes, warnings):
    if not all(p.search(text) for p in (_DATA, _GAIN, _PRICE, _NAMES)):
        return
    try:
        field, raw = _DATA.findall(text)[-1]
        scores = [_num(s.removesuffix("分")) for s in raw.split("、")]
        metric, methods = _methods(text)
        spans = list(_locations(text, len(scores)))
        if field != metric or max(scores) > 100 or len(spans)*len(methods) > 5000:
            raise ValueError("分数量表或范围待核")
    except (ValueError, ArithmeticError, IndexError):
        warnings.append("请逐列核实区段、初始分、工法、分值增量和每公里单价的顺序、数量与单位，未自行补齐。")
        return
    start = len(out)
    for (span, length), score in zip(spans, scores, strict=True):
        space = 100-score
        gains = [min(method.gain, space) for method in methods]
        kept = []
        for method, gain in zip(methods, gains, strict=True):
            # Gains are capped before testing strict dominance at this site.
            dominated = any(m.rate <= method.rate and g >= gain and (m.rate < method.rate or g > gain)
                            for m, g in zip(methods, gains, strict=True))
            if not dominated:
                kept.append(method.name)
            out.append(dict(核查项="假设恢复与费用", 来源="委托假设", 区间=span, 方案=method.name,
                            指标=metric, 起点分=score, 剩余提升空间分=space, 声明提升分=method.gain,
                            有效提升分=gain, 恢复后分=score+gain, 单价万元每公里=method.rate,
                            长度公里=length, 试算费用万元=method.rate*length if length is not None else None,
                            每公里每分万元=method.rate/gain if gain else None, 同段被支配=dominated))
        if len(spans) <= 8:
            notes.append(f"{span}起点{_fmt(score)}分，按百分制最多提高{_fmt(space)}分，保留{'、'.join(kept)}供比较。")
    notes.append("按给定次序配对工法、增分与单价，再逐段交叉试算。若另一方案初投不高、有效提升不小且至少一项更优，则本项被支配。"
                 "相同恢复水平先比较低投入，追求更高恢复时再核追加费用。")
    if "组合" in text or "搭配" in text:
        _bundles(out[start:], spans, notes, warnings)
    if any(length is None for _, length in spans):
        warnings.append("短桩号单位未核，保留每公里报价，不报区段总额。")
    warnings.append("仅比较假设恢复值。逐次追溯还需同段施工日期、工法台账和前后检测。组合落地前另核结构适用性与预算。")


def _bundles(matrix, spans, notes, warnings):
    """Minimize the sum of independent site costs for an attainable floor.

    For each floor, a feasible bundle must clear it at every site. The least
    expensive qualifying row at each site therefore minimizes the sum. Ties
    prefer the higher score, then the first declared name as an example.
    """
    if len(spans)<2:
        return
    bounds=sorted((_number_km(a),_number_km(b)) for label,_ in spans for a,b in _BOUNDS.findall(label))
    if (len(bounds)!=len(spans) or any(length is None for _,length in spans)
            or any(b>c for (_,b),(c,_) in zip(bounds,bounds[1:]))):
        warnings.append("桩号单位待核或区段重叠，未合计跨段费用，仅保留各段试算。")
        return
    sites={label:[] for label,_ in spans}
    for row in matrix:
        sites[row["区间"]].append(row)

    def price_key(row):
        return row["试算费用万元"],-row["恢复后分"]

    def choose(floor):
        return [min((r for r in group if r["恢复后分"]>=floor),key=price_key) for group in sites.values()]

    def lowest(bundle):
        return min(r["恢复后分"] for r in bundle)

    cheap=choose(0)
    high=min(max(r["恢复后分"] for r in site) for site in sites.values())
    floors=(lowest(cheap),(lowest(cheap)+high)/Decimal(2),high)
    total_length=sum(length for _,length in spans)
    notes.append(f"仅比较所列{len(spans)}段共{_fmt(total_length)}公里，每段选一项，假设可独立施工，"
                 "不含未报价的共用费用。先比较最低投入，再看把最弱段提高到两端分值中点或可达最高水平的最低费用。")
    assigned={id(r):[] for r in matrix}
    last_cost=last_score=None
    count=0
    tied=False
    for floor in floors:
        if last_score is not None and floor<=last_score:
            continue
        bundle=choose(floor)
        cost=sum(r["试算费用万元"] for r in bundle)
        score=lowest(bundle)
        count+=1
        label=f"组合{count}"
        for item in bundle:
            assigned[id(item)].append(label)
            tied |= sum(price_key(x)==price_key(item) for x in sites[item["区间"]])>1
        detail="、".join(r["区间"]+"用"+r["方案"] for r in bundle) if len(spans)<=5 else "各段工法见表"
        more=f"，较上一组合增加{_fmt(cost-last_cost)}万元" if last_cost is not None else ""
        notes.append(f"{label}，{detail}，合计{_fmt(cost)}万元，恢复后最低{_fmt(score)}分{more}。")
        last_cost,last_score=cost,score
    for row in matrix:
        row["入选组合"]="、".join(assigned[id(row)])
    if tied:
        notes.append("存在同价同效选项，按列出顺序示例，其他同效项仍可复核。")
    if count>1:
        notes.append(f"优先控制初投时复核组合1，优先改善最弱段时复核组合{count}。")
    else:
        notes.append("最低投入的组合已达到本组假设下可实现的最高最低分。")
