"""Resolve the user's actual project slice before computing or asking the model for advice."""
from __future__ import annotations

from dataclasses import dataclass
import re

from . import record_scope
from .review_scope import baseline_requested, observation_text


_ROUTE = re.compile(r"(?<![A-Z0-9])([GS]\d{1,6})(?!\d)", re.I)
_DIRECTION = re.compile(r"上行|下行|全幅")
_LANE = re.compile(r"([A-Z]|第?[一二三四五六七八九1-9])车道", re.I)
_MARK = re.compile(r"(?:实际(?:为|是|需要更正的区段是)|改为|改成|更正为|换成|改查|请按|应为|而是)")
_EXPLICIT = re.compile(r"(?:仅查|只看|只查|区间限定为|范围改为|按桩号筛选|改为|改查|更正为)\s*$")
_STATION_UNIT = re.compile(r"(?:^|[，,。；;\n])(?:委托|查询|上述|刚才的|前述|本轮)?桩号(?:单位)?(?:是|为|按|用|以|改为|[:：])"
                           r"(公里|千米|KM|米|M)(?:计|为单位)?(?=$|[，,。；;\n])", re.I)
_POINT = r"K?\d{1,9}(?:\+\d{1,4}(?:\.\d+)?|\.\d+)?"
_INTERVAL = re.compile(rf"(?<![\dA-Z+.])({_POINT})\s*(公里|千米|KM|米|M)?\s*(?:至|到|[-—~～])\s*"
                       rf"({_POINT})\s*(公里|千米|KM|米|M)?(?![\d+.])", re.I)


def _interval(text):
    """A named corridor at the start of a request differs from a local comparison."""
    q = text.upper()
    candidates = [m for m in _INTERVAL.finditer(q) if m[2] or m[4] or "K" in m[1] or "+" in m[1]]
    for match in candidates:
        first, u, last, v = match.groups()
        prefix = q[max(0,match.start()-90):match.start()].rstrip()
        if not _EXPLICIT.search(prefix):
            # With multiple ranges, a comparison is not a selection. An
            # explicitly nested example may follow a whole extract.
            if len(candidates)>1 and (match is not candidates[0] or not re.search(
                    "其中|包含|内含", q[match.end():candidates[1].start()])):
                continue
            context = re.split(r"[。；;\n]",prefix[-75:])[-1]
            declared = re.search(r"(?:目标路段|检测区间|路段|核查对象)(?:为|是|位于|[:：])$",context)
            scoped = _ROUTE.search(context) and (_DIRECTION.search(context) or _LANE.search(context) or "桩号" in context)
            subject = (re.fullmatch(r"(?:附件是|原表为|请核对|请查)?(?:20\d{2}年)?", context.strip())
                       and "+" in first and "+" in last
                       and re.match(r"这(?:一)?段|该段", q[match.end():]))
            if not (declared or scoped or subject):
                continue
            # A measured fact locates an observation. In a comparison of the
            # supplied alternatives it does not bind the whole candidate set.
            observed = re.match(r"(?:这?一?段|区间|的)*(?:PQI|PCI|RQI|RDI|PBI|SRI)(?:值|只有|仅|为|是|约|低至|达|=)*\d",q[match.end():])
            restricted = declared or re.search(r"仅限|限于|只查|仅查|只看|仅看|限定|范围|只对|仅对",context)
            if observed and not restricted and any(k in q for k in ("附单","工作单","候选")) and any(
                    k in q for k in ("比较","组合","比选","取舍")):
                continue
            if re.search(r"其中|假设|对照段|摘\d+|相邻段|局部|匝道|补充需求|仅举例", context):
                continue
            if re.search(r"匝道|对照段|假设段|与相邻", q[match.end():match.end()+14].split("其中")[0]):
                continue
        if not (u or v) and not (last.startswith("K") or "+" in last):
            continue
        lo,hi = _station(first,u or v),_station(last,v or u)
        if lo >= hi:
            raise ValueError("所选桩号范围的起点须小于终点。")
        # Unqualified, compact K notation is ambiguous only when the user is
        # describing an extract. Never use a second interpretation to widen a query.
        alternative = None
        if (not u and not v and not _EXPLICIT.search(prefix)
                and all(re.fullmatch(r"K\d{4,5}",s) for s in (first,last))):
            alternative = (float(first[1:]),float(last[1:]))
        return (lo,hi),alternative
    return None,None


