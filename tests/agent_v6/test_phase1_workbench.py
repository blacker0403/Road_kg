"""End-to-end P0 contracts using only isolated projects, sessions and approvals."""
from hashlib import sha256
from io import BytesIO
import json

from fastapi.testclient import TestClient
from openpyxl import load_workbook
import pytest

from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.project_memory import ProjectMemoryStore
from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from tests.agent_v6.test_server_v6 import API, BASE, PROJECTS, chat, ok, receipt_of, workbench


@pytest.fixture
def local(tmp_path):
    with TestClient(workbench(tmp_path)) as c:
        c.headers.update({"Origin": "http://testserver", "X-V6-Host-Token": ok(c.get(API+"/health"))["host_token"]})
        yield c


def create_project(client, route="G80", *, purpose="portfolio"):
    data = ["路线编码,单元编号,方向,车道,起点桩号,终点桩号,路面类型,检测年份,PCI,RQI,RDI,PBI,SRI,PQI"]
    for i in range(5):
        data.append(f"{route},U{i},上行,1,{86800+i*400},{87200+i*400},沥青,2025,68,85,81,90,{55 if i == 0 else 90},74")
    content = ("\n".join(data) + "\n").encode("utf-8-sig")
    staged = ok(client.post(PROJECTS+"/upload", files={"file": ("inspection.csv", content)}))
    payload = dict(staging_token=staged["staging_token"], mapping=staged["proposal"]["mapping"],
                   purpose=purpose, parameters={}, display_name="本地试排")
    project = ok(client.post(PROJECTS+"/confirm_mapping", json=payload))
    return project["project_id"], sha256(content).hexdigest()


def session(c, pid, **options):
    return ok(c.post(BASE, json={"project_id": pid, **options}))


def ui_session(c, pid):
    versions = ok(c.get(API + "/health"))["ui_defaults"]
    assert versions == {"forecast_version": "v3_4", "decision_version": "v4_1"}
    return session(c, pid, stack_profile="research_v4", **versions)


def approve(c, sid, request):
    return ok(c.post(f"{BASE}/{sid}/hitl/{request['request_id']}/decide",
                     json=dict(action="approve", reviewer="项目工程师")))["session"]


def test_new_session_uses_adaptive_template_but_explicit_profiles_and_legacy_resumes_survive(local, tmp_path):
    pid = "road_kg_default"
    latest = ui_session(local, pid)
    assert (latest.get("forecast_version"), latest.get("decision_version")) == ("v3_4", "v4_1")
    bare = session(local, pid)
    assert "decision_version" not in bare and "forecast_version" not in bare
    inherited = session(local, pid, stack_profile="research_v4")
    assert "decision_version" not in inherited and "forecast_version" not in inherited
    for forecast, decision in [("v3_1", "v3"), ("v3_3", "v4"), ("v3_1", "v4_1")]:
        pinned = session(local, pid, forecast_version=forecast, decision_version=decision)
        assert (pinned["forecast_version"], pinned["decision_version"]) == (forecast, decision)
        sid = pinned["session_id"]
        stored = ok(local.get(f"{BASE}/{sid}"))
        with TestClient(workbench(tmp_path)) as reopened:
            assert ok(reopened.get(f"{BASE}/{sid}"))["state"] == stored["state"]


@pytest.mark.parametrize("forecast,skills", [("v3_4", True), ("v3_4", False), ("v3_1", True), ("v3_1", False)])
def test_new_plan_guidance_and_byte_exact_earlier_prompt_resume(forecast, skills):
    flags = FeatureFlags(default_forecast_version=forecast, default_decision_version="v4_1",
                         prompt_variant="workbench", enable_skills=skills)
    current = ContextManager(flags=flags)
    prompt = current.system["content"]
    assert "library_years=1" in prompt and "annual_budget_yuan" in prompt
    assert "highway_grade" in prompt and "重复" in prompt
    base, marker, suffix = prompt.partition("\n<skill_catalog>")
    previous = base.partition("\n\n## 本次规划的年限和资金")[0] + marker + suffix
    restored = ContextManager(flags=flags, saved_system_prompt=previous, saved_tools=current.tools)
    assert restored.system["content"] == previous != prompt
    assert ContextManager(flags=flags, saved_system_prompt="篡改"+previous).system["content"] == prompt
    assert ContextManager().prefix_sha256 == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


