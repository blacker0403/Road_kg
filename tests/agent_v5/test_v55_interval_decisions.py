"""Evidence pairs and survey sequencing with changed, missing and conflicting inputs."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table
from pavement_knowledge.agent_v5.orchestration_v5_5.operation_windows import analyze_operations
from pavement_knowledge.agent_v5.orchestration_v5_5.longitudinal import analyze_longitudinal

SERIES = [dict(行号=f"摘{i}", 年份=y, 路线="S77", 方向="下行", 车道="D", 起点m=100,
               终点m=260, 长度m=160, PCI=s) for i,(y,s) in
          enumerate([(2020,98),(2023,85),(2024,80),(2025,88),(2026,82)],1)]


@pytest.mark.parametrize("condition,hits", [
    ("下降超过5",[2026]), ("下降不低于5",[2024,2026]), ("上升超过5",[2025]),
    ("变化绝对值超过5",[2025,2026]), ("降幅超过6",[]), ("年均降幅超过5",[2026]),
])
def test_adjacent_year_screens_use_the_change_not_a_score_or_a_gap(condition,hits):
    r = analyze_table("请列出同桩号相邻年度PCI"+condition+"的区段，给出前后值。", SERIES)
    assert [row["年份"] for row in r["rows"]]==hits
    for row in r["rows"]:
        assert row["前期年份"] == row["年份"]-1
        assert row["前期PCI"] - row["PCI"] == -row["PCI变化"]
        if "降" in condition:
            assert row["PCI降幅"] == -row["PCI变化"]
        elif "上升" in condition:
            assert row["PCI变化"]>0


def test_actual_year_distance_is_retained_when_requested_and_no_pair_bridges_missing_data():
    q = "列出历次观测PCI下降超过5的区段"
    assert [x["年份"] for x in analyze_table(q,SERIES)["rows"]]==[2023,2026]
    assert [x["年份"] for x in analyze_table(q.replace("下降","年均降幅"),SERIES)["rows"]]==[2026]
    for bad in (dict(SERIES[3],PCI=None), dict(SERIES[3],车道="E"), dict(SERIES[3],PCI口径="复算")):
        rows = [*SERIES[:3],bad,SERIES[4]]
        assert not analyze_table("筛出相邻年份PCI下降超过5的区段",rows)["rows"]


def test_zero_is_a_real_baseline_and_does_not_become_missing():
    rows=[dict(SERIES[2], PCI=0), SERIES[3]]
    r=analyze_table("列出相邻年度PCI上升超过10的区段",rows)
    assert r["rows"][0]["前期PCI"]==0 and r["rows"][0]["PCI变化"]==88


ASK=("比较交通量年均增长和交通量不增长，分别设定衰变速率，外推未来三年PCI。")


def test_requested_stress_paths_are_labelled_and_reproducible_not_attributed_to_traffic():
    result=analyze_longitudinal(ASK,SERIES)
    simulated=[r for r in result["rows"] if r["核查项"]=="交通敏感性试算"]
    assert len(simulated)==6 and not result["complete"]
    assert {r["推演年"] for r in simulated}=={2027,2028,2029}
    assert all(r["knowledge_kind"]=="model_prediction" and r["末次分"]==82 for r in simulated)
    rates={r["情景"]:r["假设年降幅分"] for r in simulated}
    assert rates["交通不增长"]==pytest.approx(16/6) and rates["交通增长"]==6
    assert [r["试算分"] for r in simulated if r["推演年"]==2029]==[74,64]
    assert "因果" in result["summary"] and "压力" in result["summary"]


def test_stress_paths_require_permission_for_assumptions_and_a_supported_single_scope():
    for q,rows in [(ASK.replace("分别设定衰变速率","只核历史年均降幅"),SERIES),
                   (ASK+"不要假设速率。",SERIES),(ASK+"以2024年为基期。",SERIES[:1]),
                   (ASK,SERIES+[SERIES[2]]), (ASK+"交通量增长率为3%。",SERIES)]:
        assert not any(r["核查项"]=="交通敏感性试算" for r in analyze_longitudinal(q,rows)["rows"])
    r=analyze_longitudinal(ASK+"以2024年为基期。",SERIES)
    trial=[x for x in r["rows"] if x["核查项"]=="交通敏感性试算"]
    assert trial and max(x["推演年"] for x in trial)==2027 and max(x["假设年降幅分"] for x in trial)==5


def test_no_unlicensed_horizon_or_extrapolation_below_zero():
    rows=[*SERIES[:-1],dict(SERIES[-1],PCI=12)]
    trial=analyze_longitudinal(ASK,rows)
    assert all(r.get("试算分",0)>=0 for r in trial["rows"])
    assert "越界" in trial["summary"]
    long=analyze_longitudinal(ASK.replace("未来三年","未来101年"),SERIES)
    assert not any(r["核查项"]=="交通敏感性试算" for r in long["rows"])


SURVEY=("两段不能同时安排，请按扩展风险和交通影响比较补测顺序。"
        "假设C方案对摘2做横缝补测，封闭一条车道3天，日均延误成本900元；"
        "假设D方案对摘5补测，封闭路肩2天，日均延误成本500元。"
        "假设横缝当前扩展速率4m/日，坑槽扩展速率0.2米/天。")
AMEND="横缝扩展速率修正为7米/日仅适用于摘5，摘2的横缝扩展速率改为2m/日。"


def waited(*turns, rows=SERIES, text=SURVEY):
    result=analyze_operations(text,rows,followups=turns)
    return [r for r in result["rows"] if r["核查项"]=="补测等待"],result["summary"]


def test_two_orderings_keep_daily_totals_and_separate_damage_categories():
    rows,notes=waited(AMEND)
    assert len(rows)==4 and all(r["累计延误成本元"]==3700 for r in rows)
    answers={(r["顺序"],r["病害"]):(r["等待行号"],r["等待天数"],r["等待增量米"]) for r in rows}
    assert answers=={("C→D","横缝"):("摘5",3,21),("D→C","横缝"):("摘2",2,4),
                    ("C→D","坑槽"):("摘5",3,.6),("D→C","坑槽"):("摘2",2,.4)}
    assert "D→C" in notes and "第3天" in notes and "3700元" in notes
    assert "不跨病害" in notes and "交通量" in notes
    assert waited(AMEND,"撤销上次变更")[0]==waited()[0]


@pytest.mark.parametrize("turn", ["摘2的横缝扩展速率改为1平方米/日","摘2的横缝扩展速率改为2m/日，摘2的横缝扩展速率改为3m/日",
                                  "横缝扩展速率改为8米/日仅适用于摘5"])
def test_unknown_unit_conflict_or_new_scope_cannot_reuse_the_previous_rate(turn):
    rows,_=waited(turn)
    x=next(r for r in rows if r["等待行号"]=="摘2" and r["病害"]=="横缝")
    assert x["等待增量米"] is None
    assert next(r for r in rows if r["等待行号"]=="摘2" and r["病害"]=="坑槽")["等待增量米"]==.4


def test_dates_and_rates_never_move_between_unpaired_work():
    for data,text in [(SERIES[:3],SURVEY), (SERIES+[SERIES[1]],SURVEY),
                      (SERIES,SURVEY.replace("封闭路肩2天","投入2工日")),
                      (SERIES,SURVEY.replace("摘5","摘2"))]:
        assert not waited(rows=data,text=text)[0]
