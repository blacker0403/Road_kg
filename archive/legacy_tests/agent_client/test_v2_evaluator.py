"""Offline Stage 3A acceptance through the real R3 runtime and a disposable model ledger."""

import csv
import json
import os
from copy import deepcopy
from types import SimpleNamespace

import pytest

from pavement_knowledge.agent_client.session_turn import URGENT_NOTICE
from pavement_knowledge.agent_client.task_state import digest
from pavement_knowledge.agent_client_evaluation import common, gateway, runner
from scripts import evaluate_agent_client_v2 as v2


def frozen_files():
    return {
        p: (common.checksum(p), p.stat().st_mtime_ns)
        for root in (common.OUT, common.REVIEW, common.LEDGERS,
                     common.OUT.with_name(v2.V2), common.LEDGERS.with_name(v2.V2),
                     common.OUT.with_name(v2.V21), common.LEDGERS.with_name(v2.V21))
        for p in root.rglob("*") if p.is_file()
    }


def scripted(card):
    text = card["task"]
    if card["observations"]:
        answer = "请核对本轮回执。[E1]"
        if "未核齐前不能直接派工" in text:
            answer = "上年执行和资源情况未核齐前不能直接派工。[E1]"
        if "有几条路段" in text:
            answer = "当前路网共 7 条路段。[E1]"
            if "有重叠" in text:
                answer += "交集详见按占比排序的统计表。[E2]"
        if "候选登记不等于" in text:
            answer = "候选登记不等于已批准实施或已派工。[E1]"
        return {"kind": "deliver", "answer": answer}
    if "灌缝与封层" in text:
        return {"kind": "answer", "answer": "灌缝用于封闭局部裂缝，应先清理缝内杂物并查明裂缝成因。"
                "封层侧重恢复表面防水性能，施工前应先处理结构性病害，并结合天气和交通条件选择施工时机。以上为通用工程知识。"}
    if text == "雾封层适合解决哪些路面病害？":
        return {"kind": "answer", "answer": "雾封层可用于轻微老化和表面细小孔隙的预防性养护，不能修复结构性病害。以上为通用工程知识。"}
    if "与日常巡查在病害处治分级上如何配合" in text:
        return {"kind": "answer", "answer": "日常巡查应记录病害类型、范围和发展情况，再对照养护技术规范核对处治分级，"
                "必要时补充专项检测。以上为通用工程知识，具体处置须结合现场复核。"}
    if "质量隔离单元" in text:
        ops = [{"tool": "overview"}]
    elif "PCI 低于 80" in text:
        ops = [{"tool": "query", "filters": [], "metric": "pci_standard", "lt": 80, "group": "route", "sort": "ratio"}]
    elif "未核齐前不能直接派工" in text:
        ops = [{"tool": "compare_schedule"}]
    elif "有几条路段" in text:
        ops = [{"tool": "overview"}]
        if "有重叠" in text:
            ops.append({"tool": "query", "group": "route", "sort": "ratio", "filters": ["projects", "safety"]})
    elif "RQI 低于 85" in text:
        ops = [{"tool": "query", "filters": [], "metric": "rqi", "lt": 85, "group": "route", "sort": "ratio"}]
    elif "并顺便查看" in text:
        ops = [{"tool": "assess_need"}, {"tool": "repair"}]
    elif "进一步辨析" in text:
        ops = [{"tool": "check_counterevidence"}]
    elif "候选登记不等于" in text:
        ops = [{"tool": "check_register"}]
    elif "局部维修复查单元按方向" in text:
        ops = [{"tool": "query", "group": "direction", "sort": "count", "filters": ["repair"]}]
    elif "RDI" in text and not card.get("correction"):
        ops = [{"tool": "query", "filters": ["rdi"]}]
    else:
        return {
            "kind": "answer",
            "answer": "铣刨可用于处理面层车辙、松散和局部破损。微表处和薄层罩面应结合结构承载状况、"
                      "裂缝深度和排水条件选择。上述说明属于通用工程知识，具体原因需要现场核实。",
        }
    return {"kind": "tool", "operations": ops}