@pytest.mark.parametrize("skills", [True, False])
def test_frozen_legacy_forecast_schema_restores_only_its_matching_planning_prefix(skills):
    flags = FeatureFlags(default_forecast_version="v3_4", default_decision_version="v4_1",
                         prompt_variant="workbench", enable_skills=skills)
    legacy = ContextManager(flags=flags.model_copy(update={"default_forecast_version": "v3_1"}))
    current = ContextManager(flags=flags)
    old = legacy.system["content"]
    resumed = ContextManager(flags=flags, saved_tools=legacy.tools, saved_system_prompt=old)
    assert resumed.prefix_bytes == legacy.prefix_bytes
    assert resumed.prompt_snapshot.flags_sha256 == flags.flags_sha256
    assert ContextManager(flags=flags, saved_tools=current.tools, saved_system_prompt=old).system == current.system
    edited = old.replace("library_years=1", "library_years=5")
    assert edited != old
    assert ContextManager(flags=flags, saved_tools=legacy.tools, saved_system_prompt=edited).system["content"] != edited


def memory(tmp_path, version="p1"):
    return ProjectMemoryStore(tmp_path, backend="workspace", project_id="north", data_version="2025",
                              parameter_version=version)


def propose(store, kind, payload, **fields):
    return store.propose_project_memory(source_session_id="session", source_turn=1,
                                        kind=kind, payload=payload, **fields)


def test_confirmed_update_supersedes_only_its_scope_period_and_budget_kind(tmp_path):
    store = memory(tmp_path)
    cap = dict(fiscal_year=2026, budget_yuan=10_000_000, horizon_years=1)
    first = propose(store, "annual_budget_cap", cap)
    store.confirm_memory(first.event_id, reviewer="engineer")
    duplicate = propose(store, "annual_budget_cap", cap)
    assert (duplicate.event_id, duplicate.status) == (first.event_id, "confirmed")
    assert len(store.state().events) == 2
    updated = propose(store, "annual_budget_cap", cap | dict(budget_yuan=8_000_000))
    assert store.state().effective_premises({}, 2026)[0].event_id == first.event_id
    after = store.confirm_memory(updated.event_id, reviewer="engineer")
    assert after.records[0].status == "superseded" and after.records[1].supersedes_id == first.event_id
    whole = propose(store, "annual_budget_cap", cap | dict(budget_yuan=50_000_000, horizon_years=5))
    final = store.confirm_memory(whole.event_id, reviewer="engineer")
    assert len(final.effective_premises({}, 2026)) == 2 and not final.detect_conflicts()
    assert memory(tmp_path, "new").state().staleness_alerts("2025", "new")
    old = store.rollback_memory_version("kv_0001")
    assert [e.event_id for e in old.effective_premises({}, 2026)] == [first.event_id]


def test_grade_updates_are_typed_and_unrelated_notes_do_not_conflict(tmp_path):
    store = memory(tmp_path)
    for note in ("需要下雨后复查", "本次用参考上限价"):
        item = propose(store, "engineering_note", {"topic": "工程备注", "note": note})
        store.confirm_memory(item.event_id, "host")
    for grade in ("expressway", "class_1"):
        item = propose(store, "confirmed_field_definition",
                       dict(field_name="highway_grade", canonical_meaning=grade, score_version="v1", unit="grade"),
                       scope_summary={"route": "G80", "start_m": 0, "end_m": 400})
        store.confirm_memory(item.event_id, "host")
    current = store.state()
    assert not current.detect_conflicts()
    assert [e.status for e in current.records] == ["confirmed", "confirmed", "superseded", "confirmed"]


