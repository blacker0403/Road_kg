"""Preserve well-defined comparisons when an amended model is underdetermined."""
from pavement_knowledge.agent_v5.orchestration_v5_5.longitudinal import analyze_longitudinal as run
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

OBS = [dict(行号="摘"+str(i),年份=y,路线="G777",方向="上行",车道="A",起点m=500,终点m=700,PCI=p)
       for i,(y,p) in enumerate([(2021,94),(2023,89),(2024,88)],1)]
FORM = """基期摘录 | 指标 | 向后年数
摘1 | PCI | 3
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定误差（分） | 假定覆盖率（%）
甲 | 固定扣分（分） | 7 | 1.5 | 2.5 | 83
乙 | 比例折减（%） | 8 | 4 | 1.2 | 74"""
EDIT = "基期摘录改为摘3，首年参数调整为新基期对应的参数。"
DUAL = "比较交通量年均增长与交通量不增长时的PCI衰减速率，外推未来若干年用于评估资金缺口。"


def test_unresolved_first_year_preserves_assumptions_but_not_the_original_path():
    def calc(*edits):
        return analyze_worksheet("比情景适用性",OBS,instructions=FORM,followups=list(edits))
    x=calc(EDIT)
    a,b=x["rows"]
    assert not x["complete"] and "83%" in x["summary"] and "74%" in x["summary"]
    assert a["假定误差分"]==2.5 and b["假定覆盖率百分数"]==74
    assert a["待核参数单位"]=="分" and b["待核参数单位"]=="%"
    assert "1.5" in a["条件终值式"] and "4%" in b["条件终值式"]
    assert all(r["目标年"]==2027 and not r.get("年末值") for r in (a,b))
    assert "不能" in x["summary"] and "假定" in x["summary"]
    y=calc(EDIT,"乙首年折减率改为5%。")
    assert y["rows"][0]["核验"]=="新首年参数待核" and y["rows"][-1]["年末值"]==77.04576
    assert not y["complete"]
    assert calc(EDIT,"撤销上次修改。")["rows"][0]["年末值"]==87


def _pair(x):
    return [r for r in x["rows"] if r["核查项"]=="交通条件对照"]


def test_compare_traffic_sensitivities_without_manufacturing_growth_or_completion():
    result=run(DUAL,OBS)
    no_growth,growth=_pair(result)
    assert not result["complete"]
    assert no_growth["历史年均降幅分"]==2 and no_growth["间隔年"]==3
    assert no_growth["缺测年份"]=="2022" and no_growth["情景"]=="交通不增长"
    assert no_growth["末次分"]==growth["末次分"]==88 and growth["情景"]=="交通增长"
    assert "δ" in growth["条件轨迹"] and "δ" not in no_growth["条件轨迹"]
    assert all(r.get("推演分") is None for r in (no_growth,growth))
    assert "轴载" in result["summary"] and "单价" in result["summary"]


def test_history_can_be_compared_without_using_future_or_cross_scope_observations():
    text = DUAL+"以2023年为基期。"
    rows=OBS+[dict(OBS[-1],车道="B",PCI=60),dict(OBS[-1],年份=2025,PCI=99)]
    result=run(text,rows)
    assert len(_pair(result))==2 and _pair(result)[0]["历史年均降幅分"]==2.5
    assert _pair(result)[0]["末次分"]==89
    assert not _pair(run(text,OBS+[OBS[1]]))
    assert not _pair(run(text,[dict(OBS[0],PCI口径="另一版"),*OBS[1:]]))
    assert not _pair(run(text,[OBS[0],OBS[-1]]))


def test_trend_reversal_is_not_an_observed_positive_loss():
    result=run(DUAL,[OBS[0],dict(OBS[-1],PCI=97)])
    assert _pair(result)[0]["历史年均降幅分"]==-1 and "回升" in result["summary"]
    assert "不增长" in result["summary"] and "增长" in result["summary"]
    assert not _pair(run("按交通量增长率10%外推PCI。",OBS))
