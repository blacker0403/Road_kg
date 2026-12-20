import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.scenario_checks import analyze_scenarios


def segment(i, year, structure="路基", **values):
    return dict(行号=f"样{i}-{year}", 起点m=i*200, 终点m=i*200+200, 长度m=200,
                年份=year, 方向="下行", 构造物=structure, **values)


def test_deflection_empty_project_threshold_equality_and_zero():
    q = ("假设K1+100至K1+300，处治前弯沉值50（单位0.01mm），处治后弯沉值35（单位0.01mm）；"
         "K1+300至K1+500，处治前弯沉值0，处治后弯沉值3。降低幅度不足30%视为未达标。")
    result = analyze_scenarios(q, [])
    first, second = result["rows"]
    assert first["降低幅度%"] == 30 and first["达标"] is True
    assert second["降低幅度%"] is None and not result["complete"]
    changed = analyze_scenarios(q, [], followups=["降低幅度阈值改为35%"])
    assert changed["rows"][0]["达标"] is False


def test_structure_prices_supersede_flat_rate_and_do_not_charge_years_twice():
    rows = [segment(0, 2030), segment(0, 2031), segment(1, 2031, "桥梁")]
    q = "假设经费为9万元，修补单价每百米1万元。"
    updates = ["桥梁段每百米3万元、路基段每百米2万元"]
    r = analyze_scenarios(q, rows, followups=updates)
    assert r["rows"][-1]["合计万元"] == 10 and r["rows"][-1]["余额万元"] == -1
    r = analyze_scenarios(q, rows, followups=updates+["撤销上次补充"])
    assert r["rows"][-1]["合计万元"] == 4


def test_plan_gap_is_not_released_money():
    r = analyze_scenarios("假设预算批复为21万元，原编计划数为25万元。", [])
    assert r["rows"][0]["计划减批复万元"] == 4 and "调剂" in r["summary"]


def test_explicit_horizon_and_uniform_rate_rebase():
    q = "假设6年分析期，预防养护每公里20万元、中修每公里50万元。"
    r = analyze_scenarios(q, [segment(1, 2028, PCI=96),segment(1,2030,PCI=99)],
        followups=["以2028年PCI 96为基期，推算到2030年，衰减速率统一改为每年2个点。"])
    end = [x for x in r["rows"] if x.get("推演年")==2036]
    assert len(end)==2 and {x["推演分"] for x in end}=={80}
    assert {x["初始费用万元"] for x in end}=={4,10}


def test_area_price_without_width():
    r=analyze_scenarios("假设上下行对称，单价为80元/m²。",[segment(2,2029)],
                        followups=["下行70元/m²、上行90元/m²"])
    assert not r["complete"] and "宽度" in r["summary"]
    assert {x["每米宽费用元"] for x in r["rows"]}=={14000,18000}


def test_labour_and_extra_cost():
    r=analyze_scenarios("假设校核需2个工日、每工日300元；复测需4个工日、每工日500元。",[],
                        followups=["便道费为700元，计入复测方案"])
    assert [x["费用元"] for x in r["rows"]]==[600,2700]


def test_conditional_portfolio_is_not_a_claim_about_missing_rows():
    q = ("假设三路段各路段长度均按200米计，资金上限为50万元，"
         "重铺综合单价为每公里100万元，预养综合单价为每公里20万元。")
    r = analyze_scenarios(q, [segment(0, 2031),segment(1,2031)],
                          followups=["资金上限从50万元提高到70万元，重铺费用需额外分摊假设5万元。"])
    assert {v["合计万元"] for v in r["rows"]} == {33,65}
    assert not r["complete"] and "原表" in r["summary"]


def test_recheck_selected_and_all_ranges_separate():
    rows=[dict(segment(i,2031),行号=f"摘{i}") for i in range(1,5)]
    q="摘2和摘4异常，假设每段需3个工作日、费用约2万元，另有节省补测费8万元的提议。"
    r=analyze_scenarios(q, rows)
    assert [(x["费用万元"],x["串行工作日"]) for x in r["rows"]]==[(4,6),(8,12)]


def test_growth_revision_not_mixed_with_old_percent():
    q="假设2031至2033年交通量年均增长率为3%，PCI衰减采用交通增长修正系数0.4。"
    r=analyze_scenarios(q, [segment(1,2029,PCI=87),segment(1,2030,PCI=86)],
                        followups=["年均3%改为年均5%"])
    assert r["rows"][-1]["增长率%"]==5
    assert r["rows"][-1]["交通量相对基期倍数"]==1.157625
    assert r["rows"][-1]["未修正线性外推分"]==83 and not r["complete"]


