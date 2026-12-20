"""The order of inspections, disease evidence and asset-specific options are independent."""
from copy import deepcopy

from pavement_knowledge.agent_v5.orchestration_v5_5.alternatives_matrix import analyze_alternatives
from pavement_knowledge.agent_v5.orchestration_v5_5.decision_review import review_decision
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


def segments():
    return [dict(路线="G71",管理段="合成",方向="上行",车道="B",行号=f"摘{i+1}",路面="沥青",
                 构造物=facility,年份=2014,起点m=i*90,终点m=i*90+90,长度m=90,
                 PCI=76+i,RQI=96-i,PQI=85+i,RDI=92-i,PBI=None)
            for i,facility in enumerate(("路基","桥梁","隧道"))]


def test_ground_and_deck_hypotheses_are_not_diagnoses():
    rows=segments()
    rows[0]["病害类型"]="横裂"
    before=deepcopy(rows)
    a=review_decision("按构造物分别做多种病害的成因归类与处治方案匹配，比较荷载和环境。",rows)
    x,y,z=a["rows"]
    assert rows==before
    assert "排水" in x["环境核查"] and "桥面" in y["环境核查"] and "渗漏" in z["环境核查"]
    assert x["病害原列"]=="横裂" and y["病害原列"] is None
    assert "接缝" in y["荷载核查"] and "路基" in x["荷载核查"]
    assert y["处治条件"]!=x["处治条件"] and "不能" in a["summary"]


def test_disease_and_segment_order_do_not_share_a_rank():
    rows=[dict(r,构造物="路基",路面="水泥",RQI=85+i) for i,r in enumerate(segments())]
    q="按病害安排处治先后与路段优先级排序。"
    a=review_decision(q,rows)
    assert [r["初筛批次"] for r in a["rows"]]==[1,2,3]
    assert all(r["病害位次"] is None and "断板" in r["分层核查"] for r in a["rows"])
    assert "严重度" in a["summary"] and "病害" in a["summary"]
    assert "病害位次" not in review_decision("按路段优先级排序。",rows)["rows"][0]


def test_treatment_quality_follows_dates_and_supplied_targets_only():
    rows=[dict(segments()[0],年份=year,PQI=x) for year,x in [(2010,94),(2011,87)]]
    rows[1]["设计PQI"]=90
    out=review_decision("检查中修后PQI未达标，核材料批次、施工工艺及开放交通的原因。",rows)
    a,b=out["rows"]
    assert a["PQI实测减目标分"] is None and b["PQI实测减目标分"]==-3
    assert all(k in b for k in ("材料核查","工艺核查","开放时点核查"))
    assert "时点" in out["summary"] and "未达" in out["summary"]
    assert b["主因判定"]=="待核"


def test_flat_pci_checks_scope_before_planning_followup():
    data=[dict(segments()[0],年份=y,PCI=100,RQI=v) for y,v in ((2016,96),(2017,94),(2018,97))]
    data+= [dict(data[0],车道="C",PCI=60)]
    out=review_decision("结合PCI的检测可靠性判断下一周期养护时机。",data)
    a,b,c,d=out["rows"]
    assert c["同口径连续满分期数"]==3 and d["同口径连续满分期数"]==0
    assert "复测" in c["时机意见"] and "原始" in c["判别依据"] and "3期" in out["summary"]
    data[1]["检测方法"]="其他"
    assert review_decision("核查PCI检测可靠性",data)["rows"][2]["同口径连续满分期数"]==1


def test_recycling_one_candidate_follows_record_references_without_rewriting_base():
    rows=segments()[:2]
    before=deepcopy(rows)
    q="逐段筛选就地再生适用范围，同时核结构承载与缺测指标。"
    f="补充台账，摘1为半刚性基层，摘2为柔性基层。"
    r=analyze_alternatives(q,rows,followups=[f])
    assert len(r["rows"])==2 and rows==before
    a,b=r["rows"]
    assert a["基层陈述"]=="半刚性基层" and b["基层陈述"]=="柔性基层"
    assert a["基层原列"] is None and "待核" in b["基层核对状态"]
    assert "反射" in a["基层专项核查"] and "变形" in b["基层专项核查"]
    assert "缺测" in a["分项条件"] and "承载" in a["条件判断"]
    prior=analyze_alternatives(q,rows)
    assert analyze_alternatives(q,rows,followups=[f,"撤销上次补充"])==prior
    assert all(x["基层陈述"] is None for x in prior["rows"])


def test_ambiguous_or_conflicting_base_cannot_change_original():
    rows=segments()[:2]
    rows[0]["基层类型"]="柔性基层"
    q="按结构条件筛选就地冷再生路段。"
    out=analyze_alternatives(q,rows,followups=["摘1为半刚性基层"])
    assert out["rows"][0]["基层原列"]=="柔性基层" and "冲突" in out["rows"][0]["基层核对状态"]
    assert out["rows"][1]["基层陈述"] is None
    rows[1]["行号"]="摘1"
    out=analyze_alternatives(q,rows,followups=["摘1为半刚性基层"])
    assert all(x["基层陈述"] is None for x in out["rows"]) and "唯一" in out["summary"]


def test_supplement_changes_recycling_decision_detail_and_is_reversible(tmp_path):
    app=Assistant(tmp_path/"state")
    raw=("行号,年份,路线,方向,起点m,终点m,长度m,技术等级,路面,构造物,PCI,RDI,PBI\n"
         "摘1,2020,S87,全幅,0,120,120,一级公路,沥青,路基,90,-,-\n")
    pid=app.import_project("test.csv",raw.encode(),"合成","m")["project_id"]
    sid=app.create_session(pid)
    get=lambda q:{x["title"]:app.artifact(x["artifact_id"],sid)["rows"]
                  for x in app.chat(q,session_id=sid)["artifacts"]}
    title="工法与分期条件对照"
    base=get("筛选就地再生方案。")[title]
    changed=get("摘1那段是柔性基层，重新筛选。")
    assert changed[title][0]["基层陈述"]=="柔性基层"
    assert "基层陈述" in str(changed["与上轮差异"])
    assert get("撤销上次补充")[title]==base
