import json
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet


def solve(q, *followups):
    rows = [dict(行号=f"摘{i}", 路线="保密路线", 起点m=i*750, 终点m=(i+1)*750, 年份=2030,
                 PCI=70+i, PQI=80+i, 长度m=750) for i in range(1,4)]
    result = analyze_worksheet(q, rows, followups=list(followups))
    assert "保密路线" not in json.dumps(result["evidence"], ensure_ascii=False)
    assert result["applicable"]
    return result


def test_annual_budget_and_rolling_replan():
    q = ("A路段修复（原计划2030年3至4月，预算50万元）、B路段护栏（原计划2031年1至2月，预算20万元）。"
         "2030年度到位资金从50万元压缩到30万元，2031年度维持50万元不变。不得跨自然年施工。")
    r = solve(q)
    assert r["complete"]
    assert {x["项目"]:x["调整年度"] for x in r["rows"]} == {"A":2031,"B":2030}
    assert not solve(q,"2031年度到位资金改为40万元")["complete"]


def test_unit_cost_reconciliation():
    r = solve("年度计划方案：甲路段铣刨，预算单价8元/㎡，计划面积200㎡；乙路段灌缝总长700延米，预算单价5元/延米。")
    assert [x["计划费用元"] for x in r["rows"]] == [1600,3500]
    assert not r["complete"]


def test_sampling_capacity():
    q = "假设补测单价每公里600元，检测窗口每月可安排2个作业日，每作业日完成1.5公里。"
    r = solve(q)
    assert r["rows"][0]["作业日"] == 2
    assert r["rows"][0]["费用元"] == 1350
    assert solve(q,"补测单价改为800元/公里")["rows"][0]["费用元"] == 1800


def test_scenario_bounds():
    r = solve("假设PQI年均衰减速率为1至3分，交通量年均增长5%，以PCI降至50为阈值。推迟1至2年养护。")
    assert len(r["rows"]) == 6
    assert r["rows"][1]["下界"] == 75
    assert "PCI" in r["summary"] and not r["complete"]


def test_delay_and_order():
    r = solve("材料延迟到货需要额外等45天，插排工序调度费增加1万元，顺延窝工费每月2万元。")
    assert r["rows"][0]["盈亏平衡月"] == 0.5
    assert not r["complete"]
    q = ("摘1、摘3每段连续封闭工期均为8天；可用施工窗口共17天。"
         "摘1绕行增加成本假设每天3万元、摘3绕行增加成本假设每天2万元。")
    r = solve(q)
    assert len(r["rows"]) == 2
    assert r["rows"][0]["绕行成本万元"] == 40
    assert r["rows"][1]["窗口余量天"] == 1


def test_overlap_metering():
    q = "假设预防养护清单覆盖750至2250，修复养护清单覆盖1500至3000。"
    r = solve(q)
    assert r["rows"][0]["重复米"] == 750
    assert r["rows"][0]["去重米"] == 2250
    assert not r["complete"]
    r = solve(q, "重叠段归属修复养护清单")
    assert r["rows"][0]["预防养护米"] == 750


def test_intervention_alternatives():
    r = solve("单元C当前PCI 60，单次投入约20万元，恢复约6分；单元D当前PCI 50，单次投入约40万元，恢复约10分。"
              "均从2030年起可启动。年度可用预算上限50万元。")
    assert len(r["rows"]) == 3
    assert r["rows"][0]["首年余量万元"] == -10
    assert r["rows"][1]["总投入万元"] == 60


def test_handover_requires_actual_pairs():
    q = "原评定基准日为2031年1月1日，移交时点为2031年3月1日。核对PCI允许偏差±3。"
    assert not solve(q)["complete"]
    r = solve(q,"A段基准日PCI为90，移交前目视预估PCI为87；B段基准日PCI为82，移交前目视预估PCI为77。")
    assert [x["偏差核验"] for x in r["rows"]] == ["未超差","超差"]


def test_itemized_effort_and_annual_simple_cost():
    r = solve("单次审查周期为4个工作日，审查人力投入为3人；分阶段审查需2个工作日投入1人，需额外4个工作日投入2人。")
    assert r["rows"][1]["人日"] == 10
    r = solve("每公里造价约12万元但有效期可达3到6年，每公里约8万元但有效期只有2到4年。")
    assert r["rows"][0]["年均下界万元每公里"] == 2