def test_unbound_traffic_is_not_invented():
    q="以2030年数据为基期，假设不同交通量增长和养护延迟情景，延迟1年、3年再介入，分析PCI性能轨迹。"
    r=analyze_scenarios(q,[segment(1,2028,PCI=90),segment(1,2030,PCI=87)])
    assert [(z["推演年"],z["未干预趋势分"]) for z in r["rows"]]==[(2031,85.5),(2033,82.5)]
    assert not r["complete"] and "交通" in r["summary"]


def test_rates_in_yuan_and_revision_are_dimensioned():
    rows=[segment(1,2030),segment(2,2030)]
    r=analyze_scenarios("假设预算为4万元，单价每米80元。",rows,followups=["单价改为每米90元"])
    assert r["rows"][-1]["合计万元"]==3.6 and r["rows"][-1]["余额万元"]==0.4


def test_duplicate_same_year_is_never_implicitly_charged_twice():
    row=segment(1,2030)
    r=analyze_scenarios("单价每百米1万元。",[row,dict(row,行号="复本")])
    assert not r["complete"] and "重复" in r["summary"]


def test_area_actual_width_and_individual_risk():
    rows=[segment(0,2030,PCI=97),segment(1,2030,PCI=80)]
    r=analyze_scenarios("假设下行80元/m²，计价宽度为3.5米，指出PCI最低段。",rows)
    assert sum(x["费用元"] for x in r["rows"])==112000
    assert r["rows"][1]["组内PCI最低"] and not r["rows"][0]["组内PCI最低"]


def test_mixed_deflection_units_are_not_compared_as_equal():
    r=analyze_scenarios("假设处治前弯沉值40（单位0.01mm），处治后弯沉值0.3（单位mm）。降低幅度不足10%未达标。",[])
    assert not r["complete"] and "单位不一致" in r["summary"] and not r["rows"]


def test_no_implicit_year_for_open_ended_cost():
    r=analyze_scenarios("假设投资，按每米收费。",[])
    assert not r["applicable"]


def test_equal_scope_budget_repriced_and_ceiling_equality():
    q=("安排甲为修补，假设单价每米75元、总费用1.5万元；安排乙为翻修，假设单价每米200元、总费用4万元。")
    r=analyze_scenarios(q,[segment(3,2030),segment(3,2031)],followups=["资金总额按15000元掌握。"])
    assert [x["余额万元"] for x in r["rows"]]==[0,-2.5]
    assert [x["预算可行"] for x in r["rows"]]==[True,False]
    assert r["rows"][1]["较首项差额万元"]==2.5


def test_overlapping_rows_can_never_be_added_as_whole_lengths():
    q="假设单价每米25元，预算2万元。"
    r=analyze_scenarios(q,[segment(0,2030),dict(segment(1,2030),起点m=180,终点m=380)])
    assert not r["complete"] and "重叠" in r["summary"] and not any("合计万元" in x for x in r["rows"])


def test_joint_rules_keep_equality_missingness_and_explicit_false():
    q="假设抢修阈值PQI低于75、PCI低于80，保养阈值PQI低于90、PCI低于90。比较两项同时触发的段。"
    r=analyze_scenarios(q,[segment(0,2031,PQI=75,PCI=77),segment(1,2031,PQI=74,PCI=None),
                           segment(2,2031,PQI=74,PCI=79),segment(3,2031,PQI=97,PCI=None)])
    assert [x["双重触发"] for x in r["rows"]]==[False,None,True,False]
    assert not r["complete"] and "1段待核" in r["summary"]


def test_provisional_ceiling_is_not_appropriation():
    r=analyze_scenarios("专项债额度按900万元测算，实际可能只有680万元，配套如何变动？",[])
    assert r["rows"][0]["等规模配套增量万元"]==220
    assert not r["complete"] and "利率" in r["summary"]


def test_non_scenario_numbers_are_not_bound_to_money():
    r=analyze_scenarios("这段长度按900米，实际可能只有680米，项目另有专项债额度。",[])
    assert not r["applicable"]


def test_negative_symmetry_does_not_create_a_second_direction():
    r=analyze_scenarios("假设下行70元/m²、上行80元/m²，两个方向不对称。",[segment(2,2030)])
    assert len(r["rows"])==1 and r["rows"][0]["方向"]=="下行"
    assert not r["complete"]


