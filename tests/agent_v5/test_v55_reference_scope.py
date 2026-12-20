"""Reference identity, a comparison hypothesis and spatial authorization are separate."""
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import commission_actions as jobs
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant, _calculate
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

SHEET = """各方案互斥。经费上限为90万元。
代号 | 候选工作 | 对应记录 | 资源·经费(万元) | 效果·覆盖度(公里) | 负担·劳力占用(人日)
A | 原地复查 | 摘1 | 35 | 9 | 7
B | 增补调查 | 摘1 | 51 | 19 | 13
C | 档案核验 | 摘1 | 18 | 4 | 6"""
QUESTION = "附件为G675上行K8100至K8300检测记录，请按附单比较方案，劳力占用优先，覆盖度不低于5公里。"
CSV = """行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,PQI,PCI,RQI,横缝原列
摘1,2019,G675,上行,B,8100,8300,200,水泥,95,94,93,4.1
摘2,2020,G675,上行,B,8100,8300,200,水泥,91,92,94,6.2
"""
def setup(tmp_path):
    app=Assistant(tmp_path/"state")
    pid=app.import_project("synthetic.csv",CSV.encode(),"合成记录","m")["project_id"]
    app.add_material(pid,"附单.md",SHEET.encode())
    sid=app.create_session(pid)
    def chat(message):
        r=app.chat(message,session_id=sid)
        return r,{e["title"]:app.artifact(e["artifact_id"],sid)["rows"] for e in r["artifacts"]}
    return chat


def test_scope_uncertainty_cannot_invalidate_existing_evidence(tmp_path):
    chat=setup(tmp_path)
    r,t=chat(QUESTION)
    a,b,c=t["工作单与情景试算"]
    assert "缺失或不唯一" not in r["answer"] and r["delivery_status"]=="partial"
    assert all(x["引用行号核对"]=="所引行均唯一" and not x["原表已配对"] for x in (a,b,c))
    assert all("范围待核" in x["核验"] and "摘录范围米" not in x for x in (a,b,c))
    assert [x["假设目标位次"] for x in (a,b,c)]==[1,2,None]
    assert "覆盖不足" in c["假设量化条件"]
    assert "可行方案分项差距" not in t
    r,t=chat("刚才的桩号单位为米。")
    assert "原表桩号单位待核" not in r["answer"]
    assert all(x["原表已配对"] for x in t["工作单与情景试算"])
    r,t=chat("撤销上次修改。")
    assert "原表桩号单位待核" in r["answer"]


@pytest.mark.parametrize("data,expected", [([],"未见引用行"),([{"行号":"摘1"}]*2,"引用行不唯一")])
def test_missing_or_duplicated_reference_is_not_promoted(data,expected):
    original=deepcopy(data)
    item=analyze_worksheet(QUESTION,data,instructions=SHEET,provisional=True)
    assert item["evidence"]["feasible_count"]==0
    assert all(r["引用行号核对"]==expected and "原表未配对" in r["核验"] for r in item["rows"])
    assert data==original


def test_referenced_grade_audit_even_when_station_is_unconfirmed(tmp_path):
    chat=setup(tmp_path)
    q="附件为G675上行K8100至K8300两年资料，逐段复核PCI等级与弯沉是否冲突。"
    r,t=chat(q)
    records=t[jobs.TITLE]
    assert [row["PCI"] for row in records]==[94,92]
    assert all(row["建议调级"] is None and "缺弯沉" in row["弯沉核对"] and "待核" in row["范围状态"] for row in records)
    assert "单位" in r["answer"] and "弯沉" in r["answer"] and r["delivery_status"]=="partial"
    assert "工作单与情景试算" not in t
    r,t=chat("只列出PCI原值。")
    assert jobs.TITLE not in t


def test_provisional_cannot_allocate_estimates_or_measured_extents():
    a=[{"行号":"摘1","起点m":8100,"终点m":8300,"年份":2022,"路线":"G675","方向":"上行","长度m":200}]
    items=dict(_calculate("计算铺筑费用，按每米350元试算，比较附单方案。",[],a,SHEET,provisional=True))
    assert set(items)<={"工作单与情景试算","指标与原表核查"}
    assert all(r["原表已配对"] is False for r in items["工作单与情景试算"]["rows"])
    assert "资源可行" not in str(items)

def test_prediction_explicitly_separated_from_observation(tmp_path):
    app=Assistant(tmp_path/"state")
    raw=CSV.replace("横缝原列","横缝原列,knowledge_kind").replace("4.1\n","4.1,measured\n").replace("6.2\n","6.2,model_prediction\n")
    pid=app.import_project("mixed.csv",raw.encode(),"实测与推演混合","m")["project_id"]
    sid=app.create_session(pid)
    reply=app.chat("按年度汇总PCI算术均值。",session_id=sid)
    assert "模型预测" in reply["answer"] and "92.0" not in reply["answer"]
    table=next(a for a in reply["artifacts"] if a["title"]=="指标与原表核查")
    assert {int(r["年份"]) for r in app.artifact(table["artifact_id"],sid)["rows"]}=={2019}
    assert reply["delivery_status"]=="partial"