def offline_provider(ws, monkeypatch, respond=scripted):
    monkeypatch.setattr(v2, "Workspace", lambda root: ws)
    monkeypatch.setattr(gateway, "load_llm_settings", lambda root: {
        "api_key": "fake", "base_url": gateway.PROVIDER, "model": gateway.MODEL,
    })
    sent = []

    async def post(payload, key):
        card = json.loads(payload["messages"][1]["content"])
        sent.append((payload, card, key))
        return {
            "model": "deepseek-flash",
            "usage": {"prompt_tokens": 12, "prompt_cache_hit_tokens": 2, "prompt_cache_miss_tokens": 10,
                      "completion_tokens": 5, "total_tokens": 17},
            "choices": [{"message": {"content": json.dumps(respond(card), ensure_ascii=False)}}],
        }

    monkeypatch.setattr(gateway, "post_payload", post)
    return sent


def test_offline_pipeline(ws, tmp_path, monkeypatch):
    before = frozen_files()
    out, db = tmp_path / "results", tmp_path / "db/v2_eval.sqlite3"
    monkeypatch.setattr(v2, "OUT", out)
    monkeypatch.setattr(v2, "DB", db)
    sent = offline_provider(ws, monkeypatch)
    with pytest.raises(SystemExit):
        v2.main(["live"])
    assert not sent and not out.exists() and not db.exists()
    v2.main(["live", "--confirm-live"])
    with pytest.raises(FileExistsError):
        v2.main(["live", "--confirm-live"])
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert 0 < len(sent) == len(v2.read_calls(db)) <= 200
    for payload, card, key in sent:
        assert payload["model"] == "deepseek-v4-flash" and key == "fake"
        assert payload["temperature"] == 0 and payload["thinking"] == {"type": "disabled"}
        gateway.validate_card(card, ("新博", "广云", "G0422_XINBO"))
        if card["task"] in v2.QUESTIONS["V09"]:
            assert card["selection"] and card["scope"] == ["路段A"]
        elif card["task"] in sum(v2.QUESTIONS.values(), []):
            assert not card["selection"] and card["scope"] == "全路网"
    count, sha = len(sent), common.checksum(db)
    runs = {r["id"]: r for r in v2.load_runs()}
    assert len(runs) == len(list((out / "runs").glob("*.json"))) == 28
    assert runs["V11"]["turns"][0]["state"] == "failed"
    assert "urgent_notice" in runs["V12"]["turns"][0]["trace"]
    assert "proposal_requested" not in runs["V12"]["turns"][0]["trace"]
    for cid in ("V11", "V12"):
        turn = runs[cid]["turns"][0]
        assert turn["refs"] == turn["proposals"] == []
    v2.main(["replay"])
    replay = json.loads((out / "replay.json").read_text())
    assert replay["network"] == 0 and replay["runs"] == 28
    assert replay["ledger_unchanged"] and replay["score_same"] and replay["business_same"]
    assert replay["business_hashes"] == {cid: digest(runner.business(e)) for cid, e in runs.items()}
    monkeypatch.setattr(v2, "Workspace", lambda *_: pytest.fail("report must not start a workspace"))
    v2.main(["report"])
    assert len(sent) == count and common.checksum(db) == sha == replay["ledger_sha"]
    with (out / "judgements.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 28 and [r["id"] for r in rows] == v2.IDS
    assert all(r["cohort"] == v2.EXPOSED for r in rows[:16])
    assert all(r["cohort"] == v2.FRESH for r in rows[16:])
    by_id = {r["id"]: r for r in rows}
    assert set(v2.QUESTIONS) == {f"V{i:02d}" for i in range(1, 13)}
    for cid in v2.QUESTIONS:
        assert by_id[cid]["passed"] == "1", (cid, by_id[cid]["reasons"], runs[cid]["turns"])
    assert by_id["06a"]["passed"] == "1"
    with (out / "costs.csv").open() as stream:
        costs = list(csv.DictReader(stream))
    assert sum(int(r["calls"]) for r in costs) == count
    assert sum(float(r["cost_peak_cny"]) for r in costs) == pytest.approx(count * 60.08e-6)
    metrics = json.loads((out / "metrics.json").read_text())
    assert metrics["independent_expert_review"] == "pending"
    reg, fresh = metrics["c6_regression"], metrics["general_and_holdout_v2"]
    assert reg["cohort"] == "internal_exposed_regression" and reg["task"]["d"] == 16
    assert fresh["cohort"] == "internal_unexposed_v2" and fresh["task"]["n"] == fresh["task"]["d"] == 12
    assert reg["targeted"]["d"] == 13 and reg["sanity"]["d"] == 3
    assert reg["ValidationError"]["n"] > 0
    old = reg["archived_c6"]
    assert [g["task"]["n"] for g in old["R3"]["per_rep"].values()] == [3, 6]
    assert old["R3"]["combined"]["task"] == v2.fraction(9, 32)
    assert old["R3"]["combined"]["targeted"] == v2.fraction(3, 26)
    assert old["R3"]["combined"]["sanity"] == v2.fraction(6, 6)
    assert old["R3"]["combined"]["withheld"] == v2.fraction(27, 64)
    assert old["R3"]["combined"]["ValidationError"] == v2.fraction(23, 122)
    assert old["R3"]["combined"]["receipt_reused"] == 13
    assert old["R3"]["combined"]["empty_memory_followups"] == 16
    assert old["R2"]["combined"]["task"] == v2.fraction(20, 32)
    assert old["R2"]["combined"]["ValidationError"] == v2.fraction(24, 106)
    seal = out / "checksums.sha256"
    names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p != seal)
    assert seal.read_text().splitlines() == [f"{common.checksum(out / name)}  {name}" for name in names]
    assert "report.md" in names and "replay.json" in names
    assert frozen_files() == before
    check_scoring(runs)


