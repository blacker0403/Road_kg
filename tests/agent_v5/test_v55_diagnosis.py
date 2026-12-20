"""Fictional rows for local longitudinal and cause checks."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.diagnosis import diagnose


def obs(year, score, **fields):
    return {"行号":f"编号{year}","路线":"合成路线","管理段":"甲","地区":"虚构区域","方向":"上行",
            "车道":"A","路面":"沥青","技术等级":"一级","构造物":"路基","起点m":100,"终点m":200,
            "年份":year,"PCI":score, **fields}


def test_observed_deltas_reversal_peak_and_only_counts_in_evidence():
    rows = [obs(y,v) for y,v in [(2023,78),(2020,80),(2021,78),(2022,79)]]
    r = diagnose("跨年PCI突变归因，核查修复效果和测量误差",rows)
    assert r["applicable"] and not r["complete"]
    assert [x["变化分"] for x in r["rows"]] == [-2,1,-1]
    assert [x["反转"] for x in r["rows"]] == [False,True,True]
    assert [x["最大绝对变化"] for x in r["rows"]] == [True,False,False]
    assert all(type(v) is int for v in r["evidence"].values())
    assert "合成路线" not in json.dumps(r["evidence"],ensure_ascii=False)
    assert all(type(v) in (str,int,float,bool,type(None)) for x in r["rows"] for v in x.values())


def test_gap_is_not_an_observation_or_intervention():
    r = diagnose("跨年PCI波动异常，假设2021年实施罩面。", [obs(2020,80),obs(2023,77)])
    x, = r["rows"]
    assert (x["间隔年"],x["年均变化分"],x["缺测年份"]) == (3,-1,"2021、2022")
    assert "2021" in x["干预情景"] and "待核" in x["干预情景"]
    assert not x["反转"] and "不能" in r["summary"]


@pytest.mark.parametrize("k", ["路线","管理段","地区","方向","车道","路面","技术等级","构造物","起点m","终点m","PCI口径","PCI单位"])
def test_no_pair_across_different_identity_or_unit(k):
    after = obs(2022,86,**{k:300 if k.endswith("m") else "其他"})
    r = diagnose("历史数据断裂及PCI逐年变化", [obs(2021,90),after])
    assert r["warnings"] and not any(x.get("变化分") is not None for x in r["rows"])


def test_duplicate_year_is_a_barrier_and_missing_score_keeps_zero():
    dup = diagnose("跨年PCI波动异常", [obs(2019,70),obs(2020,90),obs(2020,70),obs(2021,55)])
    assert dup["warnings"] and dup["evidence"]["comparisons"]==0
    r = diagnose("跨年PCI波动异常", [obs(2019,0),obs(2020,None),obs(2021,3)])
    assert any(x.get("变化分")==3 and x["缺测年份"]=="2020" for x in r["rows"])


def test_design_and_cause_hypotheses_are_not_goals():
    r = diagnose("对比设计指标和复测PCI，分析性能恢复达标率，区分气候、超载和施工质量。",
                 [obs(2020,95),obs(2024,80)],instructions="候选工作假定恢复量20分。")
    assert all(k in r["summary"] for k in ("达标率","设计","气候","轴载","施工","复测"))
    assert not r["complete"] and r["rows"][0]["变化分"]==-15


def test_tunnel_budget_and_real_structure_separate_from_time_baseline():
    r = diagnose("分析隧道内外空间差异，假设洞内外分段补测费用约3.6万元、工期约7天。"
                 "以2020年PCI或2021至2023三年均值做基准。",
                 [obs(2020,91),obs(2021,None),obs(2022,82),obs(2023,84)],
                 followups=["我选三年均值做基准。"])
    assert all(k in r["summary"] for k in ("路基","分界","3.6万元","7天","83","2021","单年","指定"))


def test_ramp_responsibility_is_conditional_and_routine_statistics_are_not_duplicated():
    rows=[obs(2023,91),obs(2023,83,起点m=200,终点m=300)]
    r=diagnose("匝道与主线车辙差异，请判定成因和经费列支渠道。",rows)
    assert "质保" in r["summary"] and "养护" in r["summary"] and "轴载" in r["summary"]
    assert not r["complete"] and r["rows"]
    assert not diagnose("逐年分方向统计PCI均值",rows)["applicable"]
    assert not diagnose("跨年PCI波动异常",rows*500)["applicable"]


def test_other_units_or_multiple_sites_do_not_create_score_or_engineering_facts():
    rows = [obs(2021,80,PCI单位="毫米"),obs(2023,77,PCI单位="毫米")]
    result = diagnose("逐年PCI波动异常",rows)
    assert not result["evidence"]["comparisons"] and result["warnings"]
    rows = [obs(y,80,车道=lane) for y in (2020,2022) for lane in ("A","B")]
    result = diagnose("跨年PCI波动异常，假设2021年施工中修。",rows)
    assert result["evidence"]["comparisons"]==2
    assert not any("干预情景" in x for x in result["rows"])
    assert any("范围" in w for w in result["warnings"])


def test_intervening_attribute_change_prevents_bridging_a_gap():
    rows = [obs(2020,80),obs(2021,None,路面="水泥"),obs(2022,75)]
    result = diagnose("跨年波动异常，分析PCI。", rows)
    assert not result["evidence"]["comparisons"]


def test_all_observed_scales_are_reported_even_when_several_have_tied_peaks():
    rows=[obs(y,100,PQI=value,RDI=90,PBI=100) for y,value in enumerate([89,90,89,90],2019)]
    result = diagnose("跨年断裂点排查，核查PCI、RDI、PQI、PBI及维修记录衔接。",rows)
    assert all(f in result["summary"] for f in ("PCI","PQI","RDI","PBI"))
    assert "持平" in result["summary"] and "连续" in result["summary"]

def test_sampling_endpoints_hide_reversal_use_real_time_and_never_impute():
    rows=[obs(2027,76),obs(2023,80),obs(2024,68)]
    q="按历史对照取样，逐年区分端点截面和中间截面。"
    r=diagnose(q,rows,followups=["采用多截面对照"])
    sample=[w for w in r["rows"] if w.get("核查项")=="取样截面对照"]
    assert len(sample)==1
    assert sample[0]["中间年"]==2024 and sample[0]["端点线性参照分"]==79
    assert sample[0]["中间偏离分"]==-11 and sample[0]["端点净变分"]==-4 and sample[0]["两段反向"]
    assert "新增检测" in r["summary"] and "2024年观测" in r["summary"]
    for bad in ([rows[0],rows[1]],rows+[rows[-1]],rows[:-1]+[obs(2024,None)],
                rows[:-1]+[obs(2024,62,方向="下行")],rows[:-1]+[obs(2024,62,检测单位="另一家")]):
        assert not any("中间偏离分" in w for w in diagnose(q,bad)["rows"])
