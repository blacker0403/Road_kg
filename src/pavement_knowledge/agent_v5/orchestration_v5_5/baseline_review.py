"""Audit evidence for rebaselining without adding events to the survey denominator."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re

from .diagnosis import _SITE, _year
from .review_scope import baseline_requested, declarations
from .scope import _DIRECTION, _INTERVAL, _LANE, _ROUTE, _station
from .tabular import _number, _text
from .worksheet import _replay

TITLE = "跨期基准与外部条件复核"
_FACTORS = ("交通量","重型车比例","极端低温天数")
_BASIS = ("路面","构造物","技术等级","检测方法","评分版本","PCI口径")
EXTERNAL_FIELDS = frozenset((*_FACTORS,*(f+"单位" for f in _FACTORS),"检测方法","评分版本"))
_IDS = ("行号","原表行号","文件物理行号","年份",*_SITE,"长度m",*_BASIS)
_SCENARIO = re.compile(r"(?:交通量|重型车比例|(?:冬季)?极端低温天数)(?:较20\d\d年)?"
                       r"(?:上升|增加|减少|下降|增长|提高)\d+(?:\.\d+)?(?:个百分点|%|天)")


def _extent(row):
    a,b = (_number(row.get(k)) for k in ("起点m","终点m"))
    if a is not None and b is not None and 0 <= a < b:
        return a,b
    return None


def _site(row):
    place = tuple(_text(row.get(k)) for k in _SITE[:-2])
    span, length = _extent(row), _number(row.get("长度m"))
    if not span or not place[0] or not _text(row.get("方向")):
        return None
    if length is None or abs(span[1]-span[0]-length)>1e-6:
        return None
    return (*place,*span)


def _reading(row, name):
    value = _text(row.get(name)).replace("％","%")
    unit = _text(row.get(name+"单位"))
    if name=="重型车比例" and value.endswith("%"):
        if unit not in ("","%","％"):
            return None
        value,unit = value[:-1],"%"
    number = _number(value)
    if number is None or number<0:
        return None
    if name=="重型车比例" and (number>100 or unit not in ("","%","％","比例","小数")
                              or unit=="小数" and number>1):
        return None
    if name=="极端低温天数" and (unit not in ("","天","日") or number>366 or not number.is_integer()):
        return None
    return Decimal(str(number)),unit.replace("％","%")


def _difference(a,b,name):
    x,y = _reading(a,name),_reading(b,name)
    if not x or not y or x[1]!=y[1]:
        return None
    return float(y[0]-x[0])


def _one(values):
    unique = set(values)
    return next(iter(unique)) if len(unique)==1 else None


def _event(clause,names):
    year = _one(re.findall(r"(?<!\d)(20\d\d)年",clause))
    route = _one(_ROUTE.findall(clause.upper()))
    direction = _one(_DIRECTION.findall(clause))
    lanes = _LANE.findall(clause.upper())
    lane = _one(lanes)
    spans = list(_INTERVAL.finditer(clause.upper()))
    result = dict(类型="设施变更",设施="、".join(names),陈述年份=int(year) if year else None,
                  路线=route,方向=direction,车道=lane,关联状态="待定位",关联记录数=None,
                  证据性质="委托陈述或假设，待核原件",基准判断="单列复核，不能推定整条路线失效",
                  应核依据="核实影响起终桩、方向、车道、启用日期及运营记录，与检测日期对齐")
    if not route or not direction or len(spans)!=1 or (lanes and not lane) or "双向" in clause:
        return result
    a,u,b,v = spans[0].groups()
    if not (u or v or ("K" in a and "K" in b)) or any(
            re.fullmatch(r"K\d{4,5}",k) and not (u or v) for k in (a,b)):
        return result
    try:
        lo,hi = _station(a,u or v),_station(b,v or u)
    except ValueError:
        return result
    if lo < hi:
        result.update(起点m=lo,终点m=hi)
    return result


def _overlay(events, records):
    for event in events:
        if not (span:=_extent(event)):
            continue
        hits = unknown = 0
        for row in records:
            if any(_text(row.get(k)).upper()!=event[k] for k in ("路线","方向","车道")
                   if event[k] and _text(row.get(k))):
                continue
            if not (site:=_extent(row)) or any(event[k] and not _text(row.get(k)) for k in ("路线","方向","车道")):
                unknown += 1
                continue
            overlap = min(span[1],site[1])-max(span[0],site[0])
            if overlap <= 0:
                continue
            hits += 1
            other = row.get("关联设施")
            row["关联设施"] = other+"、"+event["设施"] if other else event["设施"]
            row["重叠m"] = None if other else round(overlap,6)
            row["基准判断"] += "。与陈述范围相交，变更时点及影响待核"
        event.update(关联记录数=hits,定位待核记录数=unknown,
                     关联状态="范围相交，影响待核" if hits else "定位不全" if unknown else "无正长交集")


def _pairs(rows):
    """Pair only the immediately preceding observed period of an unambiguous physical site."""
    groups = defaultdict(lambda:defaultdict(list))
    result = []
    for row in rows:
        item = {k:row[k] for k in (*_IDS,*sorted(EXTERNAL_FIELDS)) if k in row}
        item.update(类型="原表基准",前期行号=None,前期年份=None,证据性质="原表记录",
                    空间粒度="车道" if _text(row.get("车道")) else "原表未分车道或车道待核",
                    基准判断="定位、长度或年份待核，保留历史原值")
        item.update({k+"变化":None for k in _FACTORS})
        result.append(item)
        if (key:=_site(row)) and (year:=_year(row)):
            groups[key][year].append(item)
    for years in groups.values():
        previous = None
        for year, same_year in sorted(years.items()):
            if len(same_year)!=1:
                for item in same_year:
                    item["基准判断"] = "同址同年多条，先核批次，保留历史原值"
                previous = None
                continue
            item = same_year[0]
            if not previous:
                item["基准判断"] = "无唯一前期，留作历史参照"
            elif diff:=[k for k in _BASIS if _text(previous.get(k))!=_text(item.get(k))]:
                item["基准判断"] = "口径待核，分列历史值，复核"+"、".join(diff)
            else:
                item.update(前期行号=previous.get("行号"),前期年份=_year(previous),间隔年=year-_year(previous))
                deltas = {k+"变化":_difference(previous,item,k) for k in _FACTORS}
                item.update(deltas)
                if any(deltas.values()):
                    item["基准判断"] = "原列变化，优先复核实质性及重建范围"
                elif None in deltas.values():
                    item["基准判断"] = "外部条件未核全，历史对照保留"
                else:
                    item["基准判断"] = "已核外部原列无差，核同口径后沿用"
            previous = item
    return result


def analyze_baseline(question, rows, *, followups=(), instructions=""):
    text = _replay(question,followups)
    result = dict(applicable=False,complete=False,rows=[],evidence={},warnings=[],summary="")
    if not rows or not baseline_requested(text):
        return result
    pairs = _pairs(rows)
    events = [_event(c,names) for c,names in declarations(text)]
    if len(events)>32:
        result["warnings"].append("设施陈述超过32项，请分批核对，未将设施关联到原表。")
    else:
        _overlay(events,pairs)
    n = sum(r["前期年份"] is not None for r in pairs)
    changed = sum(any(r[k+"变化"] for k in _FACTORS) for r in pairs)
    notes = [f"原表{len(rows)}条，同址同向、按车道和可核口径配对{n}条，外部条件原列有变化{changed}条。"
             "按本期减前期保留原单位，比例单位待核时不换算百分比。缺项不作零，原列有差不直接判定实质改变。"]
    scenarios = list(dict.fromkeys(_SCENARIO.findall(text)))
    if scenarios:
        notes.append("委托变化情景（仅作待核条件或假设）为"+"、".join(scenarios)+"，未替换原表观测。")
    if events:
        names = "、".join(e["设施"] for e in events[:6])
        notes.append(f"将{names}单列复核，设施陈述不计入原表统计。按起终桩与方向核正长交集，"
                     "核启用日期和检测先后，再核影响区与分流范围。未定位的事件不扩至全线。")
    notes.append("现有依据不足以确认失效区间，旧值保留作历史对照。先核原始交通组成、轴载、气象记录和评价版本。"
                 "对运营或环境实质改变的影响段，按变更前后分期，选未受影响同类段作对照，"
                 "在稳定运营后同季、同设备口径复测并复核重复性，按新范围建立基准。条件一致的区间经核实后沿用。")
    result.update(applicable=True, rows=events+pairs, summary="".join(notes),
                  evidence={"matched":len(rows),"returned":len(pairs)+len(events),"paired":n})
    return result
