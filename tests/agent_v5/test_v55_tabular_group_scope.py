from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def row(n, pci, year=2024, direction="上行", **extra):
    return dict({"年份": year, "路线": "S999", "方向": direction, "车道": "A", "路面": "水泥",
                 "起点m": n * 100, "终点m": n * 100 + 100, "长度m": 100,
                 "行号": str(n), "PCI": pci, "PQI": 90}, **extra)


def test_summary_uses_selected_records_with_or_without_detail():
    rows = [row(1, 60), row(2, 90), row(3, None)]
    for detail in ("逐条列出并", ""):
        result = analyze_table(f"筛出PCI低于80的路段，{detail}统计这些路段的PCI均值和记录数", rows)
        group = result["rows"][-1]
        assert (group["记录数"], group["PCI均值"], group["行号"]) == (1, 60, "1")
    assert not analyze_table("筛出PCI低于10的路段并统计其PCI均值", rows)["rows"]


def test_paired_year_direction_filters_and_long_lists():
    rows = [row(1, 60, 2022), row(2, 90, 2022, "下行"), row(3, 30, 2024, "下行"),
            row(4, 40, 2024), row(5, 50, 2025, "下行")]
    for q in ("只查2022年上行和只查2024年下行", "只查2022上行、2024下行"):
        result = analyze_table(q + "，按年分方向统计PCI均值", rows)
        assert [x["行号"] for x in result["rows"]] == ["1", "3"]
    result = analyze_table("只查2022、2024、2025年，按年统计PCI均值", rows)
    assert [x["年份"] for x in result["rows"]] == [2022, 2024, 2025]
    assert len(analyze_table("只查2022、2024年上行，列出PCI", rows)["rows"]) == 2


def test_per_direction_surface_share():
    rows = [row(1, 60), row(2, 90, 路面="沥青"), row(3, 30, 2024, "下行")]
    out = analyze_table("按方向分别统计，按路面类型分组计算每类长度占本方向总长度的百分比", rows)
    assert [(g["长度分母m"], g["长度占比%"]) for g in out["rows"]] == [(200, 50), (200, 50), (100, 100)]


def test_missing_all_vs_any_and_field_subset():
    rows = [row(1, None), row(2, 90, PQI=None), row(3, "-", PQI=None), row(4, 0)]
    for q, expected in (("筛出PCI和PQI均为空的行", ["3"]), ("筛出PCI或PQI为空的行", ["1","2","3"]),
                        ("筛出PCI为空的行，列出PQI", ["1","3"])):
        assert [g["行号"] for g in analyze_table(q, rows)["rows"]] == expected


def test_rank_resets_by_year_direction_and_preserves_both_sources():
    rows = [row(1, 60), row(2, 90, 原表行号="42", 文件物理行号="57"), row(3, 30, 2024, "下行"),
            row(4, 40, 2025), row(5, None, 2025)]
    result = analyze_table("逐年分方向按PCI降序排列并列出序位", rows)
    assert {r["行号"]:r["序位"] for r in result["rows"]} == {"2":1,"1":2,"3":1,"4":1,"5":None}
    ranked = next(r for r in result["rows"] if r["行号"] == "2")
    assert (ranked["原表行号"], ranked["文件物理行号"]) == ("42", "57")


def test_bound_interval_replaces_old_question_extent():
    q = "只查K1+000至K1+200的PCI"
    assert "委托[" not in analyze_table(q, [row(0, 75)], bound_scope=True)["summary"]
    r = analyze_table(q, [row(0, 75)], bound_scope=True, bound_interval=(0, 150))
    assert "委托[0,150)" in r["summary"]


def test_explicit_all_row_summary_stays_separate_from_shortlist():
    rows = [row(1, 60), row(2, 90)]
    r = analyze_table("逐条列出PCI低于80的路段，并统计全部记录的PCI均值", rows)
    assert [g["行号"] for g in r["rows"]] == ["1", "1、2"]
    assert r["rows"][-1]["PCI均值"] == 75
    r = analyze_table("逐条列出PCI低于80的路段，并统计其PCI均值", rows)
    assert r["rows"][-1]["PCI均值"] == 60


def test_mixed_lengths_and_missing_values_use_filtered_denominator():
    rows = [row(1, 60), row(2, 90), row(3, 70, 长度m=300, 终点m=600)]
    out = analyze_table("筛出PCI低于80的路段，统计这些路段PCI长度加权均值及有效长度", rows)
    g = out["rows"][0]
    assert (g["PCI加权均值"],g["PCI有效长度m"]) == (67.5,400)
    assert out["evidence"]["matched"] == 2
