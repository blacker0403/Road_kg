"""Explicit year/direction selections shared by the scope and table parsers."""
import re


_PAIR = re.compile(r"(?<!\d)(20\d{2})年?(?:度)?(?:的)?(上行|下行|全幅)(?:方向)?")
_JOIN = re.compile(r"(?:、|，|,|和|与|及|以及|并|同时|还有|另)+(?:只查|仅查|只看|仅看|只统计|仅统计|查)?")


def year_direction_pairs(text: str) -> frozenset[tuple[int, str]]:
    """Preserve explicitly enumerated pairs. Separate year and direction lists stay independent."""
    q = re.sub(r"\s+", "", text)
    selected = set()
    matches = list(_PAIR.finditer(q))
    for left, right in zip(matches, matches[1:]):
        if _JOIN.fullmatch(q[left.end():right.start()]):
            selected.update((int(m[1]), m[2]) for m in (left, right))
    return frozenset(selected)
