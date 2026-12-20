"""The footprint of an incident is distinct from the extent of an imported reference table."""
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


def store(tmp_path):
    a=Assistant(tmp_path/"incident")
    data="""行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,PCI,RQI
甲,2022,S951,上行,A,2920,3070,150,沥青,88,90
乙,2022,S951,上行,A,3070,3200,130,沥青,81,91
丙,2022,S951,上行,A,3500,3600,100,沥青,78,99
丁,2022,S951,上行,A,3580,3600,20,沥青,84,98
"""
    pid=a.import_project("synthetic.csv",data.encode(),"范围","m")["project_id"]
    return a,a.create_session(pid)


def report(a,r,sid):
    return [v for t in r["artifacts"] if t["title"]=="事件范围与原表交集"
            for v in a.artifact(t["artifact_id"],sid)["rows"]]


def test_unrelated_extract_cannot_be_presented_as_safety_evidence(tmp_path):
    a,sid=store(tmp_path)
    q="K7到K9这段发生事故，需评估临时开放通行条件。附件是S951上行的年度检测记录，请核对PCI。"
    a.chat(q,session_id=sid)
    r=a.chat("双向都纳入临时通行评估。",session_id=sid)
    m=report(a,r,sid)
    assert len(m)==1 and m[0]["目标长度m"]==2000 and m[0]["原表覆盖m"]==0
    assert "无相交" in r["answer"] and "双向" in r["answer"] and "现场" in r["answer"]
    assert [z["title"] for z in r["artifacts"] if z["title"]!="与上轮差异"]==["事件范围与原表交集"]
    assert r["delivery_status"]!="delivered"


def test_local_measurements_keep_the_original_span_and_do_not_double_count_overlap(tmp_path):
    a,sid=store(tmp_path)
    q="中断区间为K3+000至K3+600，事故后能否恢复通行？附件是S951上行资料。列出已测PCI。"
    r=a.chat(q,session_id=sid)
    m=report(a,r,sid)
    assert len(m)==1 and m[0]["原表覆盖m"]==300 and m[0]["缺口m"]==300
    assert "300" in r["answer"] and "应急" in r["answer"]
    assert any(v.get("起点m")==2920 for z in r["artifacts"] for v in z["preview"])
    r=a.chat("中断区间改为K3+200至K3+500，按更正后的区间评估。",session_id=sid)
    assert report(a,r,sid)[0]["原表覆盖m"]==0


def test_ordinary_mileage_checks_and_hypothetical_risk_do_not_create_events(tmp_path):
    a,sid=store(tmp_path)
    x=a.chat("附件为S951上行K2+920至K3+600。统计PCI并列出可能的事故风险因素。",session_id=sid)
    assert not report(a,x,sid)


def test_event_location_and_direction_constrain_all_reference_material(tmp_path):
    a,sid=store(tmp_path)
    r=a.chat("事故发生在 S951 下行 K3+010 至 K3+300，附件是S951上行年度表，核实是否可以通行。",session_id=sid)
    assert report(a,r,sid)[0]["原表覆盖m"]==0
    assert "下行" in r["answer"]
    r=a.chat("事故区间更正为S951上行3.1至3.2公里，重新核查。",session_id=sid)
    assert report(a,r,sid)[0]["原表覆盖m"]==100
    r=a.chat("事故位置改为S952上行K3+010至K3+300。",session_id=sid)
    assert report(a,r,sid)[0]["原表覆盖m"]==0


def test_partial_or_multiple_locations_are_not_a_license_to_use_the_whole_table(tmp_path):
    for i,q in enumerate(["事故发生在K3+100，能否恢复通行？",
              "事故位置为K3+030至K3+150以及K3+270至K3+600，核查开放通行条件。",
              "中断区间为K3+010至K3+200、K3+510至K3+600，帮忙核查通行。"]):
        a,sid=store(tmp_path/str(i))
        r=a.chat(q,session_id=sid)
        assert report(a,r,sid)==[{"核查事项":"事件边界","状态":"待核"}]
        assert "待核" in r["answer"] and len(r["artifacts"])==1


def test_event_on_both_carriageways_cannot_hide_a_missing_direction(tmp_path):
    a,sid=store(tmp_path)
    a.chat("S951上行K3+000至K3+600发生交通事故，请核验通行。",session_id=sid)
    r=a.chat("改成双向都纳入评估。",session_id=sid)
    assert report(a,r,sid)[0]["原表覆盖m"]==300
    assert "下行" in r["answer"] and "未见" in r["answer"]


def test_direction_correction_cannot_silently_reuse_the_old_evidence(tmp_path):
    a,sid=store(tmp_path)
    a.chat("S951上行K3+000至K3+600发生交通事故，核查通行。",session_id=sid)
    r=a.chat("更正，事故方向改为下行。",session_id=sid)
    assert report(a,r,sid)[0]["原表覆盖m"]==0 and "下行" in r["answer"]
    r=a.chat("撤销上一轮修改",session_id=sid)
    assert report(a,r,sid)[0]["原表覆盖m"]==300
