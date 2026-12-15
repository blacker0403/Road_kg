"""Rebuild a fresh H1–H4 chain and compare evidence and outputs at their original grain."""

import base64
import csv
import getpass
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient
from langsmith import tracing_context

from pavement_knowledge.agent import h1, h1_report, h2, h2_report, h3, h3_report, h4_store
from pavement_knowledge.agent.annual_review import tasks_for
from pavement_knowledge.agent.tools import digest
from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction_v2.decision_api import create_decision_app

from . import OUT, PLAN, ROOT

INPUTS = ("data", "ontology", "configs", "docs", "app", "scripts", "databases/pavement_knowledge.duckdb",
          "results/research/knowledge_v3", "results/research/prediction_v2", "results/research/markov_5yr_v2")


def read(path):
    return json.loads(path.read_text())


def chain(root=ROOT, plan=PLAN):
    user = getpass.getuser()
    d4, m4, _ = h4_store.open_plan(root, plan, user)
    if m4["version"]["parent"] or m4["version"]["request"]["action"] != "build":
        raise ValueError("replay_requires_initial_draft")
    bound = h4_store._rebind(root, m4["version"], user)
    d2, d3 = bound["h2"], bound["h3"]
    d1, session, _ = h1_report.open_run(root, read(d2 / "manifest.json")["version"]["h1_id"], user)
    return [d1, d2, d3, d4], session


def normalized_snapshot(folder):
    s = h4_store.read_snapshot(folder)
    html = (folder / "workbench.html").read_text()
    payload = html.split('Uint8Array.from(atob("')[1].split('"')[0]
    if (gzip.decompress(base64.b64decode(payload)) != (folder / "snapshot.json").read_bytes()
            or sha256(folder / "snapshot.json") not in html):
        raise ValueError("workbench_snapshot_mismatch")
    if (s["tasks"] != list(tasks_for(s["routes"], s["plan_id"]))
            or s["tasks"] != read(folder / "tasks.json") or s["delta"]["plan_id"] != s["plan_id"]):
        raise ValueError("bad_task_bindings")
    for k in ("plan_id", "h2_run", "h3_run"):
        del s[k]
    del s["delta"]["plan_id"]
    for item in s["tasks"]:
        del item["task_id"], item["evidence_hash"]
    return s


def reviewed_rows(folder, name):
    tickets = read(folder / "tickets.json")
    with (folder / name).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if "版本" in r and r.pop("版本") != folder.name:
            raise ValueError("bad_table_version")
        if "票据ID" in r:
            if r.pop("票据ID") != tickets[r["任务ID"]]["ticket"]["ticket_id"]:
                raise ValueError("bad_table_ticket")
            if name == "materials.csv":
                del r["任务ID"]
    return rows


def compare(old, new, level):
    a, b = (read(d / "manifest.json") for d in (old, new))
    if a["files"].keys() != b["files"].keys():
        raise ValueError("different_file_sets")
    changes = [k for k in a["files"] if a["files"][k] != b["files"][k]]
    checks = {}
    if level == 4:
        x, y = map(normalized_snapshot, (old, new))
        if x.keys() != y.keys():
            raise ValueError("different_fields")
        for key in x:
            checks[key] = dict(match=x[key] == y[key], sha256=digest(x[key]),
                               rows=len(x[key]) if isinstance(x[key], (list, dict)) else None)
    for name in a["files"]:
        if name.endswith(".csv") and (level == 4 or name == "review.csv"):
            first, second = (reviewed_rows(d, name) for d in (old, new))
            checks[name] = dict(match=first == second, sha256=digest(first), rows=len(first))
        elif level < 4 and name not in ("report.md", "tickets.json"):
            rows = None
            if name.endswith((".csv", ".jsonl")):
                with (old / name).open("rb") as stream:
                    rows = sum(1 for _ in stream) - int(name.endswith(".csv"))
            checks[name] = dict(match=name not in changes, sha256=a["files"][name], rows=rows)
        elif name.startswith("materials/"):
            texts = []
            for folder in (old, new):
                t, = [t for t in read(folder / "tasks.json") if name == f"materials/{t['route_id']}/{t['kind']}.md"]
                texts.append((folder / name).read_text().replace(folder.name, "@plan").replace(t["task_id"], "@task"))
            checks[name] = dict(match=texts[0] == texts[1], sha256=digest(texts[0]))
    checks["manifest.audit"] = dict(match=a["audit"] == b["audit"], sha256=digest(a["audit"]))
    for directory in (old, new):
        tasks = read(directory / "tasks.json")
        tickets = read(directory / "tickets.json")
        if {t["task_id"] for t in tasks} != tickets.keys() or len(tasks) != len(tickets):
            raise ValueError("incomplete_queue")
    return dict(stage=f"H{level}", original=old.name, replay=new.name, new_tickets=len(tickets),
                source_manifest=sha256(old / "manifest.json"), replay_manifest=sha256(new / "manifest.json"),
                files=len(a["files"]), changed_bytes=changes, checks=checks,
                matched=all(v["match"] for v in checks.values()))


def replay():
    original, session = chain()
    user = session.a1.principal
    results = []
    with TemporaryDirectory(prefix="roadkg-integration-") as temp, tracing_context(enabled=False):
        root = Path(temp).resolve()
        for name in INPUTS:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to((ROOT / name).resolve(strict=True))
        source = session.a1
        with TestClient(create_decision_app(ROOT)) as client:
            for i, old in enumerate(original, 1):
                start = perf_counter()
                print(f"H{i} rebuilding", flush=True)
                if i == 1:
                    bound = h1.local_session(root, user, source.allowed_routes, source.decision_date,
                                             revision=session.revision, cutoff=source.fact_cutoff,
                                             time_mode=source.time_mode)
                    new = h1_report.publish(root, bound, h1.build(root, client, bound, root / h1_report.CHECKPOINTS))
                elif i == 2:
                    bound = h2.bind(root, new.name, user, read(old / "manifest.json")["version"]["revision"])
                    new = h2_report.publish(root, bound, h2.build(root, client, bound, root / h2.CHECKPOINTS))
                elif i == 3:
                    bound = h3.bind(root, new.name, user, read(old / "manifest.json")["version"]["revision"])
                    new = h3_report.publish(root, bound, h3.build(root, bound, root / h3.CHECKPOINTS))
                else:
                    new = h4_store.create(root, user, h3_id=new.name)
                    chain(root, new.name)
                record = compare(old, new, i)
                record["seconds"] = round(perf_counter() - start, 3)
                results.append(record)
                print(i, record["matched"], record["seconds"], record["changed_bytes"][:8],
                      [k for k, v in record["checks"].items() if not v["match"]], flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    name = "integration_replay.json" if (OUT / "protocol.json").exists() else "integration.json"
    (OUT / name).write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    if not all(r["matched"] for r in results):
        raise ValueError("business_outputs_changed")


if __name__ == "__main__":
    replay()
