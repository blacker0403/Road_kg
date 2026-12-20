"""Compile explicit table selections in order. Project authorization is resolved separately."""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
import operator
import re

from .score_limits import named_limit


# Exact source labels only. A bridge approach or an unverified compound is
# not a bridge measurement. Preserve the original cell in the result.
_LABELS = {
    "构造物": {
        "桥梁": ("桥梁", "桥梁段", "桥面", "桥面段"),
        "路基": ("路基", "路基段", "纯路基"),
        "隧道": ("隧道", "隧道段"),
        "涵洞": ("涵洞", "涵洞段"),
    },
    "路面": {
        "水泥": ("水泥", "水泥路面", "水泥混凝土", "水泥混凝土路面"),
        "沥青": ("沥青", "沥青路面", "沥青混凝土", "沥青混凝土路面"),
    },
}
_NAMES = {word:(field,name) for field,group in _LABELS.items()
          for name,aliases in group.items() for word in aliases}
_WORD = "(?:"+"|".join(sorted(_NAMES,key=len,reverse=True))+")"
_JOIN = r"(?:、|和|与|及|或)"
_EDIT = re.compile(r"(?:更正为|改为|改成|改查|调整为|换成)")
_ACTION = (r"(?P<verb>(?:仅|只)(?:查|看|选|取|列出|列|统计|保留|筛选|纳入|补入|包括)"
           r"|筛选出|筛出|选出|挑出|找出|再加入|追加|补查|(?:^|(?<=[，,。；;\n]))(?:请)?查|(?=构造物限定为|路面限定为))")
_FIELD = r"(?P<field>构造物|路面)(?:类型)?(?:限定为|为|是|等于|=)"
_CLAUSE = re.compile(
    _ACTION + rf"(?:{_FIELD})?(?:含有?|属于)?"
    rf"(?P<values>{_WORD}(?:{_JOIN}{_WORD})*)"
    r"(?:构造物)?(?:的)?(?:区段|路段|段|记录|行)?"
    r"(?=$|[，,。；;（(、\s]|的|并|且|再|中|按|[A-Z])")
_UNRESOLVED = re.compile(_ACTION + rf"(?:{_FIELD}|{_WORD}{_JOIN})")
_CLEAR = re.compile(r"取消(构造物|路面)(?:类型)?限制")
_OWNER = re.compile(r"方案[一二三四五六七八九十甲乙丙丁戊己庚辛壬癸A-Z0-9]+$")


OPS = {op: fn for fn, names in (
    (operator.lt, ("低于","小于","<")), (operator.gt, ("高于","超过","大于",">")),
    (operator.ge, ("不低于",">=","≥")), (operator.le, ("不超过","不高于","<=","≤")),
    (operator.eq, ("等于","="))) for op in names}

# A score in an eligibility rule, a projection or an example is not a
# population restriction. Require a selection verb at a clause boundary.
_SCORE_ACTION = re.compile(
    r"(?:只|仅)(?:关注|查|看|取|选|保留|纳入|包括|补入|考虑|评估|分析|核查)"
    r"|(?:评估|分析|核查|筛选|统计)?范围(?:限定为|限制为|限于|缩小到|缩小至|限定在)"
    r"|(?:筛选条件)?(?:调整为|改为|更正为|改成)")
_SCORE_PREFIX = re.compile(r"(?:请|再|且|并|同时|本次|本轮|本次评估|本轮评估|本次分析|本次核查|本轮分析)*")
_CONNECT = re.compile(r"\s*分?\s*(或者|或|并且|且|并|同时|和|及|与)\s*")
_CANCEL = re.compile(r"(?:^|(?<=[，,。；;：:\n]))(?:请)?取消(PQI|PCI|RQI|RDI|PBI|PSSI|SRI|PWI|MQI|指标|分值|评分)(?:筛选|限制|条件)")
_UPDATE = re.compile(r"(?:^|(?<=[，,。；;\n]))(?:把|将)?([A-Z]{2,5})阈值(?:改为|调整为|更正为)")
_POLICY = re.compile(r"(?:^|(?<=[，,。；;\n]))(?:如果|若|当|假如|一旦|假设)[^，,。；;\n]*")
POINT_UNITS = ("", None, "分", "百分制", "分值", "点", "分数", "指数", "无量纲")


@dataclass(frozen=True)
class ScoreTest:
    field: str
    operator: str
    limit: Decimal | str | None

    def state(self, row):
        left = row.get(self.field)
        unit = row.get(self.field+"单位")
        conflicts = row.get("_conflict_fields", ())
        if (left is None or self.limit is None or unit not in POINT_UNITS
                or self.field+"单位" in conflicts or not 0 <= left <= 100):
            return None
        if isinstance(self.limit, str):
            right = row.get(self.limit)
            if (right is None or not 0 <= right <= 100 or row.get(self.limit+"单位") != unit
                    or self.limit+"单位" in conflicts):
                return None
        else:
            right = self.limit
        return OPS[self.operator](Decimal(str(left)), Decimal(str(right)))


