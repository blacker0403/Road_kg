"""Offline reproductions of the intranet probe, including the native wire boundary."""
import json

import pytest

from pavement_knowledge.agent_v5 import domain_search
from pavement_knowledge.agent_v5.evidence_selector import _codes
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import ScopeBinding, canonical, split_handoff
from pavement_knowledge.agent_v6.status_bar import refresh
from pavement_knowledge.agent_v6.transport import (
    DeepSeekTransport, Endpoint, InferenceError, IntranetQwenTransport, MODEL, OfflineMockTransport,
    qwen, sanitize_receipt_for_egress, wire_bytes,
)
from test_aci_tools import checked
from test_audit_facts import registry
from test_audit_protocol import runtime
from test_s01_replay_loop import calls, finish


TABLE = "| 统计项 | 路段数 |\n| --- | ---: |\n| 有效 | 10 |\n| 缺基期 | 2 |"
CITATIONS = "\n".join(f"1.0.{i} PCI / RQI / RDI · 待核" for i in range(1, 10))


def test_qwen_summary_tables_and_citations_survive_history_and_handoff(runtime, tmp_path, monkeypatch):
    assert len(CITATIONS) > 200
    replies = iter([calls(("inv", "inspect_project_inventory", {})), finish(TABLE, "inventory"),
                    {"content": CITATIONS}, {"content": "已核对。"}, {"content": "已复查。"}])
    sent = []

    def exchange(endpoint, body):
        sent.append(json.loads(body)["messages"])
        reply = {"role": "assistant", **next(replies)}
        choice = dict(message=reply, finish_reason="tool_calls" if reply.get("tool_calls") else "stop")
        return 200, wire_bytes(dict(model=MODEL, choices=[choice]))

    monkeypatch.setattr(qwen, "_exchange", exchange)
    state = tmp_path / "probe"
    transport = IntranetQwenTransport(state, endpoint=Endpoint("test.invalid", 443, "10.0.0.1", "fixture-key"))
    rt = AgentV6Runtime(runtime.registry.adapter, state, transport)
    assert rt.run_turn("盘点资料。").answer == TABLE
    assert rt.run_turn("列出引用编号。").answer == CITATIONS
    assert rt.run_turn("核对以上摘要。").delivery_status == "complete"
    assert [m["content"] for m in sent[-1] if m["role"] == "assistant" and m.get("content")] == [
        finish(TABLE, "inventory")["content"], CITATIONS]
    rt.context.count = lambda _: 80
    rt.context.token_budget = 100
    assert rt.run_turn("复查。").delivery_status == "complete"
    card, _ = split_handoff(sent[-1][1]["content"])
    assert card["decisions"] == [finish(TABLE, "inventory")["content"], CITATIONS]
    DeepSeekTransport().check_egress(sent[-1])


def test_assistant_and_handoff_still_block_sensitive_fields():
    transport = DeepSeekTransport(secret="fixture-key")
    for bad in ("/private/tmp/local.xlsx", "password: test-only", "demo@example.invalid",
                "source_record_id=local", "fixture-key", '{"nested":{"detail_ids":["local"]}}',
                r'{"answer":"\u002ftmp\u002fprivate.xlsx"}', '{"secret":"x"}'):
        card = canonical({"decisions": [bad]})
        for message in (dict(role="assistant", content=bad),
                        dict(role="assistant", content="摘要", reasoning_content=bad),
                        dict(role="user", content=f"<handoff>{card}</handoff>\n<user_request>继续</user_request>")):
            with pytest.raises(InferenceError, match="privacy"):
                transport.check_egress([message])


def test_user_pasted_tables_and_normative_excerpts_remain_private(runtime):
    transport = DeepSeekTransport()
    for pasted in ("route_id,year,PCI\nG1,2025,91", TABLE, '[{"year":2025,"PCI":90}]',
                   CITATIONS, "规范原文 " + "合成测试文字" * 40):
        with pytest.raises(InferenceError, match="privacy"):
            transport.check_egress([runtime.context.user(pasted, runtime.state)])
    card = canonical({"constraints": [TABLE], "decisions": ["已核对"]})
    with pytest.raises(InferenceError, match="privacy"):
        transport.check_egress([dict(role="user", content=f"<handoff>{card}</handoff>\n<user_request>继续</user_request>")])


