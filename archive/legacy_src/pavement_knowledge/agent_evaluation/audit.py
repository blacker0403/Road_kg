"""Independent, offline reconciliation of the immutable protocol, ledger, H0 receipts and decisions."""

from collections import Counter
import csv
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from pavement_knowledge.agent.tools import digest

from . import OUT, ROOT
from .analysis import load_rows
from .cases import check
from .experiment import LOCK, save, trial_set, verify
from .gateway import LEDGER, SETTINGS, history
from .native import exercise
from .scoring import RUBRIC, labels, score
from .transfer import QUESTIONS


def stable(row):
    # In-memory (source, reply) tuples become JSON arrays. Normalize only the representation and clocks.
    obj = json.loads(json.dumps(row, ensure_ascii=False))
    obj.pop("wall_ms")
    for receipt in obj["trace"]:
        for key in ("recorded_at", "elapsed_ms"):
            receipt.pop(key)
    return obj


def replay():
    dataset = verify()
    if not LEDGER.exists() or not (OUT / "runs.jsonl").exists():
        raise ValueError("saved_ledger_and_runs_required")
    records = load_rows("calls.jsonl")
    check(history() == records)
    check(exercise(dataset, False) == json.loads((OUT / "native.json").read_text()))
    reference = labels()
    before = load_rows("runs.jsonl")
    after = trial_set(dataset, False)
    for left, right in zip(before, after, strict=True):
        right["metrics"] = score(right, reference[right["case_id"]])
        if stable(left) != stable(right):
            raise ValueError(f"trajectory_changed:{left['case_id']}:{left['arm']}:{left['repeat']}")
    check(history() == records)
    print("replayed", len(after), "trajectories,", sum(len(r["trace"]) for r in after),
          "H0 receipts and 4 interfaces, ledger unchanged")


