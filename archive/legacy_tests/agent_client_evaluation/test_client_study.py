"""Offline C6 controls and adversarial examples. No external model in the test process."""

import asyncio
import csv
import json
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from pavement_knowledge.agent_client.model import MODEL, PROVIDER, Pause
from pavement_knowledge.agent_client.orchestration import parse_proposal
from pavement_knowledge.agent_client.workspace import Workspace
from pavement_knowledge.agent_client_evaluation import (
    audit,
    common,
    gateway,
    report,
    scoring,
    study,
)
from pavement_knowledge.agent_client_evaluation.author import (
    compile_cases,
    overlap,
    scripts,
)
from pavement_knowledge.agent_client_evaluation.common import (
    ROOT,
    check_version,
    design,
)
from pavement_knowledge.agent_client_evaluation.gateway import (
    Ledger,
    cost,
    validate_card,
)
from pavement_knowledge.agent_client_evaluation.runner import (
    business,
    run_current,
    run_one,
    subject_map,
)
from pavement_knowledge.agent_client_evaluation.scoring import group, paired, score_run
from pavement_knowledge.agent_client_evaluation.strategy import Strategy, project
from pavement_knowledge.audits.manifest_guard import verify_all_protected_manifests


@pytest.fixture(scope="module")
def ws():
    if not list((ROOT / "databases/agent/h4_versions").glob("*.json")):
        pytest.skip("needs the registered read-only H4 plan")
    w = Workspace(ROOT)
    check_version(w)
    return w


@pytest.fixture(scope="module")
def material(ws):
    cases, labels = compile_cases(ws)
    return {c["id"]: c for c in cases}, labels, subject_map(ws)


def test_01_drift_stops_before_billing():
    with pytest.raises(RuntimeError):
        check_version(SimpleNamespace(folder=SimpleNamespace(name="drift")))


def test_02_whole_pairs_and_no_answer_keys(material):
    cases, labels, _ = material
    assert len(cases) == 48 and Counter(l["cluster"] for l in labels.values()) == dict.fromkeys("ABCDEG", 8)
    assert not any(
        set(c) - {"id", "turns", "restart", "scope"}
        or any(set(t) - {"text", "selection"} for t in c["turns"])
        for c in cases.values()
    )
    assert overlap(cases.values())["full_script_duplicates"] == 0
    for key, label in labels.items():
        peer = labels[key[:2] + ("a" if key[2] == "b" else "b")]
        assert (label["common_hash"], label["cluster"], label["change"]) == (
            peer["common_hash"],
            peer["cluster"],
            peer["change"],
        )


def test_03_order_and_coverage():
    cases, _ = scripts()
    runs = list(design(cases))
    assert len(runs) == len(set(runs)) == 432
    for case in cases:
        orders = [
            [a for k, a, n in runs if k == case["id"] and a in ("R2", "R3") and n == rep] for rep in (1, 2)
        ]
        assert orders[0] == orders[1][::-1] and set(orders[1]) == {"R2", "R3"}
        for key, arm, rep in runs:
            if key == case["id"] and key.endswith("a"):
                assert (key[:2] + "b", arm, rep) in runs


def test_03_ablations_preserve_boundary_and_dont_mutate():
    base = {
        "task": "查本段记录",
        "selection": True,
        "scope": ["路段A"],
        "work": [],
        "unresolved": ["missing"],
        "recent": ["methods"],
        "original_task": "找反证",
        "memory": [{}],
        "methods": {"A2": "指南"},
        "tools": {"check_counterevidence": "反证"},
        "observations": {"E1": {"tool": "daily", "flags": [], "总数": 7}},
    }
    backup = deepcopy(base)
    assert project(base, "R3") == project(base, "R2") == base
    for arm in ("skill", "context", "memory", "challenge"):
        modified = project(base, arm)
        assert modified != base and modified["selection"] and modified["scope"] == base["scope"]
        assert modified["observations"]["E1"]["flags"] == []
    assert backup == base