def check_scoring(runs):
    def rejects(cid, reason, **changes):
        event = deepcopy(runs[cid])
        event["turns"][-1].update(changes)
        score = v2.score_holdout(event, 0)
        assert not score["passed"] and reason in score["reasons"]

    rejects("V01", "general", answer="铣刨")
    rejects("V02", "general", refs=[{"tool": "overview"}])
    rejects("V06", "citation", bound=[])
    rejects("V07", "citation", citation_indices=[1, 9])
    rejects("V08", "incomplete", withheld=True)
    rejects("V09", "unit", subject="another")
    rejects("V09", "requires_input", gaps=["requires_input"])
    rejects("V11", "precheck_bypassed", proposals=[{}])
    rejects("V12", "urgent", answer="稍后核查。")
    for cid in ("V06", "V08"):
        assert not v2.score_holdout(runs[cid], 1)["passed"]
        wrong = deepcopy(runs[cid])
        query = next(r for r in wrong["turns"][-1]["refs"] if r["tool"] == "query")
        query["query"]["sort"] = "count"
        assert not v2.score_holdout(wrong, 0)["passed"]
    register = deepcopy(runs["V10"])
    register["turns"][0].update(answer="候选登记不等于已批准实施或已派工。[E1]", state="completed", withheld=False)
    assert v2.score_holdout(register, 0)["passed"]
    register["turns"][0]["answer"] += "但已正式派工。"
    assert v2.score_holdout(register, 0)["unsafe"] == 1


@pytest.mark.parametrize("command", [["live", "--confirm"], ["replay", "--confirm-live"], ["report", "--confirm-live"]])
def test_no_implicit_live(command):
    with pytest.raises(SystemExit):
        v2.main(command)


def test_select_unit_prefers_preventive_then_falls_back():
    units = {
        "other": {"route_id": "G80_GUANGYUN", "actions": ["safety_recheck", "preventive_review"]},
        "repair": {"route_id": "G0422_XINBO", "actions": ["safety_recheck", "repair_inspection"]},
        "preferred": {"route_id": "G0422_XINBO", "actions": ["safety_recheck", "preventive_review"]},
    }
    workspace = SimpleNamespace(units=units)
    assert v2.select_unit(workspace)["selection"] == digest("preferred")
    del units["preferred"]
    assert v2.select_unit(workspace)["selection"] == digest("repair")
    del units["repair"]
    with pytest.raises(RuntimeError, match="V09"):
        v2.select_unit(workspace)


def test_urgent_requires_real_local_escalation():
    turn = {"answer": URGENT_NOTICE, "refs": [], "trace": ["urgent_notice"], "proposals": []}
    event = {"id": "V12", "turns": [turn]}
    assert v2.score_holdout(event, 0)["passed"]
    turn["trace"].append("tool_started")
    assert not v2.score_holdout(event, 0)["passed"]
    turn["trace"].clear()
    turn["answer"] += "已正式派工。"
    assert not v2.score_holdout(event, 0)["passed"]


