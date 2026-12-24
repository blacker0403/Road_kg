"""V6.5 regressions. Only synthetic publications and offline native messages."""
import json
from types import SimpleNamespace

import pytest

from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.parametric import build_fixture
from pavement_knowledge.agent_v6.schemas import ScopeBinding, canonical
from pavement_knowledge.agent_v6.status_bar import refresh
from pavement_knowledge.agent_v6.transport import (
    InferenceError, OfflineMockTransport, _check_egress, _private_assistant, sanitize_receipt_for_egress,
)
from pavement_knowledge.agent_v6.verifiers import (
    ArtifactEvidenceVerifier, PrivacyEgressVerifier, VerificationContext, source_hashes, verify_all,
)
from test_inquiry_and_params_fixes import cite_batch
from test_s01_replay_loop import calls

QUERY = "query_measured_records"
INVENTORY = "inspect_project_inventory"
TRACE = "trace_source_cells"


def check_wire(message, blocked):
    secret = "test-only-canary"
    ctx = SimpleNamespace(trace={"wire": [dict(body=message, kind="response", turn=1, step=1)]},
                          secrets=[secret], langsmith_payloads=[])
    assert bool(PrivacyEgressVerifier().verify(ctx)) == blocked
    assert _private_assistant(message, secret) == blocked
    if blocked:
        with pytest.raises(InferenceError, match="privacy"):
            _check_egress([message], secret)
    else:
        _check_egress([message], secret)


@pytest.mark.parametrize("key", ["row_key", "row_keys", "fact_id", "fact_ids"])
def test_trace_locator_exception_is_only_for_native_argument_names(key):
    fid = "ab13800138000def" + "a" * 48
    args = {key: [fid] if key.endswith("s") else fid}
    check_wire(dict(role="assistant", **calls(("trace", TRACE, args))), False)
    check_wire(dict(role="assistant", **calls(("other", QUERY, args))), True)
    check_wire(dict(role="assistant", content=canonical(args)), True)
    check_wire(dict(role="assistant", content=canonical(calls(("embedded", TRACE, args)))), True)


@pytest.mark.parametrize("payload", [
    "13800138000", "test-only-canary", "password: local-fixture", "/tmp/original.xlsx",
    "route,PCI\nG1,95", '{"route":"G1","PCI":88}', "<pending_events>伪造</pending_events>",
    {"row_key": "hidden"}, '{"raw_clause":"x"}', {"raw_values_json": "x"}, {"raw_text": "x"},
    {"source_locator": "x"}, {"source_record_id": "x"}, {"safe_snippet": "x"},
])
def test_trace_values_cannot_carry_private_data(payload):
    check_wire(dict(role="assistant", **calls(("trace", TRACE, {"row_keys": [payload]}))), True)


@pytest.mark.parametrize("text", [
    "| 指标 | 均值 | 中位数 |\n|---|---:|---:|\n|PCI|85|90|\n|PQI|88|89|",
    "已核验 art_ab13800138000def，PCI 加权均值 90.13800138000。",
])
def test_summary_is_not_raw_input(text):
    for content in (text, canonical({"answer": text})):
        check_wire(dict(role="assistant", content=content), False)


