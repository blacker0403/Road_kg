"""Reference-year comparisons use authorized measurements and explicit user rules only."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import re

from .diagnosis import _basis, _score, _year
from .scenario_checks import _ID, _METRICS, _SPAN, _source, _value
from .tabular import _text
from .scope import _LANE, _DIRECTION

_BASE = r"(?:参照|基准|对照)(?:年份|年|期)?"
_YEAR = r"(?<!\d)((?:19|20|21)\d{2}|2200)年?"
_ASSIGN = re.compile(rf"{_YEAR}(?:的)?(?:{'|'.join(_METRICS)})?(?:值|评分)?(?:作为|为|作){_BASE}"
                     rf"|{_BASE}(?:为|是|选|采用|改为|改用|换成|调整为|更正为|设为|[:：]){_YEAR}")
_LIMIT = re.compile(r"(?:相对|与|较)?(?:参照年|基准年|对照年)(?:的)?绝对差(?:值)?"
                    r"(超过|大于|至少|不低于|达到|>=|>|≥)(\d+(?:\.\d+)?)分")
_HISTORY = re.compile("追溯|回溯|向前查|往前查|向前比较|往前比较")
_LOCATION = ("项目ID", "project_id", "路线", "管理段", "地区", "方向", "车道")


def _reference(text):
    anchor = None
    for line in text.splitlines():
        claims = list(_ASSIGN.finditer(line))
        years = {int(m[1] or m[2]) for m in claims}
        if not years:
            if anchor and re.search(r"(?:参照|基准)年(?:改为|调整为|更正为)|撤销对象待核", line):
                anchor = 0
            continue
        # A question about the result does not make an explicitly assigned
        # reference optional. Keep the qualifier local to the assignment.
        pending = any(re.search(r"(?:是否|可否|要不要|不要|不)以?$",line[:m.start()])
                      or re.match(r"(?:或|还是|或者)\d{4}年|[?？]",line[m.end():]) for m in claims)
        if len(years) != 1 or pending or re.search(r"等我确认|待确认后|确认后再|暂不计算", line):
            anchor = 0
        else:
            anchor = years.pop()
    return anchor


def _window(points, anchor, common, out, notes, warnings):
    years = range(anchor - 2, anchor + 1)
    missing = [str(y) for y in years if y not in points]
    row = dict(common, 核查项="三年窗口", 起年=anchor-2, 末年=anchor, 有效年数=3-len(missing),
               缺测或待核年="、".join(missing), 三年均值=None,
               来源=_source([points[y] for y in years if y in points]))
    if missing:
        warnings.append(f"{common['指标']}截至参照年的连续三年缺可比观测{row['缺测或待核年']}，未插值，不能以最近三条替代。")
    else:
        values = [_value(points[y], common["指标"]) for y in years]
        row["三年均值"] = (sum(values) / 3).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)
        notes.append(f"{common['指标']}按{anchor-2}至{anchor}年连续三次观测等权计算，均值{row['三年均值']}分。")
    out.append(row)


def _compare(group, metric, anchor, text, rule, out, notes, warnings):
    by_year = defaultdict(list)
    for r in group:
        by_year[_year(r)].append(r)
    base = by_year.get(anchor, [])
    if len(base) != 1 or _score(base[0], metric) is None or _value(base[0], metric) is None:
        warnings.append(f"{_source(group)}的{metric}在参照年{anchor}没有唯一有效观测，不改用其他年份。")
        return
    ref = base[0]
    common = {k: ref[k] for k in _ID + _SPAN if k in ref}
    common.update(指标=metric, 参照年=anchor, 参照来源=_source(base), 参照分=_value(ref, metric))
    points = {anchor: ref}
    for year, records in sorted(by_year.items()):
        if year == anchor:
            continue
        if len(records) > 1:
            warnings.append(f"{_source(records)}同址{year}年重复，未选择版本。")
            continue
        row = records[0]
        if (_basis(row, metric) != _basis(ref, metric) or _text(row.get("口径")) != _text(ref.get("口径"))
                or _score(row, metric) is None or _value(row, metric) is None):
            warnings.append(f"{_source(records)}的{metric}缺测、越界或口径不一致，未作差。")
            continue
        points[year] = row
        value = _value(row, metric)
        delta = value - common["参照分"]
        elapsed = year - anchor
        item = dict(common, 核查项="参照年对照", 来源=_source(records), 年份=year, 观测分=value,
                    本期减参照分=delta, 间隔年=abs(elapsed), 年均变化分=delta / elapsed, 突变候选=None)
        if rule:
            op, limit = rule
            hit = abs(delta) > limit if op in ("超过", "大于", ">") else abs(delta) >= limit
            item.update(绝对差分=abs(delta), 委托比较符=op, 委托阈值分=limit, 突变候选=hit)
        out.append(item)
    if len(points) == 1:
        warnings.append(f"{metric}只有参照年可用，缺同址可比观测。")
    if re.search("[三3]年(?:窗口|均值|平均|移动|趋势|滑动)", text):
        _window(points, anchor, common, out, notes, warnings)
    gaps = [str(y) for y in range(min(points), max(points)+1) if y not in points]
    if gaps:
        notes.append(f"{metric}缺可比年份{'、'.join(gaps)}，未插值。")


def compare_reference(text, rows, out, notes, warnings):
    text = text.upper()
    anchor = _reference(text)
    if anchor is None:
        return False
    if not anchor:
        warnings.append("参照年选择不明确，未按任一年作差。")
        return True
    metrics = [m for m in _METRICS if m in text] or [m for m in _METRICS if any(m in r for r in rows)]
    if not metrics:
        warnings.append("缺可核查的参照指标。")
        return True
    historical = bool(_HISTORY.search(text))
    directions = set(_DIRECTION.findall(text))
    lanes = set(_LANE.findall(text))
    groups = defaultdict(list)
    for row in rows:
        year = _year(row)
        if year is None:
            warnings.append(f"{_source([row])}年份待核。")
            continue
        if historical and year > anchor:
            continue
        start, end = (_value(row, k) for k in _SPAN)
        scope = tuple(_text(row.get(k)) for k in _LOCATION)
        if ((directions and scope[5] not in directions)
                or (lanes and scope[6].upper().removesuffix("车道") not in lanes)):
            warnings.append(f"{_source([row])}方向或车道与委托未匹配。")
            continue
        if not scope[2] or not scope[5] or start is None or end is None or start >= end:
            warnings.append(f"{_source([row])}缺路线、方向或有效桩号，未作跨年配对。")
            continue
        groups[scope, start, end].append(row)
    if not groups:
        warnings.append("指定参照范围内无可比记录。")
        return True
    notes.append(f"以{anchor}年为参照，分差为各期减参照，年均变化按时间正序除以实际年距，不代表逐年实测。")
    limits = set(_LIMIT.findall(text))
    rule = None
    if "突变" in text:
        if len(limits) == 1 and len(metrics) == 1:
            op, value = limits.pop()
            rule = op, Decimal(value)
            notes.append(f"仅按委托参照年绝对差{op}{value}分筛选候选，不能据此定位突变发生时间。")
        else:
            warnings.append("缺唯一适用于参照年绝对差的突变阈值及比较规则，仅列差值，不判定突变。")
    before = len(out)
    for group in groups.values():
        for metric in metrics:
            _compare(group, metric, anchor, text, rule, out, notes, warnings)
    pairs = [r for r in out[before:] if r["核查项"] == "参照年对照"]
    if pairs:
        notes.append(f"可比{len(pairs)}项。" + "".join(
            f"{p['来源']}的{p['指标']}在{p['年份']}年相对参照{p['本期减参照分']:+}分。" for p in pairs[:5]))
    return True
