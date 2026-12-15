"""Bounded what-if impact analysis. The original H4 simulation remains authoritative."""

from itertools import combinations

from pavement_knowledge.agent.annual_trial import AnnualTrial, simulate
from pavement_knowledge.agent.tools import Rejected, digest


def dependencies(trial):
    """Couple the full comparison group and any shared, overlapping resources."""

    def slots(line):
        if line.enhancement and line.enhancement.slot:
            yield line.enhancement.slot
        yield from line.slots

    edges = set()
    for a, b in combinations(trial.items, 2):
        if a.pool == b.pool or any(
            x.start < y.end and y.start < x.end and (x.crew == y.crew or x.diversion == y.diversion)
            for x in slots(a)
            for y in slots(b)
        ):
            edges.add(tuple(sorted((a.project_id, b.project_id))))
    return edges


def affected(changed, edges):
    found = set(changed)
    while True:
        new = found | {n for a, b in edges if a in found or b in found for n in (a, b)}
        if new == found:
            return found
        found = new


def check_needs(trial, snapshot):
    projects = {p["project_id"]: p for p in snapshot["projects"]}
    used = set()
    for item in trial.items:
        needs = projects.get(item.project_id, {}).get("need_ids", [])
        if not needs or len(needs) != len(set(needs)) or used.intersection(needs):
            raise Rejected("duplicate_or_unknown_need")
        used.update(needs)


def run_verified(trial, snapshot, parent=None, *, edges=None):
    check_needs(trial, snapshot)
    full = simulate(trial, snapshot)
    info = {"mode": "full", "affected": list(full["lines"]), "pools": full["pool_order"], "verified": False}
    if not parent:
        return full, info

    before = AnnualTrial.model_validate_json(parent["input_json"])
    prior = parent["receipt"]
    if prior["input_hash"] != digest(before.model_dump(mode="json")):
        raise Rejected("unbound_parent")
    expected = dependencies(before) | dependencies(trial)
    if edges is not None and edges != expected:
        return full, {**info, "fallback": "incomplete_dependencies"}
    pools = {p.pool: p for p in before.pools}
    old = {i.project_id: i for i in before.items}
    if (
        list(pools) != full["pool_order"]
        or set(old) != set(full["lines"])
        or (before.basis, before.previous_review, before.plan_id, before.year, before.source)
        != (trial.basis, trial.previous_review, trial.plan_id, trial.year, trial.source)
    ):
        return full, {**info, "fallback": "scope_changed"}
    changed_pools = {p.pool for p in trial.pools if pools[p.pool] != p}
    changed = {i.project_id for i in trial.items if i != old[i.project_id] or i.pool in changed_pools}
    ids = affected(changed, expected)
    groups = {i.pool for i in trial.items if i.project_id in ids}
    if not ids:
        return full, {**info, "affected": [], "pools": [], "verified": full == prior}
    reduced = AnnualTrial(
        **{
            **trial.model_dump(),
            "items": tuple(i for i in trial.items if i.project_id in ids),
            "pools": tuple(p for p in trial.pools if p.pool in groups),
        }
    )
    part = simulate(reduced, snapshot)
    # Compare every project, rank and tie, attempted window, account and extra, including unaffected ones.
    for field, selected in (("lines", ids), ("ledgers", groups)):
        joined = {k: v for k, v in prior[field].items() if k not in selected} | part[field]
        if joined != full[field]:
            return full, {**info, "fallback": "receipt_mismatch"}
    extras = [x for x in prior["enhanced"] if x["project_id"] not in ids] + part["enhanced"]
    if {x["project_id"]: x for x in extras} != {x["project_id"]: x for x in full["enhanced"]}:
        return full, {**info, "fallback": "enhancement_mismatch"}
    return full, {
        "mode": "full_with_subset_check",
        "affected": sorted(ids),
        "pools": sorted(groups),
        "verified": True,
        "direct": sorted(changed),
        "dependencies": len(expected),
    }
