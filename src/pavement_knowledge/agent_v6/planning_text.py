"""Offline template commissions. Resolve local route names and parse explicit monetary ceilings."""
from collections import defaultdict
from decimal import Decimal
import re


class _PlanConfirmation(ValueError):
    """Only fixed, user-facing clarification messages may cross the workbench boundary."""


_ROUTE_CODE = re.compile(r"(?<![A-Z0-9_])([GSXYCZ]\s*\d{1,5}(?:[_-][A-Z0-9]+)*)(?![A-Z0-9_])", re.I)
_ROAD = re.compile(r"高速(?:公路)?|国道|省道")
_BASE = re.compile(r"基期|基准年|基年|起报年")
_YEAR = r"(?<![A-Za-z0-9])(?:19|20|21|22)\d{2}(?!\d)"
_RANGE = r"(?:或者|或|还是|至|到|[-~—–～/／])"


def _origin(text):
    # Remove route identifiers first. Four-digit amounts without a calendar
    # marker (e.g. 预算2000) are not survey years.
    text = _ROUTE_CODE.sub(" ", text)
    dates = set()
    marker = _BASE.search(text)
    for match in re.finditer(_YEAR, text):
        left, right = text[:match.start()].rstrip(), text[match.end():].lstrip()
        if (right.startswith("年") or re.match(r"(?:作为|为|的)?(?:" + _BASE.pattern + ")", right)
                or re.search(r"(?:" + _BASE.pattern + r")\s*(?:为|是|选|选择|取|[=:：])?$", left)):
            dates.add(int(match[0]))
    span = re.search(_YEAR + r"\s*年?\s*(?:" + _RANGE + r"|和|、)\s*" + _YEAR, text)
    if marker or dates:
        if span or len(dates) != 1 or not marker:
            raise _PlanConfirmation("请确认唯一的检测基期，例如“以2024年为基期”。")
        return dates.pop()
    return None


def _route_dictionary(route_ids, text):
    ids, aliases = {}, defaultdict(set)
    rows = list(route_ids or ())
    for row in rows:
        rid = row if isinstance(row, str) else row[0]
        ids[rid.upper()] = rid
        aliases[rid.upper().partition("_")[0]].add(rid)
    # Older callers pass only mounted IDs. Resolve only IDs actually present
    # in this project, never a name from an unrelated project.
    if (_ROAD.search(text) and any("_" in key for key in ids)
            and all(isinstance(row, str) for row in rows)):
        from ..agent_v5 import mounted_database
        from ..agent_v5.planning_inputs import _mounted_aliases
        rows.extend(row for row in _mounted_aliases(mounted_database()) if row[0].upper() in ids)
    for row in rows:
        if isinstance(row, str):
            if not _ROUTE_CODE.fullmatch(row):
                aliases[row.upper()].add(row)
            continue
        rid, *labels = row
        for label in labels:
            if not label:
                continue
            label = re.sub(r"\s+", "", str(label)).upper()
            if label != rid.upper():
                aliases[label].add(rid)
            # Display names can include a code in parentheses or a suffix.
            short = _ROAD.sub("", _ROUTE_CODE.sub("", label)).strip("·-—()（）")
            if len(short) >= 2:
                aliases[short].add(rid)
    return ids, aliases


def _planning_scope(text, route_ids):
    origin = _origin(text)
    scope = {"as_of_year": origin} if origin is not None else {}
    ids, aliases = _route_dictionary(route_ids, text)
    all_routes = any(word in text for word in ("全路网", "全网", "全部路段", "所有路段", "全路段", "全部路线"))
    codes = {re.sub(r"\s", "", m[1]).upper() for m in _ROUTE_CODE.finditer(text)}
    matches = set()
    for code in codes:
        choices = {ids[code]} if code in ids else aliases.get(code, set())
        if route_ids is None:
            choices = {code}
        if len(choices) != 1:
            raise _PlanConfirmation("请确认项目内唯一的路线编号，存在多个管理区段时请注明完整编号。")
        matches.update(choices)
    remaining = re.sub(_ROUTE_CODE.pattern + r"\s*(?:高速(?:公路)?|国道|省道)?", " ", text.upper())
    for name in sorted(aliases, key=len, reverse=True):
        if not name or name not in remaining or _ROUTE_CODE.fullmatch(name):
            continue
        token = re.escape(name)
        if name.isascii():
            token = r"(?<![A-Z0-9_])" + token + r"(?![A-Z0-9_])"
        remaining, count = re.subn(token + r"\s*(?:高速(?:公路)?|国道|省道)?", " ", remaining)
        if count:
            matches.update(aliases[name])
    if len(matches) > 1 or matches and all_routes or _ROAD.search(remaining):
        raise _PlanConfirmation("请确认一条项目内唯一的规划路线及其编号。")
    if matches:
        scope["route"] = matches.pop()
    elif all_routes:
        scope["all_segments"] = True
    elif re.search(r"只为|仅为|只对|仅对|仅限|路线|线路", text):
        raise _PlanConfirmation("请确认需要规划的路线编号。")
    return scope


