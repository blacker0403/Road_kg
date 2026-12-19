"""End-to-end sessions against independent synthetic projects, including actual V5.3 solves."""
from contextlib import closing
import json
import re

from fastapi.testclient import TestClient
import httpx
import pandas as pd
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_4 import AgentV5_4, create_v5_4_app
from pavement_knowledge.agent_v5.orchestration_v5_4.task_ledger import (
    classify_edit, guard_form, relative_change, VersionConflict,
)
from pavement_knowledge.agent_v5.orchestration_v5_4.sql_artifact import ingest_attached, standard_query
from pavement_knowledge.agent_v5.orchestration_v5_4.schemas import ResumeRequest
from pavement_knowledge.agent_v5.data_onboarding import propose_schema_mapping
from pavement_knowledge.agent_v5.project_parameters import ParameterChange, save_parameters
from pavement_knowledge.agent_v5.library_store import Libraries
from pavement_knowledge.agent_v5.agentic_v5_3.verifier import WARNING
from test_orchestration_v5_4_protocol import packet, call

MICRO = "TRT_MICRO_SURFACING"
CAPS = [24000., 12000., 19000., 18000., 16000.]
MIXED = "逐条列出本年各路线按方向的检测里程和缺项，再编制五年规划"
PLAN = "对当前路网做五年自主规划"
EDIT = "五年总额下调一成，逐年上限保持不变，请比较项目影响"


def project(agent, *, funded=False, sensitive=False, name="playground"):
    rows = []
    for i in range(3 if sensitive else 6):
        for y in range(2026,2031):
            rows.append(dict(路线编码="星环甲" if i<3 else "星环乙",单元编号=f"ex-{i}",方向="下行" if i<4 else "上行",
                 车道="行车道",起点桩号=i*1000,终点桩号=(i+1)*1000,技术等级="二级公路",路面类型="沥青",结构类别="路基",
                 检测年份=y,PCI=88 if sensitive else 92, RQI=100 if sensitive else 91, RDI=100 if sensitive else 89,
                 SRI=100 if sensitive else 90, PBI=100 if sensitive else 92,PQI=79,MQI=78))
    if not funded:
        rows[-1]["PCI"] = None
    path = agent.root/(name+".csv")
    pd.DataFrame(rows).to_csv(path,index=False)
    meta = ingest_attached(agent.manager,agent.artifacts,name,path,propose_schema_mapping(path))
    if funded:
        params = dict(budget_yuan=60_000.,planning=dict(total_yuan=60_000.,annual_yuan=CAPS,
                      strategy="performance" if sensitive else "quality"))
        if sensitive:
            params["rates"] = {MICRO:dict(price_lo=1.,price_mid=1.,price_hi=1.,setup_yuan=0.,source="合成假设")}
        meta = save_parameters(agent.manager,meta,ParameterChange(expected_version=meta.parameter_version,parameters=params))
    return meta


def by_kind(turn, kind):
    return next(d for d in turn.deliverables if d.kind == kind)


def test_a_mixed_partial_and_local_synthesis(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a)
        sid = a.create_session(meta.project_id)
        turn = a.chat(MIXED, session_id=sid)
        lookup, gaps, planning = [by_kind(turn,k) for k in ("lookup_table","data_gaps","planning_loop")]
        assert lookup.delivery_status == gaps.delivery_status == "delivered"
        assert lookup.details["total_groups"] == 3 and lookup.details["record_count"] == 6
        assert gaps.details["pci_missing_count"] == 1 and len(a.artifacts.read(lookup.artifact_id)["rows"]) == 3
        assert planning.delivery_status == "paused_hitl" and planning.hitl_status == "HITL-1"
        assert (turn.op_status,turn.verify_status,turn.delivery_status,turn.hitl_status) == ("partial","passed","partial","HITL-1")
        assert turn.checkpoint.completed == ["lookup_table","data_gaps"] and turn.checkpoint.missing
        assert not a.ledger(sid).base_candidate_id and not Libraries(a.manager).index(meta.project_id)


def test_blocked_egress_still_serves_local_read_only_aggregate(tmp_path):
    def forbidden(_):
        pytest.fail("no transport allowed")
    with closing(AgentV5_4(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(forbidden))) as a:
        meta = project(a)
        sid = a.create_session(meta.project_id)
        result = a.chat("按路线查表并汇总里程。api_key=synthetic-private-token",session_id=sid)
        assert result.local_only and result.delivery_status == "delivered"
        assert by_kind(result,"lookup_table").artifact_id and a.client.ledger.calls == 0
        assert "synthetic-private-token" not in result.model_dump_json()
        assert not any(b"synthetic-private-token" in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())


@pytest.mark.parametrize("field", ["budget","annual_yuan","total_yuan","route_id","scope","horizon","metric",
                                    "model","excluded_treatments","decay_model","unknown_condition"])
def test_experiment_6_3_recompute(field):
    assert classify_edit({field},pruned=False) == "Recompute"


def test_exact_arithmetic_reuse_and_form_guard():
    assert relative_change(12345.67,"总额下调一成") == 11111.10
    assert relative_change(60000,"降低 10%") == 54000
    assert classify_edit({"page","sort"}) == "Reuse"
    assert classify_edit({"display_threshold"},pruned=False) == "Reuse"
    assert classify_edit({"display_threshold"},pruned=True) == "Recompute"
    initial = dict(mandate="核对单线",scope=["星环甲"],baseline="原预览",mode="five_year",annual_yuan=CAPS,total_yuan=60000)
    switched = guard_form(initial,{"mode":"annual","scope":["星环乙"],"budget_yuan":28000,"total_yuan":9})
    assert switched == dict(mandate="核对单线",scope=["星环甲"],baseline="原预览",mode="annual",budget_yuan=28000)
    assert "budget_yuan" not in guard_form(switched,{"mode":"five_year","total_yuan":50000})
    assert initial["total_yuan"] == 60000


def test_b_recompute_keeps_annual_caps_and_survives_restart(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a,funded=True)
        sid = a.create_session(meta.project_id)
        original = a.chat("仅查星环甲的五年试排",session_id=sid,expected_version=meta.parameter_version)
        assert original.hitl_status == "HITL-3", original.answer
        base = original.recommendation["recommended_candidate_id"]
        old = a.candidate_preview(sid,base)
        assert old["summary"]["route_id"] == "星环甲"
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        assert a.candidate_preview(sid,base) == old
        changed = a.chat(EDIT,session_id=sid)
        item = by_kind(changed,"constraint_delta")
        assert item.delivery_status == "delivered" and item.details["classifier"] == "Recompute", changed.answer
        assert item.details["before"]["total_yuan"] == 60_000 and item.details["after"]["total_yuan"] == 54_000
        assert item.details["after"]["annual_yuan"] == CAPS and item.details["after"]["route_id"] == "星环甲"
        assert item.details["base_candidate_id"] == base
        assert "solve_constrained_variant" in changed.steps and item.artifact_id
        assert "annual_passed_mileage_delta" in item.details["comparison"]
        assert a.manager.get_project(meta.project_id).parameter_version == meta.parameter_version
        assert a.candidate_preview(sid,base) == old and not Libraries(a.manager).index(meta.project_id)
        assert any(c.provenance=="scenario_temp" and c.value==54000 for c in a.ledger(sid).constraints)


def test_edit_without_baseline_asks_instead_of_guessing(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a,funded=True)
        turn = a.chat(EDIT,session_id=a.create_session(meta.project_id))
        assert "基准" in turn.answer and "solve_constrained_variant" not in turn.steps