def declared_interval(text):
    return _interval(text)[0]


def _station(value, unit):
    if (unit or "").lower() in ("米","m") and re.fullmatch(r"[Kk]\d+",value):
        return float(value[1:])
    if re.fullmatch(r"[Kk]\d{6,9}", value) and (unit or "").lower() not in ("公里","千米","km"):
        return float(value[1:])
    if value[:1].upper() == "K" or "+" in value:
        km, _, m = value.lstrip("kK").partition("+")
        if float(m or 0) >= 1000:
            raise ValueError("公里桩的尾数须小于一千米。")
        return float(km)*1000 + float(m or 0)
    if not unit:
        raise ValueError("请明确筛选区间的桩号单位。")
    return float(value)*(1000 if unit.lower() in ("公里", "千米", "km") else 1)


_YEARS = re.compile(r"(?<![A-Z0-9+])20\d{2}(?!\d)年?(?:(?:至|到|—|-|~|、|和|与|及|或)20\d{2}(?!\d)年?)*")
_PLANNING = re.compile("预算|投资|规划|养护|计划|情景|施工|外推|完工|实施|资金|开工|预测")
_EDIT = re.compile(r"(?:改为|改成|更正为|换成|改查|应为|实际是|实际为|实际需要更正的区段是|而是|改成了)$")
_QUERY = re.compile(r"(?:只查|仅查|只看|仅看|只算|仅算|只统计|仅统计|仅对|限定为|查一下|请查|查询|查看|"
                    r"计算|核算|统计|汇总|比较|对比|列出|检查|筛选)(?:检测)?(?:年份|年度)?[:：]?$")
_JOIN = re.compile(r"^(?:、|和|与|及|以及|跟|或|还是|或者|及其)$")
_YEAR_PARAMETER = re.compile(r"(?:参照|基准|对照|基期|目标)(?:年份|年度|年|期)?(?:改为|改成|换成|更正为|调整为)$")


def _years(q, previous):
    """Parse complete year lists once. A replacement and an addition have different semantics."""
    selected, extra, edits = set(),set(),[]
    exclusive = None
    unresolved = False
    matches = list(_YEARS.finditer(q))
    for i,m in enumerate(matches):
        prefix = q[max(0,m.start()-28):m.start()]
        suffix = q[m.end():m.end()+18]
        clause = re.split("[，,。；;]",prefix)[-1]
        if _YEAR_PARAMETER.search(clause):
            continue
        if _PLANNING.match(suffix.removeprefix("度").removeprefix("的")):
            continue
        added = (re.search("纳入$|加入$|补入$|加上$|补查$|增加$|追加$|同时查$",prefix)
                 or re.match("(?:的检测记录|数据)?(?:也|一并|同时)?(?:纳入|加入|加进|计入)",suffix))
        edited = _EDIT.search(prefix) or re.search("不是20[0-9]{2}年?[，,]是$",prefix)
        query = _QUERY.search(prefix)
        if not (query or edited or added):
            continue
        if edited and _PLANNING.search(clause) and "检测" not in clause:
            continue
        if edited and ("年" not in m[0] and not re.search("年份|年度|改查",clause)):
            continue
        if edited and suffix.startswith(("万","元","米","公里","天","%","个","人")):
            continue
        years = [int(y) for y in re.findall(r"20\d{2}",m[0])]
        values = set(years)
        for start, end, sep in zip(years,years[1:],re.findall("[至到—~、和与及或-]",m[0])):
            if sep in "至到—~-":
                if end<start:
                    unresolved=True
                values.update(range(start,end+1))
        unresolved |= "或" in m[0]
        if added:
            extra.update(values)
        elif edited:
            old = matches[i-1] if i else None
            if old and re.fullmatch("(?:改为|改成|更正为|换成|而是|[，,]是)",q[old.end():m.start()]):
                removed = {int(y) for y in re.findall(r"20\d{2}",old[0])}
                if len(removed)==2 and re.search("[至到—~-]",old[0]):
                    removed=set(range(min(removed),max(removed)+1))
                if previous and removed.isdisjoint(previous):
                    unresolved=True
                values.update(set(previous)-removed)
            edits.append(values)
        else:
            if re.search("只查$|仅查$|只看$|仅看$|只统计$|仅统计$",prefix):
                unresolved |= exclusive is not None and exclusive!=values
                exclusive=values
            selected.update(values)
    if edits:
        selected=edits[-1]
        unresolved |= any(x!=selected for x in edits)
    return selected,extra,unresolved


