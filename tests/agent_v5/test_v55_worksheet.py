import json

from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

DATA = [dict(行号="摘7", 年份="2030", 路线="私有路线", 长度m="75", PCI="91.5", 起点m=0, 终点m=75)]
PLAN = """资金口径 | 万元，未用余额可全额结转
年度 | 2031 | 2032
新增额度 | 30 | 40
方案 | 首年支出 | 第二年支出 | 预计覆盖的摘录行数 | 占用天数
乙 | 20 | 48 | 1 | 8"""
COST = """作业范围 | 假设净宽（米） | 假设含税综合单价（元/平方米） | 假设计量比例（%）
摘7 | 2 | 3 | 50"""
OPTIONS = """按本次推演约定，可选一个或两个互不重叠的项目，各量相加。
本轮可用经费(万元)上限为 10。
代号 | 候选工作 | 对应记录 | 资源·经费(万元) | 效果·面积(平方米) | 负担·工时
甲 | 摘7至摘8 | 摘7 | 4 | 10 | 2
乙 | 摘8 | 摘8 | 5 | 9 | 3
丙 | 摘9 | 摘9 | 6 | 12 | 6"""


def solve(sheet, *changes):
    # The candidate fixtures reference 摘7 through 摘10. Supply all four distinct units.
    data = [dict(DATA[0], 行号=f"摘{i}", 起点m=i*75, 终点m=i*75+75) for i in range(7,11)] if "候选工作" in sheet else DATA
    return analyze_worksheet("", data, instructions=sheet, followups=list(changes))


def test_carry_and_revisions():
    assert solve(PLAN)["rows"][-1]["余额"] == 2
    result = solve(PLAN, "2032年新增额度改为42万元", "改为不可结转")
    assert result["rows"][-1]["余额"] == -6
    assert result["rows"][-1]["累计支出"] == 68
    assert result["complete"]


def test_cost_and_missing():
    result = solve(COST)
    assert result["rows"][0]["含税价款元"] == 225
    assert "私有路线" not in json.dumps(result["evidence"], ensure_ascii=False)
    assert not solve(COST.replace("摘7", "摘8"))["complete"]
    assert not solve(COST.replace("平方米", "公里"))["complete"]
    assert not solve("")["applicable"]


def test_projection():
    result = solve("""基期摘录 | 指标 | 向后年数
摘7 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定回算绝对误差均值（分） | 假定适用样本覆盖率（%）
丙 | 比例折减（%） | 10 | 5 | 2 | 60
丁 | 固定扣分（分） | 70 | 30 | 3 | 90""")
    assert [x["年末值"] for x in result["rows"]] == [82.35, 78.2325, 21.5, 0]


def test_combination_and_cap():
    data = [dict(DATA[0], 行号=f"摘{i}", 起点m=i*75, 终点m=i*75+75) for i in range(7, 10)]
    result = analyze_worksheet("", data, instructions=OPTIONS, followups=["上限调至11万元"])
    by_id = {x["组合"]: x for x in result["rows"]}
    assert "重叠" in by_id["甲+乙"]["核验"]
    assert by_id["乙+丙"]["余量"] == 0
    assert by_id["甲+丙"]["效果"] == 22
    assert len(solve(OPTIONS.replace("可选一个或两个互不重叠的项目", "各方案互斥，只能选一个"))["rows"]) == 3


def test_window_counts_start():
    result = solve("""建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 20 | 30 | 3
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
乙 | 20 | 8 | 3 | 3 | 1""")
    assert result["rows"][0]["交件日序"] == 30
    assert result["rows"][0]["班组日"] == 24


def test_rollover_change_and_funding_selection():
    result = solve(PLAN + "\n甲 | 10 | 30 | 1 | 5", "改为不可结转", "改为全额结转")
    assert result["rows"][1]["转入"] == 10
    assert "甲" in result["summary"]
    assert result["evidence"]["feasible_count"] == 2
    assert not solve(PLAN, "2031年新增额度改为27元")["complete"]


def test_overlap_and_length_reconciliation():
    result = analyze_worksheet("工程量计量单位核对", DATA + DATA)
    assert not result["complete"]
    assert "重复" in result["summary"]
    assert not solve(COST, "计量比例改为105%")["complete"]


