"""Synthetic observations only. Each case checks the delivered values and scope."""
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def obs(i, value=75, **changes):
    return {"年份": 2022, "路线": "X", "方向": "上行", "车道": "A", "起点m": i*80,
            "终点m": (i+1)*80, "长度m": 80, "行号": str(i), "PCI": value, "PQI": 80, **changes}


def test_median_uses_valid_records_only_per_year_and_direction():
    rows = [obs(0, 0), obs(1, "-"), obs(2, 90), obs(3, 20, 方向="下行"), obs(4, 99, 年份=2023)]
    result = analyze_table("逐年分方向统计", rows, instructions="附带统计要求\nPCI中位数和有效记录数，检测长度按公里")
    assert [(g["PCI中位数"],g["PCI有效数"]) for g in result["rows"]] == [(45,2),(20,1),(99,1)]
    assert result["evidence"]["statistics"][0]["PCI中位数"] == 45
    assert not analyze_table("求PCI中位数", [obs(1,None)])["complete"]


def test_length_mean_and_explicit_counts_without_mean():
    rows = [obs(0),obs(1,终点m=200,长度m=120),obs(3,长度m="-"),obs(4,路线="Y")]
    groups = analyze_table("按路线分组，求路段长度的算术平均，单位米",rows)["rows"]
    assert [(g["路线"],g["长度均值m"],g["长度有效数"]) for g in groups] == [("X",100,2),("Y",80,1)]
    g = analyze_table("按年度和路线统计PCI有值和缺测条数，不计算均值",rows)["rows"][0]
    assert (g["PCI有效数"],g["PCI缺测数"]) == (3,0) and "PCI均值" not in g


def test_group_mean_selection_does_not_round_first_or_use_nonmatching_length():
    rows = [obs(0,80),obs(1,80.001),obs(2,None),obs(3,50,年份=2023)]
    r = analyze_table("计算PCI年度均值，筛选低于该均值的段落，统计累计长度", rows)
    groups = [g for g in r["rows"] if g["类型"]=="分组统计"]
    assert [(g["PCI有效数"],g["命中数"],g["命中长度m"]) for g in groups] == [(2,1,80),(1,0,0)]
    assert [g["行号"] for g in r["rows"] if g["类型"]=="逐行核查"] == ["0"]
    assert "80.0005" in r["summary"]


def test_cross_field_predicate_compares_one_row_not_all_values():
    rows = [obs(0),obs(1,80),obs(2,90),obs(3,None)]
    result = analyze_table("逐行检查并挑出PCI低于PQI的记录", rows)
    assert [(g["行号"],g["PCI-PQI"]) for g in result["rows"]] == [("0",-5)]
    assert not analyze_table("筛出PCI高于PQI的记录", [obs(1,95,PCI单位="分",PQI单位="米")])["complete"]


def test_conjunctive_predicates_and_undefined_threshold():
    rows = [obs(0,45,PQI=56),obs(1,45,PQI=91),obs(2,None,PQI=70)]
    r = analyze_table("筛选PCI低于50且PQI不超过70的清单",rows)
    assert [g["行号"] for g in r["rows"]] == ["0"]
    r = analyze_table("筛选PCI低于该阈值的记录",rows)
    assert not r["complete"] and "阈值" in str(r["warnings"])
    assert all(g.get("筛选结论")=="阈值待核" for g in r["rows"])
    assert [g["行号"] for g in analyze_table("筛选PCI低于该阈值的记录\n阈值设为46分",rows)["rows"]] == ["0","1"]


def test_grade_only_and_signoff_do_not_use_score_as_substitute():
    rows = [obs(0,原表PQI等级="良"),obs(1,原表PQI等级="空白"),obs(2,原表PQI等级="优")]
    r = analyze_table("仅按原表PQI等级为良筛选，列出桩号",rows)
    assert [g["行号"] for g in r["rows"]] == ["0"]
    r = analyze_table("逐条检查原表PQI等级栏，区分已填和未填",rows)
    assert [g["原表PQI等级填报"] for g in r["rows"]] == ["已填","未填","已填"]
    assert "已填2条" in r["summary"] and "未填1条" in r["summary"]
    r = analyze_table("逐条核PCI与PQI空白及签认记录是否齐备", [obs(0,None)])
    assert "签认" in r["rows"][0]["签认核查"] and "PQI" in r["rows"][0]["有值待核签认"]


def test_plain_geometry_gradient_and_merged_chains():
    rows = [obs(0),obs(1,60),obs(3,65)]
    r = analyze_table("逐行核查相邻单元是否衔接及方向车道年份是否一致", rows)
    assert r["applicable"] and r["rows"][2]["与前段间距m"] == 80
    assert r["rows"][1]["分组属性核查"]=="一致"
    r = analyze_table("按PCI梯度变化核分段", rows)
    assert r["rows"][1]["PCI相邻差"]==-15 and r["rows"][2]["PCI相邻差"] is None
    r = analyze_table("把相邻段合并成连续路段并算总长度",rows)
    assert [(g["行号"],g["桩差m"]) for g in r["rows"] if g["类型"]=="连续记录范围"] == [("0、1",160),("3",80)]


