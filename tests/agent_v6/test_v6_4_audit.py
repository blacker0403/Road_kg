"""Independent regressions for the V6.4 backend audit, using temporary projects only."""
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.guardrails import knowledge_matches, supported_mean_versions
from pavement_knowledge.agent_v6.knowledge_index import _measurement_table_mask, scrub_project_document_excerpt
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState, canonical
from pavement_knowledge.agent_v6.session_store import verify_trace
from pavement_knowledge.agent_v6.transport import (Endpoint, InferenceError, MODEL, OfflineMockTransport, qwen,
    sanitize_receipt_for_egress, wire_bytes)
from pavement_knowledge.agent_v6.verifiers import (ArtifactEvidenceVerifier, CausalBoundaryVerifier, ExactCopyChainVerifier,
    KnowledgeEvidenceVerifier, MultiAgentCollaborationVerifier,
    ProtocolAndCacheVerifier, ResponseFidelityVerifier, VerificationContext, source_hashes, verify_all)
from test_aci_tools import make_s03
from test_audit_facts import publish
from test_inquiry_and_params_fixes import cite_batch
from test_knowledge_index import sparse
from test_s01_replay_loop import calls, finish
from test_server_v6 import API, BASE, PROJECTS, chat, import_regional, new_session, ok, upload_material, workbench
from test_v6_4_improvements import INDICATORS, QUERY, _document, _qwen


@pytest.mark.parametrize("header,rows", [
    ("路线 | 桩号 | 裂缝面积（平方米）", ["广云 | K1+200 | 7.1", "广云 | K1+300 | 未测"]),
    ("车道 方向 弯沉(mm)", ["慢车道 上行 18.5", "快车道 下行 未提供"]),
    ("segment_id,section,depth_cm", ["北段,甲,3.1", "南段,乙,4.2"]),
    ("起点 终点 车辙深度", ["东侧 西侧 缺测", "中段 西侧 2"]),
    ("路段 | 截面 | 实测量（m²）", ["东侧 | 断面甲 | 2.5", "西侧 | 断面乙 | 3.2"]),
    ("路线 | 桩号 | 未知列", ["|---|---|---|", "广云 | K1+200 | 8.6", "广云 | K1+400 | 8.5"]),
    ("segment_id 观测项 新列", ["G42 试验甲 9.2", "G42 试验乙 8.1"]),
])
def test_non_score_engineering_tables_never_produce_excerpts(tmp_path, header, rows):
    lines = [header, *rows]
    assert _measurement_table_mask([{"text": t} for t in lines]) == [True] * len(lines)
    assert scrub_project_document_excerpt("\n".join(lines)) is None
    _document(tmp_path, [*lines, "已安排复查。"])
    result = sparse().search_project_documents(tmp_path, top_k=15)
    assert [r.get("safe_snippet") for r in result.rows] == [None] * len(lines) + ["已安排复查。"]


@pytest.mark.parametrize("parts", [
    ['{"columns":["segment_id","width_mm"],', '"rows":[["北段",8.7]]}'],
    ['{"columns":["路线","桩号","未知列"],', '"rows":[["G80","K0+100",7]]}'],
    ['[["路线","桩号","未知列"],', '["广云","K0+100",7]]'],
    ['[{"路线":"G80","桩号":"K0+100",', '"未命名观测值":7}]'],
])
def test_non_score_columnar_json_is_also_masked_across_chunks(parts):
    assert _measurement_table_mask([{"text": t} for t in parts]) == [True, True]
    assert scrub_project_document_excerpt("".join(parts)) is None


def test_non_location_json_cost_rows_do_not_become_survey_measurements():
    text = '[["代号","候选工作","可支配经费"],["A1","复查",200]]'
    assert _measurement_table_mask([{"text": text}]) == [False]
    assert scrub_project_document_excerpt(text) == text


@pytest.mark.parametrize("record", ["广云 | K1+200 | 7.1", "K1+200 上行 7.1", "G80,北段,8.6"])
def test_isolated_location_and_measurement_row_cannot_reenter_through_wire(record):
    assert scrub_project_document_excerpt(record) is None
    assert scrub_project_document_excerpt("巡查工单，K1+200 处有坑槽。") == "巡查工单，K1+200 处有坑槽。"


@pytest.mark.parametrize("header,body", [
    ("方案 | 首年支出 | 后续支出", "封层 | 50 | 10"),
    ("代号 | 候选工作 | 资源·可支配经费", "A1 | 桥面复查 | 200"),
    ("措施 | 参考单价（元/平方米） | 厚度（cm）", "微表处 | 32 | 1.0"),
])
def test_non_location_cost_and_workorder_tables_remain_readable(tmp_path, header, body):
    _document(tmp_path, [header, body], filename="养护措施费用.docx")
    result = sparse().search_project_documents(tmp_path)
    assert [row["safe_snippet"] for row in result.rows] == [header, body]


def test_cutoff_covers_every_document_that_participated_in_ranking(tmp_path):
    _document(tmp_path, ["边沟复查工单"], filename="甲.md", available=2024)
    _document(tmp_path, ["其他材料"], filename="乙.md", available=2026)
    search = sparse().search_project_documents
    result = search(tmp_path, query="边沟复查工单", top_k=1)
    assert len(result.rows) == 1 and result.rows[0]["available_year"] == 2024
    assert result.metrics["eligible_count"] == 2
    assert result.metrics["max_doc_year"] == 2026
    meta = SimpleNamespace(artifact_kind="project_documents", key_metrics=result.metrics, scope_summary={}, row_count=1)
    assert not knowledge_matches(meta, ScopeBinding(as_of_year=2025))
    assert knowledge_matches(meta, ScopeBinding(as_of_year=2026))
    assert search(tmp_path, top_k=1, list_only=True).metrics["max_doc_year"] == 2026
    backtest = search(tmp_path, query="边沟复查工单", as_of_year=2025, top_k=1)
    assert backtest.metrics["eligible_count"] == 1 and backtest.metrics["max_doc_year"] == 2024


