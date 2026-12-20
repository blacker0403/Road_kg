"""Publish calculated fields from tools. Keep qualitative model guidance distinct from local facts."""
from __future__ import annotations

from dataclasses import dataclass
import re
from unicodedata import normalize

from .private_qwen import Decision

# Model-generated quantities do not belong in narrative slots. All reported measurements,
# prices and scenario outputs are rendered from their local structured source.
_SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]")
_NUMBER = re.compile(r"[0-9]|[零〇一二两三四五六七八九十百千万亿]+点[零〇一二三四五六七八九]+")
_ALIAS = re.compile(r"(?:线路|片区|区段)\d+|(?<![a-zA-Z])[DLRPBS]\d+")
_UNAVAILABLE = re.compile(r"(?:没有|无|暂无)(?:更多|新增|其他|补充)(?:的)?(?:资料|信息|数据|事实)|无法提供")
_ALLOWED_CODES = re.compile(r"(?<![a-zA-Z])(?:SMAA-2|L[123])(?!\w)")


@dataclass(frozen=True)
class Guidance:
    question: str = ""
    explanation: str = ""
    withheld: int = 0


def _finish(text, *, ask=False):
    value = text.strip()
    if not value:
        return ""
    if ask:
        questions=[m.group().strip() for m in _SENTENCE.finditer(value) if m.group().endswith(("?","？"))]
        if len(questions)!=1 or not value.endswith(("?","？")):
            return ""
        question=questions[0]
        # A question cannot double as a channel to invent quantities or report a result.
        if len(question)>72 or _NUMBER.search(normalize("NFKC",question)):
            return ""
        return question
    return "".join(m.group() for m in _SENTENCE.finditer(value) if m.group().endswith(("。", "!", "！")))


def compose(decision: Decision, history, *, allow_question=True):
    """Never use values from free prose as scoring, approval, status or tool parameters."""
    q = _finish(decision.question, ask=True) if allow_question else ""
    previous = {t["result"].get("clarification", "") for t in history}
    if q.replace("?", "？") in previous:
        q = ""
    rejected, kept = 0, []
    for match in _SENTENCE.finditer(_finish(decision.explanation)):
        sentence = match.group().strip()
        check = _ALLOWED_CODES.sub("", _ALIAS.sub("", sentence))
        if _NUMBER.search(normalize("NFKC", check)):
            rejected += 1
        elif sentence and sentence not in kept:
            kept.append(_ALIAS.sub("对应组", sentence))
    return Guidance(q.replace("?", "？"), "".join(kept), rejected)


def accept_questions(followups):
    return not any(_UNAVAILABLE.search(s) for s in followups)
