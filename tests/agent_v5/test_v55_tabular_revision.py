import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def row(i, score=90, **extra):
    return {"行号": f"单元{i}", "路线": "原始线路", "方向": "上行", "车道": "C", "年份": 2025,
            "起点m": i*80, "终点m": (i+1)*80, "长度m": 80, "PCI": score, "RQI": 80,
            "构造物": "路基", **extra}


def test_window_revision_replaces_temporal_screen_and_preserves_supplement():
    data = [row(i, 90 if i < 4 else 60) for i in range(8)]
    r = analyze_table("排查突变区段待复核清单\n修订规则，相邻段指标变化幅度超过前后各两个记录点的标准差才列入。",
                      data, instructions="附带统计要求\nRQI，按检测长度加权均值和有效长度。")
    assert r["rows"][0]["RQI有效长度m"] == 640
    candidates = [g for g in r["rows"] if g["类型"] == "相邻突变候选"]
    assert [(g["行号"], g["指标"], g["绝对变化"], g["窗口标准差"]) for g in candidates] == [
        ("单元3、单元4", "PCI", 30, 15)]
    assert "四分位" not in r["summary"] and r["evidence"]["screening"]["candidates"] == 1
    assert "原始线路" not in str(r["evidence"]) and "单元3" not in str(r["evidence"])


def test_window_does_not_cross_segment_break_lane_or_missing_value():
    data = [row(i, 90 if i < 2 else 15) for i in range(4)]
    for change in ({"车道": "B"}, {"起点m": 181}, {"PCI": "-"}):
        r = analyze_table("按相邻PCI差值超过前后各2个点的标准差筛查突变清单",
                          [data[0],data[1],{**data[2], **change},data[3]])
        assert not r["rows"] and "完整窗口" in r["summary"] and not r["complete"]


def test_bridge_weighted_partial_scope_uses_only_declared_shares():
    data = [row(1, 70), row(2, 90), row(3, 100, 构造物="桥梁")]
    r = analyze_table("将桥梁与路基的PCI逐项对比，给出差值\n假设单元长度改为160米，单元2按25%长度并入桥梁段重新计算均值，再与纯路基段对比", data)
    g = r["rows"][0]
    assert g["桥梁有效长度m"] == 100 and g["桥梁加权均值"] == 98
    assert g["纯路基均值"] == 70 and g["桥梁减纯路基"] == 28 and g["待核长度m"] == 60
    assert not r["complete"] and "160" in r["summary"]
    assert "单元2" not in json.dumps(r["evidence"], ensure_ascii=False)


def test_plain_bridge_comparison_has_no_spurious_cross_metric_difference():
    r = analyze_table("桥梁与路基的PCI、RQI逐项计算差值", [row(1, 88), row(2, 92, 构造物="桥梁")])
    assert "PCI-RQI" not in r["rows"][0] and r["rows"][0]["PCI差值"] == 4
    assert "桥梁减路基" in r["summary"]


def test_interval_group_from_question_comparison_separate_from_declared_history():
    data = [row(i,v) for i,v in enumerate([75, 90, 85, 80, 100, 90])]
    q = "K0+160至K0+320为匝道，列明PCI与主线相邻段差异\n补充历年PCI均值分别为88和75，主线相邻段历年均值保持在95以上。"
    r = analyze_table(q, data)
    assert len(r["rows"]) == 6
    assert "82.5" in r["summary"] and "95" in r["summary"] and "-12.5" in r["summary"]
    assert "用户补充" in r["summary"] and "历年" in r["summary"]
    assert [g.get("位置分类") for g in r["rows"]][1:5] == ["相邻主线", "匝道", "匝道", "相邻主线"]


def test_missing_case_without_spurious_mapping_and_direction_only():
    r = analyze_table("逐段更正病害类型，提供桩号-病害对照表", [row(1)])
    assert "跨期" not in str(r["warnings"]) and r["rows"][0]["更正状态"] == "待现场核实"
    r = analyze_table("逐行摘出方向字段，与养护规划的方向标注比对", [row(1)])
    assert "PCI" not in r["rows"][0] and r["rows"][0]["规划方向"] is None and not r["complete"]


def test_strict_greater_years_and_temporal_rebound():
    data = [row(1,v,年份=y) for y,v in enumerate([90,70,95,90],2020)]
    r = analyze_table("按年计算PCI与RQI差值，列出哪一年PCI高于RQI",data)
    assert "2020、2022、2023" in r["summary"]
    assert r["evidence"]["comparison"]["greater_count"] == 3
    d = analyze_table("列出各年PCI累计劣化和退化速率", data)
    assert "首末相同" in d["summary"] and "波动" in d["summary"]


def test_sort_request_is_not_diagnostic_or_merged_across_fields():
    r = analyze_table("按PCI降序排列，汇总长度并给出清单", [row(0),row(1,95)])
    assert "降序" in r["summary"] and "严重程度" in r["summary"]
    assert r["evidence"]["sorting"]["descending"]