@dataclass(frozen=True)
class ScoreGroup:
    tests: tuple[ScoreTest, ...]
    union: bool

    def state(self, row):
        values = [test.state(row) for test in self.tests]
        if self.union in values:
            return self.union
        return None if None in values else not self.union

    def label(self):
        return ("或" if self.union else "且").join(
            f"{t.field}{t.operator}{t.limit if t.limit is not None else '待核阈值'}" for t in self.tests)


def _score_events(text, predicate):
    """Parse a contiguous expression. Later sentences cannot supply extra operands."""
    previous = False
    for action in _SCORE_ACTION.finditer(text):
        prefix = re.split(r"[，,。；;：:\n]", text[max(0,action.start()-50):action.start()])[-1].strip()
        prefix = _EDIT.sub("", prefix)
        subject = _OWNER.search(prefix.removesuffix("为"))
        if not subject and not _SCORE_PREFIX.fullmatch(prefix):
            continue
        index = action.end()
        while index < len(text) and text[index] in " \t":
            index += 1
        item = predicate.match(text, index)
        if not item:
            continue
        tests, spans, joins = [], [], set()
        issue = ""
        while item:
            field, op, target = item.groups()
            if target == "阈值":
                bound = named_limit(text, field)
                value = bound.value if bound else None
            elif target[0].isdigit():
                value = Decimal(target)
                if not 0 <= value <= 100 or text[item.end():item.end()+1] in ("%","％"):
                    issue = "请核对分值范围及单位，暂不按该条件选取记录。"
            else:
                value = target
            tests.append(ScoreTest(field, op, value))
            spans.append((item.start(), item.end(), field))
            link = _CONNECT.match(text, item.end())
            if not link:
                break
            item = predicate.match(text, link.end())
            if not item:
                if link[1].startswith("或"):
                    issue = "未能核准或条件的全部对象，请分列筛选范围。"
                break
            joins.add(link[1].startswith("或"))
        if len(joins) > 1:
            issue = "同一筛选条件混用且与或，请分步明确条件组合。"
        # An edit embedded in the verb clears the old filter before its new operand binds.
        editing = bool(_EDIT.search(action[0]))
        if editing and not action[0].startswith("筛选条件") and not previous:
            continue
        previous = True
        position = action.end() if editing else action.start()
        yield position, (ScoreGroup(tuple(tests), True in joins), spans, subject[0] if subject else "", issue)


@dataclass(frozen=True)
class SelectionPlan:
    text: str
    categories: tuple[tuple[str,tuple[str,...]], ...] = ()
    owner: str = ""
    issue: str = ""
    scores: tuple[ScoreGroup, ...] = ()

    @property
    def restricted(self):
        return bool(self.categories or self.scores)

    @property
    def pending(self):
        return tuple(t.field for g in self.scores for t in g.tests if t.limit is None)

    def state(self, row):
        """False excludes, None needs review. Unknown values never become hits."""
        unknown=False
        for field,allowed in self.categories:
            label=_NAMES.get(row.get(field))
            if field in row.get("_conflict_fields",()) or not label or label[0]!=field:
                unknown=True
            elif label[1] not in allowed:
                return False
        for group in self.scores:
            state = group.state(row)
            if state is False:
                return False
            unknown |= state is None
        return None if unknown else True

    def describe(self, data, included, warnings):
        labels = ["为".join((field, "或".join(names))) for field,names in self.categories]
        labels = "、".join([*labels, *(g.label() for g in self.scores)])
        n=len(included)
        unknown=sum(self.state(row) is None for row in data)
        if unknown:
            warnings.add(f"筛选字段缺失、冲突、类别或分值单位未核实，待核{unknown}条，未作为命中或明确排除。")
        if unknown==len(data):
            return f"{self.owner}按{labels}筛选，{unknown}条均未能判定，暂不计算占比。"
        ratio=(Decimal(n)*100/len(data)).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
        length=[Decimal(str(r["长度m"])) for r in included if r.get("长度m") is not None and r["长度m"]>0]
        note=f"{self.owner}按{labels}筛选，{len(data)}条中匹配{n}条，记录占比{ratio.normalize():f}%。"
        if length:
            note+=f"匹配记录原列长度合计{sum(length).normalize():f}米。"
        if n!=len(length):
            warnings.add(f"匹配记录另有{n-len(length)}条长度未明或非正，未计入已知长度。")
        if self.owner:
            note+=f"该条件仅用于{self.owner}，其他方案及对照核查保留原范围。"
        if self.owner and re.search(r"人日|人天|工日|费用|资源占用|万元",self.text):
            warnings.add("调整后需核实新范围的人日与费用依据，未将原方案总额移用于其他区段。")
        return note


def clears_population(clause):
    """Range resets are consumed by the scope tool, not worksheet amendments."""
    return bool(_CLEAR.fullmatch(clause) or _CANCEL.fullmatch(clause.upper()))


