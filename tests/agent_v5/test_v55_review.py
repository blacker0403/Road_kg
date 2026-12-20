"""The original row, user allegations and additional documentary proof are distinct."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.review import review_sources


def road(k=0, **extra):
    return {"行号":f"行{k}","原表行号":k+2,"年份":2023,"路线":"G012","方向":"上行","车道":"A",
            "起点m":2000+100*k,"终点m":2100+100*k,"PCI":76+k,"路面":"沥青",**extra}


def review(question,*followups,rows=None,instructions=""):
    return review_sources(question,rows if rows is not None else [road(),road(1)],followups=followups,instructions=instructions)


def test_signature_claim_is_not_attached_to_unidentified_segments():
    r=review("部分记录疑似由编制者代签，哪些签认栏需复核？")
    assert r["applicable"] and not r["complete"] and len(r["rows"])==2
    assert all("待补" in v["核对状态"] and "签认" in v["待补字段"] for v in r["rows"])
    assert all("代签" not in str(v) for v in r["rows"])
    assert "授权" in r["summary"]


def test_opinion_on_missing_evidence_cannot_assert_role_from_name():
    r=review("请核实签认分工和复核职责。",rows=[road(编制人="测试人员甲",签认人="测试人员甲",签认日期="2026-04-01",授权依据="待查")])
    assert "同名" in r["rows"][0]["核对状态"] and not r["complete"]
    assert "测试人员" not in json.dumps(r,ensure_ascii=False)
    assert "G012" not in json.dumps(r["evidence"],ensure_ascii=False)


def test_design_source_can_be_joined_only_by_unambiguous_record():
    msg="核实路面类型与设计资料是否一致。"
    doc="设计比对\n|行号|设计路面类型|\n|---|---|\n|行0|水泥|\n|行1|沥青|"
    r=review(msg,"以工程设计资料为基准。",instructions=doc)
    assert [row["核对状态"] for row in r["rows"]]==["差异待复核","字段相同"]
    assert r["rows"][0]["设计路面类型"]=="水泥" and "设计" in r["summary"]
    conflict=review(msg,instructions=doc+"\n|行0|沥青|")
    assert "多条" in conflict["rows"][0]["核对状态"]
    duplicate=review(msg,instructions=doc,rows=[road(),road(起点m=3000)])
    assert all("多条" in row["核对状态"] for row in duplicate["rows"])


def test_secondary_record_contradicting_route_is_not_joined():
    r=review("核实路面类型与设计资料的一致性。",instructions="行号|路线|设计路面类型\n行0|S99|水泥")
    assert "冲突" in r["rows"][0]["核对状态"] and r["rows"][0].get("设计路面类型") is None


def test_new_scope_kept_separate_and_hypothetical():
    r=review("资金留底记录和年度安排的类型及审批日期如何核对？",
             "请把K2+200至K2+300这段也加进核对范围，PQI是61.50，构造物是隧道。")
    assert len(r["rows"])==3 and r["rows"][-1]["起点m"]==2200
    extra=r["rows"][-1]
    assert extra["来源"]=="用户补充，未与检测表配对" and extra["PQI"]==61.5 and "原表行号" not in extra
    assert "审批" in r["summary"] and r["evidence"]["supplemental"]==1


def test_financing_comparison_compares_two_dates_and_types_without_authorizing():
    data=[road(留底日期="2025-05-14",审批日期="2025-05-01",留底养护类型="修复",安排养护类型="日常")]
    r=review("核查资金留底和年度安排是否匹配。",rows=data)
    assert r["rows"][0]["留底相对审批天数"]==13 and "差异" in r["rows"][0]["核对状态"]
    assert "晚于" in r["rows"][0]["时序"] and not r["complete"]


def test_single_spatial_record_cannot_prove_subsequent_settlement():
    r=review("把应急项目结算资料与年度计划的桩号、内容、工期比对，哪些属应急调整？",
             "按整个项目比较。",instructions="交接单\n附件说明含结算资料和计划明细，均需核查。")
    assert not r["complete"] and "实际工期" in r["rows"][0]["待补字段"]
    assert "实绩" in r["summary"] and "项目" in r["summary"]


@pytest.mark.parametrize("message",["复算PCI的平均值。","按方向分组统计有效条数。","比较当年和去年PCI降幅。"])
def test_no_irrelevant_administrative_checklist(message):
    assert not review(message)["applicable"]


def test_revision_compares_original_pci_and_never_invents_missing_baseline():
    original = road(调查日期="2025-01-01", 原版编号="A", 修订编号="B", 修订PCI="76.0",
                    修订原因="复算", 签认依据="附件")
    result = review("核查更正记录", rows=[original, road(1, 修订PCI=80), road(2, PCI=None, 修订PCI=88)])
    same, changed, missing = result["rows"]
    assert same["核对状态"] == "字段相同"
    assert changed["差异项"] == "PCI与修订PCI"
    assert "PCI" in missing["待补字段"] and "差异项" not in missing


def test_lane_identifier_preserves_leading_zeros():
    result = review("核查设计资料", rows=[road(车道="01")],
                    instructions="行号|车道|设计路面类型\n行0|1|沥青")
    assert "冲突" in result["rows"][0]["核对状态"]


def test_scope_choice_controls_depth_not_proof_or_full_coverage_claim():
    q="养护定额匹配，方案乙为全量比对；方案甲按PCI低于77抽查。"
    rows=[road(定额编号="D1",定额版本="V",定额适用路面="水泥"),road(1),road(2,PCI=None)]
    full=review(q,"选方案乙，全部3条都做完整比对。",rows=rows)
    assert full["evidence"]["review_scope"]=="all" and full["evidence"]["scope_selected"]
    assert all(x["核查范围"]=="完整比对" for x in full["rows"])
    assert full["evidence"]["difference_items"]==1 and full["evidence"]["missing_items"]==2
    assert full["rows"][1]["比较结论"]=="对照字段未见，不能判定差异"
    sample=review(q,"选方案甲",rows=rows)
    assert sample["evidence"]["review_scope"]=="sample"
    assert [r["核查范围"] for r in sample["rows"]]==["抽中深核","仅核字段完整性","抽样条件待核"]
    assert sample["evidence"]["sample_items"]==1
    assert not review(q,rows=rows)["evidence"]["scope_selected"]


def test_sampling_does_not_report_differences_for_non_sampled_rows():
    r=review("养护定额匹配","按PCI低于75抽查。",rows=[road(定额适用路面="水泥")])
    assert "差异项" not in r["rows"][0] and r["evidence"]["difference_items"]==0
    assert r["rows"][0]["核查范围"]=="仅核字段完整性"


def test_local_allocation_is_not_a_normative_rule_or_reported_work():
    r=review("请做分项归属，防止重复列支。","项目规定RDI纳入路基科目单独列支。",rows=[road(RDI=84),road(1)])
    assert r["evidence"]["allocation_rules"]=={"RDI":"路基"}
    assert not r["complete"]
    for x in r["rows"]:
        assert "RDI" in x["项目归口"] and "用户" in x["用户口径来源"]
        assert "科目依据" in x["待补字段"] and "唯一" in x["列支控制"]
        assert "科目依据" not in x
    assert r["rows"][0]["RDI"]==84 and "RDI" not in r["rows"][1]
    assert "未见" in r["rows"][1]["项目归口"]
    conflict=review("请做分项归属","项目规定RDI归路基科目单独列支。","RDI归路面科目单独列支。")
    assert not conflict["evidence"]["allocation_rules"] and "冲突" in conflict["summary"]


def test_missing_authority_and_first_hand_work_are_separate_from_allegations():
    r=review("调查记录疑似代签。",rows=[road(),road(1,编制人="甲",签认人="甲")])
    assert "签认页" in r["rows"][0]["应核原件"] and "补证" in r["rows"][0]["核查工作"]
    assert "重新确认" in r["rows"][1]["核查工作"]
    assert all("差异项" not in x for x in r["rows"])


def test_unpaired_user_grade_is_preserved_but_not_a_finance_discrepancy():
    r=review("核查资金留底","新增K2+200至K2+300，原表PQI等级标的是良，PQI为82。")
    assert r["rows"][-1]["原表PQI等级"]=="良"
    assert not r["evidence"]["difference_items"]


def test_reselect_sampling_does_not_treat_cancelled_full_review_as_active():
    q="定额匹配。方案甲全量比对，方案乙PCI不超过76抽查。"
    r=review(q,"选方案甲","不再全量，改选方案乙。")
    assert r["evidence"]["review_scope"]=="sample"
    assert r["evidence"]["sample_items"]==1


def test_accounting_question_or_negation_is_not_an_instruction():
    for statement in ("是否把PBI纳入路面科目？","不能把PBI归入路基科目。","PBI归路基科目还是路面科目"):
        r=review("请核对分项归属",statement)
        assert not r["evidence"]["allocation_rules"]


def test_design_basis_is_a_user_condition_not_a_document_or_observation():
    r=review("核对设计资料与检测结果","以工程设计资料为基准。")
    assert all("设计" in x["比对基准"] and "用户" in x["用户口径来源"] for x in r["rows"])
    assert all("设计路面类型" in x["待补字段"] for x in r["rows"])
    assert not r["evidence"]["difference_items"]


def test_unmatched_revision_table_must_not_supply_original_type():
    r=review("核对设计资料与检测结果",rows=[road(路面=None)],instructions="行号|路面|设计路面类型\n行0|沥青|水泥")
    assert "路面" in r["rows"][0]["待补字段"]
    assert not r["evidence"]["difference_items"]


def test_financial_import_preserves_project_code_and_checks_before_join(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    agent=Assistant(tmp_path/"engine")
    data=("行号,年份,管理段,路线,方向,车道,起点m,终点m,长度m,路面,PCI,项目编号,安排养护类型,审批日期\n"
          "摘1,2031,模拟段,S23,上行,A,1100,1200,100,沥青,83,007,修复,2031-01-01\n")
    pid=agent.import_project("sample.csv",data.encode(),"合成资金核对","m")["project_id"]
    source=agent.read_rows(agent.metadata(pid))
    assert source[0]["项目编号"]=="007"
    doc="行号|项目编号|留底日期|留底养护类型|变更依据\n摘1|7|2031-01-01|修复|有"
    agent.add_material(pid,"登记.md",doc.encode())
    result=agent.chat("核查资金留底记录",session_id=agent.create_session(pid))
    row=next(x for x in result["artifacts"] if x["title"]=="跨资料核对底稿")["preview"][0]
    assert "冲突" in row["核对状态"] and row["项目编号"]=="007" and "留底日期" not in row
    good=review("资金留底记录",rows=source,instructions=doc.replace("|7|","|007|"))
    assert good["complete"] and "007" not in json.dumps(good["evidence"])


def test_xlsx_native_date_cells_are_compared_as_calendar_dates(tmp_path):
    from datetime import date
    from io import BytesIO
    from openpyxl import Workbook
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    a=Assistant(tmp_path/"engine")
    b=Workbook()
    b.active.append(["行号","年份","管理段","路线","方向","车道","起点m","终点m","长度m","路面","PCI","项目编号","审批日期","留底日期"])
    b.active.append(["摘1",2032,"合成段","S887","上行","A",2100,2200,100,"沥青",87,"012",date(2032,3,1),date(2032,3,22)])
    data=BytesIO()
    b.save(data)
    pid=a.import_project("obs.xlsx",data.getvalue(),"模拟财务","m")["project_id"]
    rows=a.read_rows(a.metadata(pid))
    x=review("核查资金留底",rows=rows)["rows"][0]
    assert x["留底相对审批天数"]==21 and x["时序"]=="晚于审批"
    assert x["项目编号"]=="012"


def test_earmarks_are_distinct_and_expenditure_is_not_permission():
    q="分设路面、桥涵和安全设施专项，跨类调拨如何影响支付与结算？"
    doc="""专项|可用余额万元|拟调出万元|用途变更依据
