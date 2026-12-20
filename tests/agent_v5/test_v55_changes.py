"""Local synthetic turn comparisons only."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.changes import compare_turns

WORK = "工作单与情景试算"
OBS = "指标与原表核查"


def diff(a, b, title=WORK):
    return compare_turns({title:a}, {title:b})


def test_sparse_preference_and_real_zero_are_distinct_from_missing():
    a = [dict(组合="甲", 资源上限=30, 资源单位="万元", 余量=0, 核验="可行", 目标优选=True),
         dict(组合="乙", 资源上限=30, 资源单位="万元", 余量=None, 核验="待定")]
    b = [dict(组合="乙", 资源上限=20, 资源单位="万元", 余量=0, 核验="可行", 目标优选=True),
         dict(组合="甲", 资源上限=20, 资源单位="万元", 余量=-10, 核验="超限")]
    result = diff(a,b)
    changes = {(r["对象"],r["字段"]):(r["上轮"],r["本轮"]) for r in result["rows"]}
    assert changes["组合=甲","目标优选"] == (True,False)
    assert changes["组合=乙","目标优选"] == (False,True)
    assert changes["组合=乙","余量"] == (None,0)
    assert changes["组合=甲","核验"] == ("可行","超限")
    assert "资源上限" in result["summary"] and "万元" in result["summary"]
    assert all(type(n) is int for n in result["evidence"].values())


def test_duplicate_or_changed_unit_never_pairs_and_does_not_hide_other_year():
    a = [dict(方案="甲",年度=y,余额=2,金额单位="元") for y in range(2023,2026)]
    b = [{**r,"余额":0} for r in a]
    b[1]["金额单位"]="万元"
    result = diff(a+[a[0]],b)
    assert result["evidence"]["changed"] == 1 and result["evidence"]["unpaired"] == 2
    assert "2025" in next(r["对象"] for r in result["rows"] if r["字段"]=="余额")


def test_group_reorder_and_scope_are_separate_from_new_columns():
    a = [dict(类型="分组统计",年份=2025,路线="合成线",方向=d,行号="甲、乙",PCI均值=77) for d in ("上行","下行")]
    b = [{**r,"行号":"乙、甲"} for r in reversed(a)]
    assert diff(a,b,OBS)["rows"] == []
    b[0]["PCI均值"]=88
    b[0]["PCI有效数"]=2
    b[1]["方向"]="全幅"
    result = diff(a,b,OBS)
    assert {r["变化"] for r in result["rows"]} == {"值变化","新增列","范围新增","范围移出"}
    assert "合成线" not in json.dumps(result["evidence"],ensure_ascii=False)


@pytest.mark.parametrize(("title","key","field"), [
    ("分项复核顺序",dict(行号="甲",年份=2024,方向="上行"),"先核指标"),
    ("基准与假设对照",dict(核查项="局部情景",来源="甲、乙",年份=2025,指标="PCI"),"假设值分"),
    ("跨资料核对底稿",dict(核查事项="版本更正",行号="甲"),"核对状态"),
    (WORK,dict(方案="甲",年度=2024,单位="万元"),"余额"),
    (WORK,dict(情景="甲",年份=2025,指标="PCI",基期年份=2024),"年末值"),
    (OBS,dict(类型="假设长度加权",指标="PCI",行号="甲、乙"),"桥梁加权均值"),
])
def test_specific_keys(title,key,field):
    result = diff([{**key,field:1}],[{**key,field:2}],title)
    assert [(r["字段"],r["上轮"],r["本轮"]) for r in result["rows"]] == [(field,1,2)]


def test_scope_only_and_bounded_output():
    values = [dict(行号=str(i),年份=2025,PCI=30) for i in range(1000)]
    result = diff(values,[{**r,"PCI":50} for r in values],"分项复核顺序")
    assert result["evidence"]["changed"] == 1000
    assert len(result["rows"]) <= 200 and len(result["summary"]) <= 300
    assert result["evidence"]["omitted"] == 1000-len(result["rows"])
    assert not compare_turns({}, {})["summary"]


def test_same_source_multiple_scenario_years_and_ambiguous_measurements():
    a = [dict(来源="单元甲",指标="PCI",基期年=2024,情景年份=y,下界=80) for y in (2025,2026)]
    b = [a[0],{**a[1],"下界":72}]
    assert diff(a,b)["evidence"]["changed"] == 1
    missing = diff([dict(年份=2025,PCI=30)],[dict(年份=2025,PCI=60)],"分项复核顺序")
    assert missing["evidence"]["unpaired"] == 1 and not missing["evidence"]["changed"]


def test_comparison_respects_source_membership_and_no_automatic_acceptance():
    a = dict(类型="分组统计",年份=2025,路线="测试",方向="上行",行号="甲、乙",PCI均值=75)
    b = {**a,"行号":"甲、丙"}
    result = diff([a],[b],OBS)
    assert result["evidence"]["membership"] == 1
    assert not diff([a],[a],OBS)["summary"]
    assert not diff([a],[b],"跨轮变化")["rows"]


def test_row_provenance_cannot_switch_candidate_without_warning():
    a = dict(组合="甲",来源="1",资源上限=30)
    result = diff([a],[{**a,"来源":"2","资源上限":50}])
    assert result["evidence"]["unpaired"] and not result["evidence"]["changed"]

@pytest.mark.parametrize("title,values,key",[
    ("现场排查与处置约束",dict(核查项="方向偏差排查",路径="同步调档",起点m=0,终点m=200),"调档等待工作日"),
    ("逐段判据与分向需求",dict(核查项="中修需求",判据指标="PCI",行号="A"),"判据界值"),
    ("养护等待期轨迹与累计损失",dict(来源="A",指标="RQI",推演年=2027,基期年=2023),"累计损失分年"),
    ("空间覆盖与插补核查",dict(核查项="内部空档",起点m=0,终点m=200,指标="PCI"),"空档米"),
    ("预测指标覆盖与检测条件复核",dict(核查项="年度预测覆盖",来源="A",年份=2028,情景="乙",指标="PCI"),"年末值"),
    ("同址病害与指标跟踪",dict(前期行号="A",行号="B",前期年份=2021,年份=2022),"横缝原列差"),
])
def test_schema_key_is_also_enabled_in_comparison(title,values,key):
    result=diff([{**values,key:0}],[{**values,key:1}],title)
    change,=result["rows"]
    assert change["表名"]==title and (change["上轮"],change["本轮"])==(0,1)
    assert change["字段"]==key and change["变化"]=="值变化"
