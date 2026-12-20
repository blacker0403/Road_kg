"""Synthetic decision boundaries. No standard thresholds are supplied by the system."""
from copy import deepcopy
import json
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

DATA=[dict(行号="摘5", 年份=2033, 路线="A", 长度m=80, PCI=90, 起点m=0, 终点m=80)]
SHEET="""基期摘录 | 指标 | 向后年数
摘5 | PCI | 3
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定误差（分） | 假定覆盖率（%）
甲 | 固定扣分（分） | 2.5 | 2.5 | 1 | 80
乙 | 比例折减（%） | 10 | 10 | 4 | 90"""


def project(text, *changes):
    result = analyze_worksheet(text,DATA,instructions=SHEET,followups=list(changes))
    json.dumps(result, allow_nan=False)
    assert len(result["rows"])==6
    return result


@pytest.mark.parametrize("op,year,score",[
    ("低于",2036,82.5), ("<",2036,82.5), ("不高于",2035,85), ("<=",2035,85), ("≤",2035,85)])
def test_first_crossing_uses_unrounded_year_ends_and_handles_equality(op,year,score):
    old = deepcopy(DATA)
    result = project(f"请标注首次触达年份，条件为PCI{op}85分。")
    a,b=result["rows"][:3],result["rows"][3:]
    assert {r["区间首次满足年"] for r in a}=={year}
    assert {r["首次满足分"] for r in a}=={score}
    assert {r["区间首次满足年"] for r in b}=={2034}
    assert [r["年份"] for r in a if r["触阈判定"]=="本期首次触达"]==[year]
    assert DATA==old


@pytest.mark.parametrize("q",["找出首次降至决策阈值年份", "触达PQI低于99的年份", "决策阈值为85",
                             "首次低于阈值，阈值为20或不高于，PCI阈值为30", "决策阈值为105", "首次低于阈值，阈值为20%"])
def test_ambiguous_or_unrelated_limit_does_not_consume_a_scenario_rate(q):
    result=project(q)
    assert all(r["触阈判定"]=="判据待核" and "区间首次满足年" not in r for r in result["rows"])
    assert "暂不指定" in result["summary"]
    assert result["rows"][2]["年末值"]==82.5


def test_base_already_hit_horizon_miss_and_corrected_boundary():
    r=project("首次低于阈值，PCI低于95分")
    assert r["rows"][0]["触阈判定"]=="基期已满足" and "不能判断此前" in r["summary"]
    r=project("首次低于阈值，PCI低于85分","阈值改为61.5分")
    assert all(w["区间首次满足年"] is None for w in r["rows"])
    assert "窗口以外" in r["summary"]
    r=project("首次低于阈值，PCI低于85分","阈值改为待定")
    assert all(w["触阈判定"]=="判据待核" for w in r["rows"])


def test_unknown_limit_is_a_candidate_list_not_a_positive_result():
    q="请筛出PCI低于该阈值的记录"
    for text in (q,q+"\n阈值为89，阈值为91",q+"\nRQI阈值为98",q+"\n阈值为91\n阈值改为待定"):
        r=analyze_table(text,DATA)
        assert r["evidence"]=={"provisional":True,"candidate_count":1}
        assert "不能认定命中" in r["summary"] and "未筛选" in r["rows"][0]["范围状态"]
    assert not analyze_table(q+"\n阈值为90",DATA)["rows"]
    assert analyze_table(q+"\n阈值为90\n阈值改为91",DATA)["rows"][0]["行号"]=="摘5"

def test_separate_numeric_and_operator_turns_revise_and_restore():
    text="列出PCI首次低于阈值的年份"
    r=project(text,"阈值为85分")
    assert r["rows"][0]["区间首次满足年"]==2036
    r=project(text,"阈值为85分","含等号")
    assert r["rows"][0]["区间首次满足年"]==2035
    r=project(text,"阈值为85分","含等号","撤销上次补充")
    assert r["rows"][0]["区间首次满足年"]==2036
    r=project("PCI首次不高于阈值，阈值为85","RQI阈值改为70")
    assert r["rows"][0]["区间首次满足年"]==2035
