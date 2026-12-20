"""Bind a quote to a physical interval before computing its dated cash flows."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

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


def dated_costs(text, price, spans, length, area, budget, out, notes, warnings):
    """Group individual cash flows by plan and year. Never net different annual caps."""
    names = list(_EVENT.finditer(text))
    if len(names)<2 or not re.search(r"追加|日常养护年费用|每年日常养护|年度[^，,。；;]{0,12}预算", text):
        return False
    if not any(_YEAR.search(text[m.end():]) for m in names):
        return False
    active_spans = intervals(text[names[0].start():])
    if active_spans:
        if len(active_spans)!=1:
            raise ValueError("方案计价区间不同，需分别核对，不能直接作差。")
        a,b = active_spans[0]
        if spans and not all(c<=a<b<=d for c,d in spans):
            raise ValueError("方案区间超出委托范围。")
        length = Decimal(b-a)
        area = None
        notes.append(f"按各方案同范围{a}至{b}米、共{b-a}米试算。")
        if any(s != (a,b) for s in spans):
            warnings.append("其余区间未计，须确认其他方案是否也覆盖此范围。")
    events = defaultdict(list)
    recurring_by_plan = {}
    limits = {}
    for clause in re.split(r"[，,；;。\n]",text):
        dated = re.search(r"(\d{4})年(?:度)?(?:预防养护)?预算",clause)
        if dated and (matches := list(price.finditer(clause))):
            m=matches[-1]
            if m[1] or m[4]:
                raise ValueError("分年额度待核，年度限额不能按里程单价直接抵扣。")
            limits[int(dated[1])] = _num(m[2])*(10000 if m[3]=="万元" else 1)
    for i,match in enumerate(names):
        part = text[match.end():names[i+1].start() if i+1<len(names) else None]
        name = match[0]
        year = None
        for clause in re.split(r"[，,；;。\n]", part):
            years = _YEAR.findall(clause)
            if years:
                year = int(years[-1])
            if "预算" in clause:
                continue
            for quote in price.finditer(clause):
                before,raw,currency,after = quote.groups()
                unit = before or after
                if before and after or clause[quote.end():].startswith("/") or clause[:quote.start()].endswith(("-", "负","−")):
                    raise ValueError("分期单价或单位冲突，需核对。")
                yuan = _num(raw)*(10000 if currency=="万元" else 1)
                if unit:
                    qty = area if unit=="平方米" else length
                    if qty is None:
                        raise ValueError("分期单价缺少同口径工程量。")
                    yuan = yuan*qty/{"公里":1000,"百米":100}.get(unit,1)
                if re.search("年费用|每年日常养护", clause):
                    if name in recurring_by_plan and recurring_by_plan[name]!=yuan:
                        raise ValueError("同一路径的日常养护年费口径不唯一。")
                    recurring_by_plan[name] = yuan
                else:
                    events[name].append(CashFlow(name, year, yuan, "追加" in clause))
    if len(events)<2:
        raise ValueError("分期费用缺少可独立配对的方案。")
    if any(len(set(flows))!=len(flows) for flows in events.values()):
        raise ValueError("同方案同年存在重复费用，请核实是否独立发生。")
    if any(sum(not x.added for x in flows)!=1 for flows in events.values()):
        raise ValueError("同方案主费用未唯一绑定，需区分追加与变更。")
    base = None
    for index,(name, flows) in enumerate(events.items()):
        main = [x for x in flows if not x.added]
        recurring = recurring_by_plan.get(name)
        if len(recurring_by_plan)==1 and "日常养护年费用" in text and "每年日常养护" not in text:
            recurring = next(iter(recurring_by_plan.values()))
        annual = defaultdict(Decimal)
        for entry in flows:
            annual[entry.year] += entry.amount
        for year,amount in sorted(annual.items(),key=lambda p:p[0] or 0):
            cap = limits.get(year) if limits else (
                budget.amount(length,area) if budget and "年度" in text and year else None)
            balance = cap-amount if cap is not None else None
            out.append(dict(核查项="年度费用",来源="委托假设",方案=name,年份=year,费用元=amount,
                            年度预算元=cap,余额元=balance,追加费用元=sum(x.amount for x in flows if x.year==year and x.added)))
            notes.append(f"{name}{str(year)+'年' if year else '实施期'}{_fmt(amount)}元" +
                         (f"，年度余额{_fmt(balance)}元" if balance is not None else "")+"。")
        total = sum(annual.values()) if not recurring_by_plan else None
        if index==0:
            base=total
            base_main=main[0].amount
        difference=main[0].amount-base_main
        delta = total-base if base is not None and total is not None else None
        out.append(dict(核查项="累计费用",来源="委托假设",方案=name,覆盖米=length,一次费用元=main[0].amount,
                        日常年费用元=recurring,一次费用差额元=difference,费用元=total,较首项差额元=delta))
        if total is not None:
            notes.append(f"{name}累计{_fmt(total)}元。")
            if index:
                notes.append(f"较首项累计差额{_fmt(delta)}元。")
        elif recurring is None:
            notes.append(f"{name}已列一次性费用{_fmt(sum(annual.values()))}元，年费用是否另计待核。")
        else:
            notes.append(f"{name}累计为{_fmt(sum(annual.values()))}元加每年{_fmt(recurring)}元乘该路径计费年数。")
            if index:
                notes.append(f"较首项一次性费用差{_fmt(difference)}元，累计差还需分别计入各方案日常年费乘各自计费年数。")
    if recurring_by_plan:
        warnings.append("日常养护起算年、实施当年及实施后计费年数待核。")
    if limits:
        warnings.append("按明确的分年额度分别复核，未给额度的年度留空。")
    elif budget:
        warnings.append("年度额度按各年同额假设分别核对，追加费用是否共用该额度待核。")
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
