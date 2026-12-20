"""Use comparisons to drive a bounded next step. Dates, costs and ranks keep distinct units."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.briefing import briefing
from pavement_knowledge.agent_v5.orchestration_v5_5.diagnosis import diagnose
from pavement_knowledge.agent_v5.orchestration_v5_5.screening import screen_needs


def row(i, year, score, delay=None):
    return dict(年份=year, 路线="S7", 地区="北区", 方向="上行", 车道="B", 行号=f"行{i}",
                起点m=i*200, 终点m=i*200+200, PCI=score, 交通延误车时=delay)


SAMPLE=("请比较两种方案的历史对照取样。方案甲以2019年为基准，2022年为对照；"
        "方案乙以2022年为基准、向前补取2017年作对照。请给出衔接表。")


def paired(q=SAMPLE, followups=(), rows=None):
    result=diagnose(q, rows or [row(5,2019,87),row(5,2022,81)],followups=followups)
    items={r["取样方案"]:r for r in result["rows"] if r.get("取样方案")}
    return result,items


def test_archive_selection_supersedes_the_default_and_is_not_a_new_measurement():
    answer,plans=paired(followups=["确认选方案乙，以2022年为基准。"])
    assert set(plans)=={"甲","乙"} and plans["乙"]["用户点选"]
    assert plans["乙"]["基准年"]==2022 and plans["乙"]["对照年"]==2017
    assert plans["乙"]["缺件年"]=="2017" and plans["乙"]["间隔年"]==5
    assert plans["甲"]["同址候选长度m"]==200
    assert not plans["甲"]["用户点选"] and plans["乙"]["同址候选长度m"] is None
    assert "优先核准现有" not in answer["summary"] and "不能还原" in answer["summary"]
    assert "点选乙" in answer["summary"] and "2017" in answer["summary"]
    brief=briefing([SAMPLE,"确认选方案乙。"],{"跨年与成因核查":answer["evidence"]},[])
    assert not any("采用哪种" in q for q in brief.questions)


@pytest.mark.parametrize(("suffix","picked"),[("改选方案甲。","甲"),("取消点选。",None),
                                      ("是否选方案甲？","乙"),("先不确定是否改选甲。","乙")])
def test_user_election_is_independent_of_mentions_and_approval(suffix,picked):
    answer,plans=paired(followups=["我选方案乙。",suffix])
    assert len(plans)==2
    assert [k for k,r in plans.items() if r["用户点选"]]==([picked] if picked else [])


def test_archives_need_unique_positions_and_consistent_basis():
    old=row(5,2019,80)
    for rows in ([old,dict(row(5,2022,88),地区="西区")],
                 [old,dict(old,行号="冲突"),row(5,2022,72)],
                 [old,dict(row(5,2022,80),评分版本="另版")]):
        answer,plans=paired(rows=rows,followups=["选甲。"])
        assert "待核" in plans["甲"]["口径状态"] and "直接可比" not in plans["甲"]["口径状态"]
        assert "点选甲" in answer["summary"]


def test_missing_option_and_modified_endpoint_are_not_silently_replaced():
    for follow in ("选方案丙。","我选方案乙，改用2016年为对照。"):
        answer,plans=paired(followups=[follow])
        assert "待核" in answer["summary"] and not any(r["用户点选"] for r in plans.values())
        assert "优先核准现有" not in answer["summary"]


def test_a_selected_period_can_be_bound_without_inventing_temporal_data():
    q=SAMPLE.replace("甲","X").replace("乙","Y")
    result,plans=paired(q,["确认选方案Y，以2022年为基准向前补取2017年数据作对照。"])
    assert plans["Y"]["用户点选"] and plans["Y"]["对照行"] is None
    assert plans["Y"]["基准行"]=="行5" and "2017" in result["summary"]


TRAFFIC="窗口有限，按PCI和交通干扰比较病害优先与干扰小优先，给出施工顺序建议。"


def test_conditional_work_order_handles_real_zero_and_distinct_cost_and_severity():
    rows=[row(1,2022,70,22),row(2,2022,83,0),row(3,2022,83,12)]
    result=screen_needs(TRAFFIC,rows)
    assert [x["病害复核位次"] for x in result["rows"]]==[1,2,2]
    assert [x["低干扰位次"] for x in result["rows"]]==[3,1,2]
    assert "行1" in result["summary"] and "行2" in result["summary"]
    assert "排除" in result["summary"] and not result["complete"]


def test_partial_or_bad_delay_data_is_not_a_valid_low_impact_rank():
    rows=[row(1,2022,84,0),row(2,2022,71,-1),row(3,2022,80)]
    result=screen_needs(TRAFFIC,rows)
    assert [x["病害复核位次"] for x in result["rows"]]==[3,1,2]
    assert all(x["低干扰位次"] is None for x in result["rows"])
    assert "行2" in result["summary"] and "延误" in result["summary"]


def test_separate_directions_and_duplicate_positions_do_not_compete():
    rows=[row(1,2024,73,23),row(2,2024,84,17),dict(row(3,2024,15,1),方向="下行")]
    result=screen_needs(TRAFFIC,rows)
    assert [x["低干扰位次"] for x in result["rows"]]==[2,1,None]
    repeated=screen_needs(TRAFFIC,[*rows,rows[0].copy()])
    assert all(x["低干扰位次"] is None for x in repeated["rows"])
    assert not screen_needs("只列PCI和原表等级",rows)["applicable"]
