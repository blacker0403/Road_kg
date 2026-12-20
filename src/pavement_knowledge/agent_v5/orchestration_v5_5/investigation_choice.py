"""Compare diagnosis with immediate repair under explicit, reversible assumptions."""
from __future__ import annotations

from collections import defaultdict
import re

from .diagnosis import _basis, _year
from .worksheet import _fmt, _num

_ROLE = re.compile(r"(专项调查|调查|周期性中修|中修)(?:方案)?(?:的)?[：:]?")
_FIELD = re.compile(r"(?:假设|预计|预期)?(总费用|费用|费|工期|可?(?:延长)?(?:使用)?寿命|可?延寿|使用年限|可使用|可维持)(.*)")
_VALUE = re.compile(r"(?:为约|为|约为|约|按|假设)?(\d+(?:\.\d+)?)(万元|元|天|年)")
_EDIT = re.compile(r"(?:改为|调整为|修正为|更正为|改成)")
_UNITS = {"费用": ("元", "万元"), "工期": ("天",), "寿命": ("年",)}


def _assumptions(text):
    """Scope trailing fields to the named option only within a clause group."""
    values = defaultdict(set)
    edited = set()
    groups = ((turn, group) for turn, line in enumerate(text.splitlines())
              for group in re.split(r"[；;。]", line))
    for turn, group in groups:
        owner = None
        for part in re.split(r"[、，,]", group):
            roles = list(_ROLE.finditer(part))
            if roles:
                role = roles[-1]
                owner = role[1][-2:]
                part = part[role.end():]
            match = _FIELD.fullmatch(part)
            if not match:
                if part:
                    owner = None
                continue
            name, raw = match.groups()
            field = "费用" if name.startswith(("费", "总费")) else "工期" if name == "工期" else "寿命"
            edit = _EDIT.match(raw)
            if not owner:
                if edit:
                    for key in list(values):
                        if key[1] == field:
                            values[key].add(None)
                continue
            slot = values[owner, field]
            if edit:
                # Replace earlier turns once. Contradictory revisions in this turn must coexist.
                key = turn, owner, field
                if key not in edited:
                    slot.clear()
                    edited.add(key)
                raw = raw[edit.end():]
            amount = _VALUE.fullmatch(raw)
            if not amount or amount[2] not in _UNITS[field]:
                slot.add(None)
            else:
                slot.add(_num(amount[1]) / (10000 if amount[2] == "元" else 1))
    return values


def _repeat_evidence(rows):
    # Tracking imports scenario_checks for formatting. Resolve its readers only at run time.
    from .decision_review import _addressable, _location
    from .tracking import _observed, _RAW

    sites = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if _addressable(row) and row.get("knowledge_kind") != "model_prediction":
            key = (row.get("项目ID"), row.get("project_id"), _location(row))
            sites[key][_year(row)].append(row)
    for years in sites.values():
        for damage in _RAW:
            by_basis = defaultdict(list)
            for year, entries in sorted(years.items()):
                row = entries[0]
                if len(entries) == 1 and row.get("行号") and (_observed(row, damage) or 0) > 0:
                    by_basis[_basis(row, damage)].append(f"{year}年行{row['行号']}")
            for sources in by_basis.values():
                if len(sources) >= 2:
                    yield f"{'、'.join(sources)}同址均记录{damage}，需核原列单位、病害位置和维修记录，不能据此认定修后复发。"


def compare_investigation(text, rows, out, notes, warnings):
    if "调查" not in text or "中修" not in text:
        return False
    values = _assumptions(text)
    if not all((role, "费用") in values or (role, "工期") in values for role in ("调查", "中修")):
        return False

    if "撤销对象待核" in text:
        warnings.append("撤销对象待核，请明确调查或中修的有效假设。")
        return True

    def read(role, field):
        slot = values.get((role, field), set())
        if len(slot) == 1 and None not in slot:
            return next(iter(slot))
        if slot or field != "寿命":
            warnings.append(f"{role}{field}缺失、单位待核或数值冲突，未代入。")
        return None

    survey, repair = (read(role, "费用") for role in ("调查", "中修"))
    survey_days, repair_days = (read(role, "工期") for role in ("调查", "中修"))
    life = read("中修", "寿命")
    for role, cost, days in (("专项调查", survey, survey_days), ("中修", repair, repair_days)):
        out.append(dict(核查项="假设费用工期", 来源="委托假设", 方案=role, 费用万元=cost, 工期天=days))
    both = survey + repair if None not in (survey, repair) else None
    serial = survey_days + repair_days if None not in (survey_days, repair_days) else None
    threshold = survey * 100 / repair if survey is not None and repair else None
    annual = repair / life if repair is not None and life else None
    out.append(dict(核查项="调查与中修取舍", 来源="委托假设", 调查后仍中修万元=both, 串行工期天=serial,
                    中修减调查万元=repair-survey if both is not None else None,
                    中修减调查天=repair_days-survey_days if serial is not None else None,
                    中修寿命年=life, 中修年均万元=annual, **{"盈亏平衡比例%": threshold}))
    evidence = list(_repeat_evidence(rows))
    notes.extend(evidence[:3])
    if len(evidence) > 3:
        notes.append(f"共{len(evidence)}组同址重复记录，仅列前三组。")
    if not evidence:
        notes.append("需按同桩、同向、同车道核对历年病害原表和修补时间，确认是否反复。")
    notes.append("若同址病害反复、病因未明且能安全等待，先调查排水、基层和既往修补范围，再定处治。"
                 "若已确认中修适用且调查不会改变方案，优先直接中修。存在紧急风险时先防护。")
    if both is not None:
        notes.append(f"中修减调查费用为{_fmt(repair-survey)}万元，调查后仍中修共{_fmt(both)}万元。")
    if serial is not None:
        notes.append(f"中修减调查工期为{_fmt(repair_days-survey_days)}天，调查后补做中修串行需{_fmt(serial)}天，另核进场和封道窗口。")
    if threshold is not None:
        notes.append(f"风险中性、仅计可避免的不必要中修支出时，盈亏平衡比例为调查费÷中修费"
                     f"（{_fmt(survey)}÷{_fmt(repair)}）≈{threshold:.2f}%。"
                     "预期可避免比例超过该值才有直接节支，实际比例待核。延误损失、替代处治和二次进场费应另计。")
        if threshold > 100:
            notes.append("即使完全避免中修也无法回本。")
    elif repair == 0:
        warnings.append("中修费为零，盈亏平衡比例无定义。")
    if annual is not None:
        notes.append(f"按假设{_fmt(life)}年计，中修初投不折现年均约{annual:.2f}万元。")
    elif life == 0:
        warnings.append("寿命为零，无法年均摊算。")
    warnings.append("调查仅提供诊断证据，本身不能延寿。中修实际效果仍需跟踪验证。")
    return True
