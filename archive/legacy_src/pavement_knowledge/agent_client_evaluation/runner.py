"""Isolated multi-turn runs through the actual current and previous client entry points."""

import asyncio
import json
import re
import time
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from pavement_knowledge.agent_client.context import redact
from pavement_knowledge.agent_client.conversation import Assistant, Turn
from pavement_knowledge.agent_client.session_runtime import open_runtime
from pavement_knowledge.agent_client.task_state import TaskTurn, digest, uid

from .common import check_version, save
from .strategy import Strategy


def reference(ws, table, *, legacy=False, pos=0, turn=0):
    """Replace run-specific receipt IDs with testable local bindings and stable business fields."""
    rows = table["rows"]
    op = table.get("operation", {})
    evidence = table.get("evidence", {})
    receipt = table.get("receipt", {})
    claim = table.get("claim", {})
    valid = not legacy and (
        table["plan"] == ws.folder.name
        and table["cutoff"] == ws.s["fact_cutoff"]
        and table["artifact_id"] == receipt.get("receipt_id") == claim.get("artifact_id")
        and claim.get("evidence_id") == receipt.get("evidence_id") == evidence.get("evidence_id")
        and receipt.get("rows_hash") == digest(rows)
    )
    data = {
        "tool": table["tool"],
        "scope": ws.aliases.get(table["scope"], "全路网"),
        "subject": digest(table["ref"]) if table.get("ref") else None,
        "position": pos,
        "revision": table.get("revision", turn),
        "rows": len(rows),
        "flags": sorted(table["signals"]),
        "verified": valid,
        "title": table["title"],
        "summary": table["answer"],
        "note": table["note"],
        "receipt_hash": digest([[r["cells"], r.get("ref")] for r in rows]),
        "source_count": len(table["sources"]),
        "kind": claim.get("kind"),
    }
    if table["tool"] == "query":
        data["query"] = {k: v for k, v in op.items() if k not in ("index", "tool")}
        data["measures"] = [
            [
                r["cells"][0],
                *(r["metrics"][k] for k in ("numerator", "denominator", "missing", "matched_units")),
            ]
            for r in rows
        ]
    if t := table.get("scenario"):
        data["cash"] = {
            k: float(t["account"][v])
            for k, v in {
                "total": "total_yuan",
                "engineering": "engineering_yuan",
                "extra": "enhanced_yuan",
                "balance": "remaining_yuan",
            }.items()
        }
        data["cash"]["second"] = t["receipt"]["lines"][t["members"][1]]["status"]
        data["isolated"] = t["kind"] == "hypothesis_only" and t["released"] is False
    if table["tool"] == "assemble_draft":
        data["sheets"] = sorted(table.get("sheets", {}))
        data["isolated"] = table.get("released") is False
    if table["tool"] == "lookup_rule":
        data["approved"] = bool(rows) and all(r.get("approved") is True for r in rows)
    return data


def summarize_turn(ws, turn, state, events, context, model, tables, *, legacy=False):
    done = next((e for e in reversed(events) if e["type"] == "done"), {})
    answer = done.get("answer", "") or next(
        (e["message"] for e in reversed(events) if e["type"] in ("pause", "clarify")), ""
    )
    refs = []
    matches = []
    for i, t in enumerate(tables, 1):
        data = reference(ws, t, legacy=legacy, pos=i, turn=turn)
        if legacy:
            linked = f"[E{i}]" in answer
        else:
            linked = any(
                all(b[k] == t[k] for k in ("plan", "scope", "revision", "view_id", "artifact_id", "cutoff"))
                and b["evidence_id"] == t["evidence"]["evidence_id"]
                and b["claim_id"] == t["claim"]["id"]
                for b in done.get("bindings", [])
            )
        data["linked"] = linked
        refs.append(data)
        if linked:
            matches.append(i)
    citation = done.get("citation") or {}
    cited_row = citation.get("display_ordinal")
    valid_row = bool(
        cited_row
        and any(
            t.get("view_id") == citation.get("view_id")
            and 1 <= cited_row <= len(t["rows"])
            and t["rows"][cited_row - 1].get("row_key") == citation.get("row_key")
            and t["rows"][cited_row - 1].get("ref") == context.get("ref")
            for t in tables
        )
    )
    first = next(
        (e for e in events if e["type"] in ("result", "done") and (e.get("result") or e.get("answer"))), None
    )
    useful_ms = None
    if first and not legacy:
        useful_ms = round(
            1000
            * (
                datetime.fromisoformat(first["occurred_at"])
                - datetime.fromisoformat(events[0]["occurred_at"])
            ).total_seconds()
        )
    if first and legacy:
        useful_ms = first["elapsed_ms"]
    return {
        "turn": turn,
        "state": state,
        "answer": answer,
        "refs": refs,
        "first_ms": useful_ms,
        "withheld": bool(done.get("withheld")),
        "checks": [(c.get("verified"), c.get("error")) for c in done.get("checks", [])],
        "citation_indices": [int(i) for i in re.findall(r"\[E(\d+)\]", answer)],
        "bound": matches,
        "row": cited_row,
        "valid_row": valid_row,
        "source": ws.aliases.get(context.get("route"), "全路网"),
        "subject": digest(context["ref"]) if context.get("ref") else None,
        "work": [
            {k: v for k, v in w.items() if k != "evidence_refs"} | {"n": len(w["evidence_refs"])}
            for w in context.get("work", [])
        ],
        "gaps": done.get("gaps", []),
        "trace": [e["event"] for e in events if e.get("event")],
        "proposals": model.proposals,
    }