def test_c_native_loop_high_sensitivity_and_branch(tmp_path):
    requests = []
    steps = [
        ("load_skill",dict(skill_id="marginal_and_sensitivity")),
        ("benchmark_decay_models",{}), ("generate_baseline_program",{}),
        ("optimize_program_exchange",dict(base_candidate_id="C1")),
        ("compute_gap_lower_bound",dict(candidate_id="C1")),
        ("run_sensitivity_probe",dict(candidate_id="C1",treatment_id=MICRO)),
        ("trace_unit_samples",dict(candidate_id="C2",focus="changed_unit")),
        ("request_human_checkpoint",{}),
        ("compare_candidate_plans",dict(candidate_ids=["C1","C2","C3"])),
        ("compute_gap_lower_bound",dict(candidate_id="C3")),
        ("submit_recommendation",dict(candidate_id="C3")),
    ]

    def mock(request):
        body = json.loads(request.content)
        requests.append(body)
        schema = body["response_format"]["json_schema"]["name"]
        if schema == "IntentEnvelope":
            result = packet('{"kind":"deliver","deliverables":["planning_loop"]}')
        elif schema == "SynthesisPayload":
            result = packet('{"explanation":"请核对推荐依据 [E1]","citations":["E1"]}')
        else:
            name, args = steps.pop(0)
            if name in ("submit_recommendation","request_human_checkpoint"):
                result = packet(json.dumps({"action":name,**args}))
            else:
                result = packet(calls=[call(name, f"action-{len(requests)}", json.dumps(args))])
        return httpx.Response(200,json=result)

    with closing(AgentV5_4(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(mock))) as a:
        meta = project(a,funded=True,sensitive=True)
        sid = a.create_session(meta.project_id)
        paused = a.chat("对本年度项目自主规划并检查敏感性",session_id=sid,expected_version=meta.parameter_version)
        assert paused.hitl_status == "HITL-2" and paused.recommendation is None, paused.answer
        assert WARNING in paused.warnings and "run_sensitivity_probe" in paused.steps
        assert "load_skill" in paused.steps and "trace_unit_samples" in paused.steps
        request = dict(choice="exclude_treatment",expected_version=meta.parameter_version,
                       checkpoint_id=paused.checkpoint.checkpoint_id, dedupe_key="one-click",excluded_treatments=[MICRO])
        for key in ("checkpoint_id","expected_version"):
            with pytest.raises(VersionConflict):
                a.resume_hitl(sid,request | {key:"stale"})
        final = a.resume_hitl(sid,request)
        assert final.hitl_status == "HITL-3" and final.verify_status == "passed" and not steps, final.answer
        assert a.resume_hitl(sid,request) == final and WARNING in final.warnings
        with pytest.raises(VersionConflict):
            a.resume_hitl(sid,request | {"choice":"continue"})
        chosen = final.recommendation["recommended_candidate_id"]
        assert chosen == "C3"
        assert MICRO in a.candidate_preview(sid,chosen)["summary"]["candidate_constraints"]["excluded_treatments"]
        assert not any(row["is_counterfactual"] for row in by_kind(final,"planning_loop").details["candidates"])
        assert not Libraries(a.manager).index(meta.project_id)
        assert any(e["stage"]=="decide_v5_3_step" for e in a.client.events)
        encoded = json.dumps(requests,ensure_ascii=False)
        assert "星环甲" not in encoded and "ex-0" not in encoded and "source_locator" not in encoded
        assert any(m["role"]=="tool" and "decision_heuristics" in m["content"] for b in requests for m in b["messages"])
        assert all(sum(m["role"]=="user" for m in b["messages"])==1 for b in requests)
        assert all(sum(m["role"]=="system" for m in b["messages"])==1 for b in requests)


def test_routes_hitl1_cas_artifact_download_and_no_live_legacy(tmp_path):
    app = create_v5_4_app(db_dir=tmp_path)
    with TestClient(app) as client:
        meta = project(app.state.agent_v5_4)
        assert client.get("/api/v5_4/health").json()["read_only"]
        assert client.get("/api/v5/health").status_code == 200
        sid = client.post("/api/v5/sessions",json=dict(project_id=meta.project_id)).json()["session_id"]
        url = f"/api/v5_4/sessions/{sid}"
        result = client.post(url+"/chat", json={"message":MIXED}).json()
        assert result["hitl_status"] == "HITL-1"
        assert client.get(url+"/ledger").json()["revision"] == 1
        key = result["deliverables"][0]["artifact_id"]
        table = f"/api/v5_4/artifacts/{key}"
        for fmt in ("html", "csv", "json"):
            assert client.get(table, params={"format": fmt}).status_code == 404
        assert len(client.get(table, params={"sid": sid}).json()["rows"]) == 3
        assert b"lane_km" in client.get(result["deliverables"][0]["details"]["download_url"]).content
        assert client.post(f"/api/v5/sessions/{sid}/chat",json=dict(mode="live",message="禁止外发")).status_code == 403
        cp = result["checkpoint"]
        body = dict(checkpoint_id=cp["checkpoint_id"],expected_version=cp["expected_version"],dedupe_key="signed-save",
                    choice="confirm_parameters",parameters={"planning":{"total_yuan":60000.,"annual_yuan":CAPS}})
        assert client.post(url+"/hitl/resume",json=body|{"expected_version":"stale"}).status_code == 409
        saved = client.post(url+"/hitl/resume",json=body)
        assert saved.status_code == 200 and saved.json()["hitl_status"] == "HITL-3", saved.text[:600]
        assert client.post(url+"/hitl/resume",json=body).json() == saved.json()
        assert client.get(url+"/ledger").json()["parameter_version"] != meta.parameter_version
        assert saved.json()["deliverables"][0]["artifact_id"] == key
        tamper = app.state.agent_v5_4.artifacts.root/key/"table.json"
        tamper.chmod(0o600)
        tamper.write_bytes(b"{}")
        assert client.get(table, params={"sid": sid}).status_code == 409



def test_offline_branch_pause_and_reject_actual_project_change(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a,funded=True,sensitive=True)
        sid = a.create_session(meta.project_id)
        pause = a.chat("年度自主规划，检查敏感性后暂停确认分支",session_id=sid,expected_version=meta.parameter_version)
        assert pause.hitl_status=="HITL-2" and WARNING in pause.warnings
        new = save_parameters(a.manager,meta,ParameterChange(expected_version=meta.parameter_version,parameters=meta.parameters))
        cp = pause.checkpoint
        with pytest.raises(VersionConflict):
            a.resume_hitl(sid,dict(expected_version=cp.expected_version,checkpoint_id=cp.checkpoint_id,
                                   choice="continue",dedupe_key="rejected"))
        with pytest.raises(VersionConflict):
            a.resume_hitl(sid,dict(expected_version=new.parameter_version,checkpoint_id=cp.checkpoint_id,
                                   choice="continue",dedupe_key="rejected-2"))


def test_cli_dry_run_stays_separate_from_host(tmp_path,capsys):
    from scripts.agent_v5.run_v5_4_server import main
    main(["--db-dir",str(tmp_path),"--check"])
    assert json.loads(capsys.readouterr().out)["passed"]
    for port in ("8780","8782"):
        with pytest.raises(SystemExit):
            main(["--db-dir",str(tmp_path),"--port",port,"--check"])