def _lane_labels(values):
    names=[]
    for label in values:
        value=label.removeprefix("第")
        names.extend((value,value+"车道"))
        for n,digit in enumerate("一二三四五六七八九",1):
            if value in (str(n),digit):
                names.extend(x for v in (str(n),digit) for x in (v,v+"车道","第"+v+"车道","第"+v))
    return list(dict.fromkeys(names))


def _dimensions(q, spec, unresolved, follow):
    """Resolve route, direction and lane independently, including corrections in one turn."""
    q = re.sub(r"(车道(?:改为|更正为|改成|换成))([A-Z1-9一二三四五六七八九])(?=$|[，。；,;])",r"\1\2车道",q)
    for key,pattern in (("route_id",_ROUTE),("direction",_DIRECTION),("lane",_LANE)):
        mentions=list(pattern.finditer(q))
        if not mentions:
            continue
        values = [m[1] if pattern.groups else m[0] for m in mentions]
        targets=[]
        exclusive=set()
        for i,m in enumerate(mentions):
            lead=q[max(0,m.start()-20):m.start()]
            # A single correction can name the full new tuple, e.g. route + direction + lane.
            lead = re.sub(r"(?:20\d{2}年)?(?:[GS]\d{1,6})?(?:上行|下行|全幅)?$", "", lead)
            if re.search("只查$|仅查$|只看$|仅看$|只统计$|仅统计$",lead):
                exclusive.add(values[i])
            if _EDIT.search(lead) or (i and "不是" in lead and re.search("[，,]是$",lead)):
                target={values[i]}
                for left,right,value in zip(mentions[i:],mentions[i+1:],values[i+1:]):
                    if not _JOIN.fullmatch(q[left.end():right.start()]):
                        break
                    target.add(value)
                targets.append(target)
        joins=[q[l.end():r.start()] for l,r in zip(mentions,mentions[1:])]
        if len(exclusive)>1 or any(join in ("或","或者","还是") for join in joins) or any(t!=targets[0] for t in targets):
            unresolved.add(key)
            continue
        if targets:
            values=sorted(targets[0])
        elif len(set(values))>1 and key!="route_id" and not any(_JOIN.fullmatch(j) for j in joins):
            if follow and _MARK.search(q):
                unresolved.add(key)
            continue
        elif key=="direction" and not exclusive and len(set(values))==1 and not follow and re.search("各方向|所有方向|不同方向|分方向|上下行",q):
            continue
        spec[key]=_lane_labels(values) if key=="lane" else sorted(set(values))
    if "上下行" in q or re.search(r"(?:纳入|改为|改成|改按|按)双向|双向(?:均|都|一并|同时|分别)?纳入",q):
        spec["direction"]=["上行","下行"]
    if "所有方向" in q:
        spec["direction"]=[]


_PLACE = re.compile(r"(?:只看|只查|仅查|仅看|换成|改查|仅统计|只统计|限定为)([^，。,、；\s]{1,32})")
_NAMES = {"direction":"方向","route_id":"路线","lane":"车道","years":"年份","region":"地区","section":"管理段"}


def _places(q,rows):
    """Explicit locations match complete labels. In a nested name, prefer the longest match."""
    result={}
    for clause in _PLACE.findall(q):
        for key,suffix in (("section","管理段"),("region","地区")):
            raw=clause.removeprefix(suffix).lstrip("：:")
            values={str(r[_NAMES[key]]).strip() for r in rows if r.get(_NAMES[key])}
            matches=[v for v in values if raw.startswith(v) and raw[len(v):].startswith(
                (suffix,"上行","下行","全幅","的","段","统计","核查","列出")) or raw==v]
            if matches:
                result[key]=[max(matches,key=len)]
            elif suffix in raw and not raw.startswith(("全部","所有","各")):
                name=raw.partition(suffix)[0]
                if name:
                    result[key]=[name]
    return result


