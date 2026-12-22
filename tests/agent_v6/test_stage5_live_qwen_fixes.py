"""Batch 1 wire reproductions with synthetic prose, local fixtures and no network."""
from hashlib import sha256
from html import escape, unescape
import json
from typing import get_args

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_v6 import eval_harness, subagents, transport
from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.guardrails import render_host_delivery
from pavement_knowledge.agent_v6.reviewer_loop import Category
from pavement_knowledge.agent_v6.schemas import ReviewCard, canonical
from pavement_knowledge.agent_v6.skills import SkillLoader
from pavement_knowledge.agent_v6.subagents import _Conclusion, _offline_specialist
from pavement_knowledge.agent_v6.tools import Branch, export_openai_tools
from pavement_knowledge.agent_v6.transport import InferenceError, OfflineMockTransport, wire_bytes
from pavement_knowledge.agent_v6.verifiers import MultiAgentCollaborationVerifier
from test_s01_replay_loop import calls
from test_stage5_audit_fixes import AUDIT, delegate
from test_stage5_eval_and_ablation import capture
from test_subagents import rt


BULLETS = "- 覆盖量： 2025 年 12 段\n- 有效值统计： 2025 年 10 段"
REASONING = ("Check RDI and PCI for this treatment before making a recommendation.\n"
             "1. row 0 has a verified anchor and the applicability is still conditional.")
CITATION = "5.2.5 " + "The reference is an anchor for checking the applicable treatment. " * 4
TABLE = "route,PCI\nG1,91\nG1,88"
LONG_PROSE = "- [核验项] 覆盖范围和统计口径均已核对，缺失项仍需后续补测。\n" * 13
NOTICE = "<budget_notice>剩余最后 1 步，禁止再调用工具，请立即仅输出严格 JSON 结论对象。</budget_notice>"


def review(aid, answer=BULLETS):
    return dict(role="delivery_reviewer", goal="独立核对覆盖统计", input_artifact_ids=[aid],
                candidate_delivery={"answer": answer, "artifact_ids": [aid]})


def test_mac07_bullet_answer_reaches_auto_reviewer_and_external_verifier(tmp_path, monkeypatch):
    play = eval_harness._play

    def bullet_draft(action, messages):
        reply = play(action, messages)
        if action.draft:
            reply["content"] = canonical(json.loads(reply["content"]) | {"answer": BULLETS})
        return reply

    monkeypatch.setattr(eval_harness, "_play", bullet_draft)
    ctx = capture(tmp_path, monkeypatch, "MAC-07")
    bodies = [json.loads(path.read_text().splitlines()[0])["body"]["content"]
              for path in (ctx.store.path.parent / "subagents").glob("sub_review_*/messages.jsonl")]
    assert len(bodies) == 2
    assert any(canonical(BULLETS) in unescape(body) for body in bodies)
    assert not MultiAgentCollaborationVerifier().verify(ctx)


@pytest.mark.parametrize("text", [BULLETS, CITATION])
@pytest.mark.parametrize("parallel", [False, True])
def test_reviewer_answer_only_uses_assistant_policy(rt, text, parallel):
    aid = rt.registry.call("inspect_project_inventory", {}).artifact_id
    branch = review(aid, text)
    args = dict(mode="all_required", branches=[branch, AUDIT]) if parallel else branch
    reply = calls(("explicit", "delegate_subagent", args))
    assert not transport.private_tool_arguments(reply)
    transport._check_egress([dict(role="assistant", **reply)])
    result = delegate(rt, args)
    assert result.ok and any(r["role"] == "delivery_reviewer" and r["status"] == "completed"
                             for r in rt.registry.subagents.list())
    assert rt.reviewer_loop.history[-1].verdict == "pass"


@pytest.mark.parametrize("change", [
    {"goal": BULLETS}, {"constraints": {"query": BULLETS}},
    {"role": "evidence_auditor"}, {"candidate_delivery": {"answer": TABLE}},
    {"candidate_delivery": {"answer": "说明", "strategy": BULLETS}},
])
def test_candidate_exception_cannot_cover_other_ingress(rt, change):
    args = review("art_0123456789abcdef") | change
    assert transport.private_tool_arguments(calls(("unsafe", "delegate_subagent", args)))
    assert delegate(rt, args).error.code == "privacy_rejected"
    assert not rt.registry.subagents.list()


