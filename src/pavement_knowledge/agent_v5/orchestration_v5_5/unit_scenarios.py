"""Compare user-quoted alternatives locally, in yuan. A ceiling never supplies a price."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

from .diagnosis import _score
from .itemized_costs import compare_itemized
from .defect_costs import price_defects
from .balance_options import balance_options
from .scenario_checks import _count, _groups, _result
from .scenario_quantities import _disjoint, _area, _lengths, _SYMMETRY, _DIRECTION_RATE
from .cost_scopes import intervals, restrict, ratio_of, dated_comparison, dated_costs, changes, structure_rates
from .worksheet import _fmt, _num, _replay

_N = r"\d+(?:\.\d+)?"
_DIM = r"平方米|百米|公里|延米|米"
_CHANGE = r"(?:改为|调整为|修正为|调至|提高到|降至|为|是|按|取)?"
_PRICE = re.compile(rf"(?:每({_DIM})(?:造价|单价)?)?{_CHANGE}约?({_N})(万元|元)(?:/({_DIM}))?")
_REPLACE = re.compile("改为|改成|调整为|调整至|调至|修正为|提高到|提高至|降至|变更为|更新为")
_NAME = re.compile(r"(?:方案|策略|安排)[甲乙丙丁戊己庚辛壬癸A-Z\d]")
_BUDGET = re.compile("预算|经费上限|资金上限|额度上限")
_LIFE = re.compile(rf"(?:(?:预期|预计|假设|设计)?(?:使用)?寿命|有效期|使用年限|维持年限){_CHANGE}约?({_N})(?:年?[至到~—-]({_N}))?年")
_RULE = re.compile(rf"(PCI|PQI|RQI|RDI|PBI|SRI)低于({_N})")
_SCALE = {"百米": 100, "公里": 1000, "米": 1, "延米": 1}
_ZERO = Decimal(0)


@dataclass(frozen=True)
class _Rate:
    yuan: Decimal
    unit: str

    def amount(self, length, area):
        if not self.unit:
            return self.yuan
        if self.unit == "平方米":
            return self.yuan * area if area is not None else None
        return self.yuan * length / _SCALE[self.unit] if length is not None else None


@dataclass
class _Plan:
    rate: _Rate | None = None
    life: tuple | None = None
    staged: bool = False
    exclusion: str = ""
    pavement: str = ""
    pieces: int = 1
    piece_length: Decimal | None = None


def _normalise(text):
    text = re.sub(r"[ \t　]", "", text).replace("／", "/")
    text = re.sub(r"m(?:²|\^?2)|㎡", "平方米", text, flags=re.I)
    text = re.sub("km|千米", "公里", text, flags=re.I)
    return re.sub(r"(?<=[\d/])m(?![a-z])", "米", text, flags=re.I).replace("/100米", "/百米").replace("每100米", "每百米")


def _measure(text, key, unit):
    values = re.findall(rf"(?:{key})(?:统一|均)?{_CHANGE}约?({_N})({unit})(?![方²])", text)
    if not values:
        return None
    value, dimension = values[-1]
    return _num(value) * (1000 if dimension == "公里" else 1)


def _named_comparison(text):
    """Keep explicitly named unpriced alternatives visible in a financial comparison."""
    if not re.search("年均(?:养护)?成本|费用效益|成本效益|使用年限", text):
        return {}
    names = []
    for group in re.findall(r"[（(]如([^（）()，。；\n]+)[）)]", text):
        names.extend(group.split("、"))
    for left, right in re.findall(r"([一-龥]{1,10})(?:与|和|及)([一-龥]{1,10})两种", text):
        names.extend((re.split("比较|针对|上的?|路线|方案为", left)[-1], right))
    return {name: _Plan() for name in names if name and len(name) <= 12}


def _label(prefix):
    named = _NAME.search(prefix)
    if named:
        return named[0]
    label = re.split(r"[:：]|假设|比较|分别为|改按|采用", prefix)[-1]
    label = re.sub(rf"(?:综合)?(?:单价|造价|费用|价格)?{_CHANGE}(?:大约|约)?$", "", label)
    return label if re.fullmatch(r"[一-龥A-Z]{1,14}", label) else ""


def _parameters(text):
    plans = _named_comparison(text)
    budget = test = None
    for turn in text.splitlines():
        current = ""
        for phrase in re.split(r"[，,；;。、]", turn):
            name = _NAME.search(phrase)
            if name:
                current = name[0]
            quote = _PRICE.search(phrase)
            if quote:
                prefix = phrase[:quote.start()]
                if prefix.endswith(("-", "−", "负")):
                    raise ValueError("报价或预算不能使用负数，需核对变更。")
                if change := _REPLACE.match(phrase, quote.end()):
                    revised = _PRICE.match(phrase, change.end())
                    if not revised or ((quote[1] or quote[4]) and not (revised[1] or revised[4])):
                        raise ValueError("变更后的报价或计价单位待核。")
                    prefix = prefix.removesuffix("从").removesuffix("由").removeprefix("将").removeprefix("把")
                    quote = revised
                if _PRICE.search(phrase, quote.end()) and (name or quote[1] or quote[4] or _BUDGET.search(prefix)):
                    raise ValueError("同一分句有多项报价，需明确各方案及变更关系。")
                before, raw, currency, after = quote.groups()
                if before and after or phrase[quote.end():].startswith(("/", "·", "⋅", "每年", "每月")):
                    raise ValueError("单价分母冲突或单位不支持，需核对计价口径。")
                rate = _Rate(_num(raw) * (10000 if currency == "万元" else 1), before or after or "")
                if _BUDGET.search(prefix):
                    budget = rate
                    continue
                if re.search("(?:检测|复测|补测)费", prefix) and not rate.unit:
                    test = rate.yuan
                    continue
                if not rate.unit and not (name and re.search("投入|造价|费用|成本|投资", prefix)):
                    continue
                label = _label(prefix) or current
                if not label and ("单价" in prefix or rate.unit=="平方米"):
                    label = "单项"
                if not label or label in {"上行", "下行", "桥梁段", "路基段", "隧道段"}:
                    continue
                current = label
                plan = plans.setdefault(current, _Plan())
                if plan.rate is not None and plan.rate!=rate:
                    # Replacing an established quote requires an affirmative assignment,
                    # not a second mention, comparison or disputed proposal.
                    action = prefix.partition(label)[2]
                    if action.startswith(("不改","不调","维持","保持")):
                        continue
                    if not (_REPLACE.search(action) or change or action in ("单价","单价为","报价为")):
                        raise ValueError("同一方案报价不唯一，未明确替换关系。")
                plan.rate = rate
                if "先" in prefix:
                    plan.staged = True
            condition = re.search(r"排除条件(?:为|改为|是|[:：])(.+)", phrase)
            if condition and current:
                plans.setdefault(current, _Plan()).exclusion = condition[1]
            if "次年" in phrase and current in plans and "余段" in phrase:
                plans[current].staged = True
            life = _LIFE.search(phrase)
            if life:
                label = _label(phrase[:life.start()]) or current
                if label in plans:
                    plans[label].life = (_num(life[1]), _num(life[2] or life[1]))
    scope = re.findall(r"(?:对|针对|适用于)(沥青|水泥(?:混凝土)?)路面", text)
    if len(set(scope)) == 1:
        for plan in plans.values():
            if plan.exclusion:
                plan.pavement = scope[0]
    # A whole-scope quote and an explicit quote per piece have distinct denominators.
    whole = re.search(rf"全段一次性[^。，；\n]{{0,20}}?(?:造价|费用|投入)约?({_N})(万元|元)", text)
    pieces = re.search(rf"分([一二两三四五六七八九十]|\d+)段各({_N})米[^。，；\n]{{0,20}}?各({_N})(万元|元)", text)
    if whole and pieces and not plans:
        plans["全段一次"] = _Plan(_Rate(_num(whole[1]) * (10000 if whole[2] == "万元" else 1), ""))
        plans["分段实施"] = _Plan(_Rate(_num(pieces[3]) * (10000 if pieces[4] == "万元" else 1), ""),
                                  pieces=_count(pieces[1]), piece_length=_num(pieces[2]))
    return plans, budget, test


def _exclude(plan, row):
    """Three-valued OR. A measured hit suffices, a missing term cannot clear a unit."""
    rule = plan.exclusion
    if plan.pavement:
        kind = str(row.get("路面", ""))
        if not kind.startswith(("沥青", "水泥")):
            return None, "路面类型待核"
        if not kind.startswith(plan.pavement):
            return True, "路面类型不符"
    if not rule:
        return False, "未指定"
    terms = rule.split("或")
    hits, unknown = [], []
    for term in terms:
        pair = _RULE.fullmatch(term)
        if not pair or _num(pair[2]) > 100:
            return None, "排除规则待核"
        score = _score(row, pair[1])
        if score is None:
            unknown.append(pair[1])
        elif Decimal(str(score)) < _num(pair[2]):
            hits.append(term)
    if hits:
        return True, "、".join(hits)
    if unknown:
        return None, "、".join(unknown) + "缺测或计分口径待核"
    return False, "未命中"


def _money(amount):
    return _fmt(amount / 10000) + "万元"


def _evaluate(label, plan, units, length, area, width, budget, test, annual, out, notes, warnings, ratio):
    rate = plan.rate
    ceiling = budget.amount(length, area) if budget else None
    item = dict(核查项="方案对照", 来源="委托假设", 方案=label, 全范围长度米=length, 全范围预算元=ceiling,
                单价元=rate.yuan if rate and rate.unit else None, 计价单位=rate.unit if rate else None,
                年均下界元=None, 年均上界元=None, 复测费元=test)
    # A quoted total area cannot be allocated to individual rows by their length alone.
    coverage = length
    pending = excluded = 0
    by_unit = rate and rate.unit and (rate.unit != "平方米" or width is not None)
    if units and (by_unit or plan.exclusion or (budget and budget.unit and not rate)):
        coverage = _ZERO
        for row in units:
            meters = _num(row["长度m"])
            size = meters * width * ratio if width else None
            hit, reason = _exclude(plan, row)
            pending += hit is None
            excluded += hit is True
            if hit is False:
                coverage += meters
            detail = dict(核查项="分段试算", 来源=str(row.get("行号", "待核")), 方案=label,
                          年份=row["年份"], 起点米=row["起点m"], 终点米=row["终点m"], 长度米=meters, 宽度米=width, 面积平方米=size,
                          路面=row.get("路面"), 排除条件=plan.exclusion, 排除命中=hit if plan.exclusion else None, 排除依据=reason,
                          费用元=rate.amount(meters, size) if by_unit and hit is False else None,
                          分段预算元=budget.amount(meters, size) if budget and budget.unit else None)
            for metric in ("PCI", "PQI", "RQI", *[k for k, _ in _RULE.findall(plan.exclusion)]):
                if metric in row:
                    detail[metric] = _score(row, metric)
            if detail["费用元"] is not None and plan.life and 0 < plan.life[0] <= plan.life[1]:
                low, high = plan.life
                detail.update(寿命下界年=low, 寿命上界年=high,
                              年均下界元=detail["费用元"]/high, 年均上界元=detail["费用元"]/low)
            out.append(detail)
    if plan.exclusion and not units:
        coverage = None
        warnings.append("缺逐段指标，无法确认排除条件和可覆盖范围。")
    if plan.exclusion and coverage != length:
        area = width * coverage * ratio if width and coverage is not None else None
    first = rate.amount(coverage, area) if rate else None
    if plan.piece_length is not None:
        first *= plan.pieces
        item.update(段数=plan.pieces, 每段米=plan.piece_length, 每段费用元=rate.yuan)
        notes.append(f"{plan.pieces}段各{_fmt(plan.piece_length)}米，每段{_money(rate.yuan)}。")
    if plan.exclusion and (not units or (not coverage and pending) or not by_unit):
        first = None
    if plan.staged:
        coverage = area = None
    if first is not None:
        first += test or 0
    total = None if plan.staged else first
    limit = budget.amount(coverage, area) if budget else None
    balance = limit - first if limit is not None and first is not None else None
    feasible = None if balance is None or pending or plan.staged or (plan.exclusion and not coverage) else balance >= 0
    item.update(计量比例=ratio, 每米宽费用元=coverage*rate.yuan*ratio if coverage and rate and rate.unit=="平方米" else None, 覆盖米=coverage, 面积平方米=area, 宽度米=width, 排除段数=excluded, 待核段数=pending,
                首期含复测元=None if plan.piece_length is not None and plan.pieces>1 else first,
                费用元=total, 同范围预算元=limit, 余额元=balance, 预算可行=feasible)
    if plan.piece_length is not None and plan.pieces>1:
        notes.append("分段报价按全部分段合计。首期实施段数与各段完工日期未定，分批占资及恢复起点逐段另核。")
    if annual or plan.life:
        if plan.life and 0 < plan.life[0] <= plan.life[1]:
            low, high = plan.life
            item.update(寿命下界年=low, 寿命上界年=high)
            if total is not None:
                item.update(年均下界元=total/high, 年均上界元=total/low)
                notes.append(f"{label}简单年均{total/high:.2f}至{total/low:.2f}元。")
        else:
            warnings.append(f"{label}缺有效寿命，不能由检测评分推定年限。")
    if not rate:
        warnings.append(f"{label}缺报价，不能判定费用或预算可行性。")
    elif first is None:
        if item["每米宽费用元"] is not None:
            notes.append(f"{label}每米计价宽度{_fmt(item['每米宽费用元'])}元。")
        warnings.append(f"{label}计价缺同口径工程量，面积单价需面积或长度与计价宽度。")
    else:
        notes.append(f"{label}{'首期' if plan.staged else '合计'}{_money(first)}。")
    if plan.staged:
        warnings.append(f"{label}次年余段投入未知，首期差额不能作为总节省额。")
    if plan.exclusion:
        notes.append(f"{label}排除{excluded}段、待核{pending}段。")
        if pending:
            warnings.append("待核段未计入已知覆盖量，需补齐指标或核对排除规则。")
    if feasible is not None:
        notes.append(f"同范围预算余{_money(balance)}。" if feasible else f"同范围超预算{_money(-balance)}。")
    out.append(item)
    return item


def _coverage_case(text, units, items, budget, test, out, notes):
    """Reserve the lower quote on every unit first, then test longer life by damage order."""
    if (len(items)!=2 or len(units)<2 or not budget or budget.unit or test is not None
            or not any(k in text for k in ("取舍","分段安排","混合","混搭","逐段选择"))
            or any(k in text for k in ("互斥","只能选一种","统一采用","全段同一"))
            or any(i["待核段数"] or i["排除段数"] or not i["计价单位"] or i["费用元"] is None
                   or not i.get("寿命下界年") for i in items)):
        return
    cheap, durable = sorted(items,key=lambda item:item["费用元"])
    if not (cheap["费用元"]<=budget.yuan<durable["费用元"] and
            cheap["寿命上界年"]<durable["寿命下界年"]):
        return
    if len({tuple(r.get(k) for k in ("路线","管理段","方向","车道","年份","路面")) for r in units})!=1:
        return
    rows = [r for r in out if r["核查项"]=="分段试算"]
    pairs = {(r["来源"],r["方案"]):r for r in rows}
    if len(pairs)!=2*len(units) or any(r.get("PCI") is None or r["费用元"] is None for r in rows):
        return
    base = [r for r in rows if r["方案"]==cheap["方案"]]
    if len(base)!=len(units) or sum(x["费用元"] for x in base)!=cheap["费用元"]:
        return
    spare=budget.yuan-cheap["费用元"]
    ordered = sorted(base,key=lambda r:(r["PCI"],r["起点米"]))
    chosen = []
    for row in ordered:
        alt=pairs[row["来源"],durable["方案"]]
        extra=alt["费用元"]-row["费用元"]
        if extra<=0:
            return
        upgrade=spare>=extra
        if upgrade:
            spare-=extra
        chosen.append((alt if upgrade else row,upgrade))
    if not any(flag for _,flag in chosen):
        return
    remaining=budget.yuan
    for row,upgrade in chosen:
        remaining-=row["费用元"]
        out.append({**row,"核查项":"全覆盖分段情景","累计余额元":remaining,
                    "条件依据":"在全覆盖后余款内延长假设寿命" if upgrade else "保留基础投入，换用长寿命档将超出剩余增量"})
    notes.append("若两种工法均适用且允许分段选择，先预留低价档全覆盖投入，再按PCI由低到高、同分按起桩依次试换长寿命档。"
                 f"此情景合计{_money(budget.yuan-remaining)}，余{_money(remaining)}。按表中分段年均成本和寿命复核，未推定工程效果。")


def _owned(out, notes, warnings):
    result = _result(out, notes, warnings)
    if result["applicable"]:
        result["evidence"]["owns_unit_costs"] = True
    return result


def analyze_unit_scenarios(question, rows, *, followups=(), instructions=""):
    """Isolate user assumptions from attachment text and from structured worksheet tools."""
    active = _replay(question, followups)
    text = _normalise(active)
    out, notes, warnings = [], [], []
    if not re.search(r"元/|每处|每延米|每米|每百米|每公里|每平方米|年均(?:养护)?成本|费用效益|(?:造价|投入)约?\d|互斥", text):
        return _result([], [], [])
    if re.search(r"预算单价|各路段长度均按|年分析期|每公里(?:造价)?约[\d.]+万元但有效期|总费用[\d.]+万元?|补测单价每公里", text):
        return _result([], [], [])
    try:
        directional = _DIRECTION_RATE.search(text)
        symmetric = _SYMMETRY.search(text)
        if any(len({str(r[k]) for r in rows if r.get(k)}) > 1 for k in ("项目ID", "project_id")):
            raise ValueError("不同项目不能共用工程量。")
        base = _normalise(question)
        if priced := price_defects(text,rows):
            return _owned(*priced)
        if uses := balance_options(text):
            return _owned(*uses, [])
        if comparison := compare_itemized(base, text[len(base):].splitlines()):
            return _owned(*comparison, [])
        spans = intervals(text)
        ratio = ratio_of(text)
        if structured := structure_rates(text):
            # Simple, whole-extract quotes already belong to quantify(). A
            # clipped scope or a converted unit must use this tool's quantities.
            if (not spans and ratio == 1 and "元/" not in text and "每平方米" not in text
                    and re.search(r"每(?:米|百米|公里)\d", text) and text == re.sub(r"[ \t　]", "", active)):
                return _result([], [], [])
            rows, _ = restrict(text, rows, spans)
            groups = _groups(rows)
            if not groups:
                return _owned([], [], ["缺少可按构造物绑定的计价行。"])
            if ratio != 1 and any(rate and not rate.per_area for rate in structured.values()):
                return _owned([], [], ["需明确计量比例如何分配到各构造物的长度。"])
            if _disjoint(groups, warnings):
                _lengths(text, groups, out, notes, warnings, structured=structured, ratio=ratio)
            return _owned(out, notes, warnings)
        if "第" in text and ("变更为" in text or "申请增加" in text):
            groups = _groups(rows)
            if groups and not _disjoint(groups, warnings):
                return _owned([], [], warnings)
            if changes(text, [g[-1] for g in groups], _count, out, notes, warnings):
                return _owned(out, notes, warnings)
        if (directional or symmetric) and "元/平方米" in text:
            rows, _ = restrict(text, rows, spans[:1])
            groups = _groups(rows)
            if not groups or not _disjoint(groups, warnings):
                return _owned([], [], warnings or ["缺方向计价行。"])
            _area(text, groups, out, notes, warnings, ratio=ratio)
            return _owned(out,notes,warnings)
        timed = dated_comparison(text)
        plans, budget, test = ({}, None, None) if timed else _parameters(text)
        if not timed and len(plans)<2 and not any(
                p.rate and (p.rate.unit=="平方米" or spans or ratio!=1) for p in plans.values()):
            return _result([], [], [])
        rows, span_length = restrict(text, rows, spans[-1:] if timed else spans)
        groups = _groups(rows)
        if groups and not _disjoint(groups, warnings):
            return _owned([], [], warnings)
        units = [g[-1] for g in groups]
        dimensions = {}
        common_widths = []
        for clause in re.split(r"[，,。；;\n]",text):
            width = _measure(clause,"宽度|净宽|路面宽","米")
            if width is None:
                continue
            if width <= 0:
                raise ValueError("方案宽度须为正。")
            if described := _NAME.search(clause):
                dimensions[described[0]]=width
            else:
                common_widths.append(width)
        width = common_widths[-1] if common_widths else None
        area = _measure(text, "面积", "平方米")
        length = _measure(text, "总长|全长|长度", "公里|米")
        if dimensions and (area is not None or timed or not dimensions.keys()<=plans.keys()):
            raise ValueError("分方案宽度未与面积或年份唯一配对。")
        if span_length is not None:
            if length is not None and length != span_length and not timed:
                raise ValueError("声明长度与计价区间不一致。")
            length = span_length
        if units:
            observed = sum(_num(r["长度m"]) for r in units)
            if length is not None and observed != length:
                raise ValueError("委托长度与去重后的检测范围不一致，需明确计价范围。")
            length = observed
        if width is not None and length is not None:
            if not width or area is not None and area != width * length:
                raise ValueError("宽度无效或计价面积与长度乘宽度不一致，需核对工程量。")
            area = width * length
        if ratio!=1 and (timed or any(p.rate and p.rate.unit!="平方米" for p in plans.values())):
            raise ValueError("计量比例需明确绑定面积或长度，未跨单位套用。")
        if area is not None:
            area *= ratio
        if timed and dated_costs(text, _PRICE, spans, length, area, budget, out, notes, warnings):
            return _owned(out, notes, warnings)
        if not plans:
            return _result([], [], [])
        for plan in plans.values():
            if plan.piece_length is not None and (plan.pieces < 1 or plan.piece_length * plan.pieces != length):
                raise ValueError("分段长度合计与全段范围未配对，不能直接比价。")
        notes.append("按委托假设逐案试算，" + ("互斥方案只选一项。" if "互斥" in text else "同一范围各档费用不叠加。"))
        if units:
            notes.append(f"同一单元取最新记录一次，共{_fmt(length)}米。")
        if budget and (cap := budget.amount(length, area)) is not None:
            notes.append(f"全范围预算上限{_money(cap)}，不作报价。")
        annual = bool(re.search("年均(?:养护)?成本|寿命|使用年限|有效期", text))
        if annual:
            notes.append("简单年均成本按同范围总费用除以假设寿命，未折现。")
        if test is not None:
            notes.append(f"先检测再决策时，各方案首期仅加一次复测费{_money(test)}。")
            notes.append("若无紧急风险且窗口允许，先检测定位薄弱段再定范围；有即时风险时先现场核查。")
        items=[]
        for k,p in plans.items():
            w=dimensions.get(k,width)
            measured=length*w*ratio if k in dimensions and length is not None else area
            items.append(_evaluate(k,p,units,length,measured,w,budget,test,annual,out,notes,warnings,ratio))
        base = items[0]
        _coverage_case(text, units, items, budget, test, out, notes)
        for item in items:
            comparable = all(not r["排除段数"] and not r["待核段数"] for r in (item, base))
            if item["覆盖米"] is not None and base["覆盖米"] is not None:
                comparable &= item["覆盖米"] == base["覆盖米"]
            if "平方米" in (item["计价单位"], base["计价单位"]):
                comparable &= item["面积平方米"] == base["面积平方米"]
            if not comparable and item is not base:
                warnings.append("覆盖范围、计价面积或排除条件未配齐，保留各项费用，不作差额优选。")
            for key, delta in (("首期含复测元", "首期较首项差额元"), ("费用元", "较首项差额元")):
                item[delta] = item[key] - base[key] if comparable and item[key] is not None and base[key] is not None else None
            if item is not base and item["较首项差额元"] is not None:
                notes.append(f"{item['方案']}较{base['方案']}总费用差额{_money(item['较首项差额元'])}。")
            elif item is not base and item["首期较首项差额元"] is not None:
                notes.append(f"{item['方案']}较{base['方案']}首期差额{_money(item['首期较首项差额元'])}。")
        if (len(items) == 2 and items[1]["较首项差额元"] is not None
                and all(x["预算可行"] is True and x["覆盖米"] == length and x["费用元"] is not None for x in items)
                and items[1]["费用元"] != base["费用元"]):
            low, high = sorted(items, key=lambda x: x["费用元"])
            notes.append(f"若适用性和目标效果相同，优先{low['方案']}，较{high['方案']}节省{_money(high['费用元'] - low['费用元'])}。")
        if "分散" in text and "集中" in text:
            notes.append("分散投入可扩大覆盖，集中投入可优先核实低分段的深层处治需求，未给分配比例时按各档全覆盖列示。")
        if re.search("效果|效益|风险比较", text):
            warnings.append("缺同口径恢复量和持续时间，不能据费用差认定净效益。")
    except (ArithmeticError, KeyError, TypeError, ValueError) as exc:
        warnings.append(str(exc) if isinstance(exc, ValueError) and str(exc).endswith("。") else "计价范围或参数待核。")
    return _owned(out, notes, warnings)
