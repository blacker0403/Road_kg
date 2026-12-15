"""A4-only local draft journal. One atomic head change follows a fully verified export."""

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import portalocker

from pavement_knowledge.audits.manifest_guard import sha256

from .annual_review import task_action
from .h1_report import _write_json
from .h4 import bind_version, binding, build, queue
from .h4_report import publish
from .plan_library import Change
from .s1 import authorize
from .tools import Rejected, digest

REPORTS = Path("results/research/agent_h4")
JOURNALS = Path("databases/agent/h4_versions")
CHECKPOINTS = Path("databases/agent/h4.sqlite3")


def _id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{24}", value):
        raise Rejected("invalid_plan_id")
    return value


def _journal(root, series):
    path = root / JOURNALS / (_id(series)+".json")
    entries = json.loads(path.read_text()) if path.exists() else []
    parent = None
    for i, entry in enumerate(entries, 1):
        if entry["parent"] != parent or entry["revision"] != i:
            raise Rejected("broken_plan_lineage")
        parent = _id(entry["plan_id"])
    return path, entries


@contextmanager
def _lock(root):
    path = root / JOURNALS
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with portalocker.Lock(str(path / "draft.lock"), timeout=90):
        yield


def _package(root, pid, principal):
    path = root / REPORTS / _id(pid)
    if path.is_symlink():
        raise Rejected("invalid_package_path")
    manifest = json.loads((path / "manifest.json").read_text())
    v = manifest["version"]
    if (digest(v)[:24] != pid or v["inputs"]["principal"] != principal
            or manifest["released"] is not False or manifest["submissions"] != 0):
        raise Rejected("invalid_plan_binding")
    if not {"snapshot.json", "workbench.html", "report.md", "tickets.json"} <= manifest["files"].keys():
        raise Rejected("missing_plan_deliverable")
    for name, checksum in manifest["files"].items():
        file = path / name
        if (not file.resolve().is_relative_to(path.resolve()) or file.is_symlink()
                or not file.is_file() or sha256(file) != checksum):
            raise Rejected("plan_file_changed")
    return path, manifest


def open_plan(root, pid, principal):
    """Historical reads check immutable files and operator without requiring current source code."""
    path, manifest = _package(root, pid, principal)
    v = manifest["version"]
    _, entries = _journal(root, v["series"])
    if (not 1 <= v["revision"] <= len(entries)
            or entries[v["revision"]-1]["plan_id"] != pid
            or entries[v["revision"]-1]["manifest_hash"] != sha256(path / "manifest.json")):
        raise Rejected("unregistered_plan")
    return path, manifest, entries


def read_snapshot(path):
    snapshot = json.loads((path / "snapshot.json").read_text())
    if snapshot["plan_id"] != path.name or snapshot["released"] is not False:
        raise Rejected("snapshot_mismatch")
    return snapshot


def _rebind(root, v, principal):
    current = binding(root, v["inputs"]["h3_id"], principal)
    if current["inputs"] != v["inputs"]:
        raise Rejected("stale_plan_inputs")
    return bind_version(current, v["parent"], v["revision"], v["request"], v["series"])


def create(root, principal, *, h3_id=None, parent=None, change=None, refresh_reason=None):
    """First build, one edit or a roll to a new H3 snapshot. All operations are draft only."""
    if change is not None:
        change = Change.model_validate(change)
    if not parent:
        if not h3_id or change or refresh_reason:
            raise Rejected("invalid_build")
        request = dict(action="build", action_id="initial", reason="接收 H3 研究草案，待审核")
        inputs = binding(root, h3_id, principal)
        series = digest(inputs["inputs"])[:24]
    else:
        _, before, _ = open_plan(root, parent, principal)
        old = before["version"]
        series = old["series"]
        if change and not h3_id and not refresh_reason:
            request = change.model_dump(mode="json", exclude_none=True)
            inputs = binding(root, old["inputs"]["h3_id"], principal)
            if inputs["inputs"] != old["inputs"]:
                raise Rejected("stale_plan_inputs")
        elif not change and h3_id and refresh_reason and refresh_reason.strip():
            inputs = binding(root, h3_id, principal)
            updated = inputs["inputs"]
            if (old["inputs"] == updated or updated["scope"] != old["inputs"]["scope"]
                    or updated["decision_date"] < old["inputs"]["decision_date"]
                    or updated["fact_cutoff"] < old["inputs"]["fact_cutoff"]):
                raise Rejected("incompatible_roll")
            request = dict(action="roll", action_id="roll-"+digest(updated)[:20], reason=refresh_reason)
        else:
            raise Rejected("invalid_revision_request")
    key = digest([parent, request, inputs["inputs"]])
    with _lock(root):
        journal, entries = _journal(root, series)
        for record in entries:
            if request["action_id"] == record["action_id"]:
                if key != record["request_hash"]:
                    raise Rejected("conflicting_action_id")
                return open_plan(root, record["plan_id"], principal)[0]
        if parent != (entries[-1]["plan_id"] if entries else None):
            raise Rejected("superseded_plan")
        previous = read_snapshot(open_plan(root, parent, principal)[0]) if parent else None
        bound = bind_version(inputs, parent, len(entries)+1, request, series)
        for rid in bound["inputs"]["scope"]:
            authorize(bound["ctx"], "A4", "draft_plan", rid)
        pid = bound["plan_id"]
        target = root / REPORTS / pid
        if not target.exists():
            snapshot = build(root, bound, previous, change)
            tickets = queue(bound, snapshot, root / CHECKPOINTS)
            publish(target, bound, snapshot, tickets, root)
        path, result = _package(root, pid, principal)
        if result["version"] != bound["version"]:
            raise Rejected("orphan_draft_mismatch")
        entries.append(dict(plan_id=pid, parent=parent, revision=len(entries)+1, action_id=request["action_id"],
                            action=request["action"], reason=request["reason"], principal=principal,
                            recorded_at=datetime.now(timezone.utc).isoformat(), request_hash=key,
                            manifest_hash=sha256(path / "manifest.json")))
        with TemporaryDirectory(dir=journal.parent) as tmp:
            pending = Path(tmp) / "publish.json"
            _write_json(pending, entries)
            pending.replace(journal)
        return target


def review(root, principal, pid, task_id=None, reply=None):
    with _lock(root):
        path, manifest, entries = open_plan(root, pid, principal)
        if entries[-1]["plan_id"] != pid:
            raise Rejected("superseded_plan")
        bound = _rebind(root, manifest["version"], principal)
        tasks = json.loads((path / "tasks.json").read_text())
        if reply is not None and not task_id:
            raise Rejected("task_required")
        states = []
        for task in tasks:
            if task_id and task["task_id"] != task_id:
                continue
            record = task_action(bound["ctx"], root / CHECKPOINTS, bound["revision"], task,
                                 "resume" if reply is not None else "status", reply)
            if task_id:
                return dict(task=task, **record.model_dump(mode="json"))
            states.append(dict(task_id=task["task_id"], route_id=task["route_id"], kind=task["kind"], phase=record.phase))
        if not states:
            raise Rejected("unknown_or_out_of_scope")
        return dict(plan_id=pid, counts=dict(Counter(x["phase"] for x in states)), tasks=states)
