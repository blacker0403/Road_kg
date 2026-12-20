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
    if any(length is None for _, length in spans):
        warnings.append("短桩号单位未核，保留每公里报价，不报区段总额。")
    warnings.append("仅比较假设恢复值。逐次追溯还需同段施工日期、工法台账和前后检测。组合落地前另核结构适用性与预算。")
