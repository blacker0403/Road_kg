"""Read only the original evidence. Sign the local C6 deliverables after reconciliation."""

import csv
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from pavement_knowledge.agent_client.model import decode_response
from pavement_knowledge.agent_client.task_state import digest
from pavement_knowledge.audits.manifest_guard import (
    sha256,
    verify_all_protected_manifests,
)

from . import author, common, gateway, report, scoring
from .common import ABLATIONS, ARMS, ROOT, design, records, save
from .runner import business
from .study import locked, review_labels


def require(ok, message):
    if not ok:
        raise ValueError("C6 审计未通过：" + message)


def sheet(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def as_csv(record):
    return {k: "" if v is None else str(v) for k, v in record.items()}


def drift(members):
    return [
        name
        for name, expected in members.items()
        if not (ROOT / name).is_file() or sha256(ROOT / name) != expected
    ]


def check_list(path, count, pin):
    items = path.read_text().splitlines()
    members = {name: h for h, name in (line.split("  ", 1) for line in items)}
    require(len(items) == len(members) == count and sha256(path) == pin, str(path))
    return {"checked": count, "drift": drift(members), "sha256": pin}


def protections():
    before = report.read("before.json")
    protected = verify_all_protected_manifests(ROOT)
    n = sum(m["checked"] for m in protected["manifests"].values())
    require(
        len(protected["manifests"]) == 9
        and protected["all_intact"]
        and n == 830
        and protected == before["protected"],
        "核心保护清单",
    )
    path = ROOT / "data/benchmark/knowledge_v3_unexposed/manifest.json"
    packet = json.loads(path.read_text())
    sealed = packet["inputs_sha256"] | packet["outputs_sha256"]
    changed = drift(sealed)
    require(len(sealed) == 74 and not changed, "未暴露基准 " + str(changed))
    c5 = ROOT / "results/research/agent_client_upgrade/20261213"
    lists = {}
    for name, file, expected in (
        ("inputs", common.OUT / "inputs.sha256", 13),
        ("old_evaluation", ROOT / "results/research/agent_evaluation/20261212/checksums.sha256", 40),
        ("c5_delivery", c5 / "checksums.sha256", 30),
        ("c5_build", c5 / "c5_files.sha256", 39),
    ):
        lists[name] = check_list(file, expected, before[name]["list_sha256"])
        if name != "c5_build":
            require(not lists[name]["drift"], name + str(lists[name]["drift"]))
    # C5 source predates the C6 fixes. The archived delivery and the C6 freeze are separate seals.
    history = lists.pop("c5_build")
    history["changed_from_c5"] = history.pop("drift")
    freeze = check_list(common.OUT / "freeze.sha256", 45, report.read("offline.json")["freeze"])
    require(not freeze["drift"], str(freeze["drift"]))
    return {
        "protected": protected,
        "protected_files": n,
        "protected_drift": [name for v in protected["manifests"].values() for name in v["drift"]],
        "unexposed": {"checked": len(sealed), "drift": changed, "sha256": sha256(path)},
        "freeze": freeze,
        "freeze_drift": freeze["drift"],
        **lists,
        "historical_c5_build": history,
    }


def evidence(ws, config, cases, schedule, labels, events):
    require(sha256(Path(author.__file__)) == config["author_sha"], "出题代码")
    require(author.compile_cases(ws) == (cases, labels), "题目与独立计算标签")
    order = [(e["id"], e["arm"], e["rep"]) for e in events]
    require(
        len(cases) == config["n"] == 48
        and len(set(order)) == config["runs"] == 432
        and order == list(map(tuple, schedule)) == list(design(cases)),
        "题号、顺序或重复号",
    )
    require(len(list((common.OUT / "runs").glob("*.json"))) == len(events), "单次轨迹数")
    for e, (item, arm, rep) in zip(events, order, strict=True):
        name = f"runs/{item}-{arm}-{rep}.json"
        require(report.read(name) == e, name)
    replay = report.read("replay.json")
    require(
        replay["runs"] == len(events)
        and replay["network"] == 0
        and replay["failed"] == []
        and all(
            replay[k] is True for k in ("business_same", "score_same", "ledger_unchanged", "no_new_question")
        )
        and replay["ledger_sha"] == sha256(common.LEDGERS / "formal.sqlite3")
        and replay["business_hash"] == digest([business(r) for r in events]),
        "重放或账本摘要",
    )
    offline = report.read("offline.json")
    require(
        offline["remote"] == 0
        and offline["status"] == "passed"
        and offline["order"] == "reverse"
        and offline["scripted_runs"] == 2 * len(cases)
        and [v["id"] for v in offline["same_inputs"]] == [c["id"] for c in cases],
        "离线公平性预检",
    )
    first = {v["id"]: v["initial"] for v in offline["same_inputs"] if v["same"] is True}
    require(len(first) == len(cases), "首卡不相同")
    for e in events:
        if e["arm"] in ("R2", "R3"):
            proposals = e["turns"][0]["proposals"]
            require((proposals[0]["wire"] if proposals else None) == first[e["id"]], "正式首卡与预检不符")
    overlap = report.read("overlap.json")
    require(overlap["full_script_duplicates"] == 0 and overlap == author.overlap(cases), "重复与来源筛查")
    return {
        "replay": replay,
        "offline": {
            "pairs": len(first),
            "scripted_runs": offline["scripted_runs"],
            "matched_formal_pairs": 2 * len(first),
            "remote": offline["remote"],
        },
        "overlap": {
            "screened": len(overlap["screen"]),
            "full_script_duplicates": overlap["full_script_duplicates"],
            "max_similarity": max(row["similarity"] for row in overlap["screen"]),
            "source_files": overlap["source_files"],
            "shared": overlap["shared"],
        },
    }


def query_book(path):
    """Use independent SQL access, without constructing a provider, gateway ledger or session store."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", path.name)
        return {
            r["slot"]: dict(r)
            for r in db.execute("""
            SELECT slot, sha, status, model, card, content, high, started, usage,
                   json_extract(usage, '$.prompt_cache_hit_tokens') AS prompt_cache_hit_tokens,
                   json_extract(usage, '$.prompt_cache_miss_tokens') AS prompt_cache_miss_tokens,
                   json_extract(usage, '$.prompt_tokens') AS prompt_tokens,
                   json_extract(usage, '$.completion_tokens') AS completion_tokens,
                   json_extract(usage, '$.total_tokens') AS total_tokens
            FROM calls ORDER BY rowid
        """)
        }


def account(rows, statuses, config):
    """Recompute in decimal CNY from token fields, independently of gateway.cost and report.costs."""
    counts = Counter(r["status"] for r in rows)
    models = Counter(r["model"] for r in rows if r["model"])
    rates = config["prices"]["CNY_per_million_hit_miss_output"]
    fees = dict.fromkeys(rates, Decimal(0))
    missing = 0
    for r in rows:
        hit, miss, prompt, output, total = (r[k] for k in report.TOKENS)
        if None in (hit, miss, prompt, output):
            require(r["high"] is None and r["status"] != "ok", "未知计费 " + r["slot"])
            missing += 1
            continue
        require(
            all(type(n) is int and n >= 0 for n in (hit, miss, output))
            and hit + miss == prompt
            and prompt + output == total,
            "token 平衡 " + r["slot"],
        )
        for level, prices in rates.items():
            fee = sum(Decimal(str(p)) * n for p, n in zip(prices, (hit, miss, output), strict=True)) / 10**6
            if level == "peak":
                require(r["high"] is not None and Decimal(str(r["high"])) == fee, "逐次费用 " + r["slot"])
            fees[level] += fee
    return {
        "calls": len(rows),
        **{s: counts[s] for s in statuses},
        **{k: sum(r[k] for r in rows if r[k] is not None) for k in report.TOKENS},
        "unknown_cost_calls": missing,
        **{f"cost_{k}_cny": None if rows and missing == len(rows) else float(v) for k, v in fees.items()},
        "requested_model": config["model"]["requested"] if rows else "",
        "returned_model": "|".join(sorted(models)),
        "model_reported_calls": models.total(),
    }


def verify_books(ws, config, metrics, checks):
    books, hashes = {}, {}
    for name in ("formal", "development", "recheck", "calibration", "browser"):
        path = common.LEDGERS / f"{name}.sqlite3"
        hashes[name] = sha256(path)
        books[name] = query_book(path)
        require(sha256(path) == hashes[name], name + " 账本变动")
    all_rows = [r for book in books.values() for r in book.values()]
    status = {r["status"] for r in all_rows}
    formal = books["formal"]
    require(len(formal) == 1328 <= config["limits"]["maximum_requests"], "正式预留数")
    require(min(r["started"] for r in formal.values()) >= config["frozen_at_utc"], "正式请求早于冻结")
    require(sum(k.split("/")[1] in ARMS for k in formal) <= config["limits"]["main_max"], "主组上限")
    forbidden = {v for r in ws.routes.values() for v in (r["owner"], r["name"].split()[0], r["route_id"])}
    leaks = []
    for slot, r in formal.items():
        try:
            gateway.validate_card(json.loads(r["card"]), forbidden)
        except ValueError:
            leaks.append(slot)
    require(not leaks, f"正式卡片脱敏异常 {len(leaks)}")
    incident = report.read("interruption_1.json")
    require(
        incident["submitted"] == len(incident["slots"])
        and incident["slots"]
        == [[k, r["status"], r["sha"]] for k, r in list(formal.items())[: incident["submitted"]]]
        and set(incident["cancellations"]) == {k for k, r in formal.items() if r["status"] == "cancelled"},
        "中断前槽位或取消记录",
    )
    pilots = {}
    for name in ("calibration", "development", "recheck"):
        live, plan = report.read(f"{name}/live.json"), report.read(f"{name}/plan.json")
        saved = [report.read(f"{name}/live/{r['id']}-{r['arm']}-0.json") for r in live]
        require(
            len(books[name]) <= plan["cap"]
            and all(c["scope"] == "F" for c in plan["inputs"])
            and [(r["id"], r["arm"]) for r in saved] == [(c["id"], a) for c in plan["inputs"] for a in ARMS]
            and {p["slot"]: p["wire"] for r in saved for t in r["turns"] for p in t["proposals"]}
            == {k: r["sha"] for k, r in books[name].items()},
            name + " 开发槽位",
        )
        require(
            all(
                row["states"] == [t["state"] for t in r["turns"]]
                and row["reads"] == [[ref["tool"] for ref in t["refs"]] for t in r["turns"]]
                for row, r in zip(live, saved, strict=True)
            ),
            name + " 开发回执",
        )
        pilots[name] = {
            "runs": len(saved),
            "tasks": len(plan["inputs"]),
            "states": dict(Counter(t["state"] for r in saved for t in r["turns"])),
        }
    require(
        metrics["controls"]
        == {
            "pilots": pilots,
            "replayed": checks["replay"]["runs"],
            "scripted_runs": checks["offline"]["scripted_runs"],
            "interruption": {k: v for k, v in incident.items() if k != "slots"},
            "source_files": checks["overlap"]["source_files"],
            "duplicates": checks["overlap"]["full_script_duplicates"],
            "max_similarity": checks["overlap"]["max_similarity"],
            "cards_checked": len(formal),
            "sensitive_leaks": len(leaks),
        },
        "metrics.json 预检、中断与开发记录",
    )
    require(len(books["browser"]) <= 3, "浏览器请求上限")
    ledgers = {k: account(list(v.values()), status, config) for k, v in books.items()}
    arms = {
        a: account([r for k, r in formal.items() if k.split("/")[1] == a], status, config)
        for a in (*ARMS, *ABLATIONS)
    }
    overall = account(all_rows, status, config)
    require(
        ledgers["formal"]["cost_peak_cny"] + ledgers["formal"]["unknown_cost_calls"] * 0.09
        <= config["limits"]["ceiling_cny_high"],
        "正式费用止损",
    )
    require(
        metrics["costs"]
        == {"ledgers": ledgers, "formal_arms": arms, "overall": overall, "prices": config["prices"]},
        "metrics.json 费用与用量",
    )
    costs = sheet(common.OUT / "costs.csv")
    expected = {("ledger", name + ".sqlite3", ""): v for name, v in ledgers.items()}
    expected.update({("arm", "formal.sqlite3", arm): v for arm, v in arms.items()})
    require(len(costs) == len(expected), "costs.csv 行数")
    for row in costs:
        key = (row.pop("scope"), row.pop("ledger"), row.pop("arm"))
        require(key in expected, "costs.csv 重复行或未知组")
        numbers = expected.pop(key)
        for level in ("peak", "off_peak"):
            field = f"cost_{level}_cny"
            require(float(row[field]) == numbers[field], "costs.csv " + field)
            row[field] = str(numbers[field])
        require(row == as_csv(numbers), "costs.csv " + str(key))
    return formal, {
        "ledger_sha256": hashes,
        "ledgers": ledgers,
        "formal_arms": arms,
        "overall": overall,
        "formal_cards_checked": len(formal),
        "sensitive_leaks": len(leaks),
        "unknown_cost_slots": [r["slot"] for r in all_rows if r["high"] is None],
    }


def reconcile(events, cases, labels, calls, metrics, config):
    rows = sheet(common.OUT / "judgements.csv")
    decisions = records(common.OUT / "decisions.jsonl")
    require(
        len(rows) == len(events) == len(decisions) and list(rows[0]) == report.JUDGEMENT_FIELDS,
        "逐次明细数量或字段",
    )
    by_id = {c["id"]: c for c in cases}
    scores, used = [], set()
    for event, row, decision in zip(events, rows, decisions, strict=True):
        item, arm, rep = event["id"], event["arm"], event["rep"]
        run = f"{item}/{arm}/{rep}"
        scored = scoring.score_run(event, by_id[item], labels[item])
        scores.append(scored)
        require(row == as_csv({k: scored[k] for k in report.JUDGEMENT_FIELDS}), "judgements.csv " + run)
        require(
            decision == report.decision(event, labels[item], calls) | {"passed": scored["passed"]},
            "decisions.jsonl " + run,
        )
        require(len(event["turns"]) <= config["turns"], "回合数 " + run)
        for turn, t in enumerate(event["turns"], 1):
            require(t["turn"] == turn and len(t["proposals"]) <= config["limits"]["calls"], "请求上限 " + run)
            for i, p in enumerate(t["proposals"], 1):
                slot = f"{run}/{turn}/{i}"
                require(p["slot"] == slot and slot in calls and slot not in used, "请求归属 " + slot)
                used.add(slot)
                call = calls[slot]
                require(call["sha"] == p["wire"], "请求摘要 " + slot)
                if arm in ARMS:
                    require(digest(json.loads(call["card"])) == p["visible"], "可见卡片 " + slot)
                if call["status"] == "ok":
                    raw = decode_response(
                        {"choices": [{"message": {"content": call["content"]}}]}, json.loads(call["card"])
                    )
                    require(raw.model_dump() == p["raw"], "模型原提案 " + slot)
                else:
                    require("raw" not in p and "applied" not in p, "异常槽位产生了动作 " + slot)
    require(used == set(calls), "未归属的正式请求")
    counts = {}
    for arm in (*ARMS, *ABLATIONS):
        batch = [r for r in rows if r["arm"] == arm]
        passed = sum(int(r["passed"]) for r in batch)
        n = sum(int(r["requests"]) for r in batch)
        group = metrics["arms"][arm]
        require(
            group["task"]["n"] == passed
            and group["task"]["d"] == len(batch)
            and group["requests"] == n == sum(k.split("/")[1] == arm for k in calls),
            arm + " 数量",
        )
        counts[arm] = {"runs": len(batch), "passed": passed, "calls": n}
    for k, value in scoring.analysis(scores, labels).items():
        require(metrics[k] == value, "metrics.json " + k)
    failures = report.diagnostics(scores, decisions, labels, config["tool_registry"])
    require(sheet(common.OUT / "failure_cases.csv") == [as_csv(r) for r in failures], "失败复核明细")
    for k, value in report.extra_metrics(scores, decisions, failures, config, calls).items():
        require(metrics[k] == value, "诊断 " + k)
    require(
        metrics["r3_withheld"]["patterns"]
        == {
            "unbound_quantity": 89,
            "unbound_comparison": 12,
            "forecast_only": 3,
            "index_only": 2,
        }
        and metrics["r3_withheld"]["total"] == 106
        and len(metrics["r3_failures"]) == 23,
        "R3 拦截及失败",
    )
    require((common.OUT / "report.md").read_text() == report.markdown(config, metrics), "报告与指标不一致")
    return {"runs": len(rows), "arms": counts, "slots_reconciled": len(used), "failure_rows": len(failures)}


def verify_blind(ws, cases, events, config):
    sheets = report.blind_sheets(ws, cases, events, config["seed"])
    for name, expected in sheets.items():
        path = common.REVIEW / name
        rows = sheet(path)
        fields = report.RATINGS if name == "blind_review.csv" else report.TASK_RATINGS
        require(
            rows == expected and all(not r[k] for r in rows for k in fields), "盲评表非空或题答不符 " + name
        )
        text = path.read_text()
        require(
            not re.search(r"R[0-3]|deepseek|固定检索|[0-9a-f]{24,}|K\d+\+|[GS]\d{1,5}", text, re.IGNORECASE)
            and not any(r["name"].split()[0] in text or r["owner"] in text for r in ws.routes.values()),
            "盲评表出现组别、位置或单位标识",
        )
    tasks, answers = sheets["blind_tasks.csv"], sheets["blind_review.csv"]
    require(
        len(tasks) == len({r["task_id"] for r in tasks}) == 48
        and len(answers) == len({r["blind_id"] for r in answers}) == 288
        and Counter(r["task_id"] for r in answers) == {r["task_id"]: 6 for r in tasks},
        "盲评表配对",
    )
    return {"tasks": len(tasks), "answers": len(answers), "human_ratings": 0, "independent_review": "pending"}


def audit(ws):
    config, cases, schedule = locked(ws)
    labels = review_labels(config)
    events = records(common.OUT / "events.jsonl")
    metrics = report.read("metrics.json")
    checks = protections()
    checks.update(evidence(ws, config, cases, schedule, labels, events))
    calls, accounting = verify_books(ws, config, metrics, checks)
    checks.update(accounting)
    checks.update(reconcile(events, cases, labels, calls, metrics, config))
    checks["blind_review"] = verify_blind(ws, cases, events, config)
    checks["reconciliation_ok"] = True
    checks["all_passed"] = True
    checks["scope"] = "冻结、内部分数、账本、脱敏规则与交付完整性。独立工程盲评待进行。"
    checks["publication_code"] = {p.name: sha256(p) for p in (Path(__file__), Path(report.__file__))}
    save(common.OUT / "audit.json", checks)

    target = common.OUT / "checksums.sha256"
    files = [p for p in common.OUT.rglob("*") if p.is_file() and p != target]
    files.extend(common.REVIEW / name for name in ("blind_tasks.csv", "blind_review.csv"))
    root = common.OUT.parents[3]
    target.write_text("".join(f"{sha256(p)}  {p.relative_to(root)}\n" for p in sorted(files)))
    print(
        f"C6 离线审计通过：9 份保护清单 {checks['protected_files']} 项，冻结 {checks['freeze']['checked']} 项，"
        f"{checks['runs']} 次运行，正式卡片 {len(calls)} 张，敏感命中 {checks['sensitive_leaks']}，"
        f"五库 {checks['overall']['calls']} 次请求，校验清单 {len(files)} 项。"
    )
