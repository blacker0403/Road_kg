"""Interactive intent changes, native function binding and audited local tool results."""
import json
import sqlite3

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q, server
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


DATA = """行号,年份,管理段,路线,方向,车道,起点m,终点m,路面,PCI,PQI,PSSI,PWI,养护历史,交通量
摘1,2025,不可外发段,S812,上行,A,1000,1100,沥青,88.769,87,83,,一次养护,0
摘2,2025,不可外发段,S812,下行,B,1000,1100,沥青,72,78,,,,1341
"""
QUESTIONS = ("汇总一下当前的原始检测数据有哪些？还缺什么？",
             "能否支持未来五年养护规划？","当前数据能否支持未来的五年养护规划？")
TOOLS = ("inspect_inventory","assess_five_year_plan","assess_five_year_plan")


def work(tmp_path,client=None):
    a=Assistant(tmp_path/"work",client=client)
    p=a.import_project("检测内部.xlsx.csv",DATA.encode(),"内部计划","m")
    return a,a.create_session(p["project_id"])


def make_live(tmp_path,monkeypatch):
    monkeypatch.setattr(server,"preflight",lambda: None)
    ep=q.Endpoint("fake.invalid",443,"192.168.0.5","private-test-key")
    monkeypatch.setattr(server.Endpoint,"load",lambda *,surge:ep)
    return server.build_agent(tmp_path/"test","qwen").client


def answer(name, *, relation="new", args=None):
    if args is None:
        args = {"relation":relation}
        if name!="run_project_analysis":
            args["focus"]="overview"
    return {"id":"call_a13","type":"function","function":{"name":name,"arguments":
            json.dumps(args,ensure_ascii=False)}}


def response(calls=None,delivery=None,finish=None):
    msg={"role":"assistant","reasoning_content":"PRIVATE-HIDDEN-THOUGHT","content":None}
    if calls is not None:
        msg["tool_calls"]=calls
    else:
        msg["content"]=json.dumps(delivery or {"question":"","explanation":"check","outcome":"answer"})
    return 200,json.dumps(dict(model=q.MODEL,usage={"completion_tokens":101,"completion_tokens_details":{
                  "reasoning_tokens":87}},choices=[dict(finish_reason=finish or ("tool_calls" if calls else "stop"),
                  message=msg)])).encode()


def test_three_turns_answer_project_scope_and_actual_planning_question_offline(tmp_path):
    a,sid=work(tmp_path)
    results=[a.chat(t,session_id=sid) for t in QUESTIONS]
    assert len({r["answer"] for r in results})==3
    assert [r["actions"][0]["tool"] for r in results]==list(TOOLS)
    assert all(not r["model_used"] and r["model_calls"]==0 for r in results)
    assert "2025" in results[0]["answer"] and "PSSI" in results[0]["answer"]
    assert all("五年" in r["answer"] and "0对" in r["answer"] for r in results[1:])
    assert "下一步" in results[2]["answer"] and "预算" in results[2]["answer"]
    assert all("指标与原表核查" not in str(r["artifacts"]) for r in results)
    back=a.chat("请逐段列出PCI，仅查上行。",session_id=sid)
    assert back["artifacts"][0]["preview"][0]["PCI"]==88.769
    assert "五年规划" not in back["answer"]


def test_native_selection_receipt_privacy_and_actual_accounting(tmp_path,monkeypatch):
    client=make_live(tmp_path,monkeypatch)
    a,sid=work(tmp_path,client)
    sent=[]
    def exchange(ep,raw):
        body=json.loads(raw)
        sent.append(body)
        text=json.dumps(body,ensure_ascii=False)
        assert not any(x in text for x in ("PRIVATE-HIDDEN", "不可外发段", "S812", "摘1", "检测内部", "88.769", "一次养护", "内部计划"))
        if "tools" in body:
            assert body["tool_choice"]=="required" and not body["parallel_tool_calls"]
            assert body["thinking"]["type"]=="enabled" and body["reasoning_effort"]!="none"
            index=sum("tools" in r for r in sent)-1
            assert QUESTIONS[index] in body["messages"][-1]["content"]
            return response([answer(TOOLS[index],relation="followup" if index==2 else "new")])
        assert body["response_format"]["json_schema"]["strict"]
        assert body["messages"][-1]["role"]=="tool"
        assert body["messages"][-1]["tool_call_id"]=="call_a13"
        assert "matched" in body["messages"][-1]["content"]
        return response()
    monkeypatch.setattr(q,"_exchange",exchange)
    results=[a.chat(t,session_id=sid) for t in QUESTIONS]
    assert len(sent)==client.calls==6 and len({r["answer"] for r in results})==3
    assert all(r["model_used"] and r["model_calls"]==2 and r["thinking_requested"] for r in results)
    assert all(r["reasoning_tokens"]==174 and r["actions"][0]["origin"]=="model" for r in results)
    assert [r["actions"][0]["tool"] for r in results]==list(TOOLS)
    assert [r["finish"] for r in client.records()]==["tool_calls","stop"]*3
    assert all(r["outcome"]=="ok" for r in client.records())
    assert "PRIVATE-HIDDEN" not in str(a.session(sid))
    assert b"PRIVATE-HIDDEN" not in client.path.read_bytes()


