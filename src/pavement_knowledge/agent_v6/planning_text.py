"""Offline template commissions. Resolve local route names and parse explicit monetary ceilings."""
from collections import defaultdict
from decimal import Decimal
import re


class _PlanConfirmation(ValueError):
    """Only fixed, user-facing clarification messages may cross the workbench boundary."""


class _PlanStartConfirmation(_PlanConfirmation):
    """A year within an existing plan is not automatically a new start year."""


_ROUTE_CODE = re.compile(r"(?<![A-Z0-9_])([GSXYCZ]\s*\d{1,5}(?:[_-][A-Z0-9]+)*)(?![A-Z0-9_])", re.I)
_ROAD = re.compile(r"高速(?:公路)?|国道|省道")
_BASE = re.compile(r"基期|基准年|基年|起报年")
_YEAR = r"(?<![A-Za-z0-9])(?:19|20|21|22)\d{2}(?!\d)"
_RANGE = r"(?:或者|或|还是|至|到|[-~—–～/／])"
_CALENDAR_SPAN = re.compile(rf"({_YEAR})\s*(?:年度?)?\s*(?:至|到|[-~—–～])\s*({_YEAR})(?:\s*年度?)?(?![万亿元])")
_CALENDAR_YEAR = re.compile(rf"({_YEAR})\s*年")


def _origin(text, origin=None):
    # Remove route identifiers first. Four-digit amounts without a calendar
    # marker (e.g. 预算2000) are not survey years.
    text = _ROUTE_CODE.sub(" ", text)
    # A demonstrative refers to the current origin. Explicit alternative dates
    # still go through the unambiguous survey-year check below.
    if origin is not None:
        text = re.sub(r"(?:同一|这个|该|上述|原)(?:检测)?(?:基年|基期)", " ", text)
    if _BASE.search(text):
        # Only a date attached to the survey label is a survey year. A
        # commission may also name the first target year or a planning span.
        prefix = rf"(?:{_BASE.pattern})\s*(?:为|是|选|选择|取|[=:：])?\s*"
        suffix = rf"\s*年?\s*(?:检测|实测)?(?:作为|为|的)?(?:{_BASE.pattern})"
        pair = rf"{_YEAR}\s*年?\s*(?:{_RANGE}|和|、)\s*{_YEAR}"
        dates = set(re.findall(prefix + rf"({_YEAR})", text)) | set(re.findall(rf"({_YEAR})" + suffix, text))
        if len(dates) != 1 or re.search(prefix + pair + "|" + pair + suffix, text):
            raise _PlanConfirmation("请确认唯一的检测基期，例如“以2024年为基期”。")
        origin = explicit = int(dates.pop())
    else:
        explicit = None
    if origin is not None:
        spans = list(_CALENDAR_SPAN.finditer(text))
        years = {int(m[1]) for m in _CALENDAR_YEAR.finditer(text)}
        if any(int(m[1]) != origin + 1 for m in spans) or (
                not spans and len(years) == 1 and not years.intersection((origin, origin + 1))
                and not _DATED_CAP.search(text)):
            if (not spans and len(years) == 1 and min(years) > origin + 1
                    and sum(bool(m[3]) for m in _MONEY.finditer(text)) >= 2):
                raise _PlanStartConfirmation(
                    "涉及规划期内的后续年度和多笔金额。请先选原方案，核对总额与分年上限后试排。"
                    "尚未改动任何版本。若要全新编制，请从检测基期的下一年起排。")
            raise _PlanConfirmation("请核对规划起始年，应为检测基期的下一年。")
    return explicit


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
            compact = re.sub(r"[_ ](?:[GSXYCZ]\d{1,5})$", "", label)
            short = _ROAD.sub("", _ROUTE_CODE.sub("", compact)).strip("·-—()（）_")
            if len(short) >= 2:
                aliases[short].add(rid)
    return ids, aliases


def section_directory(route_ids, names):
    """Normalize only project-supplied route codes and management labels."""
    from ..decision_v4_1.engineering import route_identity
    records = set()
    for rid, code, name in names:
        code, label = route_identity(rid, name, code if code != rid else None)
        records.add((rid, code, label))
    known = {row[0] for row in records}
    for rid in route_ids:
        if rid not in known:
            records.add((rid, *route_identity(rid)))
    return tuple(sorted(records))