def test_generic_overlap_and_explicit_metering_units():
    r = solve("甲清单覆盖100至160米，乙清单覆盖130至200米。","交叉段归入乙清单")
    assert r["rows"][0]["重复米"] == 30
    assert r["rows"][0]["乙米"] == 70
    assert r["rows"][0]["重叠起点米"] == 130


def test_revised_amount_and_delay_month_basis():
    q = "材料延迟到货需要额外等45天，插排工序调度费增加1万元，顺延窝工费每月2万元。"
    row = solve(q,"调度费调整为3万元，按每月20天计费")["rows"][0]
    assert row["计费月天数"] == 20 and row["顺延试算万元"] == 4.5
    assert row["盈亏平衡月"] == 1.5


def test_revision_without_repeating_the_whole_project():
    q = "年度计划方案：甲路段铣刨，预算单价8元/㎡，计划面积200㎡；乙路段灌缝总长700延米，预算单价5元/延米。"
    result = solve(q,"甲路段预算单价改为9元/㎡")
    assert result["rows"][0]["计划费用元"] == 1800
    assert result["rows"][1]["单价单位"] == "元/延米"


ROLLING = ("F路段修复（原计划2030年3至4月，预算50万元）、G路段加固（原计划2031年1至4月，预算20万元）。"
           "2030年度到位资金从50万元压缩到30万元，2031年度维持70万元不变。不得跨自然年施工。")
RUSH = "G路段图纸延期，预计2031年8月底才能批复，施工窗口只剩9到10月，原来4个月工期压缩到2个月，预算上浮25%即5万元。"


def test_fixed_window_can_invalidate_all_old_plans():
    r = solve(ROLLING,RUSH)
    assert not r["complete"]
    assert r["evidence"]["feasible_count"] == 0
    assert r["evidence"]["minimum_gap_wan"] == 5
    assert "不可行" in r["summary"]
    g = next(x for x in r["rows"] if x["项目"]=="G")
    assert (g["调整年度"],g["开工月"],g["结束月"],g["工期月"],g["预算万元"]) == (2031,9,10,2,25)
    assert g["核验"] == "不可行对照"
    assert "加固" not in json.dumps(r["evidence"],ensure_ascii=False)


def test_select_then_update_without_keeping_stale_feasibility():
    r = solve(ROLLING,"选定方案1",RUSH,"2031年度到位资金改为76万元")
    assert r["complete"]
    assert "原选方案1" in r["summary"]
    assert r["evidence"]["alternatives"][0]["annual"]["2031"]["remaining"] == 1
    assert r["evidence"]["alternatives"][0]["annual"]["2030"]["spent"] == 0
    assert r["evidence"]["amount_unit"] == "万元"
    assert r["evidence"]["alternatives"][0]["windows"]["G"] == [2031,9,10]
    assert solve(ROLLING,RUSH,"撤销上次修改")["complete"]


def test_conflict_or_unresolved_revision_never_returns_old_feasibility():
    for change in [RUSH.replace("5万元","7万元"),RUSH.replace("压缩到2个月","压缩到3个月"),
                   "G路段工期发生调整，施工月份待定。","项目预算整体上浮，幅度另定。"]:
        r=solve(ROLLING,change)
        assert not r["complete"]
        assert "待核" in r["summary"] or "不可行" in r["summary"]
        assert not r["evidence"].get("alternatives")


def test_estimate_and_quantity_totals_are_deidentified():
    r = solve("年度计划方案：甲路段铣刨，预算单价8元/㎡，计划面积200㎡；乙路段灌缝总长700延米，预算单价5元/延米。")
    assert r["evidence"]["total_amount"] == 5100
    assert r["evidence"]["amount_unit"] == "元"


def test_unpriced_rush_and_unassigned_window_are_not_applied_as_zero():
    for update in ("G路段施工窗口改为2031年4至5月，赶工费暂不清楚。", "施工窗口改为2031年4至5月。"):
        r=solve(ROLLING,update)
        assert not r["complete"]
        assert "待核" in r["summary"]
        assert r["evidence"]["status"]=="unresolved"
        assert "minimum_gap_wan" not in r["evidence"]


def test_multiple_explicit_windows_preserve_prior_constrained_year():
    r=solve(ROLLING,"G路段施工窗口改为2030年9至11月。","G路段窗口调整为10至12月。")
    g=next(x for x in r["rows"] if x["项目"]=="G")
    assert g["调整年度"]==2030 and g["开工月"]==10