_ANNUAL = re.compile(r"每年|年度|年均|按年|逐年(?=预算|资金|投资|投入|经费|上限|不超过)|年预算")
_TOTAL = re.compile(r"总预算|总额|总投资|总经费|总资金|总上限|合计|共计|总计|累计|全期")
_CUE = re.compile(r"预算|资金|投资|投入|经费|额度|上限|不超过")
_WAIVER = re.compile(r"(?:不设|取消|不限|无)(年度|每年|总|全期)?(?:预算|资金|投资|经费|额度)?(?:上限|限制)?")
_DIGITS = {ch: i for i, ch in enumerate("零一二三四五六七八九")} | {"两": 2, "〇": 0}
_SMALL = {"十": 10, "百": 100, "千": 1000}
_CN = "零〇一二两三四五六七八九十百千点"
_NUMBER = rf"(?:\d{{1,3}}(?:,\d{{3}})+(?!\d)|\d+)(?:\.\d+)?|[{_CN}]+"
_MONEY = re.compile(rf"([¥￥]?)\s*([+-]?(?:{_NUMBER}))\s*(亿元?|万元?|元)?")
_AMOUNT_PREFIX = re.compile(r"(?:预算|投资|投入|经费|资金|额度|上限|每年|不超过|共计|合计|总额)"
                            r"\s*(?:(?:不超过|不得超过|至多|上限|控制在|不高于|为|是|约|≤|<=|[=:：])\s*)*$")
_CLARIFY = "请确认一个明确的预算金额，并注明每年上限或规划期总额。"


def _amount(raw):
    if raw.lstrip("+-")[0].isdecimal():
        return Decimal(raw.replace(",", ""))
    whole, point, fraction = raw.partition("点")
    if (not whole or point and not fraction or any(ch not in _DIGITS for ch in fraction)
            or any(ch not in _DIGITS and ch not in _SMALL for ch in whole)):
        raise _PlanConfirmation(_CLARIFY)
    if all(ch in _DIGITS for ch in whole):
        total = int("".join(str(_DIGITS[ch]) for ch in whole))
    else:
        total, previous, digit = 0, 10000, None
        for ch in whole:
            if ch in _DIGITS:
                if digit:
                    raise _PlanConfirmation(_CLARIFY)
                digit = _DIGITS[ch]
            else:
                place = _SMALL[ch]
                if place >= previous or digit is None and (total or place != 10):
                    raise _PlanConfirmation(_CLARIFY)
                total += (digit if digit is not None else 1) * place
                previous, digit = place, None
        total += digit or 0
    return Decimal(str(total) + "." + "".join(str(_DIGITS[ch]) for ch in fraction))


def budget_controls(text):
    """Parse each ceiling once. None explicitly revokes a prior ceiling, omission inherits it."""
    annual, total = "annual_budget_yuan", "budget_yuan"
    args = {}

    def waive(match):
        if not match[1] and not _CUE.search(match[0]):
            return match[0]
        keys = ((annual,) if match[1] in ("年度", "每年") else (total,) if match[1] else (annual, total))
        for key in keys:
            args[key] = None
        return " "

    text = _WAIVER.sub(waive, text)
    if re.search(r"改为\s*(?:总预算|总额|全期)", text):
        args[annual] = None
    if re.search(r"改为\s*(?:年度|每年|年均)", text):
        args[total] = None
    # Remove durations and dates before scanning for amounts or annual cadence.
    text = re.sub(rf"(?:\d+|[{_CN}]+)\s*年", " ", text)
    if (_ANNUAL.search(text) and _TOTAL.search(text)
            and re.search(_RANGE + r"\s*(?:按年|每年|年度|全期|总)", text)):
        raise _PlanConfirmation(_CLARIFY)
    cadence = None
    for clause in re.split(r"[，。；;]|,(?!\d{3}(?:\D|$))", text):
        if not clause.strip():
            continue
        if (_CUE.search(clause) or re.search(r"[万亿元¥￥]", clause)) and re.search(
                rf"(?:{_NUMBER})\s*(?:亿元?|万元?|元)?\s*{_RANGE}\s*[¥￥]?\s*(?:{_NUMBER})", clause):
            raise _PlanConfirmation(_CLARIFY)
        previous = 0
        for match in _MONEY.finditer(clause):
            currency, raw, unit = match.groups()
            before = clause[previous:match.start()].rstrip()
            after = clause[match.end():].lstrip()
            if after.startswith(("%", "％")) or not (currency or unit or _AMOUNT_PREFIX.search(before)):
                continue
            if (not unit and after and re.match(r"[A-Za-z0-9.几多余来千百十万亿]", after)
                    or unit and re.match(r"[几多余来万亿]", after)
                    or before.endswith(("几", "数", "负"))):
                raise _PlanConfirmation(_CLARIFY)
            yearly = _ANNUAL.search(before) or re.match(r"[/／]年|每年", after)
            if yearly and _TOTAL.search(before):
                raise _PlanConfirmation(_CLARIFY)
            if yearly:
                cadence = annual
            elif _TOTAL.search(before):
                cadence = total
            key = cadence or total
            factor = {"万": 10000, "亿": 100000000}.get((unit or "")[:1], 1)
            value = float(_amount(raw) * factor)
            if args.get(key) is not None and args[key] != value:
                raise _PlanConfirmation(_CLARIFY)
            args[key] = value
            previous = match.end()
        if _CUE.search(clause) and not previous:
            # A request for a budget analysis is not itself an amount.
            if (re.search(r"[万亿元¥￥]|待定|若干|不详|未知|[A-Za-z]+$", clause)
                    or re.search(rf"(?:{_CUE.pattern})\s*(?:为|是|[=:：])", clause)
                    or _AMOUNT_PREFIX.search(clause) or "不超过" in clause):
                raise _PlanConfirmation(_CLARIFY)
            if _ANNUAL.search(clause):
                cadence = annual
            elif _TOTAL.search(clause):
                cadence = total
    return args