def _alias_present(name, text):
    if not name or _ROUTE_CODE.fullmatch(name):
        return False
    if name.isascii():
        return re.search(r"(?<![A-Z0-9_])"+re.escape(name)+r"(?![A-Z0-9_])", text) is not None
    return name in text


def _section_name(rows, rid, text):
    labels = {label for route, _, label in rows if route == rid}
    selected = {label for label in labels if _alias_present(label.upper(), text.upper())}
    if len(selected) > 1:
        raise _PlanConfirmation("本次选择了多个管养分段，请按单个分段查询或选择整条路线。")
    if len(labels) > 1 and selected:
        return selected.pop()


_STAKE = re.compile(r"(?i)K\s*(\d{1,6})\s*\+\s*(\d{1,3}(?:\.\d{1,3})?)(?![.\d])")
_LANE = re.compile(r"(?<![A-Za-z0-9+])([a-zA-Z]|[1-9])\s*(?:车道|道)(?!路)|车道\s*([a-zA-Z]|[1-9])(?![A-Za-z0-9])")


def station_location(text):
    """Only parse explicit engineering coordinates. Never guess a default lane or length."""
    result = {}
    directions = {d for d in ("上行", "下行") if d in text}
    lanes = {(m[1] or m[2]).upper() for m in _LANE.finditer(text)}
    if len(directions) == 1:
        result["direction"] = directions.pop()
    if len(lanes) == 1:
        result["lane"] = lanes.pop()
    marks = [int(km)*1000+float(m) for km, m in _STAKE.findall(text)]
    if marks:
        if len(marks) > 2 or len(marks) == 2 and marks[1] <= marks[0]:
            raise _PlanConfirmation("请指定一个起点小于终点的桩号区间。")
        # Half-open spatial overlap with a point, at the database's millimetre resolution.
        result.update(start_m=marks[0], end_m=marks[-1] if len(marks) == 2 else round(marks[0]+.001, 3))
    return result


def query_location(text, route_ids):
    """Resolve a single local selection for measured and forecast queries."""
    ids, aliases = _route_dictionary(route_ids, text)
    text = text.upper()
    codes = {re.sub(r"\s", "", m[1]) for m in _ROUTE_CODE.finditer(text)}
    labels = {a for a in aliases if _alias_present(a, text)}
    matches = {rid for code in codes for rid in aliases.get(code, ())}
    named = {rid for name in labels for rid in aliases[name]}
    if codes and (any(code not in aliases for code in codes)
                  or any(not matches.intersection(aliases[name]) for name in labels)
                  or named and any(not named.intersection(aliases[code]) for code in codes)):
        raise _PlanConfirmation("路线编号与项目名称不匹配，请从项目概况选择路线和管养分段。")
    if named:
        matches = matches.intersection(named) if matches else named
    if len(matches) > 1:
        raise _PlanConfirmation("请注明一条路线的编号和管养分段，或查全网后按路线筛选。")
    scope = station_location(text)
    if matches:
        rid = matches.pop()
        scope["route"] = rid
        rows = section_directory(ids.values(), (r for r in route_ids if not isinstance(r, str)))
        if name := _section_name(rows, rid, text):
            scope["section"] = name
    elif not scope and any(label in text for label in ("全网","全部路线","全路段","所有路段","全部路段")):
        scope["all_segments"] = True
    return scope



def forecast_locations(text, route_ids):
    """Resolve enumerated route/branch comparisons to distinct geographic requests."""
    if "全网" in text and _STAKE.search(text) and "举例" in text:
        spot = query_location(text, route_ids)
        if spot.get("route"):
            return [{"all_segments": True}, selection_patch(spot)]
    try:
        return [selection_patch(query_location(text, route_ids))]
    except _PlanConfirmation:
        if _STAKE.search(text):
            raise
        locations = []
        for part in re.split(r"[、，,；;]|以及|和|与", text):
            match = query_location(part, route_ids)
            if match.get("route") and match not in locations:
                locations.append(match)
        if len(locations) < 2:
            raise
        return [selection_patch(item) for item in locations]


