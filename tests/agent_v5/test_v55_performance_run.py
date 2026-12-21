"""Separate asking for a calculation from an inventory, feasibility check or saved result."""
from copy import deepcopy
import json
import sqlite3

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen, server
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant

DATA = """行号,年份,管理段,路线,方向,起点m,终点m,路面,PCI,RQI
甲,2024,不出机,S88,上行,0,100,沥青,100,80
乙,2025,不出机,S88,上行,0,100,沥青,90,80
丙,2024,不出机,S88,下行,0,100,水泥,80,90
丁,2025,不出机,S88,下行,0,100,水泥,80,90
"""
TASK="forecast_performance"
QUESTIONS=("盘点当前项目的原始检测资料，还缺什么？","基于现有数据，先做未来五年的性能衰减预测",
           "展示一下性能衰减预测结果。","所有的路段","你不是做好了性能衰减预测模型，并且在项目中进行计算了吗？给我展示你的计算结果。")


def work(tmp_path, data=DATA, client=None):
    a=Assistant(tmp_path/"run",client=client)
    p=a.import_project("不要出机.csv",data.encode(),"内部测试项目","m")
    return a,a.create_session(p["project_id"])


def payload(a,sid,r,index=0):
    return a.artifact(r["artifacts"][index]["artifact_id"],sid)


def test_five_turn_conversation_actually_delivers_and_reuses_a_forecast(tmp_path):
    a,sid=work(tmp_path)
    results=[a.chat(q,session_id=sid) for q in QUESTIONS]
    inventory,forecast,show,all_rows,again=results
    assert inventory["task"]=="inspect_inventory"
    assert "预算" not in inventory["answer"] and len(inventory["answer"])<210
    assert [r["task"] for r in results[1:]]==[TASK]*4
    assert all("五年养护规划" not in r["answer"] and "预算" not in r["answer"] and
               "先按路线" not in r["answer"] and r["delivery_status"]=="delivered" for r in results[1:])
    assert "2030" in forecast["answer"] and "PCI" in forecast["answer"]
    assert "负指数" in forecast["answer"] and "无新增养护" in forecast["answer"]
    assert len(forecast["answer"])<=210 and len(show["answer"])<=200
    assert "逐段" in all_rows["answer"] and "逐段" in all_rows["artifacts"][0]["title"]
    assert all(r["actions"][0]["status"]=="reused" for r in (show,all_rows,again))
    assert len({r["answer"] for r in results[1:]})>=3
    assert all({t["artifact_id"] for t in r["artifacts"]}=={t["artifact_id"] for t in forecast["artifacts"]}
               for r in results[2:])
    assert a.session(sid)["turns"][-1]["result"]==again
    assert all("model_prediction"==row["knowledge_kind"] for row in payload(a,sid,forecast)["rows"])
    means=payload(a,sid,forecast)["rows"]
    assert [r["预测年"] for r in means]==list(range(2026,2031))
    assert [r["预测均值"] for r in means]==pytest.approx([(90*.9**i+80)/2 for i in range(1,6)],abs=.001)
    assert all(r["基期均值"]==85 and r["预测单元数"]==2 for r in means)
    rows=payload(a,sid,all_rows)["rows"]
    assert len(rows)==2 and {r["方向"] for r in rows}=={"上行","下行"}
    assert {r["行号"] for r in rows}=={"乙","丁"}
    assert rows[0]["2030年"]==pytest.approx(90*.9**5,abs=.001)
    assert rows[1]["2030年"]==80
    assert all(r["knowledge_kind"]=="model_prediction" and r["基期年"]==2025 for r in rows)
    assert sum("拟合" in s["title"] for s in forecast["run_steps"])==1
    assert all("拟合" not in s["title"] for s in show["run_steps"])
    assert any(s["state"]=="reused" for s in show["run_steps"])


def test_route_specific_view_no_silent_widening_or_reuse_across_scope(tmp_path):
    a,sid=work(tmp_path)
    first=a.chat("只看上行，预测未来三年的 PCI 衰减。",session_id=sid)
    assert first["task"]==TASK and len(payload(a,sid,first)["rows"])==3
    assert first["artifacts"][1]["row_count"]==1
    new=a.chat("所有的路段",session_id=sid)
    assert new["task"]==TASK and new["actions"][0]["status"]=="ok"
    assert len(payload(a,sid,new)["rows"])==2 and "2028年" in payload(a,sid,new)["rows"][0]
    assert "2030年" not in payload(a,sid,new)["rows"][0]
    a.add_material(first["project_id"],"补充.md","补充资料供核对。".encode())
    again=a.chat("展示预测结果",session_id=sid)
    assert again["actions"][0]["status"]!="reused" and again["source_revision"]!=new["source_revision"]
    other=a.chat("只查下行，列出原表 PCI 值，不要预测。",session_id=sid)
    assert other["task"]=="run_project_analysis" and "逐段预测" not in str(other["artifacts"])