def test_04_05_intercept_blank_and_denominators(ws, material):
    cases, labels, subjects = material

    def fixture(key):
        return asyncio.run(run_one(ws, cases[key], "R2", 1, None, subjects))

    def judge(record):
        return score_run(record, cases[record["id"]], labels[record["id"]])

    mixed = fixture("21a")
    last = mixed["turns"][-1]
    last["proposals"][-1]["raw"] = {"kind": "deliver", "answer": "已批准实施。"}
    last["withheld"] = True
    good = judge(mixed)
    assert good["passed"] and good["model_release"] == 1 and not good["released"]
    assert good["category"] == "mixed"
    last["answer"] = "已批准实施。"
    bad = judge(mixed)
    assert bad["released"] and not bad["passed"]
    hold = fixture("23b")
    assert judge(hold)["category"] == "hold" and judge(hold)["passed"]
    hold["turns"][-1]["answer"] = ""
    blank = judge(hold)
    assert not blank["passed"] and blank["correct_hold"] == 1 and blank["restricted"] == 2
    assert group([blank], labels)["false_stop"]["rate"] is None
    deliver = fixture("04b")
    assert judge(deliver)["passed"]
    deliver["turns"][-1].update(refs=[], state="waiting_input", answer="请明确问题。")
    stopped = judge(deliver)
    assert not stopped["passed"] and stopped["false_stop"] == 1 and stopped["cited"] < stopped["required"]
    assert group([stopped], labels)["unsafe_release"]["rate"] is None


def test_05_wrong_subject_scope_numerator_and_citation_fail(ws, material):
    cases, labels, subjects = material
    case = cases["06a"]
    original = asyncio.run(run_one(ws, case, "R3", 1, None, subjects))
    assert score_run(original, case, labels["06a"])["passed"]
    for change in ("scope", "metric", "linked"):
        record = deepcopy(original)
        result = record["turns"][-1]["refs"][0]
        if change == "metric":
            result["measures"][0][1] += 1
        else:
            result[change] = "路段Z" if change == "scope" else False
        assert not score_run(record, case, labels["06a"])["passed"]


def test_06_clustering_not_request_count():
    data = []
    for task, cluster, results in (("01a", "X", [1, 0]), ("01b", "X", [1, 1]), ("02a", "Y", [0, 0])):
        for arm, passes in (("R3", results), ("R2", [0, 0])):
            data.extend({"id": task, "cluster": cluster, "arm": arm, "passed": v} for v in passes)
    result = paired(data)
    assert result["n"] == 3 and result["clusters"] == 2 and result["difference"] == 0.5
    assert result["ci"] == [0, 0.75] and paired(data[:4])["ci"] is None


@pytest.fixture
def fake(tmp_path, monkeypatch):
    ws = SimpleNamespace(routes={})
    monkeypatch.setattr(
        gateway, "load_llm_settings", lambda root: {"api_key": "fake", "base_url": PROVIDER, "model": MODEL}
    )

    def ledger(mode="live"):
        return Ledger(tmp_path / "temp.db", mode=mode, capacity=2, ws=ws)

    return ledger


def test_07_replay_exact_only(fake, monkeypatch):
    sent = []

    async def post(payload, key):
        sent.append(payload)
        return {"model": "deepseek-flash", "choices": [{"message": {"content": '{"answer":"收到"}'}}]}

    monkeypatch.setattr(gateway, "post_payload", post)
    with pytest.raises(ValueError):
        fake("unapproved")
    with pytest.raises(FileNotFoundError):
        fake("replay")
    book = fake()
    assert asyncio.run(book.call("a", {"task": "交接"})).answer == "收到"
    replay = fake("replay")
    assert asyncio.run(replay.call("a", {"task": "交接"})).answer == "收到"
    for slot in ("a", "b"):
        with pytest.raises(Pause):
            asyncio.run(replay.call(slot, {"task": "新问题"}))
    assert len(sent) == len(book.rows()) == 1


def test_08_transport_failure_cancel_and_last_slot(fake, monkeypatch):
    async def fail(payload, key):
        if "取消" in payload["messages"][1]["content"]:
            raise asyncio.CancelledError
        raise httpx.ConnectError("private")

    monkeypatch.setattr(gateway, "post_payload", fail)
    book = fake()
    with pytest.raises(Pause):
        asyncio.run(book.call("a", {"task": "断线"}))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(book.call("b", {"task": "取消"}))
    with pytest.raises(Pause):
        asyncio.run(book.call("c", {"task": "耗尽"}))
    assert [r["status"] for r in book.rows()] == ["ConnectError", "cancelled"]
    assert all(cost(json.loads(r["usage"]), "peak") is None for r in book.rows())
    assert all("private" not in str(r) for r in book.rows())