def selection_patch(scope):
    """A named line replaces the last geographic selection, without disturbing nonspatial controls."""
    from .schemas import SPATIAL

    if scope.get("route"):
        return dict.fromkeys(SPATIAL) | scope
    return scope


def _planning_scope(text, route_ids, *, origin=None):
    explicit = _origin(text, origin)
    scope = {"as_of_year": explicit} if explicit is not None else {}
    ids, aliases = _route_dictionary(route_ids, text)
    # Count named sections as well as codes. Two named branches can share one road code.
    named = {(r[0], r[-1]) for r in route_ids or () if not isinstance(r, str) and len(r)>1 and r[-1]}
    size = len(named) + len(set(ids.values()) - {key for key, _ in named})
    network = re.compile(r"(?:(?:这|共)?([0-9一二两三四五六七八九十百]+)条|全部|所有)高速(?:公路)?")
    for count in network.findall(text):
        if count and size and _amount(count) != size:
            raise _PlanConfirmation("所述路线数量与项目管养区段不一致，请确认范围。")
    all_routes = bool(network.search(text)) or any(word in text for word in (
        "全路网", "全网", "全部路段", "所有路段", "全路段", "全部路线"))
    text = network.sub(" ", text)
    codes = {re.sub(r"\s", "", m[1]).upper() for m in _ROUTE_CODE.finditer(text)}
    matches = set()
    for code in codes:
        choices = {ids[code]} if code in ids else aliases.get(code, set())
        if route_ids is None:
            choices = {code}
        if len(choices) > 1:
            labelled = {rid for name in aliases if name in text.upper() and not _ROUTE_CODE.fullmatch(name)
                        for rid in aliases[name] if rid in choices}
            choices = labelled or choices
        if len(choices) != 1:
            raise _PlanConfirmation("请确认项目内唯一的路线编号，存在多个管理区段时请注明完整编号。")
        matches.update(choices)
    explicit_codes = matches.copy()
    remaining = re.sub(_ROUTE_CODE.pattern + r"\s*(?:高速(?:公路)?|国道|省道)?", " ", text.upper())
    # A reference to a road class is not an additional named route.
    remaining = re.sub(r"高速公路(?=(?:技术)?等级|口径|标准|考虑|养护项目)", " ", remaining)
    remaining = re.sub(r"(?:按|为|是)高速公路(?=[，。、；,\s]|$)", " ", remaining)
    for name in sorted(aliases, key=len, reverse=True):
        if not name or name not in remaining or _ROUTE_CODE.fullmatch(name):
            continue
        token = re.escape(name)
        if name.isascii():
            token = r"(?<![A-Z0-9_])" + token + r"(?![A-Z0-9_])"
        remaining, count = re.subn(token + r"\s*(?:高速(?:公路)?|国道|省道)?", " ", remaining)
        if count:
            matches.update((aliases[name] & explicit_codes) or aliases[name])
    if len(matches) > 1 or matches and all_routes or _ROAD.search(remaining):
        raise _PlanConfirmation("请确认一条项目内唯一的规划路线及其编号。")
    if matches:
        scope["route"] = matches.pop()
        # A single code can contain two separately named management sections.
        directory = section_directory(ids.values(), (r for r in route_ids or () if not isinstance(r, str)))
        if name := _section_name(directory, scope["route"], text):
            scope["section"] = name
    elif all_routes:
        scope["all_segments"] = True
    elif re.search(r"只为|仅为|只对|仅对|仅限|路线|线路", text):
        raise _PlanConfirmation("请确认需要规划的路线编号。")
    return scope