路面|80|90|未提供
桥涵|40|20|待核"""
    r=review(q,instructions=doc)
    assert [x["专项"] for x in r["rows"]]==["路面","桥涵","安全设施"]
    assert r["rows"][0]["调后余额万元"]==-10
    assert "超" in r["rows"][0]["核对状态"]
    assert "调后余额万元" not in r["rows"][2]
    assert not r["complete"] and "支付" in r["summary"] and "结算" in r["summary"]
    assert not review("路面和桥涵分别统计PCI。")["applicable"]


def test_overlap_length_is_a_conditional_bound_not_observed_location():
    q="已完项目和新增需求清单比对。假设新增长度约150米，起讫待定，落在已完范围内，比较剔除和外移。"
    r=review(q)
    assert "150米" in r["summary"] and "200米" in r["summary"]
    assert "连续性" in r["summary"] and "重复投入" in r["summary"]
    assert all("重叠长度m" not in x for x in r["rows"])
    split=review(q,rows=[road(),road(1,方向="下行")])
    assert "不足" in split["summary"]
    assert "150米" not in review("已完项目范围及新增需求清单核查。")["summary"]


def test_partial_overlap_keeps_new_work_and_disjoint_lengths():
    r=review("已完成养护项目与新增需求清单核查。",rows=[
        road(已完起点m=100,已完终点m=260,新增起点m=210,新增终点m=310,已完内容="补坑",新增内容="补坑")])
    x=r["rows"][0]
    assert x["重复候选区间"]=="210–260米" and x["新增未覆盖m"]==50
    assert "时点" in x["复核意见"] and not r["complete"]


def test_grade_memo_obeys_limit_and_never_converts_pci():
    r=review("核对申报养护等级，计量报告备注最多80字，另附一页差异表。")
    memo=r["evidence"]["memo"]
    assert len(memo)<=80 and "RQI" in memo and "附表" in memo
    assert "技术" in r["summary"] and "80字" in r["summary"] and "76" in r["summary"]
    assert all("不能" in x["等级判断"] for x in r["rows"])
    assert "memo" not in review("申报等级备注栏最多2字")["evidence"]


def test_roles_and_emergency_worksheet_give_separate_resolution_conditions():
    r=review("审查结论缺少签认依据，是否有人代作决定或安全记录缺少签认？")
    x=r["rows"][0]
    assert "原审查结论" in x["待补字段"] and "决策底稿" in x["待补字段"]
    assert "授权" in x["现场复核"] and "安全" in x["安全记录复核"]
    r=review("应急履约和应急保通合同核查","按项目整体比对",rows=[
        road(计划起点m=100,计划终点m=250,实际起点m=120,实际终点m=300,计划内容="补坑",实际内容="补坑")])
    x=r["rows"][0]
    assert x["桩号偏离"]=="有差异" and x["内容偏离"]=="一致" and x["工期偏离"]=="待补"
    assert x["计划未覆盖m"]==20 and x["实际超出m"]==50
    assert "合理性" in x["应急意见"]


def test_handover_pairs_by_version_and_keeps_adjacent_differences_separate():
    r=review("交接时技术参数未同步更新，逐项比较变更前后技术参数。",instructions="""行号|变更前版本|变更后版本|变更前PCI|变更后PCI