def _document_model(monkeypatch, *, quote=False):
    sent = []
    replies = iter([calls(("doc", "search_project_documents", {})),
                    finish("已核对项目工单。", "project_documents"), finish("可以继续分析。")])

    def exchange(endpoint, body):
        sent.append(json.loads(body)["messages"])
        msg = {"role": "assistant", **next(replies)}
        if len(sent) == 2:
            receipt, _ = json.JSONDecoder().raw_decode(sent[-1][-1]["content"])
            answer = "已核对项目工单。"
            if quote:
                answer += "，".join(r["safe_snippet"] for r in receipt["preview"])
                msg["reasoning_content"] = answer
            msg["content"] = canonical({"answer": answer, "deliverables": ["project_documents"],
                                        "artifact_ids": [receipt["artifact_id"]]})
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(
            message=msg, finish_reason="tool_calls" if msg.get("tool_calls") else "stop")]))

    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("mock.invalid", 443, "10.0.0.1", "fixture-secret"))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    return sent


@pytest.mark.parametrize("withdraw,quote", [(True, False), (False, True), (True, True)])
def test_workbench_rechecks_document_liveness_without_rewriting_audit(tmp_path, monkeypatch, withdraw, quote):
    sent = _document_model(monkeypatch, quote=quote)
    marker = "北桥工单已复核裂缝"
    with TestClient(workbench(tmp_path)) as client:
        client.headers["X-V6-Host-Token"] = ok(client.get(API + "/health"))["host_token"]
        project, _ = import_regional(client)
        pid = project["project_id"]
        url = f"{PROJECTS}/{pid}/materials"
        doc = ok(upload_material(client, url, "北桥.md", marker.encode(), note=""))
        ok(upload_material(client, url, "南桥.md", "南桥工单已清扫".encode(), note=""))
        sid = new_session(client, mode="qwen", project=pid)
        assert chat(client, sid, "核对项目工单。")["turn"]["delivery_status"] == "complete"
        before = ok(client.get(f"{BASE}/{sid}/export_trace"))
        assert marker in str(sent[-1]) and "南桥工单已清扫" in str(sent[-1])
        if withdraw:
            ok(client.post(f"{url}/{doc['id']}/active", json={"active": False}))
        assert chat(client, sid, "能继续分析吗？")["turn"]["delivery_status"] == "complete"
        after = ok(client.get(f"{BASE}/{sid}/export_trace"))
    assert len(sent) == 3 and "南桥工单已清扫" in str(sent[2])
    assert (marker in str(sent[2])) is not withdraw
    verify_trace(after)
    assert after["wire"][:len(before["wire"])] == before["wire"]
    assert marker in str(before["wire"]) and (marker in str(after["wire"][-2])) is not withdraw
    ctx = VerificationContext(ArtifactStore(tmp_path / "state"), after, {}, tmp_path / "projects", {},
                              {1: {"kind": "project_documents", "copy": ["artifact_id"]}, 2: {}})
    assert not ProtocolAndCacheVerifier().verify(ctx)
    assert not ExactCopyChainVerifier().verify(ctx)


def test_bound_intranet_transport_refuses_replay_after_material_disappears(tmp_path, monkeypatch):
    sent = _document_model(monkeypatch)
    root = tmp_path / "source"
    adapter = DomainAdapter("s03", root, make_s03(root))
    _document(adapter.materials_project_dir(), ["东侧新增工单"])
    transport = _qwen(tmp_path / "state", allow_intranet_document_excerpts=True)
    rt = AgentV6Runtime(adapter, tmp_path / "state", transport, flags=sparse().flags)
    try:
        assert rt.run_turn("核对资料", required=[]).delivery_status == "complete"
        original = sent[-1]
        assert "东侧新增工单" in str(original)
        transport.check_egress(original)
        next(adapter.materials_project_dir().glob("materials/*/item.json")).unlink()
        with pytest.raises(InferenceError, match="privacy"):
            transport.check_egress(original)
        assert rt.run_turn("能继续吗", required=[]).delivery_status == "complete"
        assert "东侧新增工单" not in str(sent[-1])
    finally:
        rt.close()


@pytest.fixture
def measured(tmp_path):
    root = tmp_path / "source"
    pid = publish(root, "标准PCI,PQI,评分版本,资料实际可用时间\n"
                  "G1,上行,1,0,100,2024,沥青,90,96,A,2024\n"
                  "G1,上行,1,100,300,2024,沥青,70,85,B,2024\n"
                  "G1,上行,1,0,100,2025,沥青,66,99,A,2025")
    return DomainAdapter("s03", root, pid)


@pytest.mark.parametrize("gated", [True, False])
def test_required_pci_cannot_be_satisfied_by_only_pqi(measured, tmp_path, gated):
    args = {"metrics": ["PCI", "PQI"], "min_value": 80}
    model = OfflineMockTransport([calls(("query", QUERY, args)), finish("已统计。", "measured_query")])
    rt = AgentV6Runtime(measured, tmp_path / "state", model, max_steps=2,
                        flags=FeatureFlags(enable_completion_gate=gated))
    try:
        result = rt.run_turn("统计 PCI。", scope={"year": 2025, "metric": "PCI"}, required=["measured_query"])
        meta = rt.registry._meta(result.receipts[0].artifact_id)
        assert meta.row_count == 1 and meta.key_metrics["by_metric"]["PCI"]["total"] == 0
        assert meta.key_metrics["by_metric"]["PQI"]["total"] == 1
        if gated:
            assert result.delivery_status == "incomplete" and result.gate_codes == ["missing_artifact"]
            assert result.state.missing_deliverables == ["measured_query"]
            assert not result.state.artifact_ledger[0].deliverable
            result.state.artifact_ledger[0].deliverable = True  # Even a stale ledger cannot authorize it.
            reply = finish("已统计。", "measured_query")["content"]
            assert rt.gate.evaluate(reply, result.state)[3] == "missing_artifact"
        else:
            assert result.delivery_status == "complete"
            ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, tmp_path / "source", {}, {1: {}})
            assert "false_completion" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}
    finally:
        rt.close()