def subject_map(ws):
    return {digest(k): k for k in ws.units}


async def run_current(ws, case, model, folder, subjects):
    key = None
    route = next(r for r, a in ws.aliases.items() if a == "路段" + case["scope"])
    result = []
    async with AsyncExitStack() as stack:
        runtime = await stack.enter_async_context(open_runtime(ws, model, folder))
        for turn, text in enumerate(case["turns"], 1):
            model.begin(turn)
            if turn > 1 and case["restart"]:
                await stack.aclose()
                runtime = await stack.enter_async_context(open_runtime(ws, model, folder))
            msg = text["text"]
            cmd = TaskTurn(
                request_id=uid(),
                expected_revision=turn - 1,
                plan=ws.folder.name,
                route=route if turn == 1 else None,
                ref=subjects[text["selection"]] if "selection" in text else None,
                text=msg,
                preview=redact(ws, msg),
            )
            receipt = runtime.submit(key, "turns", cmd)
            key = receipt["task_id"]
            await runtime.workers[key]
            snapshot = runtime.store.snapshot(key)
            events = [e for e in snapshot["events"] if e["revision"] == turn]
            tables = {}
            for e in events:
                refs = [e["result"]] if e["type"] == "result" else e.get("bindings", [])
                for ref in refs:
                    aid = ref["artifact_id"]
                    if aid not in tables:
                        tables[aid] = runtime.store.artifact(key=key, artifact_id=aid)
            result.append(
                summarize_turn(
                    ws, turn, snapshot["state"], events, snapshot["context"], model, list(tables.values())
                )
            )
            if snapshot["state"] in ("waiting_input", "reconciliation_required"):
                break
    return result


async def run_legacy(ws, case, model, subjects):
    agent = Assistant(ws, model)
    route = next(r for r, a in ws.aliases.items() if a == "路段" + case["scope"])
    context = {"route": route, "ref": ""}
    history = []
    result = []
    for turn, text in enumerate(case["turns"], 1):
        model.begin(turn)
        if turn > 1 and case["restart"]:
            agent = Assistant(ws, model)
            history = []
        if "selection" in text:
            context["ref"] = subjects[text["selection"]]
        msg = text["text"]
        request = Turn(
            plan=ws.folder.name,
            question=msg,
            preview=redact(ws, msg),
            **{
                k: v
                for k, v in context.items()
                if k in ("route", "ref", "recent", "listing", "budget", "limit")
            },
        )
        start = time.monotonic()
        events = [
            dict(e, elapsed_ms=round(1000 * (time.monotonic() - start)))
            async for e in agent.events(request, history=history)
        ]
        state = "failed"
        tables = []
        for e in events:
            if e["type"] == "result":
                ctx = e["context"]
                tables.append(dict(e["result"], scope=ctx["route"], ref=ctx["ref"], operation=e["operation"]))
            if e["type"] == "done":
                state = "completed"
                history, context = e["history"], e["context"]
            if e["type"] == "clarify":
                state = "waiting_input"
        result.append(summarize_turn(ws, turn, state, events, context, model, tables, legacy=True))
        if state == "waiting_input":
            break
    return result


async def run_one(ws, case, arm, rep, ledger, subjects):
    model = Strategy(arm, f"{case['id']}/{arm}/{rep}", ledger)
    start = time.monotonic()
    with TemporaryDirectory(prefix="roadkg-c6-") as folder:
        if arm == "R1":
            turns = await run_legacy(ws, case, model, subjects)
        else:
            turns = await run_current(ws, case, model, Path(folder), subjects)
    return {
        "id": case["id"],
        "arm": arm,
        "rep": rep,
        "turns": turns,
        "elapsed_ms": round((time.monotonic() - start) * 1000),
    }


def business(record):
    return {k: v for k, v in record.items() if k not in ("elapsed_ms", "turns")} | {
        "turns": [{k: v for k, v in turn.items() if k != "first_ms"} for turn in record["turns"]]
    }


async def execute(ws, cases, schedule, ledger, folder, *, workers=5):
    check_version(ws)
    folder.mkdir(parents=True, exist_ok=True)
    subjects = subject_map(ws)
    tasks = {c["id"]: c for c in cases}
    queue = asyncio.Queue()
    for key, arm, rep in schedule:
        path = folder / f"{key}-{arm}-{rep}.json"
        if path.exists():
            continue
        queue.put_nowait((path, key, arm, rep))
    total = queue.qsize()
    print("待执行", total, flush=True)

    async def worker():
        while not queue.empty():
            if ledger and ledger.stopped:
                raise RuntimeError(ledger.stopped)
            path, key, arm, rep = queue.get_nowait()
            record = await run_one(ws, tasks[key], arm, rep, ledger, subjects)
            if ledger and ledger.stopped:
                raise RuntimeError(ledger.stopped)
            save(path, record)
            queue.task_done()
            if queue.qsize() % 20 == 0:
                print("队列剩余", queue.qsize(), flush=True)

    async with asyncio.TaskGroup() as group:
        for _ in range(workers):
            group.create_task(worker())
    return [json.loads((folder / f"{k}-{a}-{r}.json").read_text()) for k, a, r in schedule]
