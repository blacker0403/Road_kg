"""Real local tools and checkpoints. The only HTTP transport here is an in-process stub."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
from threading import Barrier

import httpx
import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from pavement_knowledge.agent_v4 import (EMPTY, ROAD, ROOT, WORKSPACE, decision_inputs, llm_client, tools_decision,
                                         tools_prediction)
from pavement_knowledge.agent_v4.capability_gate import CAPABILITIES
from pavement_knowledge.agent_v4.delivery import export_report
from pavement_knowledge.agent_v4.llm_client import (DeepSeekClient, LLMBudgetExceeded, LLMUsageLedger, PrivacyError,
                                                    compact_receipt, sanitize_message)
from pavement_knowledge.agent_v4.orchestrator import AgentV4
from pavement_knowledge.agent_v4.planner import (ARCHIVE, COMPARE, FACTS, HIR, INSPECT, LCCA, PREDICT, SCREEN,
                                                 SEARCH, SMAA, SOLVE, VOI)
from pavement_knowledge.agent_v4.registry import export_capability_matrix
from pavement_knowledge.agent_v4.session_state import ReplyV4, TurnV4
from pavement_knowledge.agent_v4.verifier import OOD, verify_answer
from pavement_knowledge.agent_v4.workbench_plans import PlanViews
from scripts.agent_v4.cli_chat import main
from scripts.agent_v4.evaluation_inputs import prepare, regional_input
from test_wave1_tools import external_frame, ingest, isolated

GUANGYUN = "G80_GUANGYUN"


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    connect = sqlite3.connect

    def checked(path, *args, **kwargs):
        assert Path(path).resolve().is_relative_to(tmp_path.resolve()), path
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", checked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *a: pytest.fail("Network disabled in tests"))


@pytest.fixture
def agent(tmp_path):
    with closing(AgentV4(db_dir=tmp_path, ledger_path=tmp_path/"test_usage.sqlite3")) as runtime:
        yield runtime


def live(tmp_path, monkeypatch, handler, cap=10):
    monkeypatch.setattr(llm_client, "project_llm_settings", lambda root: dict(
        base_url="https://provider.invalid/v1", api_key="test-private-key", model="deepseek-v4-flash"))
    ledger = LLMUsageLedger(tmp_path/"mock.sqlite3", cap)
    client = DeepSeekClient(mode="live", ledger=ledger, transport=httpx.MockTransport(handler))
    return AgentV4(db_dir=tmp_path, client=client)


def response(obj):
    raw = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return httpx.Response(200, json={"choices": [{"message": {"content": raw}}],
                                     "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}})


def ask(agent, sid, message, *tools, **kw):
    t = agent.chat(message, session_id=sid, **kw)
    assert t.verification.ok, (t.answer, t.diagnostics, t.verification)
    assert [a.tool for a in t.tool_calls] == list(tools), (t.answer, t.diagnostics)
    assert [r.receipt_id for r in t.receipts] == [f"E{i+1}" for i in range(len(t.receipts))]
    assert t.execution_modes == {r.receipt_id: r.execution_mode for r in t.receipts}
    assert t.latency_ms > 0 and t.answer
    return t


def test_atomic_call_cap_and_crash_reservations(tmp_path):
    ledger = LLMUsageLedger(tmp_path/"usage.sqlite3", max_calls=3)

    def attempt(i):
        try:
            return ledger.reserve("plan_turn", "stub", "session", i)
        except LLMBudgetExceeded:
            return None

    with ThreadPoolExecutor(12) as pool:
        assert sorted(filter(None, pool.map(attempt, range(24)))) == [1, 2, 3]
    ledger.complete(1, outcome="ok", latency_ms=1.2, usage={"prompt_tokens": 10, "completion_tokens": 4})
    ledger.complete(2, outcome="timeout", latency_ms=42)
    with pytest.raises(LLMBudgetExceeded):
        LLMUsageLedger(ledger.path, 3).reserve("synthesize", "stub", "session", 25)
    with closing(sqlite3.connect(ledger.path)) as db:
        assert db.execute("SELECT outcome,total_tokens FROM calls ORDER BY seq").fetchall() == [
            ("ok", 14), ("timeout", None), ("reserved", None)]
    assert ledger.calls == 3
    with pytest.raises(ValueError):
        LLMUsageLedger(tmp_path/"other.sqlite3", 501)


@pytest.mark.parametrize("raw", ["规范原文" * 1600, "route,id,score\n" + "ABC,U1,84\n"*900,
                                 "a,b,c\n1,2,3\n4,5,6", external_frame()])
def test_privacy_rejects_raw_data_before_reservation(tmp_path, monkeypatch, raw):
    with pytest.raises(PrivacyError):
        sanitize_message(raw)
    with closing(live(tmp_path, monkeypatch, lambda _: pytest.fail("Private input transmitted"))) as a:
        if isinstance(raw, str):
            t = a.chat(raw)
            assert t.llm_mode == "offline" and t.diagnostics and not t.llm_usage
        assert a.client.ledger.calls == 0


def test_live_privacy_blocks_pasted_material_before_either_request(tmp_path, monkeypatch):
    paragraph = "应对各路段进行现场调查，记录检测日期并复核原始资料。" * 6
    pastes = [
        '请分析这行数据\n"NC-1","NC01",2026,87.2,89.1',
        "路线,单元,年份,PCI\nNC-1,NC01,2026,87.2",
        "NC-1\tNC01\t87.2", "路线|单元|PCI\nNC-1|NC01|87.2", "| NC-1 | NC01 | 87.2 |",
        "route|unit|score", "路线,桩号,方向,PCI", "NC-1，NC01，2026，87.2", "NC-1 NC01 2026 87.2",
        "G80,K12+100,K12+200,上行,PCI=83.2,RQI=91", "NC-1,NC01,上行,第一车道", "NC-1|87",
        "G80 K100+000 K100+100 上行 2024 83.1 92.0 91.2", "G80 上行 K12+300 92.6",
        "G80 K1+000 K1+100 上行 车道1 83.2 91.6", '["G80", "K100+000", 87.3]',
        "路线: NC-1\n单元: NC01\nPCI: 87.2",
        '{"route_id":"NC-1","pci_standard_t":87}', "请检查 {segment_id: NC01, pci: 86}",
        "- route_id: NC-1\n  segment_id: NC01\n  pci: 87",
        "<inspection><route>NC-1</route><pci>87</pci></inspection>",
        'raw_values_json = "[87,89]"', "source_locator：第2页第3行", "source_record_id=SREC_123",
        'raw_values_json [87,89]', "source_locator Sheet1!C17", "source_locator Sheet1 A2", "读取 /private/tmp/检测.csv格式的文件",
        "route_id=NC-1 segment_id=NC01 pci_standard_t=87.2",
        *[f"读取 /private/工程/检测.{ext} 的数据" for ext in ("xlsx", "CSV", "duckdb", "parquet")],
        r"来源 C:\路况\检查.xlsx!R12", f'clause_number: 3.1.2 “{paragraph}”',
        f"第三章 检测方法\n{paragraph}", f"请概括 JTG 5210—2018 原文：{paragraph}", f"JTG5210-2018：{paragraph}",
    ]
    with closing(live(tmp_path, monkeypatch, lambda _: pytest.fail("raw material sent"))) as a:
        for raw in pastes:
            with pytest.raises(PrivacyError):
                sanitize_message(raw)
            turn = a.chat(raw)
            assert turn.diagnostics and not turn.llm_usage
        state = a.get_session(turn.session_id)
        meta = a.manager.get_project(EMPTY)
        # Exercise synthesis directly, since a blocked planning request normally suppresses it.
        direct = TurnV4(session_id=state.session_id, project_id=EMPTY, turn_idx=2, message=pastes[0])
        with pytest.raises(PrivacyError):
            a.client._request("synthesize", ReplyV4, state, meta, direct)
        direct.message = "微表处的适用范围是什么？"
        meta.route_ids = ["source_locator: Sheet1!A2"]
        with pytest.raises(PrivacyError):
            a.client._request("synthesize", ReplyV4, state, meta, direct)
        assert a.client.ledger.calls == 0


def test_live_privacy_allows_short_engineering_questions(tmp_path, monkeypatch):
    sent = []

    def handle(request):
        card = json.loads(json.loads(request.content)["messages"][1]["content"])
        sent.append(card["message"])
        return response({"intent": "chat"} if "tools" in card else {"answer": "可以讨论指标。"})

    with closing(live(tmp_path, monkeypatch, handle, cap=20)) as a:
        for message in ("微表处为什么能改善抗滑？", "JTG 5210—2018 第三章中 PCI 指标是什么意思？",
                        "PCI,RQI,RDI 有什么区别？", "假设 PCI=75，SRI=80，如何理解抗滑风险？",
                        "PCI 90 RQI 86 SRI 80 适合用微表处吗？", "预算 500 万元，降到 350 万元，计算 3 年的方案",
                        "如何把工程资料导入.csv格式？", "假设 PCI=75，RQI=88，SRI=80，能用微表处吗？",
                        "G80，S14，两条路线哪条衰减更快？"):
            assert sanitize_message(message) == message
            assert a.chat(message).llm_mode == "live"
            assert sent[-2:] == [message, message]


def test_empty_chat_writing_citations_and_onboarding(agent, isolated):
    sid = agent.create_session()
    assert isinstance(agent.store.saver, SqliteSaver)
    assert {"load_context", "plan_turn", "execute_tools", "verify_and_synthesize", "persist_turn"} <= set(agent.graph.nodes)
    t = ask(agent, sid, "微表处是如何改善抗滑的？")
    assert t.llm_mode == "offline" and "乳化沥青" in t.answer and not t.llm_usage
    assert "折现" in ask(agent, sid, "写一段论文方法，说明 LCCA 和 SMAA 的局限").answer
    citation = ask(agent, sid, "查询微表处抗滑性能相关规范条款", SEARCH)
    assert citation.receipts[0].result["verified_anchors"] and "[E1]" in citation.answer
    assert "原文" not in json.dumps(compact_receipt(citation.receipts[0]), ensure_ascii=False)
    assert "标准 PCI" in ask(agent, sid, "我的数据要怎样导入？").answer
    assert agent.get_session(sid).plan_registry == {}
    assert not agent.client.ledger_path.exists()


def test_identity_uses_runtime_without_requests_or_changes(tmp_path, monkeypatch):
    with closing(live(tmp_path, monkeypatch, lambda _: pytest.fail("Identity needs no HTTP"))) as a:
        sid = a.create_session(ROAD)
        for question in ("你是什么模型？", "请问你用的是哪个大语言模型？", "你是谁"):
            t = ask(a, sid, question)
            assert t.intent == "identity" and "deepseek-v4-pro" in t.answer and "思考模式" in t.answer
            assert "V4" in t.answer and "短期预测" not in t.answer and "test-private-key" not in t.answer
            assert not t.llm_usage and not t.diagnostics and not t.claims
        assert not a.get_session(sid).route_ids and a.client.ledger.calls == 0
        a.client.settings.clear()
        assert "配置不完整" in ask(a, sid, "你是什么模型").answer


def test_offline_identity_distinct_from_pavement_model(agent):
    sid = agent.create_session(ROAD)
    t = ask(agent, sid, "你是什么模型？")
    assert "本地模式" in t.answer and "DeepSeek" not in t.answer
    domain = ask(agent, sid, "你用的路面预测模型是什么？")
    assert domain.intent == "chat" and "马尔可夫" in domain.answer


def test_discussion_has_no_evidence_schema_and_keeps_only_previous_live_chat(tmp_path, monkeypatch):
    cards = []

    def handler(request):
        body = json.loads(request.content)
        card = json.loads(body["messages"][1]["content"])
        assert "PRIVATE-LOCAL" not in str(card)
        if "tools" in card:
            return response({"intent": "chat"})
        cards.append(card)
        assert "receipt_id" not in str(card["schema"]) and "[E1]" not in body["messages"][0]["content"]
        assert card["dialogue_model"] == "deepseek-v4-pro"
        return response({"answer": "需要区分两种模型。" if len(cards) == 1 else "无依据回答 [E1]"})

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        sid = a.create_session(ROAD)
        a.client.mode = "offline"
        ask(a, sid, "讨论 PRIVATE-LOCAL")
        a.client.mode = "live"
        first = ask(a, sid, "为什么五年预测会回升？")
        assert first.llm_mode == "live" and "previous_dialogue" not in cards[0]
        second = ask(a, sid, "请换一种说法")
        assert first.answer in str(cards[1]["previous_dialogue"])
        assert second.llm_mode == "offline" and "unknown_receipt" in second.diagnostics
        assert "无依据回答" not in second.answer and "养护比选可从" not in second.answer


def test_mock_deepseek_json_repair_budget_and_no_state_mutation(tmp_path, monkeypatch):
    sent = []

    def handler(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions"
        assert body["thinking"] == {"type": "enabled"} and body["model"] == "deepseek-v4-pro"
        assert body["reasoning_effort"] == "high" and "temperature" not in body
        assert body["max_tokens"] > 2400
        assert "test-private-key" not in str(body)
        sent.append(json.loads(body["messages"][1]["content"]))
        if len(sent) == 1:
            return response(dict(intent="portfolio", updates=dict(budget_yuan=99), actions=[dict(tool=SOLVE)]))
        return response('<think>隐藏文本</think>\n```json\n{"answer":"微表处技术说明\\n恢复表面纹理。",}\n```')

    with closing(live(tmp_path, monkeypatch, handler, cap=2)) as a:
        sid = a.create_session(EMPTY)
        t = ask(a, sid, "写一段微表处技术说明")
        assert t.llm_mode == "live" and "恢复表面纹理" in t.answer and "隐藏" not in t.answer
        assert [u["total_tokens"] for u in t.llm_usage] == [9, 9]
        assert a.get_session(sid).budget_yuan is None
        t = ask(a, sid, "请解释一下车辙成因")
        assert t.llm_mode == "offline" and "车辙" in t.answer and "额度" in t.answer
        assert len(sent) == a.client.ledger.calls == 2
        assert b"test-private-key" not in a.client.ledger.path.read_bytes()


def test_mock_transport_error_and_unknown_tool_never_execute(tmp_path, monkeypatch):
    replies = iter([httpx.Response(429, text="test-private-key"),
                    response({"actions": [{"tool": "approve", "params": {}}]})])
    with closing(live(tmp_path, monkeypatch, lambda req: next(replies))) as a:
        for expected in ("http_429", "invalid_response"):
            t = a.chat("说明抗滑衰减的机理")
            assert t.llm_mode == "offline" and t.llm_usage[0]["outcome"] == expected
            assert "test-private-key" not in t.model_dump_json() and not t.tool_calls


@pytest.mark.parametrize("bad", [
    {"scenario": "Scenario-Full", "aggregate_by": "segment"},
    {"scenario": "Scenario-Full", "rapid_decay_threshold": 0.0},
    {"aggregate_by": "segment"},
])
def test_live_five_year_shortcut_recovers_before_execution(tmp_path, monkeypatch, bad):
    def handler(request):
        card = json.loads(json.loads(request.content)["messages"][1]["content"])
        if "tools" not in card:
            assert card["receipts"][0]["result"]["rapid_decay"][0]["scenario"] == "medium"
            return response({"answer": "建议优先复核这些单元的历史病害记录。"})
        assert not card["receipts"]
        params = dict(route_ids=card["project"]["routes"], target_year=2030, top_k=20, **bad)
        return response({"actions": [{"tool": ARCHIVE, "params": params}]})

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        sid = a.create_session(ROAD)
        reference = tools_prediction.query_archived_forecast(
            ROAD, scenario="medium", target_year=2030, projects_root=tmp_path/"projects").result
        for repeat in (False, True):
            t = ask(a, sid, "未来五年衰减最快的路段有哪些？", ARCHIVE)
            assert [u["purpose"] for u in t.llm_usage] == ["plan_turn", "synthesize"]
            assert t.llm_mode == "live" and not t.diagnostics and "校正" in t.verification.warnings[0]
            receipt, = t.receipts
            assert receipt.cached_reuse == repeat and receipt.params["scenario"] == "medium"
            assert receipt.params["aggregate_by"] == "direction" and receipt.params["target_year"] == 2030
            assert receipt.result["unit_count"] == reference["unit_count"] and "[E1]" in t.answer and "未完成" not in t.answer
            rows = receipt.result["rapid_decay"]
            assert rows == reference["rapid_decay"]
            assert rows[0]["segment_id"] in t.answer and rows[0]["drop_points"] > 0
            assert all(r["target_year"] == 2030 and r["scenario"] == "medium" for r in rows)
            assert a.get_session(sid).scenario == "Scenario-Full"


def test_live_forecast_repair_preserves_valid_filters(tmp_path, monkeypatch):
    params = dict(aggregate_by="segment", direction_code="DOWN", top_k=2, rapid_decay_threshold=0.1)
    replies = iter([{"actions": [{"tool": ARCHIVE, "params": params}]}, {"answer": "建议核查下行方向。"}])
    with closing(live(tmp_path, monkeypatch, lambda req: response(next(replies)))) as a:
        t = ask(a, a.create_session(ROAD), "广云按高增长情景预测未来三年衰减最快的路段", ARCHIVE)
        receipt, = t.receipts
        assert receipt.params["rapid_decay_threshold"] == 0.1
        rows = receipt.result["rapid_decay"]
        assert len(rows) == 2 and all(r["route_id"] == GUANGYUN and r["direction_code"] == "DOWN"
                                      and r["target_year"] == 2028 and r["scenario"] == "high" for r in rows)


def test_truncated_thinking_uses_local_forecast_without_retry(tmp_path, monkeypatch):
    def truncated(request):
        msg = {"reasoning_content": "PRIVATE-REASONING", "content": ""}
        return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": msg}]})

    with closing(live(tmp_path, monkeypatch, truncated)) as a:
        t = ask(a, a.create_session(ROAD), "未来五年衰减最快的路段有哪些？", ARCHIVE)
        assert t.llm_mode == "offline" and len(t.llm_usage) == 1 and t.llm_usage[0]["outcome"] == "length"
        assert "长度上限" in t.answer and "[E1]" in t.answer and "PRIVATE-REASONING" not in t.model_dump_json()


def test_valid_forecast_plan_uses_model_tool_contract_and_keeps_reasoning_private(tmp_path, monkeypatch):
    params = dict(aggregate_by="route", scenario="high", top_k=3, target_year=2028)
    replies = iter([{"actions": [{"tool": ARCHIVE, "params": params}]}, {"actions": []},
                    {"answer": "建议结合最新检测记录复核降幅较大的单元。"}])

    def handler(request):
        body = json.loads(request.content)
        assert body["model"] == "deepseek-v4-pro" and body["thinking"] == {"type": "enabled"}
        assert body["reasoning_effort"] == "high" and "PRIVATE-REASONING" not in str(body)
        card = json.loads(body["messages"][1]["content"])
        if "tools" in card:
            tools = card["tools"]
            assert set(tools) == set(CAPABILITIES)
            assert all(not spec["additionalProperties"] and not {"projects_root", "project_id"} & spec["properties"].keys()
                       for spec in tools.values())
            forecast = tools[ARCHIVE]["properties"]
            assert set(forecast["scenario"]["enum"]) == {*tools_prediction.CFG["markov"]["growth"], "all"}
            assert forecast["scenario"]["default"] == "medium"
            assert forecast["aggregate_by"]["enum"] == ["route", "direction"]
            assert "rapid_decay" in forecast["aggregate_by"]["description"]
            assert "Scenario-Full" in tools[SMAA]["properties"]["scenario"]["enum"]
            assert tools[SEARCH]["required"] == ["query"] and tools[SOLVE]["required"] == ["budget_yuan"]
        msg = {"content": json.dumps(next(replies)), "reasoning_content": "PRIVATE-REASONING"}
        return httpx.Response(200, json={"choices": [{"message": msg}]})

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        sid = a.create_session(ROAD)
        t = ask(a, sid, "广云未来三年高增长情景的衰减情况", ARCHIVE)
        assert t.llm_mode == "live" and not t.diagnostics and len(t.llm_usage) == 3
        assert t.receipts[0].params.items() >= params.items()
        assert all(u["model"] == "deepseek-v4-pro" for u in t.llm_usage)
        assert "PRIVATE-REASONING" not in t.model_dump_json() + a.get_session(sid).model_dump_json()
        assert b"PRIVATE-REASONING" not in a.client.ledger.path.read_bytes()


@pytest.mark.parametrize("tool, bad", [
    (FACTS, {"limit": True}), (SCREEN, {"execution_mode": "auto"}), (LCCA, {"life_case": "mid"}),
    (SMAA, {"scenario": "medium"}), (ARCHIVE, {"route_id": GUANGYUN, "route_ids": [GUANGYUN]}),
])
def test_invalid_model_parameter_rejected_before_tool_or_state_change(tmp_path, monkeypatch, tool, bad):
    def handler(request):
        return response({"updates": {"budget_yuan": 100}, "actions": [{"tool": tool, "params": bad}]})

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        sid = a.create_session(ROAD)
        t = ask(a, sid, "查询广云的工程事实", FACTS)
        assert len(t.receipts) == 1 and "未完成" not in t.answer
        assert t.receipts[0].params["route_id"] == GUANGYUN and t.receipts[0].params["limit"] == 10
        assert a.get_session(sid).budget_yuan is None and len(t.llm_usage) == 1


def test_parallel_tools_stable_receipts_and_reopened_session(agent, tmp_path, monkeypatch):
    sid = agent.create_session(ROAD)
    barrier, execute = Barrier(2), agent.registry.execute

    def both(name, params):
        barrier.wait(timeout=5)
        return execute(name, params)

    monkeypatch.setattr(agent.registry, "execute", both)
    t = ask(agent, sid, "分析广云的养护需求", FACTS, SCREEN)
    assert [r.tool_name for r in t.receipts] == [FACTS, SCREEN]
    assert t.tool_rounds == 1 and "[Bel, Pl]" in t.answer
    with closing(AgentV4(db_dir=tmp_path)) as reopened:
        assert reopened.get_session(sid).route_ids == [GUANGYUN]
        assert reopened.list_sessions()[0]["session_id"] == sid
        assert reopened.get_session_history(sid) == [t]
        with pytest.raises(ValueError, match="different project"):
            reopened.chat("继续", session_id=sid, project_id=EMPTY)


def test_guangyun_seven_turns_bound_annual_report(agent, tmp_path):
    sid = agent.create_session(ROAD)
    ask(agent, sid, "请完成广云高速的养护需求分析并解释原因", FACTS, SCREEN)
    prediction = ask(agent, sid, "未来3年衰减比较快的路段有哪些？", ARCHIVE)
    assert {row["target_year"] for row in prediction.receipts[0].result["rapid_decay"]} == {2028}
    v1 = ask(agent, sid, "500万预算，做一个投资组合", SOLVE)
    assert v1.latest_plan_id == "plan_v1" and v1.receipts[0].result["budget_yuan"] == 5_000_000
    v2 = ask(agent, sid, "降到350万元，并且禁用就地热再生", SOLVE)
    assert v2.invalidated == ["smaa", "lcca", "milp"] and v2.reused == ["facts", "forecast"]
    assert v2.latest_plan_id == "plan_v2" and v2.receipts[0].result["smaa_recomputed"]
    assert HIR not in v2.receipts[0].result["evidence_treatments"]
    diff = ask(agent, sid, "对比 plan_v1 和 plan_v2，解释取消原因", COMPARE)
    assert diff.receipts[0].result["removed_units"] and "原工法受限" in diff.answer
    v3 = ask(agent, sid, "预算不变，向抗滑风险倾斜", SOLVE)
    assert v3.latest_plan_id == "plan_v3" and "smaa" in v3.reused
    report = ask(agent, sid, "生成年度报告和6张台账", export_dir=tmp_path/"export")
    state = agent.get_session(sid)
    assert len(agent.get_session_history(sid)) == 7 and len(state.messages) == 14
    assert state.previous_plan_id == "plan_v2" and list(state.plan_registry) == ["plan_v1", "plan_v2", "plan_v3"]
    assert state.plan_registry["plan_v1"].params["budget_yuan"] == 5_000_000
    assert state.plan_registry["plan_v2"].params["budget_yuan"] == 3_500_000
    assert state.excluded_treatments == [HIR] and state.skid_priority_tilt > 0 and state.safety_budget_cap_ratio > .35
    files = report.delivery
    assert files["project_id"] == ROAD and files["plan_id"] == "plan_v3"
    html, md = (Path(files[k]).read_text() for k in ("html", "markdown"))
    assert "<table>" in html and 'class="bar"' in html and "http://" not in html and "https://" not in html
    assert all("plan_v3" in s and "plan_v2" not in s and "行政批复" in s and ROAD in s for s in (html, md))
    assert [Path(f).name[:2] for f in files["ledgers"]] == [f"0{i}" for i in range(1, 7)]
    for item in map(Path, files["ledgers"]):
        original = agent.manager.plans_dir(ROAD)/"plan_v3"/"ledgers"/item.name
        assert item.name in html and item.read_bytes() == original.read_bytes()
    assert agent.export_report(sid, tmp_path/"export") == files
    state.plan_registry["plan_v3"] = state.plan_registry["plan_v1"]
    with pytest.raises(ValueError):
        export_report(state, agent.manager, tmp_path/"broken")


def test_budget_only_reuses_actual_solver_frames_across_restart(agent, tmp_path, monkeypatch):
    sid = agent.create_session(ROAD)
    ask(agent, sid, "广云未来三年预测", ARCHIVE)
    first = ask(agent, sid, "预算500万试排", SOLVE)
    before = agent.get_session(sid)
    chat = ask(agent, sid, "以其他项目350万元预算为例，写一段禁用HIR的机理讨论")
    assert "可接受度" in ask(agent, sid, "介绍下 SMAA-2 方法").answer
    after = agent.get_session(sid)
    assert chat.latest_plan_id == "plan_v1" and before.plan_registry == after.plan_registry
    assert before.constraints() == after.constraints() and before.upstream_cache == after.upstream_cache
    with monkeypatch.context() as mp, closing(AgentV4(db_dir=tmp_path)) as reopened:
        def fail(*args, **kwargs):
            pytest.fail("budget-only edit recomputed an upstream input")
        mp.setattr(decision_inputs, "_mounted_adapter", fail)
        mp.setattr(decision_inputs, "run_smaa", fail)
        mp.setattr(tools_decision, "price_options", fail)
        mp.setattr(tools_decision, "_workorders", fail)
        second = ask(reopened, sid, "从500万降到120万元", SOLVE)
        assert second.invalidated == ["milp"] and second.reused == ["facts", "forecast", "smaa", "lcca", "voi"]
        assert second.receipts[0].result["budget_yuan"] == 1_200_000
        assert not second.receipts[0].result["smaa_recomputed"]
        assert reopened.get_session(sid).upstream_cache.receipts["forecast"] == before.upstream_cache.receipts["forecast"]
    third = ask(agent, sid, "禁用HIR后重排", SOLVE)
    assert [x.latest_plan_id for x in (first, second, third)] == ["plan_v1", "plan_v2", "plan_v3"]
    initial, reduced, restricted = (x.receipts[0].result for x in (first, second, third))
    assert initial["spend_yuan"] > reduced["spend_yuan"] > 0
    assert HIR in reduced["evidence_treatments"] and HIR not in restricted["evidence_treatments"]
    # Removing an unselected method need not change the bill.
    assert HIR not in reduced["selected_treatments"] and restricted["spend_yuan"] == reduced["spend_yuan"]
    assert third.invalidated == ["smaa", "lcca", "milp"] and third.receipts[0].result["smaa_recomputed"]
    assert "forecast" in ask(agent, sid, "未来三年预测", ARCHIVE).reused
    for change in ("改为均匀权重", "只允许微表处"):
        turn = ask(agent, sid, change, SOLVE)
        assert turn.invalidated == ["smaa", "lcca", "milp"] and turn.reused == ["facts", "forecast"]


def test_regional_project_independent_modules_and_counterfactual(agent, tmp_path, isolated):
    meta = ingest(tmp_path, external_frame())
    sid = agent.create_session(meta.project_id)
    t = ask(agent, sid, "只查单元 U0 的六层工程事实", FACTS)
    assert len(t.receipts[0].result["layer_counts"]) == 6 and t.receipts[0].params["segment_id"] == "U0"
    ask(agent, sid, "分析 NORTH-17 养护需求", FACTS, SCREEN)
    pred = ask(agent, sid, "只做预测", PREDICT)
    assert OOD in pred.answer and pred.receipts[0].result["model_source"] == "frozen_transfer"
    whatif = ask(agent, sid, "如果 PCI 改为 65，预测下一年", PREDICT)
    assert whatif.receipts[0].is_counterfactual and whatif.receipts[0].result["forecasts"][0]["pci_standard_t"] == 65.
    assert not ask(agent, sid, "如果车辙深度为18，重新筛查", SCREEN).receipts[0].execution_mode == "archived_query"
    ranks = ask(agent, sid, "只做 SMAA 排名前3", SMAA)
    fake = ranks.receipts[0].model_copy(update={"execution_mode": "archived_query"})
    assert not verify_answer(OOD, [fake]).ok
    ask(agent, sid, "单独 LCCA，折现率 3%", LCCA)
    voi = ask(agent, sid, "单独做 VoI，预算5万元", VOI)
    assert voi.receipts[0].params["budget_yuan"] == 50_000 and agent.get_session(sid).budget_yuan is None
    no_fwd = ask(agent, sid, "没有FWD和钻芯，怎么比选并安排补测？", SCREEN, VOI)
    assert all(k in no_fwd.answer for k in ("L1", "[Bel, Pl]", "VoI")) and not no_fwd.verification.warnings
    plan = ask(agent, sid, "预算50万元做投资组合", SOLVE)
    assert plan.latest_plan_id == "plan_v1" and OOD in plan.answer
    ask(agent, sid, "查台账01", INSPECT)
    report = ask(agent, sid, "生成年度报告")
    assert ROAD not in Path(report.delivery["html"]).read_text()
    for turn in agent.get_session_history(sid):
        assert all(r.project_id == meta.project_id for r in turn.receipts)
        assert not any(k in turn.model_dump_json() for k in (GUANGYUN, ROAD, "G0422_XINBO", "phase_a_matrix"))


def test_separate_pavement_and_voi_budgets_and_summary_sheet(agent, tmp_path, isolated):
    ingest(tmp_path, external_frame())
    sid = agent.create_session("region")
    ask(agent, sid, "NORTH-17 只做 SMAA 排序，假设有50万元", SMAA)
    assert agent.get_session(sid).budget_yuan is None
    t = ask(agent, sid, "路面预算50万元，补测预算5万元，试排投资组合", VOI, SOLVE)
    assert t.receipts[0].params["budget_yuan"] == 50_000
    plan = agent.get_session(sid).plan_registry[t.latest_plan_id]
    assert plan.params["budget_yuan"] == 500_000 and plan.params["voi_budget_yuan"] == 50_000
    assert plan.metrics["voi_cost_yuan"] <= 50_000 and plan.metrics["spend_yuan"] <= 500_000
    summary = ask(agent, sid, "预算还剩多少？", INSPECT)
    assert "剩余预算" in summary.answer and summary.latest_plan_id == "plan_v1"
    receipt = summary.receipts[0]
    receipt.result["rows"][2]["方案值"] += 1
    assert not verify_answer(summary.answer, [receipt]).ok
    reduced = ask(agent, sid, "路面预算减少10万元", SOLVE)
    assert reduced.receipts[0].params["budget_yuan"] == 400_000
    assert reduced.invalidated == ["milp"] and reduced.receipts[0].params["voi_budget_yuan"] == 50_000


def test_pci_fallback_and_infeasible_relaxation(agent, tmp_path, isolated):
    frame = external_frame()
    ingest(tmp_path, frame[["route_id", "segment_id", "as_of_year", "pci_standard_t"]], "pci")
    sid = agent.create_session("pci")
    t = ask(agent, sid, "按30万试排投资组合", SOLVE, SCREEN, PREDICT)
    assert t.tool_rounds == 2 and not t.latest_plan_id
    assert all(k in t.answer for k in ("L1", "VoI", "area_m2", "PQI 留空", OOD))
    assert all(r["pqi"] is None for r in t.receipts[-1].result["forecasts"])
    assert "待核项" in ask(agent, sid, "只做VoI", SCREEN).answer
    ingest(tmp_path, frame)
    branch = agent.create_session("region")
    infeasible = ask(agent, branch, "预算100元试排", SOLVE)
    assert infeasible.receipts[0].result["minimum_feasible_budget_yuan"] > 100 and "至少" in infeasible.answer
    assert not infeasible.latest_plan_id and not agent.manager.plans_dir("region").exists()


def test_schema_numeric_mode_provenance_and_partial_warnings(agent, tmp_path, isolated):
    ingest(tmp_path, external_frame()[["route_id", "segment_id", "as_of_year", "pci_standard_t"]])
    sid = agent.create_session("region")
    t = ask(agent, sid, "预测", PREDICT)
    r = t.receipts[0]
    assert not verify_answer(t.answer.replace("8 个运营", "999 个运营"), [r]).ok
    assert not verify_answer(t.answer.replace(OOD, ""), [r]).ok
    assert not verify_answer(t.answer + "\nPQI=87.5 [E1]", [r]).ok
    assert not verify_answer(t.answer + "\nPQI 为 87.5 [E1]", [r]).ok
    assert not verify_answer(t.answer + "\nPQI=87.5", [r]).ok
    fake = r.model_copy(deep=True)
    fake.result["forecasts"][0]["pqi"] = 87.5
    assert not verify_answer(t.answer, [fake]).ok
    for change in (dict(execution_mode="archived_query"), dict(value=1024), dict(receipt_id="E404"),
                   dict(result_path="forecasts.999.pqi"), dict(evidence_refs=["unbound"])):
        assert not verify_answer(t.answer, [r], [t.claims[0].model_copy(update=change)]).ok
    assert not verify_answer(t.answer.replace("live_inference", "live_optimization"), [r]).ok
    screening = ask(agent, sid, "初筛", SCREEN).receipts[0]
    assert verify_answer("无法判断", [screening]).warnings
    screening.result["decisions"][0]["region"] = "BND_ADVISORY"
    screening.result["decisions"] = screening.result["decisions"][:1]
    assert not verify_answer("NEG [E1]", [screening]).ok
    assert verify_answer("BND_ADVISORY 不等于 NEG，保留 L1 和 VoI。 [E1]", [screening]).ok
    discussion = "不能把建议性偏离当成禁止。缺FWD不意味着不能做L1，L2需补测。JTG 5210—2018中的PCI与PQI含义不同。"
    assert verify_answer(discussion).ok


def test_independent_arithmetic_and_version_isolation(agent, tmp_path, isolated):
    ingest(tmp_path, external_frame())
    sid = agent.create_session("region")
    ask(agent, sid, "50万试排", SOLVE)
    t = ask(agent, sid, "降至35万元", SOLVE)
    r = t.receipts[0]
    fake_reuse = r.model_copy(update=dict(execution_mode="archived_query", source_execution_mode=r.execution_mode,
                                          reused=True, cached_reuse=True))
    assert not verify_answer(OOD, [fake_reuse]).ok
    assert not verify_answer(t.answer.replace("plan_v2", "plan_v1"), [r], active_plan_id="plan_v2").ok
    assert not verify_answer("plan_v1 + plan_v2 [E1]", [r], active_plan_id="plan_v2").ok
    assert not verify_answer("plan_v2 支出 448500 元 [E1] " + OOD, [r], active_plan_id="plan_v2").ok
    assert not verify_answer("plan_v2 支出 35 万元 [E1] " + OOD, [r], active_plan_id="plan_v2").ok
    for key in ("budget_yuan", "var_cost_yuan", "setup_yuan", "spend_yuan", "total_cost_yuan", "remaining_yuan"):
        bad = r.model_copy(deep=True)
        bad.result[key] += 10.
        assert not verify_answer(t.answer, [bad]).ok
    bad = r.model_copy(deep=True)
    bad.result["sections"] = [{"var_cost_yuan": 10., "setup_yuan": 3., "total_cost_yuan": 11.}]
    assert not verify_answer(t.answer, [bad]).ok


def test_cli_onboarding_ambiguous_mapping_single_shot_and_export(tmp_path, capsys, isolated):
    path = tmp_path/"area.csv"
    df = external_frame()
    df.rename(columns={"pci_standard_t": "PCI"}).to_csv(path, index=False)
    args = ["--project", "region", "--onboard", str(path), "--yes", "--session", "cli"]
    assert main(args, db_dir=tmp_path, mode="offline") == 2 and not (tmp_path/"projects/region").exists()
    df.to_csv(path, index=False)
    assert main([*args, "--prompt", "预算50万投资组合"], db_dir=tmp_path, mode="offline") == 0
    assert main(["--session", "cli", "--export-report", str(tmp_path/"out")], db_dir=tmp_path, mode="offline") == 0
    result = capsys.readouterr()
    assert "ambiguities" in result.out and "plan_v1" in result.out and "annual_report.html" in result.out
    assert len(list((tmp_path/"out").rglob("0*_*"))) == 6
    assert main(["--session", "cli", "--prompt", "预算100元试排", "--export-report", str(tmp_path/"stale")],
                db_dir=tmp_path, mode="offline") == 2
    assert not (tmp_path/"stale").exists()


def test_concurrent_session_turns_are_serialized(agent):
    sid = agent.create_session()
    with ThreadPoolExecutor(5) as pool:
        turns = list(pool.map(lambda n: agent.chat(f"讨论车辙成因 {n}", session_id=sid), range(5)))
    assert sorted(t.turn_idx for t in turns) == list(range(1, 6))
    assert [t.turn_idx for t in agent.get_session_history(sid)] == list(range(1, 6))
    assert len(agent.get_session(sid).messages) == 10


def test_capability_matrix_matches_current_registry(tmp_path, monkeypatch):
    target = WORKSPACE["results"]/"tool_capability_matrix.csv"
    monkeypatch.setitem(WORKSPACE, "results", tmp_path)
    regenerated = export_capability_matrix()
    assert target.read_bytes() == regenerated.read_bytes()
    with regenerated.open(encoding="utf-8-sig") as f:
        assert {item["tool_name"]: item["execution_modes"] for item in csv.DictReader(f)} == {
            name: "|".join(spec[1:]) for name, spec in CAPABILITIES.items()}


def test_live_plans_over_real_local_receipts_are_compact_and_bounded(tmp_path, monkeypatch, isolated):
    ingest(tmp_path, external_frame().assign(maintenance_records="PRIVATE-NOTE"))
    cards = []

    def handler(request):
        body = json.loads(request.content)
        card = json.loads(body["messages"][1]["content"])
        cards.append(card)
        assert not any(k in str(card) for k in ("PRIVATE-NOTE", "region.csv", "source_locator", "source_row"))
        if "tools" in card:
            return response({"intent": "analysis", "actions": [{"tool": FACTS, "params": {"limit": len(cards)}}]})
        return response({"answer": "建议优先复核检测口径与路段边界。"})

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        t = a.chat("分批检查这个区域的工程事实", project_id="region")
        assert t.llm_mode == "live" and t.verification.ok
        assert t.tool_rounds == len(t.receipts) == 4 and len(cards) == len(t.llm_usage) == 5
        assert [len(card["receipts"]) for card in cards] == [0, 1, 2, 3, 4]
        assert all(set(r["result"]) == {"layer_counts"} for r in cards[-1]["receipts"])
        assert "建议优先复核" in t.answer


def test_live_multi_step_then_reject_fabricated_numbers(tmp_path, monkeypatch, isolated):
    ingest(tmp_path, external_frame())
    choices = iter([{"actions": [{"tool": FACTS}, {"tool": SCREEN}]},
                    {"actions": [{"tool": PREDICT}]}, {"actions": []},
                    {"answer": "运营单元共999999个 [E3]。"}])

    def handler(request):
        data = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert "screening_inputs" not in str(data) and "source_file" not in str(data)
        return response(next(choices))

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        t = ask(a, a.create_session("region"), "分析 NORTH-17 的需求和风险", FACTS, SCREEN, PREDICT)
        assert t.llm_mode == "offline" and len(t.llm_usage) == 4 and "999999" not in t.answer
        assert t.tool_rounds == 2 and any("numeric_mismatch" in d for d in t.diagnostics)
        assert OOD in t.answer and "[E2]" in t.answer


def test_live_stop_cannot_skip_requested_solve_or_partial_fallback(tmp_path, monkeypatch, isolated):
    ingest(tmp_path, external_frame()[["route_id", "segment_id", "as_of_year", "pci_standard_t"]])

    def handler(request):
        card = json.loads(json.loads(request.content)["messages"][1]["content"])
        if "tools" in card:
            return response({"actions": [] if card["receipts"] else [{"tool": FACTS}]})
        return response({"answer": "应先补足连续施工所需的单元信息。"})

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        t = ask(a, a.create_session("region"), "预算50万元试排投资组合", FACTS, SOLVE, SCREEN, PREDICT)
        assert t.tool_rounds == 3 and not t.plan_events and t.llm_mode == "live"
        assert all(word in t.answer for word in ("L1", "[Bel, Pl]", "VoI", "PQI 留空", OOD))


def test_invalid_region_and_ledger_paths_do_not_expand_scope(agent, tmp_path, isolated):
    ingest(tmp_path, external_frame())
    sid = agent.create_session("region")
    for msg in ("预测 G9999 路况", "分析单元 U999 的养护需求"):
        t = ask(agent, sid, msg)
        assert t.diagnostics and not t.receipts
    assert not agent.get_session(sid).plan_registry
    with pytest.raises(ValueError):
        LLMUsageLedger(ROOT/"databases"/"not_v4"/"usage.sqlite3")


def test_unknown_project_route_stops_fresh_and_continuing_plans(agent, isolated):
    project = prepare(agent.manager, "north_coast")
    sid = agent.create_session(project)
    for message in ("NC-99 路线预算42.735万元，做连片组合优化。", "R99 工程事实", "预测 H12 明年路况",
                    "BAY 高速 SMAA 排序", "青山路预算30万元试排", "路线 WEST 做需求分析"):
        turn = ask(agent, sid, message)
        assert "路线" in turn.answer and turn.diagnostics and not turn.receipts
    assert not agent.get_session(sid).route_ids
    ask(agent, sid, "查 nc-1 的工程事实", FACTS)
    before = agent.get_session(sid).constraints()
    for message in ("NC-99 预算40万试排", "NC-1 和 NC-99 做预测", "查单元 NC01 与 H12 的工程事实",
                    "NC-1、R99 排序", "NC-1/NC-99 排序", "其他的虚构高速做需求分析"):
        turn = ask(agent, sid, message)
        assert turn.diagnostics and "路线" in turn.answer and not turn.plan_events
        assert agent.get_session(sid).constraints() == before
    valid = ask(agent, sid, "NC-2 路线 SMAA-2 排序前3名", SMAA)
    assert valid.receipts[0].params["route_ids"] == ["NC-2"]
    assert ask(agent, sid, "查本项目路线的工程事实", FACTS).receipts[0].params["route_id"] == "NC-2"
    unit = ask(agent, sid, "单元 NC01 的工程事实", FACTS)
    assert unit.receipts[0].params["segment_id"] == "NC01"


def test_imported_treatment_display_name_id_alias_and_unresolved_restrictions(agent, tmp_path, isolated):
    from pavement_knowledge.agent_v4.data_onboarding import confirm_and_ingest, propose_schema_mapping

    path, overrides = regional_input(tmp_path, "north_coast")
    overrides["treatment_overrides"]["LOCAL_WEAR"]["aliases"] = ["滨海薄层", "WEAR-17", "微表处"]
    mapping = propose_schema_mapping(path).mapping | {"损坏分原始口径": "pci_standard_t"}
    confirm_and_ingest("coast", path, mapping, overrides, agent.manager.projects_root)
    sid = agent.create_session("coast")
    pending = ask(agent, sid, "只允许 滨海磨耗层")
    assert "预算" in pending.answer and not pending.plan_events
    assert agent.get_session(sid).allowed_treatments == ["LOCAL_WEAR"]
    assert ask(agent, sid, "路面预算42.735万元，试排", SOLVE).receipts[0].result["selected_treatments"] == ["LOCAL_WEAR"]
    for name in ("滨海磨耗层", "local_wear", "滨海薄层", "WEAR-17"):
        t = ask(agent, sid, f"只允许 {name}，路面预算42.735万元，做连片组合优化。", SOLVE)
        assert t.receipts[0].params["allowed_treatments"] == ["LOCAL_WEAR"]
        assert t.receipts[0].result["selected_treatments"] == ["LOCAL_WEAR"]
    before = agent.get_session(sid)
    for restriction in ("只允许 火星工法", "仅限 X", "不用外地磨耗层", "禁用 OTHER", "排除未登记处治",
                        "只允许 LOCAL_WEAR_BAD", "仅允许 滨海磨耗层、未知工法", "禁用不存在的微表处",
                        "不限工法，排除虚构工法", "仅允许 滨海磨耗层,未知工法", "仅限 NC-1未知工法", "只允许微表处"):
        t = ask(agent, sid, f"{restriction}，改为35万元重排。")
        assert "工法" in t.answer and t.diagnostics and not t.plan_events
        assert agent.get_session(sid).constraints() == before.constraints()
        assert t.latest_plan_id == before.latest_plan_id
    ask(agent, sid, "取消工法限制，重排", SOLVE)
    excluded = ask(agent, sid, "不用滨海磨耗层，重新优化", SOLVE)
    assert excluded.receipts[0].params["excluded_treatments"] == ["LOCAL_WEAR"]
    assert "LOCAL_WEAR" not in excluded.receipts[0].result["evidence_treatments"]


def test_live_planner_cannot_discard_local_scope_or_invent_budget(tmp_path, monkeypatch, isolated):
    def handler(request):
        card = json.loads(json.loads(request.content)["messages"][1]["content"])
        if "tools" not in card:
            return response({"answer": "按项目范围核对。"})
        return response({"intent": "chat", "updates": {"budget_yuan": 4730000}, "actions": [{"tool": FACTS}]})

    with closing(live(tmp_path, monkeypatch, handler)) as a:
        sid = a.create_session(prepare(a.manager, "north_coast"))
        pending = ask(a, sid, "只允许 滨海磨耗层")
        assert "预算" in pending.answer and a.get_session(sid).budget_yuan is None
        assert a.get_session(sid).allowed_treatments == ["LOCAL_WEAR"]
        scoped = ask(a, sid, "查 NC-1 的工程事实", FACTS)
        assert scoped.receipts[0].params["route_id"] == "NC-1"
        assert a.get_session(sid).budget_yuan is None
        for message in ("NC-99 预算40万元试排", "禁用未知工法，预算40万元试排"):
            rejected = ask(a, sid, message)
            assert rejected.diagnostics and not rejected.llm_usage


def test_reused_receipt_preserves_origin_and_verification(agent, tmp_path, isolated, monkeypatch):
    ingest(tmp_path, external_frame())
    sid = agent.create_session("region")
    for message, tool, mode in (("只做次年预测", PREDICT, "live_inference"),
                                ("均匀权重做 SMAA 排名前3", SMAA, "live_optimization"),
                                ("只查工程事实", FACTS, "archived_query")):
        original = ask(agent, sid, message, tool).receipts[0]
        assert original.execution_mode == mode and not original.reused
        with monkeypatch.context() as mp:
            mp.setattr(agent.registry, "execute", lambda *a: pytest.fail("cache miss"))
            for _ in range(2):
                t = ask(agent, sid, message, tool)
                reused = t.receipts[0]
                assert reused.reused and reused.cached_reuse and reused.source_execution_mode == mode
                assert reused.is_counterfactual == original.is_counterfactual
                assert t.execution_modes == {"E1": "archived_query"} and "缓存复用" in t.answer
                assert reused.result == original.result and reused.elapsed_ms != original.elapsed_ms
                assert all(claim.execution_mode == "archived_query" for claim in t.claims)
                assert compact_receipt(reused)["cached_reuse"]
                assert original.execution_mode == mode and not original.reused
                tampered = reused.model_copy(update={"source_execution_mode": None})
                assert not verify_answer(t.answer, [tampered]).ok


def test_provenance_is_per_citation_not_union(agent, tmp_path, isolated):
    ingest(tmp_path, external_frame())
    sid = agent.create_session("region")
    t = ask(agent, sid, "预测和单独的 LCCA", PREDICT, LCCA)
    assert verify_answer("预测 8 个单元 [E1]，计价 32 项 [E2]。" + OOD, t.receipts).ok
    assert not verify_answer("预测 32 个单元 [E1]，计价 8 项 [E2]。" + OOD, t.receipts).ok
    assert not verify_answer("[E1] 预测 32 个单元，[E2] 计价 8 项。" + OOD, t.receipts).ok


def test_follow_up_trace_uses_actual_leading_unit(agent):
    sid = agent.create_session(ROAD)
    t = ask(agent, sid, "先预测广云未来三年衰减，再追溯衰减最快单元的六层工程事实", ARCHIVE, FACTS)
    chosen = t.receipts[0].result["rapid_decay"][0]["segment_id"]
    assert t.tool_rounds == 2 and t.receipts[1].params["segment_id"] == chosen
    again = ask(agent, sid, "查刚才衰减最快单元的六层工程事实", FACTS)
    assert again.receipts[0].params["segment_id"] == chosen and "facts" in again.reused
    assert agent.get_session(sid).segment_ids == []


def test_external_decay_trace_ranks_beyond_display_limit(agent, tmp_path, isolated, monkeypatch):
    ingest(tmp_path, external_frame(n=27))
    original = tools_prediction.forecast_frame

    def forecast(*args, **kwargs):
        frame, source = original(*args, **kwargs)
        frame["pci_standard_q50"] = frame.pci_standard_t - frame.segment_id.eq("U26") * 4
        return frame, source

    monkeypatch.setattr(tools_prediction, "forecast_frame", forecast)
    t = ask(agent, agent.create_session("region"), "预测并追溯衰减最快单元的工程事实", PREDICT, FACTS)
    assert len(t.receipts[0].result["forecasts"]) == 20
    assert t.receipts[1].params["segment_id"] == "U26" and "U26 下降 4.00 分" in t.answer


def test_cli_interactive_resume(tmp_path, monkeypatch, capsys):
    messages = iter(["解释车辙成因", "写一段微表处方法", "退出"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(messages))
    assert main(["--project", EMPTY, "--session", "interactive"], db_dir=tmp_path, mode="offline") == 0
    assert main(["--session", "interactive", "--prompt", "需要哪些字段才能导入"], db_dir=tmp_path, mode="offline") == 0
    assert capsys.readouterr().out.count("[offline]") == 3
    with closing(AgentV4(db_dir=tmp_path)) as a:
        assert len(a.get_session_history("interactive")) == 3


def test_combined_plan_and_export_reject_wrong_ledger(agent, tmp_path, isolated):
    ingest(tmp_path, external_frame())
    sid = agent.create_session("region")
    t = ask(agent, sid, "50万试排并生成年度报告与六张台账", SOLVE)
    assert t.delivery["plan_id"] == t.latest_plan_id == "plan_v1"
    path = agent.manager.plans_dir("region")/"plan_v1"/"ledgers"/Path(t.delivery["ledgers"][1]).name
    path.write_text(path.read_text().replace("500000,", "999999,"))
    with pytest.raises(ValueError, match="安全复核"):
        agent.export_report(sid, tmp_path/"tampered")
    assert not (tmp_path/"tampered").exists()


def test_bad_plan_receipt_cannot_publish_or_replace_active_plan(agent, tmp_path, isolated, monkeypatch):
    ingest(tmp_path, external_frame())
    sid = agent.create_session("region")
    ask(agent, sid, "预算50万元试排", SOLVE)
    execute = agent.registry.execute
    views = PlanViews(agent.manager, agent.manager.get_project("region"))

    def only_verified_plan():
        assert views.ids() == ["plan_v1"] and views.resolve() == "plan_v1"
        with pytest.raises(ValueError, match="Unknown or unsafe plan path"):
            views.resolve("plan_v2")

    def corrupt(tool, params):
        result = execute(tool, params)
        only_verified_plan()
        result.result["spend_yuan"] += 1
        return result

    with monkeypatch.context() as mp:
        mp.setattr(agent.registry, "execute", corrupt)
        t = agent.chat("35万元试排并生成年度报告", session_id=sid, export_dir=tmp_path/"unverified")
    assert not t.verification.ok and not t.delivery and not (tmp_path/"unverified").exists()
    assert t.latest_plan_id == "plan_v1" and set(agent.get_session(sid).plan_registry) == {"plan_v1"}
    assert agent.get_session(sid).budget_yuan == 500_000
    only_verified_plan()
    assert not list(agent.manager.plans_dir("region").glob(".pending-*"))
    retry = ask(agent, sid, "35万元试排", SOLVE)
    assert retry.latest_plan_id == views.resolve() == "plan_v2"