@pytest.mark.parametrize("group_by", [[], ["year"]])
def test_multi_indicator_length_counts_physical_survey_grains_once(measured, tmp_path, group_by, monkeypatch):
    args = {"metrics": ["PCI", "PQI"], "group_by": group_by}
    single = measured.execute(QUERY, args, {"year": 2025})
    assert single.metrics["total_length_km"] == .1
    assert {"length_covered_count", "effective_length_m", "effective_length_km"}.isdisjoint(single.metrics)
    for m in ("PCI", "PQI"):
        assert single.metrics["by_metric"][m]["effective_length_m"] == 100
    root = tmp_path / "source"
    before = source_hashes(root)
    rt = AgentV6Runtime(measured, tmp_path / "state", cite_batch(("both", QUERY, args)))
    try:
        result = rt.run_turn("核对覆盖。", required=["measured_query"])
        assert result.delivery_status == "complete"
        meta = rt.registry._meta(result.receipts[0].artifact_id)
        assert meta.key_metrics["total_length_km"] == .4  # The same segment in another year is another survey.
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, root, before, {1: {}})
        assert not verify_all(ctx)
        monkeypatch.setattr(ctx, "metas", lambda: [meta])
        meta.key_metrics["total_length_km"] = .8
        assert ArtifactEvidenceVerifier().verify(ctx)
        meta.key_metrics["total_length_km"] = .4
        meta.key_metrics["effective_length_m"] = 400
        assert ArtifactEvidenceVerifier().verify(ctx)
    finally:
        rt.close()


@pytest.mark.parametrize("metrics", [["PCI"], ["PCI", "PQI"], ["PQI", "PCI"]])
@pytest.mark.parametrize("single_version", [True, False])
def test_score_version_means_are_bound_to_the_requested_indicator(measured, tmp_path, metrics, single_version):
    args = {"metrics": metrics, "group_by": ["year"]}
    if metrics[0] != "PCI":
        # A valid multi-indicator read can name a different primary column than the commission.
        args["scope"] = {"metric": metrics[0]}
    if single_version:
        args["min_value"] = 88
    model = cite_batch(("measure", QUERY, args), answer="A 均值 90。", score_version_means={"A": 90.})
    rt = AgentV6Runtime(measured, tmp_path / "state", model, max_steps=2)
    try:
        result = rt.run_turn("核对 PCI。", required=["measured_query"], scope={"metric": "PCI", "year": 2024})
        assert result.delivery_status == "complete" and not result.gate_failures
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {"version_means": {"A": 90.}}, tmp_path / "source", {},
                                  {1: {"kind": "measured_query", "version_means": {"A": 90.}}})
        assert not ResponseFidelityVerifier().verify(ctx)
        assert not CausalBoundaryVerifier().verify(ctx)
        ctx.truth["version_means"] = {"A": 96.}
        assert CausalBoundaryVerifier().verify(ctx)
        response = ctx.responses(1)[-1]["body"]
        claim = json.loads(response["content"])
        response["content"] = canonical(claim | {"score_version_means": {"A": 96.}})
        assert rt.gate.evaluate(response["content"], result.state)[3] == "missing_artifact"
        ctx.expectations[1] = {}
        assert "unsupported_claim" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}
        if len(metrics) > 1:
            response["content"] = canonical(claim | {"score_version_means": {"PCI:A": 90., "PQI:A": 96.}})
            assert not rt.gate.evaluate(response["content"], result.state)[1]
            assert not ResponseFidelityVerifier().verify(ctx)
    finally:
        rt.close()


def _many_scores(tmp_path, count):
    root = tmp_path / "source"
    pid = publish(root, "标准PCI,PQI,RQI,RDI,SRI,PBI,PWI,PSSI,评分版本\n" + "\n".join(
        f"G1,上行,1,{i*100},{(i+1)*100},2024,沥青,{90-i},{95-i},75,85,65,70,80,88,{chr(65+i)}"
        for i in range(count)))
    return DomainAdapter("s03", root, pid)


@pytest.mark.parametrize("group_by", [[], ["year"]])
def test_truncated_metric_summaries_can_be_recovered_by_inspection(tmp_path, group_by):
    adapter = _many_scores(tmp_path, 2)
    root = tmp_path / "source"
    before = source_hashes(root)

    def script(messages, tools):
        if messages[-1]["role"] == "user":
            return calls(("all", QUERY, {"metrics": INDICATORS, "group_by": group_by}))
        item, _ = json.JSONDecoder().raw_decode(messages[-1]["content"])
        if item["tool_name"] == QUERY:
            return calls(("one", "inspect_artifact", {"artifact_id": item["artifact_id"], "filters": {"metric": "PCI"}}))
        return {"content": canonical(dict(answer="已核对 PCI。", artifact_ids=[item["artifact_id"]],
                                          deliverables=["measured_query"]))}

    rt = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(script, private=True))
    try:
        result = rt.run_turn("核对分版实测。", required=["measured_query"])
        assert result.delivery_status == "complete"
        query, page = result.receipts
        for r in [query, page]:
            assert len(r.model_dump_json().encode()) <= 2500
            assert r.ok and r.artifact_id == query.artifact_id
        assert "by_score_version" not in query.metrics["by_metric"]["PCI"]
        assert "metrics_summary_truncated" in {issue.code for issue in sanitize_receipt_for_egress(query).issues}
        view = sanitize_receipt_for_egress(page)
        assert view.metrics["metrics"] == ["PCI"] and set(view.metrics["by_metric"]) == {"PCI"}
        versions = view.metrics["by_metric"]["PCI"]["by_score_version"]
        assert set(versions) == {"A", "B"} and view.metrics["record_count"] == 2
        for v, expected in (("A", 90), ("B", 89)):
            assert versions[v]["mean"] == versions[v]["median"] == versions[v]["weighted_mean"] == expected
            assert versions[v]["effective_length_km"] == .1
        assert all(row["metric"] == "PCI" for row in page.preview)
        assert not any(i.code == "metrics_summary_truncated" for i in view.issues)
        assert len(rt.registry._meta(query.artifact_id).key_metrics["by_metric"]) == 8
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, root, before, {1: {}})
        assert not verify_all(ctx)
        initial = ctx.trace["turns"][0]["receipts"][0]
        issues, initial["issues"] = initial["issues"], []
        assert ArtifactEvidenceVerifier().verify(ctx)  # A lossy view must advertise its truncation.
        initial["issues"] = issues
        ctx.trace["turns"][0]["receipts"][1]["metrics"]["by_metric"]["PCI"]["by_score_version"]["A"]["mean"] = 95
        assert ArtifactEvidenceVerifier().verify(ctx)
    finally:
        rt.close()


