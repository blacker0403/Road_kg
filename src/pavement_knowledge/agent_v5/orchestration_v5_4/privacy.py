"""Local egress policy. Never send pasted material or silently drop a project filter."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import json
import re
from unicodedata import normalize

import duckdb

from .. import ROAD, mounted_database
from ..workspace_manager import WorkspaceManager

_CREDENTIAL = re.compile(
    r"(?ai)(?:\b(?:authorization|proxy-authorization|x-api-key|api[_ -]?key|access[_ -]?token|password|passwd|"
    r"secret|bearer|token)\b|密码|密钥|口令|令牌)[\"']?\s*(?:[:=]\s*|\s+)[\"']?\S{3,}"
    r"|\b(?:sk-[\w-]{12,}|gh[pousr]_[\w]{16,}|AKIA[A-Z0-9]{16})\b|-----BEGIN [\w ]*PRIVATE KEY-----"
    r"|https?://[^/\s:@]+:[^/\s@]+@")
_PII = re.compile(r"(?i)(?<!\d)(?:\+?86[- ]?)?1[3-9]\d(?:[ -]?\d{4}){2}(?!\d)"
                  r"|(?<!\d)\d{6}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dX](?!\d)"
                  r"|[\w.+-]+@[\w-]+(?:\.[a-z0-9-]+)+|(?:家庭住址|身份证号|联系电话|联系人姓名)\s*[:=]\s*\S+")
_NORM = re.compile(r"(?i)规范原文|条文原文|条款全文|原文摘录|第[一二三四五六七八九十百\d]+[章节条]\s+|(?:^|\n)\s*\d+\.\d+\.\d+\s+")
_RAW = re.compile(r'(?i)["\x27]?(?:raw_values_json|raw_clause|raw_text|source_locator|source_record_id)["\x27]?\s*[:=]')
_PATH = re.compile(r"(?i)(?:/(?:Users|home|private|var|Volumes|tmp)/|[a-z]:\\(?:Users|data)\\)\S+")


@dataclass(frozen=True)
class PrivacyDecision:
    allowed: bool
    text: str
    reason: str | None = None


def _table(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    widths = Counter()
    headings = {"姓名","联系方式","编号","地区","路线名称","检测日期","检测年份","单位","桩号",
                "route_id","segment_id","year","direction_code","lane_code"}
    header_shapes = set()
    for line in lines:
        for delim in ("\t", "|", ",", ";", "，", "  "):
            cells = [s.strip() for s in line.strip("|").split(delim)]
            if len(cells) < 2:
                continue
            # A repeated sentence containing the words 路线 and 里程 is not
            # itself tabular evidence. Require data-shaped cells or a header.
            shape = delim, len(cells)
            names = {c.strip('"').casefold() for c in cells}
            recognized = headings | {"路线", "方向", "里程", "车道", "pci", "rqi", "rdi", "pqi", "sri", "pbi"}
            header = len(names & recognized) >= 2 and all(len(c) <= 32 and not re.search(r"[。！？?]",c) for c in cells)
            if header or names & headings:
                header_shapes.add(shape)
            if (shape in header_shapes or delim in ("\t", "|")
                    or any(re.fullmatch(r"-?\d+(?:\.\d+)?%?|K\d+\+\d+(?:\.\d+)?", c, re.I) for c in cells)):
                widths[shape] += 1
        if len(line.split()) >= 3 and sum(s.replace(".", "").isdecimal() for s in line.split()) >= 2:
            widths["space", len(line.split())] += 1
    return any(n >= 2 for n in widths.values()) or (len(lines) >= 2 and "\t" in text and bool(widths))


def screen(text, aliases=None):
    value = normalize("NFKC", text)
    # Secrets are tested before masking, even if an alias happens to overlap a credential.
    for pattern, reason in ((_CREDENTIAL, "credential"), (_PII, "pii"), (_RAW, "raw_record"), (_PATH, "local_path")):
        if pattern.search(value):
            return PrivacyDecision(False, "", reason)
    if _table(value):
        return PrivacyDecision(False, "", "table")
    marker = _NORM.search(value)
    if marker and len(value) - marker.start() >= 180:
        return PrivacyDecision(False, "", "normative_excerpt")
    if aliases:
        text = replace_aliases(text, aliases)
    return PrivacyDecision(True, text)


PRIVATE_KEYS = {"raw_text", "raw_values_json", "raw_clause", "source_locator", "source_record_id",
                "authorization", "api_key", "password", "access_token", "secret", "x-api-key"}


def private_payload(value):
    """Inspect all JSON members, including overwritten keys and escaped string values."""
    if isinstance(value, dict):
        return any(not isinstance(k, str) or not screen(k).allowed or
                   normalize("NFKC", k).casefold() in PRIVATE_KEYS or private_payload(v)
                   for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return any(private_payload(v) for v in value)
    if type(value) is int:
        return bool(_PII.search(str(value)))
    if not isinstance(value, str):
        return False
    if value.lstrip().startswith(("{", "[")):
        try:
            # Returning a list of singletons preserves duplicate keys until protocol validation.
            obj = json.loads(value, object_pairs_hook=lambda pairs: [{k: v} for k, v in pairs])
            return private_payload(obj)
        except RecursionError:
            return True
        except ValueError:
            pass
    return not screen(value).allowed


def private_history(ctx):
    """Only locally generated fixed-width references can look like telephone numbers by accident."""
    def header(obj):
        if not isinstance(obj, dict):
            return obj
        out = dict(obj)
        for key in ("checkpoint_id", "parameter_version", "artifact_id"):
            values = out.get(key)
            ids = values if isinstance(values, list) else [values]
            if all(isinstance(v, str) and re.fullmatch(r"[a-f0-9]{32}(?:[a-f0-9]{32})?", v) for v in ids):
                out.pop(key, None)
        for field in ("records", "deliveries", "compact_receipts", "observations"):
            if isinstance(out.get(field), list):
                out[field] = [header(item) for item in out[field]]
        for field in ("active", "runtime_status"):
            if isinstance(out.get(field), dict):
                out[field] = header(out[field])
        return out

    if private_payload(ctx.brief.model_dump()) or private_payload(header(ctx.summary)):
        return True
    for row in ctx.history:
        content = row.get("body")
        if row.get("runtime") or row["speaker"] == "observation":
            content = header(json.loads(content))
        if private_payload(content) or private_payload(row.get("thought")) or private_payload(row.get("actions")):
            return True
    return False


def replace_aliases(text, aliases):
    keys = sorted((k for k in aliases if k), key=lambda s: (-len(s), s))
    if not keys:
        return text
    terms = {k.casefold():aliases[k] for k in keys}
    return re.sub("|".join(_pattern(k) for k in keys), lambda m: terms.get(m[0].casefold(), "当前工程"), text, flags=re.I)


def _pattern(key):
    token = re.escape(key)
    return r"(?<![a-zA-Z0-9_-])"+token+r"(?![a-zA-Z0-9_-])" if key.isascii() else token


def matches(text, value):
    return bool(value and re.search(_pattern(value), text, re.I))


@lru_cache(maxsize=8)
def _segments(root,project,version):
    # Index once per immutable project version. Only aliases actually mentioned enter the prompt.
    return tuple(sorted(WorkspaceManager(root).segment_routes(project)))


def route_dictionary(manager, meta):
    if meta.data_source == "project_parquet":
        names, values = manager.imported_names(meta)
        raw = meta.history_coverage.get("raw_attached",{})
        extra = [(r,r,n) for r,n in raw.get("route_names",())]
        return [*names,*extra],{key:raw.get(key,values.get(key,())) for key in ("region_name","direction_code")}
    if meta.project_id == ROAD:
        with duckdb.connect(str(mounted_database()),read_only=True) as db:
            routes = db.execute("SELECT route_id, route_code, raw_route_name FROM routes ORDER BY route_id").fetchall()
            directions = db.execute("""SELECT DISTINCT direction_code FROM inspections
                                     WHERE direction_code IS NOT NULL ORDER BY direction_code""").fetchall()
            return routes, {"direction_code":[r[0] for r in directions]}
    return (), {}


def project_aliases(manager, meta, text=""):
    raw = meta.history_coverage.get("raw_attached",{})
    routes = set(meta.route_ids) | set(raw.get("route_ids",()))
    names, values = route_dictionary(manager,meta)
    routes.update(rid for rid,_,_ in names)
    pairs = {key:f"线路_{i}" for i,key in enumerate(sorted(routes),1)}
    for rid,code,name in names:
        for key in (code,name):
            if key:
                pairs.setdefault(key,pairs[rid])
    for i, name in enumerate(values.get("region_name", ()), 1):
        pairs.setdefault(name,f"片区_{i}")
    if text:
        folded = text.casefold()
        segments = _segments(manager.projects_root,meta.project_id,meta.data_version)
        for i,key in enumerate((*segments,*raw.get("segment_ids",())),1):
            if key.casefold() in folded and matches(text,key):
                pairs.setdefault(key,f"单元_{i}")
    for key in (meta.display_name, meta.project_id, meta.source_file):
        if key and key not in pairs:
            pairs[key] = "当前工程"
    return pairs