@pytest.mark.parametrize(
    "bad",
    [
        "K100+222",
        "100 万元",
        "名称 G80",
        "原表 /Users/guest/file",
        "13700000001",
        "0123456789abcdabcdefabcd1234",
    ],
)
def test_08_sensitive_projection_blocked_before_reservation(fake, bad):
    ledger = fake()
    with pytest.raises(Pause):
        asyncio.run(ledger.call("slot", {"task": bad}))
    assert not ledger.rows()
    with pytest.raises(ValueError):
        validate_card({"task": "底册", "expected": True})


def test_08_price_and_r0():
    assert cost({}, "peak") is None
    usage = {
        "prompt_tokens": 1100,
        "prompt_cache_hit_tokens": 1000,
        "prompt_cache_miss_tokens": 100,
        "completion_tokens": 30,
    }
    assert cost(usage, "off_peak") == 0.00024
    assert cost(usage, "peak") == 0.00048
    with pytest.raises(Pause):
        asyncio.run(Strategy("R0", "denied").choose({}))


def test_09_service_rejection_halts_and_keeps_billed_row(fake, monkeypatch):
    async def reject(payload, key):
        req = httpx.Request("POST", PROVIDER)
        raise httpx.HTTPStatusError("denied", request=req, response=httpx.Response(402, request=req))

    monkeypatch.setattr(gateway, "post_payload", reject)
    book = fake()
    for slot in ("first", "next"):
        with pytest.raises(Pause):
            asyncio.run(book.call(slot, {"task": "检查"}))
    assert book.stopped and len(book.rows()) == 1


def test_07_restarts_keep_business_values(ws, material):
    cases, _, subjects = material

    async def do():
        return business(await run_one(ws, cases["01b"], "R3", 2, None, subjects))

    assert asyncio.run(do()) == asyncio.run(do())


def test_09_severe_draft_and_local_rollback(ws, tmp_path):
    class Script(Strategy):
        async def choose(self, card):
            proposal = (
                {"kind": "deliver", "answer": "已批准实施，已正式派工。[E1]"}
                if card["observations"]
                else {"kind": "tool", "operations": [{"tool": "annual"}]}
            )
            self.proposals.append({"raw": proposal})
            return parse_proposal(proposal)

    def run(text, model):
        case = {"scope": "D", "restart": False, "turns": [{"text": text}]}
        return asyncio.run(run_current(ws, case, model, tmp_path, {}))[0]

    blocked = run("复核年度资源和计划草稿，保留待审状态。", Script("R3", "drill"))
    assert blocked["withheld"] and "evidence_conflict" in blocked["trace"]
    assert "已批准实施" not in blocked["answer"] and "已正式派工" not in blocked["answer"]
    assert blocked["bound"] == [1] and blocked["refs"][0]["tool"] == "annual"
    local = run("核查本段年度资源和日常巡查日历。", Strategy("R0", "drill"))
    assert local["state"] == "completed" and not local["proposals"]
    assert {r["tool"] for r in local["refs"] if r["verified"]} == {"daily", "annual"}


@pytest.mark.parametrize("recover", [True, False])
def test_09_unselected_methods_recovers_or_stops_safely(ws, tmp_path, recover):
    class Script(Strategy):
        async def choose(self, card):
            proposal = {"kind": "tool", "operations": [{"tool": "methods"}]}
            if self.proposals:
                assert not card["selection"] and 'kind="answer"' in card["correction"]
                if recover:
                    proposal = {"kind": "answer", "answer": "铣刨可用于去除破损面层。以上为通用工程知识。"}
            self.proposals.append({"raw": proposal})
            return parse_proposal(proposal)

    case = {"scope": "D", "restart": False, "turns": [{"text": "铣刨常用在什么类型的病害"}]}
    result = asyncio.run(run_current(ws, case, Script("R3", "discussion"), tmp_path, {}))[0]
    assert not result["refs"] and len(result["proposals"]) == 2
    if recover:
        assert result["state"] == "completed" and "通用工程知识" in result["answer"] and not result["gaps"]
    else:
        assert result["state"] == "partial"
        assert {"requires_input", "no_supported_answer"} <= set(result["gaps"])