def test_pending_plan_survives_side_query_and_renumbers_evidence(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a)
        first = a.chat(MIXED,project_id=meta.project_id)
        sid, cp = first.session_id, first.checkpoint
        pointer = by_kind(first,"lookup_table").artifact_id
        side = a.chat("查路况",session_id=sid)
        assert side.delivery_status=="delivered" and side.checkpoint == cp
        assert by_kind(a.ledger(sid),"lookup_table").artifact_id == pointer
        result = a.resume_hitl(sid,dict(choice="confirm_parameters",expected_version=cp.expected_version,
                    checkpoint_id=cp.checkpoint_id,dedupe_key="confirm-after-read",
                    parameters={"budget_yuan":99.,"planning":{"total_yuan":60000.,"annual_yuan":CAPS}}))
        assert result.hitl_status=="HITL-3"
        assert by_kind(result,"lookup_table").artifact_id == pointer
        ids = [eid for item in result.deliverables for eid in item.receipt_ids]
        assert len(set(ids)) == len(ids) == len(result.evidence)
        for kind in ("lookup_table","data_gaps"):
            assert result.evidence[by_kind(result,kind).receipt_ids[0]] == kind
        assert a.manager.get_project(meta.project_id).parameters.budget_yuan == meta.parameters.budget_yuan
        choices = ResumeRequest.model_json_schema()["properties"]["choice"]["enum"]
        assert set(result.checkpoint.choices) <= set(choices)


def test_registry_aliases_and_native_discovery_return_only_matching_scope(tmp_path):
    sent = []
    def peer(request):
        body = json.loads(request.content)
        sent.append(body)
        if len(sent)==1:
            return httpx.Response(200,json=packet(calls=[call("search_tools_and_skills","lookup-discovery",
                                                       '{"topic":"lookup"}')]))
        previous = body["messages"][-1]
        assert previous["role"]=="tool" and previous["tool_call_id"]=="lookup-discovery"
        assert "query_project_table" in previous["content"]
        route_alias = re.search(r"线路_\d+",body["messages"][1]["content"])[0]
        query = standard_query(2029,["route_id"],source="raw_attached_rows",
                filters=[dict(field="route_id",op="eq",value=route_alias),
                         dict(field="segment_id",op="eq",value="单元_1")])
        return httpx.Response(200,json=packet(calls=[call("query_project_table","query",query.model_dump_json())]))
    with closing(AgentV5_4(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(peer))) as a:
        meta = project(a)
        t = a.chat("仅查星环甲单元 ex-0 在 2029 年的检测里程",project_id=meta.project_id)
        assert len(sent)==2 and t.delivery_status=="delivered", t.answer
        assert sent[0]["tools"] == sent[1]["tools"]
        prefix = sent[0]["messages"][0]["content"]
        directory = json.loads(prefix.split("<skills>")[1].split("</skills>")[0])
        assert len(directory) == 8 and all(set(c) == {"name", "skill_id", "trigger", "exclude"} for c in directory)
        assert "先说明指标口径" not in prefix and "先说明指标口径" in sent[0]["messages"][-1]["content"]
        assert "下调一成" not in json.dumps(sent, ensure_ascii=False)
        observed = json.loads(sent[1]["messages"][-1]["content"])
        assert observed["runtime_status"]["available_tools"] == sorted(t["function"]["name"] for t in observed["tools"])
        item = by_kind(t,"lookup_table")
        assert item.details["record_count"] == 1 and item.details["effective_params"]["as_of_year"]==2029
        assert "ex-0" not in json.dumps(sent,ensure_ascii=False) and "星环甲" not in json.dumps(sent,ensure_ascii=False)


@pytest.mark.parametrize("change",["year","filter","group","source"])
def test_native_query_cannot_rewrite_request_or_drop_group(tmp_path,change):
    sent=[]
    def peer(request):
        sent.append(json.loads(request.content))
        route_alias = re.search(r"线路_\d+",sent[-1]["messages"][1]["content"])[0]
        query = standard_query(2030 if change=="year" else 2029,
            ["route_id"] if change=="group" else ["route_id","direction_code"],
            source="normalized_units" if change=="source" else "raw_attached_rows",
            filters=[] if change=="filter" else [dict(field="route_id",op="eq",value=route_alias)])
        return httpx.Response(200,json=packet(calls=[
            call("query_project_table",f"proposal-{len(sent)}",query.model_dump_json())]))
    with closing(AgentV5_4(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(peer))) as a:
        meta=project(a)
        t=a.chat("仅查星环甲 2029 年原表，按路线和方向统计检测里程",project_id=meta.project_id)
        assert t.delivery_status=="failed" and t.deliverables[0].error.stage=="binding"
        assert len(sent)==2
        expected = {"year":"as_of_year","filter":"filters","group":"group_by","source":"source_view"}
        assert t.deliverables[0].error.field_path == expected[change]
        assert not list(a.artifacts.root.glob("*/table.json"))



def test_legacy_json_agentic_driver_and_exact_tool_pairing(tmp_path):
    actions = [
        ("load_skill",{"skill_id":"data_triage"}),("benchmark_decay_models",{}),("generate_baseline_program",{}),
        ("optimize_program_exchange",{"base_candidate_id":"C1"}),
        ("compute_gap_lower_bound",{"candidate_id":"C1"}),
        ("run_sensitivity_probe",{"candidate_id":"C1","treatment_id":MICRO}),
        ("trace_unit_samples",{"candidate_id":"C2","focus":"changed_unit"}),
        ("submit_recommendation",{"candidate_id":"C1"})]
    requests=[]
    def peer(request):
        body=json.loads(request.content)
        requests.append(body)
        assert body["response_format"]=={"type":"json_object"} and "tools" not in body
        assert "chat_template_kwargs" not in body and "reasoning_content" not in json.dumps(body)
        for i,m in enumerate(body["messages"]):
            if m["role"]=="tool":
                assert body["messages"][i-1]["tool_calls"][0]["id"]==m["tool_call_id"]
        if len(requests)==1:
            value={"kind":"deliver","deliverables":["planning_loop"]}
        else:
            name, params = actions.pop(0)
            value={"tool":name,"arguments_json":json.dumps(params)}
        return httpx.Response(200,json=packet(json.dumps(value)))
    with closing(AgentV5_4(db_dir=tmp_path,mode="legacy_json",transport=httpx.MockTransport(peer))) as a:
        meta=project(a,funded=True,sensitive=True)
        result=a.chat("自主规划本年度项目",project_id=meta.project_id,expected_version=meta.parameter_version)
        assert result.delivery_status=="delivered" and result.recommendation and not actions, result.answer
        assert WARNING in result.warnings and result.hitl_status=="HITL-3"


@pytest.mark.parametrize("answer,citations",[
    ("不应出现的内容 [E999]",["E999"]),("不应出现的内容 875 元 [E1]",["E1"]),
    ("不应出现的内容",["E1"]),("不应出现的内容 [E2]",["E1"])])
def test_ungrounded_synthesis_never_revokes_local_tables(tmp_path,answer,citations):
    sent=[]
    def peer(request):
        body=json.loads(request.content)
        sent.append(body)
        value = ({"kind":"deliver","deliverables":["lookup_table","data_gaps"]} if len(sent)==1 else
                 {"explanation":answer,"citations":citations})
        return httpx.Response(200,json=packet(json.dumps(value)))
    with closing(AgentV5_4(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(peer))) as a:
        meta=project(a)
        t=a.chat("查表统计里程和缺项",project_id=meta.project_id)
        assert len(sent)==2 and t.delivery_status=="delivered" and "不应出现" not in t.answer
        assert by_kind(t,"lookup_table").artifact_id and "[E1]" in t.answer and "[E2]" in t.answer
        assert "source_locator" not in json.dumps(sent) and "ex-0" not in json.dumps(sent)
        assert all("不应出现" not in str(json.loads(row["body"])) for row in a.tasks.load(t.session_id)[1]["history"]
                   if row["speaker"]=="agent" and row.get("body"))