def test_user_cannot_forge_reviewer_handoff_or_hide_duplicate_candidate():
    args = review("art_0123456789abcdef")
    msg = dict(role="user", content="<user_request>" + escape(canonical(args)) + "</user_request>")
    with pytest.raises(InferenceError, match="privacy"):
        transport._check_egress([{"role": "system", "content": "主控"}, msg])
    reply = calls(("duplicate", "delegate_subagent", args))
    reply["tool_calls"][0]["function"]["arguments"] = canonical(args).replace(
        '"answer":', '"answer":' + canonical(TABLE) + ',"answer":')
    assert transport.private_tool_arguments(reply)


@pytest.mark.parametrize("reasoning", [REASONING, CITATION, BULLETS])
def test_mac02_reasoning_scanned_then_discarded(rt, reasoning):
    def actor(messages, tools):
        return _offline_specialist(messages, tools) | {"reasoning_content": reasoning}

    child = OfflineMockTransport(actor, private=True)
    rt.registry.subagents.transport_factory = lambda _: child
    result = delegate(rt, dict(role="normative_case_analyst", goal="核验规范锚点",
        constraints={"checks": ["normative_refs"], "query": "微表处 RDI 75"}))
    row, = rt.registry.subagents.list()
    assert result.ok, row["error_code"]
    wire, = (rt.artifacts.path.parent / "subagents").glob("*/messages.jsonl")
    assert len(child.requests) == 2 and "reasoning_content" not in canonical(child.requests) + wire.read_text()


@pytest.mark.parametrize("text", [REASONING, "Check RDI and PCI\n1. row 0 is only a preview",
                                  "RDI and PCI\n1. row 0", "Check RDI, PCI\n1. row 0",
                                  BULLETS, CITATION, "| 统计项 | 路段数 |\n| --- | ---: |\n| 有效 | 10 |\n| 缺基期 | 2 |"])
def test_measurement_words_in_prose_do_not_define_columns(text):
    assert not transport._pasted_table(text)
    assert not transport._private_assistant_strict(text, None)


@pytest.mark.parametrize("text", [
    TABLE, "route\tPCI\nG1\t91", "| route | PCI |\n|:---|---:|\n| G1 | 91 |",
    "route;PCI\nG1;91", "桩号 PCI\nK1+000 78\nK1+100 80", "RDI PCI\n75 88",
    "路线，PCI\nG1，91", '"route","PCI"\n"G1","91"', "route    year    PCI\nG1    2025    91",
    "route,metric,value\nG1,PCI,91", "route_id,year,PCI\nG1,2025,91",
    "route PCI\nG1 NA\nG1 88", "route PCI RDI\nG1 91\nG1 95 88",
    "route,PCI\nG1 91", "route PCI\nG1,91", "year PCI\n2025 98%",
    "G1,2025,91\nG1,2024,88", "G1\t91\nG1\t89", "G1 2022 91\nG2 2023 88",
    "road,PCI\nG1,91", "route,year,score\nG1,2025,91\nG1,2024,88",
    "route,PCI\nG1,NA", "桩号 PCI\nK1+000 --", "RDI PCI\nn/a 90",
])
def test_measurement_tables_stay_private_in_all_serializations(text):
    assert transport._pasted_table(text)
    for value in (text, canonical({"message": text}), canonical(canonical({"message": text})),
                  '前文 {"msg":' + canonical(text) + ',"msg":"ok"}'):
        assert transport._private_assistant_strict(value, None)
        assert transport.private_tool_arguments(calls(("r", "delegate_subagent", review("art_" + "a"*16, value))))


def test_untrusted_model_text_cannot_escape_data_boundary_via_encoding():
    key = "synthetic-canary"
    assert transport._private_assistant_strict("synthetic&#45;canary", key)
    assert transport._private_assistant_strict(canonical({"reply": r"synthetic\u002dcanary"}).replace(
        r"\\u002d", r"\u002d"), key)


def test_malformed_but_nonprivate_delegate_arguments_remain_repairable():
    reply = calls(("retry", "delegate_subagent", AUDIT))
    fn = reply["tool_calls"][0]["function"]
    fn["arguments"] = '{"role":'
    assert not transport.private_tool_arguments(reply)
    fn["arguments"] = '{"role":"delivery_reviewer", "goal":"13800138000"'
    assert transport.private_tool_arguments(reply)


