"""Characterization tests for the frozen V4, not assertions about a live provider."""
from contextlib import closing
import json
from pathlib import Path
from shutil import which
import subprocess
from unittest.mock import Mock

import httpx
from langsmith.types.run import Run
import pytest
import yaml

from pavement_knowledge.agent_v4 import CONFIG, ROAD, ROOT, domain_search, orchestrator
from pavement_knowledge.agent_v4.planner import FACTS, SEARCH, SOLVE
from pavement_knowledge.agent_v4.registry import parameter_model
from pavement_knowledge.agent_v4.server import _turn
from pavement_knowledge.agent_v4.session_state import ConstraintsV4, PlanStep, TurnV4
from pavement_knowledge.agent_v4.synthesis import render_answer
from pavement_knowledge.agent_v4.verifier import verify_answer
from scripts.agent_v5 import inspect_langsmith_traces as inspector
from scripts.agent_v5 import run_v4_baseline as replay

FOLLOW_UP = "除了 Pro 模式，还有别的吗？"


@pytest.fixture(autouse=True)
def block_external_transport(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("F5.0 tests must never contact a provider or tracing service")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(orchestrator.tracing, "open_tracer", forbidden)


def test_frozen_inputs_and_isolated_configuration():
    cfg = yaml.safe_load((replay.CONFIG_DIR/"agent_v5.yaml").read_text())
    assert cfg["corpus"] == CONFIG["corpus"] and cfg[ROAD] == CONFIG[ROAD] and cfg[ROAD]["read_only"]
    assert cfg["workspace"]["forecast_bundle"] == CONFIG["workspace"]["forecast_bundle"]
    assert cfg["workspace"]["results"] == "results/research/agent_v5"
    paths = [cfg["workspace"][k] for k in ("projects_root", "checkpoints")]
    paths += [cfg["llm_usage"][k] for k in ("database", "evaluation_database")]
    assert len(set(paths)) == 4 and all(Path(p).is_relative_to("databases/agent_v5") for p in paths)
    assert cfg["interactive_profile"] == "pro" and cfg["profiles"]["offline"]["model"] is None
    assert cfg["profiles"]["standard"]["reasoning_effort"] is None
    assert cfg["profiles"]["pro"]["model"] == CONFIG["interactive_llm"]["model"]
    dev, holdout = (replay.scenarios(split) for split in ("dev", "holdout"))
    assert {s["group"] for s in dev}.isdisjoint(s["group"] for s in holdout)
    assert len({s["scenario_id"] for s in dev+holdout}) == len(dev)+len(holdout)
    for split, suite in (("dev", dev), ("holdout", holdout)):
        assert {s["split"] for s in suite} == {split}
        assert {r for s in suite for r in s["matrix_rows"]} == set(range(1, 8))
        assert all("tools" in t["expect"] and "checks" in t["expect"] for s in suite for t in s["turns"])


def test_local_identity_memory_loss_then_mock_http_search_and_budget_resume(tmp_path):
    case = replay.scenarios("dev")[0]
    assert case["project_id"] == ROAD
    assert [t["message"] for t in case["turns"]] == ["你是什么模型？", FOLLOW_UP, "那把预算降到 400 万，其他条件不变"]
    sid = replay.setup_plans(tmp_path, ROAD, case["setup"]["plans"])
    with closing(replay.open_agent(tmp_path, "mock_http")) as agent:
        assert isinstance(agent.client.transport, httpx.MockTransport)
        assert agent.store.path.parent == agent.client.ledger_path.parent == tmp_path
        initial = agent.get_session(sid)
        assert initial.latest_plan_id == "plan_v1" and initial.messages == []
        identity, calls, _, _ = replay.invoke(agent, sid, "你是什么模型？")
        assert identity.turn_idx == 1 and identity.intent == "identity"
        assert not calls and not identity.llm_usage and not identity.tool_calls
        assert "deepseek-v4-pro" in identity.answer and "high" in identity.answer
        saved = agent.get_session(sid)
        assert saved.messages[-1] == {"role": "assistant", "content": identity.answer}
        assert saved.constraints() == initial.constraints() and saved.plan_registry == initial.plan_registry
        # Only the transport proposes this mistake, conditional on the missing exchange.
        follow, calls, _, _ = replay.invoke(agent, sid, FOLLOW_UP, stimulus=case["turns"][1]["mock"])
        card, proposal = calls[0]
        assert "previous_dialogue" not in card and identity.answer not in json.dumps(card, ensure_ascii=False)
        assert card["message"] == FOLLOW_UP and card["latest_plan_id"] == "plan_v1"
        assert proposal["actions"] == [{"tool": SEARCH, "params": {"query": FOLLOW_UP}}]
        assert [t.tool for t in follow.tool_calls] == [SEARCH]
        assert follow.receipts[0].tool_name == SEARCH and follow.receipts[0].result["verified_anchors"]
        after = agent.get_session(sid)
        assert after.constraints() == initial.constraints() and after.plan_registry == initial.plan_registry
        resumed, _, _, _ = replay.invoke(agent, sid, case["turns"][2]["message"])
        state = agent.get_session(sid)
        assert [t.tool for t in resumed.tool_calls] == [SOLVE] and resumed.verification.ok
        assert state.constraints() == initial.constraints() | {"budget_yuan": 4_000_000}
        assert state.previous_plan_id == "plan_v1" and state.latest_plan_id == "plan_v2"
        assert replay.published(agent, state, resumed.receipts[0])
        assert agent.client.ledger.calls == len(follow.llm_usage) + len(resumed.llm_usage)


@pytest.mark.parametrize("mode", ["offline", "mock_http"])
def test_local_graph_reentry_and_mock_http_repeated_full_schemas(tmp_path, mode):
    with closing(replay.open_agent(tmp_path, mode)) as agent:
        turn, calls, trace, stages = replay.invoke(agent, agent.create_session(ROAD), "只查广云的工程事实。")
        assert [r.tool_name for r in turn.receipts] == [FACTS] and turn.tool_rounds == 1
        assert [s["name"] for s in stages if s["kind"] == "chain"] == [
            "load_context", "plan_turn", "execute_tools", "plan_turn", "verify_and_synthesize", "persist_turn"]
        if mode == "offline":
            assert trace["llm_calls"] == 0 and not calls and not turn.llm_usage
            assert not agent.client.ledger_path.exists()
            return
        assert [event["purpose"] for event in turn.llm_usage] == ["plan_turn", "plan_turn", "synthesize"]
        assert trace["llm_calls"] == agent.client.ledger.calls == len(calls) == 3
        assert [len(card["receipts"]) for card, _ in calls] == [0, 1, 1]
        assert calls[1][0]["receipts"] == calls[2][0]["receipts"]
        schemas = {name: parameter_model(fn).model_json_schema() for name, fn in agent.registry.tools.items()}
        for card, _ in calls[:2]:
            assert card["schema"] == PlanStep.model_json_schema()
            assert card["context_schema"] == ConstraintsV4.model_json_schema()
            assert card["tools"] == schemas and card["tools"][SOLVE]["required"] == ["budget_yuan"]
            assert len(json.dumps(card["tools"], ensure_ascii=False, separators=(",", ":")).encode()) > 10_000
        assert "tools" not in calls[2][0]


def test_local_bm25_generic_bigram_alone_drives_first_verified_citation(tmp_path):
    assert replay.REPRODUCTIONS["weak_match"]["mock_http"] is None
    packed = domain_search.search(FOLLOW_UP, 5, CONFIG["pcst"]["char_budget"], include_cases=True)
    card = next(c for c in packed["cards"] if c["anchor_verified"] and c.get("standard")
                and c.get("review_status") in ("active", "approved"))
    assert card["kind"] == "normative_clause" and packed["seed_ids"][0] == card["id"]
    terms = list(domain_search._terms(FOLLOW_UP))
    assert set(terms) & set(domain_search._terms(card["standard"] + " " + card["text"])) == {"模式"}
    cards, _, index = domain_search._index(True)
    i = list(cards).index(card["id"])
    assert index.get_scores(terms)[i] > 0
    assert index.get_scores([t for t in terms if t != "模式"])[i] == 0
    with closing(replay.open_agent(tmp_path, "offline")) as agent:
        receipt = agent.registry.execute(SEARCH, {"project_id": ROAD, "query": FOLLOW_UP})
        assert receipt.result["cards"] == packed["cards"]
        sid = agent.create_session(ROAD)
        state = replay.session_state(agent, sid)
        turn = TurnV4(session_id=sid, project_id=ROAD, turn_idx=1, message=FOLLOW_UP, intent="analysis",
                      receipts=[receipt.model_copy(update={"receipt_id": "E1"})])
        reply = render_answer(state, agent.manager.get_project(ROAD), turn)
        assert f"可回查《{card['standard']}》{card['clause_number']}" in reply.answer and "[E1]" in reply.answer
        assert not agent.client.ledger_path.exists()


def test_local_negation_false_positive_and_mock_http_verified_template_fallback(tmp_path, monkeypatch):
    observed = []

    def record_verification(answer, *args, **kwargs):
        result = verify_answer(answer, *args, **kwargs)
        observed.append((answer, result))
        return result

    monkeypatch.setattr(orchestrator, "verify_answer", record_verification)
    draft = "并非 live_inference，而是 archived_query [E1]"
    with closing(replay.open_agent(tmp_path, "mock_http")) as agent:
        query = "只查广云的六层工程事实。"
        sid = agent.create_session(ROAD)
        turn, calls, trace, _ = replay.invoke(agent, sid, query, stimulus={"draft": draft})
        assert calls[-1][1] == {"answer": draft} and turn.receipts[0].execution_mode == "archived_query"
        # Deterministic verifier counterexample and its positive and negative controls.
        assert verify_answer("实际依据 archived_query [E1]", turn.receipts).ok
        assert verify_answer(draft, turn.receipts).errors == ["execution_mode_mismatch"]
        assert verify_answer("实际采用 live_inference [E1]", turn.receipts).errors == ["execution_mode_mismatch"]
        (first, rejected), (second, accepted) = observed
        assert first.endswith(draft) and rejected.errors == ["execution_mode_mismatch"]
        assert accepted.ok and turn.answer == second and draft not in second
        assert trace["draft_rejections"] == ["execution_mode_mismatch"] and trace["verified"] is True
        assert turn.llm_mode == "offline" and turn.verification.ok is True and turn.verification.errors == []
        assert turn.diagnostics == rejected.errors and agent.get_session_history(sid)[-1] == turn
        ui = _turn(turn)
        assert "draft_rejections" not in ui and "draft_status" not in ui and ui["verification"]["ok"]
        assert agent.client.ledger.calls == 3
    # Execute the shipped UI renderer locally, without touching the workbench process.
    node = which("node") or "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node"
    if Path(node).is_file():
        source = (ROOT/"app/agent_v4/app.js").read_text().split('document.addEventListener("click"', 1)[0]
        script = source + "\nconst turn = " + json.dumps(ui) + ";\nstate.turns = [turn];\nconsole.log(renderTurn(turn));"
        html = subprocess.run([node, "-"], input=script, text=True, capture_output=True, check=True).stdout
        assert "回执核验通过" in html and "已回退到本地回答" in html and "execution_mode_mismatch" in html


@pytest.mark.parametrize(("sid", "rejections"), [("H03", ["numeric_mismatch"]), ("H04", ["numeric_mismatch"])])
def test_probe_keeps_automatic_ood_warning_and_matches_original_graph(tmp_path, sid, rejections):
    case = next(c for c in replay.scenarios("holdout") if c["scenario_id"] == sid)
    row = replay.run_case(case, "mock_http", tmp_path)["turns"][0]
    assert row["verifier_probe"] == row["draft_rejections"] == rejections
    assert row["status"] == ("fail" if sid == "H03" else "pass")


def test_langsmith_inspector_checks_untagged_nested_spans_without_printing_payloads():
    tid = "12345678-1234-4234-8234-123456789012"
    root = Run(id=tid, trace_id=tid, name="AgentV4.chat", status="SUCCESS", run_type="CHAIN",
               latency_seconds=1.5, tags=["agent-v4"], inputs={}, outputs={"verified": True, "llm_calls": 1})
    child = Run(name="plan_turn", run_type="LLM", status="SUCCESS", outputs={"usage_metadata": {"total_tokens": 42}})
    unsafe = Run(name="internal", run_type="CHAIN", inputs={"message": "不能泄露的原话"},
                 outputs={"raw_text": "private-payload"}, error="/private/tmp/engineering.csv",
                 extra={"metadata": {"api_key": "sk-test-secret"}})
    client = Mock()
    client.runs.query.side_effect = [[root], [child, unsafe]]
    report = inspector.inspect_traces(client, "project", limit=1, tags=["agent-v4"], trace_id=tid, check_privacy=True)
    first, second = [c.kwargs for c in client.runs.query.call_args_list]
    assert first["project_ids"] == second["project_ids"] == ["project"] and first["is_root"]
    assert "filter" in first and "filter" not in second and second["trace_id"] == tid
    assert report["runs_scanned"] == 3 and not report["privacy"]["ok"]
    assert {k.split(".")[0] for k in report["privacy"]["issues"]} == {"inputs", "outputs", "error", "extra"}
    assert report["traces"][0]["root"]["total_tokens"] == 42
    assert report["traces"][0]["root"]["latency_ms"] == 1500
    assert all(value not in str(report) for value in ("不能泄露的原话", "private-payload", "engineering.csv", "sk-test-secret"))


@pytest.mark.parametrize("existing", ["json", "md"])
def test_replay_refuses_either_existing_report_before_running(tmp_path, monkeypatch, existing):
    path = tmp_path/f"v4_baseline_report.{existing}"
    path.write_text("frozen")
    monkeypatch.setattr(replay, "OUT", tmp_path)
    monkeypatch.setattr(replay, "scenarios", lambda _: pytest.fail("started an unnecessary replay"))
    for args in ([], ["--out", str(tmp_path)]):
        with pytest.raises(SystemExit, match="2"):
            replay.main(args)
    assert path.read_text() == "frozen" and list(tmp_path.iterdir()) == [path]


def test_replay_fresh_output_and_explicit_overwrite_are_local(tmp_path, monkeypatch):
    monkeypatch.setattr(replay, "scenarios", lambda _: [])
    monkeypatch.setattr(replay, "summarize", lambda _: {})
    monkeypatch.setattr(replay, "render", lambda _: "new")
    out = tmp_path/"fresh"
    args = ["--out", str(out)]
    replay.main(args)
    assert json.loads((out/"v4_baseline_report.json").read_text())["external_model_calls"] == 0
    report = out/"v4_baseline_report.md"
    report.write_text("prior")
    replay.main([*args, "--overwrite"])
    assert report.read_text() == "new"