行0|v1|v2|79|76""")
    x,y=r["rows"]
    assert x["PCI版本差"]==-3 and "PCI版本差" not in y
    assert "相邻" in r["summary"] and "版本" in y["待补字段"]
    assert not review("同一年度相邻两段的PCI差异")["applicable"]


def test_cross_trade_conflicts_are_pairs_not_confirmed_schedule():
    r=review("绿化修剪、交安设施与路面补测断道冲突，请排交叉作业。")
    assert len(r["rows"])==3 and not r["complete"]
    assert all(x["并行前提"] and x["错开条件"] and x["先后建议"] for x in r["rows"])
    assert "绿化" not in str(review("交安设施和路面补测断道冲突，请排交叉作业。")["rows"])
    assert not review("路面补测的工时成本。")["applicable"]


def test_cost_assignment_is_conditional_unless_defect_and_basis_available():
    r=review("核对分项归属和重复列支。","本项目PBI纳入路面科目。",rows=[road(PBI=90,RDI=92)])
    x=r["rows"][0]
    assert "路基" in x["病害归属条件"] and "路面" in x["病害归属条件"]
    assert "RDI" in x["未定科目指标"] and "PBI" not in x["未定科目指标"]
    assert "病害编号" in x["待补字段"]


def test_ambiguous_or_negative_fund_amount_never_authorizes_transfer():
    q="路面和桥涵分设专项，跨类调拨如何核查？"
    doc="专项|可用余额万元|拟调出万元\n路面|5|1\n路面|7|3\n桥涵|9|-2"
    r=review(q,instructions=doc)
    assert all("调后余额万元" not in x for x in r["rows"])
    assert "多条" in r["rows"][0]["核对状态"]


def test_review_same_version_invalid_stations_and_duplicate_identity_are_not_findings():
    bad=review("应急项目工期及内容核查",rows=[road(计划起点m="未确认",计划终点m=100,实际起点m=0,实际终点m=100)])
    assert bad["rows"][0]["桩号偏离"]=="待补"
    same=review("技术参数未同步",rows=[road(变更前版本="A",变更后版本="A",变更前PCI=50,变更后PCI=70)])
    assert "差异项" not in same["rows"][0] and "版本差" not in str(same["rows"][0].keys())
    assert same["evidence"]["difference_items"]==0
    dup=review("已完项目范围重叠",rows=[road(已完起点m=0,已完终点m=20,新增起点m=5,新增终点m=30)],
               instructions="行号|新增起点m\n行0|2\n行0|3")
    assert "重叠长度m" not in dup["rows"][0]


def test_intersection_only_is_not_full_project_deviation():
    result=review("应急保通项目整体还是重叠区间？","按重叠区间比对。",rows=[
        road(计划起点m=100,计划终点m=300,实际起点m=200,实际终点m=400,计划内容="补坑",实际内容="补坑")])
    x=result["rows"][0]
    assert x["重叠长度m"]==100 and x["桩号偏离"]=="仅核交集"
    assert "差异项" not in x and "实际超出m" not in x


def test_level_memo_counts_unknown_and_cost_rule_is_conditional():
    r=review("计量报告备注栏不超过60字，核对申报等级。",rows=[road(RQI="未检测"),road(1,RQI=96)])
    assert "RQI缺1条" in r["evidence"]["memo"]
    assert "申报" in r["rows"][1]["等级判断"] and "技术" in r["summary"]


def test_only_declared_funds_and_no_implied_trade_rules():
    r=review("景观和排水专项跨类调拨，请核支付结算。")
    assert [x["专项"] for x in r["rows"]]==["景观","排水"]
    assert not review("核对两次路面检测的有效值，交安设施本次不涉及。")["applicable"]
    assert not review("比较绿化作业与路面检测断道时窗。")["summary"].count("互斥")


def test_documented_grade_pair_is_separate_from_missing_measurements_and_price():
    doc="""行号|等级映射依据|RQI对应等级|申报等级|申报单价
