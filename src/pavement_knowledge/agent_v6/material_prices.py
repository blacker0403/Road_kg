"""Local-only method lookup and price checks. Never turn a search hit into an override."""
from collections import Counter, defaultdict
from pathlib import Path
import re
import unicodedata


# Related techniques improve recall only. Different materials, layers and
# performance requirements still require an engineer to review comparability.
_RELATED = (
    ("微表处", "超级微表处", "超级微表", "稀浆封层"),
    ("薄层罩面", "超薄磨耗层", "精细抗滑磨耗层", "高韧超薄磨耗层"),
    ("铣刨重铺", "单层铣刨重铺", "双层铣刨重铺", "挖补", "单层挖补", "双层挖补", "罩面修复"),
    ("超粘磨耗层", "超黏磨耗层"),
    ("HET-P", "HET–P"),
)
_METHODS = ("Novachip", "就地热再生", "UHPP高性能排水路面", "含砂雾封层", "EST抗滑封层")
_NAMES = {s.casefold(): s for s in (*_METHODS, *(n for group in _RELATED for n in group))}
_NAME = re.compile("|".join(re.escape(n) for n in sorted(_NAMES, key=len, reverse=True)), re.I)
_COST = re.compile(r"(?<![\d.,~至\-])(?P<lo>\d+(?:\.\d+)?)(?:\s*[-–—~至]\s*(?P<hi>\d+(?:\.\d+)?))?"
                   r"\s*元\s*[/／]\s*(?:平方米|平米|m\s*(?:\^?2))(?![0-9a-z])", re.I)


def methods(text):
    return tuple(dict.fromkeys(_NAMES[m[0].casefold()] for m in _NAME.finditer(text)))


def related_terms(query):
    requested = methods(query)
    return tuple(dict.fromkeys(n for group in _RELATED if set(group).intersection(requested)
                               for n in group if n not in requested))


def _price(text):
    matches = list(_COST.finditer(unicodedata.normalize("NFKC", text)))
    if len(matches) != 1:
        return None
    m = matches[0]
    low, high = float(m["lo"]), float(m["hi"] or m["lo"])
    if 0 < low <= high < float("inf"):
        return low, high


def price_pairs(body):
    """Only align equal-width price rows, or one method and one explicit amount per line."""
    lines = [line.strip() for line in body.strip().splitlines() if line.strip()]
    if not lines:
        return
    head = [cell.strip() for cell in lines[0].strip("|").split("|")]
    for line in lines:
        if "|" not in line:
            names = methods(line)
            if len(names) == 1 and (price := _price(line)):
                yield names[0], price
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != len(head) or not re.match(r"^(?:参考)?(?:单价|价格|造价|费用)", cells[0]):
            continue
        for title, cell in zip(head[1:], cells[1:], strict=True):
            names = methods(title)
            if len(names) == 1 and (price := _price(cell)):
                yield names[0], price


def catalog_hits(project, catalog, query):
    """Search the current derived chunks as well as original registered filenames."""
    from .knowledge_index import _materials
    needle = query.strip().casefold()
    if not needle:
        return catalog
    direct, expanded = set(methods(query)), set(related_terms(query))
    by_id = {item["id"]: item for item in catalog}
    matches = {}
    for item, chunks in _materials(Path(project), False):
        if item["id"] not in by_id:
            continue
        hits = []
        for chunk in chunks:
            text = chunk.get("text") or ""
            if not isinstance(text, str):
                continue
            names = methods(text) if direct else ()
            hit = next((s for s in names if s in direct), None)
            related = next((s for s in names if s in expanded), None) if not hit else None
            pos = text.casefold().find(needle)
            if pos < 0 and not (hit or related):
                continue
            if pos < 0:
                pos = text.casefold().find((hit or related).casefold())
            begin = max(0, pos - 48)
            price = any(n in direct or n in expanded for n, _ in price_pairs(text))
            hits.append((int(not price), int(bool(related)), dict(
                locator=chunk.get("locator"), excerpt=text[begin:begin+400], related_method=related,
                ocr=bool(chunk.get("ocr", False)))))
        if hits:
            hits.sort(key=lambda row: row[:2])
            matches[item["id"]] = [h[-1] for h in hits[:3]]
    return [row | {"hits": matches.get(row["id"], ())} for row in catalog
            if row["id"] in matches or needle in row["filename"].casefold()]


def applied_prices(rows, config, request, parameters):
    """Persist the priced method and amount from this run, independent of later uploads."""
    used = Counter((r["scheduled_method_id"],r["base_price_yuan_m2"])
                   for row in rows for r in (row.get("interventions") or [row]) if r.get("scheduled_method_id"))
    basis = {"hi": "上限价", "mid": "中位价", "lo": "下限价"}[request.cost_basis]
    result = []
    for (key, amount), count in sorted(used.items()):
        spec = config["treatments"][key]
        if parameters and key in parameters.planning.scenarios:
            reason = "项目情景指定价"
        elif parameters and key in parameters.rates:
            reason = "项目报价 · " + basis
        elif spec["source_kind"] == "template_engineering_scenario":
            reason = "工程情景参考价"
        else:
            reason = "参考" + basis + " · " + spec["source_ref"]
            if spec["source_kind"] == "empirical_v3_2_proxy":
                reason += " · 代用超级微表参考价，须核当地报价"
        result.append(dict(method_id=key, method=spec["name"], applied_yuan_m2=amount, basis=reason, units=count,
                           setup_yuan=spec["setup_yuan"] if request.include_setup_cost else 0))
    return result


def compare_prices(project, applied, rows, year):
    """Re-read live evidence at the first planning year. Never use it as a prediction feature."""
    from .knowledge_index import _materials
    locations = defaultdict(set)
    for r in rows:
        location = (r.get("route_id"), r.get("region_name"), r.get("segment_id"))
        for action in r.get("interventions") or (r,):
            if key := action.get("scheduled_method_id"):
                locations[key].add(location)
    entries = []
    project = Path(project)
    for item, chunks in _materials(project, False):
        available = item.get("available_year")
        if available is None or available > year or (item.get("source_year") or 0) > year:
            continue
        for part in chunks:
            text = part.get("text")
            if not isinstance(text, str) or part.get("chunk_kind") in {"description", "vision"}:
                continue
            for name, (low, high) in price_pairs(text):
                entries.append((item, name, low, high, part.get("locator"), bool(part.get("ocr"))))
    live = {item["id"]: item for item, _ in _materials(project, True)}
    matches = []
    for chosen in applied:
        aliases = related_terms(chosen["method"])
        for item, name, low, high, locator, ocr in entries:
            direct = chosen["method"].casefold() == name.casefold()
            if not direct and name not in aliases:
                continue
            if live.get(item["id"]) != item:
                continue
            if not any(all(item.get(field) is None or item[field] == actual for field, actual in zip(
                    ("route_id", "region", "segment_id"), location, strict=True))
                       for location in locations[chosen["method_id"]]):
                continue
            matches.append(dict(**chosen, document_method=name, doc_id=item["id"], filename=item.get("filename"),
                                source_year=item.get("source_year"), available_year=item["available_year"],
                                route=item.get("route_id"), region=item.get("region"), segment_id=item.get("segment_id"),
                                location=locator, low=low, high=high, related=not direct, ocr=ocr))
    return matches
