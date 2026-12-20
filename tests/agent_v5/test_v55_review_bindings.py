"""Synthetic checks for evidence binding and provisional spatial allocations."""
from pavement_knowledge.agent_v5.orchestration_v5_5.review import review_sources


def unit(i, **extra):
    return {"行号":f"行{i}", "路线":"S901","方向":"下行","车道":"B","年份":2022,
            "起点m":1000+i*100,"终点m":1100+i*100,"长度m":100,"PQI":85-i,"PCI":86,
            "路面":"沥青","技术等级":"三级公路",**extra}


def review(q, *followups, rows=None, doc=""):
    return review_sources(q, rows if rows is not None else [unit(0),unit(1),unit(2)],
                          followups=followups,instructions=doc)


def test_contract_partial_bounds_never_prove_settlement():
    q = "核合同计量清单的归属，检测范围K1+000至K1+300。"
    r = review(q,"原合同附件终点是1160米而不是1300米。")
    assert [x["超出终点m"] for x in r["rows"]]==[0,40,100]
    assert all(x["合同交集m"] is None and "起点" in x["待补字段"] for x in r["rows"])
    assert not r["complete"] and "不能" in r["summary"]
    full = review(q,"原合同范围K1+030至K1+160")
    assert [x["合同交集m"] for x in full["rows"]]==[70,60,0]
    assert [x["合同外m"] for x in full["rows"]]==[30,40,100]


def test_explicit_cross_reference_splits_at_boundary_and_honours_priority():
    r = review("核年度计划日常与应急段落交叉引用的责任边界",
               "K1+000至K1+170归日常养护段落，K1+140至K1+300归应急保障段落，重叠以日常养护段落优先。")
    assert [(g["起点m"],g["终点m"],g["归属"]) for g in r["rows"]]==[
        (1000,1100,"日常养护"),(1100,1140,"日常养护"),(1140,1170,"日常养护"),
        (1170,1200,"应急保障"),(1200,1300,"应急保障")]
    assert all("独立" in x["待补字段"] for x in r["rows"])


def test_notice_status_needs_identified_feedback_and_not_just_missing_values():
    doc = "行号|通知编号|通知状态|执行反馈状态\n行0|N3|已发|未反馈\n行1|N4|已发|-"
    r = review("逐项核对变更通知与执行进度反馈",doc=doc)
    assert [x["待催反馈"] for x in r["rows"]]==["是","待核","待核"]
    assert r["rows"][0]["随件合并行号"]==2
    r = review("核对变更通知与进度反馈",doc=doc,rows=[unit(0),unit(1,行号="行0")])
    assert all("多条" in x["核对状态"] and x["待催反馈"]=="待核" for x in r["rows"])


def test_plan_and_quantity_require_matched_units_and_identity():
    r = review("逐条核对规划登记长度与检测表长度",doc="行号|规划登记长度m\n行0|95")
    assert r["rows"][0]["检测减登记m"]==5 and r["rows"][1]["检测减登记m"] is None
    r = review("复核设计清单工程量与实测病害工程量",
               doc="行号|计量项|设计工程量|设计单位|实测工程量|实测单位\n行0|修复|60|平方米|75|㎡\n行1|灌缝|1|米|3|处")
    assert [x["实测减设计"] for x in r["rows"]]==[15,None,None]
    assert "单位" in r["rows"][1]["核对状态"]


def test_change_coverage_partial_and_missing_direction():
    r=review("比对原批复方案和变更设计的养护面积与覆盖范围。","纳入下行和上行方向。",
             doc="行号|批复起点m|批复终点m|变更起点m|变更终点m|批复面积㎡|变更面积㎡\n行0|1000|1120|1050|1140|70|60")
    g=r["rows"][0]
    assert (g["重叠长度m"],g["变更新增m"],g["变更减少m"],g["面积差㎡"])==(70,20,50,-10)
    assert "上行" in r["summary"] and "未见" in r["summary"]


def test_unknown_acceptance_and_defect_are_not_assumed():
    r=review("以指标数值核对验收标准是否达标",rows=[unit(0,原表PCI等级="优")])
    assert "验收阈值" in r["rows"][0]["待补字段"] and "不能" in r["summary"]
    r=review("逐段复核分项扣分规则是否错套或重复扣分")
    assert "病害编号" in r["rows"][0]["待补字段"] and "扣分" in r["summary"]
    r=review("核对不同批次损坏类型，统一归类")
    assert "原损坏类型" in r["rows"][0]["待补字段"]


def test_historical_inventory_is_not_three_projects_or_an_acceptance():
    r=review("跨冬盘点半成品和材料，区分复工和报废","以2024年检测值作为当前基准",
             rows=[unit(0,年份=y,PCI=y-1950) for y in (2020,2023,2024)])
    assert [g["时点角色"] for g in r["rows"]]==["历史对照","历史对照","当前检测基准"]
    assert all(g["基准PCI"]==74 and "材料批次" in g["待补字段"] for g in r["rows"])
    assert "不能" in r["summary"]


def test_paid_status_is_scenario_only_and_not_bound_by_suffix():
    r=review("假设行1已完工并完成结算，其余两段尚未结算，请按已结算和待结算分类。",rows=[unit(1),unit(10),unit(11)])
    assert [x["假设资金状态"] for x in r["rows"]]==["已结算","待安排","待安排"]
    assert all("凭证" in x["待补字段"] for x in r["rows"])
    assert not review("仅按PCI排序并汇总长度")["applicable"]


