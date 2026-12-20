"""Contract tests use constructed data, separate from any evaluation sample."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def obs(n, **override):
    return {"行号": f"样{n}", "路线": "示例线", "年份": 2027, "方向": "上行", "车道": "B",
            "起点m": n*40, "终点m": (n+1)*40, "长度m": 40, "PCI": 78+n, "PQI": 80,
            "RQI": 77, "路面": "沥青", **override}


def details(result):
    return [r for r in result["rows"] if r["类型"] == "逐行核查"]


@pytest.mark.parametrize("term", ["从小到大", "从低到高", "由低到高", "递增", "升序"])
def test_explicit_sort_attaches_to_named_metric_not_first_mention(term):
    r = analyze_table("原表PCI也有记录，请按PQI" + term + "排好并给出序位。",
                      [obs(1,PQI=89),obs(2,PQI=0),obs(3,PQI=None)])
    assert [(g["行号"],g["序位"]) for g in details(r)] == [("样2",1),("样1",2),("样3",None)]
    assert r["evidence"]["sorting"]["descending"] is False


def test_source_summary_is_not_an_aggregation_and_length_is_sortable():
    r = analyze_table("把年度汇总表里的路段按长度从大到小排好，保留路线、方向、起讫桩号、路面类型和等级。",
                      [obs(1),obs(2,长度m=60,终点m=140),obs(4)])
    assert [(g["行号"],g["序位"]) for g in r["rows"]] == [("样2",1),("样1",2),("样4",3)]
    assert "降序" in r["summary"] and "等级" in str(r["warnings"])
    assert all(g["路面"] == "沥青" for g in r["rows"])


def test_member_filter_does_not_own_an_independent_population_mean():
    rows=[obs(i) for i in range(4)]
    r = analyze_table("逐行核对PCI与PQI，列出PCI低于PQI的行号及其PCI与PQI的差值，并计算这4个单元PCI的算术平均值。", rows)
    assert [(g["行号"],g["PCI-PQI"]) for g in details(r)] == [("样0",-2),("样1",-1)]
    assert r["rows"][-1]["PCI均值"] == 79.5 and r["rows"][-1]["PCI有效数"] == 4
    assert "命中2条" in r["summary"] and "范围内4条" in r["summary"]
    hit = analyze_table("筛出PCI低于PQI的记录，计算命中记录的PCI均值。",rows)
    assert hit["rows"][-1]["PCI均值"] == 78.5 and hit["rows"][-1]["PCI有效数"]==2


def test_all_valid_filter_has_positive_polarity_and_reports_rejections():
    rows=[obs(1,RQI=0),obs(2,RQI="未检测"),obs(3,PQI="短横线"),obs(4)]
    r=analyze_table("逐行核对PQI、PCI、RQI，筛出三列均非空的行单独列成小表，每行标注合格或缺测，缺项注明哪列。",rows)
    assert [(g["行号"],g["完整性"]) for g in details(r)] == [("样1","合格"),("样4","合格")]
    assert [(g["行号"],g["缺项"]) for g in r["rows"] if g["类型"]=="缺项复核"] == [("样2","RQI"),("样3","PQI")]
    assert "合格2条" in r["summary"] and "缺测2条" in r["summary"]
    assert not any("缺项0条" in x for x in [analyze_table("筛出PCI非空的行",[obs(1,PCI=None)])["summary"]])


def test_difference_binds_nearest_requested_pair_and_range_preserves_zero():
    r=analyze_table("PQI、PCI、RQI都有，逐段列出，算出各指标均值和极差，标注PCI与RQI的差值。",[obs(0),obs(1)])
    assert details(r)[0]["PCI-RQI"] == 1 and "PQI-PCI" not in details(r)[0]
    assert [r["rows"][-1][k+"极差"] for k in ("PQI","PCI","RQI")] == [0,1,0]


def test_reference_deltas_use_stated_cutoff_on_each_metric():
    rows=[obs(1,PQI=75,RQI=89),obs(2,PQI=80,RQI=80),obs(3,PQI=83,RQI=78)]
    r=analyze_table("逐段核对PQI和RQI是否低于80，将满足条件的路段整理为清单，注明各指标与80的差值。",rows)
    assert [(g["行号"],g["PQI距阈值"],g["RQI距阈值"]) for g in details(r)]==[("样1",-5,9),("样3",3,-2)]
    assert all("PQI-RQI" not in g for g in details(r)) and "任一" in r["summary"]
    both=analyze_table("筛出PQI和RQI均低于80的行，注明各指标与80的差值。",rows)
    assert not both["rows"]


def test_raw_totals_and_extrema_retain_ties_and_ignore_missing():
    rows=[obs(i,横缝原列=x,纵缝原列=y) for i,(x,y) in enumerate(((0,3),(8,0),(8,None)))]
    r=analyze_table("按横缝、纵缝原列，逐段列出并算出三段合计，单独标出横缝最高和最低的段。",rows)
    assert r["rows"][-1]["横缝原列合计"]==16 and r["rows"][-1]["纵缝原列合计"]==3
    assert [g["横缝原列极值"] for g in details(r)]==["最低","最高","最高"]
    assert "样1" in r["summary"] and "样2" in r["summary"]


def test_blank_geometry_cell_counts_are_not_record_counts_or_zeros():
    rows=[obs(0),obs(1,起点m=None,长度m=None),obs(2,终点m="-",方向="下行")]
    r=analyze_table("按年度、路线、方向统计起讫桩号或长度为空的单元格数量，形成空白登记册。",rows)
    groups={g["方向"]:g for g in r["rows"]}
    for key,n in [("起点m空白数",1),("终点m空白数",0),("长度m空白数",1),("空白单元格数",2)]:
        assert groups["上行"][key]==n
    assert groups["下行"]["空白单元格数"]==0 and groups["下行"]["其他不可用单元格数"]==1


def test_spatial_divergence_respects_continuity_and_stays_descriptive():
    rows=[obs(0,PCI=92),obs(1,PCI=92,PQI=77),obs(2,PCI=92,PQI=79),obs(5)]
    r=analyze_table("连续路段PQI与PCI趋势背离，逐段挑出变化方向不一致的记录。",rows)
    assert [g.get("PQI相邻差") for g in details(r)]==[None,-3,2,None]
    assert [g.get("分项方向") for g in details(r)]==[None,"背离","背离",None]
    assert "空间" in r["summary"] and "年度" in r["summary"]


def test_grade_gaps_do_not_turn_the_excerpt_into_a_whole_route_estimate():
    r=analyze_table("逐行核查方向、起讫桩号、PQI与PCI和等级是否缺失，按路线和方向分组，汇总缺测路段占全线总长度的比例。仅有摘录。",
                    [obs(0),obs(1,PCI=None)])
    assert all("等级" in g["缺项"] for g in details(r))
    assert r["rows"][-1]["缺项长度m"] == 80
    assert "全线" in r["summary"] and "分母" in r["summary"] and not r["complete"]


@pytest.mark.parametrize(("clause","expected","count"), [
    ("筛出PCI低于80的记录，统计这两条命中记录的PCI均值。", 65, 2),
    ("筛出PCI与RQI均非空的行，计算命中记录的PCI均值。", 80, 3),
    ("筛出PCI低于80的记录，汇总两条记录的PCI均值。", 65, 2),
    ("筛出PCI低于80的记录，计算全表PCI均值。", 75, 4),
])
def test_denominator_is_bound_by_scope_not_a_count_word(clause,expected,count):
    rows=[obs(n,PCI=score,RQI=77 if n else None) for n,score in enumerate((60,70,80,90))]
    result=analyze_table(clause,rows)
    assert (result["rows"][-1]["PCI均值"],result["rows"][-1]["PCI有效数"])==(expected,count)


@pytest.mark.parametrize("missing_grade",[False,True])
def test_only_the_requested_grade_is_checked(missing_grade):
    rows = [obs(1,PQI等级=None,方向=None),obs(2,PQI等级="良")]
    if not missing_grade:
        rows[0]["PCI等级"]="优"
    r=analyze_table("逐段核查PCI等级是否缺失，统计缺项长度占比。",rows)
    assert r["rows"][-1]["缺项长度占比%"] == (100 if missing_grade else 50)
    assert details(r)[1]["缺项"]=="原表PCI等级"


def test_rank_and_extrema_share_explicit_grouping():
    rows=[obs(n,PCI=score,方向="上行" if n%2 else "下行") for n,score in enumerate((60,70,80,90))]
    r=analyze_table("按年度、路线、方向分组，各组按PCI从低到高排列，并标记PCI最高和最低的段。",rows)
    assert [(g["序位"],g["PCI极值"]) for g in details(r)]==[(1,"最低"),(2,"最高")]*2


def test_raw_only_limits_supersede_the_total_operator():
    rows=[obs(1,横缝原列=4),obs(2,横缝原列=9)]
    r=analyze_table("只要原始横缝，不做统计，不要求和。", rows)
    assert [g["横缝原列"] for g in r["rows"]]==[4,9]


def test_multiple_references_are_not_last_value_wins():
    q="逐段列出PCI与80的差值和RQI与85的差值。"
    rows=[obs(0,PCI=70,RQI=79),obs(1,PCI=70,RQI=89)]
    for prefix in ("", "筛出PCI低于80且RQI低于85的行，"):
        r=analyze_table(prefix+q,rows)
        assert len(details(r))==(1 if prefix else 2)
        assert (details(r)[0]["PCI距阈值"],details(r)[0]["RQI距阈值"])==(-10,-6)
        assert "任一" not in r["summary"]


def test_absolute_pair_difference_is_not_a_screening_value_unless_explicitly_requested():
    rows=[obs(0,PCI=90,RQI=85),obs(1,PCI=70,RQI=79)]
    r=analyze_table("筛出PCI和RQI均低于80的记录，给出PCI与RQI的差值。",rows)
    assert [(g["行号"],g["PCI-RQI"]) for g in details(r)]==[("样1",-9)]
    r=analyze_table("逐段列出PCI低于80的记录，并计算PQI与RQI的差值。",rows)
    assert [(g["行号"],g["PQI-RQI"]) for g in details(r)]==[("样1",1)]


def test_score_threshold_is_not_a_ratio_and_not_reported_as_a_hit():
    r=analyze_table("筛选PCI低于80分的记录，标明PCI与80分的差值。",[obs(0,PCI=.9,PCI单位="比例")])
    assert not details(r) and not r["complete"] and "单位" in str(r["warnings"])


def test_named_rank_limit_and_column_specific_blanks():
    rows=[obs(0,起点m=None,终点m=None,长度m=None),obs(1),obs(2)]
    r=analyze_table("列出PCI与PQI，按PCI进行降序排列，只列前2条。",rows)
    assert [g["行号"] for g in details(r)]==["样2","样1"]
    r=analyze_table("按年度统计起点桩号的空白单元格数量。",rows)
    assert r["rows"][-1]["空白单元格数"]==1
    r=analyze_table("筛出PCI不为空的行",[obs(1,PCI=None)])
    assert "缺项0条" not in r["summary"]


def test_denominator_per_route_and_rounded_share_are_traceable():
    data=[obs(0,PCI等级=None,长度m=1),obs(1,方向="下行",PCI等级="良",长度m=31)]
    r=analyze_table("按方向分组，逐行检查PCI等级是否缺失，统计各方向缺项长度占全线总长度的比例。",data)
    item=next(g for g in r["rows"] if g["类型"]=="分组统计" and g["方向"]=="上行")
    assert item["长度分母m"]==32 and item["缺项长度占比%"]==3.13
    assert not r["complete"] and "全线" in r["summary"]


def test_group_dimensions_are_not_order_sensitive_and_display_fields_do_not_gate_validity():
    data=[obs(0,RQI=None),obs(1,方向="下行")]
    result=analyze_table("按路线、年度、方向分组，计算PCI均值。",data)
    assert sorted(g["PCI均值"] for g in result["rows"])==[78,79]
    result=analyze_table("筛出PCI非空的记录，并保留RQI，允许RQI缺测。",data)
    assert len(details(result))==2 and details(result)[0]["完整性"]=="合格"
