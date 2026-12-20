"""Compile explicit table selections in order. Project authorization is resolved separately."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re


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


@dataclass(frozen=True)
class SelectionPlan:
    text: str
    categories: tuple[tuple[str,tuple[str,...]], ...] = ()
    owner: str = ""
    issue: str = ""

    def state(self, row):
        """False excludes, None needs review. Unknown values never become hits."""
        unknown=False
        for field,allowed in self.categories:
            label=_NAMES.get(row.get(field))
            if field in row.get("_conflict_fields",()) or not label or label[0]!=field:
                unknown=True
            elif label[1] not in allowed:
                return False
        return None if unknown else True

    def describe(self, data, included, warnings):
        labels="、".join(field+"为"+"或".join(names) for field,names in self.categories)
        n=len(included)
        unknown=sum(self.state(row) is None for row in data)
        if unknown:
            warnings.add(f"分类字段缺失、冲突或类别未识别，待核{unknown}条，未作为命中或明确排除。")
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
            note+=f"分类条件仅用于{self.owner}，其他方案及对照核查保留原范围。"
        if self.owner and re.search(r"人日|人天|工日|费用|资源占用|万元",self.text):
            warnings.add("调整后需核实新范围的人日与费用依据，未将原方案总额移用于其他区段。")
        return note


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
    edits={m.start():m for m in _EDIT.finditer(text)}
    selectors={m.start():m for m in _CLAUSE.finditer(text)}
    cleared={m.start():m for m in _CLEAR.finditer(text)}
    unresolved={m.start() for m in _UNRESOLVED.finditer(text)} - selectors.keys()
    for pos in sorted(edits.keys() | selectors.keys() | cleared.keys() | unresolved):
        if pos in cleared:
            categories.pop(cleared[pos][1],None)
            continue
        if pos in unresolved:
            issue="分类筛选条件未能完整核实，请逐项明确原表中的路面或构造物类别。"
            continue
        if pos in edits:
            edit=edits[pos]
            start=edit.end()
            if not (start in selectors or predicate.match(text,start)):
                continue
            boundary=start
            categories.clear()
            issue=owner=""
            continue
        clause=selectors[pos]
        prefix=text[max(0,pos-36):pos]
        subject=_OWNER.search(_EDIT.sub("",prefix))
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
    if boundary:
        text=predicate.sub(lambda m:m[1],text[:boundary])+text[boundary:]
    return SelectionPlan(text,tuple(categories.items()),owner,issue)
