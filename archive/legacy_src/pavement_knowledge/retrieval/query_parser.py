import re
import unicodedata


def norm(text):
    return unicodedata.normalize("NFKC", text).upper().replace(" ", "")


def parse(text, routes, taxonomy, concepts):
    query = norm(text)
    contradictory = False
    route_ids = {r["route_id"] for r in routes if norm(r["route_id"]) in query}
    if not route_ids:
        names = {
            r["route_id"] for r in routes if norm(r["display_name"].split()[0]) in query
        }
        codes = {
            r["route_id"]
            for r in routes
            if re.search(re.escape(r["route_code"]) + r"(?!\d)", query)
        }
        contradictory = bool(names and codes and not names & codes)
        route_ids = names & codes if names and codes else names | codes
    matches = []
    for item in taxonomy:
        for term in [item["id"], item["standard_name"], *item["aliases"]]:
            if norm(term) in query:
                matches.append((norm(term), item["id"]))
    treatments = sorted(
        {
            k
            for term, k in matches
            if not any(term != other and term in other for other, _ in matches)
        }
    )
    lane = re.search(r"(?:车道([A-Z])|([A-Z])车道)", query)
    indicators = [
        i["indicator_code"]
        for i in concepts["performance_indicators"]
        if i["indicator_code"] in query
    ]
    if "PCI" in query:
        indicators.append("PCI_REPAIRED" if "修补" in query else "PCI_STANDARD")
    distresses = [
        d["id"]
        for d in concepts["distress_types"]
        if any(norm(x) in query for x in [d["name_cn"], *d.get("aliases", [])])
    ]
    spaced = unicodedata.normalize("NFKC", text).upper()
    stakes = [
        int(k) * 1000 + float(m)
        for k, m in re.findall(r"K\s*(\d+)\s*\+\s*(\d{1,3}(?:\.\d+)?)", spaced)
    ]
    return dict(
        route_ids=sorted(route_ids),
        route_ambiguous=len(route_ids) > 1 or contradictory,
        directions=[
            v for name, v in (("上行", "UP"), ("下行", "DOWN")) if name in query
        ],
        lane=next((v for v in lane.groups() if v), None) if lane else None,
        stakes=stakes,
        years=sorted(
            {int(x) for x in re.findall(r"(?<!\d)((?:19|20)\d{2})\s*年", spaced)}
        ),
        indicators=sorted(set(indicators)),
        distresses=distresses,
        treatment_ids=treatments,
    )