def _edit_comparisons(text, predicate):
    """Substitute an explicitly named old comparison in place, including within OR."""
    # Keep multi-column expressions intact. A change is local only if the old
    # field/operator/value is unambiguous in earlier user text.
    previous=""
    for line in text.splitlines():
        parts=list(predicate.finditer(line))
        changes=[]
        for old,new in zip(parts,parts[1:]):
            if _EDIT.fullmatch(line[old.end():new.start()]) and old[1]==new[1]:
                changes.append((old,new))
        for old,new in reversed(changes):
            hits=[m for m in predicate.finditer(previous) if m.groups()==old.groups()]
            if len(hits)!=1:
                continue
            hit=hits[0]
            previous=previous[:hit.start()]+new[0]+previous[hit.end():]
            line=line[:old.start()]+new[1]+line[new.end():]
        previous=previous+"\n"+line if previous else line
    return previous


def compile_selection(text, predicate):
    """An explicit replacement starts a new filter. An addition keeps other tests.

    Only remove the superseded predicate tokens, leaving requested columns,
    grouping and operations intact. Do not inspect or rewrite attached files.
    """
    if _EDIT.search(text):
        text=_edit_comparisons(text,predicate)
    categories={}
    issue=owner=""
    boundary=0
    scores = []
    spans = []
    score_events = dict(_score_events(text, predicate))
    cancelled = {m.start():m[1] for m in _CANCEL.finditer(text)}
    updates = {m.start():m[1] for m in _UPDATE.finditer(text)}
    edits={m.start():m for m in _EDIT.finditer(text)}
    selectors={m.start():m for m in _CLAUSE.finditer(text)}
    cleared={m.start():m for m in _CLEAR.finditer(text)}
    unresolved={m.start() for m in _UNRESOLVED.finditer(text)} - selectors.keys()
    for pos in sorted(edits.keys() | selectors.keys() | cleared.keys() | unresolved |
                      score_events.keys() | cancelled.keys() | updates.keys()):
        if pos in updates:
            field = updates[pos]
            hits = [(i, t) for i,g in enumerate(scores) for t in g.tests if t.field == field]
            if len(hits) == 1:
                index, current = hits[0]
                group = scores[index]
                bound = named_limit(text[pos:].splitlines()[0], field)
                tests = tuple(replace(t, limit=bound.value if bound else None)
                              if t is current else t for t in group.tests)
                scores[index] = replace(group, tests=tests)
            elif hits:
                issue = f"{field}有多个筛选界值，请标明要调整的原条件。"
            continue
        if pos in cancelled:
            field = cancelled[pos]
            retained = []
            for group in scores:
                if field not in ("分值","评分","指标"):
                    tests = tuple(t for t in group.tests if t.field != field)
                    if tests:
                        retained.append(ScoreGroup(tests, group.union))
            scores = retained
            if not categories and not scores:
                owner = ""
            continue
        if pos in score_events:
            group, tokens, subject, problem = score_events[pos]
            if subject and owner and subject != owner:
                issue = "请分方案明确各自的筛选条件。"
            owner = subject or owner
            issue = problem or issue
            scores.append(group)
            spans.extend(tokens)
            continue
        if pos in cleared:
            categories.pop(cleared[pos][1],None)
            continue
        if pos in unresolved:
            issue="分类筛选条件未能完整核实，请逐项明确原表中的路面或构造物类别。"
            continue
        if pos in edits:
            edit=edits[pos]
            start=edit.end()
            if not (start in selectors or start in score_events or predicate.match(text,start)):
                continue
            boundary=start
            categories.clear()
            scores.clear()
            issue=owner=""
            continue
        clause=selectors[pos]
        prefix=text[max(0,pos-36):pos]
        subject=_OWNER.search(_EDIT.sub("",prefix).removesuffix("为"))
        if subject:
            if owner and subject[0]!=owner:
                issue="同一张表出现多个方案的分类条件，请分方案列明筛选条件。"
            owner=subject[0]
        labels=[_NAMES[value] for value in re.split(_JOIN,clause["values"])]
        field=labels[0][0]
        if any(f!=field for f,_ in labels) or clause["field"] not in (None,field):
            issue="所选类别与字段不一致，请分别说明路面和构造物条件。"
            continue
        names=tuple(dict.fromkeys(name for _,name in labels))
        if clause["verb"] in ("再加入","追加","补查") and field in categories:
            names=tuple(dict.fromkeys((*categories[field],*names)))
        elif field in categories and categories[field]!=names:
            issue=f"{field}有多项分别限定的条件，请明确保留哪一类或列出并集。"
        categories[field]=names
    # The detail tool receives column names alone for already-bound comparisons.
    # Keeping a consumed comparison would run it twice or revive a cancelled one.
    for start, end, field in reversed(spans):
        if start >= boundary:
            text = text[:start] + field + text[end:]
    if boundary:
        text=predicate.sub(lambda m:m[1],text[:boundary])+text[boundary:]
    if scores:
        # Conditional actions use the original user message in their own tools.
        # Their trigger is not an extra restriction on the table population.
        text = _POLICY.sub(lambda clause: predicate.sub(lambda m: m[1], clause[0]), text)
    return SelectionPlan(text,tuple(categories.items()),owner,issue,tuple(scores))
