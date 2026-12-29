"""Route-based L1 assumptions shared by onboarding and rolling planning."""
import re

_HIGHWAY_CODE = re.compile(r"(?<![A-Za-z0-9])[GS][0-9]+(?![A-Za-z0-9])", re.IGNORECASE)
INFERRED_GRADE_SOURCE = "route_inferred_l1"
INFERRED_GRADE_NOTE = "公路等级按项目默认前提暂定（待L2复核）"
INFERRED_GRADE_GAP = "公路技术等级待L2核认"
MISSING_GRADE_LABELS = frozenset(("", "unknown", "待核", "等级待核", "未知", "未提供", "缺失", "—", "-"))


def infer_highway_grade(route_id: str, source: str = "") -> str | None:
    """A project screening assumption only. Route codes do not certify technical grade."""
    route = str(route_id)
    if _HIGHWAY_CODE.search(route) or "高速" in route or "高速" in str(source):
        return "expressway"
    return None
