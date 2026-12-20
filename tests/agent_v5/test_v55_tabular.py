import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def sample(**changes):
    return dict({"路线": "私有线", "年份": 2024, "方向": "上行", "车道": "A", "起点m": 0,
                 "终点m": 100, "长度m": 100, "PCI": 0, "PQI": 5, "行号": "甲", "路面": "水泥"}, **changes)


def test_statistics_isolation_and_denominators():
    rows = [sample(), sample(行号="乙", 起点m=100, 终点m=400, 长度m=300, PCI="80"),
            sample(行号="丙", 起点m=400, 终点m=500, PCI="-"), sample(年份=2025, PCI=99), sample(方向="下行")]
    r = analyze_table("按年比较方案", rows, instructions="委托附带统计要求（逐年分别列出）\nPCI，按检测长度加权的均值和有效长度。按方向分别，检测长度按公里列报。")
    assert r["complete"] and len(r["rows"]) == 3
    g = next(g for g in r["rows"] if g["记录数"] == 3)
    assert (g["PCI加权均值"], g["PCI有效长度km"], g["PCI有效数"]) == (60, .4, 2)
    assert "私有线" not in json.dumps(r["evidence"], ensure_ascii=False)
    assert "甲" not in str(r["evidence"])


def test_missing_and_equal_mean():
    rows = [sample(), sample(PCI="空白", 行号="乙", 起点m=100, 终点m=200)]
    r = analyze_table("逐段列出PCI并计算算术平均值及缺测占比", rows)
    assert r["rows"][-1]["PCI均值"] == 0
    assert r["rows"][-1]["PCI缺测占比%"] == 50
    assert analyze_table("筛出PCI或PQI为空的行", rows)["rows"][0]["行号"] == "乙"


def test_difference_and_strict_condition():
    rows = [sample(), sample(PCI=15), sample(PCI=16, 行号="乙")]
    r = analyze_table("列出PCI与PQI差值超过10的桩号", rows)
    assert len(r["rows"]) == 1 and r["rows"][0]["PCI-PQI"] == 11
    assert not analyze_table("列出PCI或PQI低于0的行", rows)["rows"]


def test_year_change_separates_lanes_and_gaps():
    rows = [sample(年份=2024, PCI=15), sample(年份=2022, PCI=20), sample(车道="B", 年份=2023, PCI=70)]
    r = analyze_table("跨年度PCI变化幅度", rows)
    assert [g["PCI变化"] for g in r["rows"] if g.get("PCI变化") is not None] == [-5]
    assert "间隔2年" in str(r["rows"])


def test_raw_and_adjacency():
    r = analyze_table("逐段列出横缝密度原始数值及相邻段差值", [
        sample(横缝原列="2.138"), sample(行号="乙", 起点m=100, 终点m=200, 横缝原列="0")])
    assert r["rows"][-1]["横缝原列相邻差"] == -2.138


def test_aliases_and_filters():
    rows = [dict(year="2023", route_id="X", direction="上行", start_km=0, end_km=.4, length_km=.4, pci=80)]
    r = analyze_table("按年度和路线汇总长度", rows, filters={"years": [2023], "start_m": 100})
    assert r["rows"][0]["长度m"] == 400
    assert not analyze_table("列出PCI", rows, filters={"route_id": "Y"})["rows"]
    assert not analyze_table("列出PCI", rows, filters={"bogus": "1"})["complete"]


@pytest.mark.parametrize("value", ["空白", "-", None, "nan", "inf", "无效"])
def test_invalid_weight(value):
    r = analyze_table("PCI按长度加权均值", [sample(长度m=value)])
    assert r["rows"][0]["PCI加权均值"] is None and not r["complete"]


def test_conflict_and_no_evidence():
    r = analyze_table("核对起点重复和冲突", [sample(), sample(PCI=90, 行号="乙")])
    assert all("冲突" in row["核查"] for row in r["rows"])
    assert not analyze_table("列出RQI", [sample()])["complete"]
    assert not analyze_table("你好", [sample()])["applicable"]


def test_threshold_binds_to_requested_fields_instead_of_intro():
    rows = [sample(PCI=100, RQI=2, PBI=100), sample(PCI=100, RQI=3, PBI=76, 行号="丙")]
    r = analyze_table("含PCI、RQI、PBI，列出PCI或PBI低于100的桩号清单", rows)
    assert [g["行号"] for g in r["rows"]] == ["丙"]


