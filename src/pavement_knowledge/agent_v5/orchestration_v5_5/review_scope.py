"""Keep declared facility events separate from the survey population."""
from __future__ import annotations

import re

_FACILITY = re.compile(r"(?:[零一二三四五六七八九十百两\d]+(?:处|个|座|条))?"
                       r"(?:枢纽互通|互通立交|互通|收费站|服务区|枢纽|连接线|匝道|隧道|桥梁)")
_ACTION = ("投用", "投入使用", "通车", "开通", "启用", "停用", "拆除", "改扩建", "投入运营")
_SEPARATOR = re.compile(r"([，,。；;\n])")


def baseline_requested(text):
    return ("参考效力" in text or "基准" in text and any(
        k in text for k in ("重建","重新建立","失效","外部条件","基准复核","复核基准","可比性","基准有效性")))


def declarations(text):
    """Return the smallest event clauses, without treating imported prose as a request."""
    for clause in _SEPARATOR.split(text)[::2]:
        names = _FACILITY.findall(clause)
        if names and any(k in clause for k in _ACTION):
            yield clause, names


def observation_text(text, *, review=False):
    if not review and not baseline_requested(text):
        return text
    omitted = {c for c,_ in declarations(text) if not any(
        k in c for k in ("只看","仅看","只查","仅查","只统计","仅统计","原表范围","统计范围"))}
    return "".join(c for c in _SEPARATOR.split(text) if c not in omitted) if omitted else text


def completed_projects(text):
    """A facility being open is not a request for completed maintenance projects."""
    if "已完工" not in text:
        return False
    events = {c for c,_ in declarations(text)}
    return any("已完工" in part and part not in events for part in _SEPARATOR.split(text)[::2])