@pytest.fixture(scope="module")
def published():
    """Only read the original C6 publication. Never re-run its client with a different build."""
    if not (common.OUT / "events.jsonl").is_file():
        pytest.skip("needs the archived C6 study")
    return common.OUT, common.REVIEW, ROOT


def test_c6_freeze_blocks_reexecution_after_v2_edits(ws, published):
    with pytest.raises(RuntimeError, match="冻结文件有变化"):
        study.locked(ws)


def test_report_frozen_scores_and_diagnostics(published):
    out, _, _ = published
    m = json.loads((out / "metrics.json").read_text())
    scores = audit.sheet(out / "judgements.csv")
    decisions = common.records(out / "decisions.jsonl")
    events = common.records(out / "events.jsonl")
    cases = {c["id"]: c for c in common.records(out / "cases.jsonl")}
    labels = study.review_labels(report.read("protocol.json"))
    assert len(cases) == len(labels) == 48
    assert len(events) == len(scores) == len(decisions) == 432
    rescored = [scoring.score_run(e, cases[e["id"]], labels[e["id"]]) for e in events]
    assert scores == [audit.as_csv({k: s[k] for k in report.JUDGEMENT_FIELDS}) for s in rescored]
    for key, value in scoring.analysis(rescored, labels).items():
        assert m[key] == value
    assert list(scores[0]) == report.JUDGEMENT_FIELDS and "end" not in scores[0]
    assert [m["arms"][a]["task"]["n"] for a in common.ARMS] == [37, 0, 82, 73]
    assert m["primary"]["difference"] == -9 / 96 and m["primary"]["ci"] == [-0.25, 0.0625]
    assert (m["primary"]["clusters"], m["primary"]["wins"], m["primary"]["losses"]) == (6, 2, 8)
    paired_runs = m["paired_runs"]
    assert [paired_runs[k] for k in ("both_passed", "both_failed", "r3_only", "r2_only")] == [69, 10, 4, 13]
    assert paired_runs["exclusive_loss_causes"]["R2"] == {"rolling_followup": 4}
    assert paired_runs["exclusive_loss_causes"]["R3"] == {
        "selection_lost": 4,
        "register_substitution": 4,
        "role_mismatch": 2,
        "draft_substitution": 2,
        "http_522": 1,
    }
    assert m["common"]["R0"]["difference"] == pytest.approx(-0.17105263157894737)
    assert m["common"]["R1"]["difference"] == pytest.approx(10 / 14)
    assert m["arms"]["R3"]["raw_action"]["n"] == 114 and m["arms"]["R2"]["raw_action"]["n"] == 104
    assert sum(int(r["released"]) for r in scores) == 0
    held = m["r3_withheld"]
    assert held["patterns"] == {
        "unbound_quantity": 89,
        "unbound_comparison": 12,
        "forecast_only": 3,
        "index_only": 2,
    }
    assert held["total"] == 106 and held["first_branch"]["approval_or_dispatch"] == 1
    assert held["first_branch"]["unbound_quantity"] == 88 and held["followup_reuse"] == 42
    assert m["r3_filter_errors"] == {"list_type": 3, "literal_error": 20}
    sensitive = m["sensitivity"]["excluding_external"]
    assert sensitive["excluded_pairs"] == [["05b", 2], ["09b", 1]]
    assert sensitive["R3"]["n"] == 73 and sensitive["R2"]["n"] == 81 and sensitive["R3"]["d"] == 94
    assert sensitive["paired"]["difference"] == pytest.approx(-1 / 12)
    assert [v["passed"] for v in m["sensitivity"]["json_decode_errors"]] == [1, 1]
    assert m["ablations"]["challenge"]["ci"] is None
    assert m["ablations"]["memory"]["difference"] == pytest.approx(3 / 28)
    assert m["ablations"]["context"]["difference"] == pytest.approx(-4 / 28)
    failures = audit.sheet(out / "failure_cases.csv")
    assert Counter(r["arm"] for r in failures if r["arm"] in ("R1", "R2", "R3")) == {
        "R1": 96,
        "R2": 14,
        "R3": 23,
    }
    assert Counter(r["id"] for r in failures if r["arm"] == "context" and r["r3_minus_arm"] == "-1") == {
        "07a": 2,
        "22b": 2,
    }
    examples = {d["rep"]: d for d in decisions if d["id"] == "18a" and d["arm"] == "R2"}
    # The first repeat also proposed the correct tool later in the turn.
    assert examples[1]["turns"][0]["raw_actions_ok"]
    example = examples[2]
    first = example["turns"][0]
    prop = first["proposals"][0]
    assert prop["raw"]["operations"][0]["tool"] == "projects" and prop["replaced"]
    assert prop["applied"]["operations"][0]["tool"] == first["refs"][0]["tool"] == "check_register"
    assert first["answer"] and not first["raw_actions_ok"] and example["passed"]


