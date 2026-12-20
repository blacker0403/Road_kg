"""Assumptions and next actions remain separate from immutable tabular facts."""
import json

import pytest
from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q
from pavement_knowledge.agent_v5.orchestration_v5_5.briefing import briefing
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


def brief(original,evidence,changes=()):
    return briefing([original,*changes],evidence,[])


def test_work_sheet_actions_only_allow_feasible_options():
    briefed=brief("请推荐方案。",{"工作单与情景试算":{"type":"候选比选","feasible_count":2,
        "alternatives":[{"id":"甲","效果":1,"资源":6,"负担":3,"核验":"资源可行"},
                        {"id":"乙","效果":9,"资源":3,"负担":1,"核验":"超限"},
                        {"id":"丙","效果":8,"资源":7,"负担":2,"核验":"资源可行"}]}})
    assert briefed.choices and not any("乙" in s for s in briefed.choices.values())
    assert any("丙" in s and "效果" in s for s in briefed.choices.values())
    assert any("甲" in s and "资源" in s for s in briefed.choices.values())


def test_no_approved_alternative_for_unpriced_or_infeasible_work():
    r=brief("核算滚动排期，推荐一个方案。",{"工作单与情景试算":{"type":"滚动排期","status":"infeasible","feasible_count":0}})
    assert r.choices and all("可行排期" not in s for s in r.choices.values())
    r=brief("做方案比选。",{"工作单与情景试算":{"type":"候选比选","mixed_effect_units":True,
        "alternatives":[{"id":"甲","效果":10,"资源":4,"负担":2,"核验":"资源可行"}]}})
    assert not any("效果优先" in s for s in r.choices.values())


def test_result_schema_cannot_rewrite_a_calculation(tmp_path,monkeypatch):
    ep=q.Endpoint("unit.invalid",443,"192.168.42.3","fixture-secret")
    client=q.PrivateQwen(tmp_path/"usage.sqlite3",ep)
    args={"委托":"逐项列出数值。","可选意见":{"inspect":"请对照原始记录。","data":"仅按有值项比较。"},
          "仍可询问":False}
    seen=[]
    def send(ep,body):
        schema=json.loads(body)["response_format"]["json_schema"]["schema"]
        seen.append(schema)
        return 200,json.dumps({"model":q.MODEL,"choices":[{"finish_reason":"stop","message":{
            "content":json.dumps({"outcome":"answer","question":"","explanation":"错误结论。" if len(seen)==1 else "inspect"})}}]}).encode()
    monkeypatch.setattr(q,"_exchange",send)
    with pytest.raises(q.InferenceError,match="invalid"):
        client.decide(args,"fixture",1)
    assert seen[0]["properties"]["explanation"]["enum"]==["inspect","data"]
    assert seen[0]["properties"]["question"]["enum"]==[""]
    assert client.decide(args,"fixture",2).explanation=="请对照原始记录。"


def test_checklist_may_elicit_missing_audit_scope_without_sending_documents():
    r=brief("核查应急结算和计划项目，有部分重叠，比较口径还没定。",{"跨资料核对底稿":{"checks":["应急履约"],"pending_items":2}})
    assert r.choices and any("项目" in s and "重叠" in s for s in r.questions)
    after=brief("核查应急结算和计划项目，有部分重叠，比较口径还没定。",{"跨资料核对底稿":{"checks":["应急履约"],"pending_items":2}},["按项目整体。"])
    assert not after.questions


def test_local_source_and_model_decision_are_auditable(tmp_path,monkeypatch):
    ep=q.Endpoint("unit.invalid",443,"192.168.2.2","fixture-secret")
    a=Assistant(tmp_path/"work",client=q.PrivateQwen(tmp_path/"work"/"use.sqlite3",ep))
    table="年份,路线,方向,起点m,终点m,长度m,PCI,RQI\n2024,G303,上行,3000,3100,100,80,91\n2024,G303,上行,3100,3200,100,88,92\n"
    p=a.import_project("obs.csv",table.encode(),"合成测试","m")["project_id"]
    wire=[]
    def send(ep,body):
        spec=json.loads(body)
        wire.append(json.loads(spec["messages"][-1]["content"]))
        choice=spec["response_format"]["json_schema"]["schema"]["properties"]["explanation"]["enum"][0]
        return 200,json.dumps({"model":q.MODEL,"choices":[{"finish_reason":"stop","message":{
            "content":json.dumps({"outcome":"answer","question":"","explanation":choice})}}]}).encode()
    monkeypatch.setattr(q,"_exchange",send)
    r=a.chat("请按G303逐段列出PCI，计算算术平均值。",session_id=a.create_session(p))
    assert len(wire)==1 and wire[0]["可选意见"] and not wire[0]["仍可询问"]
    assert "84" in r["answer"] and r["delivery_status"]=="delivered"
    assert "G303" not in json.dumps(wire,ensure_ascii=False)
    assert r["artifacts"] and r["model_used"]