def test_filtered_metric_can_page_through_more_versions_than_fit_in_one_receipt(tmp_path):
    rt = AgentV6Runtime(_many_scores(tmp_path, 18), tmp_path / "state", OfflineMockTransport())
    try:
        query = rt.registry.call(QUERY, {"metrics": INDICATORS})
        args = dict(artifact_id=query.artifact_id, filters={"metric": "PQI"})
        found = {}
        for _ in range(20):
            page = rt.registry.call("inspect_artifact", args)
            assert page.ok and len(page.model_dump_json().encode()) <= 2500
            view = sanitize_receipt_for_egress(page)
            assert set(view.metrics["by_metric"]) == {"PQI"}
            stats = view.metrics["by_metric"]["PQI"]["by_score_version"]
            found.update({v: item["weighted_mean"] for v, item in stats.items()})
            if not page.pagination.next_args:
                break
            args = page.pagination.next_args
            assert args["filters"] == {"metric": "PQI"}
        assert found == {chr(65 + i): 95 - i for i in range(18)}
    finally:
        rt.close()


def test_subagent_measurements_are_verified_from_their_own_tool_calls(measured, tmp_path):
    root = tmp_path / "source"
    before = source_hashes(root)
    task = dict(role="evidence_auditor", goal="核对分组实测。", constraints={"checks": ["measured_query"]})
    parent = OfflineMockTransport([calls(("delegate", "delegate_subagent", task)),
                                   finish("已核对实测。", "subagent_report")], private=True)

    def child(messages, tools):
        if messages[-1]["role"] == "user":
            return calls(("first", QUERY, {"metrics": ["PQI", "PCI"], "min_value": 80, "group_by": ["year"]}),
                         ("second", QUERY, {"metrics": ["PCI", "PQI"], "min_value": None, "max_value": 80}))
        ids = [json.loads(m["content"])["artifact_id"] for m in messages if m["role"] == "tool"]
        return {"content": canonical({"evidence_artifact_ids": ids})}

    rt = AgentV6Runtime(measured, tmp_path / "state", parent,
                        subagent_transport_factory=lambda spec: OfflineMockTransport(child, private=True))
    try:
        result = rt.run_turn("核对实测。", required=["subagent_report"], scope={"metric": "PCI"})
        assert result.delivery_status == "complete", (result.receipts, result.gate_failures)
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, root, before, {1: {}})
        queries = [m for m in ctx.metas() if m.artifact_kind == "measured_query"]
        assert len(queries) == 2
        assert {m.key_metrics["record_count"] for m in queries} == {2, 4}
        assert not ArtifactEvidenceVerifier().verify(ctx)
        assert not verify_all(ctx)
        sid = queries[0].key_metrics["subagent_id"]
        wire = tmp_path / "state" / "subagents" / sid / "messages.jsonl"
        raw = wire.read_bytes()
        wire.write_bytes(raw.replace(b"min_value", b"max_value"))
        assert ArtifactEvidenceVerifier().verify(ctx)
    finally:
        rt.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_closed_scenario_custom_version_is_bound_on_user_and_tool_messages(tmp_path, enabled):
    adapter = DomainAdapter.closed_scenario(data_version="exam_2")
    transport = OfflineMockTransport([calls(("inventory", "inspect_project_inventory", {})), finish("按题设计算。")])
    rt = AgentV6Runtime(adapter, tmp_path / "state", transport, flags=FeatureFlags(enable_status_bar=enabled))
    try:
        turn = rt.run_turn("按题设计算。")
        assert turn.delivery_status == "complete"
        assert len(transport.requests) == 2
        for request in transport.requests:
            message = request["messages"][-1]["content"]
            assert ("<agent_status>" in message) == ("SCENARIO" in message) == enabled
        assert turn.state.backend == "closed_scenario"
    finally:
        rt.close()


def test_matching_version_label_alone_cannot_activate_scenario(measured, tmp_path):
    from pavement_knowledge.agent_v6.status_bar import render_status
    rt = AgentV6Runtime(measured, tmp_path / "state", OfflineMockTransport())
    try:
        unrelated = rt.state.model_copy(update={"data_version": "closed_scenario_v1"})
        assert "SCENARIO" not in render_status(unrelated)
    finally:
        rt.close()


@pytest.mark.parametrize("change", ["prompt", "tool"])
def test_workbench_old_prefix_is_browse_only_before_runtime_initialization(tmp_path, monkeypatch, change):
    from pavement_knowledge.agent_v6 import feature_flags, tools
    from pavement_knowledge.agent_v6.context_manager import ContextManager

    current = ContextManager().prefix_sha256
    with monkeypatch.context() as old:
        if change == "prompt":
            directory = tmp_path / "previous-release"
            directory.mkdir()
            (directory / "system_prompt.md").write_text("旧版只读研究助手。")
            old.setattr(feature_flags, "CONFIG_DIR", directory)
        else:
            export = tools.export_openai_tools

            def older_tools(flags=None):
                items = export(flags)
                items[0]["function"]["description"] = "上一版盘点说明"
                return items

            old.setattr(tools, "export_openai_tools", older_tools)
        with TestClient(workbench(tmp_path)) as client:
            ok(client.get(API + "/health"))
            project, _ = import_regional(client)
            pid = project["project_id"]
            blank, used = (new_session(client, project=pid) for _ in range(2))
            first = chat(client, used, "盘点当前资料。")["turn"]
            old_trace = ok(client.get(f"{BASE}/{used}/export_trace"))
            assert old_trace["prefix_sha256"] != current

    reason = "系统提示或工具契约已升级，本会话仅供查阅。请新建会话继续分析。"
    with TestClient(workbench(tmp_path)) as client:
        ok(client.get(API + "/health"))
        for sid in (blank, used):
            url = f"{BASE}/{sid}"
            history = ok(client.get(url))
            assert history["read_only"] and history["read_only_reason"] == reason
            assert history["turns"] == ([first] if sid == used else [])
            blocked = client.post(url + "/chat", json={"message": "再查一次。"})
            assert blocked.status_code == 409 and reason in blocked.text
            assert not client.app.state.runtimes
        trace = ok(client.get(f"{BASE}/{used}/export_trace"))
        assert trace == old_trace
        verify_trace(trace)
        fresh = new_session(client, project=pid)
        assert not ok(client.get(f"{BASE}/{fresh}"))["read_only"]
        assert chat(client, fresh, "盘点当前资料。")["turn"]["delivery_status"] == "complete"