def test_explicit_no_missing_and_aggregated_percentage():
    r = analyze_table("逐行列出PCI值并统计缺测条数占该组总条数的百分比，保留一位小数", [row(0),row(1)])
    assert "0/2" in r["summary"] and "0.0%" in r["summary"]


def test_quantitative_direction_and_geometry_contradictions():
    r = analyze_table("逐段核对桩号连续性、长度换算和方向是否缺失，标记矛盾并给出修正建议", [row(0),row(1)])
    assert "方向缺失0" in r["summary"] and r["evidence"]["geometry"]["inconsistent"] == 0
    assert r["rows"][0]["修正建议"] == "无须更正"


def test_no_match_is_not_no_observation():
    r = analyze_table("筛出PCI低于50的行", [row(0),row(1)])
    assert r["complete"] and not r["rows"] and "符合" in r["summary"]


def test_unit_safe_raw_density_without_assuming_measurement_unit():
    r = analyze_table("横缝密度相邻差值与异常", [row(0,横缝原列=10), row(1,横缝原列=8)])
    assert "单位" in r["summary"] and "异常" in r["summary"]


def test_revision_changes_metric_and_sort_order():
    r = analyze_table("按PCI升序列出各段\n更正为按RQI降序", [row(0,95,RQI=90),row(1,75,RQI=85)])
    assert r["rows"][0]["RQI"] == 90 and "PCI" not in r["rows"][0]


def test_mapping_includes_regions_with_one_survey_and_missing_campaign():
    data = [row(1,年份=2021,地区="甲"), row(1,年份=2022,地区="甲"), row(2,年份=2022,地区="乙")]
    data[0]["行号"] = "甲一"
    data[1]["行号"] = "甲二"
    data[2]["行号"] = "乙二"
    r = analyze_table("建立两期桩号编码对照映射表", data,
                      instructions="附带统计要求\nRQI，最小值和有效记录数。")
    mapping = [g for g in r["rows"] if g["类型"] == "桩号对照"]
    assert len(mapping) == 2 and {g["匹配状态"] for g in mapping} == {"同桩候选","缺前期"}
    assert r["evidence"]["mapping"]["missing_before"] == 1


def test_missing_direction_does_not_label_no_data_as_full_coverage():
    r = analyze_table("方向字段与规划方向比对", [row(0,方向="",规划方向="双向")])
    assert not r["complete"] and r["rows"][0]["方向比对"] == "待核"


def test_row_wise_equality_and_shortlist_not_confused_with_no_evidence():
    data = [row(1,90,RQI=90),row(2,60,RQI=90),row(3,90,RQI="-")]
    r = analyze_table("逐行核对PCI与RQI是否均为90，列出PCI或RQI低于90的区段", data)
    assert r["evidence"]["equality"] == {"equal":1,"unknown":1,"other":1}
    assert [g["行号"] for g in r["rows"]] == ["单元2"]
    assert "无法判断1条" in r["summary"]


def test_followup_history_preserves_original_measurements():
    data = [row(i,v) for i,v in enumerate([75, 90, 85, 80, 100, 90])]
    q = "K0+160至K0+320为匝道，列明PCI与主线相邻段差异\n匝道历年PCI均值分别为88和75，主线相邻段历年均值保持在95以上。"
    r = analyze_table(q, data)
    assert "88" in r["summary"] and "75" in r["summary"] and "95" in r["summary"]
    assert r["rows"][2]["PCI"] == 85


def test_user_supplied_weight_row_must_not_match_an_unrelated_suffix():
    rows = [row(1), row(2), row(3, 构造物="桥梁")]
    r = analyze_table("桥梁与路基的PCI比较，其他2按25%长度并入桥梁段", rows)
    assert not r["complete"] and not r["rows"]


def test_cross_unit_and_cross_scope_neighbors_are_excluded():
    rows = [row(i,v) for i,v in enumerate([75,90,85,80,100,90])]
    rows[2]["PCI口径"] = "独立版本"
    r = analyze_table("K0+160至K0+320为匝道，列明PCI与主线相邻段差异", rows)
    assert not r["complete"] and not r["evidence"]["interval_comparison"]


def test_specific_component_change_not_conflated_with_constant_endpoints():
    rows = [row(1,v,年份=i) for i,v in enumerate([95,78,95],2020)]
    r = analyze_table("计算PCI退化速率",rows)
    assert r["evidence"]["trend"]["PCI"]["constant"] is False
    assert r["evidence"]["trend"]["PCI"]["direction_changes"] == 1


def test_adjacent_threshold_keeps_signed_change_and_does_not_count_equal():
    data = [row(1,80),row(2,80)]
    r = analyze_table("相邻PCI变化超过前后各一个点的标准差才是突变", data)
    assert not r["rows"] and "有效指标窗口" in r["summary"]


