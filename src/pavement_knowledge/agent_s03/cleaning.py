"""Deterministic local preflight over freshly verified original sheets."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy

from .coverage import coverage
from .fields import _apply
from .inventory import inspect_file
from .observations import observations


def _verified(files, sheets):
    inventory = {}
    for sheet in sheets:
        if not sheet["selected"]:
            continue
        file_id = sheet["file_id"]
        if file_id not in files:
            raise ValueError("缺少所选工作表对应的原件。")
        path = files[file_id]
        if file_id not in inventory:
            current = inspect_file(path, file_id, sheet["name"])
            inventory[file_id] = {s["id"]: s for s in current["sheets"]}
        fresh = inventory[file_id].get(sheet["id"])
        if not fresh or fresh["sha256"] != sheet["sha256"]:
            raise ValueError("原件摘要或表结构已变化，请重新盘点。")
        edits = {k: sheet[k] for k in ("selected", "year", "stake_unit", "exclude_rows", "materials", "resolutions")}
        edits["mapping"] = {**dict.fromkeys(fresh["mapping"], ""), **sheet["mapping"]}
        _apply(fresh, edits)
        yield path, fresh


def _resolve(fact, choice, issues):
    sources = fact["sources"]
    measured = [source for source in sources if source["state"] == "observed"]
    distinct = {s["value"] for s in measured}
    if choice and (len(distinct) < 2 or choice not in {s["id"] for s in measured}):
        raise ValueError("采信决定与当前冲突的实测来源不一致。")
    if len(distinct) > 1 and not choice:
        fact.update(state="conflict", pci=None, primary_source_id=None)
        origin = sources[-1]
        issues.append(dict(code="conflict", message="同一位置和检测期存在异值，请选择采信原格。",
                           sheet_id=origin["sheet_id"], row=origin["row"], fact_id=fact["id"], sources=sources))
        return
    primary = next((s for s in measured if s["id"] == choice), (measured or sources)[0])
    fact.update(state=primary["state"], primary_source_id=primary["id"],
                pci=primary["value"] if fact["indicator"] == "pci_standard_t" else None)


def preview(files: dict, sheets: list[dict], existing: list[dict] | None = None) -> dict:
    facts = {f["id"]: deepcopy(f) for f in existing or []}
    previous = len(facts)
    new_sources = set()
    observed_before = {k for k, f in facts.items() if f["state"] == "observed"}
    issues, choices, duplicate_count = [], {}, 0
    source_ids = {s["id"] for f in facts.values() for s in f["sources"]}
    known = {(k, s["state"], s["value"]) for k, f in facts.items() for s in f["sources"]}
    changed = set()
    accepted = {k: f["primary_source_id"] for k, f in facts.items()
                if f.get("primary_source_id") and len({s["value"] for s in f["sources"]
                                                      if s["state"] == "observed"}) > 1}
    for path, sheet in _verified(files, sheets):
        for key, source_id in sheet["resolutions"].items():
            if choices.setdefault(key, source_id) != source_id:
                raise ValueError("同一事实存在矛盾的采信决定。")
        for fact, issue in observations(path, sheet):
            if issue:
                issues.append(issue)
            if not fact:
                continue
            key, source = fact["id"], fact["sources"][0]
            marker = (key, source["state"], source["value"])
            if source["id"] in source_ids:
                duplicate_count += 1
                continue
            source_ids.add(source["id"])
            new_sources.add(source["id"])
            if marker in known:
                duplicate_count += 1
            elif source["state"] == "observed":
                accepted.pop(key, None)
            known.add(marker)
            changed.add(key)
            if key in facts:
                facts[key]["sources"].append(source)
            else:
                facts[key] = fact
    if choices.keys() - facts.keys():
        raise ValueError("采信的事实不属于当前资料。")
    for key, fact in facts.items():
        if key in changed or key in choices or fact["state"] == "conflict":
            _resolve(fact, choices.get(key, accepted.get(key)), issues)
    counts = Counter(i["code"] for i in issues)
    affected = {(s["sheet_id"], s["row"]) for i in issues for s in i["sources"]}
    corrections = list(dict.fromkeys(i["message"] for i in issues if i["code"] not in {"excluded", "non_asphalt"}))
    pending = {(s["sheet_id"], s["row"]) for i in issues if i["code"] not in {"non_asphalt", "excluded"}
               for s in i["sources"]}
    conflict_rows = {(s["sheet_id"], s["row"]) for i in issues if i["code"] == "conflict"
                     for s in i["sources"]}
    observed = [f for f in facts.values() if f["state"] == "observed"]
    source_only = sum(s["id"] in new_sources and s["id"] != f["primary_source_id"] and s["state"] == "observed"
                      for f in observed for s in f["sources"])
    summary = dict(added=len(facts) - previous, duplicates=duplicate_count,
                   observed_added=sum(f["id"] not in observed_before for f in observed),
                   source_only=source_only, pending_rows=len(pending), conflict_rows=len(conflict_rows),
                   excluded=counts["excluded"] + counts["non_asphalt"], unknown=counts["unknown"],
                   conflicts=sum(f["state"] == "conflict" for f in facts.values()),
                   affected_rows=len(affected), corrections=corrections, **coverage(facts.values()))
    return dict(summary=summary, facts=list(facts.values()), issues=issues)
