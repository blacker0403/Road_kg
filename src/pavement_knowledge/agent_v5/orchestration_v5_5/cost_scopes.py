"""Bind a quote to a physical interval before computing its dated cash flows."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

from .cashflow_choices import compare_cashflows
from .worksheet import _num, _fmt

_POINT = r"K\d+(?:\+\d{1,3})?"
_SPAN = re.compile(rf"({_POINT})[至到~～—-]({_POINT})(?![\d+])", re.I)
_RATIO = re.compile(r"计量比例(?:改为|为|按|取)?(\d+(?:\.\d+)?)[%％]")
_EVENT = re.compile(r"(?:方案|策略|安排)[一二三四五六七八九十甲乙丙丁A-Z\d]")
_YEAR = re.compile(r"(?<!\d)(\d{4})年")
_STRUCTURE = r"桥梁|路基|隧道|涵洞"
_DIMENSION = r"百米|公里|延米|米|平方米"
_STRUCTURE_RATE = re.compile(
    rf"({_STRUCTURE})段?(?:修补|养护)?(?:综合)?(?:单价|报价|造价)?"
    rf"(改为|调整为|修正为|为|按|取|[:：])?(?:每({_DIMENSION}))?约?([-负−]?\d+(?:\.\d+)?)(万元|元)(?:/({_DIMENSION}))?"
)
_WIDTH = re.compile(rf"(?:^|[。；;，,、\n])(?:假设)?(?:({_STRUCTURE})段?)?(?:统一|共用)?"
                    r"(?:计价|路面|车道)?(?:宽度|净宽)(为|改为|调整为|按|取)?(\d+(?:\.\d+)?)米")


@dataclass(frozen=True)
class StructureRate:
    wan: Decimal
    per_area: bool


def structure_widths(text):
    """Keep a structure-specific width separate from an explicitly shared width."""
    widths = {}
    for label, change, raw in _WIDTH.findall(text):
        width = _num(raw)
        widths[label] = width if change in ("改为", "调整为") or widths.get(label, width) == width else None
    return widths


def structure_rates(text):
    """Bind structure quotes in 万元/m or 万元/㎡. Conflicts affect only the named structure."""
    rates = {}
    for match in _STRUCTURE_RATE.finditer(text):
        label, change, before, raw, currency, after = match.groups()
        if not (before or after):  # A lump sum is not a rate.
            continue
        if change in ("改为", "调整为", "修正为"):
            rates.pop(label, None)
        if (before and after or text[match.end():].startswith("/") or raw.startswith(("-", "负", "−"))):
            rates[label] = None
            continue
        scale = {"百米": 100, "公里": 1000}.get(before or after, 1)
        rate = StructureRate(_num(raw) / (10000 if currency == "元" else 1) / scale,
                             (before or after) == "平方米")
        rates[label] = rate if rates.get(label, rate) == rate else None
    return rates


def intervals(text):
    def meters(raw):
        km, plus, m = raw[1:].partition("+")
        if plus:
            return int(km)*1000 + int(m)
        # Short bare K values denote kilometres; long ones denote metre chainage.
        return int(km) * (1000 if len(km) <= 4 else 1)
    spans = [(meters(a), meters(b)) for a,b in _SPAN.findall(text)]
    if any(a >= b for a,b in spans):
        raise ValueError("计价桩号须递增，需核对区间。")
    return list(dict.fromkeys(spans))


def ratio_of(text):
    values = _RATIO.findall(text)
    if text.count("计量比例") != len(values) or any(_num(x)>100 for x in values):
        raise ValueError("计量比例应明确为0%至100%。")
    return _num(values[-1])/100 if values else Decimal(1)


def restrict(text, rows, spans):
    selected_refs = re.findall(r"(?:针对|仅算|只算|仅对|仅计|只对)(摘\d+(?:[、及和与]摘\d+)*)", text)
    refs = {ref for group in selected_refs for ref in re.findall(r"摘\d+", group)}
    directions = re.findall(r"(?:仅算|只算|仅对|仅计|只对)(上行|下行|全幅)(?![、及和与](?:上行|下行))",text)
    if directions and rows:
        rows = [r for r in rows if r.get("方向")==directions[-1]]
        if not rows:
            raise ValueError("限定方向无计价记录。")
    if refs:
        rows = [r for r in rows if r.get("行号") in refs]
        if len(rows) != len(refs) or {r.get("行号") for r in rows}!=refs:
            raise ValueError("点名计价行缺失或不唯一，需核对行号。")
    if not spans:
        return rows, None
    if len(spans) != 1:
        raise ValueError("存在多个计价区间，需逐项绑定报价。")
    start, end = spans[0]
    if not rows:
        return rows, Decimal(end-start)
    selected = []
    for r in rows:
        a,b = _num(r["起点m"]),_num(r["终点m"])
        lo,hi = max(a,start),min(b,end)
        if lo < hi:
            if b-a != _num(r["长度m"]):
                raise ValueError("计价长度与原桩号不闭合。")
            selected.append(dict(r, 起点m=lo, 终点m=hi, 长度m=hi-lo))
    cursor = start
    for a,b in sorted((r["起点m"], r["终点m"]) for r in selected):
        if a>cursor:
            break
        cursor=max(cursor,b)
    if cursor != end:
        raise ValueError("限定区间与计价行未完全配对，不能外推工程量。")
    return selected, None


@dataclass(frozen=True)
class CashFlow:
    plan: str
    year: int | None
    amount: Decimal
    added: bool


_ANNUAL_LIMIT = re.compile(r"(?:(\d{4})年(?:度)?|年度|每年)[^，,。；;\n\d]{0,12}预算")
_CHANGE = re.compile("改为|调整为|修正为|调整至|调至|提高到|提高至|降至|改成|变更为|更新为")
_ROUTINE = re.compile(r"日常养护年费(?:用)?|每年日常养护|日常养护每年")
_HORIZON = re.compile(r"(?:截至|截止到?|到|至)(\d{4})年(?:末|底)")
_SEPARATOR = r"[，,；;。\n]"


def dated_comparison(text):
    names = list(_EVENT.finditer(text))
    if len(names) < 2 or not _YEAR.search(text, names[0].end()):
        return False
    return bool(_ANNUAL_LIMIT.search(text) or _ROUTINE.search(text) or "追加" in text
                or len(set(_YEAR.findall(text[names[0].end():]))) > 1)


def _limits(text, price):
    """None indexes a common annual ceiling. A dated edit changes only its own year."""
    limits = {}
    for clause in re.split(_SEPARATOR, text):
        if "预算" not in clause:
            continue
        binding = _ANNUAL_LIMIT.search(clause)
        quotes = list(price.finditer(clause))
        if not quotes:
            if _CHANGE.search(clause):
                raise ValueError("预算变更后的金额待核，未沿用旧额度。")
            continue
        if not binding and (None not in limits or not _CHANGE.search(clause) or "总预算" in clause):
            raise ValueError("需明确预算适用的年度，未将总额当作分年额度。")
        year = int(binding[1]) if binding and binding[1] else None
        if len(quotes) > 1 and (len(quotes) != 2 or not _CHANGE.match(clause, quotes[0].end())):
            raise ValueError("年度预算有多项金额，需明确变更关系。")
        quote = quotes[-1]
        if (quote[1] or quote[4] or clause[:quote.start()].endswith(("-", "负", "−"))
                or clause[quote.end():].startswith(("/", "·"))):
            raise ValueError("年度额度须为非负总额，不能使用里程或面积单价。")
        amount = _num(quote[2]) * (10000 if quote[3] == "万元" else 1)
        if year in limits and limits[year] != amount and not _CHANGE.search(clause):
            raise ValueError("同一年度额度冲突，未指明替换关系。")
        limits[year] = amount
    return limits


def _quote_amount(quote, clause, length, area):
    before, raw, currency, after = quote.groups()
    unit = before or after
    if (before and after or clause[quote.end():].startswith(("/", "·", "⋅", "每年", "每月"))
            or clause[:quote.start()].endswith(("-", "负", "−"))):
        raise ValueError("分期单价或单位冲突，需核对。")
    yuan = _num(raw) * (10000 if currency == "万元" else 1)
    if not unit:
        return yuan
    qty = area if unit == "平方米" else length
    if qty is None or qty <= 0:
        raise ValueError("分期单价缺少同口径工程量。")
    return yuan * qty / {"公里": 1000, "百米": 100}.get(unit, 1)


def dated_costs(text, price, spans, length, area, budget, out, notes, warnings):
    """Bind user-authored amounts, then compare complete, revalidated annual ledgers."""
    if not dated_comparison(text):
        return False
    names = list(_EVENT.finditer(text))
    body = text[names[0].start():]
    declared = {_num(value) * (1000 if unit == "公里" else 1)
                for value, unit in re.findall(r"(?:全长|总长|长度)(?:为|按)?(\d+(?:\.\d+)?)(公里|米)", text)}
    if len(declared) > 1:
        raise ValueError("各方案给出的长度不一致，不能共用最后一个工程量。")
    active_spans = intervals(body)
    if active_spans:
        if len(active_spans) != 1:
            raise ValueError("方案计价区间不同，需分别核对，不能直接作差。")
        a, b = active_spans[0]
        if spans and not all(c <= a < b <= d for c, d in spans):
            raise ValueError("方案区间超出委托范围。")
        if length != b - a:
            raise ValueError("方案区间与计量长度不一致，需核对范围及方向。")
        notes.append(f"若各方案均覆盖{a}至{b}米，按同范围{b-a}米试算。")
        if any(s != (a, b) for s in spans):
            warnings.append("其余区间未计，须确认其他方案是否也覆盖此范围。")
    for pattern in (r"上行|下行|双向|全幅", r"第[一二三四五六七八九\d]+车道", r"[GS]\d+"):
        if len(set(re.findall(pattern, body))) > 1:
            raise ValueError("各方案的路线、方向或车道不同，不能按共同工程量比价。")
    horizons = {int(y) for y in _HORIZON.findall(text)}
    if len(horizons) > 1:
        raise ValueError("存在多个分析终点，需统一累计口径。")
    horizon = next(iter(horizons), None)
    limits = _limits(text, price)
    events = defaultdict(list)
    pending = set()
    recurring = {}
    for clause in re.split(_SEPARATOR, text[:names[0].start()]):
        if _ROUTINE.search(clause):
            quotes = list(price.finditer(clause))
            if len(quotes) != 1 or None in recurring:
                raise ValueError("共同日常年费未唯一绑定。")
            recurring[None] = _quote_amount(quotes[0], clause, length, area)
    for i, match in enumerate(names):
        part = text[match.end():names[i+1].start() if i+1 < len(names) else None]
        name = match[0]
        year = None
        for field in re.finditer(r"[^，,；;。\n]+", part):
            clause = field[0]
            if "预算" in clause:
                continue
            years = _YEAR.findall(clause)
            if years:
                year = int(years[-1])
            quotes = list(price.finditer(clause))
            if not quotes and "追加" in clause and re.search("待核|未定|待定|另计", clause):
                pending.add((name, year))
                continue
            if not quotes and _CHANGE.search(clause) and re.search("单价|报价|费用|年费", clause):
                raise ValueError("费用变更后的金额或计价单位待核，未沿用旧价。")
            if len(quotes) > 1:
                if len(quotes) != 2 or not _CHANGE.match(clause, quotes[0].end()):
                    raise ValueError("同一分句有多项费用，需区分主项、追加及变更。")
                if (quotes[0][1] or quotes[0][4]) and not (quotes[-1][1] or quotes[-1][4]):
                    raise ValueError("变更后的单价缺计价分母，不能按总额使用。")
                quotes = quotes[-1:]
            for quote in quotes:
                yuan = _quote_amount(quote, clause, length, area)
                if _ROUTINE.search(clause):
                    standalone = field.start() and part[field.start()-1] in "。\n"
                    owner = None if standalone and clause.startswith("日常养护年费") else name
                    if owner in recurring and recurring[owner] != yuan and not _CHANGE.search(clause):
                        raise ValueError("同一路径的日常养护年费口径不唯一。")
                    recurring[owner] = yuan
                    continue
                added = "追加" in clause
                if added:
                    pending.discard((name, year))
                if _CHANGE.search(clause) and events[name]:
                    prior = [x for x in events[name] if x.added == added and (not added or x.year == year)]
                    if len(prior) != 1:
                        raise ValueError("费用变更未绑定唯一的原项。")
                    events[name].remove(prior[0])
                    year = year or prior[0].year
                events[name].append(CashFlow(name, year, yuan, added))
    if len(events) < 2:
        raise ValueError("分期费用缺少可独立配对的方案。")
    if any(len(set(flows)) != len(flows) for flows in events.values()):
        raise ValueError("同方案同年存在重复费用，请核实是否独立发生。")
    if any(sum(not x.added for x in flows) != 1 for flows in events.values()):
        raise ValueError("同方案主费用未唯一绑定，需区分追加与变更。")
    if horizon and any(x.year and x.year > horizon for flows in events.values() for x in flows):
        raise ValueError("有费用发生在分析终点之后，需统一比较期。")
    if None in recurring:
        common = recurring.pop(None)
        for name in events:
            recurring.setdefault(name, common)
    compare_cashflows(events, recurring, limits, length, horizon, out, notes, warnings, pending)
    return True


def changes(text, units, count, out, notes, warnings):
    actions = re.findall(r"第([一二三四五六七八九十\d]+)段(?:申请)?([^，,；;。\n]+)", text)
    quotes = re.findall(r"([\u4e00-\u9fff]{1,16}?)(?:综合)?单价(?:假设)?(?:为|按)?每平方米(\d+(?:\.\d+)?)(万元|元)", text)
    if not actions or not quotes or not any("变更" in s or "增加" in s for _,s in actions):
        return False
    cap = re.search(r"(?:总限额|预算上限)(?:为)?(\d+(?:\.\d+)?)(万元|元)", text)
    limit = _num(cap[1])*(10000 if cap[2]=="万元" else 1) if cap else None
    for n,action in actions:
        idx = count(n)-1
        if not 0<=idx<len(units):
            warnings.append(f"第{n}段未匹配。")
            continue
        row = units[idx]
        length = _num(row["长度m"])
        sides = action.split("变更为")
        for i,side in enumerate(sides):
            matches = [(label,_num(raw)*(10000 if currency=="万元" else 1))
                       for label,raw,currency in quotes if label in side]
            area_match = re.search(r"(\d+(?:\.\d+)?)平方米", side)
            area = _num(area_match[1]) if area_match else None
            rate = matches[0][1] if len(matches)==1 else None
            label = matches[0][0] if len(matches)==1 else side
            amount = rate*area if area is not None and rate is not None else None
            coefficient = length*rate if rate is not None and area is None else None
            role = "原项" if len(sides)>1 and not i else "申请项"
            out.append(dict(核查项="变更分项",来源=row.get("行号"),项目=label,类别=role,长度米=length,
                            单价元每平方米=rate,申请面积平方米=area,每米宽费用元=coefficient,费用元=amount,
                            独占额度面积上限平方米=limit/rate if limit and rate else None))
            value = f"{_fmt(amount)}元" if amount is not None else f"每米宽{_fmt(coefficient)}元" if coefficient is not None else "缺报价"
            notes.append(f"第{n}段{role}{label}，{value}。")
    warnings.append("按原表顺序配段，原项与申请项不叠加。独占额度上限不能同时使用，需核实净宽、病害范围和结构依据后再定工程量。")
    return True