def test_declared_scenario_coverage_is_not_an_observed_gap():
    q = ("比较两种取样方案的覆盖缺口与补测。方案甲覆盖K0+000至K0+050，方案乙覆盖K0+025至K0+080。"
         "补测单价每米12元，补测窗口共9天，每段需3天。")
    r = analyze_table(q, [obs(0),obs(0,年份=2023)],bound_scope=True)
    gaps = [g for g in r["rows"] if g["类型"]=="假设覆盖缺口"]
    assert [(g["方案"],g["起点m"],g["终点m"],g["补测费元"]) for g in gaps] == [("甲",50,80,360),("乙",0,25,300)]
    assert "重叠25米" in r["summary"] and "3天" in r["summary"]


def test_repeat_screen_preserves_attached_statistic():
    rows = [obs(0),obs(0,年份=2023),obs(1,年份=2023),obs(0,方向="下行")]
    r = analyze_table("筛出同桩同向重复检测记录，比对温度、车速、标定条件",rows,
                      instructions="附带统计要求\nPCI等权均值及有效记录数")
    pairs = [g for g in r["rows"] if g["类型"]=="重复检测候选"]
    assert len(pairs)==1 and "温度" in pairs[0]["待核条件"]
    assert any(g.get("PCI均值")==75 for g in r["rows"])


def test_region_difference_is_a_candidate_not_a_confirmed_repeat():
    rows = [obs(0, 地区="甲"),obs(0, 年份=2024,地区="乙"),obs(0,管理段="另段",年份=2024,地区="甲")]
    result = analyze_table("筛选同向重复检测的记录并核标定条件", rows)
    groups = [g for g in result["rows"] if g["类型"]=="重复检测候选"]
    assert len(groups)==1 and groups[0]["地区对照"]=="甲、乙"
    assert "地区" in groups[0]["待核条件"]


def test_temporal_adjacent_is_not_spatial_and_no_false_selection_for_missing_counts():
    rows = [obs(0),obs(0,72,年份=2023)]
    r = analyze_table("相邻年度PCI变化趋势", rows)
    assert r["complete"] and r["rows"][-1]["PCI变化"]==-3
    r = analyze_table("按年列出PCI有值和缺测条数，不计算均值",rows)
    assert "筛选命中" not in r["summary"] and r["rows"][0]["PCI缺测数"]==0


def test_numeric_policies_are_evaluated_independently_and_not_applied_to_prose():
    rows = [obs(0,56,PQI=61),obs(1,40,PQI=31),obs(2,80,PQI=71)]
    r = analyze_table("给出双重需求清单，应急阈值PQI低于40、PCI低于50，常规阈值PQI低于65、PCI低于60",rows)
    assert [(g["应急判定"],g["常规判定"]) for g in r["rows"]]==[("不满足","满足"),("满足","满足"),("不满足","不满足")]
    assert "同时满足1条" in r["summary"]
    assert len(analyze_table("PCI低于70是理论例子。请逐条列出原值，不筛选",rows)["rows"])==3


def test_grade_only_does_not_require_score_and_threshold_does_not_assume_zero():
    rows = [obs(0,原表PQI等级="中")]
    rows[0].pop("PQI")
    r = analyze_table("仅按原表PQI等级为中筛选",rows)
    assert r["complete"] and "PQI" not in r["rows"][0]
    r = analyze_table("筛选PCI低于PQI的路段", [obs(0,None),obs(1,PQI=None)])
    assert not r["complete"] and not r["rows"]


def test_missing_and_grade_counts_preserve_denominators_and_empty_fields():
    rows = [obs(0,None,原表PQI等级="良"),obs(1,80,原表PQI等级="中")]
    r = analyze_table("统计PCI有值和缺测的记录条数，按年列出",rows)
    assert "筛选命中" not in r["summary"] and r["rows"][0]["PCI缺测数"]==1
    result = analyze_table("按原表PQI等级为良筛选并统计长度",rows)
    assert result["rows"][-1]["长度m"]==80
    result = analyze_table("筛选PCI和PQI均低于78的路段",[obs(0,20),obs(1,20,PQI=50)])
    assert [g["行号"] for g in result["rows"]]==["1"]


def test_only_explicit_comparison_fields_trigger_numeric_filter():
    r = analyze_table("筛出PCI低于60的单元，另列PQI和RQI", [obs(0,56,RQI=95),obs(1,99,RQI=20)])
    assert [g["行号"] for g in r["rows"]]==["0"]
    r = analyze_table("筛出PCI低于80或PQI低于75的单元", [obs(0,45),obs(1,95,PQI=64),obs(2,99)])
    assert [g["行号"] for g in r["rows"]]==["0","1"]


def test_single_trajectory_reports_steady_decline_and_isolated_change():
    rows = [obs(0,pci,年份=year,PQI=score) for year,pci,score in
            [(2020,89,78),(2021,89,76),(2022,87,74)]]
    r = analyze_table("核对PQI、PCI历年趋势，判断是否持续劣化或检测偏差",rows)
    assert "PQI连续下降" in r["summary"] and "PCI仅一次下降" in r["summary"]
    assert "偏差" in r["summary"]
