from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def sample(i=1, **kw):
    return dict({"行号": f"段{i}", "年份": 2021, "路线": "G7", "方向": "上行", "车道": "C",
                 "起点m": 100, "终点m": 200, "长度m": 100, "PCI": "89.50", "RQI": 85.25}, **kw)


def test_round_from_original_and_keep_precision():
    r = analyze_table("PCI四舍五入到整数，RQI保留一位小数，保留原始值", [sample(), sample(2, PCI="-")])
    a, b = r["rows"]
    assert (a["PCI原值"], a["PCI整数"], a["RQI保留1位小数"]) == ("89.50", 90, 85.3)
    assert b["PCI整数"] is None and b["PCI原始状态"] == "短横线"
    r = analyze_table("PCI和RQI统一四舍五入到整数，同时保留原始一位小数值作对照列", [sample(PCI="89.49")])
    assert r["rows"][0]["PCI整数"] == 89 and "原值" in r["summary"]


def test_adjacent_changes_and_full_period_range():
    r = analyze_table("逐年列出PCI相邻年度变动、三年PCI极差和变化方向是否一致",
                      [sample(), sample(2, 年份=2022), sample(3, 年份=2023, PCI=88)])
    assert [x.get("PCI变化方向") for x in r["rows"][:3]] == [None, "持平", "下降"]
    assert "PCI极差1.5" in r["summary"] and "不一致" in r["summary"]
    r = analyze_table("列出各分项指标数值，计算相邻段PCI的变化量", [sample(), sample(2, 起点m=200, 终点m=300, PCI=90)])
    assert r["rows"][1]["PCI相邻方向"] == "上升" and r["rows"][1]["RQI"] == 85.25


def test_direction_pairing_and_missing_plan():
    r = analyze_table("比较双向PCI差异，能否合并编报", [sample(), sample(2, 方向="下行", PCI=79)])
    assert r["rows"][0]["PCI上行减下行"] == 10.5
    r = analyze_table("比较双向PCI差异，能否合并编报", [sample(), sample(2, 方向="下行", 车道="D")])
    assert "不能合并" in r["summary"] and not r["complete"]
    r = analyze_table("方向字段与规划方向比对，检查双向使用", [sample()])
    assert "下行" in r["summary"] and "规划方向" in r["summary"]


def test_conditional_thresholds_bound_to_rows_and_not_reused():
    q = ("假设桥头PCI分别为84、79，对应路面PCI取段1的89.5、段2的85。分列阈值统一为7分。比较分列安排和路面PCI均值。"
         "\n改为分段阈值：段2路段阈值5分、段1路段阈值6分。")
    r = analyze_table(q, [sample(2, PCI=85), sample(), sample(3, PCI=72)])
    pairs = [x for x in r["rows"] if x["类型"] == "假设分列核验"]
    assert [(x["行号"], x["分列阈值"], x["绝对差"], x["阈值判定"]) for x in pairs] == [
        ("段1", 6, 5.5, "低于"), ("段2", 5, 6, "超过")]
    r = analyze_table(q + "\n改为分段阈值：段1路段阈值5.5分。", [sample(), sample(2, PCI=85)])
    assert [x["阈值判定"] for x in r["rows"] if x["类型"] == "假设分列核验"] == ["等于", "待核"]


def test_status_column_and_grade_are_distinct():
    r = analyze_table("按年度字段摘出已完工项目", [sample()])
    assert not r["complete"] and r["rows"][0]["完工核查"] == "待核" and "年份" in r["summary"]
    r = analyze_table("按年度字段摘出已完工项目", [sample(完工状态="已完工"), sample(2, 完工状态="在建")])
    assert [x["行号"] for x in r["rows"]] == ["段1"]
    r = analyze_table("按路线列出哪些桩号段有路面等级哪些没填", [sample(原表PCI等级="良")])
    assert "未提供路面等级列" in r["summary"] and "原表PCI等级已填1条" in r["summary"]
    r = analyze_table("核查PCI、RQI的各分项实际等级是否矛盾", [sample(原表PCI等级="良")])
    assert "原表RQI等级" in r["summary"] and "有值" in r["summary"]


def test_equal_and_weighted_denominators_visible():
    r = analyze_table("按方向给出PCI等权均值和长度加权均值", [sample(), sample(2, PCI=0, 长度m=200)])
    assert "等权" in r["summary"] and "有效长度" in r["summary"]


def test_unresolved_sources_and_equal_thresholds():
    q = "假设结构物PCI分别为80、75，对应路面PCI取段1的89.5、段2的85。分列阈值统一为10分。"
    r = analyze_table(q, [sample(), sample(2, PCI=85)])
    pairs = [x for x in r["rows"] if x["类型"] == "假设分列核验"]
    assert [x["阈值判定"] for x in pairs] == ["低于", "等于"]
    r = analyze_table(q, [sample(), sample(), sample(2, PCI=84)])
    assert not r["complete"]
    assert all(x["绝对差"] is None for x in r["rows"] if x["类型"] == "假设分列核验")


def test_dual_direction_aggregate_stays_separate_and_absence_visible():
    r = analyze_table("双向PCI均值比较，能否合并编报", [sample(), sample(2, 方向="下行", PCI=79)])
    assert len(r["rows"]) == 2
    r = analyze_table("双向PCI均值比较，能否合并编报", [sample()])
    assert "缺下行" in r["summary"] and not r["complete"]


def test_grade_missing_column_is_not_an_empty_cell():
    r = analyze_table("核查PCI等级是否已填", [sample()])
    assert "未提供原表PCI等级列" in r["summary"] and "未填1条" not in r["summary"]
    r = analyze_table("核查PCI等级是否已填", [sample(原表PCI等级="")])
    assert "未填1条" in r["summary"]