def test_engineer_confirmation_updates_same_session_without_rewriting_project(local, tmp_path):
    pid, original = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    url = f"{PROJECTS}/{pid}/parameters"
    before = ok(local.get(url))
    assert before["highway_grades"][0]["grade_source"] == "route_inferred_l1"
    first = chat(local, sid, "登记工程前提：G80公路技术等级为一级公路")["session"]
    accepted = approve(local, sid, first["hitl_requests"][-1])
    assert not accepted["read_only"] and not accepted["memory"]["conflicts"]
    again = chat(local, sid, "登记工程前提：G80公路技术等级为一级公路")["session"]
    assert len(again["memory"]["records"]) == 1 and len(again["hitl_requests"]) == 1
    assert "无需重复确认" in again["turns"][-1]["answer"]
    for amount in (1200, 2000):
        draft = chat(local, sid, f"登记预算前提：2026年度全年{amount}万元")["session"]
        accepted = approve(local, sid, draft["hitl_requests"][-1])
        assert not accepted["memory"]["conflicts"]
    plan = receipt_of(chat(local, sid, "请重排2026年年度养护项目库")["turn"], "plan")
    assert plan["ok"] and plan["metrics"]["horizon_years"] == 1
    assert plan["metrics"]["yearly_panel"][0]["cap_yuan"] == 20_000_000
    assert plan["metrics"]["scheduled_sections"] > 0
    assert all(r["grade_source"] == "engineer_confirmed" and r["highway_grade_code"] == "class_1"
               for r in plan["l2_preview"])
    assert ok(local.get(url))["expected_version"] == before["expected_version"]
    assert sha256((tmp_path/"projects"/pid/"originals"/"inspection.csv").read_bytes()).hexdigest() == original
    rolled = ok(local.post(f"{BASE}/{sid}/memory/rollback", json={"knowledge_version": "kv_0000"}))
    assert not rolled["memory"]["records"]
    replanned = receipt_of(chat(local, sid, "2026年度养护项目库，总预算100万元")["turn"], "plan")
    assert all(r["grade_source"] == "route_inferred_l1" for r in replanned["l2_preview"])


