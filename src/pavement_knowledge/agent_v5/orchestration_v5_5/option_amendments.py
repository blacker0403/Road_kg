"""Bind time and incremental charges to the affected alternatives before ranking."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
import re

_FEE = re.compile(r"(协调|调度|进场|保通|管理|应急|运输|附加|额外)(?:费用?|成本|支出)")
_ADDED = re.compile(r"增加|新增|追加|另加|加收|另计|额外|增至|增收|需补|上升|提高|改为|更正为")
_CASH = re.compile(r"(?<![.\d负−-])(\d{1,12}(?:\.\d{1,8})?)(万元|万|元)(?![/／每美元\d])")
_SCALE = {"万元":10000,"万":10000,"元":1}
_DAYS = re.compile(r"(?:工期|窗口(?:期|时间|时长)?)(?:为|改为|调整为|缩短至|缩短到|缩减为|压缩为|延长至|仅剩|剩余|只剩|还有|共|仅|:|：)*(\d{1,5}(?:\.\d{1,6})?)天")
_CHANGE = re.compile(r"缩短|缩减|压缩|收紧|延长|缩窄|改为|调整为")
_UNCERTAIN = re.compile(r"约|待定|待核|暂估|预计|可能|不超过|至少|[\d万](?:元)?(?:至|到|[-—~～]|或|以上|以下)")


@dataclass
class Amendments:
    extra: dict[tuple[str,str], Decimal | None] = field(default_factory=dict)
    duration: dict[str, Decimal | None] = field(default_factory=dict)
    windows: dict[str, Decimal | None] = field(default_factory=dict)

    @property
    def constrained(self):
        return bool(self.windows)

    def bind(self, names, base, cap):
        """Compare a shared window only with the duration of the whole combination."""
        charges = [v for (code,_),v in self.extra.items() if code in names]
        unknown = None in charges
        subtotal = sum((v for v in charges if v is not None), Decimal(0))
        cost = None if unknown else base+subtotal
        constrained = any(k in self.windows for k in names)
        window = self.windows.get(names[0]) if len(names)==1 else None
        duration = self.duration.get(names[0]) if len(names)==1 else None
        margin = window-duration if window is not None and duration is not None else None
        reasons = []
        if unknown:
            reasons.append("增费待核")
        if constrained and margin is None:
            reasons.append("窗口待核")
        if margin is not None and margin<0:
            reasons.append("窗口超限")
        info = {}
        if charges or constrained:
            room = cap-base-subtotal
            info = dict(原资源=base, 增费待核=unknown, 已核增费小计=subtotal,
                        新增费用=subtotal if charges and not unknown else None,
                        可容增费上限=room if unknown and room>=0 else None,
                        窗口待核=constrained and margin is None, 可用窗口天=window,
                        方案工期天=duration, 窗口余量天=margin, 帕累托前沿=False)
        return cost,reasons,info


def _amount(clause, unit):
    values = _CASH.findall(clause)
    if len(values)!=1 or unit not in _SCALE or _UNCERTAIN.search(clause):
        return None
    value, given = values[0]
    return Decimal(value)*_SCALE[given]/_SCALE[unit]


def amendments(turns, codes, unit):
    """A later turn revises the named item only. Conflicts within a turn stay open."""
    state = Amendments()
    label = "|".join(re.escape(c) for c in sorted(codes,key=len,reverse=True) if c)
    names = re.compile(rf"(?:方案|选择|选|采用|安排)({label})(?![A-Z])|"
                       rf"(?<![A-Z])({label})(?=方案|安排|的?工期|的?窗口|的?{_FEE.pattern})")
    for turn in turns.splitlines():
        charges, durations, windows = (defaultdict(set) for _ in range(3))
        owners = set()
        for clause in re.split(r"[，,。；;]",re.sub(r"\s+","",turn)):
            ids = {m[1] or m[2] for m in names.finditer(clause)}
            if ids:
                owners = ids
            for field, group in (("窗口",windows),("工期",durations)):
                if field not in clause:
                    continue
                targets = (ids or codes) if field=="窗口" else owners
                if field=="窗口" and "恢复原" in clause:
                    for k in targets:
                        state.windows.pop(k,None)
                        windows.pop(k,None)
                    continue
                values = [Decimal(m[1]) for m in _DAYS.finditer(clause) if m[0].startswith(field)]
                if values or _CHANGE.search(clause):
                    valid = len(values)==1 and not _UNCERTAIN.search(clause)
                    for k in targets:
                        group[k].add(values[0] if valid and (field=="窗口" or len(targets)==1) else None)
            fees = set(_FEE.findall(clause))
            if not fees:
                continue
            keys = {(c,f) for c in owners or codes for f in fees}
            if not _ADDED.search(clause) and not keys.intersection(state.extra):
                continue
            value = _amount(clause,unit) if len(keys)==len(owners)==1 else None
            for key in keys:
                charges[key].add(value)
        for group,output in ((charges,state.extra),(durations,state.duration),(windows,state.windows)):
            for key,values in group.items():
                output[key] = next(iter(values)) if len(values)==1 else None
    return state
