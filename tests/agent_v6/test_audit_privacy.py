"""Only derived observations cross the native transport boundary. No network is used."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_4.privacy import private_payload
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import ToolReceipt
from pavement_knowledge.agent_v6.transport import (
    DeepSeekTransport, Endpoint, InferenceError, IntranetQwenTransport, MODEL, _check_egress, qwen, wire_bytes,
)
from pavement_knowledge.knowledge_v4_1 import combinatorial_voi, network_adapter
from scripts.agent_v6.run_cli import _show
from test_aci_tools import checked, make_s03, make_workspace
from test_s01_replay_loop import calls, finish


@pytest.mark.parametrize("backend", ["qwen", "deepseek"])
def test_preflight_rejects_before_session_mutation_and_next_turn_recovers(tmp_path, monkeypatch, backend):
    root, state = tmp_path / "source", tmp_path / "state"
    data = DomainAdapter("s03", root, make_s03(root))
    secret = "local-placeholder-FOO"  # does not match a credential pattern
    sent = []

    def exchange(endpoint, body):
        sent.append(body)
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(finish_reason="stop", message={
            "role": "assistant", "content": "只读。"})]))

    def fake(messages, tools):
        sent.append(wire_bytes(messages))
        return {"role": "assistant", "content": "只读。"}

    monkeypatch.setattr(qwen, "_exchange", exchange)
    if backend == "qwen":
        model = IntranetQwenTransport(state, endpoint=Endpoint("test.invalid", 443, "10.0.0.1", secret))
    else:
        model = DeepSeekTransport(fake, secret=secret)
    rt = AgentV6Runtime(data, state, model)
    initial = wire_bytes(rt.messages)
    blocked = ["请核对 /private/tmp/local-only-sensitive.xlsx", "粘贴 " + secret, "password: never-store-this"]
    for text in blocked:
        result = rt.run_turn(text)
        assert result.delivery_status == "incomplete" and "privacy" in result.gate_failures
        assert wire_bytes(rt.messages) == initial and not sent
    assert not list(rt.sessions.wire())
    resumed = AgentV6Runtime(data, state, model)
    assert wire_bytes(resumed.messages) == initial
    assert resumed.run_turn("你能做什么？").delivery_status == "complete"
    assert len(sent) == 1
    for blob in [wire_bytes(resumed.sessions.trace()), *sent, *(p.read_bytes() for p in state.rglob("*") if p.is_file())]:
        assert all(fragment.encode() not in blob for fragment in ("local-only-sensitive", secret, "never-store-this"))


def test_private_receipts_keep_derived_views_and_cli_shows_verified_local_details(tmp_path, capsys):
    root = tmp_path / "s03"
    adapter = DomainAdapter("s03", root, make_s03(root))
    script = iter([calls(("inventory", "inspect_project_inventory", {}),
                         ("groups", "query_measured_records", {"group_by": ["year"]}),
                         ("raw", "query_measured_records", {"limit": 1}),
                         ("refs", "lookup_normative_clauses", {"query": "微表处", "top_k": 1})),
                   None, finish("核对结束。")])
    sent = []

    def fake(messages, tools):
        sent.append(messages)
        reply = next(script)
        if reply is None:
            grouped = next(m for m in messages if m.get("tool_call_id") == "groups")
            aid = json.loads(grouped["content"])["artifact_id"]
            reply = calls(("trace", "trace_source_cells", {"artifact_id": aid, "row_indices": [0]}))
        return {"role": "assistant", **reply}

    rt = AgentV6Runtime(adapter, tmp_path / "private", DeepSeekTransport(fake))
    result = rt.run_turn("核对检测数据与微表处依据。")
    assert len(sent) == 3 and result.delivery_status == "complete"
    views = {m["tool_call_id"]: json.JSONDecoder().raw_decode(m["content"])[0]
             for m in sent[-1] if m["role"] == "tool"}
    assert views["inventory"]["metrics"]["years"] == [2023, 2024, 2025]
    assert all("sheet" not in r and "file" not in r for r in views["inventory"]["preview"])
    grouped = views["groups"]["preview"]
    assert len(grouped) == 3 and {r["year"] for r in grouped} == {2023, 2024, 2025}
    assert all({"metric", "mean", "min", "max", "observed", "missing"} <= r.keys() for r in grouped)
    latest = next(r for r in grouped if r["year"] == 2025)
    assert latest["missing"] == 2 and latest["count"] == 10
    assert latest["state_counts"]["missing_not_tested"] == latest["state_counts"]["not_provided"] == 1
    assert views["raw"]["preview"] == [] and views["raw"]["metrics"]["record_count"] == 36
    anchor = views["refs"]["preview"][0]
    assert anchor["standard_code"] and anchor["clause_id"] and anchor["anchor_verified"]
    assert anchor["review_status"] == "approved" and "text" not in anchor
    assert all(r["verified"] and r["status"] == "verified" and r["index"] >= 0 for r in views["trace"]["preview"])
    assert views["trace"]["metrics"]["verified_count"] == 12
    assert not private_payload(views)
    for key in ("source_locator", "source_record_id", "fact_ids", "raw_value", "row_json", "sheet", "cell", "excerpt"):
        assert f'"{key}":' not in json.dumps(views)
    local = {r.artifact_kind: rt.artifacts.read("test", r.artifact_id) for r in result.receipts}
    assert "raw_value" in local["cell_trace"][0] and "text" in local["normative_refs"][0]
    _show(result.model_dump(mode="json"))
    output = capsys.readouterr().out
    assert str(grouped[0]["mean"]) in output and local["cell_trace"][0]["cell"] in output
    assert anchor["standard_code"] in output and "微表处" in output and "<untrusted_source" not in output


def test_workorders_keep_local_provenance_and_private_screening_stays_sendable(tmp_path, monkeypatch):
    root = tmp_path / "region"
    adapter = DomainAdapter("workspace", root, make_workspace(root))
    rt = AgentV6Runtime(adapter, tmp_path / "state", DeepSeekTransport())
    monkeypatch.setattr(network_adapter, "matrix_state", lambda *a: "yes")

    def solve(self, budget):
        sid = next(iter(self.units))
        return {"objective": 1, "spent_yuan": 20}, [{"segment_id": sid, "source_record_id": "local-id",
                 "package_id": "FWD", "metadata": {"source_locator": "/tmp/original", "raw_value": 88}}]

    monkeypatch.setattr(combinatorial_voi.PackagePlanner, "solve", solve)
    result = checked(rt.registry, "screen_treatments_and_voi", scope={"start_m": 0, "end_m": 100},
                     voi_budget_yuan=100)
    local = rt.artifacts.read("test", result.artifact_id)[0]["selected_packages"][0]
    assert local["source_record_id"] == "local-id" and local["metadata"]["raw_value"] == 88
    assert "source_record_id" not in result.model_dump_json()
    for kind in ("screening", "plan"):
        raw = result.model_copy(update={"artifact_kind": kind, "preview": [{"selected_packages": [local]}]})
        messages = ContextManager.observations([("order", raw)], rt.state, private=True)
        _check_egress(messages)
        assert "local-id" not in messages[0]["content"] and "FWD" in messages[0]["content"]
        assert "/tmp/" not in messages[0]["content"] and "raw_value" not in messages[0]["content"]


def test_private_egress_refuses_raw_rows_and_continuation_fragments(tmp_path):
    data = DomainAdapter("s03", tmp_path / "source", make_s03(tmp_path / "source"))
    rt = AgentV6Runtime(data, tmp_path / "state", DeepSeekTransport())
    for kind, row in (("measured_query", {"value": 88}), ("cell_trace", {"cell": "A1", "raw_value": 0}),
                      ("normative_refs", {"text": "local-only"}), ("plan", {"nested": {"row_json": "raw part"}})):
        receipt = ToolReceipt(ok=True, status="complete", tool_name="inspect_artifact", artifact_kind=kind,
                              summary="detail", preview=[row])
        with pytest.raises(InferenceError, match="privacy"):
            _check_egress(ContextManager.observations([("raw", receipt)], rt.state))
        safe = ContextManager.observations([("safe", receipt)], rt.state, private=True)
        _check_egress(safe)
        assert "raw part" not in safe[0]["content"]


def test_private_preflight_checks_status_and_rejects_sensitive_response_before_logging(tmp_path):
    with pytest.raises(InferenceError, match="privacy"):
        _check_egress([{"role": "user", "content":
                        "<user_request>盘点</user_request>\n<agent_status>route=/tmp/private.xlsx</agent_status>"}])
    root = tmp_path / "source"
    data = DomainAdapter("s03", root, make_s03(root))
    replies = iter([{"role": "assistant", "content": "仅本地 /tmp/rejected-reply.xlsx"},
                    {"role": "assistant", "content": "可用。"}])
    rt = AgentV6Runtime(data, tmp_path / "state", DeepSeekTransport(lambda *args: next(replies)))
    assert rt.run_turn("核对一下。").gate_failures == ["privacy"]
    assert rt.messages == [rt.context.system]
    assert rt.run_turn("能否继续？").answer == "可用。"
    assert b"rejected-reply" not in wire_bytes(rt.sessions.trace())
    assert b"rejected-reply" not in rt.sessions.path.read_bytes()