def test_missing_list_is_not_grouped():
    rows = [sample(PQI=None), sample(PQI=5)]
    r = analyze_table("按统计口径仅摘录缺测项，列出PQI为空的行", rows)
    assert len(r["rows"]) == 1 and r["rows"][0]["行号"] == "甲"


def test_whole_group_count_across_years():
    rows = [sample(PCI="-"), sample(年份=2025)]
    r = analyze_table("列出各段PCI值，并统计缺测条数占该组总条数的百分比", rows)
    assert r["rows"][-1]["PCI缺测占比%"] == 50
    assert "50" in r["summary"]


def test_group_shares_and_raw_units():
    rows = [sample(路面="水泥"), sample(路面="沥青", 长度m=300)]
    r = analyze_table("按路面类型分组，合计长度及占比", rows)
    assert sorted(g["长度占比%"] for g in r["rows"]) == [25, 75]
    assert not analyze_table("逐条核实PCI单位是否统一", rows)["complete"]


def test_temporal_conflicts_are_not_collapsed():
    rows = [sample(PCI口径="原始"), sample(年份=2025, PCI口径="重算", PCI=7)]
    r = analyze_table("逐年PCI变化", rows)
    assert not r["complete"] and not any("PCI变化" in g for g in r["rows"])


def test_bridge_reference_and_rounding():
    r = analyze_table("列出桥梁与路基各段PCI差值", [sample(构造物="桥梁", PCI=91.1), sample(构造物="路基", PCI=89.7)])
    assert r["rows"][0]["PCI差值"] == 1.4


def test_group_level_evidence_is_bounded():
    rows = [sample(路线=f"机密项目{i}", 行号=f"隐私{i}", 电话="13912345678") for i in range(30)]
    r = analyze_table("按路线汇总长度和PCI均值", rows)
    evidence = json.dumps(r["evidence"], ensure_ascii=False)
    assert len(r["rows"]) == 30 and len(r["evidence"]["statistics"]) == 12
    assert all(s not in evidence for s in ("隐私", "机密", "电话", "13912345678"))


def test_unknown_unit_and_missing_direction():
    r = analyze_table("按方向汇总长度", [{"路线": "A", "长度": 8}])
    assert not r["complete"] and r["rows"][0]["长度m"] is None
    assert any("方向" in w for w in r["warnings"])


def test_non_measurement_and_zero_have_distinct_provenance():
    r = analyze_table("逐条查PCI", [sample(PCI="未检测"), sample(PCI="-"), sample(PCI=0)])
    assert [row.get("PCI原始状态") for row in r["rows"]] == ["未检测", "短横线", None]


def test_query_scope_and_missing_or_noncomparable_data():
    rows = [sample(年份=2024), sample(年份=2025, 方向="下行"), sample(年份=2025, 方向="上行", PCI=70)]
    r = analyze_table("仅查2025年上行的PCI", rows)
    assert len(r["rows"]) == 1 and r["rows"][0]["PCI"] == 70
    assert not analyze_table("仅查2026年上行的PCI", rows)["rows"]


def test_preserve_explicit_order_of_subtraction():
    r = analyze_table("含PCI、PQI、RQI，逐行计算差值（PQI减PCI）", [sample()])
    assert r["rows"][0]["PQI-PCI"] == 5


def test_metadata_is_not_unknown_metric_data():
    r = analyze_table("列出弯沉原始值及桩号", [sample()])
    assert not r["complete"]
    assert "弯沉" in "".join(r["warnings"])


def test_competing_duplicate_evidence_not_used_to_form_year_delta():
    r = analyze_table("列出PCI年度变化", [sample(), sample(PCI=7), sample(年份=2025)])
    assert not r["complete"] and all(row.get("PCI变化") is None for row in r["rows"])


def test_mean_records_count_duplicates_and_note_it():
    rows = [sample(), sample(行号="乙", PCI=10)]
    r = analyze_table("按原始记录等权计算PCI均值", rows)
    assert r["rows"][0]["PCI均值"] == 5
    assert r["rows"][0]["同区间多记录数"] == 2


def test_do_not_conflate_score_and_distress_or_scale():
    r = analyze_table("逐段查弯沉、RD与RDI原值", [sample(弯沉原列=3, RD原列=2.1, RDI=88)])
    assert r["rows"][0]["弯沉原列"] == 3
    assert r["rows"][0]["RD原列"] == 2.1
    assert r["rows"][0]["RDI"] == 88


