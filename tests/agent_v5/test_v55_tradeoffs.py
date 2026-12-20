"""Compare feasible alternatives without changing the user's decision or model-visible payload."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q, tradeoffs as t


def candidate(code, cost, value, burden, **extra):
    return dict(组合=code,资源=cost,资源单位="万元",效果=value,效果单位="公里",负担=burden,负担单位="工时",
                核验="资源可行",工作="内部工序", **extra)


def choices():
    return [candidate("丁",7,10,11),candidate("戊",12,16,9),candidate("己",8,10,11)]


def make(rows,kind="候选比选",**info):
    return t.prepare(["比较方案，说明取舍。"],rows,dict(type=kind,**info))


def test_selecting_axis_only_reorders_verified_comparisons_and_ties():
    rows=choices()
    plan=make(rows)
    assert set(plan.axes)=={"效果","资源","负担"}
    assert "内部" not in str(plan.axes)
    r=plan.render("负担","E5")
    assert [z["方案"] for z in r["rows"]]==["丁","戊","己"]
    assert [z["负担距最优"] for z in r["rows"]]==[2,0,2]
    assert [z["资源距最优"] for z in r["rows"]]==[0,5,1]
    assert [z["效果距最优"] for z in r["rows"]]==[6,0,6]
    assert all(z["依据"]=="E5" for z in r["rows"])
    assert r["summary"].startswith("按负担") and "戊" in r["summary"]
    assert plan.render("资源","E5")["rows"]==r["rows"]
    assert all("依据" not in z for z in rows)
    assert "丁、己" in make(rows[:1]+rows[-1:]).render("效果","E1")["summary"]


def test_invalid_option_does_not_establish_best_or_recommendation():
    rows=choices()
    rows[1].update(核验="超限4",用户点选=True)
    x=make(rows,selected="戊",selected_feasible=False).render("效果","E1")
    assert x["rows"][1]["效果距最优"] is None and x["rows"][0]["效果距最优"]==0
    assert "不替换" in x["summary"] and "戊" in x["summary"]
    assert not make([rows[1]])
    assert not make(rows,available_unconfirmed=True)
    assert not make(rows,mixed_effect_units=True)
    assert not make(rows,unmatched_count=1)
    assert not make(rows+[rows[1]])
    rows[0]["效果单位"]="平方米"
    assert not make(rows)


def test_annual_receipts_use_final_cumulative_amount_and_tightest_year_not_first():
    rows=[]
    for name,annual in [("甲",[3,7]),("乙",[6,3]),("丙",[11,1])]:
        for index,amount in enumerate(annual):
            rows.append(dict(方案=name,年度=2031+index,支出=amount,余额=10-amount,累计支出=sum(annual[:index+1]),
                             金额单位="万元",覆盖行数=3,占用天数=4,整套核验="逐年可行" if name!="丙" else "首年超限"))
    r=make(list(reversed(rows)),"分期投资").render("累计支出","E3")
    by={z["方案"]:z for z in r["rows"]}
    assert by["甲"]["累计支出距最优"]==1 and by["甲"]["最低年度余额"]==3
    assert by["乙"]["最低年度余额"]==4 and by["丙"]["最低年度余额"]==-1
    assert by["丙"]["累计支出距最优"] is None
    assert not make(rows[:-1],"分期投资")


def test_response_can_select_only_a_locally_authorized_axis(tmp_path,monkeypatch):
    client=q.PrivateQwen(tmp_path/"temp.sqlite",q.Endpoint("a",1,"127.0.0.1","synthetic-local-key"))
    context={"委托":"按低投入比较","比较维度":["资源","负担"]}
    def respond(value):
        def send(ep,body):
            schema=json.loads(body)["response_format"]["json_schema"]["schema"]
            assert schema["properties"]["axis"]["enum"]==["资源","负担"]
            assert "axis" in schema["required"]
            payload=dict(axis=value,question="",outcome="partial",explanation="参见对照表。")
            return 200,json.dumps(dict(model=q.MODEL,choices=[dict(finish_reason="stop",
                    message=dict(content=json.dumps(payload)))])).encode()
        monkeypatch.setattr(q,"_exchange",send)
    respond("资源")
    assert client.decide(context,"sid",1).axis=="资源"
    respond("更换方案")
    with pytest.raises(q.InferenceError,match="invalid"):
        client.decide(context,"sid",2)


@pytest.mark.parametrize("flag",["scope_conflict","source_conflict"])
def test_scope_conflict_is_not_reintroduced(flag):
    assert not make(choices(),**{flag:True})
