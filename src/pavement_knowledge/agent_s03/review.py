"""Review policy and the public, paginated view of a preflight."""

from . import dictionary_for, preview
from .coverage import coverage


def dictionary(base, sheets):
    result = dict(base)
    for signature, entry in dictionary_for([s for s in sheets if s["selected"]]).items():
        prior = base.get(signature, {})
        mapping = prior.get("mapping", {}) | entry["mapping"]
        conflicts = set(prior.get("conflicts", [])) - entry["mapping"].keys()
        if "stake_unit" in entry:
            conflicts.discard("桩号单位")
        conflicts.update(entry.get("conflicts", []))
        merged = prior | entry | {"mapping": mapping, "conflicts": sorted(conflicts)}
        for label in conflicts:
            if label == "桩号单位":
                merged.pop("stake_unit", None)
            else:
                mapping.pop(label, None)
        result[signature] = merged
    return result


def _sources(facts):
    return {s["id"] for f in facts.values() for s in f["sources"]}


def _decision(fact):
    return fact["state"], fact["primary_source_id"], fact["pci"]


def review(draft, paths, base, restored):
    before = {f["id"]: f for f in base["facts"]}
    if restored:
        data = dict(summary=restored["summary"], facts=restored["facts"], issues=restored["issues"])
    else:
        data = preview(paths, draft["sheets"], base["facts"])
    after = {f["id"]: f for f in data["facts"]}
    retained = 0
    if not restored:
        choices = {key for s in draft["sheets"] if s["selected"] for key in s["resolutions"]}
        destination = next((s["id"] for s in draft["sheets"] if s["selected"]), None)
        conflicts = {i["fact_id"]: i for i in data["issues"] if i["code"] == "conflict" and i.get("fact_id")}
        for key, fact in after.items():
            prior = before.get(key)
            if key in choices:
                fact.pop("pending_conflict", None)
            if fact["state"] == "conflict" and prior and prior["state"] == "observed":
                # Keep the discrepancy visible. Only the previously accepted
                # cell may contribute until a reviewer chooses a replacement.
                for field in ("state", "primary_source_id", "pci"):
                    fact[field] = prior[field]
                fact["pending_conflict"] = True
            if not fact.get("pending_conflict"):
                continue
            retained += 1
            if key not in conflicts:
                issue = dict(
                    code="conflict",
                    message="基版存在未解决的异值，暂沿用已采信值。",
                    fact_id=key,
                    sources=fact["sources"],
                    row=fact["sources"][-1]["row"],
                )
                data["issues"].append(issue)
                conflicts[key] = issue
        current = {s["id"] for s in draft["sheets"] if s["selected"]}
        for issue in conflicts.values():
            if destination and issue.get("sheet_id") not in current:
                issue["sheet_id"] = destination
        if retained:
            summary = data["summary"]
            summary.update(coverage(after.values()))
            summary["conflicts"] = sum(f["state"] == "conflict" for f in after.values()) + retained
            for label, excluded in (("pending_rows", {"non_asphalt", "excluded"}), ("affected_rows", set())):
                summary[label] = len(
                    {
                        (s["sheet_id"], s["row"])
                        for i in data["issues"]
                        if i["code"] not in excluded
                        for s in i["sources"]
                    }
                )
            summary["conflict_rows"] = len(
                {(s["sheet_id"], s["row"]) for i in conflicts.values() for s in i["sources"]}
            )
            summary["corrections"] = list(
                dict.fromkeys([*summary["corrections"], *(i["message"] for i in conflicts.values())])
            )
    old, new = _sources(before), _sources(after)
    updated = sum(
        _decision(before[k]) != _decision(after[k])
        or (bool(before[k].get("pending_conflict")) and not after[k].get("pending_conflict"))
        for k in before.keys() & after.keys()
    )
    changes = dict(
        added=len(after.keys() - before.keys()),
        removed=len(before.keys() - after.keys()),
        updated=updated,
        sources_added=len(new - old),
        sources_removed=len(old - new),
        retained=retained,
    )
    if restored:
        data["summary"] = data["summary"] | dict(
            added=changes["added"],
            duplicates=0,
            observed_added=sum(
                f["state"] == "observed" and before.get(k, {}).get("state") != "observed"
                for k, f in after.items()
            ),
            source_only=sum(
                s["id"] not in old and s["id"] != f["primary_source_id"] and s["state"] == "observed"
                for f in after.values()
                for s in f["sources"]
            ),
        )
    valid = any(f["state"] == "observed" for f in after.values())
    reason = ""
    if not valid:
        reason = "没有可入库的沥青实测值，请核对选表、材质、检测期和字段。"
    elif not restored and not (changes["sources_added"] or updated):
        reason = "本批没有新增来源或采信变化，请核对选表、重复资料和待补项目。"
    return data | dict(changes=changes, can_confirm=not reason, reason=reason)


def page_of(items, page, size):
    return items[(page - 1) * size : page * size]


def public(draft, page=1, size=50):
    result = {k: v for k, v in draft.items() if k not in {"seal", "secret", "dictionary"}}
    if view := draft["preview"]:
        result["preview"] = view | dict(
            facts=page_of(view["facts"], page, size),
            issues=page_of(view["issues"], page, size),
            fact_count=len(view["facts"]),
            issue_count=len(view["issues"]),
            page=page,
            size=size,
        )
    return result