def _filter(text, follow, previous):
    from .tabular import _requested_scope
    # A space between two number-bearing tokens is a separator. Removing it can
    # create an entirely different, syntactically valid route code.
    q = re.sub(r"(?<=\d)\s+(?=[GS]?\d)","，",text.upper())
    q = re.sub(r"\s+","",q)
    spec = _requested_scope(q)
    years,extra,conflict = _years(q,previous)
    unresolved = {"years"} if conflict else set()
    if not years and not follow:
        declared=re.findall(r"(?:附件|附表|原表|本表)(?:为|是|来自)(20\d{2})年[^，。；]{0,24}(?:检测|评定)",q)
        if len(declared)==1 and len(_YEARS.findall(q))==1:
            years={int(declared[0])}
    if years:
        spec["years"]=sorted(years)
    _dimensions(q,spec,unresolved,follow)
    if follow:
        for key,label in _NAMES.items():
            if any(tag+label in q for tag in ("全部","所有","不限")) or label+"不限" in q:
                spec[key]=[]
        if any(tag in q for tag in ("全车道","所有车道","各车道均")):
            spec["lane"]=[]
        if any(tag in q for tag in ("不限桩号","全部桩号","取消桩号限制")):
            spec["interval"]=None
    interval,alternative = _interval(q)
    if interval:
        spec["interval"] = interval
    return spec,extra,unresolved,alternative


@dataclass
class Selection:
    rows: list[dict]
    constraints: dict
    description: str
    active: list[str]
    missing_years: list[int]
    scope_note: str = ""
    missing_pairs: tuple[tuple[int, str], ...] = ()
    missing_dimensions: tuple[tuple[str, str], ...] = ()


def _overlap(rows,interval):
    lo,hi=interval
    return [r for r in rows if r.get("起点m") is not None and r.get("终点m") is not None
            and min(r["起点m"], r["终点m"]) < hi and max(r["起点m"], r["终点m"]) > lo]


def _metres(value):
    return format(value,".6f").rstrip("0").rstrip(".")


def _added_direction(text):
    """Merge an explicit scope addition with the prior slice. A correction replaces it."""
    additions=set()
    for clause in re.split("[，,。；;]",text):
        if re.search(r"一并纳入|也纳入|同时纳入|补查|增加|追加",clause) and not _MARK.search(clause):
            additions.update(_DIRECTION.findall(clause))
    return additions