def test_evidence_contains_no_project_identifiers_and_supports_comparison():
    rows = [sample(年份=2024, PCI=71, 行号="私有-2024"), sample(年份=2022, PCI=80, 行号="私有-2022")]
    evidence = analyze_table("按年比较PCI变化", rows)["evidence"]
    stats = evidence["metrics"]["PCI"]
    assert (stats["min"], stats["max"], stats["mean"]) == (71, 80, 75.5)
    assert stats["min_index"] == 1 and stats["max_index"] == 2
    assert evidence["trend"]["PCI"]["annual_change"] == -4.5
    assert "私有" not in str(evidence) and "上行" not in str(evidence)


def test_year_direction_scope_and_ignore_future_budget():
    rows = [sample(年份=2023), sample(年份=2024), sample(年份=2023, 方向="下行")]
    r = analyze_table("只看 2023 年、只算上行，比较2027年计划", rows, instructions="委托附带统计要求\nPCI，按记录等权的均值和有效记录数。")
    assert r["evidence"]["matched"] == 1 and r["rows"][0]["年份"] == 2023
    assert r["evidence"]["statistics"][0]["year"] == 2023
    assert r["evidence"]["statistics"][0]["direction_code"] == "D1"
    r = analyze_table("开展2027年养护预算计划，按方向统计PCI均值", rows)
    assert r["evidence"]["matched"] == 3


def test_multi_year_range_and_lane():
    rows = [sample(年份=year, 车道=lane) for year in range(2021, 2026) for lane in "AB"]
    r = analyze_table("只查2022至2024年，限B车道，列出PCI", rows)
    assert len(r["rows"]) == 3 and {g["车道"] for g in r["rows"]} == {"B"}


def test_filters_intersect_and_cannot_expand_authorized_range():
    r = analyze_table("只算上行，汇总长度", [sample(), sample(方向="下行")], filters={"direction":"下行"})
    assert not r["rows"] and not r["complete"]


def test_mixed_lane_scope_and_inconsistent_lengths_do_not_look_complete():
    rows = [sample(车道=""), sample(车道="A", 长度m=300)]
    r = analyze_table("逐年按方向计算PCI加权均值", rows)
    assert not r["complete"] and any("车道" in w for w in r["warnings"])
    assert any("桩差" in w for w in r["warnings"])


def test_partial_length_share_has_a_visible_denominator():
    rows = [sample(长度m=100), sample(路面="沥青", 长度m="")]
    r = analyze_table("按路面类型汇总长度和占比", rows)
    assert not r["complete"]
    assert all(g["长度分母m"] == 100 for g in r["rows"])
    assert next(g for g in r["rows"] if g["路面"] == "沥青")["长度占比%"] is None


def test_trend_does_not_pool_different_segments():
    rows = [sample(年份=2023), sample(年份=2024, 起点m=100, 终点m=200)]
    assert not analyze_table("比较PCI变化", rows)["evidence"].get("trend")


def test_narrative_amount_and_prediction_year_are_not_scope():
    rows = [sample(年份=2022), sample(年份=2023)]
    r = analyze_table("预算上限2025万元，只看2028年养护规划，用PCI均值研判", rows)
    assert r["evidence"]["matched"] == 2


def test_decimal_rounding_and_length_weight_denominator_no_false_zero():
    r = analyze_table("PCI按检测长度加权均值，长度按公里列报", [
        sample(PCI=2.67, 长度m=1, 终点m=1), sample(PCI=2.68, 长度m=1, 起点m=1, 终点m=2)])
    g = r["rows"][0]
    assert g["PCI加权均值"] == 2.68 and g["PCI有效长度km"] == 0.002


def test_report_implicit_units_only_when_explicitly_declared():
    rows = [{"起点桩号":"K2+000", "终点桩号":"K2+400", "长度":"0.4", "长度单位":"公里", "PCI":"0"}]
    r = analyze_table("逐条列出桩号和PCI", rows)
    assert (r["rows"][0]["起点m"], r["rows"][0]["终点m"], r["rows"][0]["长度m"]) == (2000, 2400, 400)


def test_original_metric_units_do_not_mix():
    rows = [sample(IRI原列=2, IRI单位="m/km"), sample(IRI原列=3, IRI单位="mm/m")]
    r = analyze_table("按记录等权算IRI均值", rows)
    assert len(r["rows"]) == 2 and not r["complete"]
    assert "mm/m" not in str(r["evidence"])


