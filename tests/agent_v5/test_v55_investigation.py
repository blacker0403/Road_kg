"""Synthetic paired diagnosis, timed paths, plan screening and conflict tracing."""
from copy import deepcopy

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
from pavement_knowledge.agent_v5.orchestration_v5_5.investigation import TITLE, analyze_investigation
from pavement_knowledge.agent_v5.orchestration_v5_5.program_comparison import TITLE as FUND
from pavement_knowledge.agent_v5.orchestration_v5_5.decision_review import review_decision


def sources():
    return [dict(行号=f"摘{i}",年份=y,路线="G305",方向="上行",管理段="试验段",车道="A",起点m=3200,终点m=3400,
                 长度m=200,构造物="路基",路面="沥青",PCI=x,PQI=p,RQI=91) for i,(y,x,p) in
            enumerate([(2019,94,88),(2020,91,None),(2021,90,86)],1)]


QUESTION="分方向排查路况偏差归因，判别数据质量和真实路况。复核工时上限为36小时，调取原始影像另需4个工作日。比较两种排查路径。"


def test_both_directions_use_one_ceiling_not_twice_and_do_not_invent_results():
    rows=sources()
    raw=deepcopy(rows)
    x=analyze_investigation(QUESTION,rows,followups=["下行也要一起核查，两个方向同步启动。"])
    assert raw==rows and not x["complete"]
    assert "同步" in x["summary"] and "未见下行" in x["summary"]
    assert len(x["rows"])==6
    assert all(z["上行PQI减下行"] is None for z in x["rows"])
    assert {v["调档等待工作日"] for v in x["rows"]}=={0,4}
    assert {v["全案工时上限"] for v in x["rows"]}=={36}
    assert "36" in x["summary"] and "4个工作日" in x["summary"]
    assert "缺测" in x["rows"][2]["上行PQI状态"]
    assert {v["首轮范围"] for v in x["rows"]}=={"双向同步"}


def test_scope_and_pairing_checks_when_both_directions_present():
    base=sources()[0]
    other=dict(base,行号="另1",方向="下行",PQI=83.7)
    x=analyze_investigation(QUESTION,[base,other])
    assert {z["上行PQI减下行"] for z in x["rows"]}=={4.3}
    assert len(x["rows"])==2
    for bad in (dict(other,车道="B"),dict(other,年份=2007),dict(other,评分版本="第二版"),dict(other,终点m=3500),
                dict(other,管理段="其他"),dict(other,路线="S300"),dict(other,年份=None)):
        x=analyze_investigation(QUESTION,[base,bad])
        assert all(z["上行PQI减下行"] is None for z in x["rows"])
    x=analyze_investigation(QUESTION,[base,other,base])
    assert all(z["上行PQI减下行"] is None for z in x["rows"])


def test_revise_explicit_timing_and_reset_without_fabricating_a_duration():
    records=sources()
    revision="工时上限改为27小时，调档等待改为6个工作日。"
    x=analyze_investigation(QUESTION,records,followups=[revision])
    assert x["rows"][1]["调档等待工作日"]==6 and x["rows"][0]["全案工时上限"]==27
    x=analyze_investigation(QUESTION,records,followups=[revision,"撤销上次补充"])
    assert x["rows"][1]["调档等待工作日"]==4
    y=analyze_investigation("核对上下行数据质量和偏差归因，比较两条排查路径。",records)
    assert y["rows"] and all(z["全案工时上限"] is None for z in y["rows"])
    assert y["rows"][1]["调档等待工作日"] is None
    assert not analyze_investigation("算分方向PQI偏差并调出逐段原始分。",records)["applicable"]


def test_latest_evidence_not_annual_rank_order():
    rows=sources()
    q="结合PQI与PCI变化趋势判断下一年度是否列入预防性养护计划，交复核清单。"
    x=review_decision(q,rows)
    assert "次年初筛" in x["summary"]
    assert [v.get("下一年度") for v in x["rows"]]==[None,None,2022]
    assert "优先复核" in x["rows"][-1]["次年初筛"]
    assert "PCI" in x["rows"][-1]["初筛依据"]
    assert "PQI" not in x["rows"][-1]["初筛依据"]
    x=review_decision(q,rows+[rows[-1]])
    assert not any(z.get("下一年度") for z in x["rows"])
    x=review_decision(q,[rows[0],rows[-1]])
    assert "待补" in x["rows"][-1]["次年初筛"]
    assert "优先复核" not in x["rows"][-1]["次年初筛"]


def test_pending_constraints_are_explicit_and_name_real_record():
    q="评估延迟处置约束，包括桥涵承载、沿线构造物、交通量和资金安排，是否应提前处置？"
    x=dict(_calculate(q,[],sources(),""))
    cards=x[TITLE]["rows"]
    assert len(cards)==3 and cards[-1]["行号"]=="摘3"
    assert cards[0]["原表构造物"]=="路基"
    assert "沿线" in cards[-1]["构造物核验"] and "交通" in cards[-1]["交通核验"]
    assert not any(z["可开工"] is True for z in cards)
    assert all("资金" in z["资金核验"] for z in cards)


def test_account_changes_list_each_exposed_segment_and_do_not_imply_double_booking():
    rows=[dict(row,年份=2021,起点m=200*i,终点m=200*i+200) for i,row in enumerate(sources(),1)]
    sheet="""各方案互斥，经费上限为90万元。
代号 | 候选工作 | 行号 | 资源·经费(万元) | 效果·调查长度(米) | 负担·占用(人日)
甲 | 原专项路面修补 | 摘1 | 28 | 70 | 5
乙 | 日常保养 | 摘1 | 15 | 65 | 4
丙 | 预防养护 | 摘2 | 25 | 65 | 2"""
    q="按附单比较方案，摘1专项用途调整为日常保养，列明其他路段的挪用或重复计列冲突清单。"
    x=dict(_calculate(q,[],rows,sheet))
    cards=[z for z in x[FUND]["rows"] if z["核查项"]=="专项冲突核查"]
    assert len(cards)==3
    assert cards[0]["对应候选"]=="甲、乙" and cards[0]["长度m"]==200
    assert cards[-1]["对应候选"] is None and cards[-1]["重复计列金额"] is None
    assert all("待核" in z["核验"] for z in cards)
    assert "互斥" in x[FUND]["summary"] and "实付" in x[FUND]["summary"]