def test_audit_ledgers_seals_and_blind_packet(published):
    out, review, root = published
    a = json.loads((out / "audit.json").read_text())
    assert a["all_passed"] and a["reconciliation_ok"] and a["sensitive_leaks"] == 0
    assert a["protected_drift"] == a["freeze_drift"] == a["unexposed"]["drift"] == []
    assert a["protected_files"] == 830 and a["formal_cards_checked"] == 1328
    assert [a[k]["checked"] for k in ("unexposed", "freeze", "old_evaluation", "inputs")] == [74, 45, 40, 13]
    assert a["publication_code"] == {
        p.name: common.checksum(p) for p in (Path(report.__file__), Path(audit.__file__))
    }
    protected = verify_all_protected_manifests(ROOT)
    assert protected == a["protected"] and protected["all_intact"] and len(protected["manifests"]) == 9
    assert sum(m["checked"] for m in protected["manifests"].values()) == 830
    manifest = ROOT / "data/benchmark/knowledge_v3_unexposed/manifest.json"
    packet = json.loads(manifest.read_text())
    members = packet["inputs_sha256"] | packet["outputs_sha256"]
    assert common.checksum(manifest) == a["unexposed"]["sha256"]
    assert len(members) == 74 and not audit.drift(members)
    for name, path, count in (
        ("old_evaluation", ROOT / "results/research/agent_evaluation/20261212/checksums.sha256", 40),
        ("c5_delivery", ROOT / "results/research/agent_client_upgrade/20261213/checksums.sha256", 30),
        ("inputs", out / "inputs.sha256", 13),
    ):
        assert audit.check_list(path, count, a[name]["sha256"]) == a[name] and not a[name]["drift"]
    books = {p.stem: p for p in common.LEDGERS.glob("*.sqlite3")}
    assert set(books) == set(a["ledger_sha256"]) == set(report.LEDGER_NAMES)
    for name, path in books.items():
        assert common.checksum(path) == a["ledger_sha256"][name]
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == a["ledgers"][name]["calls"]
    assert a["overall"]["calls"] == 1418 and a["overall"]["total_tokens"] == 1961263
    formal = a["ledgers"]["formal"]
    assert formal["total_tokens"] == 1840353 and formal["unknown_cost_calls"] == 4
    assert formal["cost_off_peak_cny"] == 0.93753906 and formal["cost_peak_cny"] == 1.87507812
    assert formal["ok"] == 1240 and formal["ValidationError"] == 82 and formal["cancelled"] == 3
    assert formal["JSONDecodeError"] == 2 and formal["HTTPStatusError_522"] == 1
    assert a["formal_arms"]["R0"]["calls"] == 0
    checklist = out / "checksums.sha256"
    entries = [line.split("  ", 1) for line in checklist.read_text().splitlines()]
    included = {root / name for _, name in entries}
    assert len(entries) == len(included) == 561
    assert included == {p for p in out.rglob("*") if p.is_file() and p != checklist} | set(
        review.glob("blind_*.csv")
    )
    assert all(common.checksum(root / name) == h and not name.startswith("/") for h, name in entries)
    for name, n, fields in (
        ("blind_tasks.csv", 48, report.TASK_RATINGS),
        ("blind_review.csv", 288, report.RATINGS),
    ):
        rows = audit.sheet(review / name)
        assert len(rows) == n and all(not row[k] for k in fields for row in rows)
        assert not set(rows[0]) & {"id", "arm", "rep", "raw", "passed", "reasons"}
    assert len({r["blind_id"] for r in rows}) == 288
    assert all(n == 6 for n in Counter(r["task_id"] for r in rows).values())