def test_no_data_does_not_claim_frequency():
    r = analyze_table("筛出PCI低于42的段落", [row(0,score="-")])
    assert not r["complete"] and "未筛出可核实" in r["summary"]


def test_window_summary_discloses_homogeneous_pavement_and_counts_unique_locations():
    data = [row(i, 95 if i < 3 else 30, RQI=95 if i < 3 else 30) for i in range(6)]
    r = analyze_table("突变复核，以相邻各项指标超过前后各3点标准差者为候选", data)
    assert r["evidence"]["screening"]["candidate_boundaries"] == 1
    assert "同路面" in r["summary"] and len(r["rows"]) == 2
    data[0]["路面"] = "水泥"
    assert not analyze_table("相邻各项超过前后各3点标准差为突变", data)["rows"]


def test_nonadjacent_bridge_scenario_rejects_unrelated_partial_segment():
    data = [row(1,70),row(2,75),row(8,90,构造物="桥梁")]
    r = analyze_table("桥梁与路基PCI差值，单元1按50%长度加权并入桥梁段",data)
    assert not r["complete"] and "衔接" in str(r["warnings"])


def test_nonmatching_measurement_units_cannot_be_used_to_make_same_year_delta():
    r = analyze_table("逐段计算PCI减RQI的差值",[row(0, PCI单位="百分制", RQI单位="十分制")])
    assert not r["complete"] and r["rows"][0].get("PCI-RQI") is None


def test_raw_zero_is_not_reported_as_missing_in_summary():
    r = analyze_table("列出PCI为零的行", [row(1,0),row(2,20),row(3,"-")])
    assert [g["行号"] for g in r["rows"]] == ["单元1"]


def test_latest_threshold_supersedes_first_and_scopes_only_selected_metric():
    r = analyze_table("筛出PCI低于90的段落\n阈值改为低于75", [row(0,88),row(1,65)])
    assert [g["行号"] for g in r["rows"]] == ["单元1"]


def test_preserve_supervised_measured_pairs_without_unfounded_grade():
    r = analyze_table("列出桥梁与路基RQI差值，判断是否异常扣分", [row(0, RQI=78),row(1,RQI=75,构造物="桥梁")])
    assert r["rows"][0]["RQI算式"] == "75−78=-3"
    assert not r["complete"]


def test_approved_sort_projection_does_not_leak_unrequested_indicators():
    r = analyze_table("逐段列出PCI，不做其他统计", [row(0, RQI="-")])
    assert "RQI原始状态" not in r["rows"][0]


@pytest.mark.parametrize("label", ["其他单元2", "XA2"])
def test_bridge_split_must_match_the_whole_label(label):
    data = [row(1), row(2, 行号="A2" if label == "XA2" else "单元2"), row(3, 构造物="桥梁")]
    result = analyze_table(f"桥梁与路基的PCI比较，{label}按25%长度并入桥梁段", data)
    assert not result["rows"] and result["warnings"]


def test_bridge_split_explanation_prefix_and_nonclosing_target():
    data = [row(0, 80), row(1, 90), row(2, 60), row(3, 90, 构造物="桥梁")]
    result = analyze_table("桥梁和路基PCI比较。假设评定单元长度从80米改为200米，"
                           "桥梁段覆盖单元3整段及单元2后半段，即单元2需按50%长度加权并入桥梁段。", data)
    g = result["rows"][0]
    assert (g["已分配长度m"],g["待核长度m"],g["桥梁加权均值"],g["纯路基均值"]) == (120,80,80,85)
    assert not result["complete"] and "未补造" in str(result["warnings"])


def test_declared_length_and_extent_are_checked_without_inventing_coverage():
    data = [row(1,路线="G66"),row(3,路线="G66")]
    result = analyze_table("G66上行K0+000至K0+320这两段，调查时保持通行。",data,bound_scope=True,bound_interval=(0,320))
    assert result["applicable"] and not result["complete"]
    assert "起点" in result["summary"] and "80米" in result["summary"] and "空档" in result["summary"]
    result = analyze_table("逐段核查PCI。覆盖100%里程共120米。",data)
    assert "160米" in result["summary"] and "120米" in result["summary"] and "40米" in result["summary"]
    assert not result["complete"]
    years = [row(1),row(1,年份=2024)]
    assert "160米" not in analyze_table("逐段核查PCI，总长80米。",years)["summary"]


def test_adjacent_records_and_management_split_are_not_revision_proof():
    data = [row(1),row(2)]
    r = analyze_table("逐段核对连续段间PCI变更前后技术参数差异，查未同步更新。",data)
    assert "同年" in r["summary"] and "版本" in r["summary"] and not r["complete"]
    r = analyze_table("桩号连续性核查，整体保通单元还是拆分？假设局部PCI下降。",data)
    assert "整体" in r["summary"] and "单列" in r["summary"]
    broken = analyze_table("核查桩号连续性和保通单元拆分。",[row(1),row(3)])
    assert "分开" in broken["summary"] and "整体保通候选" not in broken["summary"]


