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