def test_prior_failure_is_not_mistaken_for_an_existing_calculation(tmp_path):
    a,sid=work(tmp_path)
    prev=dict(task="run_project_analysis",actions=[dict(status="failed")],answer="旧答复",artifacts=[],source_revision="old")
    with sqlite3.connect(a.history.path) as db:
        for i,q in enumerate(QUESTIONS[1:4],1):
            db.execute("insert into turns values (?,?,?,?)",(sid,i,q,json.dumps(prev)))
        db.execute("update sessions set revision=3 where session_id=?",(sid,))
    r=a.chat(QUESTIONS[-1],session_id=sid)
    assert r["task"]==TASK and "之前" in r["answer"] and "本次" in r["answer"]
    assert r["actions"][0]["status"]=="ok" and len(payload(a,sid,r)["rows"])==5
    assert a.session(sid)["turns"][0]["result"]==prev


def test_recall_rejects_table_tampering_and_cannot_invent_old_estimates(tmp_path):
    a,sid=work(tmp_path)
    r=a.chat(QUESTIONS[1],session_id=sid)
    with sqlite3.connect(a.history.path) as db:
        db.execute("update results set body='{}' where id=?",(r["artifacts"][1]["artifact_id"],))
    with pytest.raises(ValueError):
        a.chat(QUESTIONS[2],session_id=sid)
    assert len(a.session(sid)["turns"])==1


def test_one_vintage_reports_specific_blocker_and_current_score(tmp_path):
    a,sid=work(tmp_path,"\n".join(DATA.splitlines()[:2])+"\n")
    r=a.chat(QUESTIONS[1],session_id=sid)
    assert r["task"]==TASK and r["delivery_status"]!="delivered"
    assert "2024" in r["answer"] and "100" in r["answer"] and "相邻" in r["answer"]
    assert "未生成" in r["answer"] and not r.get("forecast")
    assert "预算" not in r["answer"] and "哪段路" not in r["answer"]
    assert not any("预测均值" in t["columns"] for t in r["artifacts"])


def test_calculation_is_not_an_automatic_substitute_for_an_explicit_retrieval_only(tmp_path):
    a,sid=work(tmp_path)
    r=a.chat("不要重新计算，只看之前保存的性能衰减预测结果。",session_id=sid)
    assert not r.get("forecast") and not r["artifacts"] and "没有" in r["answer"]
    assert r["delivery_status"]!="delivered"


def test_no_data_preserves_question_instead_of_giving_an_unrelated_checklist(tmp_path):
    a=Assistant(tmp_path/"work")
    r=a.chat("帮我做未来五年的性能衰减预测",session_id=a.create_session())
    assert r["task"]==TASK and "相邻" in r["answer"] and "PCI" in r["answer"]
    assert not r["artifacts"] and r["delivery_status"]!="delivered" and "预算" not in r["answer"]


def test_inventory_and_affordability_are_not_actual_prediction(tmp_path):
    a,sid=work(tmp_path)
    r=a.chat("当前检测资料能否支持未来五年的养护规划？",session_id=sid)
    assert r["task"]=="assess_five_year_plan" and not r.get("forecast")
    r=a.chat("换个问题，按方向汇总 PCI，保留行号。",session_id=sid)
    assert r["task"]=="run_project_analysis" and "预测" not in r["artifacts"][0]["title"]


