"""Validate explicit, coextensive area quotations before comparing their totals."""
from __future__ import annotations

from decimal import Decimal
import re

from .cost_scopes import intervals, ratio_of
from .worksheet import _fmt

_NUMBER = r"\d+(?:\.\d+)?"
_HEADER = re.compile(r"(?:^|[。；;，,\n])(?:假设)?([一-龥A-Za-z0-9]{1,20}?)(?:假设|分项|分项假设)?(?:单价|报价|单价明细|分项明细)[:：]")
_AREA = re.compile(rf"(?<![\d.负−-])({_NUMBER})平方米")
_PRICE = re.compile(rf"([^元]*?)({_NUMBER})(万元|元)(/平方米)?")
_EDIT = re.compile("改为|调整为|修正为|变更为|更新为|调至")
_TOTALS = {"合计", "小计", "总计", "综合单价", "合计单价", "总价", "总费用", "总造价"}
_SPLIT = r"[、，,；;。\n]"


def _common_area(text, names):
    values = list(_AREA.finditer(text))
    if not values or len({Decimal(m[1]) for m in values}) != 1 or Decimal(values[0][1]) <= 0:
        raise ValueError("缺少唯一且为正的共同面积或两方案工程量不一致。")
    owners = set()
    common = False
    for m in values:
        prefix = re.split(_SPLIT, text[:m.start()])[-1]
        matches = [name for name in names if name in prefix]
        owners.update(matches)
        if not matches and re.search(r"(?:^面积|统一|共同|同一|相同|均为|两(?:个)?方案|各方案|总面积|工程量)", prefix):
            common = True
    if not common and owners != set(names):
        raise ValueError("单一方案面积不能代作共同工程量。")
    return Decimal(values[0][1])


def _quote(clause):
    match = _PRICE.fullmatch(clause)
    if not match or re.search(r"[负−+\-./~至到]$", match[1]):
        raise ValueError("分项报价或计价单位待核，未合计。")
    label, value, currency, unit = match.groups()
    if not _EDIT.search(label):
        label = re.sub(r"(?:为|是|[:：])$", "", label)
    return label, Decimal(value) * (10000 if currency == "万元" else 1), bool(unit)


def _verify(plans, checks, area):
    for name, items in plans.items():
        if not items:
            raise ValueError("缺少方案分项单价。")
        rate = sum(items.values())
        for per_area, value in checks.get(name, []):
            if value != (rate if per_area else rate * area):
                raise ValueError(f"{name}分项复算与声明{'合计单价' if per_area else '总价'}不一致，暂停比较。")


def _revise(turn, plans, area):
    checks = {}
    current = None
    changed = set()
    for clause in re.split(_SPLIT, turn):
        if _AREA.search(clause):
            if not re.fullmatch(rf"(?:将|把)?(?:统一|共同|两方案|各方案)?(?:面积|工程量)(?:{_EDIT.pattern}){_NUMBER}平方米", clause):
                raise ValueError("变更面积未明确适用于全部方案。")
            area = _common_area(clause, plans)
            continue
        if "元" not in clause:
            if _EDIT.search(clause) or "撤销对象待核" in clause:
                raise ValueError("分项变更缺少明确金额或单位。")
            continue
        target, value, unit = _quote(clause)
        target = target.removeprefix("将").removeprefix("把")
        hits = [k for k in plans if target.startswith(k)]
        if len(hits) == 1:
            current = hits[0]
            target = target[len(current):]
        if current and target in _TOTALS:
            checks.setdefault(current, []).append((unit, value))
            continue
        parts = _EDIT.split(target)
        if not current or len(parts) != 2 or parts[1] or not unit:
            raise ValueError("需明确变更的方案、分项和每平方米单价。")
        key = parts[0].removesuffix("单价")
        if key not in plans[current]:
            raise ValueError("未匹配到唯一计价分项。")
        if (current, key) in changed:
            raise ValueError("同一轮分项变更不唯一。")
        changed.add((current, key))
        plans[current][key] = value
    _verify(plans, checks, area)
    return area


def compare_itemized(base, turns):
    """Return None for other tools. Declared totals are checks, never addends."""
    headers = list(_HEADER.finditer(base))
    if len(headers) < 2 or "元/平方米" not in base:
        return None
    names = [m[1] for m in headers]
    if len(set(names)) != len(names) or "元" in base[:headers[0].start()]:
        raise ValueError("方案名称或报价归属不唯一。")
    area = _common_area(base, names)
    plans, checks = {}, {}
    for i, header in enumerate(headers):
        name = header[1]
        items = plans[name] = {}
        body = base[header.end():headers[i+1].start() if i+1 < len(headers) else None]
        for clause in re.split(_SPLIT, body):
            if "元" not in clause:
                if re.search(r"单价待|另计|未报价|待报价|未定", clause):
                    raise ValueError("存在未定价分项，暂停比较。")
                continue
            label, value, unit = _quote(clause)
            if label in _TOTALS:
                if unit and label in {"总价", "总费用", "总造价"}:
                    raise ValueError("总价不能使用单价单位。")
                checks.setdefault(name, []).append((unit, value))
            else:
                key = label.removesuffix("单价")
                if not unit or not key or key in items:
                    raise ValueError("分项名称重复、缺失或计价分母不一致。")
                items[key] = value
    _verify(plans, checks, area)
    for turn in turns:
        area = _revise(turn, plans, area)
    scope = "\n".join([base, *turns])
    spans = intervals(scope)
    if len(spans) > 1 or ratio_of(scope) != 1:
        raise ValueError("存在多个范围或计量比例，需明确各分项实际计价面积。")
    widths = {Decimal(x) for x in re.findall(rf"宽度?(?:为|按)?({_NUMBER})米", scope)}
    lengths = {Decimal(x) * (1000 if u == "公里" else 1)
               for x, u in re.findall(rf"(?:全长|总长|长度|共)(?:为)?({_NUMBER})(公里|米)", scope)}
    if spans:
        lengths.add(Decimal(spans[0][1] - spans[0][0]))
    if len(widths) > 1 or len(lengths) > 1 or any(x <= 0 for x in widths | lengths):
        raise ValueError("存在冲突的宽度或长度，需核计量范围。")
    if any(w * length != area for w in widths for length in lengths):
        raise ValueError("长度乘宽度与共同计价面积不符。")
    rows = []
    notes = [f"按委托假设，各方案同按{_fmt(area)}平方米计价，合计不重复计入。"]
    first = None
    for name, items in plans.items():
        for key, rate in items.items():
            rows.append(dict(核查项="分项合价", 方案=name, 分项=key, 面积平方米=area,
                             单价元每平方米=rate, 费用元=rate * area))
        rate = sum(items.values())
        total = rate * area
        if first is None:
            first = total
        rows.append(dict(核查项="方案对照", 方案=name, 面积平方米=area,
                         单价元每平方米=rate, 费用元=total, 较首项差额元=total-first))
        notes.append(f"{name}合计{_fmt(rate)}元/平方米，总价{_fmt(total)}元。")
        if name != names[0]:
            notes.append(f"较{names[0]}差额{_fmt(total-first)}元。")
    return rows, notes