def test_code_and_title_return_three_distinct_verified_clauses(runtime):
    result = checked(runtime.registry, "lookup_normative_clauses",
                     query="JTG 5142-2019 公路沥青路面养护技术规范", top_k=3)
    rows = runtime.artifacts.read("test", result.artifact_id)
    assert result.metrics["verified_anchors"] == len(rows) == len({r["clause_id"] for r in rows}) == 3
    for row in rows:
        assert "JTG5142-2019" in _codes(row["standard_code"])
        assert row["review_status"] == "approved" and row["anchor_verified"]
        source = domain_search._index(False)[0][row["clause_id"]]
        assert domain_search.check_span(row["source_locator"], source["text"])
    preview = sanitize_receipt_for_egress(result).preview
    assert [r["clause_id"] for r in preview] == [r["clause_id"] for r in rows]


def test_forecast_summary_uses_metrics_and_first_page_without_inspection(tmp_path):
    reg = registry(tmp_path, "标准PCI\n" + "\n".join(
        f"G1,上行,1,{i*100},{i*100+100},{year},沥青,{94-i-(year-2024)}"
        for year in (2024, 2025) for i in range(14)))
    rt = AgentV6Runtime(reg.adapter, tmp_path / "summary", OfflineMockTransport())
    result = rt.run_turn("请汇总五年预测结果。")
    assert [r.artifact_kind for r in result.receipts] == ["readiness", "forecast"]
    forecast = result.receipts[-1]
    assert forecast.pagination.next_args and len(forecast.preview) < 14
    assert forecast.artifact_id in result.answer and "14/14" in result.answer and "70" in result.answer
    system = rt.transport.requests[0]["messages"][0]["content"]
    mission = system.split("<mission>")[1].split("</mission>")[0]
    summary, cursor, _ = mission.partition("pagination.next_args")
    assert cursor and all(field in summary for field in ("metrics", "preview", "artifact_id"))


def test_cross_artifact_evidence_survives_a_new_commission(runtime):
    first = runtime.run_turn("预测五年。", scope={"route": "G1", "as_of_year": 2025})
    forecast = first.receipts[-1].artifact_id
    short = checked(runtime.registry, "run_performance_forecast", scope={"route": "G1"}, horizon_years=1)
    ref = checked(runtime.registry, "lookup_normative_clauses", query="JTG 5142-2019", top_k=1)
    runtime.transport = OfflineMockTransport([
        calls(("new", "run_performance_forecast", {"horizon_years": 1})), finish("已核对。", "forecast"),
        calls(("trace", "trace_source_cells", {"artifact_id": forecast, "row_indices": [0]}),
              ("diff", "compare_scenarios_and_sensitivity", {"artifact_ids": [forecast, short.artifact_id]})),
        finish("已核验原格并对照情景及依据。", "cell_trace", "comparison", "normative_refs"),
    ])
    runtime.run_turn("预测一年。", scope={"year": 2024, "start_m": 0, "end_m": 100})
    result = runtime.run_turn("核验原来的第一段并对照情景及依据。")
    trace, diff = result.receipts
    assert trace.preview[0]["verified"] and diff.ok
    assert result.state.active_scope.horizon_years == 1
    ledger = {r.artifact_id: r for r in result.state.artifact_ledger}
    assert all(ledger[r.artifact_id].scope_match and ledger[r.artifact_id].deliverable for r in (trace, diff, ref))
    assert not ledger[forecast].deliverable and not result.gate_failures
    foreign = runtime.artifacts.meta("test", trace.artifact_id).model_copy(update={"data_version": "other"})
    with pytest.raises(ValueError, match="版本"):
        refresh(result.state, [foreign])


def test_inventory_and_measurements_ignore_only_irrelevant_constraints(runtime):
    for name in ("inspect_project_inventory", "query_measured_records"):
        checked(runtime.registry, name, scope={"route": "G1", "year": 2025})
    artifacts = runtime.artifacts.list("test")
    base = ScopeBinding(route="G1", year=2025, horizon_years=1, decay_model="markov",
                        strategy="economy", budget_yuan=500000)

    def matches(scope):
        runtime.state.active_scope = scope
        return [r.deliverable for r in refresh(runtime.state, artifacts).artifact_ledger]

    assert matches(base) == [True, True]
    assert matches(base.merge(metric="RQI")) == [True, False]
    assert matches(base.merge(as_of_year=2025)) == [True, False]
    assert matches(base.merge(year=2024)) == [False, False]
    assert matches(base.merge(route="G2")) == [False, False]