def test_input_prose_cannot_leak_to_evidence():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目", "各方案互斥").replace("甲", "秘密文本")
    result = solve(sheet)
    assert "秘密文本" not in json.dumps(result["evidence"],ensure_ascii=False)
    assert result["evidence"]["computed_count"] == 3


def test_ambiguous_change_preserves_base_but_flags_review():
    result = solve(PLAN, "结转改为只结转一半。")
    assert not result["complete"]
    assert "变更" in result["summary"]


def test_deidentified_candidate_totals_and_revision():
    r = solve(PLAN,"乙方案首年支出改为25万元")
    assert r["evidence"]["alternatives"][0]["id"] == "乙"
    assert r["evidence"]["alternatives"][0]["累计支出"] == 73
    assert not solve(PLAN,"改为只能结转30%")["complete"]
    assert not solve(COST,"单价改为120元/延米")["complete"]


def test_partial_rollover_and_quota_edits_are_local():
    r = solve(PLAN,"未用余额改为按50%结转","2032年度新增额度调整为44万元")
    assert r["rows"][-1]["转入"] == 5
    assert r["rows"][-1]["余额"] == 1
    assert r["complete"]


def test_window_change_with_unchanged_deadline():
    sheet = """建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 20 | 30 | 3
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
乙 | 20 | 8 | 3 | 3 | 1"""
    result = solve(sheet,"乙安排开工日序改为22，其他条件不变")
    assert result["rows"][0]["交件日序"] == 32
    assert result["rows"][0]["余裕天数"] == -2


def test_option_burden_and_cost_revisions():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目", "各方案互斥")
    result = solve(sheet,"甲方案经费改为7万元，负担上限调至4工时。")
    assert result["rows"][0]["余量"] == 3
    assert "负担超限" in result["rows"][-1]["核验"]
    assert result["evidence"]["feasible_count"] == 2


def test_undo_replays_only_remaining_changes():
    result = solve(PLAN, "2031年新增额度改为40万元", "改为不可结转", "撤销上次变更")
    assert result["rows"][1]["转入"] == 20
    assert result["rows"][1]["金额单位"] == "万元"
    assert result["rows"][1]["结转比例百分数"] == 100
    restored = solve(PLAN, "乙方案首年支出调整为26万元", "恢复原工作单")
    assert restored["rows"][0]["支出"] == 20
    local = solve(PLAN,"2032年新增额度调至50万元，乙方案首年支出调整为26万元","撤销首年支出变更，其他条件不变")
    assert local["rows"][0]["支出"] == 20 and local["rows"][1]["新增"] == 50


def test_scenario_unit_year_and_selective_revision():
    sheet = """基期摘录 | 指标 | 向后年数
摘7 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定回算绝对误差均值（分） | 假定适用样本覆盖率（%）
甲 | 固定扣分（分） | 3 | 2 | 1 | 50"""
    result = solve(sheet,"甲情景首年扣分改为1分，第二年起逐年参数不变")
    first, last = result["rows"]
    assert (first["基期年份"],first["情景年份"],last["情景年份"]) == (2030,2031,2032)
    assert first["年末值"] == 90.5 and last["年末值"] == 88.5
    assert first["参数单位"] == "分" and first["指标单位"] == "分"
    assert not solve(sheet.replace("年度算法 | 首年参数","首年参数 | 年度算法"))["complete"]


def test_window_dates_are_ordinal_and_recheck_starts_after_finish():
    sheet = """建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 55 | 62 | 3
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
乙 | 59 | 2 | 3 | 2 | 1"""
    row = solve(sheet,"最早开工日序改为60")["rows"][0]
    assert row["完工日期"] == "2032-02-29" and row["复核起始日序"] == 61
    assert row["作业天数"] == 2 and row["交件日期"] == "2032-03-02"
    assert row["核验"] == "提前开工"


def test_estimation_does_not_apply_a_single_row_edit_to_every_row():
    rows = DATA + [dict(DATA[0],行号="摘8")]
    sheet = COST+"\n摘8 | 2 | 3 | 50"
    result = analyze_worksheet("",rows,instructions=sheet,followups=["摘8单价改为4元/平方米"])
    assert [r["含税价款元"] for r in result["rows"]] == [225, 300]


def test_mixed_units_are_not_comparable():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥").replace("面积(平方米)","覆盖(平方米)、延误(小时)")
    result = solve(sheet)
    assert result["rows"][0]["效果单位"] == "混合待核"
    assert result["rows"][0]["资源单位"] == "万元"
    assert not result["complete"]


