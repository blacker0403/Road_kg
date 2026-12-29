"""The same named section and interval should be addressable throughout the workbench."""
import pytest
from pavement_knowledge.agent_v6 import planning_text as pt
from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from tests.agent_v6.test_phase1_workbench import BASE, PROJECTS, chat, create_project, local, ok, receipt_of, ui_session

NAMES = (("S14","S14","新阳东_S14"), ("S14","S14","新阳西_S14"), ("G80","G80","广云_G80"),
         ("G2518","G2518","云罗_G2518"), ("S51","S51","云罗_S51"), ("G0422","G0422","新博"))
ROUTES = tuple(dict.fromkeys(r[0] for r in NAMES))+NAMES


def test_locations_keep_branch_names_and_disambiguate_a_name_spanning_two_codes():
    spot=pt.query_location("只核新博G0422上行A车道K836+800至K836+900。",ROUTES)
    assert spot==dict(route="G0422",direction="上行",lane="A",start_m=836800,end_m=836900)
    assert pt.query_location("请按新阳东的实测PCI查",ROUTES)==dict(route="S14",section="新阳东")
    assert pt.query_location("查询云罗G2518的实测PCI",ROUTES)==dict(route="G2518")
    assert pt.query_location("按路线和各车道汇总实测",ROUTES)=={}
    for question in ["编制新阳东2026年度养护项目库", "给新阳东S14编制五年养护项目库"]:
        assert _route_workbench(question,route_ids=ROUTES,origin=2025)["scope"]["section"]=="新阳东"
    assert _route_workbench("编制云罗G2518年度方案",route_ids=ROUTES,origin=2025)["scope"]["route"]=="G2518"
    for text in ["云罗实测", "云罗G80实测", "G999实测", "新阳东K600+100到K599+100"]:
        with pytest.raises(pt._PlanConfirmation):
            pt.query_location(text,ROUTES)


def test_route_coverage_stays_consistent_with_measured_and_forecast_filters(local):
    pid,_=create_project(local)
    public=ok(local.get(f"{PROJECTS}/{pid}/knowledge_profile"))
    assert public["route_code_count"]==public["management_section_count"]==1
    url=ui_session(local,pid)["session_id"]
    result=chat(local,url,"实测G80上行1车道K86+800至K87+200的2025年PCI")["turn"]
    m=receipt_of(result,"measured_query")["artifact"]["key_metrics"]
    assert m["record_count"]==1 and m["selection_filters"]["lane"]=="1"
    forecast=chat(local,url,"请对G80上行1车道K86+800至K87+200做2026年PCI预测。")["turn"]
    f=receipt_of(forecast,"forecast")
    assert f["l2_rows"]==1 and f["artifact"]["key_metrics"]["horizon_years"]==1
    result=chat(local,url,"查询全网2025年实测PQI、PCI，按路线汇总")["turn"]
    numbers=[r["artifact"]["key_metrics"] for r in result["receipts"] if r.get("artifact_kind")=="measured_query"]
    assert {m["selection_filters"]["metric"] for m in numbers}=={"PQI","PCI"}
    assert all(m["record_count"]==5 and m["evaluated_units"]==5 for m in numbers)
    assert "2025" in result["answer"] and "PQI" in result["answer"] and "PCI" in result["answer"]


def test_measured_grouping_separates_managed_branches_even_under_one_code():
    from pavement_knowledge.agent_v6.domain_adapter import _query
    rows=[dict(route="S14",route_name=branch,metric="PCI",score_version=None,year=2025, start_m=0,end_m=100,
               value=value,state="observed",fact_id=branch) for branch,value in (("东段",75),("西段",90))]
    r=_query(rows,{"group_by":["route"]})
    assert {(row["route_name"],row["mean"]) for row in r.rows}=={("东段",75),("西段",90)}
    assert "route_name" in r.metrics["group_by"]



def test_multiple_branch_references_cannot_silently_resolve_to_one_match():
    for text in ("新阳东S14和广云", "新阳东与新阳西", "新博G0422、云罗G2518"):
        with pytest.raises(pt._PlanConfirmation):
            pt.query_location(text, ROUTES)
    with pytest.raises(pt._PlanConfirmation):
        _route_workbench("新阳东、新阳西2026年年度养护项目库",route_ids=ROUTES,origin=2025)


def test_plan_obeys_explicit_station_and_new_route_clears_previous_narrow_selection(local):
    pid,_=create_project(local)
    sid=ui_session(local,pid)["session_id"]
    trial=receipt_of(chat(local,sid,"试编G80上行1车道K86+800至K87+200的2026年年度项目库，预算300万元")["turn"],"plan")
    assert trial["ok"] and trial["l2_rows"]==1
    broad=receipt_of(chat(local,sid,"按G80重新编制2026年年度项目库，预算300万元")["turn"],"plan")
    assert broad["ok"] and broad["l2_rows"]==5
    assert "start_m" not in broad["artifact"]["scope_summary"]


