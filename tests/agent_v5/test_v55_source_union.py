"""Cross-sheet reconciliation on synthetic, already normalized survey observations."""
from copy import deepcopy
from hashlib import sha256
from itertools import permutations
import re

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.record_scope import resolve
from pavement_knowledge.agent_v5.orchestration_v5_5.source_union import combine_sources
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def source(n, *rows, sheet=None, digest=None):
    return dict(source_id=f"S{n:03d}", filename="同名.xlsx" if sheet else "记录.csv",
                sheet_name=sheet, sha256=digest or sha256(str(n).encode()).hexdigest()), rows


def record(**changes):
    return {**dict(行号="摘1", 文件物理行号=2, 原表行号="0002", 路线="S11", 管理段="东段", 地区="北区",
                   方向="下行", 车道="A", 起点m=0, 终点m=100, 长度m=100, 年份=2025, PCI=80, RQI=0),
            **changes}


def test_sheet_duplicate_keeps_both_sources_and_counts_one_measurement():
    src = [source(1, record(), sheet="检测一"),
           source(2, record(行号="摘2", 文件物理行号=5, 原表行号="0009", PCI="80.0"), sheet="检测二")]
    original = deepcopy(src)
    (row,), quality, audit = combine_sources(iter(src))
    assert src == original
    assert quality == dict(input_rows=2, output_rows=1, duplicates=1, conflicts=0, merged_rows=1, pending=0)
    assert row["行号"] == "摘1" and row["来源数量"] == 2 and row["RQI"] == 0
    assert row["原文件"] == "同名.xlsx" and row["工作表"] == "检测一"
    assert all(x in row["来源定位"] for x in ("S001", "S002", "检测一", "检测二", "!R2", "!R5"))
    assert [(a["处理类型"], a["工作表"], a["原表行号"], a["原行号"]) for a in audit] == [
        ("重复", "检测一", "0002", "摘1"), ("重复", "检测二", "0009", "摘2")]
    assert all(a["行号"] == row["行号"] for a in audit)
    assert all(not isinstance(v, (dict, list, tuple, set)) for item in audit for v in item.values())


def test_conflicting_fields_do_not_vote_or_reenter_stats_after_a_third_copy():
    sources = [source(1, record()), source(2, record(PCI=50, 长度m=99)), source(3, record(PCI=80.0))]
    for order in permutations(sources):
        (row,), quality, audit = combine_sources(order)
        assert row["PCI"] is row["长度m"] is None and row["RQI"] == 0
        assert set(row["冲突字段"].split("、")) == {"PCI", "长度m"}
        assert quality["duplicates"] == 1 and quality["conflicts"] == 2 and quality["merged_rows"] == 2
        assert {r["来源编号"]: r["原值"] for r in audit if r["字段"] == "PCI"} == {
            "S001": 80, "S002": 50, "S003": 80}
        assert all(r["行号"] == row["行号"] for r in audit)
    another = record(起点m=100, 终点m=200, PCI=75, RQI=90, 文件物理行号=3, 行号="摘3")
    (stats,) = analyze_table("统计PCI和RQI均值", [row, another])["rows"]
    assert stats["PCI均值"] == 75 and stats["PCI有效数"] == 1
    assert stats["RQI均值"] == 45 and stats["RQI有效数"] == 2


def test_complementary_blank_and_absent_cells_retain_field_provenance_and_zero():
    src = [source(1, record(PCI=None, RQI=0)), source(2, record(PCI=0, RQI=None, RDI=75))]
    (row,), quality, audit = combine_sources(src)
    assert quality["conflicts"] == quality["duplicates"] == 0
    assert row["PCI"] == row["RQI"] == 0 and row["RDI"] == 75
    assert all(a["处理类型"] == "互补" for a in audit)
    assert {a["字段"]: a["原值"] for a in audit if a["来源编号"] == "S002"} == {
        "PCI": 0, "RQI": None, "RDI": 75}
    assert any(a["说明"] == "原件无此列。" for a in audit)