def test_investment_baseline_is_not_approval_and_scope_is_reversible():
    sheet = PLAN + "\n丁 | 45 | 12 | 1 | 2"
    r = solve(sheet, "以丁方案为基准展开。")
    assert r["evidence"]["baseline"]=="丁" and "基准丁" in r["summary"]
    assert "不可行" in r["rows"][-1]["整套核验"]
    r = solve(sheet,"丁方案因资源冲突先排除。")
    assert {item["方案"] for item in r["rows"]} == {"乙"}
    assert {item["方案"] for item in solve(sheet,"丁方案先排除","撤销上次变更")["rows"]} == {"乙","丁"}


def test_cash_efficiency_is_conditional_and_respects_exclusions():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥")
    r = solve(sheet,"资金效率优先。")
    assert r["evidence"]["preferred"] == ["甲"]
    assert r["rows"][0]["单位资源效果"] == 2.5
    r = solve(sheet,"资金效率优先。","甲方案不再作为可行方案。")
    assert r["evidence"]["preferred"] == ["丙"]


def test_explicit_exclusion_beats_an_otherwise_valid_window():
    sheet = """建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 55 | 62 | 3
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
乙 | 59 | 2 | 3 | 2 | 1
甲 | 55 | 2 | 3 | 1 | 1"""
    result = solve(sheet,"甲方案开工与首个可用日序57冲突，甲方案从本次起不再作为可行安排。")
    assert result["evidence"]["feasible_count"] == 1
    assert "排除" in result["rows"][1]["核验"]
    assert "甲" not in [r["id"] for r in result["evidence"]["alternatives"] if r["核验"]=="窗口内可行"]


def test_two_independent_caps_and_mixed_dimensions():
    sheet = (OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥")
             .replace("经费(万元)","作业时长(小时)").replace("工时","居民干扰程度"))
    r=solve(sheet,"时长上限改为5小时，沿线干扰程度不超过2。")
    assert [x["组合"] for x in r["rows"] if x["核验"]=="资源可行"] == ["甲"]
    assert r["evidence"]["preferred"] == ["甲"]
    r=solve(sheet,"时长上限改为6小时，沿线干扰程度上限改为3。")
    assert [x["组合"] for x in r["rows"] if x["核验"]=="资源可行"] == ["甲","乙"]
    r=solve(sheet.replace("面积(平方米)","流量(车次)、面积(平方米)"))
    assert all(x["效果"] is None for x in r["rows"])
    assert not r["evidence"]["preferred"]
    assert all(x["效果"] is None for x in r["evidence"]["alternatives"])


def test_annual_funding_and_projection_are_traceable_in_evidence():
    evidence = solve(PLAN)["evidence"]
    assert evidence["alternatives"][0]["annual"]["2032"]["remaining"]==2
    sheet = """基期摘录 | 指标 | 向后年数
摘7 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定回算绝对误差均值（分） | 假定适用样本覆盖率（%）
甲 | 固定扣分（分） | 3 | 2 | 1 | 50"""
    r=solve(sheet)
    assert r["evidence"]["alternatives"][0]["annual"]["2032"]["loss"]==2
    assert r["rows"][0]["年度降幅分"]==3
    assert "每年降幅" in r["summary"]


def test_no_preference_when_objective_is_unresolved():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥")
    r=analyze_worksheet("资金效率优先还是劳力占用优先还没定。",DATA,instructions=sheet,followups=["没有其他信息"])
    assert not r["evidence"]["preferred"]


def test_targeted_undo_does_not_leave_an_empty_turn():
    r = solve(PLAN, "2031年新增额度改为60万元", "2032年新增额度改为80万元",
              "撤销2032年新增额度变更", "撤销上次调整")
    assert [x["新增"] for x in r["rows"]] == [30, 40]


def test_invalid_units_are_not_treated_as_implicit_sheet_units():
    assert not solve(COST, "净宽改为200厘米")["complete"]
    assert not solve(PLAN, "2032年新增额度改为2亿元")["complete"]


def test_negative_quota_must_not_reuse_previous_value():
    assert not solve(PLAN, "2032年新增额度改为-2万元")["complete"]