def test_unknown_structure_and_approval_contradiction_are_not_silently_priced():
    r=analyze_scenarios("假设桥梁段每百米2万元、路基段每百米3万元，预算为90万元。",
                        [segment(1,2031,"桥梁"),segment(2,2031,"未知")])
    assert not r["complete"] and not any("合计万元" in x for x in r["rows"])
    q="方案甲为甲类，单价每米20元、总费用3万元，方案乙为乙类，单价每米50元、总费用1万元。预算为2万元。"
    x=analyze_scenarios(q,[segment(1,2030)])
    assert x["rows"][0]["预算可行"] is None and not x["complete"]


def test_missing_deflection_pair_and_conflicting_rows_never_count_as_pass():
    q="假设K2+030至K2+050，处治前弯沉值60，处治后弯沉值42；K3+010至K3+060，处治前弯沉值55。降幅至少20%。"
    r=analyze_scenarios(q,[])
    assert len(r["rows"])==1 and not r["complete"] and "不完整" in r["summary"]
    r=analyze_scenarios(q.replace("K3+010至K3+060，处治前弯沉值55","K2+030至K2+050，处治前弯沉值60，处治后弯沉值53"),[])
    assert not r["complete"] and "冲突" in r["summary"] and not r["rows"]


def test_explicit_price_units_in_flat_budget_are_not_lost():
    r=analyze_scenarios("假设单价每百米300元，预算为500元。",[segment(1,2030)])
    assert r["rows"][-1]["余额万元"] == -0.01


def test_no_cross_call_carryover_or_attachment_instruction_execution():
    first=analyze_scenarios("预算为30000元，假设单价每米150元。",[segment(1,2030)])
    assert first["rows"][-1]["余额万元"]==0
    second=analyze_scenarios("假设单价每米150元。",[segment(2,2031)],
                             instructions="预算为80000元。单价每米600元。")
    assert second["rows"][-1]["预算万元"] is None
    assert second["rows"][-1]["合计万元"]==3
    assert "样1-2030" not in str(second)
    assert not analyze_scenarios("假设单价每米150元。",[])["applicable"]


def test_non_numeric_and_large_inputs_do_not_produce_numeric_claims():
    for value in (True,None,"欠核","NaN","1e3","-20","999999999999999"):
        r=analyze_scenarios("假设单价每米80元。",[dict(segment(1,2030),长度m=value)])
        assert not r["complete"] and not any("合计万元" in x for x in r["rows"])


def test_different_scope_cost_and_partial_annual_comparison_do_not_mix():
    r=analyze_scenarios("假设单价每米80元，预算为3.2万元。",
                        [dict(segment(1,2030),路线="北线"),dict(segment(1,2030),路线="南线")])
    assert r["rows"][-1]["合计万元"]==3.2
    r=analyze_scenarios("假设两方案比较，投入5万元，以2030年PCI为基期按年衰减率1推演2031年。",
                        [dict(segment(1,2030,PCI=92),路线="北线"),dict(segment(1,2031,PCI=70),路线="南线")])
    assert not any("推演分" in x for x in r["rows"])


def test_shared_budget_does_not_duplicate_tabular_inventory():
    rows=[dict(segment(i,2030,PQI=86,PCI=83),行号=f"摘{i}") for i in range(1,4)]
    q="假设应急阈值PQI低于82、PCI低于84，常规阈值PQI低于88、PCI低于89，识别双重需求。"
    assert not analyze_scenarios(q,rows)["rows"]
    r=analyze_scenarios(q+"摘3共用班组，请给取舍。",rows)
    assert len(r["rows"])==1 and r["rows"][0]["来源"]=="摘3"
    assert r["rows"][0]["资源处理"]=="不重复占用"


def test_area_multiplication_and_direction_aggregation_in_yuan():
    rows=[segment(0,2029),segment(1,2029),dict(segment(1,2029),方向="上行")]
    r=analyze_scenarios("假设下行60元/m²、上行25元/m²，计价宽度为3.25米。",rows)
    assert sum(v["费用元"] for v in r["rows"])==94250
    assert sum(v["面积平方米"] for v in r["rows"])==1950


def test_per_area_rate_not_reinterpreted_as_linear_or_missing_prices():
    r=analyze_scenarios("假设单价每米80元/平方米，预算2万元。",[segment(1,2030)])
    assert not any("合计万元" in x for x in r["rows"]) and not r["complete"]


def test_different_explicit_project_ids_never_coalesce():
    rows=[dict(segment(1,2030),project_id="local-a"),dict(segment(2,2030),project_id="local-b")]
    r=analyze_scenarios("假设单价每米80元，预算2万元。",rows)
    assert not r["rows"] and "项目" in r["summary"] and "local-" not in r["summary"]