def test_upload_raw_only_workbench_paging_and_scope(tmp_path):
    app=create_v5_4_app(db_dir=tmp_path)
    with TestClient(app) as client:
        source=pd.DataFrame([dict(路线编码=r,单元编号=f"isolated-{i}",检测年份=2031,方向="同向",
                             起点桩号=0,终点桩号=100+i*10,PCI="未检测")
                             for i,r in enumerate(["样例南","样例北","样例西"])]).to_csv(index=False)
        staged=client.post("/api/v5/projects/upload",files={"file":("example.csv",source.encode(),"text/csv")}).json()
        args=dict(display_name="合成缺测项目",staging_token=staged["staging_token"],mapping=staged["proposal"]["mapping"])
        response=client.post("/api/v5_4/projects/confirm_mapping",json=args)
        assert response.status_code==200,response.text[:200]
        meta=response.json()
        sid=client.post("/api/v5_4/sessions",json={"project_id":meta["project_id"]}).json()["session_id"]
        url=f"/api/v5_4/sessions/{sid}"
        turn=client.post(url+"/chat",json={"message":MIXED}).json()
        assert turn["delivery_status"]=="partial"
        data={d["kind"]:d for d in turn["deliverables"]}
        assert data["lookup_table"]["details"]["record_count"]==3
        assert data["planning_loop"]["delivery_status"]=="blocked_missing_data"
        assert data["data_gaps"]["details"]["pci_missing_count"]==3
        key=data["lookup_table"]["artifact_id"]
        table=f"/api/v5_4/artifacts/{key}"
        assert client.get(table,params={"sid":"another-session"}).status_code==404
        page=client.get(table,params={"sid":sid,"page":2,"page_size":1,"sort":"record_length_m","order":"desc"})
        assert page.status_code==200 and page.json()["classifier"]=="Reuse"
        assert page.json()["rows"][0]["record_length_m"]==110 and page.json()["total_rows"]==3
        assert client.get(table,params={"sort":"unknown-field", "sid":sid}).status_code==422
        original=client.get(table, params={"sid":sid})
        assert len(original.json()["rows"])==3
        assert original.headers["X-Content-SHA256"]==data["lookup_table"]["details"]["sha256"]


def test_explicit_year_prevents_future_planning_while_delivering_history(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a,funded=True)
        result=a.chat("2028 年按路线查表统计里程，并试排五年规划",project_id=meta.project_id,
                      expected_version=meta.parameter_version)
        assert result.delivery_status=="partial" and result.recommendation is None
        assert by_kind(result,"lookup_table").details["as_of_year"]==2028
        assert by_kind(result,"planning_loop").error.field_path=="as_of_year"
        assert not any("baseline_program" in x for x in result.steps)



def test_delta_rejects_ambiguous_annual_target_and_changed_scope(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a,funded=True)
        first=a.chat("仅查星环甲的五年试排",project_id=meta.project_id,expected_version=meta.parameter_version)
        sid=first.session_id
        old=a.ledger(sid)
        for text in ("保持总额不变，年度预算下调一成","按星环乙五年总额下调一成"):
            t=a.chat(text,session_id=sid)
            assert "solve_constrained_variant" not in t.steps and "clarify" in [d.kind for d in t.deliverables]
            assert t.checkpoint==first.checkpoint
            assert a.ledger(sid).mission==old.mission
            assert any(c.provenance=="conflict" for c in a.ledger(sid).constraints)
        assert a.manager.get_project(meta.project_id).parameter_version==meta.parameter_version


def test_model_cannot_recommend_a_different_candidate_than_checked_for_gaps(tmp_path):
    seq=[("load_skill",{"skill_id":"data_triage"}),("benchmark_decay_models",{}),
         ("generate_baseline_program",{}),("optimize_program_exchange",{"base_candidate_id":"C1"}),
         ("compute_gap_lower_bound",{"candidate_id":"C1"})]
    def peer(request):
        schema=json.loads(request.content)["response_format"]["json_schema"]["name"]
        if schema=="IntentEnvelope":
            result=packet('{"kind":"deliver","deliverables":["planning_loop"]}')
        elif seq:
            op,params=seq.pop(0)
            result=packet(calls=[call(op,f"demo-{len(seq)}",json.dumps(params))])
        else:
            result=packet('{"action":"submit_recommendation","candidate_id":"C2"}')
        return httpx.Response(200,json=result)
    with closing(AgentV5_4(db_dir=tmp_path,profile="qwen4_native",transport=httpx.MockTransport(peer))) as a:
        meta=project(a,funded=True,sensitive=True)
        t=a.chat("年度自主规划",project_id=meta.project_id,expected_version=meta.parameter_version)
        assert t.recommendation is None and t.delivery_status=="failed",t.answer
        assert by_kind(t,"planning_loop").error.stage=="dependency"
        assert not a.ledger(t.session_id).mission


def test_existing_parameters_are_unconfirmed_until_explicitly_saved(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a)
        sid=a.create_session(meta.project_id)
        assert {c.provenance for c in a.ledger(sid).constraints}=={"unknown"}
        card=a.chat("年度自主规划",session_id=sid).checkpoint
        t=a.resume_hitl(sid,dict(expected_version=card.expected_version,checkpoint_id=card.checkpoint_id,
             choice="confirm_parameters",dedupe_key="human-only",parameters={"budget_yuan":34000.,
             "planning":{"annual_yuan":[999999.]*5,"total_yuan":900000.}}))
        saved=a.manager.get_project(meta.project_id)
        assert saved.parameters.planning.total_yuan is None and saved.parameters.budget_yuan==34000.
        assert "optimize_program_exchange" in t.steps and t.hitl_status=="HITL-3",t.answer
        assert any(c.field=="budget_yuan" and c.provenance=="project_confirmed" for c in a.ledger(sid).constraints)
        cp=t.checkpoint
        body=dict(choice="preview",dedupe_key="peek",expected_version=cp.expected_version,checkpoint_id=cp.checkpoint_id)
        v=a.resume_hitl(sid,body)
        assert v.hitl_status=="resolved" and v.delivery_status=="delivered" and v.checkpoint is None
        assert a.resume_hitl(sid,body)==v and not Libraries(a.manager).index(meta.project_id)



def test_native_lookup_first_does_not_drop_independent_gaps_or_paused_plan(tmp_path):
    sent=[]
    def peer(req):
        body=json.loads(req.content)
        sent.append(body)
        schema=body["response_format"]["json_schema"]["name"]
        if schema=="IntentEnvelope":
            q=standard_query(2030,["route_id","direction_code"],source="raw_attached_rows")
            response=packet(calls=[call("query_project_table","first-lookup",q.model_dump_json())])
        else:
            assert schema=="SynthesisPayload"
            assert any(m["role"]=="tool" and m["tool_call_id"]=="first-lookup" for m in body["messages"])
            assert "source_locator" not in json.dumps(body) and "ex-0" not in json.dumps(body)
            response=packet('{"explanation":"请复核缺项 [E3]。","citations":["E3"]}')
        return httpx.Response(200,json=response)
    with closing(AgentV5_4(db_dir=tmp_path,profile="qwen4_native",transport=httpx.MockTransport(peer))) as a:
        meta=project(a)
        mixed=a.chat(MIXED,project_id=meta.project_id)
        assert mixed.delivery_status=="partial" and mixed.hitl_status=="HITL-1"
        assert len(sent)==2 and mixed.checkpoint.completed==["lookup_table","data_gaps"]
        assert "请复核缺项" in mixed.answer
        assert sent[0]["messages"][0]==sent[1]["messages"][0]
        assert "tabular_lookup" in json.dumps(sent[1]["messages"],ensure_ascii=False)


