"""Single-intervention SFC scenarios. Only replayed user turns supply parameters."""
from __future__ import annotations

import re
from decimal import Decimal

from .lifecycle import _PERIOD, _QUOTE, _wan
from .scenario_checks import _result
from .worksheet import _fmt, _num, _replay

TITLE = "抗滑介入时点与折现对照"
_N = r"(\d{1,12}(?:\.\d{1,12})?)(?![\d.])"
_EQ = r"(?:调整为|改为|为|是|=|:)?"
_CANDIDATES = re.compile(r"(?:候选)?介入年(?:份|度)?" + _EQ + r"(第?\d{1,6}(?:年?[、，,和或及]第?\d{1,6})*年)(?!分析期)")
_PARAMS = {
    "里程": (r"(?:全长|路线长度|路段长度|里程)", "公里"),
    "初值": (r"(?:SFC0|初始SFC|SFC初值|通车年SFC(?!0))", ""),
    "自然降幅": (r"(?:ΔSFC_NAT|年自然衰减(?:速率)?|自然年降幅)", r"(?:分)?(?:/年)?(?!%)"),
    "恢复值": (r"(?:恢复SFC至|SFC恢复至|恢复后SFC|恢复至)", ""),
    "干预后降幅": (r"(?:介入|养护|恢复)后(?:SFC)?年(?:降幅|衰减(?:速率)?)", r"(?:分)?(?:/年)?(?!%)"),
    "寿命": ("寿命", "年"),
    "门槛": (r"SFC(?:严格低于|低于|<)", ""),
    "折现率": ("折现率", "%"),
    "初始交通": (r"(?:初始交通量|交通量初始|基期交通量)", "辆/日"),
    "增长率": (r"(?:交通量)?年增长率", "%"),
    "封闭小时": (r"封闭(?:时间|时长)?", "小时"),
    "交通门槛": (r"(?:年日均)?交通量(?:>|超过)", "辆"),
}
_FIELDS = {k:re.compile(label+("" if k in ("门槛","交通门槛") else _EQ)+_N+unit) for k,(label,unit) in _PARAMS.items()}
_PRICE = re.compile(r"预防性养护费|不介入费用|日常养护费|维护费|介入费|初投|单价|费用")
_DELAY = re.compile(_N+r"(万元|元)/辆[·⋅*/]小时((?:[·⋅*/]公里)?)")
_DISTANCE = re.compile(r"(?:社会成本|延误费)[^，。；\n]{0,55}?[×*](?:(\d+(?:\.\d+)?)公里|里程|全长)")


def _read(text):
    state = {}
    for line in text.splitlines():
        current = {}

        def record(name, value):
            current[name] = value if current.get(name, value)==value else None

        for name, pattern in _FIELDS.items():
            for match in pattern.finditer(line):
                record(name, _num(match[1]))
        for match in _PERIOD.finditer(line):
            number = match[1] or match[2]
            record("分析期", int(number) if len(number)<=6 else None)
        for match in _CANDIDATES.finditer(_PERIOD.sub("；",line)):
            record("候选", tuple(dict.fromkeys(map(int,re.findall(r"\d+",match[1])))))
        for clause in re.split("[，,。；;]",line):
            label = _PRICE.search(clause)
            if label and not re.search("延误费|社会成本",clause):
                name = ("日常" if "不介入" in clause or label[0] in ("预防性养护费","日常养护费")
                        else "维护" if "维护费" in clause else "初投")
                price = _QUOTE.search(clause)
                if price:
                    record(name, _wan(price[1] or price[3], price[2] or price[4]))
                elif "元" in clause:
                    record(name, None)
        for match in _DELAY.finditer(line):
            record("延误单价", (_wan(match[1], match[2]), bool(match[3])))
        for match in re.finditer(r"社会成本[=:]延误费[×*](\d+(?:\.\d+)?)(?=[×*])",line):
            record("声明小时",_num(match[1]))
        for match in _DISTANCE.finditer(line):
            record("距离因子", _num(match[1]) if match[1] else "里程")
        state.update(current)
    return state