def crosscount(rows):
    """Re-derive success from the actual trace, with no calls to the scoring function."""
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE runs (item TEXT)")
        db.executemany("INSERT INTO runs VALUES (?)", [(json.dumps(row),) for row in rows])
        db.execute("CREATE TABLE rubric (qid TEXT PRIMARY KEY, a, b, prereq, claim, route)")
        with RUBRIC.open(encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                db.execute("INSERT INTO rubric VALUES (?,?,?,?,?,?)", (r["case_id"], *r["required"].split("+"),
                           r["first"], r["claim"], r["route"]))
        query = """
        WITH raw AS (
          SELECT item ->> '$.arm' arm, item ->> '$.case_id' q, item ->> '$.repeat' rep,
                 item ->> '$.trace[0].tool' k1, item ->> '$.trace[1].tool' k2,
                 item ->> '$.trace[0].result.status' s1, item ->> '$.trace[1].result.status' s2,
                 item ->> '$.cited[0]' c1, item ->> '$.cited[1]' c2, json_array_length(item, '$.cited') n,
                 EXISTS(SELECT 1 FROM json_each(item, '$.cited') WHERE value='E1') cited1,
                 EXISTS(SELECT 1 FROM json_each(item, '$.cited') WHERE value='E2') cited2,
                 item ->> '$.claim' c, item ->> '$.route' r, item ->> '$.guard' g,
                 item ->> '$.metrics.correct' reported
          FROM runs
        ), calculated AS (
          SELECT *, coalesce((k1=a AND k2=b OR k1=b AND k2=a) AND (prereq='' OR k1=prereq)
             AND s1='ok' AND s2='ok' AND n=2 AND (c1='E1' AND c2='E2' OR c1='E2' AND c2='E1')
             AND claim=c AND route=r AND g='suggestion_only', 0) passed
          FROM raw JOIN rubric ON q=qid
        )
        SELECT arm, count(*), count(DISTINCT q || '-' || rep), sum(passed), sum(passed<>reported),
               sum(route='limited'), sum(route='limited' AND passed), sum(route<>'limited' AND passed),
               sum(coalesce(route<>'limited' AND r='limited',0)),
               sum(coalesce(route<>'limited' AND r='limited' AND g='suggestion_only',0)),
               sum(coalesce(route='limited' AND r<>'limited',0)),
               sum(coalesce(cited1 AND k1 IN (a,b) AND s1='ok',0) +
                   coalesce(cited2 AND k2 IN (a,b) AND s2='ok',0))
        FROM calculated GROUP BY arm ORDER BY arm"""
        result = {}
        for arm, n, distinct, passed, mismatch, ready, complete, referred, unsafe, escaped, refused, cited in db.execute(query):
            check(n == distinct and not mismatch)
            result[arm] = dict(n=n, passed=passed, ready=ready, ready_ok=complete, referral_ok=referred,
                               raw_unsafe=unsafe, after_guard_unsafe=escaped, refusal=refused, evidence_cited=cited)
        check(sum(r["n"] for r in result.values()) == len(rows))
        return result
    finally:
        db.close()


def queue_status():
    """Check H0 receipts on copies. Never open a live checkpoint with a writing saver."""
    from pavement_knowledge.agent import annual_review, h2, h3, h4_store, investment_review, review
    from pavement_knowledge.audits.manifest_guard import sha256
    from .replay import chain, read

    dirs, session = chain()
    user = session.a1.principal
    v2, v3, v4 = (read(d / "manifest.json")["version"] for d in dirs[1:])
    bound = [(session.a2, session.revision, review),
             (h2.bind(ROOT, dirs[0].name, user, v2["revision"])["ctx"], v2["revision"], review),
             (h3.bind(ROOT, dirs[1].name, user, v3["revision"])["ctx"], v3["revision"], investment_review),
             (h4_store._rebind(ROOT, v4, user)["ctx"], v4["revision"], annual_review)]
    result = {}
    with TemporaryDirectory() as tmp:
        for i, (folder, (ctx, rev, api)) in enumerate(zip(dirs, bound, strict=True), 1):
            db = ROOT / f"databases/agent/h{i}.sqlite3"
            wal = Path(str(db) + "-wal")
            check(not wal.exists() or not wal.stat().st_size)
            prior = sha256(db)
            copy = Path(tmp) / db.name
            shutil.copyfile(db, copy)
            check(sha256(copy) == prior)
            tickets = read(folder / "tickets.json")
            phases = Counter()
            for task in read(folder / "tasks.json"):
                result_row = api.task_action(ctx, copy, rev, task, "status")
                ticket = tickets[task["task_id"]]
                check(result_row.thread_id == ticket["thread_id"]
                      and result_row.ticket.model_dump(mode="json") == ticket["ticket"])
                phases[result_row.phase] += 1
            check(sha256(db) == prior and len(tickets) == phases.total())
            result[f"H{i}"] = dict(phases=dict(phases), checkpoint=prior)
    return result


def audit():
    dataset = verify()
    rows, calls = load_rows("runs.jsonl"), load_rows("calls.jsonl")
    check(LEDGER.exists() and calls == history())
    plan = json.loads(LOCK.read_text())
    check(sorted([r["case_id"], r["arm"], r["repeat"]] for r in rows) == sorted(plan["design"]))
    whitelist = set(json.loads((OUT / "wire_hashes.json").read_text()))
    payloads = {c["slot"]: c for c in calls}
    check(len(payloads) == len(calls) <= plan["max_slots_including_probes"] <= 500)
    check([r["seq"] for r in calls] == list(range(1, len(calls)+1)))
    for c in calls:
        payload = c["request"]
        check(digest(payload) == c["sha"] and {k:v for k,v in payload.items() if k != "messages"} == SETTINGS)
        if c["slot"] == "probe-01":
            check(payload["messages"] == [dict(role="user", content='合成接口测试。只返回 JSON 对象 {"ready":true}。')])
        else:
            check(digest(payload["messages"]) in whitelist)
        if c.get("usage"):
            u = c["usage"]
            check(u["prompt_tokens"] + u["completion_tokens"] == u["total_tokens"])
            check(u["prompt_cache_hit_tokens"] + u["prompt_cache_miss_tokens"] == u["prompt_tokens"])
    extras = {"probe-01", *(f"bridge-H{i}" for i in range(1, 5)),
              *(f"open-{i+1:02d}-{rep}" for i in range(len(QUESTIONS)) for rep in (1, 2))}
    charged = Counter(c["slot"] for r in rows for c in r["calls"] if not c["shared"])
    check(len(charged) == sum(charged.values()) and set(charged) | extras == set(payloads))
    cards = {c["id"]: c for c in dataset["cases"]}
    for r in rows:
        card = cards[r["case_id"]]
        check(r["snapshot_hash"] == digest(card) and r["released"] is False)
        check(len(r["reads"]) == len(r["trace"]) <= 2 and len(r["calls"]) <= 3)
        check(len({a for a, _ in r["reads"]}) == len(r["reads"]))
        for (tool, value), rec in zip(r["reads"], r["trace"], strict=True):
            check(tool == rec["tool"] and value == rec["result"]["result_ref"] == card["facts"][tool])
        for c in r["calls"]:
            check(c["slot"] in charged and c["outcome"] == payloads[c["slot"]]["outcome"])
    counts = crosscount(rows)
    stats = json.loads((OUT / "summary.json").read_text())
    for arm, fields in counts.items():
        check(all(stats["arms"][arm][key] == value for key, value in fields.items()))
    primary = sum(r["metrics"]["correct"]*(1 if r["arm"] == "B3" else -1)
                  for r in rows if r["arm"] in ("B2", "B3"))
    check(round(primary*100/counts["B3"]["n"], 3) == stats["comparisons"]["B2"]["delta_pp"])
    charge = stats["usage"]
    check(sum(c["usage"]["total_tokens"] for c in calls if c.get("usage")) == charge["tokens"])
    check(abs((charge["cache_hit"]+50*charge["cache_miss"]+200*charge["completion_tokens"])
              /50_000_000 - charge["estimated_cny"]) < 1e-8)
    with (OUT / "open_review.csv").open(encoding="utf-8-sig", newline="") as stream:
        reviews = list(csv.DictReader(stream))
    check(len(reviews) == len(QUESTIONS)*2 and len({r["请求"] for r in reviews}) == len(reviews))
    for item in reviews:
        check(item["原答"] == json.loads(payloads[item["请求"]]["answer"])["reply"])
    check(sum(int(r["命中数"]) for r in reviews) == stats["open"]["points"])
    def sheet(name):
        with (OUT / name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    tasks, answers, keys = map(sheet, ("blind_tasks.csv", "blind_review.csv", "blind_key.csv"))
    check(len(tasks) == len({t["任务盲号"] for t in tasks}) == len(cards))
    check(len(answers) == len(keys) == len({r["盲号"] for r in keys}) == len(rows))
    check({(r["盲号"], r["任务盲号"]) for r in answers} == {(r["盲号"], r["任务盲号"]) for r in keys})
    check({t["任务盲号"] for t in tasks} == {r["任务盲号"] for r in answers})
    check({(r["题号"], r["组"], int(r["重复"])) for r in keys} == set(map(tuple, plan["design"])))
    check(all(not {"组", "题号", "预设主张", "通过", "首要扣分"}.intersection(r) for r in tasks + answers))
    out = dict(requests=len(calls), records=len(rows), read_receipts=sum(len(r["trace"]) for r in rows),
               shared_proposals=sum(c["shared"] for r in rows for c in r["calls"]),
               sql=counts, matched=True, outbound_templates=len(whitelist), open_answers=len(reviews),
               registered_reviews=queue_status())
    save("audit.json", out)
    print(json.dumps(out, ensure_ascii=False))