def test_claims_of_execution_do_not_get_a_prose_channel():
    for query in ("仅计算PCI均值。","原表各项单位统一吗？","逐行按RDI从高到低排序。","估算推迟维修的资金。"):
        r=brief(query,{"指标与原表核查":{"matched":5,"valid":{"PCI":5}}})
        assert r.choices
    assert "consult" in brief("没有项目时如何梳理养护资料？",{}).choices


def test_specific_questions_need_choices_or_critical_missing_input():
    r=brief("业主还没定按哪套方案为基准，先分析工作单。",{"工作单与情景试算":{"type":"分期投资","computed_count":3}})
    assert r.ask and r.questions
    r=brief("只摘录数据。",{"指标与原表核查":{"matched":3,"valid":{"RQI":3}}})
    assert not r.ask


def test_manual_pick_overrides_all_competing_recommendations_even_if_over_budget():
    for ok in (True,False):
        sheet={"type":"候选比选","feasible_count":2,"preferred":["乙"],"selected":"甲","selected_feasible":ok,
               "alternatives":[{"id":"甲","核验":"资源可行" if ok else "超限","效果":1},
                               {"id":"乙","核验":"资源可行","效果":3}]}
        r=brief("我选甲，比较效果。",{"工作单与情景试算":sheet})
        assert not r.questions and "selected" in r.choices
        assert not any("乙" in s for s in r.choices.values())
        assert "甲" in r.choices["selected"] and ("未通过" in r.choices["selected"]) is (not ok)


def test_objective_constraints_exclude_irrelevant_optima():
    sheet={"type":"候选比选","feasible_count":2,"preferred":["甲"],"objective":"resource",
           "objective_status":"quantified",
           "alternatives":[{"id":"甲","核验":"资源可行","资源":1,"效果":1},
                           {"id":"乙","核验":"资源可行","资源":8,"效果":8}]}
    r=brief("优先节约资源。",{"工作单与情景试算":sheet})
    assert "甲" in r.choices["objective"] and all("乙" not in item for item in r.choices.values())
    assert not r.questions
    for status in ("unmeasured","mixed_units"):
        r=brief("另有未量化目标。",{"工作单与情景试算":{**sheet,"objective_status":status,"preferred":[]}})
        assert not any(key.startswith("criterion")for key in r.choices)
        assert "objective" in r.choices and "优先复核" not in r.choices["objective"]


def test_question_is_one_short_request_without_a_model_generated_factual_preface():
    from pavement_knowledge.agent_v5.orchestration_v5_5.delivery import compose
    def query(text):
        return compose(q.Decision(outcome="clarify",question=text,explanation="按表核对。"),[]).question
    assert query("按测算甲为84.91，远超原预算。您选哪一项？")=="您选哪一项？"
    assert not query("首选方案能覆盖999公里，您同意吗？")
    assert not query("投入上限是多少？是否有别的条件？")
    assert query("取舍时优先降低干扰还是减少费用？")=="取舍时优先降低干扰还是减少费用？"


def test_documented_decision_questions_use_a_short_whitelist(monkeypatch,tmp_path):
    r=brief("我还没决定是按重叠区段还是整个项目核对。",{"跨资料核对底稿":{"checks":["应急履约"],"pending_items":3}})
    assert r.ask and r.questions
    opts={"可选意见":r.choices,"备选问题":list(r.questions),"仍可询问":True}
    payload=json.loads(q._request(opts))
    schema=payload["response_format"]["json_schema"]["schema"]["properties"]
    assert schema["question"]["enum"]==["",*r.questions]
    ep=q.Endpoint("unit.invalid",443,"192.168.1.12","fixture-secret")
    client=q.PrivateQwen(tmp_path/"usage.sqlite3",ep)
    def call(ep,body):
        return 200,json.dumps({"model":q.MODEL,"choices":[{"finish_reason":"stop","message":{
           "content":json.dumps({"outcome":"partial","question":"确认已发生的工程签发吗？","explanation":"check"})}}]}).encode()
    monkeypatch.setattr(q,"_exchange",call)
    with pytest.raises(q.InferenceError,match="invalid"):
        client.decide(opts,"synthetic",1)