def test_ambiguous_model_filter_requires_clarification_not_whole_network(tmp_path):
    def peer(req):
        body=json.loads(req.content)
        schema=body["response_format"]["json_schema"]["name"]
        payload = ({"kind":"deliver","deliverables":["lookup_table"],"scope_mode":"filter"} if schema=="IntentEnvelope"
                   else {"question":"请明确登记路线。"})
        return httpx.Response(200,json=packet(json.dumps(payload)))
    with closing(AgentV5_4(db_dir=tmp_path,profile="qwen4_native",transport=httpx.MockTransport(peer))) as a:
        meta=project(a)
        t=a.chat("列出合成未登记走廊的里程",project_id=meta.project_id)
        assert t.deliverables[0].kind=="clarify" and not t.steps and not t.deliverables[0].artifact_id


def test_pure_lookup_ui_html_escapes_untrusted_payload_and_has_source_checksum(tmp_path):
    app=create_v5_4_app(db_dir=tmp_path)
    with TestClient(app) as client:
        agent=app.state.agent_v5_4
        meta=project(agent)
        t=agent.chat("按路线查表",project_id=meta.project_id)
        item=by_kind(t,"lookup_table")
        url=item.details["preview_url"]
        response=client.get(url)
        assert response.status_code==200 and "<table" in response.text and "空间" in response.text
        assert item.details["sha256"] in response.text and "text/html" in response.headers["content-type"]
        forged=agent.artifacts.put([{"line":"<script>window.test=true</script>"}],meta=meta,session_id=t.session_id)
        assert response.text.index("统计口径") < response.text.index("<table")
        from html import unescape
        page = client.get(url + "&page_size=1")
        links = re.findall(r'href="(\?[^"]+)"', page.text)
        assert len(links) == 3
        for link in links:
            assert client.get(url.split("?")[0] + unescape(link)).status_code == 200
        html=client.get(f"/api/v5_4/artifacts/{forged.artifact_id}?format=html", params={"format":"html", "sid":t.session_id}).text
        assert "<script>" not in html and "&lt;script&gt;" in html



def test_bad_model_step_does_not_replace_a_valid_pending_mandate(tmp_path):
    steps=[("load_skill",{"skill_id":"data_triage"}),("generate_baseline_program",{})]
    def peer(request):
        schema=json.loads(request.content)["response_format"]["json_schema"]["name"]
        if schema=="IntentEnvelope":
            msg=packet('{"kind":"deliver","deliverables":["planning_loop"]}')
        else:
            name,args=steps.pop(0)
            msg=packet(calls=[call(name,"proposal-"+str(len(steps)),json.dumps(args))])
        return httpx.Response(200,json=msg)
    with closing(AgentV5_4(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(peer))) as a:
        meta=project(a,funded=True)
        paused=a.chat("仅查星环甲五年规划",project_id=meta.project_id)
        sid=paused.session_id
        old=a.ledger(sid)
        t=a.chat("仅查星环乙年度自主规划",session_id=sid,expected_version=meta.parameter_version)
        assert t.delivery_status=="failed" and t.hitl_status=="HITL-1"
        after=a.ledger(sid)
        assert after.mandate==old.mandate and old.mission==after.mission
        assert after.deliverables==old.deliverables and after.checkpoint==old.checkpoint
        assert after.last_status==old.last_status



def test_confirm_cas_concurrent_replay_and_corrupt_preview_rejected(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import sqlite3
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a)
        paused=a.chat(PLAN,project_id=meta.project_id)
        sid=paused.session_id
        cp=paused.checkpoint
        body=dict(choice="confirm_parameters",expected_version=cp.expected_version,checkpoint_id=cp.checkpoint_id,
                  dedupe_key="double-click",parameters={"planning":{"total_yuan":60000.,"annual_yuan":CAPS}})
        with ThreadPoolExecutor(max_workers=2) as pool:
            turns=list(pool.map(lambda _:a.resume_hitl(sid,body), range(2)))
        assert turns[0]==turns[1] and turns[0].revision==2
        assert json.loads((a.manager.project_dir(meta.project_id)/"parameters.json").read_text())["_revision"]==1
        pick=turns[0].checkpoint.candidate_id
        with closing(sqlite3.connect(a.candidates.path)) as db, db:
            db.execute("UPDATE previews SET body=? WHERE cid=?",(b"synthetic corruption",pick))
        with pytest.raises(VersionConflict):
            a.candidate_preview(sid,pick)


def test_current_candidate_exclusion_cannot_be_bypassed_on_repeated_branch(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a,funded=True,sensitive=True)
        first=a.chat("年度自主规划，检查敏感性后暂停确认分支",project_id=meta.project_id,
                     expected_version=meta.parameter_version)
        cp=first.checkpoint
        second=a.resume_hitl(first.session_id,dict(choice="exclude_treatment",expected_version=meta.parameter_version,
                    checkpoint_id=cp.checkpoint_id,dedupe_key="exclude",excluded_treatments=[MICRO]))
        assert second.hitl_status=="HITL-3" and second.recommendation["recommended_candidate_id"]=="C3"
        assert any(c.field=="excluded_treatments" and c.provenance=="scenario_temp" and MICRO in c.value
                   for c in a.ledger(first.session_id).constraints)
        with pytest.raises(ValueError):
            a.resume_hitl(first.session_id,dict(choice="adopt",candidate_id="C1",expected_version=meta.parameter_version,
                    checkpoint_id=second.checkpoint.checkpoint_id,dedupe_key="wrong-pick"))
        final=a.resume_hitl(first.session_id,dict(choice="adopt",candidate_id="C3",expected_version=meta.parameter_version,
                    checkpoint_id=second.checkpoint.checkpoint_id,dedupe_key="reviewed"))
        assert final.hitl_status=="resolved" and a.ledger(first.session_id).reviewed_candidate_id=="C3"
        assert not Libraries(a.manager).index(meta.project_id) and "人工复核" in final.answer


def test_lookup_asks_about_multiple_years_instead_of_silently_selecting_latest(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a)
        turn=a.chat("比较 2028 年和 2029 年的检测里程",project_id=meta.project_id)
        assert turn.deliverables[0].kind=="clarify" and "年度" in turn.answer
        assert not turn.steps and turn.deliverables[0].artifact_id is None



def test_offline_normative_explanation_uses_the_search_receipt_without_a_project(tmp_path,monkeypatch):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        seen = []

        def search(name,args,meta,**_):
            seen.append((name,args))
            return dict(ok=True,effective_params=args,normalized_fields=[],result={
                "summary":"合成的局部检索结果",
                "cards":[dict(text="合成的核验片段",source_locator="示例来源",anchor_verified=True)]})

        monkeypatch.setattr(a.adapter,"execute",search)
        question = "示例工法有什么规范依据"
        result = a.chat(question)
        assert seen == [("search_domain_knowledge",{"query":question})]
        assert "合成的核验片段" in result.answer and result.delivery_status == "delivered"
        assert "空间里程" in a.chat("记录里程和空间里程有什么区别").answer
        assert not a.recorder.summary()["prompt_tokens"]