DUAL = """各方案互斥。本轮可用养护作业工时数上限为1200工时。
代号 | 候选工作 | 对应记录 | 资源·可用养护作业工时数 | 效果·性能恢复量(分) | 负担·养护作业交通干扰车次数
甲 | 工作一 | 摘7 | 900 | 15 | 800
乙 | 工作二 | 摘8 | 1050 | 18 | 1120
丙 | 工作三 | 摘9 | 980 | 18 | 920
丁 | 工作四 | 摘10 | 900 | 14 | 840"""


def test_caps_bind_by_header_then_validate_unit():
    change = "请将本轮可用养护作业交通干扰车次数上限调整为1000车次"
    r = solve(DUAL, change)
    assert (r["evidence"]["resource_cap"], r["evidence"]["burden_cap"]) == (1200, 1000)
    assert "负担超限120" in r["rows"][1]["核验"]
    for invalid in (change.replace("1000车次", "1000工时"), "上限调整为500", "负担上限改为500吨",
                    "资源和负担上限改为700工时"):
        assert not solve(DUAL, invalid)["complete"]
    assert solve(DUAL, change, "撤销上次修改")["evidence"]["burden_cap"] is None


def test_explicit_selection_is_independent_of_optimum_and_rechecked():
    sheet = DUAL.replace("养护作业交通干扰车次数", "通行影响(工时)").replace("1120", "240")
    choice = "我选乙方案，优先把性能恢复量拉上来，通行影响240工时能接受。"
    r = solve(sheet, choice)
    assert r["evidence"]["selected"] == "乙" and r["evidence"]["selected_feasible"]
    assert r["rows"][1]["用户点选"] and "点选乙" in r["summary"]
    assert r["evidence"]["burden_cap"] is None
    r = solve(sheet, choice, "资源上限改为1000工时，效果优先")
    assert r["evidence"]["selected"] == "乙" and not r["evidence"]["selected_feasible"]
    assert not r["complete"] and r["evidence"]["preferred"] == ["丙"]
    assert "超限50" in r["summary"]
    assert solve(sheet, choice, "改选甲方案")["evidence"]["selected"] == "甲"
    assert solve(sheet, "我选戊方案")["evidence"].get("selected") is None


def test_frontier_keeps_real_tradeoffs_and_quantifies_equal_benefits():
    r = solve(DUAL, "效果优先")
    assert r["evidence"]["frontier"] == ["甲", "丙"]
    assert r["evidence"]["preferred"] == ["丙"]
    assert "同等效果" in r["summary"] and "少用70工时" in r["summary"]
    assert "效果增加3" in r["summary"] and "资源增加80" in r["summary"]


def test_efficiency_does_not_divide_by_zero_or_rank_a_dominated_alternative():
    sheet = DUAL.replace("900 | 15 | 800", "0 | 20 | 100")
    r = solve(sheet, "资金效率优先")
    assert r["rows"][0]["单位资源效果"] is None
    assert r["evidence"]["frontier"] == ["甲"]
    assert not r["evidence"]["preferred"]


def test_matching_units_cannot_resolve_ambiguous_or_unknown_scope():
    sheet = DUAL.replace("养护作业交通干扰车次数", "通行影响(工时)")
    assert not solve(sheet, "上限改为700工时")["complete"]
    assert not solve(DUAL, "工程量上限改为700车次")["complete"]
    assert not solve(DUAL, "交通干扰车次数上限改为700万元")["complete"]
    assert solve(DUAL, "预算上限调至950工时")["evidence"]["resource_cap"] == 950


def test_mixed_effect_preserves_only_original_scalar_and_no_total():
    sheet = OPTIONS.replace("面积(平方米)", "出行影响(车次/日)、治理面积(平方米)")
    data = [dict(DATA[0], 行号=f"摘{i}", 起点m=i*100, 终点m=i*100+75) for i in range(7,10)]
    r = analyze_worksheet("优先保证出行影响最大", data, instructions=sheet)
    assert [x["原效果列值"] for x in r["rows"][:3]] == [10,9,12]
    assert all(x["原效果列值"] is None and x["效果"] is None for x in r["rows"][3:])
    assert r["evidence"]["objective_status"] == "mixed_units"
    assert "原效果列值" not in json.dumps(r["evidence"],ensure_ascii=False)
    assert not r["evidence"]["preferred"]