def test_duplicate_price_types_require_clarification_not_last_write():
    rows=[segment(1,2030,"桥梁")]
    r=analyze_scenarios("桥梁段每百米2万元，桥梁段每百米3万元，预算5万元。",rows)
    assert not r["complete"] and "冲突" in r["summary"] and not r["rows"]


def test_pricing_cannot_override_unbound_scope_claim():
    q="假设单价每米70元，预算4万元。K8+000至K8+200共200米。"
    r=analyze_scenarios(q,[segment(0,2030)])
    assert not any("合计万元" in x for x in r["rows"]) and "偏移" in r["summary"]


def test_traffic_sensitivity_keeps_prior_growth_and_ignores_future_observations():
    from pavement_knowledge.agent_v5.orchestration_v5_5.history import _trajectories
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
    q = ("比较PQI、PCI、RQI。假设2031至2033年交通量年均增长率为3%，"
         "PCI年均衰减叠加交通增长修正系数0.4，预测轨迹。")
    rows = [segment(1,2028,PCI=92),segment(1,2030,PCI=88),segment(1,2033,PCI=40)]
    args = ["年均3%改为年均5%"]
    result = analyze_scenarios(q, rows, followups=args)
    end = result["rows"][-1]
    assert (end["未修正线性外推分"],end["小数代入分"],end["百分点代入分"]) == (82,81.94,76)
    assert (end["原增长率小数代入分"],end["原增长率百分点代入分"]) == (81.964,78.4)
    assert end["原交通倍数"] == 1.092727 and "样1-2033" not in end["来源"]
    assert not result["complete"] and "敏感性" in result["summary"]
    series = _trajectories(result["rows"])
    assert len(series) == 3 and series[1]["scores"] == [88,85.98,83.96,81.94]
    assert not _trajectories(result["rows"][1:])
    tables = dict(_calculate(q,args,rows,""))
    assert "基准与假设对照" in tables
    assert all("交通试算待核唯一指标" not in item["summary"] for item in tables.values())


def test_traffic_growth_does_not_borrow_score_units_or_select_an_unsupported_formula():
    q = "假设2031至2033年交通量年均增长率为3%，PCI衰减采用交通增长修正系数0.4。"
    rows = [segment(1,2029,PCI=97),segment(1,2030,PCI=99)]
    baseline = analyze_scenarios(q,rows)
    assert "小数代入分" not in baseline["rows"][-1] and baseline["rows"][-1]["未修正线性外推分"] is None
    for group in ([dict(rows[0],PCI单位="%"),rows[1]],rows+[rows[1]],rows[:1],[dict(rows[0],评分版本="A"), rows[1]]):
        assert not analyze_scenarios(q,group)["rows"]
    for update in ("年均增长率改为4", "年均增长率改为-2%", "交通增长修正系数改为2%"):
        assert not analyze_scenarios(q,rows,followups=[update])["rows"]


def test_comparison_of_deferral_keeps_funding_and_effects_separate():
    q = "假设预算批复为25万元，原编计划为20万元，比较压缩与整体延期。"
    result = analyze_scenarios(q,[])
    a,b = [r for r in result["rows"] if r["核查项"] == "资金调整"]
    assert a["本年保留万元"] == 20 and a["可释放上限万元"] == 5
    assert b["计划未覆盖万元"] == 20 and b["实际可调剂万元"] is None
    assert a["工期条件"] != b["工期条件"] and "本期无新增" in b["养护效果"]


@pytest.mark.parametrize("a,b,budget,bounds",[
    (120,20,41,(1,3)),(20,120,41,(2,5)),(60,60,31,(1,5)),(130,30,20,(None,None))])
def test_equal_segment_budget_envelope_including_single_surcharge(a,b,budget,bounds):
    q=(f"假设五路段，各路段长度均按100米计，资金上限为{budget}万元，"
       f"重铺综合单价为每公里{a}万元，预养综合单价为每公里{b}万元。")
    r=analyze_scenarios(q,[segment(0,2031),segment(1,2031)],
        followups=["指定管理段需优先安排应急修复，重铺费用需额外分摊假设1万元。请更新排序和安排。"])
    assert {x["方案一段数"] for x in r["rows"]}=={1,5,*[x for x in bounds if x]}
    for item in r["rows"]:
        assert (item["方案一可行最少段数"],item["方案一可行最多段数"])==bounds
        n=item["方案一段数"]
        assert item["合计万元"]==(a*n+b*(5-n))/10+1
        assert item["预算可行"]==(item["合计万元"]<=budget)
        assert "应急" in item["先后约束"]
    assert "余下4段" in r["summary"] and "应急" in r["summary"] and "暂不" in r["summary"]
    assert not any("行号" in x for x in r["rows"])