def test_other_native_first_action_preserves_mixed_mandate_and_call_pair(tmp_path):
    requests = []

    def peer(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            action = call("query_engineering_facts","first-gaps",'{"readiness":true}')
            return httpx.Response(200,json=packet(calls=[action]))
        assert body["response_format"]["json_schema"]["name"] == "SynthesisPayload"
        observations = [m for m in body["messages"] if m["role"]=="tool"]
        assert len(observations)==1 and observations[0]["tool_call_id"]=="first-gaps"
        assert json.loads(observations[0]["content"])["kind"]=="data_gaps"
        return httpx.Response(200,json=packet('{"explanation":"缺项需复核 [E3]。","citations":["E3"]}'))

    with closing(AgentV5_4(db_dir=tmp_path,profile="qwen4_native",transport=httpx.MockTransport(peer))) as a:
        meta = project(a)
        result = a.chat(MIXED,project_id=meta.project_id)
        assert [i.kind for i in result.deliverables] == ["lookup_table","data_gaps","planning_loop"]
        assert result.checkpoint.completed == ["lookup_table","data_gaps"]
        assert result.hitl_status == "HITL-1" and len(requests)==2
        assert result.deliverables[0].artifact_id and result.deliverables[1].details["pci_missing_count"] == 1


def test_read_only_identity_and_empty_project_guidance_do_not_spend_model_quota(tmp_path):
    def forbidden(_):
        pytest.fail("no model call for identity or unmounted project data")

    with closing(AgentV5_4(db_dir=tmp_path,profile="qwen4_native",transport=httpx.MockTransport(forbidden))) as a:
        assert "V5.4" in a.chat("你是什么模型？").answer
        query = a.chat("逐条列出检测里程")
        assert "项目" in query.answer and not query.steps and not a.client.ledger.calls
        assert query.delivery_status == "blocked_missing_data"


def test_delta_direction_and_form_context_are_not_ambiguous():
    assert relative_change(250000, "调低五年总额一成，年度上限不动") == 225000
    assert relative_change(250000, "将总额下调百分之十") == 225000
    with pytest.raises(ValueError):
        relative_change(250000, "五年总额下调一成，年度上限也减少一成")


def test_scenario_budget_does_not_turn_unspecified_caps_into_confirmed_annual_limits(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a,funded=True)
        p = meta.parameters.model_dump()
        caps = [None,25000.,None,16000.,None]
        p["planning"]["annual_yuan"] = caps
        meta = save_parameters(a.manager,meta,ParameterChange(expected_version=meta.parameter_version,parameters=p))
        first = a.chat(PLAN,project_id=meta.project_id,expected_version=meta.parameter_version)
        assert first.hitl_status=="HITL-3"
        next_turn = a.chat(EDIT,session_id=first.session_id)
        delta = by_kind(next_turn,"constraint_delta")
        assert delta.delivery_status=="delivered",next_turn.answer
        assert delta.details["after"]["annual_yuan"]==caps
        assert a.manager.get_project(meta.project_id).parameters.planning.annual_yuan==caps


def test_stale_dedupe_key_does_not_grant_access_after_project_is_retired(tmp_path):
    from pavement_knowledge.agent_v5.project_management import Change, change

    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a,funded=True)
        result = a.chat(PLAN,project_id=meta.project_id,expected_version=meta.parameter_version)
        sid,cp = result.session_id,result.checkpoint
        review = dict(choice="preview",expected_version=cp.expected_version,
                      checkpoint_id=cp.checkpoint_id,dedupe_key="review-once")
        saved = a.resume_hitl(sid,review)
        assert saved==a.resume_hitl(sid,review)
        change(a.manager,meta.project_id,"delete",Change(expected_version=meta.management_version))
        with pytest.raises((KeyError,VersionConflict)):
            a.resume_hitl(sid,review)


def test_explicit_metric_model_and_route_are_preserved_across_hitl1(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a,funded=True)
        p=meta.parameters.model_dump()
        p["planning"]["metric"]="MQI"
        meta=save_parameters(a.manager,meta,ParameterChange(expected_version=meta.parameter_version,parameters=p))
        partial=a.chat("仅查星环甲，以 PQI 为目标，按负指数模型做五年试排",project_id=meta.project_id)
        sid,cp=partial.session_id,partial.checkpoint
        assert cp.hitl_id=="HITL-1"
        mandate=a.ledger(sid).mandate
        assert (mandate["route_id"],mandate["metric"],mandate["decay_model"])==("星环甲","PQI","exponential")
        next_turn=a.resume_hitl(sid,dict(choice="confirm_parameters",parameters={"planning":{"total_yuan":60000.}},
            expected_version=cp.expected_version,checkpoint_id=cp.checkpoint_id,dedupe_key="retain-scope"))
        assert next_turn.hitl_status=="HITL-3",next_turn.answer
        preview=a.candidate_preview(sid,next_turn.checkpoint.candidate_id)["summary"]
        assert (preview["route_id"],preview["metric"],preview["decay_model"])==("星环甲","PQI","exponential")
        assert a.manager.get_project(meta.project_id).parameters.planning.metric=="MQI"


def test_delta_payload_business_binding_repaired_once_before_solver(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as offline:
        meta=project(offline,funded=True)
        first=offline.chat(PLAN,project_id=meta.project_id,expected_version=meta.parameter_version)
    sent=[]
    def peer(req):
        body=json.loads(req.content)
        sent.append(body)
        name=body["response_format"]["json_schema"]["name"]
        if name=="IntentEnvelope":
            obj={"kind":"constraint_delta"}
        elif name=="ConstraintDeltaPayload":
            obj={"field":"total_yuan","operation":"reduce",
                 "expression":"下调二成" if len(sent)==2 else "下调一成"}
        else:
            pytest.fail("synthesis disabled")
        return httpx.Response(200,json=packet(json.dumps(obj)))
    with closing(AgentV5_4(db_dir=tmp_path,profile="qwen4_native",transport=httpx.MockTransport(peer),synthesize=False)) as a:
        t=a.chat(EDIT,session_id=first.session_id)
        assert t.delivery_status=="delivered" and t.steps.count("solve_constrained_variant")==1
        assert t.deliverables[0].details["after"]["total_yuan"]==54000
        assert len(sent)==3 and "expression" in sent[-1]["messages"][-1]["content"]
        assert len(a.ledger(t.session_id).mission["candidates"])<=4


def test_continue_cannot_recommend_a_pre_exclusion_candidate_after_restart(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_4.protocol import ProtocolError

    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a,funded=True,sensitive=True)
        first=a.chat("年度自主规划，检查敏感性后暂停确认分支",project_id=meta.project_id,
                     expected_version=meta.parameter_version)
        assert first.hitl_status=="HITL-2" and WARNING in first.warnings
    steps=[("request_human_checkpoint",{}), ("compare_candidate_plans",{"candidate_ids":["C1","C2","C3"]}),
           ("compute_gap_lower_bound",{"candidate_id":"C1"}), ("submit_recommendation",{"candidate_id":"C1"})]
    def peer(req):
        name,args=steps.pop(0)
        if name in ("submit_recommendation","request_human_checkpoint"):
            return httpx.Response(200,json=packet(json.dumps(dict(action=name,**args))))
        return httpx.Response(200,json=packet(calls=[call(name,"branch-"+str(len(steps)),json.dumps(args))]))
    opts=dict(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(peer))
    with closing(AgentV5_4(**opts)) as a:
        second=a.resume_hitl(first.session_id,dict(choice="exclude_treatment",expected_version=meta.parameter_version,
                  checkpoint_id=first.checkpoint.checkpoint_id,dedupe_key="exclude-by-sensitivity"))
        assert second.hitl_status=="HITL-2" and second.checkpoint.candidate_id=="C3"
    with closing(AgentV5_4(**opts)) as a:
        sid=first.session_id
        before=a.ledger(sid)
        with pytest.raises(ProtocolError) as err:
            a.resume_hitl(sid,dict(choice="continue",expected_version=meta.parameter_version,
                 checkpoint_id=second.checkpoint.checkpoint_id,dedupe_key="must-retain"))
        assert err.value.detail.stage=="permission" and not steps
        assert any(c.field=="excluded_treatments" and MICRO in c.value for c in before.constraints)
        assert a.ledger(sid)==before


def test_planning_failure_is_structured_and_does_not_cancel_other_deliveries(tmp_path,monkeypatch):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a,funded=True)
        original = a.planning_registry.tools["benchmark_decay_models"]
        def bad(*args, **kwargs):
            receipt = original(*args,**kwargs)
            return receipt.model_copy(update={"result":{"ok":True,"operation":{"status":"timeout"}}})
        # Preserve the original signature inspected by the V5.3 parameter binder.
        from functools import wraps
        monkeypatch.setitem(a.planning_registry.tools,"benchmark_decay_models",wraps(original)(bad))
        t = a.chat(MIXED,project_id=meta.project_id,expected_version=meta.parameter_version)
        assert t.delivery_status=="partial" and t.recommendation is None
        assert by_kind(t,"lookup_table").artifact_id and by_kind(t,"data_gaps").delivery_status=="delivered"
        issue = by_kind(t,"planning_loop").error
        assert (issue.stage, issue.code, issue.field_path)==("tool_exec","timeout","benchmark_decay_models.result.status")
        assert any(e["failure_substage"]=="tool_exec" for e in a.recorder.events)
        assert a.ledger(t.session_id).mission is None


