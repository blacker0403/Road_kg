from decimal import Decimal

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table

NOTE = ("按各年所有方向分别处理。委托附带统计要求（逐年分别列出）\n"
        "PCI，按原表分级统计优良记录占全部有效分级记录的百分比。各项说明有效分母，检测长度按公里列报。")


def record(i, grade, length, **kwargs):
    return {**dict(行号=f"甲{i}",路线="S9",地区="东",年份=2031,方向="下行",起点m=i*1000,
                   终点m=i*1000+length,长度m=length,PCI=99,原表PCI等级=grade),**kwargs}


def test_grade_count_basis_uses_original_grades_and_separates_lengths():
    records=[record(1,"优",200,PCI=5), record(2,"良",100,PCI=None), record(3,"次",700),
             record(4,"待核",20),record(5,"-",80), record(6,"中",50,方向="上行")]
    result = dict(_calculate("请按方向统计PCI优良率和相应检测长度。", [], records, NOTE))["指标与原表核查"]
    rows={r["方向"]:r for r in result["rows"] if r["类型"]=="分组统计"}
    row=rows["下行"]
    assert (row["PCI优良数"],row["PCI等级有效数"],row["PCI优良率%"])==(2,3,66.67)
    assert row["PCI等级待核数"]==2 and row["PCI有效数"]==4
    assert row["长度km"]==1.1 and "长度占比%" not in row
    assert rows["上行"]["PCI优良率%"]==0 and "不按分值补级" in result["summary"]
    assert "甲1" not in str(result["evidence"])


def test_grade_rates_missing_labels_and_zero_denominator_are_not_failures_of_rating():
    rows=[record(0,"-",55),record(1,"未检测",90)]
    plain=analyze_table("请按方向给出PCI优良率。",rows)
    assert plain["rows"][0]["PCI等级有效数"]==0 and plain["rows"][0]["PCI优良率%"] is None
    assert plain["warnings"]
    rows[0]["原表PCI等级"]="良"
    rows[0]["PCI等级"]="中"
    assert analyze_table("统计PCI优良率",rows)["rows"][0]["PCI优良率%"] is None


def test_length_share_does_not_replace_record_share_or_cross_basis_and_years():
    rows=[record(1,"优",100),record(2,"中",300),record(3,"良",300,年份=2030),record(4,"差",170,PCI口径="旧")]
    result=analyze_table("按年度、方向统计PCI优良率与按长度计算的优良率。",rows)
    group=next(r for r in result["rows"] if r.get("记录数")==2)
    assert group["PCI优良率%"]==50 and group["PCI优良长度占比%"]==25
    assert group["PCI等级有效长度m"]==400
    assert next(r for r in result["rows"] if r.get("PCI口径")=="旧")["PCI优良率%"]==0
    assert next(r for r in result["rows"] if r.get("年份")==2030)["PCI优良率%"]==100
    assert not any("PCI优良率%" in r for r in analyze_table("按方向求PCI均值。",rows)["rows"])


def test_missing_original_score_does_not_consume_another_rating_scale():
    rows=[record(1,"优",100,原表PQI等级="差"),record(2,"次",100,原表PQI等级="中")]
    assert analyze_table("按方向统计PQI优良率。",rows)["rows"][0]["PQI优良率%"]==0
    rows=[record(i,"优" if i==0 else "差",100) for i in range(32)]
    value=analyze_table("按方向统计PCI优良率。",rows)["rows"][0]["PCI优良率%"]
    assert Decimal(str(value))==Decimal("3.13")


def test_weighted_grade_rate_is_local_to_its_metric_even_in_parallel_commissions():
    rows=[record(0,"优",10,原表PQI等级="中",PQI=20),record(1,"中",30,原表PQI等级="良",PQI=76)]
    q="按方向给出PCI优良率，同时按长度计算PQI优良率。"
    g=analyze_table(q,rows)["rows"][0]
    assert g["PCI优良率%"]==50 and g["PQI优良长度占比%"]==75
    assert "PCI优良长度占比%" not in g and "长度占比%" not in g