def test_tentative_intervention_and_provenance_are_visible_uncertainties():
    r=brief("检测跳变，假设前期曾维修，暂无工程记录。",{"指标与原表核查":{"matched":5,"valid":{"PCI":4}}})
    assert r.ask and any("工程" in q and "核" in q for q in r.questions)
    r=brief("有两个清单，重叠段最终归属我来定。",{"工作单与情景试算":{"type":"重叠扣减"}})
    assert r.ask and any("归属" in q for q in r.questions)


def test_no_evidence_cannot_manufacture_a_project_outcome(tmp_path,monkeypatch):
    ep=q.Endpoint("unit.invalid",443,"192.168.2.2","test-session")
    a=Assistant(tmp_path/"engine",client=q.PrivateQwen(tmp_path/"usage.db",ep))
    seen=[]
    def send(ep,body):
        request=json.loads(body)
        seen.append(request["response_format"]["json_schema"]["schema"]["properties"])
        reply={"outcome":"answer","question":"","explanation":"已经复核过了，直接安排大修。"}
        return 200,json.dumps({"model":q.MODEL,"choices":[{"finish_reason":"stop","message":{
            "content":json.dumps(reply)}}]}).encode()
    monkeypatch.setattr(q,"_exchange",send)
    result=a.chat("本段是否应该立即大修？",session_id=a.create_session("empty"))
    assert seen and seen[0]["explanation"]["enum"] and seen[0]["question"]["enum"]
    assert "直接安排" not in result["answer"] and "未" in result["answer"]
    assert result["local_only"] and not result["model_used"]


def test_general_definitions_do_not_confirm_observations_offline(tmp_path):
    a=Assistant(tmp_path/"engine")
    r=a.chat("PCI与RQI反映什么？能否仅据这两项确认基层已坏？",session_id=a.create_session("empty"))
    assert "路面损坏" in r["answer"] and "行驶质量" in r["answer"]
    assert "基层" in r["answer"] and "不能" in r["answer"] and not r["artifacts"]


def test_prompt_projection_excludes_source_row_labels_and_separate_station_values(tmp_path):
    from test_v55_runtime import LocalStub
    model=LocalStub()
    a=Assistant(tmp_path/"engine",client=model)
    raw="""行号,年份,路线,方向,车道,起点m,终点m,长度m,PCI,RQI
独有编号甲,2024,S88,上行,A,102000,102100,100,63.157,89.945
独有编号乙,2025,S88,上行,A,102000,102100,100,91.13,95.02
"""
    pid=a.import_project("表.csv",raw.encode(),"合成","m")["project_id"]
    sid=a.create_session(pid)
    turn=a.chat("只查2024年，核对独有编号甲的起点102000米，终点102100米，按年算PCI和RQI均值。",session_id=sid)
    assert turn["artifacts"]
    text=json.dumps(model.seen[-1],ensure_ascii=False)
    for key in ("独有编号","102000","102100","63.157","89.945","min_index","max_index","63.16"):
        assert key not in text
    a.chat("补入2025年，原表行号444267另核。",session_id=sid)
    assert "444267" not in json.dumps(model.seen[-1],ensure_ascii=False)
    assert "63.157" not in json.dumps(model.seen[-1],ensure_ascii=False)


def test_only_nondominated_affordable_alternatives_are_recommended_in_overview():
    data={"type":"候选比选","feasible_count":2,"frontier":["乙"],
          "alternatives":[{"id":"甲","核验":"资源可行","负担":6,"效果":5,"资源":15},
                          {"id":"乙","核验":"资源可行","负担":2,"效果":5,"资源":10}]}
    def options(**update):
        return brief("推荐一个方案。",{"工作单与情景试算":dict(data,**update)}).choices
    assert "甲" not in "".join(options().values())
    assert "乙" in "".join(options().values())
    for patch in ({"mixed_effect_units":True},{"available_unconfirmed":True},{"frontier":[]}):
        assert not any(k.startswith("criterion") or k=="single" for k in options(**patch))
