"""Second review: structured egress, row identity and local/private views."""
import json

import pytest

from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState, ToolReceipt
from pavement_knowledge.agent_v6.transport import (
    DeepSeekTransport, Endpoint, InferenceError, IntranetQwenTransport, _check_egress, sanitize_receipt_for_egress,
)
from scripts.agent_v6.run_cli import _show
from test_aci_tools import checked
from test_audit_facts import registry


@pytest.fixture
def project(tmp_path):
    return registry(tmp_path, "标准PCI\n" + "\n".join(
        f"G1,上行,1,{i*100},{i*100+100},{year},沥青,{94-i}" for year in (2024, 2025) for i in range(4)))


def private(reg, receipt):
    state = SessionState(session_id=reg.session_id, **reg.binding)
    messages = ContextManager.observations([("x", receipt)], state, private=True)
    _check_egress(messages)
    return json.JSONDecoder().raw_decode(messages[0]["content"])[0]


@pytest.mark.parametrize("provider", ["qwen", "deepseek"])
def test_user_json_measurements_blocked_before_both_transports(project, tmp_path, provider):
    client = (IntranetQwenTransport(tmp_path / "ledger", endpoint=Endpoint("test.invalid", 443, "10.0.0.1", "demo-secret"))
              if provider == "qwen" else DeepSeekTransport())
    state = SessionState(session_id="audit", **project.binding)
    row = {"route_id": "G1", "section": "A", "year": 2025, "PCI": 90, "RQI": 80}
    for raw in ([row, dict(row, PCI=82)], row, {"rows": [row]}, {"year": [2025], "rdi": [70]},
                [["route_id", "year", "PCI"], ["G1", 2025, 94]],
                {"columns": ["section", "year", "PCI"], "data": [["a", 2024, 88]]}):
        for text in (json.dumps(raw), "帮我分析下面的数据\n" + json.dumps(raw)):
            with pytest.raises(InferenceError, match="privacy"):
                client.check_egress([ContextManager.user(text, state)])
    client.check_egress([ContextManager.user('请查 {"scope":{"route_id":"G1","year":2025,"metric":"PCI"}}', state)])
    client.check_egress([ContextManager.user('请比较指标 ["PCI","RQI"] 的覆盖率', state)])
    if provider == "qwen":
        assert client.calls == 0


def test_plural_section_ledger_identifiers_stay_local(project):
    ids = {"source_record_ids": ["a"], "detail_ids": ["b"], "detail_id": "c", "source_ids": ["d"]}
    raw = ToolReceipt(ok=True, tool_name="inspect_artifact", artifact_kind="plan", status="complete",
                      summary="section", preview=[{"section": 1, "orders": [ids]}])
    assert private(project, raw)["preview"] == [{"section": 1, "orders": [{}]}]
    assert raw.preview[0]["orders"][0] == ids
    with pytest.raises(InferenceError, match="privacy"):
        _check_egress([{"role": "tool", "content": raw.model_dump_json()}])


def test_filtered_sorted_inspection_keeps_original_row_index_for_tracing(project):
    original = checked(project, "query_measured_records")
    rows = project.store.read("audit", original.artifact_id)
    page = checked(project, "inspect_artifact", artifact_id=original.artifact_id, filters={"year": 2025},
                   sort_by="start_m", descending=True, offset=1, limit=1)
    selected = page.preview[0]
    index = selected["artifact_row_index"]
    assert selected["start_m"] == 200 and rows[index]["fact_id"] == selected["fact_id"]
    assert private(project, page)["preview"] == [{"artifact_row_index": index}]
    trace = checked(project, "trace_source_cells", artifact_id=original.artifact_id, row_indices=[index])
    assert trace.preview[0]["verified"] and trace.preview[0]["fact_id"] == selected["fact_id"]
    assert all("artifact_row_index" not in r for r in project.store.read("audit", original.artifact_id))


def test_private_wide_screening_pages_cover_all_treatments_without_raw_fragments(project):
    methods = [dict(treatment_id=f"T{i}", region="pending", Bel=0.25, Pl=1.0,
                    min_verification_set=["pci", "rqi", *("field" + str(j) for j in range(17))],
                    source_record_ids=["local"])
               for i in range(15)]
    meta = project.store.put("audit", turn=1, tool_name="screen_treatments_and_voi", artifact_kind="screening",
        status="partial", knowledge_kind="rule_inference", scope=ScopeBinding(),
        rows=[{"segment_id": "S", "treatments": methods}], metrics={}, backend=project.backend, **project.binding)
    args = {"artifact_id": meta.artifact_id}
    found = []
    for _ in range(18):
        receipt = checked(project, "inspect_artifact", **args)
        view = private(project, receipt)
        assert "local" not in json.dumps(view) and "row_json" not in json.dumps(view)
        row = view["preview"][0]
        assert row["artifact_row_index"] == 0
        if part := row.get("field_slice"):
            assert part["field"] == "treatments" and part["offset"] == len(found)
            found.extend(m["treatment_id"] for m in part["items"])
        args = view["pagination"]["next_args"]
        if not args:
            break
    assert found == [m["treatment_id"] for m in methods] and not args
    unsafe = receipt.model_copy(deep=True)
    unsafe.preview[0]["field_slice"]["items"][0]["raw_value"] = 123
    with pytest.raises(InferenceError, match="privacy"):
        _check_egress([{"role": "tool", "content": unsafe.model_dump_json()}])
    forged = receipt.model_copy(deep=True)
    forged.artifact_kind = "forecast"
    forged.preview[0]["field_slice"] = dict(field="yearly", offset=0, total=1,
                                           items=[{"route_id": "G1", "year": 2025, "PCI": 85}])
    with pytest.raises(InferenceError, match="privacy"):
        _check_egress([{"role": "tool", "content": forged.model_dump_json()}])


def test_cli_shows_bounded_local_measurements_and_inspected_rows_only(project, capsys):
    raw = checked(project, "query_measured_records", limit=1)
    forecast = checked(project, "run_performance_forecast")
    inspected = checked(project, "inspect_artifact", artifact_id=forecast.artifact_id, limit=1)
    _show(dict(answer="本地查看", delivery_status="complete",
               receipts=[r.model_dump(mode="json") for r in (raw, inspected)]))
    output = capsys.readouterr().out
    assert '"value"' in output and '"yearly"' in output and len(output) <= 5500
    assert '"value"' not in json.dumps(private(project, raw)) and not sanitize_receipt_for_egress(raw).preview