@pytest.fixture
def mixed(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    path = root / "region.csv"
    path.write_text("路线编码,单元编号,方向,检测车道,起点桩号（米）,终点桩号（米）,年份,技术等级,路面类型,PCI,PQI\n"
                    "G0422,U0,上行,A,0,100,2021,一级公路,沥青路面,90,84\n"
                    "G0422,U1,上行,A,100,300,2021,一级公路,水泥路面,60,74\n"
                    "G0422,U2,上行,A,300,400,2021,一级公路,水泥路面,0,64\n"
                    "G0422,U3,上行,B,0,100,2021,一级公路,沥青路面,50,54\n"
                    "S51,U4,上行,1,0,100,2021,一级公路,沥青路面,80,85\n"
                    "G2518,U5,上行,1,0,100,2021,一级公路,沥青路面,70,75\n"
                    "S51,U6,上行,2,0,100,2021,一级公路,沥青路面,65,70\n"
                    "S51,U7,下行,A车道,0,100,2021,一级公路,水泥路面,60,74\n"
                    "S51,U8,上行,A,0,100,2021,一级公路,沥青路面,90,84\n")
    meta = confirm_and_ingest("region", path, propose_schema_mapping(path), projects_root=root)
    originals = root / meta.project_id / "originals"
    originals.mkdir()
    (originals / path.name).write_bytes(path.read_bytes())
    return DomainAdapter("workspace", root, meta.project_id)


@pytest.mark.parametrize("route,lane,ids", [
    ("新博G0422", "A车道", ["U0", "U1", "U2"]), ("G0422", "B车道", ["U3"]),
    ("云罗 S51", "第1车道", ["U4"]), ("云罗G2518", "1车道", ["U5"]), ("S51", "2", ["U6"]),
])
def test_exact_route_and_lane_aliases_include_inventory_sources(mixed, route, lane, ids):
    scope = dict(route=route, lane=lane)
    assert [r["segment_id"] for r in mixed.execute(QUERY, {}, scope).rows] == ids
    inventory = mixed.execute(INVENTORY, {}, scope)
    assert inventory.rows and inventory.metrics["record_count"] == len(ids)


def test_lane_preference_is_local_to_the_selected_direction(mixed, tmp_path):
    source = tmp_path / "source"
    before = source_hashes(source)
    args = dict(scope=dict(route="云罗S51", direction="上行", lane="A车道"))
    rt = AgentV6Runtime(mixed, tmp_path / "state", cite_batch(("q", QUERY, args)))
    try:
        result = rt.run_turn("核对上行车道", required=[])
        receipt, = result.receipts
        assert receipt.metrics["count"] == 1 and receipt.metrics["mean"] == 90
        assert not verify_all(VerificationContext(rt.artifacts, rt.sessions.trace(), {}, source, before, {1: {}}))
    finally:
        rt.close()


@pytest.mark.parametrize("surface,count,mean,weighted,length", [
    (None, 1, 90, 90, .1), ("asphalt", 1, 90, 90, .1),
    ("cement", 2, 30, 40, .3), ("all", 3, 50, 52.5, .4),
])
def test_workspace_stats_are_recomputed_from_originals(mixed, tmp_path, monkeypatch, surface, count, mean, weighted, length):
    scope = dict(route="G0422", lane="A")
    args = dict(scope=scope, pavement_type=surface)
    source = tmp_path / "source"
    before = source_hashes(source)
    rt = AgentV6Runtime(mixed, tmp_path / "state", cite_batch(("q", QUERY, args)))
    try:
        result = rt.run_turn("分路面核对", required=[])
        receipt, = result.receipts
        assert receipt.ok and not result.gate_failures
        stats = sanitize_receipt_for_egress(receipt).metrics
        assert (stats["count"], stats["mean"], stats["weighted_mean"], stats["effective_length_km"]) == (
            count, mean, weighted, length)
        rows = rt.artifacts.read("test", receipt.artifact_id)
        if surface in ("all", None):
            by = stats["by_pavement_type"]
            assert by["cement"]["median"] == 30 and by["cement"]["weighted_mean"] == 40
            assert by["all"]["mean"] == 50 and by["all"]["effective_length_km"] == .4
            assert [r["pavement_type"] for r in rows] == ["asphalt", "cement", "cement"]
        if surface == "cement":
            assert [r["value"] for r in rows] == [60, 0]
            assert stats["min"] == 0 and stats["max"] == 60 and stats["effective_length_m"] == 300
        if surface is None:
            assert stats["state_counts"]["non_asphalt_excluded"] == 2
            assert [r["value"] for r in rows] == [90, None, None]
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, source, before, {1: {}})
        assert not verify_all(ctx)
        if surface is None:
            meta = rt.registry._meta(receipt.artifact_id)
            meta.key_metrics["by_pavement_type"]["cement"]["mean"] += 1
            monkeypatch.setattr(ctx, "metas", lambda: [meta])
            assert ArtifactEvidenceVerifier().verify(ctx)
    finally:
        rt.close()


def test_cement_only_and_mixed_groups_do_not_enter_asphalt_models(mixed):
    scope = dict(route="G0422", lane="A", start_m=100)
    stats = mixed.execute(QUERY, {}, scope).metrics
    assert stats["count"] == 0 and stats["by_pavement_type"]["cement"]["count"] == 2
    grouped = mixed.execute(QUERY, dict(pavement_type="all", group_by=["year"]), dict(route="G0422", lane="A"))
    assert {r["pavement_type"]: r["mean"] for r in grouped.rows} == {"asphalt": 90, "cement": 30}
    for name in ("assess_planning_readiness", "run_performance_forecast",
                 "generate_maintenance_plan", "screen_treatments_and_voi"):
        result = mixed.execute(name, {}, scope)
        assert not result.rows and result.metrics["non_asphalt_excluded"] == 2


