"""Check the local answer independently of a model's choice or availability."""
from pavement_knowledge.agent_v5.orchestration_v5_5.evidence_review import review_records


def obs(i, **extra):
    return {"行号":f"行{i}", "年份":2020+i, "路线":"S300", "方向":"上行", "车道":"A",
            "路面":"沥青", "地区":"北区", "起点m":0, "终点m":100, "长度m":100,
            "RQI":90+i, "RDI":91-i, "PCI":90, **extra}


def test_continuity_preserves_intermediate_absence_and_distinct_metrics():
    report=review_records("按年核对纵向对比范围和指标中断年份，列RQI和RDI变化量。",[obs(2),obs(1),obs(3)])
    assert report["complete"] and len(report["rows"])==3
    assert "无中断" in report["summary"]
    last=report["rows"][-1]
    assert last["RQI变化分"]==1 and last["RDI变化分"]==-1
    assert last["RQI带符号变化"]=="+1" and last["RDI带符号变化"]=="-1"
    for invalid in (obs(2,RDI=None),obs(2,方向="下行"),obs(2,车道="B"),obs(2,年份=2021)):
        report=review_records("纵向对比RQI与RDI，列指标中断年份。",[obs(1),invalid,obs(3)])
        assert not report["complete"] and "无中断" not in report["summary"]
        assert all("RDI变化分" not in r for r in report["rows"])


def test_relabelled_regions_are_never_merged_or_recalibrated():
    report=review_records("纵向对比PCI，折算到同一口径。",[obs(1),obs(2,地区="另一处")],
                          followups=["以2022年检测数据为基准。"])
    assert "2022年" in report["summary"] and "地区" in report["summary"]
    assert "不" in report["summary"] and not report["complete"]
    assert all("PCI变化分" not in r for r in report["rows"])


def test_missing_and_changed_pavement_are_distinct():
    for label in ("水泥",""):
        report=review_records("检查路面类型归属是否一致。",[obs(1),obs(2,路面=label)])
        assert "一致" not in report["rows"][-1]["路面核对"]
    assert not review_records("仅统计RQI。",[obs(1)])["applicable"]


def test_measurement_exclusivity_is_not_determined_by_nonempty_scores():
    report=review_records("以PQI为计量唯一依据，另加RQI，核排他约定能否并行计量。",[obs(1,PQI=95)],
                          followups=["改为排他约定涵盖PQI和RQI两项。"])
    assert "重复条件" in report["summary"] and "不得" in report["summary"]
    assert report["rows"][0]["RQI"]==91 and report["rows"][0]["PQI"]==95
    assert "授权" in report["rows"][0]["计量边界"]
    assert "冲突" in review_records("以PQI为计量唯一依据，新增RQI计量条件。",[obs(1)])["summary"]


def test_direction_gaps_are_scoped_to_each_year_and_interval():
    r=review_records("按双向覆盖复核口径。",[obs(1),obs(1,方向="下行"),obs(2)])
    assert r["rows"][-1]["未见方向"]=="下行" and not r["complete"]
    assert r["rows"][0]["未见方向"]=="无" and "不能" in r["summary"]
    assert not review_records("双向覆盖",[obs(1,方向="全幅")])["complete"]


def test_missing_condition_is_never_inferred_from_scores():
    report=review_records("按完成状态标记已完成和新增。",[obs(1),obs(2,完成状态="已完成")])
    assert report["rows"][0]["状态标记"]=="待核" and report["rows"][1]["状态标记"]=="已完成"
    assert "验收" in report["summary"] and not report["complete"]


def test_contradiction_removes_only_the_failed_tool_before_publication(tmp_path,monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_5 import runtime
    from test_v55_routing import fixture
    a,sid=fixture(tmp_path)
    monkeypatch.setattr(runtime,"audit_constraints",lambda req, title, val:
                        "合计超限" if title=="工作单与情景试算" else "")
    r=a.chat("请按随件比较候选方案，效果优先，同时列出PCI。",session_id=sid)
    assert "合计超限" in r["answer"] and "目标优选" not in r["answer"]
    assert {x["title"] for x in r["artifacts"]}=={"指标与原表核查"}
    assert "工作单与情景试算" not in str(a.client.contexts[-1]["本地计算摘要（指标仅统计有效值）"])
    assert r["delivery_status"]=="partial"


def test_completion_field_survives_import_with_no_model_or_project_inference(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    agent=Assistant(tmp_path/"temp")
    raw="""行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,完成状态,PCI
A,2030,G901,上行,B,100,200,100,沥青,已完成,91
B,2030,G901,上行,B,200,300,100,沥青,,91
"""
    pid=agent.import_project("test.csv",raw.encode(),"检查","m")["project_id"]
    r=agent.chat("按完成状态标记新增和已完成。",session_id=agent.create_session(pid))
    report=next(a for a in r["artifacts"] if a["title"]=="逐项证据对照")
    assert [x["状态标记"] for x in report["preview"]]==["已完成","待核"]


def test_bounded_review_is_after_facts_and_omits_private_labels(tmp_path,monkeypatch):
    import json
    from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    ep=q.Endpoint("unit.invalid",443,"192.168.0.2","mock-secret")
    agent=Assistant(tmp_path/"temp",client=q.PrivateQwen(tmp_path/"ledger.db",ep))
    raw="""行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,PQI,RQI
编号机密,2030,G901,上行,B,100,200,100,沥青,97.0545,91.5123
"""
    pid=agent.import_project("test.csv",raw.encode(),"检查","m")["project_id"]
    def exchange(ep,body):
        request=json.loads(body)
        payload=request["messages"][1]["content"]
        assert all(token not in payload for token in ("G901","编号机密","97.0545","91.5123"))
        plan=json.loads(payload)["判读任务"]
        assert "计量边界" in plan["核验选项"]
        source=plan["核验选项"]["计量边界"]
        reply={"question":"","outcome":"answer","explanation":"check",
               "checks":[{"focus":"计量边界","source":source}]}
        return 200,json.dumps({"model":q.MODEL,"choices":[{"finish_reason":"stop","message":{
            "content":json.dumps(reply)}}]}).encode()
    monkeypatch.setattr(q,"_exchange",exchange)
    sid=agent.create_session(pid)
    r=agent.chat("请核对以PQI为计量唯一依据，新增RQI后并行计量是否存在冲突。",session_id=sid)
    assert r["answer"].index("唯一计量依据")<r["answer"].index("条件分析")
    assert "E1" in r["answer"] and r["model_used"]
