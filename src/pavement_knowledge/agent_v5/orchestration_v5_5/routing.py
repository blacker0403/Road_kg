"""Separate user tasks from the available source material and retained session history."""
from __future__ import annotations

from dataclasses import dataclass
import re

_TOPIC = re.compile(r"^(?:请)?(?:另一个问题|换个问题|换一个问题|新问题|重新开始|开始新任务)[，。,:：\s]+")
_TABLE_ONLY = re.compile(r"(?:仅|只)(?:做|要)?(?:摘录|列出|统计|汇总|列原值|查原表|看原表)")
# The worksheet parser validates all schema fields again. These are routing hints only.
_SHEETS = {
    "新增额度": ("投资","分期","支出","拨款","扣减","余额","结转","额度"),
    "基期摘录": ("情景","外推","预测","推算","扣分","衰减率","折减"),
    "作业范围": ("单价","估价","核价","工程量","含税","造价","费用"),
    "建议年度": ("排期","开工","交接安排","施工窗口","交付日","交件","工期","班组"),
    "代号": ("候选","组合","比选","效果优先","取舍","推荐","甲乙丙","经费上限","工时上限"),
}
_COMMON = ("工作单","附单","方案","按随件试算")


def label_references(requests, attachments):
    """Mask a source name before any parser can mistake its digits or words for a constraint."""
    names = sorted({x["filename"] for x in attachments if x["filename"]}, key=lambda n:(-len(n),n))
    if not names:
        return requests
    tags = {name:f"〔随件#{i}〕" for i,name in enumerate(names)}
    pattern = re.compile("|".join(map(re.escape, names)))
    return [pattern.sub(lambda m: tags[m[0]], q) for q in requests]


def original_only(turn):
    """The same source restriction governs files and unmatched user statements."""
    return bool(re.search(r"(?:只|仅)(?:看|查|核对?|用|采用|依照|依据|使用|按|以)(?:检测)?原表", turn))


def selected_documents(requests, materials, attachments):
    """Bind the same active file selection before any tool can read a document.

    Preserve empty slots when filtering. Otherwise a subsequent file would take
    the removed file's index and a worksheet could be attributed to a wrong name.
    """
    docs = materials.split("〔独立随件分隔〕")
    tags = label_references([a["filename"] for a in attachments], attachments)
    for turn in reversed(requests):
        if original_only(turn):
            return ""
        if any(t in turn for t in ("全部随件","所有随件","所有附件","全部附件")):
            break
        selected = {i for i,tag in enumerate(tags) if tag and tag in turn}
        if selected:
            if len(docs)!=len(tags):
                return ""
            return "〔独立随件分隔〕".join(doc if i in selected else "" for i,doc in enumerate(docs))
    return materials


def scope_issue(sheet, rows):
    """Enforce declarations of applicability. Mere mentions in data rows do not set scope."""
    if not sheet or not rows:
        return ""
    labels = "\n".join(line for line in sheet.splitlines() if "|" not in line)
    directions = set(re.findall(r"(上行|下行|全幅)(?:方向)?专用", labels))
    directions.update(re.findall(r"(?:适用方向|限定方向|仅适用(?:于)?)\s*[:：]?\s*(上行|下行|全幅)", labels))
    routes = set(re.findall(r"(?:适用路线|限定路线)(?:编码)?\s*[:：]?\s*([GS]\d{1,6})(?!\d)",labels.upper()))
    for key,declared in (("方向",directions),("路线",routes)):
        if declared and (len(declared) != 1 or any(str(r.get(key,"")).upper() not in declared for r in rows)):
            return f"工作单限定的{key}与本轮记录未能唯一配对，未套用该单。请核对适用范围。"
    return ""


def topic(requests):
    """Return the new task's offset and turns, retaining the original conversation on disk."""
    for i in range(len(requests)-1,-1,-1):
        match = _TOPIC.match(requests[i])
        if match and (first := requests[i][match.end():].strip()):
            return i,[first,*requests[i+1:]]
    return 0,requests


@dataclass(frozen=True)
class Materials:
    statistical: str = ""
    worksheet: str = ""
    anchors: str = ""
    table_only: bool = False
    ambiguous: bool = False


def route(requests, materials, attachments=()):
    """Only a user request selects a capability. An uploaded sheet cannot select itself."""
    text = "\n".join(requests)
    last_narrow = max((i for i,q in enumerate(requests) if _TABLE_ONLY.search(q)), default=-1)
    if last_narrow >= 0:
        # A second explicit task may follow a limited extraction in the same message.
        extra = re.split(r"(?:另外|还要|同时请|再请)", requests[last_narrow])[1:]
        tail = "\n".join([*extra,*requests[last_narrow+1:]])
        if not any(k in tail for k in (*_COMMON,"候选","比选","条款","规范","节选","经费上限","工期")):
            return Materials(table_only=True)
    statistical = []
    sheets = []
    docs = materials.replace("｜","|").split("〔独立随件分隔〕")
    for index,doc in enumerate(docs):
        # Keep explicit reporting conventions separate from arbitrary attachment prose.
        if "附带统计要求" in doc or "统计要求" in text and "附件" in text:
            statistical.append(doc)
        heads = {line.strip().lstrip("|").partition("|")[0].strip() for line in doc.splitlines()
                 if "|" in line}.intersection(_SHEETS)
        matched = any(k in text for h in heads for k in _SHEETS[h])
        if heads and (matched or any(k in text for k in _COMMON)):
            sheets.append((index, doc, matched, len(heads)))
    # A document boundary never supplies a missing header, resource ceiling or row.
    # Exact file selection is local. Never project names or source text to the model.
    if sheets and attachments and len(docs)==len(attachments):
        tags = label_references([a["filename"] for a in attachments],attachments)
        for q in reversed(requests):
            named = [s for s in sheets if tags[s[0]] in q]
            if named:
                sheets = named
                break
    if len(sheets)>1 and (specific := [s for s in sheets if s[2]]):
        sheets = specific
    ambiguous = bool(sheets and (len(sheets)>1 or sheets[0][3]>1 or
                                 (attachments and len(docs)!=len(attachments))))
    # Unrelated material may neither add an excerpt nor change the target metric.
    citations = any(k in text for k in ("节选","原文","依据","条款","条文","标准","规范","JTG","JTD"))
    worksheet = sheets[0][1] if sheets and not ambiguous else ""
    return Materials("\n".join(statistical),worksheet,materials if citations else "",
                     ambiguous=ambiguous)