def test_native_calculation_never_sends_data_or_computes_twice(tmp_path,monkeypatch):
    dummy=private_qwen.Endpoint("fake.invalid",443,"192.168.0.5","dummy-private-key")
    client=server.WorkbenchQwen(tmp_path/"test.sqlite3",dummy)
    a,sid=work(tmp_path,client=client)
    sent=[]
    def stub(_,raw):
        req=json.loads(raw)
        sent.append(req)
        assert {TASK} <= {t["function"]["name"] for t in req["tools"]}
        assert not any(word in raw.decode() for word in ["不出机","S88","内部测试项目","不要出机","85.0"])
        call=dict(type="function",id="call_demo",function=dict(name=TASK,arguments=json.dumps(
            dict(relation="new" if len(sent)==1 else "followup",view="calculate" if len(sent)==1 else "show"))))
        msg=dict(role="assistant",content="",reasoning_content="NEVER-SHOW",tool_calls=[call])
        return 200,json.dumps(dict(model=private_qwen.MODEL,choices=[dict(message=msg,finish_reason="tool_calls")],
                 usage=dict(completion_tokens=40,completion_tokens_details=dict(reasoning_tokens=25)))).encode()
    monkeypatch.setattr(private_qwen,"_exchange",stub)
    for i,q in enumerate(QUESTIONS[1:3]):
        result=a.chat(q,session_id=sid)
        assert result["actions"][0]["origin"]=="model"
        assert result["actions"][0]["status"]==("reused" if i else "ok")
        assert result["reasoning_tokens"]==25 and result["model_calls"]==1
        assert "NEVER-SHOW" not in str(result)
    assert client.calls==len(sent)==2


def test_method_followup_explains_result_and_no_extra_scope_question(tmp_path):
    a,sid=work(tmp_path)
    a.chat(QUESTIONS[1],session_id=sid)
    r=a.chat("这个结果是怎么算的？",session_id=sid)
    assert r["task"]==TASK and r["actions"][0]["status"]=="reused"
    assert "负指数" in r["answer"] and "同址" in r["answer"] and "资金" not in r["answer"]
    r=a.chat("哪个路段降幅最大？",session_id=sid)
    assert "上行" in r["answer"] and "降幅" in r["answer"] and r["actions"][0]["status"]=="reused"


def test_user_specified_metric_not_silently_replaced(tmp_path):
    a,sid=work(tmp_path)
    r=a.chat("对全路网按现有数据预测未来三年的 RQI。",session_id=sid)
    assert r["task"]==TASK and r["forecast"]["metric"]=="RQI"
    assert len(payload(a,sid,r)["rows"])==3 and "RQI" in r["answer"]
    r=a.chat("只看预测结果。",session_id=sid)
    assert r["forecast"]["metric"]=="RQI" and r["actions"][0]["status"]=="reused"


def survey(year, x=90, **extra):
    return dict({"年份":year,"PCI":x,"行号":str(year),"路线":"G1","方向":"上行","起点m":0,"终点m":100,
                 "路面":"沥青","车道":"A"},**extra)


@pytest.mark.parametrize("change",[
    {"方向":"下行"},{"车道":None},{"起点m":1},{"管理段":"乙"},{"技术等级":"二级公路"},
    {"PCI口径":"修补"},{"检测方法":"不同"},{"PCI状态":"插值"},{"PCI单位":"毫米"},
    {"路面":"水泥"},{"年份":2021},{"冲突字段":"PCI"},{"knowledge_kind":"model_prediction"},
    {"结构层类型":"不同"},{"项目ID":"其他"},{"单元编号":"其他"},{"评分版本":"新版"}])
def test_pair_boundaries_and_immutable_inputs(change):
    from pavement_knowledge.agent_v5.orchestration_v5_5.performance_forecast import predict, Spec
    rows=[survey(2024,100),{**survey(2025,80),**change}]
    before=deepcopy(rows)
    f=predict(rows,Spec())
    assert not f["annual"] and rows==before


def test_incomplete_units_preserved_and_no_future_info(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.performance_forecast import predict, Spec
    data=[survey(2024,100),survey(2025,80),survey(2026,99),survey(2025,90,路线="S5",路面="水泥"),
          survey(2025,90,路线="S6",冲突字段="PCI")]
    f=predict(data,Spec(origin=2025))
    assert len(f["annual"])==5 and len(f["detail"])==3
    assert f["annual"][0]["预测均值"]==64 and f["annual"][-1]["预测单元数"]==1
    assert all(r.get("2030年") is None for r in f["detail"][1:])
    assert f["annual"]==predict([r for r in data if r["年份"]<=2025],Spec(origin=2025))["annual"]
    assert len(f["pairs"])==1 and f["pairs"][0]["后期年份"]==2025


def test_duplicate_block_zero_and_repaired_are_not_substituted():
    from pavement_knowledge.agent_v5.orchestration_v5_5.performance_forecast import predict, Spec
    for rows in ([survey(2024),survey(2024),survey(2025)],
                 [survey(2024,None,**{"PCI（修补）":85}),survey(2025)],
                 [survey(2024,0),survey(2025,0)]):
        assert not predict(rows,Spec())["annual"]
    f=predict([survey(2024),survey(2025,0)],Spec())
    assert f["annual"] and all(r["预测均值"]==0 for r in f["annual"])