def test_planning_receipts_bind_parameters_and_record_explicit_mandate(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a,funded=True)
        t=a.chat("仅查星环甲，用 PQI、负指数模型做五年试排",project_id=meta.project_id,
                 expected_version=meta.parameter_version)
        assert t.hitl_status=="HITL-3",t.answer
        item=by_kind(t,"planning_loop")
        receipts={r["tool"]:r for r in item.details["receipt_types"]}
        model=receipts["benchmark_decay_models"]
        assert model["effective_params"]=={"route_id":"星环甲","decay_model":"exponential"}
        assert sorted(model["normalized_fields"])==["decay_model","route_id"]
        assert receipts["read_project_parameters"]["effective_params"]["library_years"]==5
        given={c.field:c.value for c in a.ledger(t.session_id).constraints if c.provenance=="user_explicit"}
        assert given["metric"]=="PQI" and given["decay_model"]=="exponential"
        assert all("project_id" not in r["effective_params"] for r in receipts.values())


def test_idempotent_resumption_cannot_replay_an_obsolete_confirmation(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a)
        first=a.chat(PLAN,project_id=meta.project_id)
        cp=first.checkpoint
        body=dict(choice="confirm_parameters",expected_version=cp.expected_version,checkpoint_id=cp.checkpoint_id,
                  dedupe_key="confirmed-before-revision",parameters={"planning":{"total_yuan":60000.}})
        final=a.resume_hitl(first.session_id,body)
        assert a.resume_hitl(first.session_id,body)==final
        current=a.manager.get_project(meta.project_id)
        save_parameters(a.manager,current,ParameterChange(expected_version=current.parameter_version,parameters=current.parameters))
        with pytest.raises(VersionConflict):
            a.resume_hitl(first.session_id,body)
        a.chat("核对本年检测里程",session_id=first.session_id)
        with pytest.raises(VersionConflict):
            a.resume_hitl(first.session_id,body)


def test_disclosed_preview_investment_stays_out_of_confirmed_project_budget(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta=project(a,funded=True)
        t=a.chat("以五年总预算 5.5 万元试排，单年上限沿用项目设置",project_id=meta.project_id,
                 expected_version=meta.parameter_version)
        assert t.hitl_status=="HITL-3",t.answer
        preview=a.candidate_preview(t.session_id,t.checkpoint.candidate_id)["summary"]
        assert preview["total_yuan"]==55000 and preview["horizon"]==5
        assert preview["parameters"]["planning"]["annual_yuan"]==CAPS
        assert a.manager.get_project(meta.project_id).parameters.planning.total_yuan==60000
        assert any(c.field=="investment_yuan" and c.provenance=="user_explicit" and c.value==55000
                   for c in a.ledger(t.session_id).constraints)
        delta=a.chat(EDIT,session_id=t.session_id)
        change=by_kind(delta,"constraint_delta")
        assert change.details["after"]["total_yuan"]==49500 and change.details["after"]["annual_yuan"]==CAPS


@pytest.mark.parametrize("entrypoint",["runtime","server"])
def test_shared_v53_session_store_rejects_linked_workspace_before_opening_it(tmp_path,entrypoint):
    from pavement_knowledge.agent_v5.config_v5 import WORKSPACE
    target=tmp_path/"simulated-existing-checkpoint.sqlite3"
    target.write_bytes(b"")
    independent=tmp_path/"independent"
    independent.mkdir()
    (independent/WORKSPACE["checkpoints"].name).symlink_to(target)
    factory=AgentV5_4 if entrypoint=="runtime" else create_v5_4_app
    with pytest.raises(ValueError):
        factory(db_dir=independent)
    assert target.read_bytes()==b""


def test_hidden_identity_fields_cannot_create_scope_or_candidate():
    clean = guard_form({"mode":"annual"}, {"project_id":"x", "route_id":"y", "base_candidate_id":"C3",
                                         "budget_yuan": 800, "total_yuan": 2})
    assert clean == {"mode":"annual", "budget_yuan":800}


@pytest.mark.parametrize("wrote", [False, True])
def test_confirmation_crash_before_receipt_is_reconciled_once_after_process_exit(tmp_path, wrote):
    import subprocess
    import sys
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a)
        paused = a.chat(PLAN, project_id=meta.project_id)
        sid, cp = paused.session_id, paused.checkpoint
        assert cp.current_result and cp.pending_decision and cp.mandate and cp.completed_steps
        assert "read_project_parameters" in cp.completed_steps and cp.failure_reason
        body = dict(choice="confirm_parameters", expected_version=cp.expected_version,
                    checkpoint_id=cp.checkpoint_id, dedupe_key="crash",
                    parameters={"planning": {"total_yuan": 60000., "annual_yuan": CAPS}})
        with pytest.raises(ValueError, match="冲突"):
            a.resume_hitl(sid, body | {"parameters": {"total_yuan": 2, **body["parameters"]}})
        assert not a.ledger(sid).pending_write
    # Terminate this synthetic child only, immediately beside the actual atomic local save.
    code = """
import json, os, sys
from pathlib import Path
from pavement_knowledge.agent_v5.orchestration_v5_4 import runtime
root, sid, wrote, body = json.load(sys.stdin)
agent = runtime.AgentV5_4(db_dir=Path(root), mode='offline')
save = runtime.save_parameters
def stop(*args):
    if wrote:
        save(*args)
    os._exit(71)
runtime.save_parameters = stop
agent.resume_hitl(sid, body)
"""
    child = subprocess.run([sys.executable, "-B", "-c", code], text=True, capture_output=True, timeout=90,
                           input=json.dumps([str(tmp_path), sid, wrote, body]))
    assert child.returncode == 71, child.stderr
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        pending = a.ledger(sid)
        assert pending.pending_write.status == "outcome_unknown" and pending.checkpoint == cp
        target = pending.pending_write.target_version
        assert (a.manager.get_project(meta.project_id).parameter_version == target) is wrote
        for edits in ({"dedupe_key":"other"}, {"parameters":{"total_yuan":90000.}}):
            with pytest.raises(VersionConflict, match="待核实"):
                a.resume_hitl(sid, body | edits)
        assert a.chat("按路线查表", session_id=sid).delivery_status == "delivered"
        assert a.ledger(sid).checkpoint == cp
        result = a.resume_hitl(sid, body)
        assert result.parameter_version == target and not a.ledger(sid).pending_write
        assert result.steps[0] == ("reconcile_parameters" if wrote else "save_parameters")
        assert result.hitl_status == "HITL-3" and a.resume_hitl(sid, body) == result
        assert json.loads((a.manager.project_dir(meta.project_id)/"parameters.json").read_text())["_revision"] == 1


