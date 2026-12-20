"""The planning model supplies conditional checks, never a replacement for the local result."""
import json
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q
from pavement_knowledge.agent_v5.orchestration_v5_5.interpretation import plan_for, render_plan, source_profile

TITLE="指标与原表核查"
REQUEST="核对桥面与路基的损坏分布，比较同步和分期修复对通行的影响并给出取舍依据。"
INFO={TITLE:{"完成子任务":True,"matched":3,"valid":{"PQI":3,"PCI":2}}}
DATA=[dict(年份=y,方向="下行",路线="G9001",车道="Z",起点m=a,终点m=a+100,PCI=score,构造物=kind,行号=f"secret-{a}")
      for y,a,score,kind in ((2023,12340,66.776,"桥梁"),(2024,12340,75.332,"桥梁"),(2023,12440,None,"路基"))]
AXIS={"source":TITLE,"focus":"共同作业窗口","condition":"两类作业能在相同交通组织条件下进行",
      "check":"按构造物核对病害位置、封道时段与应急通道","when_true":"可比较同步组织节省的重复进场占用",
      "otherwise":"分别保留作业窗口，再核绕行能力"}


def test_profile_is_bounded_and_cannot_forward_an_attachment_or_measurement():
    data=deepcopy(DATA)
    data[0]["检测单位"]="不可外发的机构"
    data[0]["病害类型"]="不外发的现场记录"
    p=source_profile(data)
    assert p["年度数"]==2 and p["方向数"]==1
    assert p["分项有效数"]["PCI"]==2 and p["专项字段有值数"]["病害类型"]==1
    wire=json.dumps(p,ensure_ascii=False)
    for term in ("G9001","secret","12340","66.77","75.33","下行","机构","现场记录"):
        assert term not in wire


def test_request_profile_does_not_convert_a_pure_calculation_or_missing_data_into_advice():
    assert not plan_for(["只要按方向统计PCI均值，不做其他筛选。"],INFO,DATA)
    assert not plan_for(["核对方案是否满足结构强度条件。"],{},[])
    assert not plan_for(["逐行列出PCI。","只统计下行的平均分。"],INFO,DATA)
    plan=plan_for([REQUEST],INFO,DATA)
    assert plan and plan["可核来源"]==[TITLE]
    assert not plan_for([REQUEST,"现在只统计原表PCI，不再比较方案。"],INFO,DATA)
    assert plan_for([REQUEST,"无法提供更多资料，请按已有内容分析。"],INFO,DATA)


def test_reasoning_schema_prohibits_new_sources_and_limits_the_plan(tmp_path,monkeypatch):
    client=q.PrivateQwen(tmp_path/"scope.db",q.Endpoint("unit.invalid",443,"192.168.0.2","mock-secret"))
    ctx={"委托":REQUEST,"可选意见":{"check":"核对本次数据。"},"仍可询问":True,"判读任务":plan_for([REQUEST],INFO,DATA)}
    payload=json.loads(q._request(ctx))
    spec=payload["response_format"]["json_schema"]["schema"]
    assert "checks" in spec["required"]
    sub=spec["properties"]["checks"]["items"]
    assert sub["properties"]["source"]["enum"]==[TITLE]
    assert sub["additionalProperties"] is False
    for n,axes in enumerate(([{"source":TITLE,"focus":"共同作业窗口"}],[dict(AXIS,source="虚构来源")],[dict(AXIS,check="实测费用为23万元")],[],[AXIS]*4,[AXIS])):
        def send(ep,body):
            content=json.dumps(dict(question="",outcome="partial",explanation="check",checks=axes))
            return 200,json.dumps(dict(model=q.MODEL,choices=[dict(finish_reason="stop",message={"content":content})])).encode()
        monkeypatch.setattr(q,"_exchange",send)
        d=client.decide(ctx,"session",n+1)
        assert d.explanation=="核对本次数据。"
        assert len(d.checks)==(1 if n==0 else 0)
        panel=render_plan(d.checks,{TITLE:"E1"},ctx["判读任务"])
        if n:
            assert not panel
        else:
            assert panel["rows"][0]["依据"]=="E1" and "作业窗口" in panel["summary"]
            assert "应急通道" in panel["rows"][0]["核验办法"]
            assert not render_plan(d.checks,{"虚构来源":"E1"},ctx["判读任务"])
    assert client.calls==6


def test_local_rows_or_a_closed_workbook_never_become_free_form_model_evidence():
    assert not plan_for([REQUEST],{"工作单与情景试算":{"source_conflict":True}},DATA)
    assert not plan_for([REQUEST],{"工作单与情景试算":{"status":"infeasible"}},DATA)
    assert not plan_for(["只做规范原文定位。"],{"规范与随件核对":{"verified":1}},DATA)


def test_model_cannot_invert_verified_deadlines_or_authorize_payment():
    from pavement_knowledge.agent_v5.orchestration_v5_5.interpretation import verified_checks
    sheet = "工作单与情景试算"
    plan = plan_for(["比较交件方案，判断并行计量是否满足约定。"],{**INFO,sheet:{"feasible_count":1}},DATA)
    choice = {"source":sheet,"focus":"入选约束"}
    assert not verified_checks([dict(choice,when_true="逾期仍可使用")],plan)
    assert not verified_checks([dict(choice,source=TITLE)],plan)
    checks = verified_checks([choice,{"source":TITLE,"focus":"计量边界"}],plan)
    result = render_plan(checks,{sheet:"E2",TITLE:"E1"},plan)
    assert "不能作为可用缓冲" in result["summary"] and "不能凭列值齐全并行计费" in result["summary"]
    assert "逾期仍可使用" not in result["summary"]
    assert not render_plan(checks,{sheet:"E2",TITLE:"E1"},{"核验选项":{}})