_ANNUAL = re.compile(r"每年|各年|年度|年均|按年|逐年(?=预算|资金|投资|投入|经费|上限|不超过)|年预算")
_TOTAL = re.compile(r"总预算|总额|总投资|总经费|总资金|总上限|合计|共计?|总计|累计|全期")
_CUE = re.compile(r"预算|资金|投资|投入|经费|额度|上限(?!价)|不超过")
_WAIVER = re.compile(r"(?:不设|取消|不限|无)(年度|每年|总|全期)?(?:预算|资金|投资|经费|额度)?(?:上限|限制)?")
_DIGITS = {ch: i for i, ch in enumerate("零一二三四五六七八九")} | {"两": 2, "〇": 0}
_SMALL = {"十": 10, "百": 100, "千": 1000}
_CN = "零〇一二两三四五六七八九十百千点"
_NUMBER = rf"(?:\d{{1,3}}(?:,\d{{3}})+(?!\d)|\d+)(?:\.\d+)?|[{_CN}]+"
_MONEY = re.compile(rf"([¥￥]?)\s*([+-]?(?:{_NUMBER}))\s*(亿元?|万元?|元)?")
_DATED_CAP = re.compile(rf"({_YEAR})\s*年(?:度)?\s*(?:预算|上限|限额)?\s*(?:不超过|最多|调整为|改为|为|是|[=:：])?"
                        rf"\s*[¥￥]?\s*([+-]?(?:{_NUMBER}))\s*(亿元?|万元?|元)")
_YEAR_SEQUENCE = re.compile(rf"((?:{_YEAR}\s*年\s*[、，,]\s*)+{_YEAR}\s*年)\s*"
                            r"(?:的)?(?:预算|上限|限额)\s*分别(?:定为|为|是|[：:=])?\s*")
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


_TRIAL_COUNT = r"([一二两三四五六七八九十\d]+)\s*档"
_TOTAL_TRIALS = re.compile(r"总预算\s*" + _TRIAL_COUNT)
_ANNUAL_TRIALS = re.compile(r"(?:全年|年度)预算\s*(?:分别)?(?:为|是|[：:])?\s*([^。！？；]*?)" + _TRIAL_COUNT)


def total_trials(text):
    """Extract a finite list of envelopes. Letters, deltas and unit prices are not proposals."""
    prefix = _TOTAL_TRIALS.search(text)
    annual = _ANNUAL_TRIALS.search(text)
    if not prefix and not annual:
        return []
    if annual:
        # The comparison ends with the number of scenarios. A subsequent question
        # about marginal gains may repeat an amount without adding a fourth scenario.
        count = _amount(annual[2])
        sequence = annual[1]
        outside = text[:annual.start()] + text[annual.end():]
        if (prefix or (_CUE.search(outside) and any(m[3] for m in _MONEY.finditer(outside)))
                or _DATED_CAP.search(outside)):
            raise _PlanConfirmation("请把年度各档金额与其他限额分开试算。")
    else:
        count = _amount(prefix[1])
        sequence = text[prefix.end():]
        if any(m[3] for m in _MONEY.finditer(text[:prefix.start()])) or _DATED_CAP.search(text):
            raise _PlanConfirmation("请分开列明规划期总额和其他限额。")
    amounts = [m for m in _MONEY.finditer(sequence) if m[3]]
    if (not 2 <= count <= 10 or len(amounts) != count
            or any(not re.fullmatch(r"\s*(?:、|，|,|和|与|及)\s*", sequence[a.end():b.start()])
                   for a, b in zip(amounts, amounts[1:]))
            or _ANNUAL.search(sequence[:amounts[0].start()])
            or any(m[2].startswith(("+", "-")) for m in amounts)
            or annual and (sequence[:amounts[0].start()].strip() or sequence[amounts[-1].end():].strip())):
        raise _PlanConfirmation("请按档列出不同的金额，逐笔写明单位，分年限额请单独试算。")
    totals = [float(_amount(m[2]) * {"万": 10000, "亿": 100000000}.get(m[3][:1], 1)) for m in amounts]
    if len(set(totals)) != len(totals):
        raise _PlanConfirmation("各档金额有重复，请核对预算。")
    return totals


