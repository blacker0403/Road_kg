"""End-to-end local checks for independent outputs that must survive a zero-hit population."""
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table

def test_claim_survives_reload_and_undo_preserves_measured_years(tmp_path):
    agent = Assistant(tmp_path/"state")
    data = ("年份,路线,方向,车道,起点m,终点m,长度m,PCI,RQI,路面\n"
            "2018,G55,下行,A,5300,5400,100,79,80,沥青\n"
            "2019,G55,下行,A,5300,5400,100,82,83,沥青\n")
    pid = agent.import_project("data.csv", data.encode(), "合成", "m")["project_id"]
    sid = agent.create_session(pid)
    def tables(turn):
        return {a["title"]:agent.artifact(a["artifact_id"], sid)["rows"] for a in turn["artifacts"]}
    agent.chat("比较2018至2019年同址PCI、RQI的变化。", session_id=sid)
    response = agent.chat("追加2020年同址同口径检测记录，PCI为84，RQI为81。",session_id=sid)
    title = "补充陈述与原表对照"
    records = tables(response)
    assert {r["指标"]:r["条件差额分"] for r in records[title]} == {"PCI":2, "RQI":-2}
    assert all(r.get("年份")!=2020 for r in records["指标与原表核查"])
    assert "未见2020" in str(response["warnings"])
    agent = Assistant(tmp_path/"state")
    assert tables(agent.session(sid)["turns"][-1]["result"]) == records
    after = tables(agent.chat("撤销上次补充",session_id=sid))
    assert title not in after
    assert {r["年份"] for r in after["指标与原表核查"] if r.get("年份")} == {2018,2019}
    assert any(r.get("表名")==title and r["变化"]=="范围移出" for r in after["与上轮差异"])


def measurements():
    return [dict(行号=f"摘{i}",年份=2024,路线="G41",方向="下行",起点m=100*i,终点m=100*i+100,
                 RQI=a,RDI=b) for i,(a,b) in enumerate([(89.2,86.1),(90.5,93),(91.2,None)],1)]


def test_compare_entire_extract_then_report_hits_even_if_no_records_pass():
    for bound,expected in ((88,[]),(91,["摘2"])):
        q = f"逐段比对RQI与RDI的差值，筛出RQI低于{bound}且RDI高于92的单元，将满足条件的桩号区段单独列出。"
        result = analyze_table(q,measurements())
        detail = [r for r in result["rows"] if r["类型"]=="逐行差值"]
        hits = [r for r in result["rows"] if r["类型"]=="逐行核查"]
        assert [r["RQI-RDI"] for r in detail] == [3.1,-2.5,None]
        assert detail[0]["差值算式"] == "89.2−86.1=3.1" and detail[2]["差值算式"] is None
        assert [r["行号"] for r in hits] == expected
        assert f"筛选命中{len(expected)}条" in result["summary"]


def test_no_all_row_difference_when_user_only_wants_hits():
    q = "筛出RQI低于91且RDI高于92的单元，仅列命中记录的RQI与RDI差值。"
    assert [r["行号"] for r in analyze_table(q,measurements())["rows"]] == ["摘2"]


def test_grade_and_metric_requirements_bind_to_their_own_basis():
    rows = [dict(r,原表RQI等级="优",原表RDI等级="差",长度m=100) for r in measurements()]
    r=analyze_table("按方向统计RQI优良率和RDI均值。",rows)["rows"][0]
    assert r["RQI优良数"]==3 and r["RDI均值"]==89.55 and "RDI优良数" not in r
    r=analyze_table("按方向统计RQI、RDI优良率。",rows)["rows"][0]
    assert r["RQI优良数"]==3 and r["RDI优良数"]==0


def test_signoff_occurrences_are_counted_once_and_not_spread_over_segments():
    from pavement_knowledge.agent_v5.orchestration_v5_5.review import review_sources
    prompt="交接单有三处签认栏空白，开放通行记录的签字人不在岗位编制表内，请列出需补签的清单。"
    review=review_sources(prompt,measurements())
    claims=[r for r in review["rows"] if r["核查事项"]=="签认异常登记"]
    assert len(claims)==4 and len({r["事项序号"] for r in claims})==4
    assert all("行号" not in r and "待核" in r["核对状态"] for r in claims)
    assert "授权" in claims[-1]["应核原件"] and "开放" in claims[-1]["异常类型"]
    assert all("补签人" not in r for r in claims)
    assert not review["complete"]


def test_unresolved_number_does_not_create_signed_lines():
    from pavement_knowledge.agent_v5.orchestration_v5_5.review import review_sources
    for prompt in ("请核是否有两处签认栏空白。","未发现两处签认栏空白。","三处签认栏均已签认。"):
        assert not any(r["核查事项"]=="签认异常登记" for r in review_sources(prompt,measurements())["rows"])


def test_traffic_comparison_retains_both_meanings_of_the_coefficient():
    from pavement_knowledge.agent_v5.orchestration_v5_5.operation_windows import analyze_operations
    q=("请从通行能力损失、工期成本、交通组织复杂度和安全条件比较。"
       "方案A保留一条车道，通行能力折减系数0.6，日均影响车辆600辆次，工期9天。"
       "方案B借用对向车道，通行能力折减系数0.3，日均影响车辆750辆次，工期6天，标志标线费用3万元。")
    result=analyze_operations(q,measurements())
    a,b=[r for r in result["rows"] if r["核查项"]=="工期累计影响"]
    assert a["按保留比例的损失天"]==3.6 and b["按保留比例的损失天"]==4.2
    assert a["按损失比例的损失天"]==5.4 and b["按损失比例的损失天"]==1.8
    assert "对向" in b["组织核验"] and "并道" in a["组织核验"]
    assert "按保留比例的损失天最小比较，先核方案A" in result["summary"]
    assert "按损失比例的损失天最小比较，先核方案B" in result["summary"]
    assert "总成本" in result["summary"] and "合格" not in b["组织核验"]