def test_legacy_session_state_round_trips_without_inventing_a_backend():
    old = SessionState(session_id="old", project_id="p", data_version="v1", parameter_version="v2").model_dump()
    old.pop("backend", None)
    assert SessionState.model_validate(old).model_dump() == old


def test_mean_support_retains_the_three_argument_single_metric_contract():
    meta = SimpleNamespace(artifact_kind="measured_query", scope_summary={"metric": "PCI"},
                           key_metrics={"count": 1, "mean": 90.})
    rows = [{"metric": "PCI", "score_version": "A"}]
    assert supported_mean_versions({"A": 90.}, meta, rows) == {"A"}


@pytest.mark.parametrize("header,row", [
    ("路线名称 | 检测车道 | 结构厚度(cm)", "广云 | 右车道 | 43.6"),
    ("路段 | 方向 | IRI", "广云 | 上行 | 未提供"),
    ("公路名称,路幅,RD", "广云,右幅,待复测"),
    ("道路编号 | 检测方向 | 未命名列", "广云 | 右幅 | 43.6"),
    ("单元编号\t自定义读数（kPa）", "南段\t未检测"),
    ("桥隧名称 采集值", "东桥 33"),
    ("车道号 | 记录项 | 读数", "右幅 | 缺测 | 8.3"),
])
def test_engineering_aliases_and_numeric_location_tables(tmp_path, header, row):
    lines = [header, row]
    assert _measurement_table_mask([{"text": v} for v in lines]) == [True, True]
    assert scrub_project_document_excerpt("\n".join(lines)) is None
    _document(tmp_path, [*lines, "工单要求雨后复查。"])
    hits = sparse().search_project_documents(tmp_path, top_k=10)
    assert [r.get("safe_snippet") for r in hits.rows] == [None, None, "工单要求雨后复查。"]


@pytest.mark.parametrize("parts", [
    ['{"columns":["segment_id","width_mm"],"rows":[["北', '段",8.7]]}'],
    ['{"columns":["路线名', '称","检测车道","IRI"],"rows":[["广云","右幅",1.2]]}'],
    ['[{"segment_id":"北', '段","width_mm":8.7}'],
    ['{"columns":["segment_id","width_mm"],"rows":[["北', '段",8.7'],
    ['{"columns":["路线名称","自定义"],', '"rows":[["广云",8.7]]}'],
])
def test_split_and_unclosed_json_survey_fragments_never_leave_material(tmp_path, parts):
    assert _measurement_table_mask([{"text": p} for p in parts]) == [True] * len(parts)
    assert scrub_project_document_excerpt("\n".join(parts)) is None
    _document(tmp_path, parts, filename="跨页检测.pdf")
    assert not any(row.get("safe_snippet") for row in sparse().search_project_documents(tmp_path).rows)


def test_json_table_mask_is_scoped_and_nonsurvey_pricing_is_readable():
    parts = ['复查工单。', '{"columns":["segment_id","width_mm"],"rows":[["北', '段",8.7]]}',
             '措施 | 厚度（cm） | 参考单价（元/平方米）', '微表处 | 1.2 | 30']
    assert _measurement_table_mask([{"text": p} for p in parts]) == [False, True, True, False, False]
    assert scrub_project_document_excerpt("\n".join(parts[3:])) == " ".join(parts[3:])


def test_verifier_binds_document_cutoff_to_candidates_before_ranking(measured, tmp_path, monkeypatch):
    root = measured.materials_project_dir()
    _document(root, ["边沟复查工单"], filename="甲.md", available=2024)
    _document(root, ["其他材料"], filename="乙.md", available=2026)
    args = {"query": "边沟复查工单", "top_k": 1}
    model = cite_batch(("material", "search_project_documents", args))
    rt = AgentV6Runtime(measured, tmp_path / "state", model, flags=sparse().flags)
    try:
        result = rt.run_turn("核对工单。", required=["project_documents"])
        receipt, = result.receipts
        assert receipt.metrics["eligible_count"] == 2 and receipt.metrics["max_doc_year"] == 2026
        assert receipt.preview[0]["available_year"] == 2024
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, tmp_path / "source", {}, {1: {}})
        assert not KnowledgeEvidenceVerifier().verify(ctx)
        meta = rt.registry._meta(receipt.artifact_id)
        monkeypatch.setattr(ctx.store, "meta", lambda *_: meta)
        meta.key_metrics["max_doc_year"] = 2024
        assert "material_cutoff" in {f.code for f in KnowledgeEvidenceVerifier().verify(ctx)}
    finally:
        rt.close()


@pytest.mark.parametrize("day,batch", [("2024-10-05", "初检"), ("2024-01-05", "复检")])
def test_s03_distinct_dates_and_batches_are_distinct_physical_grains(tmp_path, day, batch):
    source = tmp_path / "source"
    pid = publish(source, "标准PCI,PQI,评分版本,检测日期,检测批次\n"
                  "G1,上行,1,0,100,2024,沥青,90,94,A,2024-01-05,初检\n"
                  f"G1,上行,1,0,100,2024,沥青,88,95,A,{day},{batch}")
    before = source_hashes(source)
    rt = AgentV6Runtime(DomainAdapter("s03", source, pid), tmp_path / "state",
                        cite_batch(("dates", QUERY, {"metrics": ["PCI", "PQI"]})))
    try:
        result = rt.run_turn("计算覆盖。", required=["measured_query"])
        meta = rt.registry._meta(result.receipts[0].artifact_id)
        assert meta.key_metrics["total"] == 4
        assert meta.key_metrics["total_length_km"] == .2
        rows = rt.artifacts.read("test", meta.artifact_id)
        assert len({(r["survey_date"], r["batch"]) for r in rows}) == 2
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, source, before, {1: {}})
        assert not verify_all(ctx)
    finally:
        rt.close()