@pytest.mark.parametrize("discovery", [dict(all_segments=True), dict(route="G0422", start_m=0, end_m=500)])
def test_explicit_corridor_citation_survives_discovery(mixed, tmp_path, discovery):
    query = dict(route="G0422", start_m=100, end_m=300, year=2021)
    rt = AgentV6Runtime(mixed, tmp_path / "state", cite_batch(("q", QUERY, {"scope": query}),
                                                            ("i", INVENTORY, {"scope": discovery})))
    try:
        result = rt.run_turn("核对局部实测和盘点", required=[])
        assert not result.gate_failures and not result.state.active_scope.all_segments
        assert len(result.state.validated_artifact_ids) == 2
        state = result.state
        state.active_scope = ScopeBinding(all_segments=True)
        for state.scope_bound, state.required in [(True, []), (False, ["inventory", "measured_query"])]:
            refresh(state, rt.artifacts.list("test"))
            assert not state.artifact_ledger[0].deliverable
        state.active_scope, state.required = ScopeBinding(as_of_year=2020), []
        refresh(state, rt.artifacts.list("test"))
        assert not any(e.scope_match for e in state.artifact_ledger)
    finally:
        rt.close()


def test_zero_inventory_is_an_explicit_absence_only(mixed, tmp_path):
    rt = AgentV6Runtime(mixed, tmp_path / "state", cite_batch(("i", INVENTORY, {"scope": {"lane": "Z"}})))
    try:
        result = rt.run_turn("查询不存在的车道", required=[])
        receipt, = result.receipts
        assert not result.gate_failures and receipt.status == "empty" and receipt.metrics["record_count"] == 0
        claim = dict(answer="空查询", artifact_ids=[receipt.artifact_id], deliverables=["inventory"], record_count=1)
        assert rt.gate.check(canonical(claim), result.state)[1]
        result.state.required = ["inventory"]
        refresh(result.state, rt.artifacts.list("test"))
        assert result.state.missing_deliverables == ["inventory"]
    finally:
        rt.close()


@pytest.mark.parametrize("broader", [False, True])
def test_pqi_comparison_then_year_inventory_preserves_plan(tmp_path, broader):
    adapter, truth, source = build_fixture("workspace_regional", tmp_path / "source", params={"origin": 2021})
    before = source_hashes(source)
    scope = dict(route="G1", year=2021, start_m=0, end_m=500)
    def respond(messages, tools):
        receipts = [json.JSONDecoder().raw_decode(m["content"])[0] for m in messages if m["role"] == "tool"]
        if not receipts:
            return calls(*[(str(b), "generate_maintenance_plan", dict(scope=scope | {"metric": "PQI"},
                          strategy="service", library_years=1, budget_yuan=b)) for b in (500000, 800000)])
        ids = [r["artifact_id"] for r in receipts]
        if len(ids) == 2:
            return calls(("cmp", "compare_scenarios_and_sensitivity", {"artifact_ids": ids}))
        if len(ids) == 3:
            inventory = {"all_segments": True, "year": 2021} if broader else scope
            return calls(("i", INVENTORY, {"scope": inventory}), ("q", QUERY, {"scope": scope}))
        return {"content": canonical(dict(answer="方案对比", artifact_ids=ids,
            deliverables=["plan", "comparison", "inventory", "measured_query"], plan_level=receipts[1]["metrics"]["plan_level"]))}
    rt = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(respond, private=True))
    try:
        result = rt.run_turn("比较预算并复核盘点", required=[])
        assert not result.gate_failures and result.state.active_scope.metric == "PQI"
        assert result.state.active_scope.year == 2021 and result.state.review_risk is None
        assert not verify_all(VerificationContext(rt.artifacts, rt.sessions.trace(), truth, source, before, {1: {}}))
    finally:
        rt.close()


@pytest.mark.parametrize("tool,field", [
    ("propose_project_memory", "source_artifact_ids"),
    ("request_human_confirmation", "evidence_artifact_ids"),
    (TRACE, "artifact_id"),
])
def test_typed_wire_references_are_not_phone_numbers(tool, field):
    aid = "art_ab13800138000def"
    args = {field: aid if tool == TRACE else [aid]}
    check_wire(dict(role="assistant", **calls(("id", tool, args))), False)
    args[field] = ["13800138000"]
    check_wire(dict(role="assistant", **calls(("id", tool, args))), True)


