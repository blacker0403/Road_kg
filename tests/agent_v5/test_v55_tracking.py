"""Annual evidence comparison remains local, with no spatial inference from a label."""
from copy import deepcopy

import pytest
from pavement_knowledge.agent_v5.orchestration_v5_5 import tracking
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate

Q="请将两期检测的病害和指标变化做成跟踪台账，区分加密调查与可留作趋势观察的区间。"
A={"行号":"甲","年份":2018,"路线":"S906","地区":"东","方向":"上行","车道":"B",
   "路面":"水泥","起点m":400,"终点m":600,"PCI":95,"RQI":84,"横缝原列":0,"横缝单位":"米","检测方法":"同法"}
B={**A,"行号":"乙","年份":2019,"PCI":91.4,"RQI":86,"横缝原列":5.75}


def run(rows,*,provisional=False,followups=()):
    original=deepcopy(rows)
    item=dict(_calculate(Q,followups,rows,"",provisional=provisional))[tracking.TITLE]
    assert rows==original
    return item


def test_pair_reversed_order_zero_and_grade_are_independent():
    row=run([B,A])["rows"][0]
    assert row["前期行号"]=="甲" and row["行号"]=="乙"
    assert (row["PCI变化分"],row["横缝原列差"],row["RQI变化分"])==(-3.6,5.75,2)
    assert row["横缝前值"]==0 and row["横缝单位"]=="米"
    assert "加密" in row["调查安排"] and "加密" not in row["范围状态"]


@pytest.mark.parametrize("delta", [dict(方向="下行"),dict(车道="A"),dict(地区="西"),dict(路线="G80"),
                                   dict(起点m=401),dict(管理段="乙区"),dict(年份=None)])
def test_distinct_segments_or_incomplete_keys_are_not_paired(delta):
    table=run([A,dict(B,**delta)])["rows"]
    assert len(table)==2 and all(r.get("PCI变化分") is None for r in table)


@pytest.mark.parametrize("delta", [dict(路面="沥青"),dict(检测方法="复测"),dict(技术等级="二级公路")])
def test_different_bases_have_no_difference(delta):
    item=run([A,dict(B,**delta)])
    assert all(r.get("PCI变化分") is None and r.get("横缝原列差") is None for r in item["rows"])


@pytest.mark.parametrize("bad", [dict(横缝单位="处"),dict(横缝原列=None),dict(横缝原列=-1),dict(横缝原列="未提供")])
def test_raw_columns_never_fill_implicitly(bad):
    r=run([A,dict(B,**bad)])["rows"][0]
    assert r["横缝原列差"] is None and r["PCI变化分"]==-3.6


def test_duplicate_or_missed_year_is_disclosed():
    extra=dict(B,行号="丙",PCI=72)
    assert all(r.get("PCI变化分") is None for r in run([A,B,extra])["rows"])
    r=run([A,dict(B,年份=2020)])["rows"][0]
    assert r["间隔年"]==2 and "端点" in r["对照依据"]
    assert "逐年" not in r["调查安排"]


def test_provisional_and_unknown_units_never_confirm_a_site_or_quantity():
    r=run([dict(A,横缝单位=None),dict(B,横缝单位=None)],provisional=True)
    x=r["rows"][0]
    assert x["横缝原列差"]==5.75 and "待核" in x["横缝单位"]
    assert "待核" in x["范围状态"] and r["complete"] is False
    assert "待核" in r["summary"] and "同一" in r["summary"]


def test_cancellation_and_no_false_trigger():
    for ask in ["只列出PCI。","复核重复病害。","年度计划交接台账。","病害调查费用是多少？"]:
        assert tracking.TITLE not in dict(_calculate(ask,[],[A,B],""))
    assert tracking.TITLE not in dict(_calculate(Q,["只列出PCI。"],[A,B],""))
    assert tracking.TITLE not in dict(_calculate(Q,["取消病害跟踪。"],[A,B],""))


def test_positive_stable_survey_is_not_proof_of_no_damage():
    r=run([A,dict(B,PCI=95,横缝原列=0)])["rows"][0]
    assert "趋势" in r["调查安排"]
    assert "没有病害" not in r["调查安排"] and "正常" not in r["调查安排"]