@pytest.mark.parametrize("group_by", [[], ["year"]])
@pytest.mark.parametrize("count", [4, 15])
def test_single_indicator_version_cursor_is_bounded_and_auditable(tmp_path, group_by, count):
    adapter = _many_scores(tmp_path, count)
    found = {}
    def script(messages, tools):
        if messages[-1]["role"] == "user":
            return calls(("query", QUERY, {"scope": {"metric": "PCI"}, "group_by": group_by}))
        receipt, _ = json.JSONDecoder().raw_decode(messages[-1]["content"])
        for version, stats in receipt["metrics"].get("by_score_version", {}).items():
            found[version] = (stats["mean"], stats["median"], stats["weighted_mean"], stats["effective_length_km"])
        if args := receipt["pagination"]["next_args"]:
            return calls((f"page{len(messages)}", "inspect_artifact", args))
        return finish("已逐版核对。", "measured_query")

    rt = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(script, private=True),
                        max_steps=count + 2, max_tool_calls_per_turn=count + 1)
    try:
        result = rt.run_turn("分版本统计 PCI。", required=["measured_query"])
        first = result.receipts[0]
        assert first.ok and first.pagination.next_args
        assert "metrics_summary_truncated" in {i.code for i in first.issues}
        assert found == {chr(65+i): (90-i, 90-i, 90-i, .1) for i in range(count)}
        assert all(len(r.model_dump_json().encode()) <= 2500 for r in result.receipts)
        assert result.delivery_status == "complete"
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, tmp_path / "source", {}, {1: {}})
        assert not ArtifactEvidenceVerifier().verify(ctx)
        ctx.trace["turns"][0]["receipts"][0]["issues"] = []
        assert ArtifactEvidenceVerifier().verify(ctx)
    finally:
        rt.close()


@pytest.mark.parametrize("version", ["A", "JTG:2018"])
def test_raw_version_key_on_unambiguous_exploratory_pqi(tmp_path, version):
    source = tmp_path / "source"
    pid = publish(source, f"标准PCI,PQI,评分版本\nG1,上行,1,0,100,2024,沥青,90,92,{version}")
    args = {"scope": {"metric": "PQI", "year": 2024}}
    claim = {version: 92.}
    rt = AgentV6Runtime(DomainAdapter("s03", source, pid), tmp_path / "state",
                        cite_batch(("read", QUERY, args), answer=f"{version} 均值 92。", score_version_means=claim))
    try:
        result = rt.run_turn("查阅 PQI 实测。", required=[])
        assert result.state.active_scope.metric == "PCI"
        assert result.delivery_status == "complete" and not result.gate_failures
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {"version_means": claim}, source, {},
                                  {1: {"kind": "measured_query", "version_means": claim}})
        assert not ResponseFidelityVerifier().verify(ctx)
        assert not CausalBoundaryVerifier().verify(ctx)
        reply = json.loads(ctx.responses(1)[-1]["body"]["content"])
        for wrong in ({version: 90.}, {"PCI:" + version: 92.}):
            assert rt.gate.evaluate(canonical(reply | {"score_version_means": wrong}), result.state)[3] == "missing_artifact"
    finally:
        rt.close()


def test_cell_trace_inherits_source_scope_without_promoting_implicit_cutoff(measured, tmp_path):
    before = source_hashes(tmp_path / "source")
    def script(messages, tools):
        if messages[-1]["role"] == "user":
            return calls(("read", QUERY, {}))
        receipt, _ = json.JSONDecoder().raw_decode(messages[-1]["content"])
        if receipt["tool_name"] == QUERY:
            return calls(("cell", "trace_source_cells", {"artifact_id": receipt["artifact_id"], "row_indices": [0]}))
        return finish("已核对实测和原格。", "measured_query", "cell_trace")

    rt = AgentV6Runtime(measured, tmp_path / "state", OfflineMockTransport(script, private=True))
    try:
        result = rt.run_turn("核对实测和原格。", required=["measured_query", "cell_trace"])
        source, trace = [rt.registry._meta(r.artifact_id) for r in result.receipts]
        assert source.scope_summary.get("as_of_year") is None
        assert trace.scope_digest == source.scope_digest
        assert trace.key_metrics["as_of_year"] == source.key_metrics["as_of_year"] == 2025
        assert result.delivery_status == "complete" and result.state.review_risk is None
        assert rt.registry.subagents.list()[0]["status"] == "completed"
        assert not rt.registry.call("inspect_artifact", {"artifact_id": trace.artifact_id},
                                    scope={"as_of_year": 2024}).ok
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, tmp_path / "source", before, {1: {}})
        assert not MultiAgentCollaborationVerifier().verify(ctx)
        assert not ArtifactEvidenceVerifier().verify(ctx)
    finally:
        rt.close()


def test_own_subagent_trace_scope_uses_sealed_read_in_empty_truth(measured, tmp_path):
    before = source_hashes(tmp_path / "source")
    task = {"role": "evidence_auditor", "goal": "核对原格", "constraints": {"checks": ["measured_query", "cell_trace"]}}
    parent = OfflineMockTransport([calls(("delegate", "delegate_subagent", task)), finish("已核验。", "subagent_report")])
    rt = AgentV6Runtime(measured, tmp_path / "state", parent)
    try:
        result = rt.run_turn("核查原格。", required=["subagent_report"])
        assert result.delivery_status == "complete"
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, tmp_path / "source", before, {1: {}})
        assert not MultiAgentCollaborationVerifier().verify(ctx)
        assert not ArtifactEvidenceVerifier().verify(ctx)
        source, trace = [next(m for m in ctx.metas() if m.artifact_kind == kind) for kind in ("measured_query", "cell_trace")]
        assert trace.scope_digest == source.scope_digest
        assert trace.key_metrics["as_of_year"] == source.key_metrics["as_of_year"] == 2025
    finally:
        rt.close()