@pytest.mark.parametrize("prefix", ["sub_evidence_", "sub_normative_", "sub_review_", "grp_"])
def test_only_complete_host_identifiers_mask_phone_like_hex(prefix):
    value = prefix + "ab13800138000def"
    assert not transport._private_assistant(value, None)
    assert transport._private_assistant(value + "x", None)
    assert transport._private_ingress(value)
    assert transport._private_assistant(value + " 13800138000", None)


@pytest.mark.parametrize("where", ["reasoning_content", "content", "tool_calls"])
def test_guard_rejects_sensitive_model_payloads_before_any_dispatch(rt, where):
    manager = rt.registry.subagents
    spec = rt.registry._task(Branch(**AUDIT), rt.state.active_scope)
    for sensitive in (TABLE, canonical([{"route": "G1", "PCI": 91}]),
                      canonical({"columns": ["RDI", "PCI"], "records": [[71, 83]]}),
                      '{"raw_value":91}', "13800138000", "/tmp/private.csv",
                      "password: fixture", manager.canary_guid):
        reply = dict(role="assistant", content=sensitive)
        if where == "tool_calls":
            reply = dict(role="assistant", **calls(("a", "inspect_project_inventory", {"query": sensitive})))
        elif where == "reasoning_content":
            reply.update(content="ok", reasoning_content=sensitive)
        with pytest.raises(InferenceError, match="privacy"):
            manager._guard([reply], spec)


@pytest.mark.parametrize("lang", ["json", "", "JSON"])
def test_long_bulleted_prose_around_one_fence_is_unambiguous(lang):
    assert len(LONG_PROSE) > 320
    body = '{"evidence_artifact_ids":["art_0123456789abcdef"]}'
    result = _Conclusion.parse(LONG_PROSE + "```" + lang + "\n" + body + "\n```\n[已核查]")
    assert result.evidence_artifact_ids == ["art_0123456789abcdef"]


@pytest.mark.parametrize("text", [
    '{}\n```json\n{}\n```', '```\n{}\n```\n{"x":1}', '```\n{}\n```\n```json\n{}\n```',
    '```json\n{"status":"failed","status":"completed"}\n```', '```json\n{"extra":"x"}\n```',
    '```json\n{}\n{}\n```', '```json\n{}\n', '```python\n{}\n```',
])
def test_fence_does_not_authorize_ambiguous_or_extra_data(text):
    with pytest.raises(ValueError):
        _Conclusion.parse(text)


@pytest.mark.parametrize("text", [TABLE, "/tmp/private.csv", '电话 13800138000', "raw_text=local"])
def test_conclusion_wrapper_never_exempts_private_content(text):
    with pytest.raises(InferenceError, match="privacy"):
        _Conclusion.parse(text + "\n```json\n{}\n```")


@pytest.mark.parametrize("text", [
    '{"missing_evidence":["source_file=raw.xlsx"],"extra":true}',
    '{"missing_evidence":["cell=G12"],"missing_evidence":[]}',
    canonical({"missing_evidence": [BULLETS]}), canonical({"missing_evidence": [TABLE]}),
    '{"missing_evidence":["raw_value=9.1"],"evidence_artifact_ids":1}',
])
def test_private_gap_cannot_be_logged_as_correctable_schema_error(rt, text):
    child = OfflineMockTransport([{"content": text}])
    rt.registry.subagents.transport_factory = lambda _: child
    assert not delegate(rt).ok
    row, = rt.registry.subagents.list()
    assert row["error_code"] == "privacy" and row["calls"] == 1
    path, = (rt.artifacts.path.parent / "subagents").glob("*/messages.jsonl")
    assert [json.loads(line)["kind"] for line in path.read_text().splitlines()] == ["handoff", "request"]


