"""A single model selection can trigger a verified multi-step deliverable."""
import json
from copy import deepcopy
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import commission_actions as ca, private_qwen as q
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


def data():
    return [dict(行号=f"摘{i}",年份=2023,路线="S844",管理段="匿名测试区",方向="上行",车道="C",
                 起点m=i*100,终点m=i*100+100,长度m=100,PCI=score,PQI=90+i,原表PCI等级="良",
                 纵缝原列=width,纵缝单位="米",构造物="桥梁" if i>2 else "路基",路面="沥青")
            for i,(score,width) in enumerate([(87,0),(80,.75),(80,None),(None,0)],1)]


def test_plan_binds_sources_and_audits_one_row_per_input():
    records=data()
    previous=deepcopy(records)
    plan=ca.offer(records)
    assert ca.DEFAULT in plan and "按PCI低分与邻段复核" in plan
    assert "按RQI低分与邻段复核" not in plan
    assert not any(t in str(plan) for t in ("匿名测试区","S844","摘1","0.75"))
    receipt=ca.fulfil("按PCI低分与邻段复核",records)
    keys=receipt["rows"]
    assert [r["组内复核位次"] for r in keys]==[3,1,1,None]
    assert [r["与前段差分"] for r in keys]==[None,-7,0,None]
    assert keys[1]["相邻后段行号"]=="摘3" and keys[2]["与后段差分"] is None
    assert records==previous and ca.audit(receipt,records,"按PCI低分与邻段复核")==""
    keys[0]["组内复核位次"]=1
    assert ca.audit(receipt,records,"按PCI低分与邻段复核")
    assert ca.fulfil(ca.DEFAULT,records) is None
    assert ca.fulfil("写回项目",records) is None


@pytest.mark.parametrize("delta",[dict(方向="下行"),dict(车道="D"),dict(年份=2022),dict(PCI口径="另一口径"),
                                  dict(路面="水泥"),dict(管理段="相邻区"),dict(路线="G42")])
def test_neighbours_must_share_measurement_basis(delta):
    records=data()
    records[1].update(delta)
    r=ca.fulfil("按PCI低分与邻段复核",records)["rows"]
    assert r[0]["相邻后段行号"] is None and r[2]["相邻前段行号"] is None


def test_duplicates_or_holes_do_not_create_fictitious_neighbours():
    records=data()
    records.append(dict(records[1],行号="摘5"))
    r=ca.fulfil("按PCI低分与邻段复核",records)["rows"]
    assert r[0]["相邻后段行号"] is None and r[2]["相邻前段行号"] is None
    assert "重复" in r[0]["后段状态"]


def test_domain_dispositions_are_distinct_from_original_values():
    records=data()
    absolute=ca.fulfil(ca.DEFECT,records)
    r=absolute["rows"]
    assert len(r)==4 and [x["原列状态"] for x in r]==["零值","有非零记录","缺测","零值"]
    assert "0.75" in absolute["summary"] and "暂记" in r[1]["暂记处理"] and "原始" in r[1]["补调处理"]
    assert all(x["原列值"]!=0 for x in r if x["原列状态"]=="缺测")
    check=ca.fulfil(ca.GRADE,records)["rows"][0]
    assert check["原表PCI等级"]=="良" and check["弯沉核对"]=="缺弯沉，无法判矛盾"
    assert check["建议调级"] is None
    job=ca.fulfil(ca.STRUCTURE,records)["rows"][0]
    assert job["建议断面m"]==150 and "加宽" in job["对照布点"] and "主线" in job["对照布点"]
    rut=ca.fulfil(ca.RUT,records)["rows"][1]
    assert "左右轮迹" in rut["对照布点"] and rut["断面性质"].startswith("建议")
    bad=[dict(records[0],终点m=50)]
    assert ca.fulfil(ca.RUT,bad)["rows"][0]["建议断面m"] is None


def test_package_breaks_on_gaps_or_change_of_structure():
    rows=data()
    rows[3].update(起点m=451,终点m=551)
    receipt=ca.fulfil(ca.LOTS,rows)
    assert [r["候选作业段"] for r in receipt["rows"]]==[1,1,2,3]
    assert [r["作业段范围米"] for r in receipt["rows"]]==[200,200,100,100]
    assert "3" in receipt["summary"] and "4" in receipt["summary"]
    assert all(r["合并节约元"] is None for r in receipt["rows"])
    assert ca.audit(receipt,rows,ca.LOTS)==""
    receipt["rows"].pop()
    assert ca.audit(receipt,rows,ca.LOTS)


def test_network_check_requires_independent_correspondence():
    rows=data()
    report=ca.fulfil(ca.NETWORK,rows)
    assert all(r["既有路网对照"]=="未绑定对应底表" and r["是否一致"] is None for r in report["rows"])
    assert "技术等级" in report["rows"][0]["本表待核字段"] and not report["complete"]


