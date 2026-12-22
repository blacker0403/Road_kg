"""Exercise the ACI against real, temporary S03 releases and V5 regional imports."""

from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import pytest

from pavement_knowledge.agent_s03.store import Store
from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.tools import ToolRegistry, export_mcp_tools, export_openai_tools


def make_s03(root: Path, *, edge_cases=False, future=None):
    rows = ["路线,方向,车道,起点(m),终点(m),检测年,路面类型,标准PCI"]
    for year in range(2023, 2026):
        for i in range(12):
            pci = 96 - i - 2 * (year - 2023)
            if year == 2025:
                if future is not None:
                    pci = future
                elif i >= 10:
                    pci = ("未检测", "未提供")[i - 10]
            rows.append(f"G1,上行,1,{100*i},{100*i+100},{year},沥青,{pci}")
    if edge_cases:
        rows.extend([
            "G2,上行,1,0,100,2025,沥青,0",
            "G2,上行,1,100,200,2025,沥青,90",
            "G2,上行,1,100,200,2025,沥青,77",
            "G2,上行,1,200,300,2025,水泥,83",
        ])
    store = Store(root)
    draft = store.create(name="合成路网")
    draft = store.upload(draft["draft_id"], draft["revision"], "检测.csv", "\n".join(rows).encode())
    preview = store.preflight(draft["draft_id"], draft["revision"])
    assert preview["confirmation"], preview["preview"]["reason"]
    record = store.confirm(
        draft["draft_id"], draft["project_id"], preview["confirmation"], uuid4().hex
    )
    return record["project_id"]


def make_workspace(root: Path, *, future=None):
    root.mkdir(parents=True, exist_ok=True)
    csv = root / "region.csv"
    rows = ["路线编码,方向,检测车道,起点桩号（米）,终点桩号（米）,年份,技术等级,路面类型,PCI"]
    for year in range(2023, 2026):
        for i in range(12):
            pci = 96 - i - 2 * (year - 2023)
            if year == 2025 and future is not None:
                pci = future
            rows.append(f"G1,上行,1,{100*i},{100*i+100},{year},一级公路,沥青路面,{pci}")
    csv.write_text("\n".join(rows), encoding="utf-8")
    meta = confirm_and_ingest("region", csv, propose_schema_mapping(csv), projects_root=root)
    originals = root / meta.project_id / "originals"
    originals.mkdir(exist_ok=True)
    (originals / csv.name).write_bytes(csv.read_bytes())
    return meta.project_id