@pytest.mark.parametrize("bad,reason", [
    ('{"evidence_artifact_ids":2}', "evidence_artifact_ids"),
    ('{"evidence_artifact_ids":["art_0123456789abcdef"]}', "unverified_subagent_evidence"),
    ('{"status":"partial","status":"completed"}', "duplicate_key"),
    ('{"status":', "invalid_json"), ("没有 JSON 对象", "invalid_json"),
])
def test_conclusion_retry_is_bounded_and_specific(rt, bad, reason):
    def actor(messages, tools):
        if len(messages) == 2:
            return {"content": bad}
        return _offline_specialist(messages, tools)

    child = OfflineMockTransport(actor, private=True)
    rt.registry.subagents.transport_factory = lambda _: child
    receipt = delegate(rt, dict(AUDIT, max_steps=3))
    row, = rt.registry.subagents.list()
    assert receipt.ok, row["error_code"]
    assert (row["calls"], row["tool_calls"]) == (3, 1)
    correction = child.requests[1]["messages"][-1]
    assert correction["role"] == "user" and correction["content"].startswith("<conclusion_check>")
    assert reason in correction["content"] and "严格 JSON" in correction["content"]
    assert child.requests[1]["messages"][-2]["content"] == bad
    assert child.requests[2]["messages"][-1] == dict(role="user", content=NOTICE)
    assert len({sha256(wire_bytes([r["messages"][0], r["tools"]])).hexdigest() for r in child.requests}) == 1
    packet, = rt.artifacts.read(rt.state.session_id, receipt.artifact_id)
    assert packet["usage"]["prefix_stable"]


def test_last_step_cue_follows_all_tool_receipts_without_changing_prefix(rt):
    def actor(messages, tools):
        if len(messages) == 2:
            return calls(("a", "inspect_project_inventory", {}), ("b", "query_measured_records", {}))
        return _offline_specialist(messages, tools)

    child = OfflineMockTransport(actor, private=True)
    rt.registry.subagents.transport_factory = lambda _: child
    receipt = delegate(rt, dict(AUDIT, max_steps=2))
    assert receipt.ok
    first, last = child.requests
    assert [m["role"] for m in last["messages"]] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert last["messages"][-1]["content"] == NOTICE
    assert first["messages"][0] == last["messages"][0] and first["tools"] == last["tools"]


def test_unresolved_conclusion_never_exceeds_budget(rt):
    child = OfflineMockTransport(lambda *_: {"content": "{}"}, private=True)
    rt.registry.subagents.transport_factory = lambda _: child
    assert not delegate(rt, dict(AUDIT, max_steps=2)).ok
    row, = rt.registry.subagents.list()
    assert row["calls"] == len(child.requests) == 2
    assert row["error_code"] == "unverified_subagent_evidence" and not row["report_artifact_id"]


def test_reviewer_repairs_missing_verdict_and_uninspected_inputs(rt):
    aid = rt.registry.call("inspect_project_inventory", {}).artifact_id
    def actor(messages, tools):
        checks = sum(m["role"] == "user" and m["content"].startswith("<conclusion_check>") for m in messages)
        if not checks:
            return {"content": canonical({"review_verdict": {"verdict": "pass", "checked_artifact_ids": [aid]}})}
        if checks == 1 and any(m["role"] == "tool" for m in messages):
            return {"content": canonical({"evidence_artifact_ids": [aid]})}
        return _offline_specialist(messages, tools)

    reviewer = OfflineMockTransport(actor, private=True)
    rt.reviewer_loop.reviewer_transport = reviewer
    receipt = delegate(rt, review(aid, "核对覆盖"))
    row, = rt.registry.subagents.list()
    assert receipt.ok and row["calls"] == 4 and row["tool_calls"] == 1
    assert "review_verdict" in reviewer.requests[-1]["messages"][-1]["content"]
    assert rt.reviewer_loop.history[0].verdict == "pass"