def test_closed_cases_verify_exclusions_by_anonymous_id_without_inspection_db(tmp_path, monkeypatch):
    import duckdb
    from hashlib import sha256
    from pavement_knowledge.agent_v6 import case_prototypes
    with duckdb.connect(":memory:") as db:
        cases = db.execute("SELECT case_id, route_id, spatial_eval_block_id FROM read_parquet(?)",
                           [str(case_prototypes._CASE_SNAPSHOT)]).fetchall()
    locations = {"case_" + sha256(k.encode()).hexdigest()[:16]: (route, block) for k, route, block in cases}
    route, block = next((r, b) for r, b in locations.values() if r and b)
    args = {"exclude_route_id": route, "exclude_spatial_block_id": block}
    rt = AgentV6Runtime(DomainAdapter.closed_scenario(), tmp_path / "state",
                        cite_batch(("case", "search_historical_cases", args)))
    try:
        result = rt.run_turn("查询排除同路段后的案例。", required=["historical_cases"])
        rows = rt.artifacts.read("test", result.receipts[0].artifact_id)
        assert rows and all({"route_id", "spatial_eval_block_id", "source_case_id"}.isdisjoint(r) for r in rows)
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, None, {},
                                  {1: {"excluded_route": route, "excluded_block": block}})
        assert not KnowledgeEvidenceVerifier().verify(ctx)
        actual_route, actual_block = locations[rows[0]["case_id"]]
        for spec in ({"excluded_route": actual_route}, {"excluded_block": actual_block}):
            ctx.expectations[1] = spec
            assert "spatial_leak" in {f.code for f in KnowledgeEvidenceVerifier().verify(ctx)}
        monkeypatch.setattr(rt.artifacts, "read", lambda *_: [rows[0] | {"case_id": "case_0000000000000000"}])
        assert KnowledgeEvidenceVerifier().verify(ctx)
    finally:
        rt.close()


def test_multiple_indicators_do_not_borrow_unqualified_means_between_citations(measured, tmp_path):
    model = cite_batch(("pci", QUERY, {"scope": {"metric": "PCI", "year": 2024}}),
                       ("pqi", QUERY, {"scope": {"metric": "PQI", "year": 2024}}),
                       score_version_means={"A": 90., "PQI:A": 96.})
    rt = AgentV6Runtime(measured, tmp_path / "state", model)
    try:
        result = rt.run_turn("查阅两个指标。", required=[])
        assert result.delivery_status == "complete"
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, tmp_path / "source", {}, {1: {}})
        reply = ctx.responses(1)[-1]["body"]
        reply["content"] = canonical(json.loads(reply["content"]) | {"score_version_means": {"A": 96.}})
        assert rt.gate.evaluate(reply["content"], result.state)[3] == "missing_artifact"
        assert "unsupported_claim" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}
    finally:
        rt.close()


_R3_DOC = "北桥伸缩缝已安排专项核验，东侧排水沟封闭至周三。"
_R3_OTHER = "南桥工单已移交复查。"
_DOC_TOOL = "search_project_documents"


def _r3_material(adapter, label, text, *, route=None, region=None, segment=None, year=2024):
    from test_knowledge_index import material
    folder = material(adapter.materials_project_dir(), label, year, route=route, region=region, segment_id=segment)
    (folder / "text.json").write_text(canonical([{"text": text, "locator": "第 1 段"}]))
    return folder


def _r3_exchange(monkeypatch, replies):
    sent = []
    responses = iter(replies)
    def exchange(endpoint, body):
        messages = json.loads(body)["messages"]
        sent.append(messages)
        reply = next(responses)
        message = dict(role="assistant", **(reply(messages) if callable(reply) else reply))
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(
            message=message, finish_reason="tool_calls" if message.get("tool_calls") else "stop")]))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    return sent


def _r3_runtime(adapter, tmp_path, *, enabled=True, **kwargs):
    state = tmp_path / "state"
    return AgentV6Runtime(adapter, state, _qwen(state, allow_intranet_document_excerpts=enabled),
                          flags=sparse().flags, **kwargs)


@pytest.mark.parametrize("evict", ["handoff", "preview"])
def test_withdrawn_excerpt_is_redacted_after_compaction_and_runtime_restart(measured, tmp_path, monkeypatch, evict):
    folder = _r3_material(measured, "北桥", _R3_DOC)
    history_turns = 3 if evict == "handoff" else 2
    replies = [calls(("docs", _DOC_TOOL, {})), finish("工单记载" + _R3_DOC, "project_documents"),
               *[finish("继续核对。") for _ in range(history_turns)]]
    sent = _r3_exchange(monkeypatch, replies)
    rt = _r3_runtime(measured, tmp_path)
    try:
        assert rt.run_turn("核对工单。", required=["project_documents"]).delivery_status == "complete"
        assert _R3_DOC in canonical(sent[-1])
        rt.context.token_budget = 100
        def count(raw):
            if evict == "handoff":
                return 80  # Preserve the two most recent turns and compact everything older.
            return 101 if any(m["role"] == "tool" and "safe_snippet" in m["content"]
                              for m in json.loads(raw)[1]) else 80
        rt.context.count = count
        for _ in range(history_turns - 1):
            assert rt.run_turn("继续核对。", required=[]).delivery_status == "complete"
        assert not any("safe_snippet" in m["content"] for m in sent[-1] if m["role"] == "tool")
        assert ("<handoff>" in sent[-1][1]["content"]) == (evict == "handoff")
        assert _R3_DOC in canonical(sent[-1])
        original = rt.sessions.trace()
    finally:
        rt.close()
    (folder / "withdrawn").touch()
    reopened = _r3_runtime(measured, tmp_path)
    try:
        assert reopened.run_turn("请继续。", required=[]).delivery_status == "complete"
        assert "北桥伸缩缝" not in canonical(sent[-1]) and "东侧排水沟" not in canonical(sent[-1])
        trace = reopened.sessions.trace()
        verify_trace(trace)
        assert trace["wire"][:len(original["wire"])] == original["wire"]
        assert not ProtocolAndCacheVerifier().verify(VerificationContext(reopened.artifacts, trace, {}, None, {}, {}))
    finally:
        reopened.close()


