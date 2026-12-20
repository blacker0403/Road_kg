"""End-to-end checks on column projection, missing states, and local evidence binding."""
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


def _case(tmp_path):
    a=Assistant(tmp_path/"data")
    data="""行号,年份,路线,管理段,方向,车道,起点m,终点m,长度m,路面,PCI,RQI,RDI,病害类型,病害编号,病害位置m,发生单元数,调查单元数,发生率阈值%
原甲,2020,S915,路段丙,上行,A,2920,3070,150,沥青,0,91,-,裂缝,XX,3000,3,20,10
原乙,2021,S915,路段丙,上行,A,2920,3070,150,沥青,88,92,,裂缝,XY,3000,1,20,10
"""
    pid=a.import_project("sample.csv",data.encode(),"委托","m")["project_id"]
    return a,a.create_session(pid)


def _read(a,sid,q,title):
    r=a.chat(q,session_id=sid)
    item=next(t for t in r["artifacts"] if t["title"]==title)
    return a.artifact(item["artifact_id"],sid)["rows"]


def test_preserve_all_local_survey_data_and_year_on_year_difference(tmp_path):
    a,sid=_case(tmp_path)
    rows=_read(a,sid,"请按年度核对裂缝发生率、阈值及复发情况。","病害事件与调查率核对")
    assert [r["发生率%"] for r in rows]==[15,5]
    assert rows[1]["变化百分点"]==-10 and rows[0]["病害编号"]=="XX"
    assert rows[1]["上次同址年份"]==2020 and "复发待核" in rows[1]["核对状态"]


def test_requested_three_columns_only_and_preserve_zero_vs_dash_vs_blank(tmp_path):
    a,sid=_case(tmp_path)
    rows=_read(a,sid,"逐行抄录RQI、RDI与PCI，仅含行号、指标名称与指标值，不做排序或计算。","指标与原表核查")
    assert len(rows)==6 and all(set(r)=={"行号","指标名称","指标值"} for r in rows)
    assert [r["行号"] for r in rows]==["原甲"]*3+["原乙"]*3
    assert [r["指标名称"] for r in rows]==["RQI","RDI","PCI"]*2
    assert [r["指标值"] for r in rows]==[91,"短横线",0,92,"空白",88]
