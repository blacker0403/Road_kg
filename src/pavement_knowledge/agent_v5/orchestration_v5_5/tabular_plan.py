"""Bind independent operations to a column or a population before tabulation."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re


@dataclass(frozen=True)
class Order:
    field: str
    descending: bool


@dataclass(frozen=True)
class TablePlan:
    order: Order | None
    all_valid: bool
    whole: bool
    references: tuple[tuple[str, float], ...]
    required: tuple[str, ...]
    geometry_counts: bool
    grade_gap: bool
    divergence: bool


_ORDER = re.compile(r"(长度|里程|起(?:点)?桩号|[A-Z]{2,5}|横缝|纵缝|坑槽)(?:原列|值|得分|的)?(?:进行|按)?\s*"
                    r"((?:从|由)(?:低到高|高到低|小到大|大到小|长到短|短到长|高至低|低至高)|降序|升序|递增|递减)")
_FULL = re.compile(r"(?:计算|统计|汇总|求|取)(?:出|本次)?(?:原表|全表|全部|所有|全体|全线|全量|总体)")
_COUNT = re.compile(r"(?:计算|统计|汇总|求|取)(?:出|本次)?(?:这|上述|所附|该)?([0-9一二三四五六七八九十两]+)(?:个|条|行|段|项|组)")
_NAMED_GROUP = re.compile(r"(?:按|依|分)(?:照)?((?:(?:年度?|年份|路线|管理段|方向|车道|地区|路面类型|路面)(?:编码)?[、与和及或,，\s]*)+)")
_DIMS = {"年份": "逐年|每年|按年|各年|分年", "方向": "逐方向|各方向|按方向|分方向|不同方向|每个方向",
         "路线": "按路线|分路线|各路线", "车道": "分车道|各车道|按车道", "地区": "按地区|分地区|各地区",
         "路面":"按路面|各路面类型|各类路面", "管理段":"按管理段|各管理段"}


def dimensions(text):
    listed = "".join(_NAMED_GROUP.findall(text)).replace("年度","年份")
    return tuple(k for k, pattern in _DIMS.items() if k in listed or re.search(pattern, text))


def _count(word):
    if word.isdecimal():
        return int(word) if len(word) < 9 else None
    digits = dict(zip("一二三四五六七八九两", (1,2,3,4,5,6,7,8,9,2)))
    if "十" in word:
        a, _, b = word.partition("十")
        return digits.get(a,1)*10 + digits.get(b,0)
    return digits.get(word)


def _whole(q, size):
    if re.search("命中记录|选中记录|筛出记录|筛选结果|命中行", q):
        return False
    return bool(_FULL.search(q)) or (size is not None and any(_count(n)==size for n in _COUNT.findall(q)))


_VALID = re.compile(r"(?:筛出|选出|筛选|挑出|只列|仅列|保留|列出|提取)[^，。；\n]{0,36}?"
                    r"(?:非空|不为空|不缺测|不空|均有(?:效|值)|都有(?:值|可用值)|均可用)")
_CUTOFF = re.compile(r"(各(?:项)?指标|各项|各自|分别|[A-Z]{2,5})?(?:与|距|减去?|相对)"
                     r"(?:阈值|基准值|标准值|界值)?\s*([0-9]+(?:[.][0-9]+)?)分?(?:的)?(?:差值|差额|偏差)")
_SOURCE = re.compile("年度汇总表|原始汇总表|汇总表里|汇总表中")


def operation_text(text):
    return _SOURCE.sub("源表", text)


def compile_plan(q, fields, size=None):
    order = None
    for raw, mode in _ORDER.findall(q):
        field = {"长度":"长度m", "里程":"长度m", "起桩号":"起点m", "起点桩号":"起点m"}.get(raw,raw)
        if field+"原列" in fields:
            field += "原列"
        if field in fields or field in ("长度m","起点m"):
            order = Order(field, mode in ("降序","递减") or mode[1:2] in ("大","高","长"))
    if not order and len(fields)==1 and re.search("升序|降序",q):
        order = Order(fields[0], "降序" in q)
    refs = {}
    for match in _CUTOFF.finditer(q):
        name, value = match.groups()
        targets = [name] if name in fields else fields
        clause = re.split("[，。；]", q[:match.start()])[-1]
        if name in fields and re.search(r"[A-Z]{2,5}(?:与|及|和|、)$", clause):
            targets = [f for f in fields if f in clause] + [name]
        refs.update({f:float(value) for f in targets})
    check = _VALID.search(q)
    named = tuple(f for f in fields if check and f.removesuffix("原列") in check[0])
    return TablePlan(order, bool(check), _whole(q, size), tuple(refs.items()), named or tuple(fields),
                     bool(re.search("起讫|起终|起点|终点|起桩|止桩|长度", q)
                          and re.search("空白数|空格数|为空的单元格|空白单元格|空值数量|空白登记", q)),
                     "等级" in q and "技术等级" not in q and bool(re.search("完整性|标明缺失|等级未标注|等级(?:是否)?缺失",q)),
                     len(fields)>=2 and bool(re.search("背离|趋势矛盾|变化方向不一致",q)))


def requested_pair(text, subtract, pair):
    """A list of available headers is not a request to subtract the first two."""
    if explicit := subtract.search(text):
        return explicit
    related = [(m, text[m.end():]) for m in pair.finditer(text)]
    for m, tail in reversed(related):
        if re.match(r"(?:的|之间的?|两项的?)?(?:差值|差额|之差)",tail):
            return m
    return None


def geometry_counts(record, group, text):
    """A dash, a non-numeric value and an empty cell are distinct source states."""
    empty = other = 0
    terms = {"起点m":"起点|起桩|起讫|起终", "终点m":"终点|止桩|起讫|起终", "长度m":"长度"}
    for key, names in terms.items():
        if not re.search(names, text):
            continue
        blanks = sum(r.get(key+"原始状态")=="空白" for r in group)
        record[key+"空白数"] = blanks
        empty += blanks
        other += sum(r.get(key) is None for r in group) - blanks
    record.update(空白单元格数=empty,其他不可用单元格数=other)


def rank_rows(rows, order, text, units):
    field = order.field
    keys = list(dimensions(text))
    top = re.search(r"(?:只|仅)?(?:列|取|保留|显示|列出)?前\s*([0-9一二三四五六七八九十两]+)(?:条|行|段|名|个)",text)
    limit = _count(top[1]) if top else None
    if field in units:
        keys.append(units[field])
    if field == "PCI":
        keys.append("PCI口径")
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row.get(k) for k in keys)].append(row)
    sign = -1 if order.descending else 1
    output = []
    for group in groups.values():
        group.sort(key=lambda r:(r.get(field) is None,sign*(r.get(field) or 0)))
        for position, row in enumerate(group, 1):
            row["排序字段"] = field
            row["排序方向"] = "降序" if order.descending else "升序"
            row["序位"] = position if row.get(field) is not None else None
        output.extend(group[:limit])
    return output


def annotate_completeness(data, plan, text):
    required = list(plan.required)
    if plan.grade_gap:
        for key, terms in (("方向","方向"), ("起点m","起讫|起终|起桩|起点"), ("终点m","起讫|起终|止桩|终点")):
            if re.search(terms,text):
                required.append(key)
        explicit = re.findall(r"([A-Z]{2,5})等级",text)
        grades = ["原表"+f+"等级" for f in explicit] or sorted({k for r in data for k in r
                                                           if k.startswith("原表") and k.endswith("等级")})
        required.extend(grades or ["等级"])
    for r in data:
        missing = [k for k in dict.fromkeys(required) if r.get(k) in (None,"")]
        r["缺项"] = "、".join(missing) or "无"
        r["完整性"] = "缺测" if missing else "合格"


def summarize_operations(plan, text, data, output, fields, warnings):
    notes = []
    details = [r for r in output if r.get("类型")=="逐行核查"]
    if plan.all_valid and not column_selection(text,fields):
        n = sum(r.get("完整性")=="合格" for r in data)
        notes.append(f"按所列字段核查，合格{n}条，缺测{len(data)-n}条。零值属于有值记录。")
    if plan.order and "等级" in text and not any(
            r.get("技术等级") or any(k.endswith("等级") and r.get(k) for k in r) for r in data):
        warnings.add("原表未给出可用等级，排序保留空值，不能由分数推定。")
        notes.append("原表等级待补。")
        for r in details:
            r["等级核查"]="原表未给出"
    if plan.references and any("阈值规则" in r for r in details):
        rule = next(r["阈值规则"] for r in details if "阈值规则" in r)
        binding = "、".join(f"{name}减{value:g}" for name,value in plan.references)
        notes.append(f"差值按{binding}计算。{rule}，缺测项不判命中。")
    if plan.grade_gap and "全线" in text:
        notes.append("表中按摘录记录长度计算缺项比例。全线长度分母未经核实，不能据此推算全线缺测率。")
        warnings.add("缺全线独立长度分母。")
    if plan.divergence:
        for r in details:
            changes = [r.get(f+"相邻差") for f in fields]
            if None in changes:
                continue
            signs = {(v>0)-(v<0) for v in changes}
            r["分项方向"] = "一致" if len(signs)==1 else "背离"
        flagged = [r for r in details if r.get("分项方向")=="背离"]
        pairs = sum("分项方向" in r for r in details)
        if pairs:
            notes.append(f"同组相接区间可比{pairs}对，变化方向背离{len(flagged)}对。差值为后段减前段。"
                         "空间变化不能当作年度衰减，分项与综合值背离也不能直接判错。")
    if re.search("最高|最低|最大值|最小值|极值", text):
        for f in fields:
            label = f.removesuffix("原列")
            if not re.search(re.escape(label)+r"(?:密度|率|值|原列|得分|水平|的)?(?:最高|最低|最大值|最小值|极值)",text):
                continue
            buckets = defaultdict(list)
            for r in details:
                if r.get(f) is not None:
                    key = tuple(r.get(k) for k in dimensions(text))
                    buckets[(*key, r.get(label+"单位"), r.get("PCI口径") if f=="PCI" else None)].append(r)
            for group in buckets.values():
                for key, choose in (("最高",max),("最低",min)):
                    value = choose(r[f] for r in group)
                    extreme = [r for r in group if r[f]==value]
                    for r in extreme:
                        r[f+"极值"] = "、".join(filter(None,(r.get(f+"极值"),key)))
                    if len(buckets)==1:
                        names = "、".join(r["行号"] for r in extreme[:5])
                        notes.append(f"{label}{key}{value:g}（{names}{'等' if len(extreme)>5 else ''}）。")
    return notes


def missing_lengths(record, group, unit, scale, distance, digits, denominator):
    lengths = [r.get("长度m") for r in group]
    if any(n is None or n<=0 for n in lengths):
        record["缺项长度"+unit] = record["缺项长度占比%"] = None
        return
    total = Decimal(str(denominator)) if denominator else None
    missing = sum(Decimal(str(r["长度m"])) for r in group if r.get("完整性")=="缺测")
    record["缺项长度"+unit] = distance(float(missing), scale, digits)
    record["缺项长度占比%"] = (float((100*missing/total).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)) if total else None)


@dataclass(frozen=True)
class Presence:
    """A nullable source column is a different operand from a score list."""
    field: str
    filled: bool

    def status(self, row):
        if (self.field not in row or self.field in row.get("_conflict_fields", ()) or
                row[self.field]=="公式结果不可用"):
            return None
        if row.get(self.field+"原始状态") in ("不可用","公式结果不可用"):
            return None
        return row[self.field] not in (None,"")

    def matches(self, row):
        return self.status(row) is self.filled


_SELECT = re.compile(r"筛(?:选)?出?|选出|找出|提取|摘录|挑出|列出|只列|仅列|仅统计|只统计")
_STATE = re.compile(r"(?P<field>[A-Z]{2,5}(?:等级)?|技术等级|路面等级|路面类型|路面|构造物类型|构造物|车道号?|"
                    r"方向|年份|路线|管理段|地区|完工状态|签认状态|起点桩号|终点桩号|长度)"
                    r"(?:字段|一栏|栏|列|值)?(?:是|为)?(?P<state>非空|不为空|已填|有值|空白?|缺测|缺失|未填)"
                    r"(?=的|记录|路段|区段|行|项|$)")


def column_selection(text, fields):
    """Bind a single source predicate. Multi-field logic belongs to the set operation."""
    choices = []
    for clause in re.split("[，,。；;\n]", text):
        verb = _SELECT.search(clause)
        if not verb or "不筛选" in clause or "缺测的记录条数" in clause:
            continue
        match = _STATE.search(clause, verb.end())
        if not match:
            continue
        prefix = clause[verb.end():match.start()]
        if re.search(r"[A-Z]{2,5}[、及和或与]$",prefix):
            continue
        name = match["field"]
        if name.endswith("等级") and name[:-2] in fields:
            name = "原表"+name
        elif name+"原列" in fields:
            name += "原列"
        elif name[0].isascii() and name not in fields:
            continue
        name = {"车道号":"车道","路面类型":"路面","构造物类型":"构造物",
                "起点桩号":"起点m","终点桩号":"终点m","长度":"长度m"}.get(name,name)
        choices.append(Presence(name,match["state"] in ("已填","有值","非空","不为空")))
    return choices[-1] if choices else None


def full_comparison(text, pair, predicates):
    """A request for every difference plus the qualifying years is a projection."""
    if not pair or len(predicates)!=1 or not isinstance(predicates[0][2],str):
        return False
    left, _, right = predicates[0]
    if {left,right} != set(pair.groups()):
        return False
    for clause in re.split("[，,。；;\n]",text):
        if re.search("逐年|每年|各年|按年|分年度|逐行|逐段|逐条",clause) and re.search("差值|之差|差额",clause):
            if "命中" not in clause and "筛出" not in clause and "筛选" not in clause:
                return True
    return False