def test_no_unknown_consumer_supplied_fields():
    rows = [{"name":"private", "evaluated_name": "secret"}]
    r = analyze_table("按年份汇总长度", rows)
    assert not r["complete"] and "secret" not in str(r)


def test_strict_scope_not_reopened_by_invalid_shape():
    rows = [sample()]
    for f in ({"years": []}, {"route_ids": []}, {"start_m": 200, "end_m": 100}):
        assert not analyze_table("列出PCI", rows, filters=f)["rows"]


def test_annual_and_directional_views_do_not_double_count():
    rows = [sample(方向="上行", PCI=10), sample(方向="下行", PCI=40)]
    note = "按各年所有方向的原始评定记录分别处理。不同方向分别登记，不按桩号合并。\n委托附带统计要求（逐年分别列出）\nPCI，按记录等权的均值和有效记录数。"
    r = analyze_table("汇总", rows, instructions=note)
    assert len(r["rows"]) == 3
    annual = next(g for g in r["rows"] if g["类型"] == "年度汇总")
    assert annual["PCI均值"] == 25 and annual["PCI有效数"] == 2
    assert "年度汇总" in r["summary"] and "不可相加" in r["summary"]
    assert any(s["scope"] == "annual" for s in r["evidence"]["statistics"])


def test_no_annual_when_directions_cannot_be_pooled_or_one_direction():
    rows = [sample(方向="上行", PCI=10), sample(方向="下行", PCI=40)]
    for data, suffix in [(rows, "禁止合并方向"), (rows[:1], "")]:
        r = analyze_table("各年所有方向分别计算PCI均值。" + suffix, data)
        assert len(r["rows"]) == len(data)


def test_breaks_and_overlap_are_explicit():
    rows = [sample(), sample(起点m=120, 终点m=220), sample(起点m=210, 终点m=300)]
    r = analyze_table("校核桩号连续性及长度闭合", rows)
    assert r["rows"][1]["衔接"] == "断开" and r["rows"][2]["衔接"] == "重叠"
    assert "断开1" in r["summary"] and "重叠1" in r["summary"]


def test_direction_overlap_is_not_duplicate_measurement():
    r = analyze_table("核对同一起点重复及指标冲突", [sample(), sample(方向="下行", PCI=93)])
    assert "方向" in r["rows"][0]["同起点差异"] and "PCI" in r["rows"][0]["同起点差异"]
    assert "同区间冲突" not in r["rows"][0]["核查"]


def test_explicitly_missing_surface_has_no_invented_average():
    r = analyze_table("只有水泥路面，没有沥青路面，按路面类型统计PCI算术均值", [sample()])
    assert "沥青" in r["summary"] and "无记录" in r["summary"]


def test_missing_geometry_is_not_zero_errors_or_complete():
    r = analyze_table("逐条核对桩号连续性及长度闭合", [{"行号": "一", "方向": "上行"}])
    assert not r["complete"] and "无法核对" in r["summary"]


def test_descending_chainage_and_gap():
    rows = [sample(起点m=300, 终点m=200), sample(起点m=200, 终点m=100)]
    r = analyze_table("检查桩号连续性和长度闭合", rows)
    assert "连续" in [row.get("衔接") for row in r["rows"]]
    assert all(row["长度闭合差m"] == 0 for row in r["rows"])


def test_unknown_annual_pair_and_surface_change():
    rows = [sample(), sample(年份=2025, 路面="沥青")]
    r = analyze_table("检查PCI跨年变化", rows)
    assert not r["complete"] and not r["evidence"].get("trend")
    assert not any("PCI变化" in g for g in r["rows"])


def test_mixed_pci_basis_no_aggregate_or_temporal_leakage():
    rows = [sample(PCI口径="报告值"), sample(PCI口径="重算", PCI=20)]
    r = analyze_table("按记录等权计算PCI均值", rows)
    assert len(r["rows"]) == 2 and "PCI" not in r["evidence"]["metrics"]
    assert sorted(g["PCI均值"] for g in r["rows"]) == [0, 20]


def test_different_original_units_do_not_participate_in_adjacent_differences():
    rows = [sample(横缝原列=2, 横缝单位="m"), sample(横缝原列=50, 横缝单位="cm", 起点m=100, 终点m=200)]
    r = analyze_table("横缝密度原始记录及相邻差值", rows)
    assert not r["complete"] and r["rows"][1].get("横缝原列相邻差") is None