def preparatory_read(text):
    """Recognize a specific source or natural-trajectory request within a planning preface."""
    if _CUE.search(text):
        return None
    if "预测" in text and "先看" in text and any(k in text for k in ("不养护", "无养护", "不实施养护")):
        return "forecast"
    if "原表" in text and any(k in text for k in ("养护措施费用", "项目资料", "项目文档")):
        from .material_prices import methods
        if methods(text):
            return "project_documents"
    return None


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

    # A prohibited replacement is a check on the stated cap, not a second assignment.
    # Consume only a complete, unit-bearing replacement, never the rest of the question.
    text = re.sub(rf"(?:别|不要)改为\s*(?:每年|年度|全期|总额)\s*(?:{_NUMBER})\s*(?:亿元?|万元?|元)", " ", text)
    text = _WAIVER.sub(waive, text.replace("每一年", "每年"))
    if re.search(r"改为\s*(?:总预算|总额|全期)", text):
        args[annual] = None
    if re.search(r"改为\s*(?:年度|每年|年均)", text):
        args[total] = None
    # Remove durations and dates before scanning for amounts or annual cadence.
    text = re.sub(rf"(?:\d+|[{_CN}]+)\s*年", " ", _CALENDAR_SPAN.sub(" ", text))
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
            yearly = _ANNUAL.search(before) or re.match(r"[/／]年|每年$", after)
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
            if clause.rstrip().endswith(("的上限", "分年上限")):
                continue
            if (re.search(r"[万亿元¥￥]|待定|若干|不详|未知|[A-Za-z]+$", clause)
                    or re.search(rf"(?:{_CUE.pattern})\s*(?:为(?!什么)|是|[=:：])", clause)
                    or _AMOUNT_PREFIX.search(clause) or "不超过" in clause):
                raise _PlanConfirmation(_CLARIFY)
            if _ANNUAL.search(clause):
                cadence = annual
            elif _TOTAL.search(clause):
                cadence = total
    return args


def plan_controls(text, *, origin=None, strict=True):
    """Extract only the user's explicit time and money controls, never tool defaults."""
    from .guardrails import horizon_in

    text = _ROUTE_CODE.sub(" ", text)
    explicit = _origin(text, origin)
    origin = explicit if explicit is not None else origin
    # A prior version's cost is the comparator, never a replacement cap.
    text = re.sub(r"(?:比原来|比原版|上一版支出)[^。；！？]*", " ", text)
    # 'The other four years' describes a cadence rather than a second horizon.
    text = re.sub(r"([一二三四五六七八九十0-9]+)个年上限", "分年限额", text)
    text = re.sub(r"(?:其余|另外)(?:[0-9一二两三四五六七八九十]+年)?各", "每年", text)
    horizon = horizon_in(text, origin=origin, strict=strict)
    text = _CALENDAR_SPAN.sub(" ", text)
    if origin and horizon:
        def ordinal(m):
            i = int(_amount(m[1]))
            if not 1 <= i <= horizon:
                raise _PlanConfirmation("分年上限序号超出规划期。")
            return f"{origin+i}年"
        text = re.sub(r"第([0-9一二两三四五六七八九十]+)年(?=\s*(?:上限|最多|预算|限额|[0-9]))", ordinal, text)
    # Expand a parallel list of dated amounts into the same calendar-indexed
    # representation as “2026年100万，2027年0元”. Never shift an incomplete list.
    if sequence := _YEAR_SEQUENCE.search(text):
        pairs = []
        start = sequence.end()
        for year in _CALENDAR_YEAR.findall(sequence[1]):
            match = _MONEY.match(text, start)
            if not match or not match[3]:
                raise _PlanConfirmation("请逐年核对预算金额、单位和年份。")
            pairs.append(f"{year}年{match[0]}")
            start = match.end()
            separator = re.match(r"\s*[、，,]\s*", text[start:])
            if separator:
                start += separator.end()
        if (extra := _MONEY.match(text, start)) and extra[3]:
            raise _PlanConfirmation("分年预算金额多于所列年份。")
        text = text[:sequence.start()] + "，".join(pairs) + "，" + text[start:]
    dated = list(_DATED_CAP.finditer(text))
    if len(dated) > 1 or dated and horizon and horizon > 1:
        # Keep gaps in a calendar-indexed request. A zero is a binding cap.
        if origin is None:
            origin = min(int(m[1]) for m in dated) - 1
        horizon = horizon or max(int(m[1]) for m in dated) - origin
        if not 1 <= horizon <= 30:
            raise _PlanConfirmation("请核对分年预算对应的规划年份。")
        args = budget_controls(_DATED_CAP.sub(" ", text))
        caps = [args.pop("annual_budget_yuan", None)] * horizon
        stated = {}
        for match in dated:
            year, raw, unit = match.groups()
            index = int(year) - origin - 1
            value = float(_amount(raw) * {"万": 10000, "亿": 100000000}.get(unit[:1], 1))
            if not 0 <= index < horizon or index in stated and stated[index] != value:
                raise _PlanConfirmation("请核对分年预算，年份超出规划期或同一年金额冲突。")
            stated[index] = caps[index] = value
        args["annual_caps_yuan"] = caps
    else:
        args = budget_controls(text)
    if horizon == 1 and "全年" in text and args.get("budget_yuan") is not None:
        args.setdefault("annual_budget_yuan", args["budget_yuan"])
    if horizon is not None:
        args["library_years"] = horizon
    return args


