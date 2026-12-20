from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table

NOTE = "各年所有方向分别登记。委托附带统计要求（逐年分别列出）\nRQI，按检测长度加权的均值和有效长度。检测长度按公里列报。"


def obs(i, year=2023, score=70, direction="上行", **extra):
    return {"年份": year, "方向": direction, "路线": "X", "行号": f"{year}-{i}",
            "起点m": i*100, "终点m": (i+1)*100, "长度m": 100, "RQI": score, **extra}


def test_mapping_does_not_connect_different_year_lane_or_direction():
    rows = [obs(1), obs(1, 2024, 78), obs(2), obs(2, 2024, 72, "下行")]
    r = analyze_table("做两期桩号编码对照映射表", rows, instructions=NOTE)
    pairs = [g for g in r["rows"] if g["类型"] == "桩号对照"]
    assert len(pairs) == 3 and sum(g["匹配状态"] == "同桩候选" for g in pairs) == 1
    assert all("起点m" in g for g in pairs)
    assert r["rows"][0]["类型"] == "分组统计"
    assert "基准" in r["summary"] and not r["complete"]


def test_temporal_screen_reports_unpaired_and_uses_within_direction_tukey_fence():
    rows = [obs(i) for i in range(8)] + [obs(i, 2024, 70+i) for i in range(6)] + [obs(6, 2024, 15)]
    r = analyze_table("排查突变区段，给出待复核清单，各方向不合并", rows, instructions=NOTE)
    assert [g["起点m"] for g in r["rows"] if g.get("复核原因") == "RQI变化幅度离群"] == [600]
    assert any(g.get("匹配状态") == "缺后期" for g in r["rows"])
    assert "四分位" in r["summary"] and "病害" in r["summary"]
    assert "2024-6" not in str(r["evidence"])


def test_no_false_change_for_duplicate_keys_and_changed_properties():
    rows = [obs(1), obs(1, 2024), obs(1, 2024, 40), obs(2, 路面="沥青"), obs(2, 2024, 路面="水泥")]
    r = analyze_table("按年度桩号对照映射", rows, instructions=NOTE)
    assert not any(g.get("RQI变化") is not None for g in r["rows"])
    assert any(g.get("匹配状态") == "多记录待核" for g in r["rows"])


def test_detail_only_requested_fields_and_supplement_retains_all():
    rows = [obs(1, 电话="123456789"), obs(2), obs(3)]
    r = analyze_table("按方向分别列出各路段桩号", rows, instructions=NOTE)
    assert r["rows"][0]["RQI有效长度km"] == .3
    assert [g.get("起点m") for g in r["rows"][1:]] == [100, 200, 300]
    assert "电话" not in str(r)


def test_chains_are_not_maintenance_trigger_boundaries():
    rows = [obs(0), obs(1), obs(3)]
    r = analyze_table("逐年识别连续桩号区段边界，结合弯沉划出区段", rows, instructions=NOTE)
    chains = [g for g in r["rows"] if g["类型"] == "连续记录范围"]
    assert len(chains) == 2
    assert (chains[0]["起点m"], chains[0]["终点m"]) == (0, 200)
    assert not r["complete"] and "弯沉" in "".join(r["warnings"])


def test_spatial_mapping_does_not_require_a_special_attachment_header():
    rows = [obs(1), obs(1, 2024)]
    r = analyze_table("请做跨年度桩号编码对照映射，列出RQI", rows)
    assert any(g["类型"] == "桩号对照" for g in r["rows"])


def test_no_false_geometry_failures_in_supplemental_summaries():
    r = analyze_table("识别连续区段边界", [obs(1), obs(2)], instructions=NOTE)
    assert "无法核对闭合" not in r["summary"]


def test_temporal_threshold_applies_to_change_not_level():
    rows = [obs(0), obs(0, 2024, 69), obs(1), obs(1, 2024, 60)]
    r = analyze_table("筛出RQI下降超过5分的跨年区间清单", rows)
    assert len(r["rows"]) == 1 and r["rows"][0]["RQI变化"] == -10


def test_summary_mentions_count_and_missingness_impact():
    r = analyze_table("逐行列出RQI缺失字段与影响范围", [obs(0, score="-"), obs(1)])
    assert "RQI" in r["rows"][0]["缺失影响"]
    assert "缺失影响" not in r["rows"][1]


def test_never_report_raw_measured_defect_when_only_index_exists():
    r = analyze_table("逐段列出病害类型和现场更正后的记录", [obs(1)])
    assert not r["complete"] and "病害类型" in "".join(r["warnings"])


def test_geometry_and_length_units_are_independent_of_relevant_question_phrasing():
    r = analyze_table("按方向汇总各年检测长度，单位为公里", [obs(1),obs(2)])
    assert r["rows"][0]["长度km"] == .2

def control_pair():
    def row(year, shift, name, **changes):
        return {**obs(1,year), "起点m":100+shift,"终点m":200+shift,"基准点编号":"桥西",
                "校核点编号":"桥东","基准点桩号m":shift,"校核点桩号m":300+shift,
                "桩号编码规则":name,"断链核验":"无断链",**changes}
    return [row(2031,0,"旧版"),row(2033,16,"新版")]


def test_translation_two_independent_checks_no_change_to_original_location():
    a,b=control_pair()
    r=analyze_table("核对两期桩号编码映射表及起算基准", [a,b], instructions=NOTE)
    hits=[w for w in r["rows"] if w["类型"]=="桩号对照"]
    assert len(hits)==2 and "两点平移候选1对" in r["summary"]
    assert hits[0]["前转后行号"]==b["行号"] and hits[1]["后溯前行号"]==a["行号"]
    assert hits[0]["前转后起点m"]==116 and hits[1]["后溯前终点m"]==200
    assert a["起点m"]==100 and b["终点m"]==216
    assert not any("RQI变化" in w for w in hits)


def test_unrelated_anchors_ambiguous_rows_and_wrong_side_never_translate():
    a,b=control_pair()
    for bad in [dict(基准点编号="另一座桥"),dict(断链核验="未知"),dict(校核点桩号m=317),
                dict(方向="下行"),dict(路线="Q"),dict(车道="外侧"),dict(校核点桩号m="NaN"),
                dict(桩号编码规则=""),dict(终点m=217),dict(基准点桩号m=150)]:
        r=analyze_table("核对两期桩号编码映射表及起算基准",[a,{**b,**bad}], instructions=NOTE)
        assert all("前转后行号" not in row and "后溯前行号" not in row for row in r["rows"])
    r=analyze_table("核对桩号编码映射表",[a,b,{**b,"行号":"另一行"}], instructions=NOTE)
    assert "前转后行号" not in str(r["rows"])


def test_unsupported_origin_does_not_suggest_measurement_deltas():
    r=analyze_table("跨期桩号编码规则不同，请列桩号对照表",[obs(1),obs(1,2024,49)], instructions=NOTE)
    pair=next(w for w in r["rows"] if w["类型"]=="桩号对照")
    assert "RQI变化" not in pair and "待核" in pair["基准核验"] and "断链" in r["summary"]
