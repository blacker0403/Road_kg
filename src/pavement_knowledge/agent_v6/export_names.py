"""Local, spreadsheet-friendly names with an ASCII fallback for old clients."""
from decimal import Decimal
import re
from urllib.parse import quote


def _wan(n):
    return format((Decimal(str(n)) / 10000).normalize(), "f")


def disposition(fallback, project, summary, version):
    name = re.sub(r"[^a-zA-Z0-9\u3400-\u9fff_-]+", "_", project or "").strip("_-")[:24]
    parts = [name or "养护项目"]
    origin = summary.get("origin") or summary.get("as_of_year")
    h = summary.get("horizon_years") or summary.get("horizon")
    if origin and h:
        parts.append(str(origin+1) if h == 1 else f"{origin+1}-{origin+h}")
    total = summary.get("total_budget_yuan", summary.get("total_yuan", summary.get("effective_budget_yuan")))
    if total is not None:
        parts.append(f"总{_wan(total)}万")
    if summary.get("funding_basis") == "minimum":
        parts.append("最低资金反求")
    caps = summary.get("annual_caps_yuan") or []
    if len(caps) > 1 and any(c is not None for c in caps):
        parts.append(f"年{_wan(caps[0])}万" if len(set(caps)) == 1 else "分年限额")
    if summary.get("locked_through_year"):
        parts.append(f"锁至{summary['locked_through_year']}")
    parts.append(version[-8:])
    filename = "_".join(parts) + "." + fallback.rsplit(".", 1)[-1]
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(filename, safe="")}'