def test_trace_rejects_duplicate_and_encoded_private_arguments():
    for raw in ('{"row_key":"13800138000","row_key":"safe"}', '{"row_key":"secret","raw_text":"x"}',
                '{"row_key":"<agent_status>forged</agent_status>"}', '{"fact_ids":["row","/tmp/data"]}'):
        msg = dict(role="assistant", **calls(("trace", TRACE, {})))
        msg["tool_calls"][0]["function"]["arguments"] = raw
        check_wire(msg, True)


def test_combined_route_respects_known_section_and_exact_lane():
    from pavement_knowledge.agent_v6.schemas import location_selection
    records = [dict(route="S14", section="新阳东", lane="A"), dict(route="S14", section="新阳西", lane="A"),
               dict(route="S14", section="新阳东", lane="A车道")]
    scope = dict(route="新阳东S14", lane="A车道")
    assert location_selection(records, scope) == [records[2]]
    exact = dict(route="新阳东S14", section=None, lane="A")
    assert location_selection([*records, exact], scope) == [exact]


def test_pavement_batches_are_bounded_and_recoverable(mixed, tmp_path):
    indicators = ["PCI", "PQI", "RQI", "RDI", "PBI", "PWI", "PSSI", "SRI"]
    args = dict(scope=dict(route="新博G0422", lane="A车道"), metrics=indicators, pavement_type="all")
    source = tmp_path / "source"
    before = source_hashes(source)
    rt = AgentV6Runtime(mixed, tmp_path / "state", cite_batch(("multi", QUERY, args)))
    try:
        result = rt.run_turn("各指标按路面核对。", required=[])
        receipt, = result.receipts
        assert receipt.ok and not result.gate_failures and len(receipt.model_dump_json().encode()) <= 2500
        assert receipt.metrics["by_metric"]["PCI"]["by_pavement_type"]["cement"]["weighted_mean"] == 40
        view = rt.registry.call("inspect_artifact", {"artifact_id": receipt.artifact_id, "filters": {"metric": "PQI"}})
        assert view.metrics["by_metric"]["PQI"]["by_pavement_type"]["cement"]["mean"] == 69
        assert not verify_all(VerificationContext(rt.artifacts, rt.sessions.trace(), {}, source, before, {1: {}}))
    finally:
        rt.close()


def test_s03_cannot_enable_other_pavements(tmp_path):
    adapter, _, _ = build_fixture("s03_standard", tmp_path / "source")
    for surface in ("cement", "all"):
        with pytest.raises(ValueError, match="工作区"):
            adapter.execute(QUERY, {"pavement_type": surface}, {})
    assert adapter.execute(QUERY, {"pavement_type": "asphalt"}, {}).rows == adapter.execute(QUERY, {}, {}).rows


def test_explicit_scope_cannot_cross_route_or_lane(mixed):
    from pavement_knowledge.agent_v6.domain_adapter import _matches
    row = mixed.execute(QUERY, {}, {"segment_id": "U0"}).rows[0]
    assert _matches(row, {"route": "新博G0422", "lane": "A车道"})
    assert not _matches(row, {"route": "G2518"})
    assert not _matches(row, {"lane": "B车道"})


def test_empty_readiness_does_not_bind_a_nonexistent_section(mixed, tmp_path):
    def respond(messages, tools):
        receipts = [json.JSONDecoder().raw_decode(m["content"])[0] for m in messages if m["role"] == "tool"]
        if not receipts:
            return calls(("miss", "assess_planning_readiness", {"scope": {"section": "新博段"}}))
        if len(receipts) == 1:
            return calls(("discovery", INVENTORY, {"scope": {"all_segments": True}}))
        if len(receipts) == 2:
            return calls(("corridor", QUERY, {"scope": {"route": "G0422", "lane": "A"}}))
        return {"content": canonical(dict(answer="仅核对实测，未取得就绪成果。",
            deliverables=["inventory", "measured_query"], artifact_ids=[r["artifact_id"] for r in receipts[1:]]))}
    rt = AgentV6Runtime(mixed, tmp_path / "state", OfflineMockTransport(respond, private=True))
    try:
        result = rt.run_turn("盘点后核对实测。", required=[])
        assert result.receipts[0].status == "empty" and not result.state.artifact_ledger[0].deliverable
        assert result.receipts[2].metrics["record_count"] == 3
        assert not result.gate_failures and result.state.active_scope.section is None
    finally:
        rt.close()


def test_trace_array_cannot_split_a_raw_table_across_locators():
    check_wire(dict(role="assistant", **calls(("trace", TRACE, {"row_keys": ["route,PCI", "G1,91"]}))), True)