def test_attribute_change_marks_exact_boundary_and_does_not_infer_causality():
    r = analyze_table("跨年度按桩号拼接，标注PCI可比性受限位置。",[
        row(1,年份=2021,技术等级="一级"), row(1,年份=2023,技术等级="二级")])
    assert "80" in r["summary"] and "160" in r["summary"] and "一级→二级" in r["summary"]
    assert "归因" in r["summary"] and "可比性" in r["rows"][-1]


def test_grade_of_road_not_inferred_from_minimum_and_no_deflection_no_treatment_boundary():
    data = [row(1,技术等级="一级"),row(2,技术等级="二级")]
    r = analyze_table("临界路段技术等级复核，按方向给出RQI最小值",data)
    assert "技术等级" in r["summary"] and "一级" in r["summary"] and "二级" in r["summary"]
    r = analyze_table("从弯沉和RQI连续检测记录划出区段边界，交分段养护建议。",data)
    assert "复核建议" in r["rows"][-1] and "弯沉" in r["rows"][-1]["复核建议"]


def test_partial_bridge_recalculation_does_not_turn_a_score_difference_into_a_grade():
    data = [row(1),row(2),row(3,构造物="桥梁")]
    result = analyze_table("桥梁和路基PCI比较，单元2按50%长度加权并入桥梁，影响局部异常扣分和等级评定吗？",data)
    assert "扣分规则" in result["summary"] and not result["complete"]


def test_direction_field_is_audited_without_relabeling_or_inferring():
    data=[{"行号":str(i),"方向":v} for i,v in enumerate(["上行","下行","全幅","","右岸","—"])]
    data.append({"行号":"x","方向":"上行","direction":"下行"})
    result=analyze_table("逐行核对方向字段是否完整、填写规范，汇总不合规的行。",data)
    assert [r["方向核对"] for r in result["rows"]]==[
        "已识别","已识别","已识别","缺失","取值待核","缺失","来源冲突"]
    assert "缺失2条" in result["summary"] and "取值待核1条" in result["summary"]
    assert "来源冲突1条" in result["summary"] and not result["complete"]
    assert result["rows"][4]["方向"]=="右岸" and result["rows"][3]["缺项"]=="方向"
    clean=analyze_table("方向字段缺失和填写规范检查，逐条定位。",data[:3])
    assert clean["complete"] and "缺失0条" in clean["summary"] and "取值待核0条" in clean["summary"]
    assert "全幅" in clean["summary"]


def test_arithmetic_claim_check_and_review_draft():
    records=[dict(行号=f"行{i}",路线="S39",方向="上行",年份=2023,车道="A",起点m=i*80,终点m=(i+1)*80,
                  RQI=x,PCI=98) for i,x in enumerate((95.66,94.28,92.14))]
    query="比较按RQI的算术均值94.70只写整体等级和逐段列出RQI、PCI的取舍，写一份评估摘要初稿。"
    out=analyze_table(query,records)
    group,=[r for r in out["rows"] if "RQI均值" in r]
    assert (group["RQI陈述均值"],group["RQI复算减陈述分"])==(94.7,-0.67)
    assert "94.03" in out["summary"] and "94.70" in out["summary"] and "摘要初稿" in out["summary"]
    assert "3.52" in out["summary"] and "逐段" in out["summary"] and not out["complete"]
    assert "未推定" in out["summary"] and "下降" in out["summary"]
    # No mismatch if rounded to the stated precision, including an exact tie.
    ok=analyze_table("核对RQI算术均值94.0。",records)
    assert not any("不一致" in s for s in ok["warnings"])
    tie=analyze_table("核对RQI的均值为88.01。",[dict(RQI=88.005)])
    assert next(r for r in tie["rows"] if "RQI均值" in r)["RQI复算减陈述分"]==0
    data=[dict(r,方向=d) for r,d in zip(records,["上行","下行","下行"])]
    split=analyze_table("按方向计算RQI均值，口述RQI均值94.70。",data)
    assert not any("RQI复算减陈述分" in r for r in split["rows"])
    assert any("分组" in w for w in split["warnings"])
    unknown=analyze_table(query,[records[0],dict(records[1],RQI=None),records[2]])
    assert "逐段下降" not in unknown["summary"]
    mixed=analyze_table(query,[records[0],dict(records[1],车道="B"),records[2]])
    assert "逐段下降" not in mixed["summary"]
    assert not any("陈述均值" in k for r in analyze_table("RQI加权均值94.70。",records)["rows"] for k in r)
