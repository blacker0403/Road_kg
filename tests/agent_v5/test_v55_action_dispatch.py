"""Untrusted task choices can run local evidence checks, never edit price or scope."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant, _calculate

DATA = """行号,年份,路线,车道,方向,起点m,终点m,长度m,路面,构造物,PQI,PCI,RQI,原表PCI等级,原表PQI等级
甲段,2025,S707,Z,上行,5100,5200,100,沥青,路基,91.66,79.2,94.66,中,优
乙段,2025,S707,Z,上行,5200,5300,100,沥青,桥梁,90.66,85.25,,良,优
"""
COST = """作业范围 | 净宽(米) | 含税综合单价(元/平方米) | 计量比例(%)
乙段 | 4 | 125 | 30
"""


def test_priced_work_order_owns_quantity_even_if_user_restates_unit_price():
    rows = [dict(行号=name,年份=2025,路线="S707",方向="上行",起点m=i*100,终点m=i*100+100,长度m=100)
            for i,name in enumerate(("甲段","乙段"))]
    text = "按工作单给定净宽4米、含税综合单价125元/平方米、计量比例30%核对单项费用。"
    results = dict(_calculate(text,[],rows,COST))
    assert results["工作单与情景试算"]["rows"][0]["含税价款元"] == 15000
    assert "分段费用与方案对照" not in results
    assert not any(r.get("费用元") for k,v in results.items() if k != "工作单与情景试算" for r in v["rows"])


def test_rejected_estimate_cannot_be_replaced_by_unscoped_multiplication():
    rows = [dict(行号="甲段",年份=2025,路线="S707",方向="上行",长度m=125)]
    text = "核算工作单的工程量，净宽4米、单价125元/平方米。"
    results = dict(_calculate(text,[],rows,COST))
    assert not results["工作单与情景试算"]["complete"]
    assert "分段费用与方案对照" not in results


def live_project(tmp_path,monkeypatch,actions):
    client=q.PrivateQwen(tmp_path/"usage.sqlite3",q.Endpoint("lan",443,"192.168.0.2","synthetic-test-secret"))
    agent=Assistant(tmp_path/"state",client=client)
    pid=agent.import_project("inside.csv",DATA.encode(),"内部测试","m")["project_id"]
    sid=agent.create_session(pid)
    sent=[]
    def exchange(ep,body):
        req=json.loads(body)
        sent.append(req)
        props=req["response_format"]["json_schema"]["schema"]["properties"]
        msg=dict(explanation=props["explanation"]["enum"][-1],question="",outcome="partial")
        if "primary" in props:
            msg["primary"]=props["primary"]["enum"][0]
        if "checks" in props:
            msg["checks"]=[]
        if "work" in props:
            msg["work"]=actions[len(sent)-1]
        return 200,json.dumps(dict(model=q.MODEL,choices=[dict(finish_reason="stop",message={"content":json.dumps(msg)})])).encode()
    monkeypatch.setattr(q,"_exchange",exchange)
    return agent,sid,sent


def test_semantic_action_produces_a_source_bound_download_without_prompt_rows(tmp_path,monkeypatch):
    a,sid,sent=live_project(tmp_path,monkeypatch,[["分项一致性","预防养护"]])
    result=a.chat("能否就功能性处治给一份初评？逐段看看综合分与分项能否互相印证。",session_id=sid)
    assert result["model_used"] and len(sent)==1
    wire=json.dumps(sent,ensure_ascii=False)
    assert all(k not in wire for k in ("S707","甲段","乙段","79.2","91.66","inside.csv","5200"))
    sheet=next(x for x in result["artifacts"] if x["title"]=="委托事项逐段核验")
    rows=a.artifact(sheet["artifact_id"],sid)["rows"]
    assert {r["行号"]for r in rows}=={"甲段","乙段"}
    assert {r["核查事项"]for r in rows}=={"分项一致性","预防养护"}
    assert any(r.get("等级对照")=="原列分级不同" and r.get("PQI减PCI")==12.46 for r in rows)
    assert any("RQI" in r["未核字段"] for r in rows if r["行号"]=="乙段")
    assert "结构" in result["answer"] and "待核" in result["answer"]
    assert a.session(sid)["turns"][-1]["result"]==result


@pytest.mark.parametrize("invalid", [["支付审批"],["分项一致性"]*3,[{"name":"预防养护","threshold":50}]])
def test_invalid_action_never_creates_a_new_tool_or_loses_primary_arithmetic(tmp_path,monkeypatch,invalid):
    a,sid,_=live_project(tmp_path,monkeypatch,[invalid])
    r=a.chat("列出各段PCI及算术均值，再核其分项一致性。",session_id=sid)
    assert r["artifacts"] and all(z["title"]!="委托事项逐段核验" for z in r["artifacts"])
    assert "支付审批" not in r["answer"] and "82.23" in r["answer"]


def test_multiple_semantic_requests_do_not_leak_an_old_action(tmp_path,monkeypatch):
    a,sid,_=live_project(tmp_path,monkeypatch,[["结构与工艺"],["结构与工艺"]])
    r=a.chat("请判断这些段能否直接采用再生工艺。",session_id=sid)
    assert any(t["title"]=="委托事项逐段核验" for t in r["artifacts"])
    r=a.chat("换个问题，只看原表，逐行摘录PCI。",session_id=sid)
    assert all(t["title"]!="委托事项逐段核验" for t in r["artifacts"])
