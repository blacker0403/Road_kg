"""Price explicitly measured quantities. Segment extent is never a defect quantity."""
from collections import defaultdict
from decimal import Decimal
import re

from .scenario_quantities import _disjoint
from .worksheet import _fmt, _num

# Each basis is a measured field and its pricing unit, never a score-to-count rule.
_BASES = {"坑槽":("坑槽处数","处"), "裂缝":("裂缝长度m","延米"), "车辙":("车辙面积平方米","平方米")}
FIELDS = frozenset(k for k,_ in _BASES.values())
_SCOPE = ("年份","路线","管理段","地区","方向","车道")
_RATE = re.compile(r"每(处|延米|平方米)(?:均摊|单价|计价|为|按)?(\d{1,12}(?:\.\d{1,6})?)元(?!/)"
                   r"|(?<![.\d负−-])(\d{1,12}(?:\.\d{1,6})?)元/(处|延米|平方米)")
_NAME = re.compile("|".join(map(re.escape,_BASES)))


def _prices(text):
    prices = {}
    for turn in text.splitlines():
        offered = defaultdict(set)
        for part in re.split("[，,。；;]",turn):
            names = set(_NAME.findall(part))
            rates = list(_RATE.finditer(part))
            if not names or not (rates or "单价" in part and ("改" in part or "元" in part or "待核" in part)):
                continue
            for name in names:
                value = None
                if (len(names)==len(rates)==1 and part.count("元")==1
                        and not re.search("上行|下行|至|以上|以下|[~～—]",part)):
                    m = rates[0]
                    if (m[1] or m[4])==_BASES[name][1]:
                        value = _num(m[2] or m[3])
                offered[name].add(value)
        for name,values in offered.items():
            prices[name] = next(iter(values)) if len(values)==1 else None
    return prices


def price_defects(text,rows):
    if not rows or not _NAME.search(text) or not re.search("每处|元/处|每延米|元/延米",text):
        return None
    prices = _prices(text)
    if not prices:
        return None
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r.get(k) for k in _SCOPE)].append(r)
    out, notes, warnings = [], [], []
    names = [n for n in _BASES if n in text]
    for name in names:
        key,unit = _BASES[name]
        rate = prices.get(name)
        notes.append(f"{name}费用按{key}×{_fmt(rate)}元/{unit}计算。" if rate is not None
                     else f"{name}单价或适用范围待核，需按{unit}提供。")
    for scope,group in groups.items():
        valid = all(scope[i] for i in (0,1,4)) and _disjoint([[r] for r in group],warnings)
        result = []
        for name in names:
            field,unit = _BASES[name]
            rate = prices.get(name)
            amounts = []
            for row in group:
                try:
                    amounts.append(_num(row.get(field),integer=unit=="处"))
                except (ValueError,ArithmeticError):
                    continue
            missing = len(group)-len(amounts)
            known = sum(amounts,Decimal(0)) if valid and amounts else None
            subtotal = known*rate if None not in (known,rate) else None
            result.append(dict(zip(_SCOPE,scope)) | dict(核查项="病害计价",分项=name,来源列=field,
                来源="、".join(str(r.get("行号","待核")) for r in group),计价单位=unit,单价元=rate,
                已核量=known,缺量条数=missing,已核分项小计元=subtotal,费用元=None if missing else subtotal))
        total = None
        if all(r["费用元"] is not None for r in result):
            total = sum(r["费用元"] for r in result)
        else:
            warnings.append("方向或计价范围、分项净量及单价需逐项核实。已核小计不作总额，未提供不按零计。")
        for r in result:
            r["所列分项合计元"] = total
        out.extend(result)
    notes.append("按年度、线路、方向和车道分列，合计仅覆盖所列分项，同组只记一次。检测长度和评分均不能代替病害实量。")
    return out,notes,warnings