def test_structure_book_deduplicates_geometry_and_preserves_sources():
    rows = [sample(行号="甲", 构造物="桥梁"), sample(行号="乙", 构造物="桥梁"),
            sample(行号="丙", 构造物="路基", 起点m=100, 终点m=200)]
    r = analyze_table("构造物衔接段落合并整理，统一编号，检查重叠遗漏，生成评定段落台账", rows)
    assert r["applicable"] and len(r["rows"]) == 2
    assert r["rows"][0]["行号"] == "甲、乙"
    assert r["rows"][0]["统一编号"] != r["rows"][1]["统一编号"]
    assert "桥梁→路基" in str(r["rows"])
    assert "200" in r["summary"]


def test_overlapping_book_union_never_counts_twice_or_misses_nested_coverage():
    rows = [sample(终点m=500, 长度m=500), sample(起点m=100, 终点m=200), sample(起点m=350, 终点m=450)]
    r = analyze_table("按桩号统一编号整理段落台账，核对重叠遗漏", rows)
    assert "去重覆盖500" in r["summary"] and "断开0" in r["summary"]
    assert "重叠2" in r["summary"]


def test_multiyear_cumulative_decline_and_gaps():
    rows = [sample(年份=2020, PCI=90), sample(年份=2021, PCI=70), sample(年份=2023, PCI=84)]
    r = analyze_table("列出PCI年度变化、累计劣化幅度、年均退化速率及缺测标记，按区段排序", rows)
    last = r["rows"][-1]
    assert last["PCI累计劣化"] == 6 and last["PCI年均退化"] == 2
    assert last["缺失年份"] == "2022"
    assert "仅1个" in r["summary"] and "2022" in r["summary"]


def test_technical_class_change_retains_difference_and_labels_limit():
    r = analyze_table("按桩号跨年拼接，列出PCI可比性", [
        sample(年份=2021, 技术等级="二级", PCI=80), sample(年份=2022, 技术等级="一级", PCI=70)])
    assert r["rows"][1]["PCI变化"] == -10
    assert "二级→一级" in r["rows"][1]["属性变更"]
    assert "可比性" in r["summary"]


def test_diagnose_max_adjacent_difference_and_no_counterpart():
    rows = [sample(横缝原列=0), sample(横缝原列=15, 起点m=100, 终点m=200),
            sample(横缝原列=10, 起点m=200, 终点m=300)]
    r = analyze_table("逐段列出横缝密度原始数值，计算相邻段差值并提示异常", rows)
    assert "最大相邻绝对差" in r["summary"] and "15" in r["summary"]
    single = analyze_table("核实相邻段PCI可比性", rows[:1])
    assert not single["complete"] and "相邻" in "".join(single["warnings"])


def test_no_missing_rows_is_a_result():
    r = analyze_table("筛出PCI或PQI为空的行，给出缺项汇总表", [sample()])
    assert r["complete"] and r["rows"] == []
    assert "缺项0条" in r["summary"]


def test_implicit_metrics_and_rank_order():
    r = analyze_table("按历年检测记录核查衰变趋势，计算两年差值", [sample(年份=2020), sample(年份=2021,PCI=5)])
    assert r["applicable"] and r["rows"][-1]["PCI变化"] == 5
    ranked = analyze_table("含PCI、PQI，请按PQI降序排列各段并汇总长度", [
        sample(PCI=95, PQI=70), sample(PCI=75, PQI=90, 起点m=100, 终点m=200)])
    assert ranked["rows"][0]["PQI"] == 90 and ranked["rows"][0]["序位"] == 1


def test_missing_associated_position_not_replaced_with_distress_inference():
    r = analyze_table("根据横缝统计水损害与桥涵构造物距离关联", [sample(横缝原列=4)])
    assert not r["complete"] and "距离" in "".join(r["warnings"])


def test_cross_groups_do_not_silently_split_by_descriptive_direction():
    r = analyze_table("两段各有上行和下行记录，按年度和路线两个维度交叉分组，长度求合计", [
        sample(), sample(方向="下行")])
    assert len(r["rows"]) == 1 and r["rows"][0]["长度m"] == 200


def test_region_split_and_boolean_is_not_a_measured_score():
    result = analyze_table("按地区统计PCI均值", [sample(地区="甲",PCI=88), sample(地区="乙",PCI=70),
                                              sample(地区="乙",PCI=False)])
    assert {r["地区"]: r["PCI均值"] for r in result["rows"]} == {"甲":88, "乙":70}
    assert result["evidence"]["valid"]["PCI"] == 2