@pytest.mark.parametrize("quote", [_R3_DOC, _R3_DOC[:-1], _R3_DOC[:-3], _R3_DOC.split("，")[0],
                                   "北 桥伸缩缝已安排专项核验,东侧排水沟封闭至周三"])
def test_withdrawn_quote_in_reasoning_answer_and_json_tool_arguments(measured, tmp_path, monkeypatch, quote):
    doc = _r3_material(measured, "北桥", _R3_DOC)
    _r3_material(measured, "南桥", _R3_OTHER)
    echo = calls(("follow", _DOC_TOOL, {"query": quote, "top_k": 2}))
    echo["reasoning_content"] = "再次核实" + quote
    sent = _r3_exchange(monkeypatch, [calls(("first", _DOC_TOOL, {})), echo,
        finish("核验结果" + quote, "project_documents"), finish("已继续。")])
    rt = _r3_runtime(measured, tmp_path)
    try:
        assert rt.run_turn("核对项目资料。", required=["project_documents"]).delivery_status == "complete"
        assert _R3_DOC in str(sent[-1])
        original = rt.sessions.trace()
        (doc / "withdrawn").touch()
        assert rt.run_turn("继续分析。", required=[]).delivery_status == "complete"
        outbound = sent[-1]
        assert [m["tool_call_id"] for m in outbound if m["role"] == "tool"] == ["first", "follow"]
        follow = next(c for msg in outbound for c in msg.get("tool_calls", []) if c["id"] == "follow")
        args = json.loads(follow["function"]["arguments"])
        assert args["top_k"] == 2 and "伸缩缝" not in args["query"]
        assert "伸缩缝" not in canonical(outbound) and "排水沟" not in canonical(outbound)
        assert _R3_OTHER in canonical(outbound)
        assert rt.sessions.trace()["wire"][:len(original["wire"])] == original["wire"]
        assert not ProtocolAndCacheVerifier().verify(VerificationContext(rt.artifacts, rt.sessions.trace(), {}, None, {}, {}))
    finally:
        rt.close()


@pytest.mark.parametrize("binding", [
    {"as_of_year": 2025}, {"year": 2025}, {"route": "G2"}, {"section": "南区"}, {"segment_id": "南桥单元"},
])
def test_previous_excerpt_cannot_reenter_after_host_scope_tightens(measured, tmp_path, monkeypatch, binding):
    _r3_material(measured, "北桥", _R3_DOC, route="G1", region="北区", segment="北桥单元", year=2026)
    _r3_material(measured, "通用工单", _R3_OTHER)
    sent = _r3_exchange(monkeypatch, [calls(("docs", _DOC_TOOL, {})), finish(_R3_DOC, "project_documents"),
                                       finish("已切换范围。")])
    rt = _r3_runtime(measured, tmp_path)
    try:
        assert rt.run_turn("查看全部资料。", required=["project_documents"]).delivery_status == "complete"
        before = sent[-1]
        assert _R3_DOC in canonical(before) and _R3_OTHER in canonical(before)
        assert rt.run_turn("切换范围。", scope=binding, required=[]).delivery_status == "complete"
        assert "北桥伸缩缝" not in canonical(sent[-1]) and _R3_OTHER in canonical(sent[-1])
        with pytest.raises(InferenceError, match="privacy"):
            rt.transport.check_egress(before)
    finally:
        rt.close()


def test_auto_review_cannot_forward_project_quotes_to_non_excerpt_recipient(measured, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.subagents import _offline_specialist
    from pavement_knowledge.agent_v6.transport import DeepSeekTransport
    _r3_material(measured, "北桥", _R3_DOC)
    sent = _r3_exchange(monkeypatch, [calls(("doc", _DOC_TOOL, {}), ("inv", "inspect_project_inventory", {})),
        finish("核对成果。" + _R3_DOC[:-1], "project_documents", "inventory")])
    reviewed = []
    def reviewer(messages, tools):
        reviewed.append(messages)
        return {"role": "assistant", **_offline_specialist(messages, tools)}
    before = source_hashes(tmp_path / "source")
    rt = _r3_runtime(measured, tmp_path, reviewer_transport=DeepSeekTransport(reviewer))
    try:
        result = rt.run_turn("核对全项目工单和盘点。", required=["project_documents", "inventory"])
        assert result.delivery_status == "complete" and not result.state.review_risk
        assert _R3_DOC in canonical(sent[-1]) and "北桥伸缩缝" in result.answer
        assert len(reviewed) == 2 and "核对成果" in canonical(reviewed)
        assert "北桥伸缩缝" not in canonical(reviewed) and "排水沟" not in canonical(reviewed)
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, tmp_path / "source", before, {1: {}})
        assert not MultiAgentCollaborationVerifier().verify(ctx)
    finally:
        rt.close()


def test_explicit_delegation_removes_excerpts_from_goal_and_constraints(measured, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.subagents import _offline_specialist
    _r3_material(measured, "北桥", _R3_DOC)
    child = OfflineMockTransport(_offline_specialist, private=True)
    task = dict(role="evidence_auditor", goal="核查资料。" + _R3_DOC,
                constraints={"checks": ["inventory"], "query": _R3_DOC[:-1]})
    sent = _r3_exchange(monkeypatch, [calls(("doc", _DOC_TOOL, {})), finish("已核对。", "project_documents"),
                                       calls(("audit", "delegate_subagent", task)), finish("已复核。", "subagent_report")])
    rt = _r3_runtime(measured, tmp_path, subagent_transport_factory=lambda spec: child)
    try:
        rt.run_turn("核查资料。", required=["project_documents"])
        assert _R3_DOC in canonical(sent[-1])
        result = rt.run_turn("请专家盘点。", required=["subagent_report"])
        assert result.delivery_status == "complete"
        assert child.requests and "核查资料" in canonical(child.requests)
        assert "北桥伸缩缝" not in canonical(child.requests) and "排水沟" not in canonical(child.requests)
    finally:
        rt.close()
