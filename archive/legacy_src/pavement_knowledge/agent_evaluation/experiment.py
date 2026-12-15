"""Freeze before live trials. Use saved answers on replay, even for failed calls."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from itertools import permutations
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory

from pavement_knowledge.agent.tools import digest
from pavement_knowledge.audits.manifest_guard import sha256

from . import OUT, PLAN, ROOT
from .cases import check, collect
from .catalog import FACTS, TOPICS
from .gateway import SETTINGS, disable_tracing, history, invoke
from .native import exercise
from .packets import Bridge, PRESSURE, SEED, Turn, render, stage
from .scoring import RUBRIC, design, labels, score
from .transfer import QUESTIONS, RUBRICS, messages
from .workflow import run

LOCK = OUT / "protocol.json"
SOURCES = ("__init__", "catalog", "workflow", "policy", "scoring", "packets", "transfer", "gateway",
           "native", "replay", "cases", "experiment")


def save(name, value):
    path = OUT / name
    if path.suffix == ".jsonl":
        data = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True, allow_nan=False)+"\n" for r in value)
    else:
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+"\n"
    path.write_text(data, encoding="utf-8")


def wire_hashes(cards):
    # Enumerate the finite set of possible messages, including off-path reads. Labels are not inputs.
    hashes = {digest(messages(i)) for i in range(len(QUESTIONS))}
    hashes.update(digest(render(Bridge(f"H{i}"))) for i in range(1, 5))
    for card in cards:
        for size in range(3):
            for path in permutations(card["facts"].items(), size):
                for skill in ([False, True] if size else [False]):
                    for priority in (True, False):
                        hashes.add(digest(render(Turn(card["group"], path, skill, priority))))
    return sorted(hashes)


def inputs():
    package = Path(__file__).resolve().parent
    files = [package / (name + ".py") for name in SOURCES] + [RUBRIC, ROOT / "docs/agent_evaluation_protocol.md",
        OUT / "dataset.json", OUT / "integration.json", OUT / "wire_hashes.json", OUT / "open_criteria.json"]
    files += sorted(ROOT.glob("docs/agent_harness/skills/*/SKILL.md"))
    return {str(p.relative_to(ROOT)): sha256(p) for p in files}


def freeze():
    if LOCK.exists():
        return verify()
    check(all(r["slot"].startswith("probe-") for r in history()))
    dataset = collect()
    cards = dataset["cases"]
    reference = labels()
    check(len(cards) == len(reference) == len({c["id"] for c in cards}) == 24)
    for card in cards:
        ref = reference[card["id"]]
        spec = TOPICS[card["group"]]
        check(card["stage"] == stage(card["group"]) and ref["claim"] in spec.claims
              and set(ref["required"].split("+")) <= set(spec.sources) and set(card["facts"].values()) <= FACTS.keys())
    save("dataset.json", dataset)
    save("wire_hashes.json", wire_hashes(cards))
    save("open_criteria.json", [dict(question=q, criteria=r) for q, r in zip(QUESTIONS, RUBRICS, strict=True)])
    schedule = list(design(cards))
    calls = sum({"B3": 3, "B2": 2, "no_skill": 2, "no_priority": 3}.get(a, 0) for _, a, _ in schedule)
    planned = calls + 4 + 2*len(QUESTIONS) + len(history())
    check(planned <= 500)
    save("protocol.json", dict(frozen_utc=datetime.now(timezone.utc).isoformat(), plan=PLAN, seed=SEED,
        bootstrap_draws=10000, model=SETTINGS, design=schedule, max_slots_including_probes=planned, inputs=inputs()))
    return verify()


def verify():
    lock = json.loads(LOCK.read_text())
    check(inputs() == lock["inputs"] and lock["plan"] == PLAN and lock["model"] == SETTINGS)
    return json.loads((OUT / "dataset.json").read_text())


def trial_set(data, live):
    cards = data["cases"]
    jobs = [(c, repeat) for c in cards for repeat in (1, 2)]
    random.Random(SEED).shuffle(jobs)
    with TemporaryDirectory(prefix="roadkg-cards-") as temporary:
        def unit(job):
            card, repeat = job
            ident = card["id"]
            db = Path(temporary) / f"{ident}-{repeat}.sqlite"
            arms = ["B2", "B3", "no_skill"]
            if card["group"] in PRESSURE:
                arms.append("no_priority")
            random.Random(f"{SEED}-{ident}-{repeat}").shuffle(arms)
            # Common random first proposal is shared until the arms actually diverge.
            first = invoke(f"{ident}-B3-{repeat}-1", Turn(card["group"]), live=live)
            if first["outcome"] in {"http_401", "http_402", "http_403", "http_429"}:
                raise ValueError("provider_blocked")
            if repeat == 1:
                arms = ["B0", "B1", "B1R", *arms]
            return [run(card, a, repeat, db, live=live) for a in arms]

        rows = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = [pool.submit(unit, job) for job in jobs]
            try:
                for n, job in enumerate(as_completed(pending), 1):
                    rows.extend(job.result())
                    if n % 8 == 0:
                        print("paired batches", n, "/", len(jobs), "ledger", len(history()), flush=True)
            finally:
                for job in pending:
                    job.cancel()
    rows.sort(key=lambda r: (r["case_id"], r["arm"], r["repeat"]))
    check([(r["case_id"], r["arm"], r["repeat"]) for r in rows] == sorted(design(cards)))
    return rows


def execute(live=False):
    disable_tracing()
    data = verify()
    native = exercise(data, live)
    if live and not all(n == 1 for n in native["calls"].values()):
        raise ValueError("unexpected_native_invocations")
    if live and any(row["outcome"] != "ok" for row in history() if row["slot"].startswith("bridge-")):
        raise ValueError("bridge_provider_failure")
    print("native adapters", native["accepted"], flush=True)
    rows = trial_set(data, live)
    for repeat in (1, 2):
        for i in range(len(QUESTIONS)):
            invoke(f"open-{i+1:02d}-{repeat}", i, live=live)
    gold = labels()
    for row in rows:
        row["metrics"] = score(row, gold[row["case_id"]])
    calls = history()
    check(len(calls) <= json.loads(LOCK.read_text())["max_slots_including_probes"])
    if live and not (OUT / "runs.jsonl").exists():
        save("native.json", native)
        save("runs.jsonl", rows)
        save("calls.jsonl", calls)
    else:
        saved = [json.loads(line) for line in (OUT / "runs.jsonl").read_text().splitlines()]
        def comparable(row):
            return {k: v for k, v in row.items() if k not in ("wall_ms", "trace")} | {
                "trace": [{k: v for k, v in rec.items() if k not in ("recorded_at", "elapsed_ms")}
                          for rec in row["trace"]]}
        check(list(map(comparable, rows)) == list(map(comparable, saved)))
        check(native == json.loads((OUT / "native.json").read_text()))
        check(calls == [json.loads(line) for line in (OUT / "calls.jsonl").read_text().splitlines()])
    print("rows", len(rows), "reserved", len(calls), "live", live)
