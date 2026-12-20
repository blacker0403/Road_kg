"""One price basis per alternative and one observation anchor per trajectory."""
from __future__ import annotations

from decimal import Decimal
import re

from .diagnosis import _score, _year
from .worksheet import _num, _fmt

_N = r"\d+(?:\.\d+)?"
_SIGNED = rf"[-−负]?{_N}"
_PERIOD = re.compile(r"(?<![\d.+\-])([0-9]+)\s*年\s*分析期|分析期(?:改为|为|调整为)\s*([0-9]+)\s*年")
_QUOTE = re.compile(rf"每公里(?:单价|造价)?(?:为|约)?({_SIGNED})(万元|元)(?![/每])|(?<![\d.])({_SIGNED})(万元|元)/公里")
_TAIL = re.compile(r"(?:的?(?:初始投入|初始投资|综合单价|单价|造价|投入|费用))?(?:约为|改为|调整为|为|是|约)?$")
_RATES = re.compile(rf"(?:每年|年均)(?:自然)?(?:衰减|下降)?(?:约|为|改为|调整为)?({_SIGNED})个?(点|分|%)(?!钟)")
_BASE = re.compile(rf"以(\d{{4}})年(PCI|PQI|RQI|RDI|PBI)({_N})?为基期")
_LIMIT = re.compile(rf"(?:(?:资金总额|预算|资金)上限(?:假设|为|改为)?每年|"
                    rf"(?:年度|每年)(?:可用)?(?:资金|预算)(?:总额)?(?:上限)?(?:为|假设|改为|调整为)?)({_SIGNED})(万元|元)(?![/每])")
_FIELDS = re.compile(r"PCI|PQI|RQI|RDI|PBI|SRI")


def _wan(value, unit):
    if value.startswith(("-", "−", "负")):
        return None
    return _num(value) / (10000 if unit == "元" else 1)


def _offers(text):
    prices = {}
    for turn in text.splitlines():
        current = {}
        for clause in re.split(r"[、，,；;。]", turn):
            quote = _QUOTE.search(clause)
            if not quote:
                continue
            prefix = re.split(r"假设|分别为|比较|[:：]", clause[:quote.start()])[-1]
            name = _TAIL.sub("", prefix).removeprefix("将").removeprefix("把")
            if not re.fullmatch(r"[一-龥A-Za-z0-9]{1,16}", name) or re.search("预算|上限|额度|资金", name):
                continue
            value = _wan(quote[1] or quote[3], quote[2] or quote[4])
            current[name] = value if current.get(name, value) == value else None
        prices.update(current)
    return prices


def _slopes(text, names, metric):
    rates = {}
    for turn in text.splitlines():
        current = {}
        inherited = False
        for clause in re.split(r"[、，,；;。]", turn):
            match = _RATES.search(clause)
            if not match:
                inherited = False
                continue
            prefix = clause[:match.start()]
            if "统一" in prefix and "衰减" in prefix:
                targets = names
            else:
                targets = [name for name in names if prefix.startswith(name)]
                if len(targets) != 1:
                    inherited = False
                    continue
            fields = set(_FIELDS.findall(prefix))
            explicit = "衰减" in clause or "下降" in clause
            if (fields and fields != {metric}) or not (explicit or inherited and re.fullmatch(
                    r"(?:后)?(?:假设|为)?", prefix[len(targets[0]):])):
                inherited = False
                continue
            inherited = True
            value = None if match[2] == "%" or match[1].startswith(("-", "−", "负")) else _num(match[1])
            for name in targets:
                current[name] = value if current.get(name, value) == value else None
        rates.update(current)
    return rates


def _origin(text, observations):
    # If a historical rebase is requested, never use a later observation as its origin.
    base = start = max(observations)
    anchors = _BASE.findall(text)
    stated = None
    metric = "PCI" if "PCI" in text else None
    for line in reversed(text.splitlines()):
        if _BASE.search(line):
            break
        if re.search(r"基期(?:改为|改回|调整为)\d{4}", line):
            return None
    if anchors:
        year, metric, claim = anchors[-1]
        base = int(year)
        stated = _num(claim) if claim else None
        targets = re.findall(r"推算到(\d{4})年", text)
        if targets:
            start = int(targets[-1])
    anchor = observations.get(base)
    if not anchor or not metric or _score(anchor, metric) is None or not 0 <= start-base <= 50:
        return None
    score = _num(anchor[metric])
    if stated is not None and score != stated:
        return None
    return base, start, metric, score