def test_annual_and_multiyear_limits_survive_preview_save_and_export(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    for question, horizon, total, caps in [
        ("编2026年全网年度养护项目库，全年合计2,000万元", 1, 20_000_000, [20_000_000]),
        ("编五年规划，总预算5,000万，每年1,000万", 5, 50_000_000, [10_000_000]*5),
        ("另编五年规划，只设总预算5,000万元", 5, 50_000_000, [None]*5),
    ]:
        turn = chat(local, sid, question)["turn"]
        receipt = receipt_of(turn, "plan")
        m = receipt["metrics"]
        assert receipt["ok"] and m["decision_version"] == "v4_1"
        assert m["horizon_years"] == horizon and m["total_budget_yuan"] == total
        assert [y["cap_yuan"] for y in m["yearly_panel"]] == caps
        assert m["scheduled_sections"] > 0 and m["safety_review_units"] >= 1
        assert "总预算上限" in turn["answer"] and "各年资金上限" in turn["answer"]
        artifact = f"{BASE}/{sid}/artifacts/{receipt['artifact_id']}"
        preview = ok(local.get(artifact+"/template_view"))
        assert [y["cap_yuan"] for y in preview["yearly_panel"]] == caps
        assert preview["unit_schedule"][0]["safety_status"] == "需安全专项复核"
        assert preview["metadata"]["safety_review_units"] == m["safety_review_units"]
        wb = load_workbook(BytesIO(local.get(artifact+"/export.xlsx").content), read_only=True)
        assert dict((r[0], r[1]) for r in wb.worksheets[3].values if r[0]).get("安全专项复核单元数", 0) or any(
            "安全" in str(a[0]) and a[1] == m["safety_review_units"] for a in wb.worksheets[3].values)
        body = dict(session_id=sid, artifact_id=receipt["artifact_id"], expected_data_version=m["data_version"],
                    expected_parameter_version=m["parameter_version"])
        saved = ok(local.post(f"{PROJECTS}/{pid}/libraries/save_from_artifact", json=body))
        version = ok(local.get(f"{PROJECTS}/{pid}/libraries/{saved['library_id']}"))
        assert version["summary"]["yearly_panel"] == m["yearly_panel"]
        assert version["summary"]["safety_review_units"] == m["safety_review_units"]
        assert local.get(saved["export_url"]).content == local.get(artifact+"/export.csv").content


def test_annual_target_year_is_not_a_survey_year():
    got = _route_workbench("2026年度，全年2000万元，编制养护项目库", origin=2025)
    assert got["library_years"] == 1 and not got.get("scope", {}).get("as_of_year")


def save_request(sid, plan):
    m = plan["metrics"]
    return dict(session_id=sid, artifact_id=plan["artifact_id"], expected_data_version=m["data_version"],
                expected_parameter_version=m["parameter_version"])


def test_saved_trial_paging_restart_replay_and_closed_periods(local, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    plan = receipt_of(chat(local, sid, "编五年项目库，总额5000万元，2026年1000万元，2027年0元，"
                           "2028年700万元，2029年800万元，2030年1500万元")["turn"], "plan")
    assert plan["ok"]
    path = f"{PROJECTS}/{pid}/libraries"
    body = save_request(sid, plan)
    assert local.post(path+"/save_from_artifact", json=body | {"expected_parameter_version": "old"}).status_code == 409
    run = DomainAdapter.execute

    def drift(*args, **kwargs):
        result = run(*args, **kwargs)
        result.rows[-1]["grade_source"] = "changed"
        return result

    with monkeypatch.context() as patch:
        patch.setattr(DomainAdapter, "execute", drift)
        assert local.post(path+"/save_from_artifact", json=body).status_code == 422
        assert ok(local.get(path))["saved_libraries"] == 0
    saved = ok(local.post(path+"/save_from_artifact", json=body))
    target = path+"/"+saved["library_id"]
    with TestClient(workbench(tmp_path)) as reopened:
        index, = ok(reopened.get(path))["libraries"]
        assert index["decision_version"] == "v4_1" and index["include_ancillary_cost"] is False
        assert index["annual_caps_yuan"] == [10_000_000, 0, 7_000_000, 8_000_000, 15_000_000]
        assert index["total_budget_yuan"] == 50_000_000
        assert index["yearly_panel"] == plan["metrics"]["yearly_panel"]
        rows = []
        for offset in (0, 2, 4):
            page = ok(reopened.get(target, params={"offset": offset, "limit": 2}))
            assert page["offset"] == offset and page["count"] == 5
            rows.extend(page["rows"])
        assert rows == [{k: v for k, v in r.items() if k != "artifact_row_index"} for r in plan["l2_preview"]]
        assert ok(reopened.get(target, params={"year": 2027}))["count"] == 0
        assert reopened.get(target, params={"year": 2025}).status_code == 422
        assert ok(reopened.get(target, params={"status": "拟安排"}))["count"] == plan["metrics"]["scheduled_units"]
        assert ok(reopened.get(target, params={"offset": 5}))["rows"] == []
        wb = load_workbook(BytesIO(reopened.get(saved["xlsx_url"]).content), read_only=True)
        assert [wb.worksheets[3].cell(i, 2).value for i in range(12, 16)] == [
            index[k] for k in ("cement_isolated_units", "special_structure_units", "quarantined_units", "safety_review_units")]
        assert reopened.get(saved["export_url"]).content == local.get(
            f"{BASE}/{sid}/artifacts/{plan['artifact_id']}/export.csv").content


def test_confirmed_memory_replay_survives_a_save_but_not_rollback(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    draft = chat(local, sid, "登记预算前提：2026年度全年2000万元")["session"]
    approve(local, sid, draft["hitl_requests"][-1])
    plan = receipt_of(chat(local, sid, "重排2026年度养护项目库")["turn"], "plan")
    assert plan["metrics"]["annual_cap_sources"] == ["project_memory"]
    path = f"{PROJECTS}/{pid}/libraries"
    body = save_request(sid, plan)
    saved = ok(local.post(path+"/save_from_artifact", json=body))
    assert saved["summary"]["planning_knowledge_version"] == "kv_0001"
    ok(local.post(f"{BASE}/{sid}/memory/rollback", json={"knowledge_version": "kv_0000"}))
    assert local.post(path+"/save_from_artifact", json=body).status_code == 409
    assert ok(local.get(path))["saved_libraries"] == 1
    assert local.get(saved["xlsx_url"]).status_code == 200


def test_save_replays_a_timed_incumbent_without_replacing_it_with_a_second_search(local, monkeypatch):
    from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    solve = planner._solve_unified_milp

    def interrupted(*a, **kw):
        allocation, _, _ = solve(*a, **kw)
        return allocation, "time_limit_incumbent", 0.0025

    with monkeypatch.context() as patch:
        patch.setattr(planner, "_solve_unified_milp", interrupted)
        plan = receipt_of(chat(local, sid, "编五年规划，总额5000万，每年1000万")["turn"], "plan")
    assert plan["metrics"]["solver_status"] == "time_limit_incumbent"
    search = planner.SectionModel.solve

    def check_solve(*args, **kwargs):
        assert kwargs.get("time_limit") is None, "A second, time-limited optimization can pick a different incumbent."
        return search(*args, **kwargs)

    monkeypatch.setattr(planner.SectionModel, "solve", check_solve)
    saved = ok(local.post(f"{PROJECTS}/{pid}/libraries/save_from_artifact", json=save_request(sid, plan)))
    assert saved["summary"]["solver_status"] == "time_limit_incumbent" and saved["summary"]["mip_gap"] == 0.0025


@pytest.mark.parametrize("text,years,total,caps", [
    ("编2026年度项目库，全年2,000万元", 1, 20_000_000, [20_000_000]),
    ("编五年项目库，总额5000万，每年1000万", 5, 50_000_000, [10_000_000]*5),
    ("编五年项目库，总额5000万", 5, 50_000_000, [None]*5),
])
def test_ui_native_call_obeys_explicit_horizon_and_budget_despite_model_defaults(
        local, monkeypatch, text, years, total, caps):
    from pavement_knowledge.agent_v6.subagents import _offline_specialist
    from pavement_knowledge.agent_v6.transport import Endpoint, MODEL, qwen, wire_bytes
    from tests.agent_v6.test_s01_replay_loop import calls

    def exchange(endpoint, body):
        request = json.loads(body)
        messages = request["messages"]
        if "delivery_reviewer" in messages[1]["content"]:
            reply = _offline_specialist(messages, request["tools"])
        elif messages[-1]["role"] == "tool":
            receipt, _ = json.JSONDecoder().raw_decode(messages[-1]["content"])
            assert receipt["ok"] and receipt["metrics"]["annual_caps_yuan"] == caps
            assert "replay_inputs" not in receipt["metrics"]
            reply = {"content": json.dumps(dict(answer="试编完成，按参考价估算，施工条件待核。",
                deliverables=["plan"], artifact_ids=[receipt["artifact_id"]], horizon_years=years,
                budget_yuan=total, plan_level=receipt["metrics"]["plan_level"]), ensure_ascii=False)}
        else:
            reply = calls(("p", "generate_maintenance_plan", {
                "library_years": 5, "budget_yuan": 50_000_000, "annual_budget_yuan": 50_000_000}))
        finish = "tool_calls" if "tool_calls" in reply else "stop"
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(finish_reason=finish, message={"role": "assistant", **reply})]))

    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("offline.invalid", 443, "127.0.0.1", "fixture-only"))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    pid, _ = create_project(local)
    sid = session(local, pid, mode="qwen", stack_profile="research_v4", **ok(local.get(API+"/health"))["ui_defaults"])["session_id"]
    turn = chat(local, sid, text)["turn"]
    receipt = receipt_of(turn, "plan")
    assert receipt["ok"] and not turn["failure_reason"] and receipt["artifact_id"] in turn["deliverables"]
    m = receipt["metrics"]
    assert m["horizon_years"] == years and m["total_budget_yuan"] == total
    assert m["annual_caps_yuan"] == caps == [p["cap_yuan"] for p in m["yearly_panel"]]


