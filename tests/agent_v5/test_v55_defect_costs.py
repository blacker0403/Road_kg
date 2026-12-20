"""A unit of road length cannot pay a per-defect quote."""
from pavement_knowledge.agent_v5.orchestration_v5_5.unit_scenarios import analyze_unit_scenarios as run
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant

BASE = dict(行号="段1",年份=2032,路线="G979",方向="上行",车道="A",起点m=0,终点m=600,长度m=600)
SECOND = dict(BASE,行号="段2",起点m=600,终点m=900,长度m=300)
Q = "请分方向估算坑槽和裂缝分项工程量、所需资金总额。"
PRICE = "按假设单价，坑槽修补按每处均摊720元计，裂缝灌缝按每延米12.5元计。"


def items(result):
    return {(r["方向"],r["分项"]):r for r in result["rows"] if r["核查项"]=="病害计价"}


def test_rates_retained_without_quantities_missing_is_not_zero():
    res=run(Q,[BASE,SECOND],followups=[PRICE])
    d=items(res)
    assert not res["complete"] and len(d)==2
    assert d["上行","坑槽"]["单价元"]==720 and d["上行","裂缝"]["单价元"]==12.5
    assert all(r["费用元"] is None and r["缺量条数"]==2 for r in d.values())
    assert "720" in res["summary"] and "12.5" in res["summary"] and "检测长度" in res["summary"]


def test_partial_quantity_keeps_known_amount_and_complete_independent_direction():
    rows=[dict(BASE,坑槽处数=1,裂缝长度m="—"),dict(SECOND,坑槽处数=0,裂缝长度m=8),
          dict(BASE,行号="段3",方向="下行",坑槽处数=2,裂缝长度m=0)]
    res=run(Q,rows,followups=[PRICE])
    d=items(res)
    assert d["上行","坑槽"]["费用元"]==720 and d["下行","坑槽"]["费用元"]==1440
    assert d["下行","裂缝"]["费用元"]==0 and d["上行","裂缝"]["费用元"] is None
    assert d["上行","裂缝"]["已核分项小计元"]==100
    assert d["下行","裂缝"]["所列分项合计元"]==1440
    assert d["上行","裂缝"]["所列分项合计元"] is None and not res["complete"]


def test_revise_named_unit_price_or_detect_incompatible_rate_and_undo():
    rows=[dict(BASE,坑槽处数=2,裂缝长度m=8)]
    def calc(*changes):
        return items(run(Q,rows,followups=[PRICE,*changes]))
    assert calc("坑槽单价改为500元/处。")["上行","坑槽"]["所列分项合计元"]==1100
    assert calc("坑槽单价改为500元/处。","撤销上次修改")["上行","坑槽"]["费用元"]==1440
    for change in ("坑槽单价改为500元/平方米。","坑槽单价改为待核。","坑槽每处500元或600元。"):
        d=calc(change)
        assert d["上行","坑槽"]["费用元"] is None and d["上行","裂缝"]["费用元"]==100


def test_overlap_or_non_integral_counts_cannot_enter_total():
    a=dict(BASE,坑槽处数="1.2",裂缝长度m=2)
    d=items(run(Q,[a],followups=[PRICE]))
    assert d["上行","坑槽"]["费用元"] is None and d["上行","裂缝"]["费用元"]==25
    res=run(Q,[a,dict(a,行号="重叠")],followups=[PRICE])
    assert not any(r.get("费用元") is not None for r in res["rows"]) and not res["complete"]


def test_explicit_per_defect_columns_survive_a_real_import_and_export(tmp_path):
    a=Assistant(tmp_path/"app")
    raw="行号,年份,路线,方向,车道,起点m,终点m,长度m,坑槽处数,裂缝长度m,PCI\n段1,2032,G979,上行,A,0,600,600,2,4,90\n"
    pid=a.import_project("case.csv",raw.encode(),"合成报价","m")["project_id"]
    sid=a.create_session(pid)
    x=a.chat(Q+PRICE,session_id=sid)
    rows=[r for t in x["artifacts"] for r in a.artifact(t["artifact_id"],sid)["rows"] if r.get("核查项")=="病害计价"]
    assert len(rows)==2 and {z["所列分项合计元"] for z in rows}=={1490}