# Typed numerical input only. The host never derives prices or grade approvals from free text.
_FUNDING = re.compile(r"反求|倒算|反演|反推资金|倒推|(?:最低|最少).{0,14}(?:投入|资金|投多少|多少钱)|(?:资金|投入).{0,6}(?:最少|最低)")
_COMPARISON = r">=|≥|不低于|至少|达到|>|大于|高于|超过"
_RATE = re.compile(r"(优良|优等)路?率(?:目标|要求|需要|要|应|为|是|约|提高到|控制在|[=:：]|\s)*"
                   rf"({_COMPARISON})?\s*(\d+(?:\.\d+)?)\s*[%％]?")
_RATE_SIGN = re.compile(rf"(?:优良|优等)路?率(?:目标|要求|需要|要|应|为|是|[=:：]|\s)*({_COMPARISON})")
_SCORE_SIGN = re.compile(rf"(?<![A-Za-z])PQI\s*({_COMPARISON})\s*(\d+(?:\.\d+)?)\s*分?", re.I)


def _operator(sign):
    return "gt" if sign in {">", "大于", "高于", "超过"} else "ge"


def _grade_definitions(text, label):
    return [m for m in _SCORE_SIGN.finditer(text)
            if not re.search(r"平均\s*$", text[:m.start()]) and
            (re.match(rf"(?:为|的|算作|计为)?\s*{label}", text[m.end():])
             or m[1] in {">", ">=", "≥", "大于", "高于", "超过"})]


def explicit_grade_threshold(text, cutoff):
    """Separate a stated PQI definition from an explicit rate-only update."""
    return bool(_grade_definitions(text.replace("＞", ">").replace("＝", "="), "优良" if cutoff == 80 else "优等"))


def _rate_definition(text):
    """Bind the two inequalities separately. Numeric-only legacy requests stay inclusive."""
    text = text.replace("＞", ">").replace("＝", "=")
    matches = list(_RATE.finditer(text))
    if any(not any(m.start() == op.start() for m in matches) for op in _RATE_SIGN.finditer(text)):
        raise _PlanConfirmation("请给出路率比较符对应的目标百分比。")
    rates = {(m[1], _operator(m[2]), Decimal(m[3])) for m in matches}
    if len(rates) > 1:
        raise _PlanConfirmation("路率比较符或目标不一致，请确认一组考核条件。")
    if not rates:
        return {}, text
    label, rate_op, number = rates.pop()
    cutoff = 80 if label == "优良" else 90
    data = dict(target_good_rate=float(number), rate_cutoff=cutoff)
    definitions = _grade_definitions(text, label)
    scores = {(_operator(m[1]), Decimal(m[2])) for m in definitions}
    if len(scores) > 1 or scores and next(iter(scores))[1] != cutoff:
        raise _PlanConfirmation("PQI 分界与路率名称或比较符冲突，请核对。")
    if scores or rate_op == "gt":
        score_op = next(iter(scores))[0] if scores else "ge"
        data["assessment_rule"] = f"{score_op}_{rate_op}"
    for m in reversed(definitions):
        text = text[:m.start()] + " " + text[m.end():]
    return data, text