def test_confirmed_five_year_envelope_and_dated_limits_are_one_reusable_draft(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    message = "登记预算前提：2026至2030年五年合计5000万元，每年1000万元"
    proposal = chat(local, sid, message)["session"]
    draft = proposal["memory"]["records"][-1]
    assert draft["kind"] == "annual_budget_cap"
    assert draft["payload"] == dict(fiscal_year=2026, horizon_years=5, budget_yuan=50_000_000,
                                     annual_caps_yuan=[10_000_000]*5)
    duplicate = chat(local, sid, message)["session"]
    assert len(duplicate["memory"]["records"]) == len(duplicate["hitl_requests"]) == 1
    first = approve(local, sid, duplicate["hitl_requests"][-1])
    assert not first["memory"]["conflicts"]
    metrics = receipt_of(chat(local, sid, "按已确认条件重排五年养护项目库")["turn"], "plan")["metrics"]
    assert metrics["annual_caps_yuan"] == [10_000_000]*5 and metrics["total_budget_yuan"] == 50_000_000
    assert metrics["annual_cap_sources"] == ["project_memory"]*5 and metrics["budget_source"] == "project_memory"
    replacement = ("登记预算前提：五年总额5000万，2026年1000万，2027年0元，2028年700万，2029年800万，2030年1500万")
    update = chat(local, sid, replacement)["session"]
    second = approve(local, sid, update["hitl_requests"][-1])
    assert [r["status"] for r in second["memory"]["records"]] == ["superseded", "confirmed"]
    plan = receipt_of(chat(local, sid, "按已确认条件重排五年养护项目库")["turn"], "plan")
    assert plan["metrics"]["annual_caps_yuan"] == [10_000_000, 0, 7_000_000, 8_000_000, 15_000_000]
    assert not second["memory"]["conflicts"]


def test_updated_project_version_and_more_specific_grade_do_not_create_a_conflict(tmp_path):
    def confirm(store, grade, scope):
        draft = propose(store, "confirmed_field_definition",
                        dict(field_name="highway_grade", canonical_meaning=grade, score_version="v1", unit="grade"),
                        scope_summary=scope)
        return store.confirm_memory(draft.event_id, "host")
    confirm(memory(tmp_path, "p1"), "class_3", {})
    current = memory(tmp_path, "p2")
    confirm(current, "expressway", {})
    state = confirm(current, "class_1", {"route": "G80"})
    assert not state.detect_conflicts()
    assert len(state.staleness_alerts("2025", "p2")) == 1
    assert [r.status for r in state.records] == ["confirmed"]*3


def test_chat_cannot_apply_a_local_budget_to_a_different_route_or_entire_network():
    from pavement_knowledge.agent_v6.planning_premises import draft_from_request
    scoped = draft_from_request("登记预算前提：G80 路线2026年度全年300万元", ["G80", "S6"], 2025)
    assert scoped["kind"] == "annual_budget_cap" and scoped["scope_summary"] == {"route": "G80"}
    assert draft_from_request("登记预算前提：G99 路线2026年度300万元", ["G80", "S6"], 2025)["kind"] == "engineering_note"


def test_memory_calendar_checks_funded_years_and_rejects_malformed_limits(tmp_path):
    store = memory(tmp_path)
    payload = dict(fiscal_year=2026, horizon_years=3, budget_yuan=20000)
    for bad in ([10000, 0], [1, -1, 2], [1, True, 2], [0, 0, 0, 0]):
        with pytest.raises(ValueError):
            propose(store, "annual_budget_cap", payload | dict(annual_caps_yuan=bad))
    draft = propose(store, "annual_budget_cap", payload | dict(annual_caps_yuan=[10000, 0, None]),
                    scope_summary={"route": "G80"})
    state = store.confirm_memory(draft.event_id, "host")
    rows = [dict(route="G80", year=2026, allocated_yuan=5000), dict(route="G80", year=2028, allocated_yuan=5000),
            dict(route="S6", year=2027, allocated_yuan=8000)]
    assert not state.check_plan_against_memory({"allocations": rows})
    rows.append(dict(route="G80", year=2027, allocated_yuan=100))
    expected = dict(code="budget_exceeded", event_id=draft.event_id, fiscal_year=2027, over_yuan=100)
    assert state.check_plan_against_memory({"allocations": rows}) == [expected]
    assert state.check_plan_against_memory(dict(scope={"route": "G80"}, annual_spend_yuan={"2027": 100})) == [expected]