@pytest.mark.parametrize("token", ["未检测", "未提供", "-", "公式结果不可用"])
def test_explicit_status_is_not_a_blank_or_a_zero(token):
    (row,), quality, audit = combine_sources([source(1, record(PCI=token)), source(2, record(PCI=0))])
    assert row["PCI"] is None and quality["conflicts"] == 1
    assert {a["原值"] for a in audit} == {token, 0}


@pytest.mark.parametrize("field,other", [
    ("路线", "S12"), ("管理段", "西段"), ("地区", "南区"), ("方向", "上行"),
    ("车道", "B"), ("车道", None), ("起点m", 10), ("终点m", 200), ("年份", 2024),
])
def test_spatial_or_time_grain_never_collapses(field, other):
    rows, quality, _ = combine_sources([source(1, record()), source(2, record(**{field: other}))])
    assert len(rows) == 2 and quality["merged_rows"] == quality["conflicts"] == 0


@pytest.mark.parametrize("key,value", [
    ("knowledge_kind", "model_prediction"), ("项目ID", "X"), ("单元编号", "ABC"),
    ("评分版本", "v2"), ("检测日期", "2025-03-24"), ("检测机构", "检测乙"), ("检测方法", "B"),
    ("PCI口径", "重算"), ("PCI单位", "%"), ("IRI单位", "mm"), ("PCI检测方法", "乙"),
    ("路面", "水泥"), ("构造物", "桥梁"), ("技术等级", "一级"), ("病害编号", "B"),
    ("养护记录", "修补"), ("事件编号", "E02"),
])
def test_distinct_measurement_basis_or_business_object_is_retained_for_review(key, value):
    rows, quality, audit = combine_sources([source(1, record()), source(2, record(**{key: value}))])
    assert len(rows) == quality["pending"] == 2
    assert quality["duplicates"] == quality["conflicts"] == 0
    assert [a["处理类型"] for a in audit] == ["待核", "待核"]
    assert rows[1][key] == value


@pytest.mark.parametrize("change", [dict(方向=None), dict(路线="未知"), dict(起点m=None),
                                    dict(终点m=0), dict(年份=None), dict(车道="待核")])
def test_unknown_grain_never_joins_by_record_label(change):
    rows, quality, audit = combine_sources([source(n, record(**change)) for n in (1, 2)])
    assert len(rows) == quality["pending"] == len(audit) == 2
    assert all("合并待核" in r for r in rows)


def test_exact_reupload_can_be_traced_even_without_a_direction():
    digest = sha256(b"synthetic").hexdigest()
    sources = [source(n, record(方向=None), digest=digest, sheet="检测") for n in (1, 2)]
    rows, quality, _ = combine_sources(sources)
    assert len(rows) == quality["duplicates"] == 1
    rows, _, _ = combine_sources([sources[0], source(2, record(方向=None), digest=digest, sheet="副表")])
    assert len(rows) == 2


def test_wide_years_retain_physical_locator_and_order_and_flag_type_changes():
    old, new = record(年份=2023, 路面="沥青"), record(年份=2024, 路面="水泥")
    rows, quality, _ = combine_sources([source(1, old, new), source(2, new)])
    assert [r["年份"] for r in rows] == [2023, 2024]
    assert [r["行号"] for r in rows] == ["S001-R2-Y2023", "S001-R2-Y2024"]
    assert quality["duplicates"] == 1 and quality["pending"] == 2
    assert all(r["文件物理行号"] == 2 and "路面" in r["合并待核"] for r in rows)


def test_global_labels_resist_alias_collision_and_stale_extract_references():
    names = ["摘1", "摘1", "S001-R2-Y2025", "摘3、摘4", "=SUM(1)", "原件甲", "X\nY", "a", "A"]
    records = [record(行号=name, 文件物理行号=i + 2, 起点m=i * 100, 终点m=(i + 1) * 100,
                      source_row="摘1", 来源编号="伪造", 来源定位="伪造") for i, name in enumerate(names)]
    sources = [source(1, records[0]), source(2, *records[1:])]
    rows, _, _ = combine_sources(sources)
    assert [r["原行号"] for r in rows] == names
    assert len({r["行号"].casefold() for r in rows}) == len(rows)
    assert all(r["行号"] == "原件甲" or re.fullmatch(r"S00[12]-R[0-9]+-Y2025(?:-2)?", r["行号"]) for r in rows)
    assert all("source_row" not in r and "伪造" not in r["来源定位"] for r in rows)
    assert not any(r["行号"] == "S001-R2-Y2025" for r in rows)
    assert resolve(rows, ["摘1"]) == ([], [("行号", "摘1")])
    assert combine_sources(sources)[0] == rows