def test_reached_step_limit_keeps_candidate_and_requires_explicit_resume(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v5.agentic_v5_3 import loop
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a, funded=True)
        with monkeypatch.context() as patch:
            patch.setattr(loop, "MAX_STEPS", 3)
            paused = a.chat(PLAN, project_id=meta.project_id, expected_version=meta.parameter_version)
        sid, cp = paused.session_id, paused.checkpoint
        assert paused.delivery_status == "paused_hitl" and paused.verify_status == "pending"
        assert cp.choices == ["continue"] and "上限" in cp.failure_reason and "C1" in cp.current_result
        assert a.candidate_preview(sid, "C1")["summary"]
        final = a.resume_hitl(sid, dict(choice="continue", expected_version=cp.expected_version,
                             checkpoint_id=cp.checkpoint_id, dedupe_key="continue-candidate"))
        assert final.hitl_status == "HITL-3" and "generate_baseline_program" not in final.steps


def test_operation_verification_and_delivery_are_independent():
    from pavement_knowledge.agent_v5.orchestration_v5_4.runtime import _failed
    from pavement_knowledge.agent_v5.orchestration_v5_4.schemas import ToolErrorDetail
    from pavement_knowledge.agent_v5.orchestration_v5_4.verifier import statuses
    item = _failed("lookup_table", ToolErrorDetail(stage="artifact_verify"))
    state = statuses([item])
    assert (state.op_status, state.verify_status, state.delivery_status, state.hitl_status) == (
        "success", "failed", "failed", "none")
    item.op_status, item.verify_status = "failed", "not_applicable"
    assert statuses([item]).op_status == "failed"


@pytest.mark.parametrize("native", [False, True])
def test_partial_routing_preserves_ranking_and_prediction_and_table(tmp_path, native):
    sent = []
    def peer(req):
        sent.append(json.loads(req.content))
        if native:
            q = standard_query(2030, ["route_id"], source="raw_attached_rows")
            return httpx.Response(200, json=packet(calls=[call("query_project_table", "table", q.model_dump_json())]))
        return httpx.Response(200, json=packet('{"kind":"deliver","deliverables":["lookup_table"]}'))
    with closing(AgentV5_4(db_dir=tmp_path, mode="native_tools", transport=httpx.MockTransport(peer),
                           synthesize=False)) as a:
        meta = project(a)
        result = a.chat("按路线查表统计里程，再预测并排序", project_id=meta.project_id)
        assert {i.kind for i in result.deliverables} == {"lookup_table", "prediction", "ranking"}
        assert by_kind(result, "lookup_table").artifact_id and len(sent) == 1
        assert a.tasks.load(result.session_id)[1]["history"]


def test_rejected_native_branch_keeps_independent_table_without_reexecuting_bad_call(tmp_path):
    sent = []
    def peer(req):
        sent.append(json.loads(req.content))
        bad = call("query_engineering_facts", f"refused-{len(sent)}", '{"readiness":true,"as_of_year":2001}')
        return httpx.Response(200, json=packet(calls=[bad]))
    with closing(AgentV5_4(db_dir=tmp_path, mode="native_tools", transport=httpx.MockTransport(peer))) as a:
        meta = project(a)
        result = a.chat("按路线查表并核对缺项", project_id=meta.project_id)
        assert result.delivery_status == "partial" and len(sent) == 2 and not result.local_only
        assert by_kind(result, "lookup_table").artifact_id
        assert by_kind(result, "data_gaps").error.field_path == "as_of_year"
        assert "query_engineering_facts" not in result.steps


def test_no_model_authored_evidence_or_forbidden_discovery_entries(tmp_path):
    sent = []
    def peer(req):
        body = json.loads(req.content)
        sent.append(body)
        if len(sent) == 1:
            return httpx.Response(200, json=packet(calls=[call("search_tools_and_skills","find",'{"topic":"planning"}')]))
        if body["response_format"]["json_schema"]["name"] == "ClarifyPayload":
            return httpx.Response(200, json=packet('{"question":"请选择路线"}'))
        info = json.loads(body["messages"][-1]["content"])
        assert info["skills"] and not info["tools"] and not info["runtime_status"]["available_tools"]
        assert body["tool_choice"] == "none"
        return httpx.Response(200, json=packet('{"kind":"clarify"}'))
    with closing(AgentV5_4(db_dir=tmp_path, mode="native_tools", transport=httpx.MockTransport(peer))) as a:
        meta = project(a)
        result = a.chat("核对项目", project_id=meta.project_id)
        assert len(sent) == 3 and not result.evidence and not result.deliverables[0].receipt_ids
        assert result.answer == "请选择路线"


def test_trace_groups_each_turn_without_raw_identifiers(tmp_path):
    with closing(AgentV5_4(db_dir=tmp_path)) as a:
        meta = project(a)
        sid = a.create_session(meta.project_id)
        for _ in range(2):
            a.chat("按路线查表", session_id=sid)
        events = a.recorder.events
        roots = [e for e in events if e["stage"] == "turn"]
        assert len({e["trace_id"] for e in roots}) == 2
        for root in roots:
            children = [e for e in events if e["parent_span_id"] == root["span_id"]]
            assert {"tool_exec", "delivery_check"} <= {e["stage"] for e in children}
            assert all(e["trace_id"] == root["trace_id"] and
                       root["start_ns"] <= e["start_ns"] <= e["end_ns"] <= root["end_ns"] for e in children)
        assert sid not in json.dumps(events) and meta.project_id not in json.dumps(events)


def test_legacy_invalid_control_does_not_orphan_a_call_or_skip_targeted_retry(tmp_path):
    actions = [("load_skill", {"skill_id": " data_triage "}), ("benchmark_decay_models", {}),
               ("generate_baseline_program", {}), ("submit_recommendation", {}), ("request_human_checkpoint", {})]
    sent = []
    def peer(req):
        sent.append(json.loads(req.content))
        if len(sent) == 1:
            return httpx.Response(200, json=packet('{"kind":"deliver","deliverables":["planning_loop"]}'))
        name, params = actions.pop(0)
        return httpx.Response(200, json=packet(json.dumps({"tool": name, "arguments_json": json.dumps(params)})))
    with closing(AgentV5_4(db_dir=tmp_path,mode="legacy_json",transport=httpx.MockTransport(peer))) as a:
        meta = project(a, funded=True)
        result = a.chat(PLAN, project_id=meta.project_id, expected_version=meta.parameter_version)
        assert result.hitl_status == "HITL-2" and not actions and result.checkpoint.candidate_id == "C1"
        assert "repair" in sent[-1]["messages"][-1]["content"]
        assert not result.recommendation


def test_rejected_multi_action_does_not_silently_execute_local_defaults(tmp_path):
    sent = []
    def peer(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=packet(calls=[call("query_project_table","a"), call("query_engineering_facts","b")]))
    with closing(AgentV5_4(db_dir=tmp_path,mode="native_tools",transport=httpx.MockTransport(peer))) as a:
        meta = project(a)
        result = a.chat(MIXED, project_id=meta.project_id)
        assert len(sent) == 1 and result.delivery_status == "failed"
        assert result.deliverables[0].error.stage == "step_limit"
        assert not list(a.artifacts.root.glob("*/table.json"))
