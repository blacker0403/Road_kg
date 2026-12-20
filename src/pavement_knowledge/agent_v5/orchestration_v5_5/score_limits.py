"""A score limit is distinct from a measurement, a scenario rate or a policy authorization."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

_FIELD = r"(?:PQI|PCI|RQI|RDI|PBI|PSSI|SRI|PWI|MQI)"
_VALUE = r"(\d{1,3}(?:\.\d{1,8})?)(?![\d.%％])"
_OP = r"(不高于|低于或等于|小于等于|严格低于|低于|小于|<=|≤|<)"
_EXPLICIT = re.compile(r"("+_FIELD+r")(?:值|得分)?"+_OP+_VALUE)
_NAMED = re.compile(r"("+_FIELD+r")?(?:养护|决策|养护决策|触发)?阈值(?:统一为|采用|设为|调整为|改为|取|定为|为|是|[=:：])"+_VALUE)
_REACH = re.compile(r"("+_FIELD+r")(?:降至|降到|达到)"+_VALUE+r"分?(?:设为|作为|为)(?:风险|断崖|预警|干预|养护)?阈值")
_CLOSED = {"不高于","低于或等于","小于等于","<=","≤"}


@dataclass(frozen=True)
class ScoreLimit:
    value: Decimal
    inclusive: bool | None

    def test(self, value):
        return value < self.value or (self.inclusive and value == self.value)


def named_limit(text, metric, *, projection=False):
    """Replay numerical clauses. Ambiguous changes invalidate the old binding."""
    last = None
    comparison = None
    for line in text.upper().replace(" ", "").splitlines():
        if "撤销对象待核" in line:
            return None
        names = set(re.findall(_FIELD, line))
        values = set()
        addressed = not names or names=={metric} or metric+"阈值" in line
        if addressed:
            bounds = {op in _CLOSED for op in re.findall(_OP+r"(?:该|规定的?)?阈值",line)}
            if "不含等号" in line:
                bounds.add(False)
            elif "含等号" in line or "含等于" in line:
                bounds.add(True)
            if bounds:
                comparison = next(iter(bounds)) if len(bounds)==1 else None
                if last:
                    last = ScoreLimit(last.value,comparison)
        if projection:
            for field, number in _REACH.findall(line):
                if field == metric:
                    values.add(ScoreLimit(Decimal(number), True))
            for field, op, number in _EXPLICIT.findall(line):
                if field == metric:
                    values.add(ScoreLimit(Decimal(number), op in _CLOSED))
        for field, number in _NAMED.findall(line):
            if field and field != metric or not field and names - {metric}:
                continue
            values.add(ScoreLimit(Decimal(number), comparison))
        if values:
            last = next(iter(values)) if len(values)==1 else None
            comparison = last.inclusive if last else None
        elif addressed and "阈值" in line and any(w in line for w in ("改为","调整为","作废","取消","待定","上调","下调")):
            last = None
            comparison = None
    return last if last and 0<=last.value<=100 else None


def mark_crossings(text, metric, base, year, path, notes, warnings):
    """Inspect the annual path, including the base. Never extrapolate past its horizon."""
    if not any(k in text for k in ("触阈","触达","触及","阈值","首次低于","首次不高于")):
        return
    bound = named_limit(text,metric,projection=True)
    if bound is None or bound.inclusive is None:
        reason = "决策阈值未给出或不唯一" if bound is None else "阈值已给出，是否含等号待核"
        warning = f"{metric}{reason}。请明确按低于还是不高于多少分判断，暂不指定首次触达年份。"
        if warning not in warnings:
            warnings.append(warning)
        for item in path:
            item.update(触阈判定="判据待核",判据界值分=bound.value if bound else None)
        return
    rule = "≤" if bound.inclusive else "<"
    first = (year,base) if bound.test(base) else None
    for item in path:
        hit = bound.test(item["年末值"])
        if hit and first is None:
            first = item["年份"], item["年末值"]
        item.update(判据界值分=bound.value,触阈规则=rule,触阈判定="未触达" if not hit else
                    "本期首次触达" if item["年份"]==first[0] else "基期已满足" if first[0]==year else "已触达")
    for item in path:
        item.update(区间首次满足年=first[0] if first else None,首次满足分=first[1] if first else None)
    result = (f"基期{year}年已满足，不能判断此前首次年份" if first and first[0]==year else
              f"首次在{first[0]}年满足，年末{round(first[1],4):f}分" if first else
              f"截至{path[-1]['年份']}年仍未满足，不外推至窗口以外")
    notes.append(f"{path[0]['情景']}按{metric}{rule}{bound.value:f}分，{result}。")