_MEAN = re.compile(r"(?:平均\s*PQI|PQI\s*(?:均值|平均值|平均分)|PQI(?=\s*(?:目标|要求|达到|不低于|至少|为|≥|>=)))"
                   r"(?:按可评里程加权|按里程加权|加权|都要|都|均需|均要|目标|达到|要求|不低于|至少|为|是|约|提高到|控制在|≥|>=|[=:：]|\s)*"
                   r"(\d+(?:\.\d+)?)(?![.\d]|分?(?:及以上|以上|以下|及以下))", re.I)
_PAIR = re.compile(r"(\d+(?:\.\d+)?)\s*[%％]\s*(?:和|以及|[、，,/／])\s*(\d+(?:\.\d+)?)\s*分")


_REPORTED_MEAN = re.compile(
    r"(?<![\d.+-])(\d{1,3}(?:,\d{3}){1,3}|\d{1,12}(?:\.\d{1,6})?)\s*(亿|万)?元档\s*"
    r"((?:养后)?(?:平均\s*PQI|PQI\s*均值))?\s*(?:是|为|[=:：])\s*"
    r"(\d{1,3}(?:\.\d{1,8})?)(?![.\d]|\s*[%％])", re.I)


def reported_budget_means(text):
    """Read quoted display cells with their precision, never as optimization targets."""
    if _FUNDING.search(text) or _ANNUAL_TRIALS.search(text) or _TOTAL_TRIALS.search(text):
        return []
    matches = list(_REPORTED_MEAN.finditer(text))
    if not 2 <= len(matches) <= 10 or not matches[0][3]:
        return []
    readings = {}
    for match in matches:
        amount = Decimal(match[1].replace(",", "")) * {"万": 10000, "亿": 100000000, None: 1}[match[2]]
        if amount in readings or amount > 10**13 or amount != amount.quantize(Decimal("0.01")) or float(match[4]) > 100:
            return []
        readings[amount] = match[4]
    return [dict(budget_yuan=float(amount), display=value) for amount, value in readings.items()]


def target_controls(text):
    data, score_text = _rate_definition(text)
    means = set(_MEAN.findall(score_text))
    if len(means) > 1:
        raise _PlanConfirmation("一次反求使用一组考核目标，请分别指定路率和平均分。")
    if means:
        data["target_pqi"] = float(means.pop())
    if pair := _PAIR.search(text):
        data.setdefault("target_good_rate", float(pair[1]))
        data.setdefault("target_pqi", float(pair[2]))
    if any(v > 100 for k, v in data.items() if k != "assessment_rule"):
        raise _PlanConfirmation("路率与平均分均须在 0 至 100 之间。")
    if _FUNDING.search(text) or data and "考核目标" in text or "assessment_rule" in data:
        data.update(policy_mode="target_inversion", funding_basis="minimum")
    if "梯度治差" in text or "梯度治理" in text:
        data.update(policy_mode="gradient_remediation")
        data.pop("funding_basis", None)
        threshold = re.search(r"PQI\s*(?:低于|小于|<)\s*(\d+(?:\.\d+)?)", text, re.I)
        if threshold:
            data["gradient_pqi_cutoff"] = float(threshold[1])
    return data


def workbench_controls(text, *, origin=None, strict=True):
    """A quoted previous bill is not a cap on a minimum-funding calculation."""
    if reported_budget_means(text):
        if not strict:
            return {}
        raise _PlanConfirmation("请在对应的方案比较中核对各档年度平均 PQI。按可评里程加权，"
                                "分·公里·年的累计改善量不能直接除以单元数。")
    goals = target_controls(text)
    if goals.get("funding_basis") == "minimum":
        # Keep an expressly imposed budget ceiling. Historical amounts may appear
        # in the same question and must not revive a previous plan's budget.
        amounts = [clause for clause in re.split(r"[。！？；，]", text)
                   if re.search(r"(?:上限|限额|最多|不超过|预算为|预算控制在)\s*(?:为|是)?\s*[¥￥\d]", clause)]
        if not amounts:
            from .guardrails import horizon_in
            base = _origin(text, origin)
            h = horizon_in(text, origin=base or origin, strict=strict)
            return goals | ({"library_years": h} if h is not None else {})
        goals["funding_basis"] = "capped"
    return plan_controls(text, origin=origin, strict=strict) | goals
