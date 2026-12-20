"""Synthetic contracts for row selectors, full comparisons and amount periods."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


def sample():
    return [dict(年份=y,行号=str(i),路线="G91",方向="上行",车道="A",起点m=0,终点m=80,长度m=80,
                 技术等级=grade,原表PCI等级=label,路面="沥青",PCI=score,RQI=88,RDI=None)
            for i,(y,grade,label,score) in enumerate([
                (2015,"一级公路","",87),(2016,"","良",90),(2017,"二级公路","中",88),(2018,"-","良",None)])]


@pytest.mark.parametrize("query,expected",[
    ("筛出技术等级字段为空的记录，逐条列出桩号。",["1","3"]),
    ("仅列技术等级非空的记录和起讫桩号。",["0","2"]),
    ("挑出原表PCI等级为空的区段。",["0"]),
    ("请筛出路面类型缺失的记录。",[]),
    ("筛选出车道号未填的记录。",[]),
    ("筛出方向栏为空白的记录。",[]),
    ("请列出PCI缺测的记录。",["3"]),
])
def test_column_presence_is_not_a_filter_on_all_scores(query,expected):
    result=analyze_table(query,sample())
    assert result["applicable"] and [r["行号"] for r in result["rows"]]==expected
    assert f"结果 {len(expected)} 条" in result["summary"]


def test_absent_column_cannot_establish_an_empty_cell():
    data=sample()
    for row in data:
        del row["技术等级"]
    result=analyze_table("列出技术等级未填的行",data)
    assert result["applicable"] and not result["complete"] and not result["rows"]
    assert "未提供技术等级列" in result["summary"] and "不能" in result["summary"]


def test_only_named_fields_affect_the_selector_and_the_aggregate():
    result=analyze_table("筛出技术等级为空的记录，再按方向统计RQI均值和有效记录数。",sample())
    assert {r["年份"]:r["RQI有效数"] for r in result["rows"]}=={2016:1,2018:1}
    assert "技术等级" in result["summary"] and "2条" in result["summary"]


def test_listing_missing_and_filled_status_does_not_filter():
    result=analyze_table("逐条标注技术等级已填或未填，保留全部检测记录。",sample())
    assert len(result["rows"])==4


def test_source_column_collision_is_not_a_missing_grade():
    rows=[dict(sample()[0],technical_grade="三级公路")]
    result=analyze_table("筛出技术等级为空的记录",rows)
    assert not result["complete"] and not result["rows"] and "冲突" in str(result["warnings"])


@pytest.mark.parametrize("period",["逐年","按年","分年度","每年","各年"])
def test_difference_series_is_independent_from_a_list_of_positive_years(period):
    result=analyze_table(f"{period}计算PCI与RQI的差值，列出哪些年份PCI高于RQI。",sample())
    assert [r["PCI-RQI"] for r in result["rows"]]==[-1,2,0,None]
    assert [r["PCI高于RQI"] for r in result["rows"]]==["否","是","否",None]
    assert result["evidence"]["comparison"]["greater_years"]==[2016]
    assert result["evidence"]["comparison"]["compared"]==3


def test_explicit_hit_only_comparison_remains_restricted():
    result=analyze_table("筛出PCI高于RQI的年份，只列命中记录中PCI与RQI的差值。",sample())
    assert [r["年份"] for r in result["rows"]]==[2016]


def test_only_yearly_negatives_and_missing_pairs_are_exposed():
    result=analyze_table("逐年列出PCI与RQI差值，指出哪年PCI高于RQI。",sample()[2:])
    assert [r["PCI-RQI"] for r in result["rows"]]==[0,None]
    assert result["evidence"]["comparison"]["greater_count"]==0


def test_empty_grade_list_is_a_complete_local_result(tmp_path):
    app=Assistant(tmp_path/"state")
    data="年份,路线,方向,起点m,终点m,长度m,技术等级,PCI,RDI\n2020,S87,全幅,0,120,120,一级公路,97,-\n"
    pid=app.import_project("test.csv",data.encode(),"合成","m")["project_id"]
    sid=app.create_session(pid)
    result=app.chat("筛出技术等级字段为空的记录，逐条给出起讫桩号和长度。",session_id=sid)
    assert "技术等级" in result["answer"] and "结果 0 条" in result["answer"]
    assert not result["artifacts"] and result["delivery_status"]=="delivered"

def test_presence_excludes_unavailable_formula_results():
    result=analyze_table("筛出技术等级非空的区段。",[dict(sample()[0],技术等级="公式结果不可用")])
    assert not result["rows"] and not result["complete"]