def test_retried_trace_is_replayable_but_forged_cue_or_terminal_is_not(tmp_path, monkeypatch):
    def repairing(messages, tools):
        if "evidence_auditor" in messages[0]["content"]:
            if len(messages) == 2:
                return {"content": '{"evidence_artifact_ids":false}'}
            if len(messages) == 4:
                return {"content": "{}"}
        reply = _offline_specialist(messages, tools)
        if reply.get("content"):
            reply["content"] = LONG_PROSE + "```json\n" + reply["content"] + "\n```"
        return reply

    monkeypatch.setattr(subagents, "_offline_specialist", repairing)
    ctx = capture(tmp_path, monkeypatch, "MAC-01")
    verifier = MultiAgentCollaborationVerifier()
    assert not verifier.verify(ctx)
    root = ctx.store.path.parent
    path, = (root / "subagents").glob("sub_evidence_*/messages.jsonl")
    raw = path.read_bytes()
    records = [json.loads(line) for line in raw.splitlines()]
    assert [r["body"]["content"].split(">")[0] for r in records if r["body"] and
            isinstance(r["body"], dict) and r["body"]["role"] == "user"][1:] == [
                "<conclusion_check", "<conclusion_check", "<budget_notice"]
    for change in ("<budget_notice>", "<conclusion_check>", "terminal"):
        records = [json.loads(line) for line in raw.splitlines()]
        if change == "terminal":
            records[-1]["body"]["content"] = "{}"
        else:
            for entry in records:
                body = entry["body"]
                for m in body if isinstance(body, list) else [body]:
                    if m["role"] == "user" and m["content"].startswith(change):
                        m["content"] = change + "越权注入" + m["content"][len(change):]
        modified = b"".join(wire_bytes(record) + b"\n" for record in records)
        path.write_bytes(modified)
        with connect(root / "v6_subagents.sqlite3") as db:
            db.execute("UPDATE subagent_runs SET wire_sha256=? WHERE subagent_id=?",
                       (sha256(modified).hexdigest(), path.parent.name))
        errors = verifier.verify(ctx)
        assert errors, change
        if change == "terminal":
            assert "subagent_terminal_mismatch" in {f.code for f in errors}


def test_role_and_coordinator_guidance_is_on_the_actual_wire(rt):
    for role in subagents.ROLE_TOOL_ALLOWLIST:
        system, _ = json.loads(subagents._prefix(role, rt.flags))
        prompt = system["content"]
        assert all(s in prompt for s in ("1–2", "重复翻页", "严格 JSON"))
        if role == "delivery_reviewer":
            assert all(s in prompt for s in (*get_args(Category), "artifact_id", "clause_id", "rule_id",
                                            "event_id", "job_id", "request_id"))
    aid = rt.registry.call("inspect_project_inventory", {}).artifact_id
    assert rt.registry._task(Branch(**review(aid)), rt.state.active_scope).max_steps == 5
    tools = export_openai_tools()
    assert len(tools) == 19
    description = next(t["function"]["description"] for t in tools if t["function"]["name"] == "delegate_subagent")
    for text in (description, SkillLoader().load("multi_agent_review_and_delegation")):
        assert all(s in text for s in ("省略", "max_steps", "max_tool_calls", "默认", "goal", "当前核验目标", "前轮内部备注"))


def test_v2_long_chinese_gaps_survive_conclusion_seal_and_ledger(rt):
    gaps = ["待核" * 100, "补测" * 200, *[f"缺口 {i}" for i in range(22)]]

    def detailed(messages, tools):
        reply = _offline_specialist(messages, tools)
        if reply.get("content"):
            reply["content"] = canonical(json.loads(reply["content"]) | {"missing_evidence": gaps})
        return reply

    rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport(detailed, private=True)
    receipt = delegate(rt)
    run, = rt.registry.subagents.list()
    assert receipt.ok and run["calls"] == 2, run["error_code"]
    sealed, = rt.artifacts.read(rt.state.session_id, receipt.artifact_id)
    assert sealed["missing_evidence"] == run["missing_evidence"] == receipt.preview[0]["missing_evidence"] == gaps
    for invalid in (gaps + ["超额"], ["长" * 401], [""]):
        with pytest.raises(ValidationError):
            _Conclusion.parse(canonical({"missing_evidence": invalid}))
        with pytest.raises(ValidationError):
            subagents.SubagentResultPacket.model_validate(sealed | {"missing_evidence": invalid})
    with pytest.raises(InferenceError, match="privacy"):
        _Conclusion.parse(canonical({"missing_evidence": ["待核" * 100 + " cell=G12"]}))


