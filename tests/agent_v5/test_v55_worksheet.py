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
    return analyze_worksheet("", DATA, instructions=sheet, followups=list(changes))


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