def select(requests, rows):
    filters = {}
    active = [requests[0]]
    for message in requests[1:]:
        cmd = message.strip("。 ")
        if cmd in {"恢复原始条件", "撤销全部变更", "恢复原方案"}:
            active = [requests[0]]
        elif re.fullmatch(r"(?:撤销|取消|撤回)(?:上次|上一轮|刚才|上一次)(?:变更|修改|调整|补充)?", cmd):
            if len(active) > 1:
                active.pop()
        else:
            active.append(message)
    from .tabular_scope import year_direction_pairs
    alternative = None
    pairs = frozenset()
    requested_years=set()
    original_years=None
    unresolved=set()
    # Event coordinates are an overlay, never a replacement for the survey boundary.
    survey = [observation_text(t, review=True) for t in active] if baseline_requested("\n".join(active)) else active
    for i, text in enumerate(survey):
        # A generated source label is not a highway number or a survey-year filter.
        text = record_scope.SOURCE_LABEL.sub("该记录", text)
        current,extra,conflicts,alt = _filter(text, bool(i),requested_years)
        if "interval" in current:
            alternative = alt
        if alternative and (unit := _STATION_UNIT.search(re.sub(r"\s+", "", text))):
            if unit[1].lower() in ("米", "m"):
                current["interval"] = alternative
            alternative = None
        if bound_pairs := year_direction_pairs(text):
            pairs = bound_pairs
            years = {y for y,d in pairs}
            directions = {d for y,d in pairs}
            if all(int(y) in years for y in re.findall(r"(?<![A-Z0-9+])(20\d{2})(?!\d)",text.upper())):
                conflicts.discard("years")
            if set(_DIRECTION.findall(text))<=directions and "或" not in text:
                conflicts.discard("direction")
            current["years"] = sorted(years)
            current["direction"] = sorted(directions)
        elif "years" in current or "direction" in current or extra:
            pairs = frozenset()
        current.update(_places(text,rows))
        if i and (added:=_added_direction(text)):
            current["direction"]=sorted(set(filters.get("direction",[])) | added) if filters.get("direction") else []
            pairs=frozenset()
        if i and "原始年份" in text:
            current["years"]=original_years or []
        if "years" in current:
            requested_years=set(current["years"])
        if not i:
            original_years=current.get("years")
        unresolved.difference_update(current)
        unresolved.update(conflicts)
        if extra:
            requested_years.update(extra)
            if current.get("years") or filters.get("years"):
                current["years"]=sorted(requested_years)
        for field, values in current.items():
            if values:
                filters[field] = values
            else:
                filters.pop(field, None)
    if unresolved:
        issue="、".join(_NAMES[k] for k in sorted(unresolved))
        return Selection([],filters,issue+"条件冲突待核，请明确最终范围",active,[])
    names = _NAMES
    selected, labels = list(rows), []
    for key, choices in filters.items():
        if key in names:
            column = names[key]
            valid = {str(k).casefold() for k in choices}
            selected = [r for r in selected if str(r.get(column, "")).casefold() in valid]
            labels.append(column+" "+ "、".join(map(str, choices[:1] if key == "lane" else choices)))
    if pairs:
        requested_pairs={(str(y),d) for y,d in pairs}
        selected = [r for r in selected if (str(r.get("年份")),r.get("方向")) in requested_pairs]
        filters["year_direction_pairs"]=sorted(pairs)
        labels.append("逐对限定年份和方向")
    note = ""
    if "interval" in filters:
        interval = filters["interval"]
        subset = _overlap(selected,interval)
        if alternative and (possible := _overlap(selected,alternative)):
            if subset:
                return Selection([],filters,"简写桩号按公里和按米均有匹配，单位待核，请用公里加米或注明单位",active,[])
            # Only show measured alternative records when the original start is present.
            # A textual overlap inside an unrelated interval is insufficient evidence.
            if min(r["起点m"] for r in possible)==alternative[0]:
                subset=possible
                interval=filters["interval"]=alternative
                left=min(r["起点m"] for r in subset)
                right=max(r["终点m"] for r in subset)
                note=(f"简写桩号按公里无匹配，单位及范围待核。仅按原表列出与米制写法相交的完整记录，"
                      f"外界为{_metres(left)}至{_metres(right)}米。两种桩号尚未确认对应，不据此划定处治范围。")
        selected=subset
        labels.append("候选原表记录（桩号单位待核）" if note else
                      f"与 [{_metres(interval[0])}, {_metres(interval[1])}) 米重叠的完整记录")
    missing_dimensions=[]
    ids = record_scope.requested(survey)
    if ids is not None:
        if not ids:
            return Selection([],filters,"行号范围待核，请按原表列出明确的行号或连续区间",active,[])
        filters["record_labels"] = list(ids)
        selected, missing_dimensions = record_scope.resolve(selected, ids)
        labels.append("行号 " + "、".join(ids[:10]) + (f"等{len(ids)}条" if len(ids)>10 else ""))
        if not selected and any("重号" in v for _,v in missing_dimensions):
            return Selection([],filters,"所选行号存在重号待核，请补充年度和方向",active,[])
    # Apply scope exactly once. Retain the operation and the user's latest constraints.
    seen={str(r.get("年份")) for r in selected}
    missing=sorted(y for y in requested_years if str(y) not in seen)
    present={(str(r.get("年份")),r.get("方向")) for r in selected} if pairs else set()
    absent=tuple(sorted((y,d) for y,d in pairs if str(y) in seen and (str(y),d) not in present))
    for key in ("route_id","direction","region","section"):
        values=filters.get(key,[])
        if len(values)>1:
            present_values={str(r.get(names[key],"")).casefold() for r in selected}
            missing_dimensions.extend((names[key],v) for v in values if str(v).casefold() not in present_values)
    return Selection(selected, filters, "，".join(labels), active, missing, note, absent, tuple(missing_dimensions))
