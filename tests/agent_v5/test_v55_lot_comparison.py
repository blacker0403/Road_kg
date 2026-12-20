"""Lot scenarios keep uncertain structures separate from confirmed works."""
from copy import deepcopy
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import commission_actions as jobs
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.task_handoff import prepare

TASK = "比较分开施工和归并为一个标段的进退场与组织成本，按空间连续性给候选标段。"
MODE = "作为条件试算，假设下行可整幅封闭，由对向双车道双向通行，无需半幅施工。"
DATA = [dict(行号=str(i),路线="S91",地区="某地",方向="下行",车道="B",年份=2024,
             路面="水泥",起点m=100*i,终点m=100*i+100,长度m=100,PCI=82) for i in range(4)]


def test_independent_bounds_and_closure_scenario():
    items=deepcopy(DATA)
    original=deepcopy(items)
    plan=prepare([TASK,MODE],items)
    assert plan.required==jobs.LOTS
    receipt=jobs.fulfil(jobs.LOTS,items,requests=[TASK,MODE])
    assert not jobs.audit(receipt,items,jobs.LOTS)
    rows=receipt["rows"]
    assert len({r["候选作业段"] for r in rows})==4
    assert {r["协同范围米"] for r in rows}=={400}
    assert {r["可少进场次数"] for r in rows}=={3}
    assert all("待核" in r["结构边界"] and "对向" in r["交通假设"] and r["合并节约元"] is None for r in rows)
    assert all(w in receipt["summary"] for w in ("3次","每次","对向","应急"))
    assert original==items
    rows[2]["协同范围米"]+=1
    assert jobs.audit(receipt,items,jobs.LOTS)


@pytest.mark.parametrize("edit",[{"方向":"上行"},{"车道":"A"},{"年份":2023},{"管理段":"另一管理段"},
                                 {"路面":"沥青"},{"构造物":"桥梁"},{"技术等级":"一级公路"},{"项目ID":"乙"},
                                 {"起点m":201},{"起点m":199},{"长度m":0}])
def test_unknown_structures_never_bridge_confirmed_boundaries(edit):
    rows=deepcopy(DATA)
    rows[2].update(edit)
    result=jobs.fulfil(jobs.LOTS,rows,requests=[TASK,MODE])
    assert max(r["协同范围米"] or 0 for r in result["rows"])<=200
    if "方向" in edit:
        assert "对向" not in result["rows"][2]["交通假设"]


def test_overlapping_envelopes_and_duplicates_are_isolated():
    for extra in [dict(DATA[0],行号="dup"),dict(DATA[0],行号="over",起点m=50,终点m=270,长度m=220)]:
        r=jobs.fulfil(jobs.LOTS, DATA+[extra], requests=[TASK])
        assert r["rows"][0]["可少进场次数"]==0
        assert r["rows"][-1]["可少进场次数"]==0


def test_runtime_preserves_narrowed_traffic_assumption_and_revocation(tmp_path):
    a=Assistant(tmp_path/"state")
    csv="年份,路线,方向,车道,起点m,终点m,长度m,路面,PCI\n"+"".join(
        f"2024,S91,下行,B,{100*i},{100*i+100},100,水泥,82\n" for i in range(4))
    pid=a.import_project("test.csv",csv.encode(),"合成","m")["project_id"]
    sid=a.create_session(pid)
    a.chat(TASK,session_id=sid)
    turn=a.chat(MODE,session_id=sid)
    assert "对向双向" in turn["answer"] and "分段半幅作业" not in turn["answer"]
    assert "同一窗口" in turn["answer"] and "3次" in turn["answer"]
    assert "双向配对" not in turn["answer"]
    assert "对向双向" not in a.chat("撤销上次补充。",session_id=sid)["answer"].split("按行分开")[-1]


@pytest.mark.parametrize("cancel",["改为半幅施工。","不得全封闭，对向不承担双向通行。","撤销上次调整。"])
def test_late_mode_replaces_full_closure(cancel):
    report=jobs.fulfil(jobs.LOTS,DATA,requests=[TASK,MODE,cancel])
    assert all("对向双向" not in r["交通假设"] for r in report["rows"])