def test_unmeasured_priority_overrides_efficiency_until_undone():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥").replace("面积(平方米)", "调查工作量(桩号米)")
    update = "现在更在意归因准确性，而不只是覆盖米数。保持经费上限10万元不变。"
    r = solve(sheet, "资金效率优先", update)
    assert len(r["rows"]) == 3
    assert r["evidence"]["objective_status"] == "unmeasured"
    assert r["evidence"]["objective"] == "attribution_accuracy"
    assert not r["evidence"]["preferred"] and not r["complete"]
    assert "归因准确性" in r["summary"]
    assert solve(sheet,"资金效率优先",update,"撤销上次修改")["evidence"]["preferred"] == ["甲"]
    assert solve(sheet,"资金效率优先",update,"效果优先")["evidence"]["preferred"] == ["丙"]


def test_choice_remains_primary_when_effect_maximizer_differs():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥").replace("面积(平方米)", "路面使用性能恢复量(PQI点)")
    r = solve(sheet, "我选乙方案，优先把性能恢复量拉上来，通行影响3工时能接受。")
    assert r["evidence"]["selected"] == "乙" and r["evidence"]["preferred"] == ["丙"]
    assert r["evidence"]["objective"] == "effect"
    assert r["evidence"]["objective_status"] == "quantified"
    assert "未替换" in r["summary"]


def test_currency_shorthand_ends_before_assumption_and_preserves_unit_checks():
    sheet = OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥")
    assert solve(sheet,"经费上限10万假设，需要比较")["evidence"]["resource_cap"] == 10
    assert not solve(sheet,"经费上限10万美元假设")["complete"]
    assert not solve(sheet,"经费上限10元假设")["complete"]


def test_unpaired_and_ambiguous_references_keep_costs_but_no_recommendation():
    for data in (DATA, DATA+DATA):
        r = analyze_worksheet("效果优先",data,instructions=OPTIONS)
        assert len(r["rows"]) == 6 and not r["complete"]
        assert r["evidence"]["unmatched_count"] == 6 and not r["evidence"]["preferred"]
        assert r["rows"][2]["资源"] == 6 and "未配对" in r["rows"][2]["核验"]


def test_next_period_pressure_is_relative_to_selected_infeasible_base():
    r=solve(PLAN+"\n丁 | 35 | 30 | 1 | 2","以丁方案为基准")
    assert r["rows"][1]["较基准支出差"] == 18
    assert r["rows"][1]["较基准可用差"] == 10
    assert r["rows"][1]["较基准余额差"] == -8
    assert r["rows"][1]["额度占用率百分数"] == 96
    assert "不能自动" in r["summary"]


def test_ambiguous_winter_date_requires_second_window_check():
    sheet="""建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 50 | 62 | 3
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
乙 | 51 | 3 | 2 | 1 | 1
甲 | 55 | 2 | 3 | 1 | 1"""
    r=solve(sheet,"甲方案与冬歇期结束后的首个可用日序58冲突，甲方案不再作为可行安排")
    assert r["rows"][0]["冬歇后最早交件日序"] == 61
    assert not r["complete"] and "适用范围" in r["summary"]
    assert "排除" in r["rows"][1]["核验"]
    assert solve(sheet)["rows"][0]["核验"] == "窗口内可行"


def test_forecast_missing_threshold_does_not_decide_intervention():
    sheet="""基期摘录 | 指标 | 向后年数
摘7 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定误差（分） | 假定覆盖率（%）
甲 | 固定扣分（分） | 1 | 1 | 3 | 60
乙 | 固定扣分（分） | 2 | 2 | 4 | 80"""
    r=solve(sheet,"没有养护触发阈值，能否启动养护？")
    assert "不能判定是否启动" in r["summary"] and not r["complete"]
    assert "(87.5,89.5]" in r["summary"]
    assert "资金" in r["summary"] and "漏" in r["summary"]


def test_method_advice_does_not_convert_design_features_to_accuracy_scores():
    sheet=(DUAL.replace("工作一","逐指标比对").replace("工作二","整体归因")
           .replace("工作三","逐指标比对及技术等级变更归因"))
    r=solve(sheet,"归因准确性优先")
    assert "合并" in r["summary"] and "逐指标" in r["summary"] and "丙" in r["rows"][2]["方法核查"]
    assert not r["evidence"]["preferred"]
    assert "方法核查" not in solve(DUAL,"归因准确性优先")["rows"][0]


