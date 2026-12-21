"""Real temporary sessions. Events in these tests block operations, never simulate progress."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest

TERMINAL = {"completed", "cancelled", "failed", "superseded"}


def request(**changes):
    from pavement_knowledge.agent_s02.runtime import RunRequest

    return RunRequest(
        **(
            dict(
                project_id="west",
                version="V1",
                question="这段去年的 PCI 是多少？",
                request_id=uuid4().hex,
                unit_id="up-12",
                year=2025,
                intent="fact",
            )
            | changes
        )
    )


def wait_for(agent, rid, pid="west", states=TERMINAL):
    end = monotonic() + 6
    while monotonic() < end:
        snapshot = agent.read(pid, rid)
        if snapshot["run"]["status"] in states:
            return snapshot
        sleep(0.01)
    raise AssertionError(snapshot["run"])


def ask(agent, **options):
    req = request(**options)
    return wait_for(agent, agent.submit(req)["run_id"], req.project_id)


def test_accepted_request_receipt_survives_restart_without_replaying_tools(tmp_path):
    from pavement_knowledge.agent_s02.runtime import Workbench, Problem

    req = request()
    with Workbench(tmp_path) as agent:
        with ThreadPoolExecutor(max_workers=6) as pool:
            receipts = list(pool.map(agent.submit, [req] * 8))
        assert sum(r["created"] for r in receipts) == 1
        (rid,) = {r["run_id"] for r in receipts}
        snapshot = wait_for(agent, rid)
        run = snapshot["run"]
        assert run["turn_status"] == "answered" and run["task_status"] == "verified"
        assert run["requests"] == 0 and "94.1" in run["answer"]
        assert snapshot["artifact"]["payload"]["rows"][0]["value"] == 94.1
        assert len(agent.history("west")) == 1
        assert run["artifact_id"] == snapshot["artifact"]["id"]
        events = snapshot["events"]
        assert [e["seq"] for e in events] == list(range(1, run["seq"] + 1))
        assert [e["tool"] for e in events if e["state"] == "done" and e["tool"]] == ["B1"]
        for event in events:
            assert all(
                event[k] == run[k]
                for k in ("project_id", "version", "task_id", "revision", "turn_id", "run_id", "session_id")
            )
            assert event["actor"] and event["at"] and event["title"] and event["step_id"]
        assert agent.read("west", rid, after=2)["events"] == events[2:]
        assert agent.read("west", rid, after=run["seq"])["events"] == []
        with pytest.raises(Problem) as exc:
            agent.submit(req.model_copy(update={"year": 2024}))
        assert exc.value.code == 409
    with Workbench(tmp_path) as agent:
        assert agent.submit(req) == {"created": False, "run_id": rid}
        assert agent.read("west", rid) == snapshot


@pytest.fixture
def work(tmp_path):
    from pavement_knowledge.agent_s02.runtime import Workbench

    with Workbench(tmp_path) as agent:
        yield agent


def test_verified_read_source_composite_and_historical_steps_are_separate_turns(work):
    first = ask(work, intent="ask", question="这段去年的 PCI 是多少？原表在哪？刚才做过哪些操作？")
    original = first["run"]
    assert original["status"] == "completed"
    assert "94.1" in original["answer"]
    assert first["source"]["cell"] in original["answer"]
    assert first["source"]["file"] in original["answer"]
    assert {e["tool"] for e in first["events"] if e["tool"]} == {"B1", "B4", "F1"}
    follow = ask(work, intent="ask", question="原表在哪？", reference_run_id=original["run_id"])
    assert follow["source"] == first["source"]
    assert follow["run"]["artifact_id"] == original["artifact_id"]
    assert follow["run"]["task_id"] == original["task_id"]
    assert follow["run"]["turn_id"] != original["turn_id"]
    assert follow["run"]["requests"] == 0
    steps = ask(work, intent="steps", question="刚才做过哪些操作？", reference_run_id=original["run_id"])
    assert steps["run"]["turn_status"] == "displayed"
    assert "原表" in steps["run"]["answer"] and "PCI" in steps["run"]["answer"]
    assert work.read("west", original["run_id"]) == first


def test_existing_fact_assessment_only_and_absent_result_never_trigger_calculation(work):
    first = ask(work, intent="fact", unit_id="all")
    run = first["run"]
    for item in (
        ask(work, intent="open", artifact_id=run["artifact_id"], reference_run_id=run["run_id"]),
        ask(work, intent="ask", question="看刚才的结果", unit_id="all", reference_run_id=run["run_id"]),
    ):
        assert item["artifact"] == first["artifact"]
        assert item["run"]["turn_status"] == "displayed"
        assert item["run"]["task_status"] == run["task_status"]
        assert item["run"]["requests"] == 0
        assert {e["tool"] for e in item["events"] if e["tool"]} == {"F1"}
    assessment = ask(work, intent="assessment")
    assert assessment["artifact"]["kind"] == "assessment"
    assert assessment["artifact"]["verified"]
    only = ask(work, intent="forecast", reference_run_id=assessment["run"]["run_id"])
    assert "评估" in only["run"]["answer"] and "未生成" in only["run"]["answer"]
    assert only["run"]["turn_status"] == "not_found" and only["artifact"] is None
    assert only["run"]["task_status"] != "verified"
    absent = ask(work, project_id="east", intent="forecast")
    assert absent["run"]["turn_status"] == "not_found" and absent["artifact"] is None
    assert "评估" not in absent["run"]["answer"]
    assert "未生成" in absent["run"]["answer"]
    assert all(r["requests"] == 0 for r in work.history("west") + work.history("east"))


def test_same_unit_never_authorizes_another_project_version_or_source(work):
    from pavement_knowledge.agent_s02.runtime import Problem

    w, e = ask(work), ask(work, project_id="east")
    assert "94.1" in w["run"]["answer"] and "81.2" in e["run"]["answer"]
    assert w["run"]["session_id"] != e["run"]["session_id"]
    aid, rid = w["artifact"]["id"], w["run"]["run_id"]
    source_id = w["artifact"]["payload"]["rows"][0]["source_id"]
    for operation in (
        lambda: work.read("east", rid),
        lambda: work.artifact("east", aid),
        lambda: work.source("east", aid, source_id),
        lambda: work.control("east", rid, "cancel"),
        lambda: work.submit(request(project_id="east", intent="open", artifact_id=aid)),
        lambda: work.submit(request(project_id="east", reference_run_id=rid)),
        lambda: work.submit(request(intent="open", reference_run_id=rid, artifact_id=e["artifact"]["id"])),
        lambda: work.submit(request(version="V0")),
        lambda: work.submit(request(unit_id="unknown")),
        lambda: work.submit(request(year=2022)),
    ):
        with pytest.raises(Problem):
            operation()
    outside = ask(work, unit_id="down-12")["artifact"]["payload"]["rows"][0]["source_id"]
    with pytest.raises(Problem):
        work.source("west", aid, outside)
    assert work.source("west", aid, source_id)["raw_value"] == "94.1"


def test_missing_and_zero_are_distinct_and_do_not_break_filtered_views(work):
    missing = ask(work, unit_id="up-14")
    payload = missing["artifact"]["payload"]
    assert payload["rows"][0]["state"] == "missing" and payload["rows"][0]["value"] is None
    assert payload["valid"] == 0 and payload["total"] == 1 and payload["mean"] is None
    assert payload["rows"][0]["reason"] in missing["run"]["answer"]
    assert "0.0 分" not in missing["run"]["answer"]
    assert missing["run"]["task_status"] != "verified"
    zero = ask(work, unit_id="down-17")
    assert zero["artifact"]["payload"]["rows"][0]["value"] == 0
    whole = ask(work, unit_id="all")["artifact"]
    assert whole["payload"]["total"] == 12
    assert whole["payload"]["valid"] < 12
    page = work.artifact("west", whole["id"], direction="下行", sort="asc", size=2, page=1)
    assert page["matched"] == 6
    rows = page["artifact"]["payload"]["rows"]
    assert len(rows) == 2 and rows[0]["value"] == 0
    assert all(r["direction"] == "下行" for r in rows)
    assert work.artifact("west", whole["id"])["artifact"] == whole


def blocked_query(work, monkeypatch):
    start, release = Event(), Event()
    original = work.facts.query
    calls = []

    def query(*args, **kw):
        value = original(*args, **kw)
        calls.append(value["unit_id"])
        if len(calls) == 1:
            start.set()
            if not release.wait(6):
                raise RuntimeError("test did not unblock")
        return value

    monkeypatch.setattr(work.facts, "query", query)
    rid = work.submit(request())["run_id"]
    assert start.wait(4)
    return rid, release, calls


def test_pause_ack_checkpoint_and_resume_do_not_repeat_query(work, monkeypatch):
    rid, release, calls = blocked_query(work, monkeypatch)
    try:
        assert work.control("west", rid, "pause") == "pause_requested"
        assert work.read("west", rid)["artifact"] is None
    finally:
        release.set()
    paused = wait_for(work, rid, states={"paused"})
    assert paused["artifact"] is None and not paused["run"]["answer"]
    work.control("west", rid, "resume")
    final = wait_for(work, rid)
    assert "94.1" in final["run"]["answer"] and calls == ["up-12"]
    assert final["events"][: len(paused["events"])] == paused["events"]


def test_cancel_waits_for_worker_no_artifact_or_success(work, monkeypatch):
    rid, release, _ = blocked_query(work, monkeypatch)
    try:
        assert work.control("west", rid, "cancel") == "cancel_requested"
        early = work.read("west", rid)
        assert early["run"]["status"] == "cancel_requested"
        assert early["artifact"] is None
    finally:
        release.set()
    end = wait_for(work, rid)
    assert end["run"]["status"] == "cancelled" and end["artifact"] is None
    assert work.control("west", rid, "cancel") == "cancelled"
    assert not any(e["state"] == "done" and e["tool"] == "B1" for e in end["events"])


def test_late_fact_cannot_publish_over_a_newer_scope(work, monkeypatch):
    rid, release, _ = blocked_query(work, monkeypatch)
    try:
        newer = ask(work, unit_id="down-17", reference_run_id=rid)
        assert newer["run"]["task_id"] == work.read("west", rid)["run"]["task_id"]
        assert newer["run"]["revision"] == 2 and newer["run"]["status"] == "completed"
    finally:
        release.set()
    old = wait_for(work, rid)
    assert old["run"]["status"] == "superseded" and old["artifact"] is None
    assert work.read("west", newer["run"]["run_id"]) == newer


def test_rejected_delivery_is_not_exposed_or_published(work, monkeypatch):
    original = work.facts.query

    def bad(*args, **kw):
        payload = original(*args, **kw)
        payload["rows"][0]["value"] = 66.6
        return payload

    monkeypatch.setattr(work.facts, "query", bad)
    failed = ask(work)
    assert failed["run"]["status"] == "failed" and failed["artifact"] is None
    assert "66.6" not in str(failed) and "核验" in failed["run"]["answer"]
    assert not failed["run"]["artifact_id"]
    assert ask(work, intent="open")["run"]["turn_status"] == "not_found"


@pytest.mark.parametrize("paused", [False, True])
def test_questions_about_steps_do_not_replace_pending_query(work, monkeypatch, paused):
    rid, release, calls = blocked_query(work, monkeypatch)
    try:
        if paused:
            work.control("west", rid, "pause")
            release.set()
            wait_for(work, rid, states={"paused"})
        prior = ask(work, intent="ask", question="刚才做过哪些操作？", reference_run_id=rid)
        assert prior["run"]["tools"] == ["F1"]
        assert prior["artifact"] is None and prior["run"]["revision"] == 1
        follow = ask(work, intent="ask", question="算一下今后的 PCI", reference_run_id=rid)
        assert follow["run"]["turn_status"] == "clarify"
        if paused:
            work.control("west", rid, "resume")
    finally:
        release.set()
    assert wait_for(work, rid)["run"]["status"] == "completed"
    assert calls == ["up-12"]
    reread = ask(work, intent="ask", reference_run_id=prior["run"]["run_id"], question="原表在哪？")
    assert reread["source"]["cell"] == "J2" and reread["run"]["tools"] == ["B4"]


def test_independent_tasks_may_complete_without_overwriting_the_latest(work, monkeypatch):
    rid, release, _ = blocked_query(work, monkeypatch)
    try:
        other = ask(work, unit_id="down-17")
    finally:
        release.set()
    original = wait_for(work, rid)
    assert original["run"]["status"] == "completed" and original["artifact"]
    assert original["run"]["task_id"] != other["run"]["task_id"]
    assert work.history("west")[0] == other["run"]
    assert work.read("west", other["run"]["run_id"]) == other


def test_only_steps_are_transparent_for_fact_references(work):
    first = ask(work)
    previous = first
    for _ in range(2):
        previous = ask(
            work, intent="ask", question="看刚才的操作", reference_run_id=previous["run"]["run_id"]
        )
        assert previous["artifact"] is None and "94.1" not in previous["run"]["answer"]
    for question in ("原表在哪？", "把刚才的结果给我看"):
        item = ask(work, intent="ask", question=question, reference_run_id=previous["run"]["run_id"])
        assert item["artifact"] == first["artifact"] and "B1" not in item["run"]["tools"]
    missing = ask(work, intent="forecast", reference_run_id=first["run"]["run_id"])
    steps = ask(work, intent="steps", reference_run_id=missing["run"]["run_id"])
    assert not ask(work, intent="ask", question="上次结果", reference_run_id=steps["run"]["run_id"])[
        "artifact"
    ]
    wrong = ask(
        work, intent="ask", question="原表在哪？", year=2024, reference_run_id=previous["run"]["run_id"]
    )
    assert not wrong["artifact"] and wrong["run"]["turn_status"] == "not_found"


@pytest.mark.parametrize(
    ("question", "unit", "year"),
    [
        ("那 2024 年呢？", "up-12", 2024),
        ("下行 K12–K13 的 PCI 呢？", "down-12", 2025),
    ],
)
def test_revision_and_every_event_use_the_final_scope(work, question, unit, year):
    first = ask(work)["run"]
    change = ask(work, intent="ask", question=question, reference_run_id=first["run_id"])
    run = change["run"]
    assert run["status"] == "completed" and (run["unit_id"], run["year"]) == (unit, year)
    assert run["revision"] == 2 and run["task_id"] == first["task_id"]
    assert all(e["revision"] == 2 for e in change["events"])


def test_trace_one_row_keeps_focus_through_steps_and_scoped_followups(work):
    first = ask(work, unit_id="all", year=2024)
    row = first["artifact"]["payload"]["rows"][1]
    trace = ask(
        work,
        intent="trace",
        reference_run_id=first["run"]["run_id"],
        year=2024,
        unit_id="all",
        source_id=row["source_id"],
        artifact_id=first["artifact"]["id"],
    )
    assert trace["source"]["cell"] == "J15"
    assert trace["run"]["focus_unit_id"] == "up-13"
    steps = ask(work, intent="steps", reference_run_id=trace["run"]["run_id"], unit_id="all", year=2024)

    def follow(text):
        return ask(
            work,
            intent="ask",
            question=text,
            reference_run_id=steps["run"]["run_id"],
            unit_id="all",
            year=2024,
        )

    assert follow("原表在哪？")["source"] == trace["source"]
    focused = follow("这个原行的 PCI 是多少？")
    assert focused["run"]["unit_id"] == "up-13" and "94.2" in focused["run"]["answer"]
    assert "平均" not in focused["run"]["answer"]
    assert follow("所有路段的 PCI 是多少？")["artifact"]["payload"]["total"] == 12


def test_assessment_cannot_turn_into_a_fact_or_appear_under_another_year(work):
    assessment = ask(work, intent="assessment")
    aid = assessment["artifact"]["id"]
    assert ask(work, intent="open", artifact_id=aid)["artifact"] == assessment["artifact"]
    for kw in [
        dict(intent="open", year=2024, artifact_id=aid),
        dict(
            intent="ask", year=2024, question="给我看刚才的结果", reference_run_id=assessment["run"]["run_id"]
        ),
        dict(intent="ask", question="上次的 PCI 结果", reference_run_id=assessment["run"]["run_id"]),
    ]:
        snap = ask(work, **kw)
        assert snap["artifact"] is None and snap["run"]["turn_status"] == "not_found"


def test_multiple_sources_do_not_report_successful_localization(work):
    result = ask(
        work, intent="ask", question="这段去年的 PCI 是多少？原表在哪？刚才做过哪些操作？", unit_id="all"
    )
    assert result["source"] is None and "多条" in result["run"]["answer"]
    assert "定位检测原表" not in result["run"]["answer"]
    assert all(e["state"] != "done" for e in result["events"] if e["tool"] == "B4")
    assert "核" in result["run"]["answer"] and "10/12" in result["run"]["answer"]


def test_saved_work_and_index_must_match_before_publication(work, monkeypatch):
    import json

    entered, release = Event(), Event()
    original = work.facts.verify

    def hold(*args):
        original(*args)
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(work.facts, "verify", hold)
    rid = work.submit(request())["run_id"]
    try:
        assert entered.wait(4)
        work.control("west", rid, "pause")
    finally:
        release.set()
    wait_for(work, rid, states={"paused"})
    with work.db.tx() as db:
        job = work.db.load(db, "west", rid)
        job["work"]["artifact"]["payload"]["rows"][0]["value"] = 13.5
        db.execute("UPDATE runs SET doc=? WHERE id=?", (json.dumps(job), rid))
    work.control("west", rid, "resume")
    result = wait_for(work, rid)
    assert result["run"]["status"] == "failed" and not result["artifact"]
    assert "13.5" not in str(result)
    previous = ask(work, year=2024)["artifact"]
    with work.db.tx() as db:
        db.execute("UPDATE artifacts SET year=2025 WHERE id=?", (previous["id"],))
    reopened = ask(work, intent="open")
    assert reopened["run"]["status"] == "failed" and not reopened["artifact"]


def test_independent_anchor_check_rejects_a_valid_looking_wrong_cell(work, monkeypatch):
    trace = work.facts.trace

    def changed(*args):
        return trace(*args) | dict(cell="J18", row=18, raw_value="55.4")

    monkeypatch.setattr(work.facts, "trace", changed)
    snapshot = ask(work, intent="ask", question="这段的 PCI 是多少，原表在哪？")
    assert snapshot["run"]["status"] == "failed"
    assert snapshot["artifact"] is None and snapshot["source"] is None
    assert "55.4" not in str(snapshot)


def test_cancelling_inflight_qwen_preserves_cost_and_closes_all_steps(tmp_path):
    from pavement_knowledge.agent_s02.runtime import Workbench

    entered, release = Event(), Event()

    class FakeModel:
        def choose(self, text, context, allowed, required, trace):
            trace["model_calls"] = 1
            entered.set()
            assert release.wait(5)
            return required

    with Workbench(tmp_path, model=FakeModel()) as agent:
        rid = agent.submit(request(intent="ask"))["run_id"]
        try:
            assert entered.wait(4)
            agent.control("west", rid, "pause")
            assert agent.control("west", rid, "cancel") == "cancel_requested"
        finally:
            release.set()
        item = wait_for(agent, rid)
        assert item["run"]["status"] == "cancelled" and item["run"]["requests"] == 1
        assert not item["artifact"] and not item["run"]["tools"]
        last = {e["step_id"]: e["state"] for e in item["events"]}
        assert "running" not in last.values()


def test_paused_checkpoint_survives_restart_and_double_resume(tmp_path, monkeypatch):
    from pavement_knowledge.agent_s02.runtime import Workbench

    with Workbench(tmp_path) as agent:
        rid, release, calls = blocked_query(agent, monkeypatch)
        try:
            agent.control("west", rid, "pause")
        finally:
            release.set()
        paused = wait_for(agent, rid, states={"paused"})
    with Workbench(tmp_path) as agent:
        assert agent.read("west", rid) == paused
        monkeypatch.setattr(agent.facts, "query", lambda *_: pytest.fail("second B1"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: agent.control("west", rid, "resume"), range(2)))
        final = wait_for(agent, rid)
        assert "94.1" in final["run"]["answer"] and calls == ["up-12"]
        assert sum(e["step_id"] == "check" and e["state"] == "done" for e in final["events"]) == 1


@pytest.mark.parametrize("change", ["rights", "version"])
def test_losing_access_during_query_closes_without_exposing_a_result(work, monkeypatch, change):
    from pavement_knowledge.agent_s02.runtime import Problem

    rid, release, _ = blocked_query(work, monkeypatch)
    try:
        if change == "rights":
            work.grants["west"] = ("F1",)
        else:
            work.catalog["west"]["version"] = "V2"
        with pytest.raises(Problem):
            work.read("west", rid)
    finally:
        release.set()
    work.pool.shutdown(wait=True)
    with work.db.tx(write=False) as db:
        assert not db.execute("SELECT id FROM artifacts WHERE kind='fact'").fetchone()
        assert work.db.load(db, "west", rid)["run"]["status"] == "failed"
    assert not work.history("west")


@pytest.mark.parametrize("pid", ["west", "east"])
def test_followup_on_missing_prediction_keeps_the_requested_product(work, pid):
    old = ask(work, project_id=pid)["run"]
    last = ask(work, project_id=pid, intent="forecast", reference_run_id=old["run_id"])
    for text in ("给我看刚才的结果", "给我看看，所有路段", "所有路段"):
        nxt = ask(work, project_id=pid, intent="ask", reference_run_id=last["run"]["run_id"], question=text)
        assert nxt["run"]["turn_status"] == "not_found" and not nxt["artifact"]
        assert nxt["run"]["tools"] == ["F1"] and nxt["run"]["requests"] == 0
        assert "未生成五年预测表" in nxt["run"]["answer"] and "PCI" not in nxt["run"]["answer"]
        assert ("评估" in nxt["run"]["answer"]) == (pid == "west")
        last = nxt
    steps = ask(work, project_id=pid, intent="steps", reference_run_id=last["run"]["run_id"])
    assert "未找到" in steps["run"]["answer"] and "成果" in steps["run"]["answer"]


def test_reopen_last_accepted_query_even_when_an_older_task_finishes_late(work, monkeypatch):
    old, release, _ = blocked_query(work, monkeypatch)
    try:
        new = ask(work)
    finally:
        release.set()
    assert wait_for(work, old)["run"]["status"] == "completed"
    shown = ask(work, intent="open")
    assert shown["artifact"]["id"] == new["artifact"]["id"]


def test_corrupt_archived_result_is_not_read_or_leaked_through_history(work):
    from pavement_knowledge.agent_s02.runtime import Problem

    first = ask(work)
    aid, rid = first["artifact"]["id"], first["run"]["run_id"]
    with work.db.tx() as db:
        db.execute("UPDATE artifacts SET body='{}' WHERE id=?", (aid,))
    with pytest.raises(Problem):
        work.read("west", rid)
    with pytest.raises(Problem):
        work.artifact("west", aid)
    assert "94.1" not in str(work.history("west"))


def test_opening_prior_pci_for_one_selected_row_never_returns_an_average(work):
    first = ask(work, unit_id="all")
    source_id = first["artifact"]["payload"]["rows"][1]["source_id"]
    trace = ask(
        work,
        intent="trace",
        unit_id="all",
        source_id=source_id,
        artifact_id=first["artifact"]["id"],
        reference_run_id=first["run"]["run_id"],
    )
    again = ask(
        work,
        intent="ask",
        question="刚才这条 PCI 是多少？",
        unit_id="all",
        reference_run_id=trace["run"]["run_id"],
    )
    assert again["run"]["tools"] == ["F1"] and again["run"]["requests"] == 0
    assert "92.8" in again["run"]["answer"] and "平均" not in again["run"]["answer"]
    assert again["artifact"] == first["artifact"]


def test_model_queue_cannot_block_an_existing_result_or_bill_a_cancelled_waiter(tmp_path):
    from pavement_knowledge.agent_s02.runtime import Workbench

    release, entered = Event(), Event()
    calls = []

    class SlowModel:
        def choose(self, text, context, allowed, required, trace):
            calls.append(context["turn_idx"])
            trace["model_calls"] = 1
            entered.set()
            assert release.wait(6)
            return required

    with Workbench(tmp_path, model=SlowModel()) as agent:
        first = ask(agent)
        pending = [agent.submit(request(intent="ask"))["run_id"] for _ in range(3)]
        try:
            assert entered.wait(3)
            direct = agent.submit(request(intent="open", artifact_id=first["artifact"]["id"]))["run_id"]
            deadline = monotonic() + 2
            while monotonic() < deadline and agent.read("west", direct)["run"]["status"] != "completed":
                sleep(0.01)
            shown = agent.read("west", direct)
            assert shown["artifact"] == first["artifact"] and shown["run"]["requests"] == 0
            for rid in pending[1:]:
                agent.control("west", rid, "cancel")
                assert agent.read("west", rid)["run"]["status"] == "cancelled"
        finally:
            release.set()
        assert wait_for(agent, pending[0])["run"]["requests"] == 1
        assert len(calls) == 1


def test_revocation_after_paid_selection_still_records_charge_and_no_data(tmp_path):
    from pavement_knowledge.agent_s02.runtime import Workbench

    grants = {"west": ("B1", "B4", "F1")}

    class RevokedModel:
        def choose(self, text, context, allowed, required, trace):
            trace["model_calls"] = 1
            grants["west"] = ("F1",)
            return required

    with Workbench(tmp_path, model=RevokedModel(), grants=grants) as agent:
        rid = agent.submit(request(intent="ask"))["run_id"]
    with agent.db.tx(write=False) as db:
        run = agent.db.load(db, "west", rid)["run"]
        assert run["status"] == "failed" and run["requests"] == 1
        assert run["tool_count"] == 0 and not run["artifact_id"]


@pytest.mark.parametrize("inflight", [False, True])
def test_unexpected_exit_never_reissues_a_possible_model_request(tmp_path, monkeypatch, inflight):
    from pavement_knowledge.agent_s02.runtime import Workbench

    class NoNetwork:
        def choose(self, *args):
            pytest.fail("recovery may not dispatch a model call")

    with Workbench(tmp_path, model=NoNetwork()) as agent:
        monkeypatch.setattr(agent, "_schedule", lambda job: None)
        req = request(intent="ask")
        rid = agent.submit(req)["run_id"]
        if inflight:
            with agent.db.tx() as db:
                job = agent.db.load(db, "west", rid)
                job["run"]["status"] = "running"
                job["inflight"] = "plan"
                agent.db.event(db, job, "plan", "识别本轮委托", "处理中", state="running")
    with Workbench(tmp_path) as agent:
        state = agent.read("west", rid)
        assert not state["artifact"] and agent.submit(req) == dict(created=False, run_id=rid)
        if inflight:
            assert state["run"]["status"] == "failed"
            assert state["run"]["requests"] is None and "账本" in state["run"]["answer"]
        else:
            assert state["run"]["status"] == "paused"
            agent.control("west", rid, "resume")
            assert wait_for(agent, rid)["run"]["requests"] == 0