def test_different_post_maintenance_curve():
    q = "假设PQI年均衰减速率为2至3分，以PCI降至60为阈值，推迟1至2年。"
    result = solve(q, "摘2应单独按养护前基准另设衰减起点，不能共用曲线。")
    assert all(r.get("下界") is None for r in result["rows"] if r["来源"]=="摘2")
    assert len([r for r in result["rows"] if r.get("下界") is not None]) == 4


def test_change_of_treatment_is_not_a_price_change():
    q="年度计划方案：甲路段局部修复，预算单价10元/㎡，计划面积100㎡；乙路段灌缝总长700延米，预算单价5元/延米。"
    r=solve(q,"甲路段由局部修复改为全段换填，厚度调整为25cm。")
    assert r["rows"][0]["变更后价款元"] is None
    assert r["rows"][0]["变更后厚度厘米"]==25
    assert "不得沿用" in r["summary"]


def test_per_km_cap_is_not_an_annualized_cost_cap():
    q = "每公里造价约12万元但有效期可达3到6年，每公里约8万元但有效期只有2到4年。"
    r=solve(q,"2030年度可用资金上限是每公里9万元。")
    assert [row["余量万元每公里"] for row in r["rows"]] == [-3,1]


def test_sequence_corrected_rate_by_ref_not_position():
    q = ("摘1、摘3每段连续封闭工期均为8天；可用施工窗口共17天。假设PCI年降幅分别为4分和3分，"
         "摘1绕行增加成本假设每天3万元、摘3绕行增加成本假设每天2万元。")
    r=solve(q,"摘3路段因交通增长，PCI年降幅调整为8分，摘1路段年降幅调整为2分。")
    assert [row["后段年降幅分"] for row in r["rows"]] == [8,2]
    assert "摘3先" in r["summary"]


def test_delay_extent_update_does_not_scale_monthly_lump_sum():
    q = "材料延迟到货需要额外等45天，插排工序调度费增加1万元，顺延窝工费每月2万元。"
    r=solve(q,"如果整体顺延，这850米都要往后推。")
    assert r["rows"][0]["顺延范围米"]==850 and r["rows"][0]["顺延试算万元"]==3
    assert "不按里程" in r["summary"]


def test_threshold_year_strict_inequality():
    rows = [dict(行号="摘9",年份=2030,RQI=90)]
    r=analyze_worksheet("假设年度恶化率约0.5，推算RQI降至88以下。",rows)
    assert r["rows"][0]["首次低于年份"]==2035


def test_project_update_and_annual_cap_are_independent_in_one_turn():
    result = solve(ROLLING, "G路段施工窗口改为2031年9至10月，2031年度预算改为80万元")
    assert result["complete"]
    g = next(x for x in result["rows"] if x["项目"] == "G")
    assert (g["预算万元"], g["当年到位万元"]) == (20, 80)


def test_negative_funding_is_not_read_as_positive():
    result = solve(ROLLING, "2031年度到位资金改为-90万元")
    assert not result["complete"] and not result["rows"]


def test_quantity_revision_cannot_change_denominator_silently():
    q = "甲路段铣刨，预算单价8元/㎡，计划面积200㎡。"
    for change in ("甲路段计划面积改为8延米", "甲路段预算单价改为5元/吨"):
        assert not solve(q, change)["rows"]


def test_later_duration_must_still_fit_active_window():
    updates = [RUSH, "2031年度到位资金改为80万元", "G路段工期调整为3个月"]
    result = solve(ROLLING, *updates)
    assert result["evidence"]["status"] == "unresolved"
    assert solve(ROLLING, *updates, "撤销上次修改")["complete"]


def test_stated_no_rush_fee_replaces_previous_premium():
    result = solve(ROLLING, RUSH, "G路段无赶工费")
    assert result["complete"]
    assert result["evidence"]["alternatives"][0]["costs"]["G"] == 20