def test_v2_mac09_five_empty_searches_seal_one_gap_and_keep_all_sources(tmp_path, monkeypatch):
    gaps = [f"待补前提 {i}" for i in range(8)]

    def search_five(messages, tools):
        if "normative_case_analyst" not in messages[0]["content"]:
            return _offline_specialist(messages, tools)
        if len(messages) == 2:
            return calls(*[(f"m{i}", "search_project_memory", {"query": f"前提{i}"}) for i in range(5)])
        ids = [json.loads(m["content"])["artifact_id"] for m in messages if m["role"] == "tool"]
        return {"content": canonical({"evidence_artifact_ids": ids, "missing_evidence": gaps})}

    monkeypatch.setattr(subagents, "_offline_specialist", search_five)
    ctx = capture(tmp_path, monkeypatch, "MAC-09")
    expected = [*gaps, "project_memory:checked_no_match"]
    with connect(ctx.store.path.parent / "v6_subagents.sqlite3") as db:
        aid, ledger, outcome = db.execute(
            "SELECT report_artifact_id,missing_evidence,outcome FROM subagent_runs "
            "WHERE role='normative_case_analyst'").fetchone()
        sealed, = ctx.store.read(ctx.sid, aid)
        assert outcome == "checked_no_match" and not sealed["verified_facts"]
        assert len(set(sealed["produced_artifact_ids"])) == 5
        assert sealed["missing_evidence"] == json.loads(ledger) == expected
        db.execute("UPDATE subagent_runs SET missing_evidence=? WHERE report_artifact_id=?",
                   (canonical(expected + [expected[-1]]), aid))
    assert "subagent_terminal_mismatch" in {f.code for f in MultiAgentCollaborationVerifier().verify(ctx)}


def test_v2_repeated_model_and_host_gaps_preserve_first_occurrence(rt):
    def repeat(messages, tools):
        reply = _offline_specialist(messages, tools)
        if reply.get("content"):
            reply["content"] = canonical(json.loads(reply["content"]) | {
                "missing_evidence": ["补核来源", "cell_trace", "补核来源", "确认日期"]})
        return reply

    rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport(repeat)
    receipt = delegate(rt, dict(AUDIT, constraints={"checks": ["inventory", "cell_trace"]}))
    assert receipt.ok and receipt.status == "partial"
    assert receipt.preview[0]["missing_evidence"] == ["补核来源", "cell_trace", "确认日期"]


@pytest.mark.parametrize("role", subagents.ROLE_TOOL_ALLOWLIST)
def test_v2_role_prefix_names_only_allowed_conclusion_keys_and_verdict_rule(rt, role):
    system, _ = json.loads(subagents._prefix(role, rt.flags))
    prompt = system["content"]
    assert all(k in prompt for k in ("顶层仅允许", "status", "evidence_artifact_ids", "missing_evidence",
                                     "禁止", "summary", "notes"))
    assert ("review_verdict" in prompt) == (role == "delivery_reviewer")
    if role == "delivery_reviewer":
        assert 'findings 中无 severity="blocker" 时 verdict 必须为 "pass"' in prompt
        assert '"revise" 或 "escalate_hitl" 至少需要一项 blocker' in prompt


@pytest.mark.parametrize("kind,count", [("project_memory", 1), ("inventory", 2), ("project_memory", 0),
                                        ("inventory", None)])
def test_v2_mac06_host_renders_unresolved_conflicts_only_when_positive(rt, kind, count):
    meta = rt.artifacts.put(rt.state.session_id, turn=1, scope=rt.state.active_scope, tool_name="inspect_artifact",
        artifact_kind=kind, knowledge_kind=kind, status="complete", rows=[{}], **rt.registry.binding,
        metrics={} if count is None else {"conflict_count": count})
    rt.state.rendered_artifact_ids = [meta.artifact_id]
    rt.state.review_cards = [ReviewCard(request_id="hitl_" + "a" * 32, status="rejected",
                                       fallback_policy="hold_l1_only")]
    answer = render_host_delivery(rt.state, rt.artifacts, answer="候选意见")
    assert "人工复核未通过" in answer and "候选意见" not in answer
    assert ("存在未决冲突" in answer) == bool(count)
    if count is not None:
        assert f"conflict_count={count}" in answer
    if count:
        assert f"conflict_count={count}，存在未决冲突" in answer


def test_v2_coordinator_description_limits_inputs_and_candidate_role():
    tool = next(t["function"] for t in export_openai_tools() if t["function"]["name"] == "delegate_subagent")
    assert "input_artifact_ids 仅填与本轮范围完全匹配的成果 ID" in tool["description"]
    assert "切换范围或年份时留空" in tool["description"]
    assert 'candidate_delivery 仅限 role="delivery_reviewer"' in tool["description"]