def test_no_cartesian_join_when_one_sheet_has_ambiguous_equal_keys():
    rows, quality, audit = combine_sources([
        source(1, record(), record(行号="乙", 文件物理行号=3)), source(2, record(PCI=10))])
    assert len(rows) == quality["pending"] == len(audit) == 3
    assert quality["merged_rows"] == 0


def test_multiple_independent_units_use_unique_global_ids_and_empty_input_is_valid():
    assert combine_sources([])[0] == []
    sources = (source(i, record(起点m=i * 10, 终点m=i * 10 + 10)) for i in range(1, 1201))
    rows, quality, audit = combine_sources(sources)
    assert len(rows) == len({r["行号"] for r in rows}) == quality["input_rows"] == 1200
    assert not audit and quality["pending"] == 0


def test_invalid_registration_is_not_accepted_as_physical_provenance():
    with pytest.raises(ValueError, match="来源编号"):
        combine_sources([source(1, record()), source(1, record())])
    with pytest.raises(ValueError, match="物理行号"):
        combine_sources([source(1, record(文件物理行号="2、3"))])


def test_normalized_geometry_compares_across_declared_source_units_only():
    first = record(桩号单位="km", 长度单位="km")
    second = record(桩号单位="m", 长度单位="m")
    (row,), quality, _ = combine_sources([source(1, first), source(2, second)])
    assert quality["duplicates"] == 1 and row["终点m"] == 100
    first["PCI单位"] = "分"
    rows, quality, _ = combine_sources([source(1, first), source(2, second)])
    assert len(rows) == quality["pending"] == 2


def test_disjoint_types_of_measurements_are_not_joined_on_geometry_alone():
    a, b = record(), record(交通量=12)
    del b["PCI"], b["RQI"]
    rows, quality, _ = combine_sources([source(1, a), source(2, b)])
    assert len(rows) == quality["pending"] == 2
    assert "交通量" not in rows[0] and "PCI" not in rows[1]


def test_unrelated_third_table_cannot_hide_a_conflict_between_the_other_two():
    traffic = record(交通量=17)
    del traffic["PCI"], traffic["RQI"]
    items = [source(1, record()), source(2, record(PCI=67)), source(3, traffic)]
    for order in permutations(items):
        rows, quality, audit = combine_sources(order)
        assert len(rows) == quality["pending"] == 2 and quality["conflicts"] == 1
        assert [r["PCI"] for r in rows if "PCI" in r] == [None]
        assert {r["原值"] for r in audit if r["处理类型"] == "冲突"} == {67, 80}


def test_structural_break_within_one_sheet_remains_visible_across_years():
    a = record(年份=2024, 结构层类型="类型甲")
    b = record(年份=2025, 结构层类型="类型乙", 文件物理行号=3)
    rows, quality, audit = combine_sources([source(1, a, b)])
    assert len(rows) == quality["pending"] == len(audit) == 2
    assert all("结构层类型" in r["合并待核"] for r in rows)


def test_compact_complements_preserve_zero_blank_absent_and_separate_conflicts():
    import json
    a,b = record(PCI=90, RQI=0, PSSI=None),record(PCI=72, RQI=None, SRI=83)
    (merged,), quality, review=combine_sources([source(1,a),source(2,b)], compact=True)
    assert quality["conflicts"]==1 and merged["PCI"] is None and merged["RQI"]==0
    assert {r["原值"] for r in review if r["处理类型"]=="冲突"}=={72,90}
    complementary=[r for r in review if r["处理类型"]=="互补"]
    assert len(complementary)==2
    assert json.loads(complementary[0]["原值"])=={"RQI":0,"PSSI":None}
    assert json.loads(complementary[1]["原值"])=={"RQI":None,"SRI":83}