def test_grade_and_declared_output_remain_distinct_from_actual_extent():
    sheet=DUAL.replace("性能恢复量(分)","完成路段(百米)")
    r=solve(sheet,"技术等级字段缺失，请给归类意见")
    assert "技术等级" in r["summary"] and "PQI等级" in r["summary"]
    assert "超出" in r["rows"][0]["效果范围核验"] and r["rows"][0]["效果"]==15
    assert not r["complete"]
    assert "效果范围核验" not in solve(DUAL)["rows"][0]


def test_quantity_claims_are_separated_from_hypothetical_service_counts():
    sheet=DUAL.replace("工作一","全线沥青路面预防养护").replace("工作二","局部修复")
    data=[dict(DATA[0],行号=f"摘{i}",起点m=i*75,终点m=i*75+75,路面="沥青") for i in range(7,11)]
    r=analyze_worksheet("按路面和措施分类统计工程量，说明长度",data,instructions=sheet)
    assert r["rows"][0]["假设全线长度米"]==300
    assert r["rows"][1]["假设全线长度米"] is None
    assert "待分配" in r["rows"][1]["长度口径"]
    assert all(x["未覆盖行数"]==0 for x in solve(PLAN)["rows"])


def test_hypothetical_performance_below_threshold_uses_actual_latest_observation():
    data=[dict(DATA[0],年份=y,行号=f"摘{i}",PQI=q,RQI=v) for i,(y,q,v) in enumerate(
        [(2030,94,96),(2031,None,97),(2032,96,95.8)],1)]
    r=analyze_worksheet("PQI缺测，年度恶化率约0.1，推算RQI降至95以下。",data)
    assert "可靠" in r["summary"] and "回升" in r["summary"] and "96" in r["summary"]
    assert r["rows"][0]["首次低于年份"]==2041


def test_length_aggregation_is_optional_and_does_not_discard_other_computations():
    rows=[dict(行号=f"摘{i}",长度m="空白") for i in range(7,11)]
    r=analyze_worksheet("效果优先",rows,instructions=DUAL)
    assert r["complete"] and len(r["rows"])==4


def test_out_of_scope_declared_service_does_not_imply_met_demand():
    sheet = PLAN+"\n丙 | 50 | 30 | 1 | 2"
    r=solve(sheet)
    assert "丙0行" not in r["summary"]
    assert r["rows"][-1]["未覆盖行数"] is None


def test_summary_prioritizes_selection_and_units_not_rows():
    r=solve(DUAL,"我选甲方案，效果优先")
    s=r["summary"]
    assert "点选甲" in s[:40] and "余300工时" in s and "800车次" in s
    assert "18分" in s and "18.0000" not in s
    assert "互斥单选" in s and "资源可行" in s
    assert "丁资源900" not in s and len(r["rows"])==4
    assert "负担超限120车次" in solve(DUAL,"负担上限改为1000车次")["summary"]


def test_large_projection_keeps_steps_in_table_and_summary_bounded():
    sheet="""基期摘录 | 指标 | 向后年数
摘7 | PCI | 25
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定误差（分） | 假定覆盖率（%）
甲 | 比例折减（%） | 2 | 3 | 1 | 80"""
    r=solve(sheet)
    assert len(r["summary"])<350 and len(r["rows"])==25
    assert r["rows"][-1]["算式"] and "2055年" in r["summary"]


def test_installment_summary_keeps_gap_and_does_not_compare_baseline_to_itself():
    r=solve(PLAN+"\n丙 | 35 | 22 | 1 | 2","以丙为基准")
    assert "缺口5万元" in r["summary"] and "丙在2032年较基准丙" not in r["summary"]
    assert "同覆盖下" not in r["summary"]
    assert r["rows"][0]["余额算式"]=="30+0−20=10"


def test_window_summary_distinguishes_work_and_postwork_review():
    sheet="""建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 50 | 62 | 3
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
乙 | 51 | 3 | 2 | 1 | 1"""
    r=solve(sheet)
    assert "日序54交件" in r["summary"] and "复核不占" in r["summary"]
    assert r["summary"].count("乙")==1 and "冬歇" not in r["summary"]


def test_budget_filename_dot_is_not_a_numeric_edit_but_invalid_amounts_fail():
    sheet=OPTIONS.replace("可选一个或两个互不重叠的项目","各方案互斥")
    assert solve(sheet,"采用新预算.md")["evidence"]["resource_cap"]==10
    for msg in ("预算改为.5万元","预算改为2.3.5万元","预算改为-2万元","预算改为10.万元"):
        assert not solve(sheet,msg)["complete"]