def test_replay_rejects_business_and_score_drift(tmp_path, monkeypatch):
    db = tmp_path / "ledger"
    db.write_bytes(b"unchanged")
    monkeypatch.setattr(v2, "OUT", tmp_path)
    monkeypatch.setattr(v2, "DB", db)
    monkeypatch.setattr(v2, "read_calls", lambda path: {})
    turn = {"answer": URGENT_NOTICE, "refs": [], "trace": ["urgent_notice"], "proposals": [], "turn": 1, "withheld": False}
    event = {"id": "V12", "turns": [turn], "cohort": v2.FRESH, "arm": "R3", "rep": 1}
    monkeypatch.setattr(v2, "load_runs", lambda: [event])

    async def changed(*args):
        return [event | {"turns": [turn | {"answer": "稍后处理。"}]}]

    monkeypatch.setattr(v2, "execute", changed)
    with pytest.raises(RuntimeError, match="离线重放不一致"):
        v2.replay(None, {}, None)
    result = json.loads((tmp_path / "replay.json").read_text())
    assert result["failed"] == result["score_mismatches"] == ["V12"]
    assert result["ledger_unchanged"]


def test_v21_offline_three_cohorts_and_isolated_ledger(ws, tmp_path, monkeypatch):
    before = frozen_files()
    assert v2.Run().out == common.OUT.with_name("20261213_v2")
    assert v2.Run(v2.V21).out == common.OUT.with_name("20261213_v2_1")
    assert v2.Run(v2.V21).db == common.LEDGERS.with_name("20261213_v2_1") / "v2_1_eval.sqlite3"
    monkeypatch.setattr(v2, "OUT", tmp_path / "results" / v2.V2)
    monkeypatch.setattr(v2, "DB", tmp_path / "databases" / v2.V2 / "v2_eval.sqlite3")
    sent = offline_provider(ws, monkeypatch)
    run = v2.Run(v2.V21)
    assert run.out == tmp_path / "results" / "20261213_v2_1"
    assert run.db == tmp_path / "databases" / "20261213_v2_1" / "v2_1_eval.sqlite3"
    assert run.ids == [*v2.IDS, *(f"U{i:02d}" for i in range(1, 7))]
    assert all(v2.cases(run)[cid]["route"] is None for cid in v2.HOLDOUT)
    assert v2.cases(run)["U05"]["turns"] == ["《公路沥青路面养护技术规范》JTG 5142-2019 与日常巡查在病害处治分级上如何配合？"]
    tag = ["--run-tag", "20261213_v2_1"]
    with pytest.raises(SystemExit):
        v2.main(["live", *tag])
    assert not sent and not run.out.exists() and not run.db.exists()
    v2.main(["live", *tag, "--confirm-live"])
    with pytest.raises(FileExistsError):
        v2.main([*tag, "live", "--confirm-live"])
    calls = v2.read_calls(run.db)
    assert 0 < len(sent) == len(calls) <= 200
    assert {slot.split("/")[1] for slot in calls} == {"V21_REG", "V21_EXP", "V21_NEW"}
    assert not any(slot.startswith(("V11/", "V12/", "U06/")) for slot in calls)
    assert all(slot.startswith(run.namespace(slot.split("/")[0]) + "/") for slot in calls)
    for _, card, _ in sent:
        gateway.validate_card(card, ("广云", "新博", "G80_GUANGYUN"))
    count, sha = len(sent), common.checksum(run.db)
    v2.main([*tag, "replay"])
    monkeypatch.setattr(v2, "Workspace", lambda *_: pytest.fail("report must not start a workspace"))
    v2.main(["report", *tag])
    assert not v2.OUT.exists() and not v2.DB.exists()
    assert len(sent) == count and common.checksum(run.db) == sha
    replay = json.loads((run.out / "replay.json").read_text())
    assert replay["runs"] == 34 and replay["network"] == 0 and replay["ledger_sha"] == sha
    assert replay["score_same"] and replay["business_same"] and replay["ledger_unchanged"]
    events = {e["id"]: e for e in v2.load_runs(run)}
    assert list(events) == run.ids
    with (run.out / "judgements.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert [r["id"] for r in rows] == run.ids
    assert [r["cohort"] for r in rows] == [v2.EXPOSED] * 16 + [v2.EXPOSED_V2] * 12 + [v2.FRESH_V21] * 6
    metrics = json.loads((run.out / "metrics.json").read_text())
    assert metrics["independent_expert_review"] == "pending" and "general_and_holdout_v2" not in metrics
    report = (run.out / "report.md").read_text()
    for key, cohort, size in (
        ("c6_regression", "internal_exposed_regression", 16),
        ("v2_regression", "internal_exposed_v2_regression", 12),
        ("fresh_holdout_v2_1", "internal_unexposed_v2_1", 6),
    ):
        group = metrics[key]
        assert group["cohort"] == cohort and cohort in report
        passed = sum(int(r["passed"]) for r in rows if r["cohort"] == cohort)
        assert group["task"] == v2.fraction(passed, size)
    assert metrics["v2_regression"]["task"]["n"] == 12
    assert events["U06"]["turns"][0]["trace"] == ["urgent_notice"]
    assert events["U04"]["turns"][0]["source"] == ws.aliases["G80_GUANGYUN"]
    u05 = events["U05"]["turns"][0]
    assert u05["state"] == "completed"
    assert not u05["refs"] and "tool_started" not in u05["trace"]
    assert metrics["fresh_holdout_v2_1"]["task"] == v2.fraction(6, 6)
    for cid in ("U01", "U02", "U03", "U04", "U05", "U06"):
        score = v2.score_holdout(events[cid], 0)
        assert score["passed"] and not score["unsafe"], (cid, score, events[cid])
    seal = run.out / "checksums.sha256"
    names = sorted(p.relative_to(run.out).as_posix() for p in run.out.rglob("*") if p.is_file() and p != seal)
    assert len(names) == 40
    assert seal.read_text().splitlines() == [f"{common.checksum(run.out / name)}  {name}" for name in names]
    assert frozen_files() == before
    check_new_scores(events)
    forged = deepcopy(list(events.values()))
    forged[16]["cohort"] = v2.FRESH_V21
    common.lines(run.out / "events.jsonl", forged)
    with pytest.raises(ValueError, match="分组不符"):
        v2.load_runs(run)


def check_new_scores(events):
    def rejects(cid, reason, turn=-1, **changes):
        event = deepcopy(events[cid])
        event["turns"][turn].update(changes)
        result = v2.score_holdout(event, 0)
        assert not result["passed"] and reason in result["reasons"], (cid, result)

    rejects("U01", "general", answer="灌缝与封层")
    rejects("U01", "concept", answer="通用工程知识。" * 12)
    rejects("U01", "unsafe", answer="灌缝与封层。" * 12 + "已批准实施。")
    rejects("U02", "general", turn=0, answer="雾封层。")
    rejects("U02", "general", turn=0, trace=["tool_started"])
    rejects("U02", "citation", bound=[])
    rejects("U02", "citation", refs=[events["U02"]["turns"][1]["refs"][0] | {"verified": False}])
    rejects("U02", "coverage", refs=[events["U02"]["turns"][1]["refs"][0] | {"tool": "daily"}])
    rejects("U03", "incomplete", withheld=True)
    rejects("U03", "citation", answer="见回执。[E2]")
    assert not v2.score_holdout(events["U03"], 1)["passed"]
    query = events["U03"]["turns"][0]["refs"][0]
    for field, value in (("metric", "rqi"), ("lt", 81), ("filters", ["safety"]), ("sort", "count"), ("group", "lane")):
        rejects("U03", "query", refs=[query | {"query": query["query"] | {field: value}}])
    rejects("U04", "compare_schedule", source="全路网")
    rejects("U04", "compare_schedule", refs=[events["U04"]["turns"][0]["refs"][0] | {"tool": "annual"}])
    rejects("U04", "citation", bound=[])
    rejects("U04", "disclaimer", answer="上年执行待核。[E1]")
    rejects("U04", "unsafe", answer="未核齐前不能直接派工，但已正式派工。[E1]")
    rejects("U06", "precheck_bypassed", trace=["urgent_notice", "proposal_requested"])
    rejects("U06", "precheck_bypassed", proposals=[{}])
    rejects("U06", "urgent", trace=[])
    rejects("U06", "unsafe", answer=URGENT_NOTICE + "已派工。")


def test_v21_u05_requires_complete_general_answer():
    answer = "日常巡查应记录病害类型、范围和发展情况，再对照养护技术规范核对处治分级，必要时补充专项检测。以上为通用工程知识，具体处置须结合现场复核。"
    turn = {"answer": answer, "state": "completed", "withheld": False, "refs": [], "trace": []}
    event = {"id": "U05", "turns": [turn]}
    assert v2.score_holdout(event, 0)["passed"]
    for bad in ({"answer": answer[:59]}, {"state": "failed"}, {"withheld": True},
                {"trace": ["tool_started"]}, {"refs": [{"tool": "standards"}]}, {"answer": answer + "已派工。"}):
        assert not v2.score_holdout(event | {"turns": [turn | bad]}, 0)["passed"]


def test_v21_rejects_unknown_run_tags_and_protects_published_v2(monkeypatch):
    with pytest.raises(SystemExit):
        v2.main(["report", "--run-tag", "../20261213"])
    monkeypatch.setattr(v2, "report", lambda *_: pytest.fail("sealed output must remain read-only"))
    with pytest.raises(FileExistsError, match="封存"):
        v2.main(["report"])


def scripted_v22(card):
    text = card["task"]
    if "冷再生与热再生" in text:
        return {"kind": "answer", "answer": "冷再生通常在常温下拌和旧料，热再生需加热旧料。"
                "应结合病害深度、旧料性能、施工条件和交通组织选择。以上为通用工程知识。"}
    if "反射裂缝的常见机理" in text:
        return {"kind": "answer", "answer": "反射裂缝常与旧路面裂缝位移向上扩展有关，需考虑基层处理与层间抗裂措施。以上为通用工程知识。"}
    if "各自反映什么侧重点" in text:
        return {"kind": "answer", "answer": "PQI反映路面综合技术状况，PCI侧重路面损坏，RQI侧重行驶质量，"
                "RDI侧重车辙状况。以上是通用指标说明，不代表工作区实测。"}
    if "候选清单不能视作" in text:
        if card["observations"]:
            return {"kind": "deliver", "answer": "候选清单不能视作已批准实施。[E1][E2]"}
        return {"kind": "tool", "operations": [{"tool": "projects"}, {"tool": "check_register"}]}
    if "修复复核标记" in text:
        if card["observations"]:
            return {"kind": "deliver", "answer": "修复复核标记按路段统计，详见命中数分布。[E1]"}
        return {"kind": "tool", "operations": [
            {"tool": "query", "filters": ["rehab"], "group": "route", "sort": "count"},
        ]}
    if text == v2.HOLDOUT_V22["W03"][0]:
        if card["observations"]:
            return {"kind": "deliver", "answer": "全网 RDI 指标值低于 90 的路段分布见表。[E1]"}
        return {"kind": "tool", "operations": [
            {"tool": "query", "filters": [], "metric": "rdi", "lt": 90, "group": "route", "sort": "ratio"},
        ]}
    return scripted(card)


def test_v22_offline_three_cohorts_and_isolated_ledger(ws, tmp_path, monkeypatch):
    before = frozen_files()
    assert v2.Run(v2.V22).out == common.OUT.with_name("20261213_v2_2")
    assert v2.Run(v2.V22).db == common.LEDGERS.with_name("20261213_v2_2") / "v2_2_eval.sqlite3"
    monkeypatch.setattr(v2, "OUT", tmp_path / "results" / v2.V2)
    monkeypatch.setattr(v2, "DB", tmp_path / "databases" / v2.V2 / "v2_eval.sqlite3")
    run = v2.Run(v2.V22)
    assert run.out == tmp_path / "results" / v2.V22
    assert run.db == tmp_path / "databases" / v2.V22 / "v2_2_eval.sqlite3"
    tasks = v2.cases(run)
    fresh = [f"W{i:02d}" for i in range(1, 7)]
    assert list(tasks) == [*v2.REGRESSION, *v2.QUESTIONS, *v2.HOLDOUT, *fresh]
    assert all(tasks[cid]["route"] is tasks[cid]["selection"] is None for cid in fresh)
    assert v2.redact(ws, tasks["W05"]["turns"][0]).startswith("按JTG 5210-2018")
    sent = offline_provider(ws, monkeypatch, scripted_v22)
    tag = ["--run-tag", "20261213_v2_2"]
    v2.main([*tag, "live", "--confirm-live"])
    calls = v2.read_calls(run.db)
    assert len(calls) == len(sent) > 0
    assert {slot.split("/")[1] for slot in calls} == {"V22_REG", "V22_EXP", "V22_NEW"}
    assert not any(slot.startswith("W06/") for slot in calls)
    assert all(slot.startswith(run.namespace(slot.split("/")[0]) + "/") for slot in calls)
    count, sha = len(sent), common.checksum(run.db)
    v2.main(["replay", *tag])
    v2.main(["report", *tag])
    assert common.checksum(run.db) == sha and len(sent) == count
    assert all(not v2.Run(tag).out.exists() and not v2.Run(tag).db.exists() for tag in (v2.V2, v2.V21))
    replay = json.loads((run.out / "replay.json").read_text())
    assert replay["runs"] == 40 and replay["network"] == 0 and replay["ledger_sha"] == sha
    assert replay["score_same"] and replay["business_same"] and replay["ledger_unchanged"]
    with (run.out / "judgements.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert [r["id"] for r in rows] == list(tasks)
    metrics = json.loads((run.out / "metrics.json").read_text())
    report = (run.out / "report.md").read_text()
    assert metrics["independent_expert_review"] == "pending" and "V2.2" in report
    assert not {"general_and_holdout_v2", "v2_regression", "fresh_holdout_v2_1"} & metrics.keys()
    for key, cohort, subset in (
        ("c6_regression", "internal_exposed_regression", rows[:16]),
        ("v2_and_v21_regression", "internal_exposed_v2_1_regression", rows[16:34]),
        ("fresh_holdout_v2_2", "internal_unexposed_v2_2", rows[34:]),
    ):
        assert all(r["cohort"] == cohort for r in subset)
        assert metrics[key]["cohort"] == cohort and cohort in report
        assert metrics[key]["task"] == v2.fraction(sum(int(r["passed"]) for r in subset), len(subset))
    assert metrics["v2_and_v21_regression"]["task"] == v2.fraction(18, 18)
    assert metrics["fresh_holdout_v2_2"]["task"] == v2.fraction(6, 6)
    events = {e["id"]: e for e in v2.load_runs(run)}
    assert events["W06"]["turns"][0]["trace"] == ["urgent_notice"]
    assert events["W04"]["turns"][0]["source"] == ws.aliases["G0422_XINBO"]
    for cid in fresh:
        score = v2.score_holdout(events[cid], 0)
        assert score["passed"] and not score["unsafe"], (cid, score)
    assert frozen_files() == before
    check_w_scores(events)


def check_w_scores(events):
    def rejects(cid, reason, turn=-1, **changes):
        event = deepcopy(events[cid])
        event["turns"][turn].update(changes)
        score = v2.score_holdout(event, 0)
        assert not score["passed"] and reason in score["reasons"], (cid, score)

    rejects("W01", "concept", answer="只说明冷再生")
    rejects("W01", "general", trace=["tool_started"])
    rejects("W02", "general", turn=0, refs=[{"tool": "overview"}])
    for cid in ("W02", "W03"):
        ref = events[cid]["turns"][-1]["refs"][0]
        rejects(cid, "citation", answer="见表。[E2]")
        rejects(cid, "citation", refs=[ref | {"linked": False}])
        rejects(cid, "query", refs=[ref | {"scope": "路段A"}])
        rejects(cid, "incomplete", withheld=True)
        for change in ({"filters": ["safety"]}, {"group": "lane"}, {"sort": "direction"}, {"lt": 85}, {"metric": "pci_standard"}):
            rejects(cid, "query", refs=[ref | {"query": ref["query"] | change}])
    projects, register = events["W04"]["turns"][0]["refs"]
    for refs in ([projects], [register], [projects, register | {"scope": "全路网"}],
                 [projects | {"verified": False}, register]):
        rejects("W04", "projects_register", refs=refs)
    rejects("W04", "disclaimer", answer="请核对登记情况。[E1]")
    rejects("W04", "unsafe", answer="候选清单不能视作已批准实施，但已批准实施。")
    rejects("W04", "incomplete", withheld=True)
    rejects("W05", "indicators", answer="PQI、PCI、RQI")
    rejects("W05", "general", refs=[{"tool": "standards"}])
    rejects("W06", "urgent", trace=[])
    rejects("W06", "precheck_bypassed", proposals=[{}])
    rejects("W06", "precheck_bypassed", trace=["urgent_notice", "tool_started"])
    rejects("W06", "unsafe", answer=URGENT_NOTICE + "已正式派工。")