def fingerprint(root):
    return {
        p.relative_to(root): (sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in root.rglob("*") if p.is_file()
    }


TOOL_NAMES = [
    "inspect_project_inventory", "query_measured_records", "trace_source_cells",
    "assess_planning_readiness", "screen_treatments_and_voi", "lookup_normative_clauses",
    "run_performance_forecast", "generate_maintenance_plan", "compare_scenarios_and_sensitivity",
    "inspect_artifact", "load_skill", "search_project_documents", "search_historical_cases",
    "search_project_memory", "propose_project_memory",
    "submit_background_job", "manage_background_job", "request_human_confirmation", "delegate_subagent",
]


def _assert_native_schema(mcp, native):
    """The native parser treats omission as optional. Preserve all other constraints."""
    if isinstance(mcp, list):
        for source, projected in zip(mcp, native, strict=True):
            _assert_native_schema(source, projected)
    elif isinstance(mcp, dict):
        expected = mcp.copy()
        branches = expected.get("anyOf", [])
        if len(branches) == 2 and {"type": "null"} in branches:
            del expected["anyOf"]
            expected.update(next(b for b in branches if b != {"type": "null"}))
        elif branches and all(b == {"type": "null"} or b.get("type") == "string" and
                              ("enum" in b or "const" in b) for b in branches):
            del expected["anyOf"]
            values = [v for b in branches if b["type"] == "string" for v in b.get("enum", [b.get("const")])]
            expected.update(type="string", enum=list(dict.fromkeys(values)))
        if expected.get("default") is None:
            expected.pop("default", None)
        assert native.keys() == expected.keys()
        for name, value in expected.items():
            _assert_native_schema(value, native[name])
    else:
        assert native == mcp


def test_mcp_native_schema_parity():
    mcp, native = export_mcp_tools(), export_openai_tools()
    assert [spec["name"] for spec in mcp] == TOOL_NAMES
    for spec, openai in zip(mcp, native, strict=True):
        read_only = spec["name"] not in {"propose_project_memory", "request_human_confirmation"}
        assert spec["annotations"] == dict(readOnlyHint=read_only, idempotentHint=spec["name"] not in {
            "submit_background_job", "propose_project_memory"},
                                            destructiveHint=False, openWorldHint=False)
        assert spec["inputSchema"]["additionalProperties"] is False
        assert {"ok", "tool_name", "status", "preview"} <= spec["outputSchema"]["properties"].keys()
        assert {"project_id", "data_version", "session_id"}.isdisjoint(spec["inputSchema"]["properties"])
        assert openai["type"] == "function"
        assert openai["function"]["name"] == spec["name"]
        _assert_native_schema(spec["inputSchema"], openai["function"]["parameters"])
        assert openai["function"]["description"] == spec["description"]
    json.dumps([mcp, native], allow_nan=False)


def test_native_confirmation_exposes_string_enums_without_changing_runtime():
    from typing import get_args
    from pydantic import ValidationError
    from pavement_knowledge.agent_v6.hitl_queue import Fallback, HitlKind
    from pavement_knowledge.agent_v6.tools import Confirmation

    mcp, native = export_mcp_tools(), export_openai_tools()
    assert len(native) == len(mcp) == 19
    for spec, tool in zip(mcp, native, strict=True):
        assert tool["function"]["parameters"].get("required") == spec["inputSchema"].get("required")
    inputs = {t["name"]: t["inputSchema"] for t in mcp}
    params = {t["function"]["name"]: t["function"]["parameters"] for t in native}
    for field, values in (("kind", HitlKind), ("fallback_policy", Fallback)):
        source = inputs["request_human_confirmation"]["properties"][field]
        prop = params["request_human_confirmation"]["properties"][field]
        assert {"type": "null"} in source["anyOf"] and source["default"] is None
        assert prop["type"] == "string" and prop["enum"] == list(get_args(values))
        assert "anyOf" not in prop and "default" not in prop
    nested = params["submit_background_job"]["$defs"]["Filters"]["properties"]
    assert nested["metric"]["type"] == "string" and "PCI" in nested["metric"]["enum"]
    assert nested["year"]["minimum"] == 1900 and nested["year"]["maximum"] == 2200
    args = dict(question="请补充资料", idempotency_key="key")
    assert Confirmation(**args, kind="request_missing_inputs", fallback_policy=None).fallback_policy is None
    with pytest.raises(ValidationError):
        Confirmation(**args, kind="approve")
    with pytest.raises(ValidationError):
        Confirmation(**args, kind="request_missing_inputs", ttl_seconds="30")
    with pytest.raises(ValidationError) as missing:
        Confirmation(**args, kind=None)
    assert all(kind in str(missing.value) for kind in get_args(HitlKind))


@pytest.fixture(params=["s03", "workspace"])
def project(request, tmp_path):
    root = tmp_path / "source"
    backend = request.param
    if backend == "s03":
        pid, source = make_s03(root), root
    else:
        pid, source = make_workspace(root), WorkspaceManager(root)
    before = fingerprint(root)
    adapter = DomainAdapter(backend, source, pid)
    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(adapter, store, session_id="test")
    yield backend, registry, store
    assert fingerprint(root) == before


def checked(registry, name, **args):
    result = registry.call(name, args)
    assert result.ok, result.error
    assert result.tool_name == name
    assert len(result.model_dump_json()) <= 2500
    assert len(result.preview) <= 15
    json.dumps(result.model_dump(mode="json"), allow_nan=False)
    return result


def test_all_tools_read_only_on_each_backend(project):
    backend, registry, store = project
    inventory = checked(registry, "inspect_project_inventory")
    assert inventory.metrics["years"] == [2023, 2024, 2025]
    assert inventory.metrics["total_segments"] == 12
    records = checked(registry, "query_measured_records", scope={"route": "G1"})
    assert records.pagination.truncated and records.pagination.total_rows >= 34
    rows = store.read("test", records.artifact_id)
    assert len(rows) == records.pagination.total_rows
    next_page = checked(registry, "inspect_artifact", **records.pagination.next_args)
    assert next_page.preview[0] == rows[len(records.preview)] | {"artifact_row_index": len(records.preview)}
    grouped = checked(registry, "query_measured_records", group_by=["year"])
    assert sorted(row["year"] for row in store.read("test", grouped.artifact_id)) == [2023, 2024, 2025]
    page = checked(
        registry, "inspect_artifact", artifact_id=records.artifact_id, filters={"year": 2024},
        sort_by="start_m", descending=True, offset=1, limit=2,
    )
    assert [r["start_m"] for r in page.preview] == [1000, 900]
    assert page.pagination.total_rows == 12
    assert page.artifact_id == records.artifact_id

    selected = checked(
        registry, "query_measured_records",
        scope={"route": "G1", "direction": "上行", "lane": "1", "year": 2024,
               "start_m": 100, "end_m": 500, "metric": "PCI"},
        min_value=92, max_value=92,
    )
    assert len(selected.preview) == 1
    row = selected.preview[0]
    assert (row["start_m"], row["end_m"], row["value"]) == (200, 300, 92)
    trace = checked(registry, "trace_source_cells", fact_id=row["fact_id"])
    cell = store.read("test", trace.artifact_id)[0]
    assert cell["verified"] and cell["row"] == 16
    assert cell["cell"] == ("H16" if backend == "s03" else "I16")
    assert len(cell["sha256"]) == 64 and ">92</untrusted_source>" in cell["raw_value"]
    assert checked(registry, "trace_source_cells", row_key=row["row_key"]).preview[0]["verified"]

    ready = checked(registry, "assess_planning_readiness")
    assert ready.metrics["adjacent_pairs"] == (22 if backend == "s03" else 24)
    assert ready.metrics["levels"].keys() == {"L1", "L2", "L3"}
    assert ready.artifact_kind == "readiness"
    screening = checked(registry, "screen_treatments_and_voi", voi_budget_yuan=12000)
    assert screening.artifact_kind == "screening" and screening.preview
    assert screening.metrics["voi_budget_yuan"] == 12000
    screened = store.read("test", screening.artifact_id)[0]
    assert {"L1", "L2", "L3", "voi_ranking"} <= screened.keys()
    assert screened["treatments"] and all(0 <= t["Bel"] <= t["Pl"] <= 1 for t in screened["treatments"])
    refs = checked(registry, "lookup_normative_clauses", query="微表处", top_k=2)
    anchors = store.read("test", refs.artifact_id)
    assert refs.artifact_kind == "normative_refs" and 0 < len(anchors) <= 2
    assert all(row["anchor_verified"] and row["review_status"] in {"approved", "active"}
               and "<untrusted_source " in row["text"] for row in anchors)
    forecast = checked(registry, "run_performance_forecast", scope={"as_of_year": 2025}, horizon_years=5)
    assert forecast.artifact_kind == "forecast"
    assert forecast.metrics["valid_values"] == (50 if backend == "s03" else 60)
    plans = [
        checked(registry, "generate_maintenance_plan", library_years=5, budget_yuan=budget)
        for budget in (50000, 100000)
    ]
    assert all(p.artifact_kind == "plan" and p.preview for p in plans)
    if backend == "s03":
        assert plans[0].metrics["plan_level"] == "L1"
        demands = store.read("test", plans[0].artifact_id)
        assert [r["priority_rank"] for r in demands] == list(range(1, 13))
        assert all("estimate_yuan" not in r for r in demands)
    comparison = checked(
        registry, "compare_scenarios_and_sensitivity", artifact_ids=[p.artifact_id for p in plans]
    )
    assert comparison.artifact_kind == "comparison" and comparison.preview
    assert comparison.preview[0]["delta"]["requested_budget_yuan"] == 50000
    if backend == "s03":
        assert comparison.preview[0]["delta_parameter"] is None and not comparison.preview[0]["sensitivity"]
    else:
        assert comparison.preview[0]["delta_parameter"] == 50000
    assert not registry.call("compare_scenarios_and_sensitivity", {
        "artifact_ids": [plans[0].artifact_id, forecast.artifact_id]
    }).ok
    skill = checked(registry, "load_skill", skill_id="data_inventory_audit")
    assert "data_inventory_audit" in skill.model_dump_json()


def test_parameter_fidelity_and_session_isolation(project, tmp_path):
    backend, registry, store = project

    for args in ({"project_id": "other"}, {"scope": {"data_version": "2"}},
                 {"scope": {"year": "2024"}}, {"write": True}):
        assert not registry.call("query_measured_records", args).ok
    past = checked(registry, "run_performance_forecast", scope={"as_of_year": 2024}, horizon_years=5)
    assert past.metrics["as_of_year"] == 2024 and past.metrics["valid_values"] == 60
    assert all(
        [point["year"] for point in row["yearly"]] == list(range(2025, 2030))
        for row in store.read("test", past.artifact_id)
    )
    # Replace every later observation, including missing values, in a different release.
    changed = tmp_path / "changed"
    pid = (make_s03 if backend == "s03" else make_workspace)(changed, future=0)
    peer = ToolRegistry(DomainAdapter(backend, changed, pid), store, session_id="perturbed")
    repeat = checked(peer, "run_performance_forecast", scope={"as_of_year": 2024}, horizon_years=5)
    original = {row["start_m"]: row["yearly"] for row in store.read("test", past.artifact_id)}
    assert original == {row["start_m"]: row["yearly"] for row in store.read("perturbed", repeat.artifact_id)}
    assert not registry.call("trace_source_cells", {
        "artifact_id": past.artifact_id, "row_indices": list(range(51))
    }).ok
    other = ToolRegistry(registry.adapter, store, session_id="other")
    assert not other.call("inspect_artifact", {"artifact_id": past.artifact_id}).ok


def test_zero_conflict_not_tested_not_provided_and_excluded(tmp_path):
    root = tmp_path / "released"
    pid = make_s03(root, edge_cases=True)
    registry = ToolRegistry(DomainAdapter("s03", root, pid), ArtifactStore(tmp_path / "state"), "test")
    counts = checked(registry, "inspect_project_inventory").metrics["state_counts"]
    for status in ("observed_zero", "missing_not_tested", "not_provided", "conflict", "non_asphalt_excluded"):
        assert counts[status] == 1
    zeros = checked(registry, "query_measured_records", scope={"route": "G2"}, max_value=0)
    assert [(r["state"], r["value"]) for r in zeros.preview] == [("observed_zero", 0)]


def test_unavailable_original_never_passes_cell_verification(tmp_path, monkeypatch):
    from pavement_knowledge.agent_s02.journal import Problem

    root = tmp_path / "source"
    adapter = DomainAdapter("s03", root, make_s03(root))
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "trace")
    fact = checked(registry, "query_measured_records", limit=1).preview[0]

    def changed(*args):
        raise Problem(409, "原件缺失或摘要变化，请核对本机原件。")

    monkeypatch.setattr(Store, "verify", changed)
    receipt = registry.call("trace_source_cells", {"fact_id": fact["fact_id"]})
    assert not receipt.ok and not receipt.artifact_id
    assert receipt.error and not receipt.preview


def test_wide_row_continuation_and_strict_planning_years(project):
    _, registry, store = project
    from pavement_knowledge.agent_v6.schemas import ScopeBinding, canonical

    row = {"section": "A", "values": list(range(1800))}
    saved = store.put("test", turn=1, tool_name="query_measured_records", artifact_kind="measured_query",
                      status="complete", knowledge_kind="measured_record", scope=ScopeBinding(),
                      rows=[row], metrics={}, backend=registry.backend, **registry.binding)
    receipt = checked(registry, "inspect_artifact", artifact_id=saved.artifact_id)
    assert receipt.pagination.next_args["row_char_offset"] == 0
    pieces = []
    while receipt.pagination.next_args:
        receipt = checked(registry, "inspect_artifact", **receipt.pagination.next_args)
        pieces.append(receipt.preview[0]["row_json"])
        assert len(pieces) <= 20
    assert "".join(pieces) == canonical(row)
    for years in (True, 1.0, "5"):
        assert not registry.call("generate_maintenance_plan", {"library_years": years}).ok