def test_new_action_schema_is_local_finite_and_validated(tmp_path,monkeypatch):
    sent=[]
    def exchange(ep,body):
        request=json.loads(body)
        sent.append(request)
        schema=request["response_format"]["json_schema"]["schema"]
        assert "assignment" in schema["required"]
        assert list(schema["properties"])[0]=="assignment" and "enum" in schema["properties"]["assignment"]
        selected=ca.DEFECT if len(sent)==1 else "去外部查询"
        obj=dict(outcome="answer",question="",explanation="check",assignment=selected)
        for field in ("primary","axis"):
            if field in schema["properties"]:
                obj[field]=schema["properties"][field]["enum"][0]
        return 200,json.dumps(dict(model=q.MODEL,choices=[dict(finish_reason="stop",message={"content":json.dumps(obj)})])).encode()
    monkeypatch.setattr(q,"_exchange",exchange)
    client=q.PrivateQwen(tmp_path/"calls.db",q.Endpoint("unit.invalid",443,"192.168.0.2","test-only-stub"))
    agent=Assistant(tmp_path/"state",client=client)
    csv=("年份,路线,方向,车道,起点m,终点m,长度m,PCI,纵缝,纵缝单位\n"
         "2023,S844,上行,C,100,200,100,90,0,米\n2023,S844,上行,C,200,300,100,84,0.75,米\n")
    pid=agent.import_project("input.csv",csv.encode(),"测试路","m")["project_id"]
    sid=agent.create_session(pid)
    result=agent.chat("请排查纵缝记录是否异常，比较暂记和补调原始资料的区别。",session_id=sid)
    assert client.calls==1 and len(sent)==1 and result["model_used"]
    assert "S844" not in str(sent) and "0.75" not in str(sent)
    assert any("主项" in s and ca.DEFECT in s for s in result["steps"])
    assert result["artifacts"][0]["title"]==ca.TITLE
    assert "0.75" in result["answer"] and "纵缝" in result["answer"]
    assert agent.session(sid)["turns"][-1]["result"]==result
    bad=agent.chat("继续对照。",session_id=sid)
    assert client.calls==2 and bad["model_error"]=="invalid" and not bad["model_used"]
    assert bad["artifacts"] and all(r["title"]!=ca.TITLE for r in bad["artifacts"])


def test_faulty_receipt_is_quarantined_and_the_ordinary_sheet_survives(tmp_path,monkeypatch):
    class Client:
        def decide(self,context,sid,turn):
            assert ca.GRADE in context["主项工具"]
            return q.Decision(outcome="answer",assignment=ca.GRADE,explanation="以本轮证据为准。",question="")
    a=Assistant(tmp_path/"state",client=Client())
    pid=a.import_project("sample.csv",("年份,路线,方向,起点m,终点m,长度m,PCI\n"
                         "2024,S88,上行,50,100,50,86\n").encode(),"范围","m")["project_id"]
    sid=a.create_session(pid)
    monkeypatch.setattr(ca,"fulfil",lambda job,rows:{"rows":[]})
    res=a.chat("列出PCI，核对是否可调级。",session_id=sid)
    assert res["delivery_status"]=="partial"
    assert "未逐行覆盖" in res["answer"]
    assert "指标与原表核查" in {t["title"] for t in res["artifacts"]}
    assert ca.TITLE not in {t["title"] for t in res["artifacts"]}


def test_no_deduplication_across_distinct_records_and_no_inference_for_missing_labels():
    rows=data()
    rows[2].pop("构造物")
    rows[3].pop("构造物")
    r=ca.fulfil(ca.LOTS,rows)["rows"]
    assert r[2]["候选作业段"]!=r[3]["候选作业段"]
    records=rows[:2]+[dict(rows[0],行号="摘9")]
    r=ca.fulfil(ca.LOTS,records)["rows"]
    assert len({x["候选作业段"] for x in r})==3


@pytest.mark.parametrize("prompt,job",[
    ("逐段核查原分级是否与弯沉矛盾，给出是否调级的依据。",ca.GRADE),
    ("纵缝异常暂记还是补调原件？",ca.DEFECT),
    ("给出纵缝非零项。",None),
    ("请统计原表等级优良率。",None),
    ("我只想看PCI均值，不要求调级。",None),
])
def test_default_route_repairs_only_an_explicit_missing_deliverable(prompt,job):
    assert ca.required_job([prompt],ca.offer(data()))==job


def test_no_implicit_action_on_unmatched_local_sources_or_unsupported_columns():
    assert ca.required_job(["请比较纵缝暂记与补调原件。"],[ca.DEFAULT]) is None
    assert ca.required_job(["横缝是否暂记还是补调？"],ca.offer(data()),data()) is None
    assert ca.required_job(["纵缝异常暂记还是补调原件？","只要分组均值。"],ca.offer(data()),data()) is None