def test_register_and_signature_are_distinct_from_handover_capacity():
    r=review("核对工作单建议年度与检测年份，排查年度错配。安排乙覆盖两行。",
             doc="建议年度|最早开工日序\n2025|80\n安排|可覆盖摘录行数\n乙|2")
    assert all(x["建议年度"]==2025 and x["对应安排"]=="未绑定" for x in r["rows"])
    assert "2行" in r["summary"] and "不能" in r["summary"]
    r=review("核查签认页缺失，是否退回补正还是有条件接收，PQI空白",rows=[unit(0,PQI="空白")])
    assert "补正" in r["summary"] and "签认" in r["rows"][0]["待补字段"]


def test_delay_and_order_do_not_use_unrelated_measurements():
    r=review("判断通行中断的关键路径影响，预计恢复12天","恢复改成35天")
    assert "35天" in r["summary"] and "前置" in r["rows"][0]["待补字段"]
    r=review("合同在K3+000至K3+600交叉，护栏更换要在路面加铺前完成，核对工期冲突")
    assert all(x["交叉区内m"]==0 for x in r["rows"])
    assert "护栏" in r["summary"] and "加铺" in r["summary"]


def test_specialty_ranges_use_actual_union_and_last_rate():
    q=("请比较科目申报重叠并按长度均摊或PQI最低优先。预防养护科目申报K1+000至K1+200，"
       "中修科目申报K1+100至K1+300，科目额度各为每百米三万元。")
    r=review(q,"预防养护科目额度改为每百米二万元，中修科目总额度上限四万元。")
    g=next(x for x in r["rows"] if x["行号"]=="行1")
    assert g["重叠科目"]=="预防养护、中修" and g["长度m"]==100
    assert g["预防养护均摊万元"]==2 and g["中修均摊万元"]==2
    assert g["中修低值优先万元"]==1
    assert "不" in r["summary"]


def test_finance_and_timing_branches_use_documented_conditions():
    r=review("已完尾款与新增项目如何分账？",doc="结转资金优先清偿已完项目尾款，新增拨付须在尾款台账登记后方可启动。")
    assert len(r["rows"])==2 and "登记" in r["rows"][1]["可动用条件"]
    assert not review("原始检测表仅计算年均变化").get("applicable")


def test_pending_signatures_and_unverified_versions_do_not_count_as_confirmed():
    r=review("签认页未附，区分缺测字段和待签认的指标",rows=[unit(0,PQI="-",PCI=82)])
    assert r["rows"][0]["有值未见签认"]=="PCI" and r["rows"][0]["指标空白"]=="PQI"
    r=review("核实更正依据",rows=[unit(0,原版编号="X",修订编号="X",修订PCI=50)])
    assert not r["complete"] and "差异项" not in r["rows"][0]


def test_no_alias_pairing_or_misattribution_when_project_identity_conflicts():
    r=review("核对变更通知与进度反馈",rows=[unit(0,项目编号="010")],
        doc="行号|项目编号|通知编号|通知状态|执行反馈状态\n行0|10|N|已发|未反馈")
    assert "冲突" in r["rows"][0]["核对状态"] and r["rows"][0]["待催反馈"]=="待核"
    r=review("核实应急保通和常规养护触发阈值，给出优先序")
    assert not r["applicable"]


def test_account_rate_change_binds_to_label_not_leading_assumption():
    q=("核重叠并按长度均摊。假设排水科目申报K1+000至K1+200，"
       "路面排水科目申报K1+100至K1+300，科目额度各为每百米六万元。")
    g=review(q,"排水科目实际额度是每百米三万元，路面排水科目总额度上限八万元。")["rows"]
    assert sum(x.get("排水均摊万元",0) for x in g)==6
    assert sum(x.get("路面排水均摊万元",0) for x in g)==8
    assert g[1]["路面排水低值优先万元"]==2
    assert g[1]["重叠科目"]=="排水、路面排水"


def test_rate_correction_of_longer_name_does_not_change_shorter_name():
    q=("核重叠科目。排水科目申报K1+000至K1+200，路面排水科目申报K1+100至K1+300，"
       "科目额度各为每百米六万元。")
    g=review(q,"路面排水科目单价改为每百米二万元。")["rows"]
    assert g[1]["路面排水均摊万元"]==2 and g[1]["排水均摊万元"]==6


def test_adjacent_contracts_use_selected_boundaries_and_clip_to_real_rows():
    q=("核查两份合同桩号交叉和重叠。合同甲终点可能是1210米或1300米，合同乙起点待定。")
    touching=review(q,"合同甲终点1100m，合同乙起点1100m。")
    edge=next(x for x in touching["rows"] if x.get("核查事项")=="合同相邻边界")
    assert edge["相交长度m"]==0 and edge["空档m"]==0 and "相接" in edge["关系"]
    cross=review(q,"合同甲终点为K1+220，合同乙起点为K1+170。")
    assert [(x["行号"],x["重叠起点m"],x["重叠终点m"]) for x in cross["rows"]
            if x.get("核查事项")=="合同交跨段"]==[("行1",1170,1200),("行2",1200,1220)]
    assert all(x.get("路面")=="沥青" for x in cross["rows"] if "重叠起点m" in x)
    gap=review(q,"合同甲终点1050米，合同乙起点1150米。")
    assert gap["rows"][0]["空档m"]==100 and gap["rows"][0]["相交长度m"]==0


def test_unresolved_choices_never_promote_a_contract_intersection():
    x=review("合同A终点1200米，合同B起点1100米，或合同A终点1100米，合同B起点1200米。两合同是否重叠？")
    assert not any(r.get("相交长度m") is not None for r in x["rows"])
    assert "待核" in x["summary"] or "待确认" in x["summary"]
