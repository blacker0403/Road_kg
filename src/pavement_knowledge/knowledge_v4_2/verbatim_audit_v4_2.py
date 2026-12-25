"""Bind each clause to a specific edition, file and inclusive line range."""
from pathlib import Path

from pavement_knowledge.core.io import read_yaml
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span

from . import ANCHORS, ROOT

# Also retain the two requested locator ranges whose content differs from the
# requested clause number. They must not silently replace the actual clauses.
_SPANS = {
    "JTG 5142-2019 公路沥青路面养护技术规范": {
        "§12.1.4": "2089", "§12.2.2(3)": "2107", "§12.4.2(3)": "2175",
        "§12.4.5": "2181", "§13.0.5": "2197-L2203", "§13.0.5(2)–13.0.7": "2201-L2207",
    },
    "JTG 5421-2018 公路沥青路面养护设计规范": {
        "§4.2.3": "292", "§4.3.1": "296", "§5.4.5": "556-L565",
        "表5.5.2-2": "586-L601", "§5.5.3": "603", "§5.6.2": "609",
        "§5.6.3": "611", "表5.6.2": "618-L623", "§A.2.7": "961",
    },
    "JTG 5210-2018 公路技术状况评定标准": {"§7.4.8": "704-L718"},
}
LOCATORS = {
    f"{name.rsplit(' ', 1)[0]} {clause}": f"data/standard/{name}.md#L{span}"
    for name, clauses in _SPANS.items() for clause, span in clauses.items()
}


def audit_v4_2(path=None, root=ROOT):
    root = Path(root)
    doc = read_yaml(Path(path) if path else root / ANCHORS.relative_to(ROOT))
    anchors, failed = {}, []
    for item in doc["anchors"]:
        key, locator = item["id"], item["source_locator"]
        if (key in anchors or LOCATORS.get(key) != locator
                or item.get("review_status") not in {"pending_review", "approved"}
                or item.get("authority_tier") not in {"mandatory_normative_rule", "advisory_normative_rule",
                                                       "reference_only"}
                or not isinstance(item.get("rule_scope"), str) or not item["rule_scope"].strip()
                or not check_span(locator, item["raw_source_excerpt"], root)):
            failed.append(key)
        anchors[key] = item
    failed.extend(sorted(LOCATORS.keys() - anchors.keys()))
    if doc.get("transform_version") != "knowledge_v4_2":
        failed.append("transform_version")
    return dict(passed=not failed, mismatches=len(failed), failed=failed,
                spans=len(doc["anchors"]), anchors=anchors)