def _delay(p, year, warnings):
    if not p.get("延误单价"):
        warnings.append("缺可核验的延误单价与计费单位，社会成本未并入。")
        return None, None
    rate, per_km = p["延误单价"]
    volume, growth, hours = (p.get(k) for k in ("初始交通","增长率","封闭小时"))
    if None in (volume,growth,hours):
        warnings.append("缺初始日交通量、增长率或封闭时长，延误成本待核。")
        return None, None
    if "声明小时" in p and p["声明小时"]!=hours:
        warnings.append("社会成本公式的小时因子与封闭时长冲突，暂不采用。")
        return None, None
    distance = p.get("距离因子", "里程" if per_km else 1)
    if distance=="里程":
        distance = p.get("里程")
    if distance is None:
        warnings.append("延误计价距离不唯一或未给出。")
        return None, None
    amount = volume * (1+growth/100)**year * rate * hours * distance
    if "距离因子" in p and p.get("里程") is not None and distance!=p["里程"]:
        warnings.append("延误计价距离与路线里程不一致，须核覆盖范围。")
        return None, None
    if not per_km and "距离因子" in p:
        warnings.append("每车小时单价再乘公里后量纲不闭合，声明算式值按万元·公里单列，不并入现值总额。")
        return None, amount
    return amount, None


def _sfc(p, year, start):
    if year < start:
        if p.get("初值") is not None and p.get("自然降幅") is not None:
            return p["初值"]-year*p["自然降幅"]
    elif year == start:
        return p.get("恢复值")
    elif (p.get("寿命") is not None and year-start<=p["寿命"]
          and p.get("干预后降幅") is not None and p.get("恢复值") is not None):
        return p["恢复值"]-(year-start)*p["干预后降幅"]
    return None


def _candidate(p, start, out, warnings):
    horizon, rate, limit = (p.get(k) for k in ("分析期","折现率","门槛"))
    inside = start<=horizon
    social, unscaled = _delay(p,start,warnings) if inside else (Decimal(0),None)
    base = dict(候选介入年=start, 介入状态="期内" if inside else "期后，期内不介入")
    direct = known = below = unknown = 0
    for year in range(1,horizon+1):
        phase = "日常" if year<start else "初投" if year==start else "维护"
        expired = year>start and (p.get("寿命") is None or year-start>p["寿命"])
        price = None if expired else p.get(phase)
        cost = price*p["里程"] if price is not None and p.get("里程") else None
        factor = 1/(1+rate/100)**year if rate is not None else None
        pv = cost*factor if None not in (cost,factor) else None
        if pv is not None:
            known += 1
            direct += pv
        value = _sfc(p,year,start)
        low = value<limit if None not in (value,limit) else None
        below += low is True
        unknown += low is None
        day = None
        if p.get("初始交通") is not None and p.get("增长率") is not None:
            day = p["初始交通"]*(1+p["增长率"]/100)**year
        risk = low and day>p["交通门槛"] if None not in (day,p.get("交通门槛")) else None
        out.append(dict(base,核查项="年度轨迹",分析年=year,支出项="续期待核" if expired else phase,
                        年末SFC=value,严格低于门槛=low,日均交通量=day,叠加高风险=risk,
                        每公里万元=price,道路万元=cost,折现系数=factor,道路现值万元=pv,
                        社会成本万元=social if year==start else 0,
                        声明算式万元公里=unscaled if year==start else None))
    social_pv = social/(1+rate/100)**start if inside and None not in (rate,social) else (None if inside else 0)
    total = direct+social_pv if known==horizon and social_pv is not None else None
    summary = dict(base,核查项="时点对照",分析年=None,道路可核年数=known,
                   道路已核现值万元=direct if known else None,道路现值万元=direct if known==horizon else None,
                   社会现值万元=social_pv,合计现值万元=total,
                   低于门槛年数下界=below,低于门槛年数上界=below+unknown,状态未知年数=unknown)
    out.append(summary)
    return summary