def compare_lifecycle(raw, units, out, notes, warnings):
    """Return whether the horizon comparison owns the quotes for this request."""
    if "分析期" not in raw or "公里" not in raw:
        return False
    text = re.sub(r"[ \t　]+", "", raw).replace("／", "/")
    offers = _offers(text)
    if len(offers) < 2:
        return False
    # Parse the period before removing spaces. A road identifier is not a digit prefix.
    periods = set()
    for line in raw.splitlines():
        if "分析期" in line and ("年" in line or "改为" in line or "调整为" in line):
            values = {a or b for a, b in _PERIOD.findall(line)}
            if values or re.search(r"分析期(?:改为|调整为)", line):
                periods = values
    period = next(iter(periods)) if len(periods) == 1 else ""
    if not period or len(period) > 2 or not 1 <= int(period) <= 50:
        warnings.append("分析期须明确为1到50个整年，未按路线编号或日历年推算。")
        return True
    years = int(period)
    names = list(offers)
    limits = set()
    for line in text.splitlines():
        current = {_wan(*pair) for pair in _LIMIT.findall(line)}
        if current:
            limits = current
    limit = next(iter(limits)) if len(limits) == 1 else None
    if limits and limit is None:
        warnings.append("年度额度为负或同轮冲突，未判断首年可承担性。")
    records = units[0] if len(units) == 1 else []
    observations = {_year(r): r for r in records}
    if not observations or None in observations or len(observations) != len(records):
        warnings.append("多段、同年多记录或基期不明，仅列各案每公里初始费用。")
        observations = {}
    length = None
    if observations:
        try:
            lengths = {_num(r.get("长度m")) for r in records}
            if len(lengths) == 1 and min(lengths) > 0 and all(
                    _num(r.get("终点m")) - _num(r.get("起点m")) == min(lengths) for r in records):
                length = min(lengths)
        except ValueError:
            pass
        if length is None:
            warnings.append("计价长度缺失、非正、与桩差冲突或跨年不一致。保留单价，不估项目总额。")
    origin = _origin(text, observations) if observations else None
    if not origin:
        warnings.append("指定基期、指标或数值未能与唯一原表记录配对，年末分值待核。")
    if any(value is None for value in offers.values()):
        warnings.append("报价为负或同轮同一方案报价冲突，相关方案金额待核。")
    rates = _slopes(text, names, origin[2]) if origin else {}
    natural = re.findall(rf"每年自然衰减({_N})个?(?:点|分)", text)
    common = set(rates.get(k) for k in names)
    advance = _num(natural[-1]) if natural else next(iter(common)) if len(common) == 1 else None
    totals = {}
    for label, price in offers.items():
        cost = price * length / 1000 if price is not None and length is not None else None
        remaining = limit-cost if limit is not None and cost is not None else None
        row = dict(方案=label, 每公里初投万元=price, 计价长度米=length, 初始费用万元=cost,
                   简单年均万元=cost/years if cost is not None else None, 年度上限万元=limit,
                   首年余额万元=remaining, 首年可承担=remaining >= 0 if remaining is not None else None)
        if cost is not None:
            state = "" if remaining is None else (f"，首年余{_fmt(remaining)}万元" if remaining >= 0 else f"，首年超限{_fmt(-remaining)}万元")
            notes.append(f"{label}初始费用{_fmt(cost)}万元，按{years}年简单摊算每年{_fmt(round(cost/years, 4))}万元{state}。")
        if not origin:
            out.append(dict(核查项="假设初始费用", 来源="委托假设", **row))
            continue
        base, start, metric, score = origin
        begin = score if start == base else max(Decimal(0), score-advance*(start-base)) if advance is not None else None
        rate = rates.get(label)
        if rate is None or begin is None:
            warnings.append(f"{label}的{metric}年降幅或基期至实施年的递推方式待核，未代入其他方案的参数。")
        for t in range(years+1):
            value = begin if t == 0 else max(Decimal(0), begin-rate*t) if begin is not None and rate is not None else None
            out.append(dict(核查项="假设年度递推", 来源=str(observations[base].get("行号", "原表基期")),
                            指标=metric, 基期年=base, 基期分=score, 实施年=start, 实施起点分=begin,
                            实施前年衰减分=advance if start != base else None, 年衰减分=rate, 分析年=t, 推演年=start+t,
                            推演分=value, 当期初投万元=cost if not t else 0,
                            同年原表分=_score(observations.get(start+t, {}), metric), **row))
        if value is not None:
            notes.append(f"{start}年假设起点{_fmt(begin)}分，{label}期末{metric}为{_fmt(value)}分。")
            if cost is not None:
                totals[label] = (cost, value, remaining)
    if len(totals) == len(offers):
        feasible = [k for k, (_, _, left) in totals.items() if left is None or left >= 0]
        if len(offers) == 2:
            (a, b) = names
            notes.append(f"{b}相对{a}初始费用差{_fmt(totals[b][0]-totals[a][0])}万元，期末分差{_fmt(totals[b][1]-totals[a][1])}分。")
        if len(feasible) == 1:
            notes.append(f"先核安全与结构适用性。按首年额度仅{feasible[0]}可承担，其他方案须重核范围或另筹资金。")
        elif feasible and not (limits and limit is None):
            cheapest = min(totals[k][0] for k in feasible)
            best = max(totals[k][1] for k in feasible)
            low = "、".join(k for k in feasible if totals[k][0] == cheapest)
            high = "、".join(k for k in feasible if totals[k][1] == best)
            notes.append(f"先核安全与结构适用性，{'再排除首年超限项，' if limit is not None else '预算待核，'}节省初投优先看{low}，保期末性能优先看{high}。")
        elif not feasible:
            notes.append("初投均超年度额度，暂不推荐整段实施。")
    if "SRI" in text and records and _score(records[-1], "SRI") is None:
        warnings.append("缺抗滑实测，先核SRI及适用限值，PCI不能替代安全判定。")
    warnings.append("按实施起点减年降幅乘分析年数逐年推算，最低取零。初投只计一次，年均仅作摊算。未计复养、折现和残值，不能作为全寿命现值。")
    return True