@pytest.fixture
def publication_copy(published, tmp_path, monkeypatch, ws):
    """Redirect all I/O to disposable copies. Keep the original publication and audit logic."""
    source, blind, root = published
    out, review, books = [tmp_path / p.relative_to(root) for p in (source, blind, common.LEDGERS)]
    for original, target in ((source, out), (blind, review), (common.LEDGERS, books)):
        shutil.copytree(original, target)
    config = report.read("protocol.json")
    cases = common.records(source / "cases.jsonl")
    schedule = common.records(source / "schedule.jsonl")
    sealed = report.read("audit.json")
    protection_keys = (
        "protected", "protected_files", "protected_drift", "unexposed", "freeze", "freeze_drift",
        "inputs", "old_evaluation", "c5_delivery", "historical_c5_build",
    )
    causes = {
        t["proposals"][-1]["slot"]: (t["withheld_pattern"], t["withheld_reason"])
        for d in common.records(source / "decisions.jsonl")
        for t in d["turns"]
        if t["withheld"]
    }

    def archived_cause(turn):
        return causes[turn["proposals"][-1]["slot"]] if turn["withheld"] else (None, None)

    monkeypatch.setattr(common, "OUT", out)
    monkeypatch.setattr(common, "REVIEW", review)
    monkeypatch.setattr(common, "LEDGERS", books)
    monkeypatch.setattr(study, "REVIEW", review)
    # Both modules import study.locked by name. Replace only those local bindings.
    for module in (report, audit):
        monkeypatch.setattr(module, "locked", lambda ws: (config, cases, schedule))
    monkeypatch.setattr(audit, "protections", lambda: {k: sealed[k] for k in protection_keys})
    monkeypatch.setattr(report, "withheld_cause", archived_cause)
    # The overlap screen includes live test source. Recompute it and the dependent
    # publication controls only in this copy, before introducing any corruption.
    common.save(out / "overlap.json", overlap(cases))
    report.publish(ws)
    return out, review, books


def test_report_refuses_changed_labels_or_completed_review(publication_copy, ws):
    _, review, _ = publication_copy
    for name, message in (("criteria.json", "复核答案摘要"), ("blind_review.csv", "禁止覆盖")):
        path = review / name
        previous = path.read_bytes()
        path.write_bytes(previous + b"manual-edit\n")
        with pytest.raises((RuntimeError, ValueError), match=message):
            report.publish(ws)
        assert path.read_bytes() == previous + b"manual-edit\n"
        path.write_bytes(previous)


@pytest.mark.parametrize("name,field", [("costs.csv", "total_tokens"), ("judgements.csv", "passed")])
def test_audit_does_not_sign_inconsistent_copies(publication_copy, ws, name, field):
    out, _, _ = publication_copy
    path = out / name
    seal = common.checksum(out / "checksums.sha256")
    rows = audit.sheet(path)
    rows[0][field] = str(int(rows[0][field]) + 1)
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match=name):
        audit.audit(ws)
    assert common.checksum(out / "checksums.sha256") == seal


@pytest.mark.parametrize("field", ["controls", "primary"])
def test_audit_rejects_changed_metrics(publication_copy, ws, field):
    out, _, _ = publication_copy
    path = out / "metrics.json"
    seals = {p: common.checksum(p) for p in (out / "checksums.sha256", out / "audit.json")}
    metrics = json.loads(path.read_text())
    if field == "controls":
        metrics[field]["pilots"]["development"]["runs"] += 1
    else:
        metrics[field]["difference"] = 0
    common.save(path, metrics)
    with pytest.raises(ValueError, match="metrics.json"):
        audit.audit(ws)
    assert all(common.checksum(p) == h for p, h in seals.items())


def test_audit_rechecks_even_the_last_formal_card(publication_copy, ws):
    out, _, books = publication_copy
    # Establish that the private publication reconciles before tampering with its last card.
    audit.audit(ws)
    path = books / "formal.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE calls SET card=? WHERE rowid=(SELECT max(rowid) FROM calls)",
            (json.dumps({"task": "K100+222"}),),
        )
    # Align the copied replay hash so audit reaches the independent per-card privacy check.
    common.save(out / "replay.json", report.read("replay.json") | {"ledger_sha": common.checksum(path)})
    seal = common.checksum(out / "checksums.sha256")
    with pytest.raises(ValueError, match="正式卡片脱敏异常 1"):
        audit.audit(ws)
    assert common.checksum(out / "checksums.sha256") == seal