def test_unknown_number_clarifies_before_opening_a_turn(local):
    pid,_=create_project(local)
    sid=ui_session(local,pid)["session_id"]
    for q in ("请查G999最新实测PCI", "请按G999上行做五年衰减预测"):
        res=local.post(f"{BASE}/{sid}/chat",json={"message":q})
        assert res.status_code==422 and "路线编号" in res.json()["detail"]
    assert not ok(local.get(f"{BASE}/{sid}"))["turns"]
    assert receipt_of(chat(local,sid,"请查G80实测PCI")["turn"],"measured_query")["ok"]


def test_branch_selection_is_resolved_on_the_same_display_label_during_planning(local):
    records = ["路线编码,路段名称,单元编号,方向,车道,起点桩号,终点桩号,路面类型,检测年份,PCI,RQI,RDI,PBI,SRI,PQI"]
    for i in range(5):
        branch="新阳东" if i < 2 else "新阳西"
        records.append(f"S14,{branch}_S14,U{i},上行,A,{1000+400*i},{1400+400*i},沥青,2025,78,85,82,89,90,81")
    content=("\n".join(records)+"\n").encode("utf-8-sig")
    staged=ok(local.post(PROJECTS+"/upload",files={"file":("branches.csv",content)}))
    project=ok(local.post(PROJECTS+"/confirm_mapping",json=dict(staging_token=staged["staging_token"],
               mapping=staged["proposal"]["mapping"],purpose="portfolio",parameters={},display_name="双分段")))
    sid=ui_session(local,project["project_id"])["session_id"]
    for name, count in (("新阳东",2),("新阳西",3),("S14",5)):
        t=chat(local,sid,f"给{name}编制2026年度养护项目库，预算300万元")["turn"]
        assert receipt_of(t,"plan")["l2_rows"]==count
    t=chat(local,sid,"分别给出新阳东和新阳西未来五年PQI与PCI的分线预测均值")["turn"]
    assert t["delivery_status"] != "incomplete"
    receipts = [r for r in t["receipts"] if r.get("artifact_kind")=="forecast"]
    assert {(r["artifact"]["scope_summary"]["section"],r["artifact"]["scope_summary"]["metric"],r["l2_rows"])
            for r in receipts}=={(name,metric,n) for name,n in [("新阳东",2),("新阳西",3)] for metric in ("PQI","PCI")}
    assert all(r["artifact_id"] in t["deliverables"] for r in receipts)
    assert "新阳东" in t["answer"] and "新阳西" in t["answer"]


def test_network_forecast_and_an_example_are_distinct_views_not_a_new_plan():
    from pavement_knowledge.agent_v6.server_v6 import _v41_request, _workbench_demo
    import json
    text = ("准备编广东七条高速2026至2030年五年滚动养护项目库。先看从2025年实测起，未来五年完全不养护，"
            "各年全网PQI和PCI会降到多少？往年路况明显回升的路段，可能做过养护，会不会带偏这次预测？"
            "请用广云上行A道K79+500至K79+600举例。")
    assert not _v41_request(text)
    message = {"role":"user", "content":"<user_request>"+text+"</user_request>"}
    calls = _workbench_demo([message], [], decision_version="v4_1", forecast_version="v3_4",
                            plan_route_ids=ROUTES, origin=2025)["tool_calls"]
    assert [c["function"]["name"] for c in calls[1:]] == ["run_performance_forecast"] * 4
    args = [json.loads(c["function"]["arguments"]) for c in calls[1:]]
    assert all(a["horizon_years"] == 5 for a in args)
    assert [a["scope"]["metric"] for a in args] == ["PQI","PCI"] * 2
    assert all(a["scope"].get("all_segments") for a in args[:2])
    assert all(a["scope"].get("route")=="G80" and a["scope"].get("lane")=="A" and
               a["scope"]["start_m"]==79500 for a in args[2:])
    assert _v41_request("全网五年预算300万，重排养护项目库，同时对比无养护预测。")


def test_planning_context_does_not_invent_a_missing_plan_in_forecast_delivery(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    response = chat(local, sid, "准备编五年养护项目库。先看未来五年不养护，全网PCI和PQI预测。"
                    "请用G80上行1车道K86+800至K87+200举例。")["turn"]
    assert response["delivery_status"] != "incomplete", response["answer"]
    receipts = [r for r in response["receipts"] if r.get("artifact_kind") == "forecast"]
    assert [r["l2_rows"] for r in receipts] == [5, 5, 1, 1]
    assert all(r["artifact_id"] in response["deliverables"] for r in receipts)
    assert all(r.get("artifact_kind") != "plan" for r in response["receipts"])