行0|模拟表V2|二级|一级|80
行1|模拟表V2|二级|一级|80"""
    r=review("比对申报养护等级，编计量报告备注。",instructions=doc,rows=[road(RQI=87),road(1)])
    assert "不一致" in r["rows"][0]["等级判断"] and "不能" in r["rows"][1]["等级判断"]
    assert r["evidence"]["difference_items"]==1
    assert "单价待核" in r["summary"] and "高报已确认" not in r["summary"]


def test_earmark_register_separates_incoming_capacity_and_documentary_authority():
    doc="""专项|可用余额万元|拟调出万元|调入专项|调入可用空间万元|用途变更依据|接收专项限额依据
排水|63|42|绿化|37|批件甲|方案乙"""
    x=review("核对专项调拨的支付风险。",instructions=doc)["rows"][0]
    assert x["调后余额万元"]==21 and x["调入剩余空间万元"]==-5
    assert "调入" in x["核对状态"] and "超" in x["核对状态"]
    assert x["调入专项"]=="绿化"


def test_optional_handover_metrics_are_not_required_without_evidence():
    r=review("逐项核对交接参数差异",rows=[road(变更前版本="v1",变更后版本="v2",变更前PCI=76,变更后PCI=76)])
    assert "SRI" not in r["rows"][0]["待补字段"]
    assert "交接签收依据" in r["rows"][0]["待补字段"]
    assert not r["complete"]


def test_multiple_senders_share_receiver_space_and_missing_values_do_not_net():
    doc="""专项|可用余额万元|拟调出万元|调入专项|调入可用空间万元