@pytest.mark.parametrize("bad", [
    [answer("delete_everything")], [answer("inspect_inventory",args={"path":"private"})],
    [answer("inspect_inventory"), answer("assess_five_year_plan")],
    [answer("inspect_inventory",relation="invalid")], [],
])
def test_unsanctioned_model_work_falls_back_without_replay(tmp_path,monkeypatch,bad):
    client=make_live(tmp_path,monkeypatch)
    monkeypatch.setattr(q,"_exchange",lambda *args:response(bad,finish="tool_calls"))
    a,sid=work(tmp_path,client)
    r=a.chat(QUESTIONS[1],session_id=sid)
    assert r["model_calls"]==client.calls==1 and r["model_error"]
    assert r["actions"][0]["origin"]=="local" and r["actions"][0]["status"]=="fallback"
    assert "五年" in r["answer"] and "0对" in r["answer"]
    assert not r["model_used"] and r["local_only"] and "private" not in str(r)


def test_budget_and_projection_do_not_leak_or_hide_partial_success(tmp_path,monkeypatch):
    client=make_live(tmp_path,monkeypatch)
    client.limit=1
    monkeypatch.setattr(q,"_exchange",lambda *args:response([answer("assess_five_year_plan")]))
    a,sid=work(tmp_path,client)
    block=a.chat("api_key: abcdefg",session_id=sid)
    assert not block["model_used"] and client.calls==0 and not a.session(sid)["turns"]
    r=a.chat(QUESTIONS[1],session_id=sid)
    assert r["model_calls"]==1 and r["model_used"] and r["model_error"]=="quota"
    assert r["actions"][0]["origin"]=="model" and "五年" in r["answer"]
    after=a.chat(QUESTIONS[2],session_id=sid)
    assert client.calls==1 and after["model_calls"]==0 and after["local_only"]
    assert not after["thinking_requested"] and after["actions"][0]["origin"]=="local"


def test_roll_forward_from_legacy_topic_and_preserve_explicit_subset(tmp_path):
    a,sid=work(tmp_path)
    # A persisted old receipt has no action list or topic boundary.
    with sqlite3.connect(a.history.path) as db:
        db.execute("UPDATE sessions SET revision=1 WHERE session_id=?",(sid,))
        db.execute("INSERT INTO turns VALUES(?,?,?,?)",(sid,1,"只查上行，汇总原始检测数据。",json.dumps(
            dict(answer="旧答复",artifacts=[],evidence=[],source_revision="old"))))
    current=a.chat("这些资料能做未来5年养护计划吗？",session_id=sid)
    assert "五年" in current["answer"] and current["artifacts"][0]["preview"][0]["检测记录数"]==1
    assert a.session(sid)["turns"][0]["result"]["answer"]=="旧答复"
    full=a.chat("换个问题，盘点一下全项目的检测资料，有哪些缺失？",session_id=sid)
    assert full["artifacts"][0]["preview"][0]["检测记录数"]==2


def test_followup_reuses_only_verified_same_scope_and_answers_why(tmp_path,monkeypatch):
    a,sid=work(tmp_path)
    first=a.chat(QUESTIONS[1],session_id=sid)
    second=a.chat(QUESTIONS[2],session_id=sid)
    third=a.chat("为什么只够做初筛？我该优先补什么？",session_id=sid)
    assert len({r["answer"] for r in (first,second,third)})==3
    assert "两次" in third["answer"] or "变化速度" in third["answer"]
    assert "2024" in third["answer"] and "2025" in third["answer"]
    assert second["actions"][0]["status"]==third["actions"][0]["status"]=="reused"
    assert "复用" in "".join(third["steps"])
    assert second["artifacts"][0]["artifact_id"]==first["artifacts"][0]["artifact_id"]
    assert a.artifact(third["artifacts"][0]["artifact_id"],sid)["rows"][0]["检测记录数"]==2
    narrowed=a.chat("只看上行。",session_id=sid)
    assert narrowed["actions"][0]["status"]=="ok"
    assert narrowed["artifacts"][0]["preview"][0]["检测记录数"]==1
    a.add_material(first["project_id"],"新增说明.md","测试文本。".encode())
    changed=a.chat("继续判断能否支持五年养护规划？",session_id=sid)
    assert changed["actions"][0]["status"]=="ok"
    assert changed["artifacts"][0]["preview"][0]["随件数"]==1


