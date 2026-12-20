"""End-to-end contract tests using a synthetic project, never an evaluation prompt."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import commission_actions as ca, review_actions as ra, tradeoffs
from pavement_knowledge.agent_v5.orchestration_v5_5.private_qwen import Decision
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant

_SOURCE = """行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,构造物,PCI,RQI,PQI
摘1,2020,G412,上行,C,2000,2100,100,沥青,路基,90,88,89
摘2,2020,G412,上行,C,2100,2200,100,沥青,路基,70,88,83
摘3,2020,G412,上行,C,2200,2300,100,沥青,路基,76,79,76
"""
_SHEET = """各方案互斥，经费上限65万元。
代号 | 候选工作 | 行号 | 资源·经费(万元) | 效果·调查长度(米) | 负担·占用(人日)
A | 现场核查 | 摘1 | 16 | 45 | 5
B | 外委复测 | 摘2 | 55 | 90 | 8
C | 加密复测 | 摘3 | 73 | 100 | 9"""


class AgentChoice:
    def __init__(self,job="",work=()):
        self.job=job
        self.work=work
        self.contexts=[]

    def decide(self,context,*_):
        self.contexts.append(context)
        return Decision(outcome="answer",explanation="请复核原表。",question="",assignment=self.job,work=self.work,
                        axis="资源" if "比较维度" in context else "")


def project(tmp_path,model,sheet=False):
    a=Assistant(tmp_path/"state",client=model)
    pid=a.import_project("direct.csv",_SOURCE.encode(),"协同核查","m")["project_id"]
    if sheet:
        a.add_material(pid,"模拟工作单.md",_SHEET.encode())
    return a,a.create_session(pid)


def artifacts(a,sid,r):
    return {p["title"]:a.artifact(p["artifact_id"],sid)["rows"] for p in r["artifacts"]}


@pytest.mark.parametrize("valid",[True,False])
def test_independent_worksheet_reference_survives_simultaneous_job(tmp_path,monkeypatch,valid):
    a,sid=project(tmp_path,AgentChoice(ca.GRADE),True)
    if not valid:
        monkeypatch.setattr(ca,"fulfil",lambda *args:{"rows":[]})
    result=a.chat("请比较工作单各方案的经费和覆盖，另逐段复核PCI等级、弯沉与调级依据。",session_id=sid)
    tables=artifacts(a,sid,result)
    assert tradeoffs.TITLE in tables and (ca.TITLE in tables)==valid
    ref=next(e["id"] for e in result["evidence"] if e["title"]==tradeoffs.SHEET)
    assert all(r["依据"]==ref for r in tables[tradeoffs.TITLE])
    assert tables[tradeoffs.TITLE][0]["资源距最优"]==0
    assert a.session(sid)["turns"][-1]["result"]==result


def test_nonmatching_grade_job_cannot_displace_time_basis(tmp_path):
    model=AgentChoice(ca.GRADE)
    a,sid=project(tmp_path,model)
    r=a.chat("编制2022年度养护计划，请核对检测资料是否过时，逐段判断引用时效。",session_id=sid)
    tables=artifacts(a,sid,r)
    assert ca.GRADE not in model.contexts[0].get("主项工具",())
    assert ca.TITLE not in tables
    assert {p["计划年减检测年"] for p in tables[ra.TITLE]}=={2}
    assert "资料实际可用日" in r["answer"]
    assert "过时" not in r["answer"]


def test_technical_reviewer_evidence_cannot_be_omitted_or_replace_a_narrowing(tmp_path):
    a,sid=project(tmp_path,AgentChoice())
    r=a.chat("隐蔽工程的自检表该怎样补齐独立复核签字？请比较复核人甲为本段巡检人员、复核人乙来自相邻管理段且另需3个工作日的采信条件。",session_id=sid)
    assert "独立签认" in {z["核查事项"] for z in artifacts(a,sid,r)[ra.TITLE]}
    assert "3个工作日" in r["answer"] and "回避" in r["answer"]
    r=a.chat("只列出逐行PCI原值。",session_id=sid)
    assert not {ra.TITLE,ca.TITLE}.intersection(artifacts(a,sid,r))


def test_deferred_check_with_malformed_receipt_isolated(tmp_path,monkeypatch):
    a,sid=project(tmp_path,AgentChoice(work=("独立签认",)))
    monkeypatch.setattr(ra,"execute",lambda *args:dict(rows=[{"行号":"摘1","核查事项":"独立签认"}],
                  complete=True,evidence={},warnings=[],summary="均可采信"))
    r=a.chat("请查独立复核签认，按三段分别列采信条件和PCI原值。",session_id=sid)
    assert ra.TITLE not in artifacts(a,sid,r) and r["delivery_status"]=="partial"
    assert "均可采信" not in r["answer"] and "指标与原表核查" in artifacts(a,sid,r)
    assert any("逐段" in w for w in r["warnings"])


def test_explicit_request_keeps_only_applicable_tools(tmp_path):
    model=AgentChoice()
    a,sid=project(tmp_path,model)
    a.chat("将相邻作业面合并成连续标段，分别列出合分开销。",session_id=sid)
    assert set(model.contexts[0]["主项工具"])=={ca.DEFAULT,ca.LOTS}
    a.chat("只统计各年PQI均值。",session_id=sid)
    assert not any(k in model.contexts[1] for k in ("主项工具","本地核查工具"))