def test_route_by_year_direction_recomputes_from_records_and_retains_regional_breakdown():
    note = ("限定路线编码 S999，年份 2024、2025，按各年所有方向的原始评定记录分别处理。"
            "不同方向分别登记，不按桩号合并。委托附带统计要求（逐年分别列出）"
            "PCI，按记录等权的均值和有效记录数。各项说明有效分母，非整数结果保留两位小数，检测长度按公里列报。")
    rows = [sample(路线="S999", 行号=str(i), 地区=region, PCI=pci, 长度m=length, 终点m=length)
            for i, (region, pci, length) in enumerate([("甲", 30, 300), ("乙", 90, 100), ("乙", 90, 100), ("乙", None, 100)])]
    rows += [{**rows[0], "行号":"4", "方向":"下行", "PCI":10}, {**rows[0], "行号":"5", "年份":2025}]
    result = analyze_table("汇总", rows, instructions=note)
    groups = [g for g in result["rows"] if g["类型"] == "分组统计"]
    assert len(groups) == 3
    up = next(g for g in groups if g["年份"] == 2024 and g["方向"] == "上行")
    assert (up["行号"], up["PCI均值"], up["PCI有效数"], up["PCI有效长度km"]) == ("0、1、2、3", 70, 3, .5)
    assert next(g for g in result["rows"] if g["类型"] == "年度汇总")["PCI均值"] == 55
    details = [g for g in result["rows"] if g["类型"] == "地区明细" and g["年份"] == 2024 and g["方向"] == "上行"]
    assert {g["地区"]:g["PCI均值"] for g in details} == {"甲":30, "乙":90}
    assert "地区明细" in result["summary"] and "不可相加" in result["summary"]
    assert any(g["scope"] == "region" for g in result["evidence"]["statistics"])


def test_explicit_route_rollup_keeps_management_basis_and_units_separate():
    rows = [sample(地区="甲", PCI=30, 长度m=300, 终点m=300), sample(地区="乙", PCI=90)]
    rows += [{**rows[0], k:"独立", "PCI":10} for k in ("路线","管理段","PCI口径","PCI单位")]
    result = analyze_table("按整条指定路线年度分方向计算PCI长度加权均值", rows)
    groups = [g for g in result["rows"] if g["类型"] == "分组统计"]
    assert len(groups) == 5
    assert next(g for g in groups if g["记录数"] == 2)["PCI加权均值"] == 45
    ordinary = analyze_table("按方向计算PCI长度加权均值", rows)
    assert len(ordinary["rows"]) == 6 and all(g["类型"]=="分组统计" for g in ordinary["rows"])


def test_selected_surface_shares_use_all_regions_and_preserve_scope_boundaries():
    rows = [sample(地区="东", 行号="A"), sample(地区="西", 行号="B", 起点m=100, 终点m=200),
            sample(地区="西", 行号="C", 路面="沥青", 起点m=200, 终点m=500, 长度m=300)]
    q = "按路面类型分组把各段长度加总，求每类占这几段合计长度的百分比"
    result = analyze_table(q, rows)
    assert [(g["行号"], g["长度分母m"], g["长度占比%"]) for g in result["rows"]] == [
        ("A、B", 500, 40), ("C", 500, 60)]
    assert "跨地区" in result["summary"] and result["complete"]
    same = analyze_table(q, [{**r, "路面":"水泥"} for r in rows])
    assert len(same["rows"]) == 1 and same["rows"][0]["长度m"] == 500
    separated = analyze_table("按地区分别统计，"+q, rows)
    assert len(separated["rows"]) == 3
    assert {g["地区"]:g["长度分母m"] for g in separated["rows"]} == {"东":100, "西":400}
    extra = [{**rows[0], k:"独立"} for k in ("管理段", "路线", "年份")]
    assert len(analyze_table(q, rows + extra)["rows"]) == 5


def test_explicit_route_totals_disclose_conflicts_across_surface_groups():
    rows = [sample(地区="东"), sample(地区="西", 起点m=100, 终点m=200, 行号="乙")]
    assert len(analyze_table("按路线汇总长度", rows)["rows"]) == 1
    rows.append({**rows[0], "路面":"沥青", "行号":"丙"})
    result = analyze_table("按路面类型分组，合计长度及占比", rows)
    assert "未去重" in result["summary"] and "同区间" in result["summary"]
    assert sum(g["记录数"] for g in result["rows"]) == 3