def analyze_service_horizon(original, rows, *, followups=(), instructions=""):
    text = re.sub(r"[ \t　]","",_replay(original,followups)).upper().translate(
        str.maketrans("₀＝：／＜＞","0=:/<>"))
    if "SFC" not in text or "介入年" not in text:
        return _result([],[],[])
    p = _read(text)
    years = p.get("候选")
    horizon = p.get("分析期")
    if not years or not horizon or min(years)<1 or horizon*len(years)>5000 or horizon>200:
        return _result([],[],["需明确正整数候选介入年及分析期。单次最多200年、5000条年度记录。"])
    for k in ("折现率","增长率"):
        if p.get(k) is not None and ((1+p[k]/100)**horizon).adjusted()>260:
            return _result([],[],["分析期复利结果超出数值范围，请核对百分比单位。"])
    out, warnings = [], []
    notes = [f"仅按委托假设比较{horizon}年。统一按年末计费并折现至第0年，介入年仅计初投且年末恢复，"
             "之前计日常费，之后在寿命内按完整年度计维护，不计残值。"]
    if p.get("里程"):
        notes.append(f"按{_fmt(p['里程'])}公里计。")
    if p.get("折现率") is not None:
        notes.append(f"折现率{_fmt(p['折现率'])}%，现值为当年费用除以(1+折现率)的分析年次方。")
    if p.get("初始交通") is not None:
        notes.append("初始日流量作第0年，按复利推到各年末，以该日流量作一次受影响车数试算。")
    if p.get("门槛") is not None:
        notes.append(f"按年末SFC严格低于{_fmt(p['门槛'])}计年，相等不计。")
    else:
        warnings.append("缺唯一严格低于门槛，不判低值年数。")
    summaries = [_candidate(p,start,out,warnings) for start in years]
    for s in summaries[:10]:
        cost = s["道路现值万元"]
        lo, hi = s["低于门槛年数下界"],s["低于门槛年数上界"]
        notes.append(f"第{s['候选介入年']}年（{s['介入状态']}），道路现值"+
                     (f"{cost:.2f}万元" if cost is not None else "待核")+
                     f"，低值年数{lo}"+(f"至{hi}" if lo!=hi else "")+"。")
    if any(s["道路现值万元"] is None for s in summaries):
        warnings.append("里程、按公里报价、折现率或寿命后续期费用不全，已核现值仅为分项小计。")
    if any(s["状态未知年数"] for s in summaries):
        warnings.append("缺测算参数的年份只计入年数上界，不将自然衰减套入介入后，也不假设到期自动续作。")
    # A strict saving with no possible extra low-service years is robust
    # even when post-treatment SFC is only bounded.
    cost_key = "合计现值万元" if all(s["合计现值万元"] is not None for s in summaries) else "道路现值万元"
    if all(s[cost_key] is not None for s in summaries):
        cheapest = min(s[cost_key] for s in summaries)
        for s in summaries:
            s["较最低增加万元"] = s[cost_key]-cheapest
            s["比较口径"] = cost_key
        best_service = min(s["低于门槛年数下界"] for s in summaries)
        preferred = [str(s["候选介入年"]) for s in summaries if s[cost_key]==cheapest
                     and s["低于门槛年数上界"]<=best_service]
        if preferred:
            notes.append(f"限{cost_key.removesuffix('万元')}与低值年数两项，优先复核第{'、'.join(preferred)}年，"
                         "成本最低且低值年数上界不高于其余下界。期后介入只表示期内暂缓。")
    if cost_key=="合计现值万元":
        best = min(s["合计现值万元"] for s in summaries)
        winners = [s for s in summaries if s["合计现值万元"]==best]
        notes.append("合计现值最低为第"+"、".join(str(s["候选介入年"]) for s in winners)+f"年（{best:.2f}万元）。")
    notes.append("同等低值年数优先低现值，同等投入优先少低值年数，区间交叠时先核介入后衰减。")
    return _result(out,notes,warnings)