路面|63|42|绿化|50
排水|13|11|绿化|50"""
    r=review("核对专项调拨的支付风险。",instructions=doc)
    assert all(x["调入剩余空间万元"]==-3 and "超限" in x["核对状态"] for x in r["rows"])
    r=review("核对专项调拨的支付风险。",instructions=doc.replace("|11|","|-|"))
    assert all("调入剩余空间万元" not in x for x in r["rows"])


def test_supplemental_decision_evidence_is_registered_without_copying_people():
    r=review("编制者是否代作决定？",instructions="行号|原审查结论|决策底稿|安全记录签认\n行0|示例结论|示例页|模拟姓名")
    assert "决策底稿" not in r["rows"][0]["待补字段"]
    assert "模拟姓名" not in str(r)


def test_invalid_numbers_cannot_confirm_version_equality():
    r=review("交接参数差异",rows=[road(变更前版本="a",变更后版本="b",交接签收依据="回执",变更前PCI="核对中",变更后PCI=90)])
    assert not r["complete"] and "差异项" not in r["rows"][0] and "变更前PCI" in r["rows"][0]["待补字段"]


def test_local_chat_keeps_evidence_separate_from_conditional_ledger(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    a=Assistant(tmp_path/"isolated")
    source=("行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,PCI\n"
            "行0,2034,S78,上行,A,1000,1100,100,沥青,82\n")
    pid=a.import_project("demo.csv",source.encode(),"模拟项目","m")["project_id"]
    doc="专项|可用余额万元|拟调出万元|调入专项|调入可用空间万元\n排水|21|11|绿化|9"
    a.add_material(pid,"假设台账.md",doc.encode())
    result=a.chat("核对专项调拨的支付和结算影响。",session_id=a.create_session(pid))
    artifact=next(x for x in result["artifacts"] if x["title"]=="跨资料核对底稿")
    x=artifact["preview"][0]
    assert x["调后余额万元"]==10 and x["调入剩余空间万元"]==-2
    assert "超限" in x["核对状态"] and result["delivery_status"]!="delivered"
    assert "PCI" not in x and not result["model_used"]