@pytest.mark.parametrize("all_segments", [None, True])
def test_exploratory_drilldown_preserves_project_inventory_and_grouped_query(runtime, all_segments):
    if all_segments:
        runtime.run_turn("盘点全部路段。")
    runtime.transport = OfflineMockTransport([
        calls(("inv", "inspect_project_inventory", {}), ("group", "query_measured_records", {"group_by": ["year"]})),
        calls(("detail", "query_measured_records", {"scope": {"route": "G1", "year": 2025}})),
        finish("项目清单和分年统计可查。", "inventory", "measured_query"),
        calls(("target", "query_measured_records", {"scope": {"route": "G1", "year": 2025}})),
        finish("指定明细可查。", "measured_query"),
    ])
    result = runtime.run_turn("请盘点全项目并给出分年统计。")
    scope = result.state.active_scope
    assert scope.route is scope.year is None and scope.all_segments is all_segments
    assert [r.deliverable for r in result.state.artifact_ledger[-3:]] == [True, True, False]
    assert not result.gate_failures and result.delivery_status == "complete"
    explicit = runtime.run_turn("查询 G1 的 2025 年实测。", required=["measured_query"])
    assert explicit.state.active_scope.route == "G1" and explicit.state.active_scope.year == 2025
    assert explicit.state.artifact_ledger[-1].deliverable


@pytest.mark.parametrize("required", ["forecast", "plan"])
def test_same_commission_companion_updates_only_its_own_constraints(runtime, required):
    jobs = {"forecast": ("f", "run_performance_forecast", {"horizon_years": 5}),
            "plan": ("p", "generate_maintenance_plan", {"library_years": 1})}
    other = "plan" if required == "forecast" else "forecast"
    runtime.transport = OfflineMockTransport([
        calls(jobs[other], jobs[required]), finish("两项研究成果可查。", "forecast", "plan"),
    ])
    result = runtime.run_turn("按当前委托计算。", scope={"route": "G1", "as_of_year": 2025}, required=[required])
    assert not result.gate_failures and result.delivery_status == "partial"
    assert result.state.active_scope == result.state.active_scopes[required]
    assert result.state.requested_horizon == (5 if required == "forecast" else 1)
    assert set(result.state.active_scopes) == {"forecast", "plan"}
    assert all(r.deliverable for r in result.state.artifact_ledger)
    _, tool, args = jobs[other]
    runtime.transport = OfflineMockTransport([
        calls(("narrow", tool, args | {"scope": {"start_m": 0, "end_m": 100}})),
        finish("沿用当前成果。", required),
    ])
    narrow = runtime.run_turn("核对局部情况。", required=[required])
    assert narrow.state.active_scopes[other].start_m is None
    assert not narrow.state.artifact_ledger[-1].deliverable


def test_readiness_l1_does_not_turn_forecast_into_plan_claim(runtime):
    def reply(messages, tools):
        if messages[-1]["role"] == "user":
            return calls(("r", "assess_planning_readiness", {}), ("f", "run_performance_forecast", {}))
        ids = [json.JSONDecoder().raw_decode(m["content"])[0]["artifact_id"] for m in messages if m["role"] == "tool"]
        return {"content": canonical(dict(answer="就绪度为 L1，五年预测覆盖 10 段。",
                                          deliverables=["readiness", "forecast"], artifact_ids=ids,
                                          horizon_years=5, plan_level="L1"))}

    runtime.transport = OfflineMockTransport(reply)
    result = runtime.run_turn("核对就绪度并预测五年。")
    assert result.state.required == ["forecast"] and not result.gate_failures
    assert result.delivery_status == "partial" and result.state.tool_calls == 2
    claim = json.loads(runtime.messages[-1]["content"])
    for level in ("L2", "L3"):
        assert runtime.gate.check(canonical(claim | {"plan_level": level}), result.state)[1]
    assert runtime.gate.check(canonical(claim | {"deliverables": ["plan"]}), result.state)[1]


def test_explicit_plan_still_requires_matching_level(runtime):
    meta = runtime.artifacts.put("test", turn=1, tool_name="generate_maintenance_plan", artifact_kind="plan",
        status="complete", knowledge_kind="decision_analysis", scope=runtime.state.active_scope,
        rows=[{"priority_rank": 1}], metrics={"plan_level": "L2", "horizon_years": 5},
        backend=runtime.registry.backend, **runtime.registry.binding)
    refresh(runtime.state, [meta])
    claim = dict(answer="候选方案可查。", artifact_ids=[meta.artifact_id], deliverables=["plan"])
    assert runtime.gate.check(canonical(claim | {"plan_level": "L1"}), runtime.state)[1]
    assert not runtime.gate.check(canonical(claim | {"plan_level": "L2"}), runtime.state)[1]