def test_intervention_timeline_distinguishes_years_and_observation_count():
    q=("连续四年PCI从82降到70，年均衰变约3分。单元C当前PCI 60，单次投入约20万元、延缓衰变2年、恢复约6分；"
       "单元D当前PCI 50，单次投入约40万元、恢复约10分、有效期4年。均从2030年起可启动。年度可用预算上限50万元。")
    r=solve(q)
    assert r["rows"][1]["D介入年"] == 2031 and r["rows"][1]["D假设末年"] == 2034
    assert r["rows"][0]["C假设末年"] == 2031
    assert "3个间隔" in r["summary"] and "4分/年" in r["summary"]
    assert "D先行" in r["summary"] and "优先复核" in r["summary"]
    assert "D假设末年" not in solve(q.replace("有效期4年","期限未知"))["rows"][1]


def test_handover_missing_scope_without_inventing_segments():
    q = "共四段移交，核查PCI允许偏差±3。"
    r = solve(q,"A段基准日PCI为90，移交前目视预估PCI为87；B段基准日PCI为82，移交前目视预估PCI为77。")
    assert not r["complete"] and "缺2段" in r["summary"] and len(r["rows"])==2
    assert "复评" in r["rows"][1]["适用意见"] and "同口径" in r["rows"][0]["适用意见"]
    assert "缺4段" in solve(q)["summary"]


def test_labor_recommendation_depends_on_first_phase_and_missing_surface():
    q = "按路面类型审查，先沥青后水泥。单次审查周期为4个工作日，审查人力投入为3人；分阶段审查需2个工作日投入1人，需额外4个工作日投入2人。"
    rows = [dict(行号="摘1",路面="沥青",PQI=95)]
    r = analyze_worksheet(q,rows)
    assert "先完成" in r["summary"] and "阈值" in r["summary"]
    assert r["rows"][1]["首阶段人日"]==2 and "缺水泥" in r["summary"]
    assert "缺水泥" not in analyze_worksheet(q,rows+[dict(行号="摘2",路面="水泥")])["summary"]


def test_conflicts_per_project_do_not_promote_old_plan_to_new_price():
    q=("补充需求：A路段K1+100至K2+300，原计划铣刨加铺，计划实施时间2032年9月；"
       "B路段K3+100至K4+300，原计划基层补强，计划实施时间2032年10月。"
       "年度计划方案：A路段同桩号范围，铣刨加铺厚6cm，预算单价12元/㎡，计划面积100㎡；"
       "B路段同桩号范围，基层补强厚12cm，预算单价20元/㎡，计划面积70㎡。")
    r=solve(q,"B路段改为全段置换，厚度调整为21cm。")
    a,b=r["rows"]
    assert a["重叠长度米"]==1200 and a["计划月份"]=="2032年9月"
    assert "候选" in a["合并意见"] and "重核" in b["合并意见"]
    assert b["变更后价款元"] is None and "待核" in a["预算容量"]
    assert "重叠长度米" not in solve(q.replace("同桩号范围","范围待定"))["rows"][0]


def test_delay_recommendation_reverses_and_life_selection_does_not_waive_eligibility():
    q="材料延迟到货需要额外等45天，插排工序调度费增加1万元，顺延窝工费每月2万元。"
    assert solve(q)["rows"][0]["条件优选"]=="插排"
    assert solve(q,"调度费改为4万元")["rows"][0]["条件优选"]=="顺延"
    assert solve(q,"调度费改为3万元")["rows"][0]["条件优选"]=="费用相同"
    life="铣刨加铺每公里造价约12万元但有效期可达3到6年，预防性养护每公里约8万元但有效期只有2到4年。"
    assert "仅预防性养护" in solve(life,"资金上限是每公里9万元")["summary"]
    assert "均超限" in solve(life,"资金上限是每公里6万元")["summary"]


def test_handover_count_can_follow_end_station_but_does_not_manufacture_rows():
    r=solve("K21+900至K28+100六段路面移交，PCI允许偏差±4。")
    assert "缺6段" in r["summary"] and not r["rows"]
    assert "缺1段" not in solve("K21+900至K28+100段路面移交，PCI允许偏差±4。")["summary"]


def test_handover_summary_keeps_only_exception_and_tolerance():
    q="共三段移交，核查PCI允许偏差±3。"
    r=solve(q, "A段基准日PCI为90，移交前目视预估PCI为87；B段基准日PCI为82，移交前目视预估PCI为77；C段基准日PCI为85，移交前目视预估PCI为84。")
    assert "1段超差" in r["summary"] and "B" in r["summary"] and "3分" in r["summary"]
    assert "A差" not in r["summary"] and len(r["rows"])==3