def test_report_receipt_tamper_never_silently_reused(tmp_path):
    a,sid=work(tmp_path)
    r=a.chat(QUESTIONS[1],session_id=sid)
    with sqlite3.connect(a.history.path) as db:
        db.execute("update results set body='{}' where id=?",(r["artifacts"][0]["artifact_id"],))
    with pytest.raises(ValueError):
        a.chat(QUESTIONS[2],session_id=sid)
    assert len(a.session(sid)["turns"])==1


def test_old_turns_do_not_make_unmatched_scope_call_the_model(tmp_path,monkeypatch):
    client=make_live(tmp_path,monkeypatch)
    monkeypatch.setattr(q,"_exchange",lambda *args:pytest.fail("empty project slice must not be dispatched"))
    a,sid=work(tmp_path,client)
    r=a.chat("只看 S999 的数据，能否支持五年养护规划？",session_id=sid)
    assert r["delivery_status"]=="blocked_missing_data" and r["model_calls"]==0


def test_task_specific_question_without_project_does_not_claim_planning_results(tmp_path):
    a=Assistant(tmp_path/"work")
    ans=a.chat("当前数据能否支持五年养护规划？",session_id=a.create_session())
    assert "没有可盘点" in ans["answer"] and "可以支持五年" not in ans["answer"]
    assert ans["delivery_status"]!="delivered"


@pytest.mark.parametrize("missing", [1, 2])
def test_incomplete_usage_is_not_presented_as_whole_turn_cost(tmp_path,monkeypatch,missing):
    client=make_live(tmp_path,monkeypatch)
    a,sid=work(tmp_path,client)
    def exchange(_,raw):
        body=json.loads(raw)
        assert body["thinking"]=={"type":"enabled"} and body["reasoning_effort"]=="medium"
        step=1 if "tools" in body else 2
        code,raw=response([answer(TOOLS[0])]) if step==1 else response()
        if step==missing:
            obj=json.loads(raw)
            del obj["usage"]["completion_tokens_details"]
            raw=json.dumps(obj).encode()
        return code,raw
    monkeypatch.setattr(q,"_exchange",exchange)
    result=a.chat(QUESTIONS[0],session_id=sid)
    assert result["model_used"] and result["model_calls"]==2
    assert result["reasoning_tokens"] is None


def test_no_fabricated_tool_receipt_for_independent_scenario(tmp_path,monkeypatch):
    client=make_live(tmp_path,monkeypatch)
    a,sid=work(tmp_path,client)
    text="2034年K1+200至K2+050这段水泥混凝土路面，长度850米，PQI 73、PCI 63、RQI 71。请分别比对板块更换和加铺的适用条件并给出意见。"
    monkeypatch.setattr(q,"_exchange",lambda *args:pytest.fail("no tool was selected for this empty project slice"))
    r=a.chat(text,session_id=sid)
    assert r["local_only"] and not r["model_used"] and r["model_calls"]==0
    assert r["artifacts"][0]["title"]=="工法与分期条件对照"


def test_assessment_does_not_repeat_generic_advice_when_switching_tasks(tmp_path,monkeypatch):
    client=make_live(tmp_path,monkeypatch)
    a,sid=work(tmp_path,client)
    menus=[]
    def exchange(_,raw):
        body=json.loads(raw)
        if "tools" in body:
            return response([answer(TOOLS[min(2,len(menus))])])
        options=json.loads(body["messages"][-1]["content"])["可选意见"]
        menus.append(options)
        key=next((k for k in options if k!="check"),"check")
        return response(delivery={"question":"","outcome":"answer","explanation":key})
    monkeypatch.setattr(q,"_exchange",exchange)
    turns=[a.chat(text,session_id=sid) for text in (*QUESTIONS,*[QUESTIONS[-1]]*3)]
    first=menus[0]["strength"]
    assert first in turns[0]["answer"] and all(first not in t["answer"] for t in turns[1:])
    assert all("strength" not in m for m in menus[1:])
    assert len(menus)==4 and all(len(m)>1 for m in menus)
    assert menus[-1]["check"] not in turns[-1]["answer"]
    assert "五年" in turns[-1]["answer"] and [t["model_calls"] for t in turns]==[2,2,2,2,1,1]


def test_explicit_next_steps_needs_only_one_native_request(tmp_path,monkeypatch):
    client=make_live(tmp_path,monkeypatch)
    a,sid=work(tmp_path,client)
    def exchange(_,raw):
        assert "tools" in json.loads(raw), "the focused tool has already answered the question"
        return response([answer(TOOLS[1],args={"relation":"new","focus":"next_steps"})])
    monkeypatch.setattr(q,"_exchange",exchange)
    r=a.chat("要做五年养护规划，应该先补什么？",session_id=sid)
    assert r["delivery_status"]=="delivered" and not r["model_error"]
    assert r["model_used"] and not r["local_only"] and r["model_calls"]==client.calls==1
    assert r["reasoning_tokens"]==87 and r["actions"][0]["origin"]=="model"
    assert "2024" in r["answer"] and "3. " in r["answer"] and "预算" in r["answer"]
    assert "未重复调用" in "".join(r["steps"])
