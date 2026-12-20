"""A declaration can extend a review without changing the observed population."""
import csv
from copy import deepcopy
from io import StringIO

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant, _calculate
from pavement_knowledge.agent_v5.orchestration_v5_5.scope import select
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table

TITLE = "跨期基准与外部条件复核"
BASE = "按年份和方向统计原表RQI最小值，核对旧基准是否失效，给出需要重建基准的区间。"
EVENT = "2025年沿线三处互通已完工通车，请将它们纳入基准复核。"
SITE = "2023年G888上行K5+100至K5+300新建收费站已通车，纳入基准复核。"


def records():
    return [dict(行号=f"单元{i}", 原表行号=i+1, 年份=y, 路线="G888", 管理段="模拟", 方向=d,
                 车道="A", 起点m=lo, 终点m=lo+200, 长度m=200, 路面="沥青", RQI=91-i/2,
                 重型车比例=10+(y-2022)*2, 极端低温天数=0)
            for i,(y,d,lo) in enumerate(((y,d,x) for y in (2022,2023) for d in ("上行","下行")
                                       for x in (5000,5200,5400)),1)]


def audit(data, *changes, question=BASE):
    return dict(_calculate(question, list(changes), data, ""))[TITLE]


def test_declared_event_is_not_an_observation_or_a_completion_filter():
    data = records()
    for row in data:
        row["完工状态"] = "在建"
    original = deepcopy(data)
    a = analyze_table(BASE, data)
    b = analyze_table(BASE+"\n"+EVENT, data)
    assert a["rows"] == b["rows"] and "完工状态" not in b["summary"] and "明确已完工" not in b["summary"]
    assessed = audit(data, EVENT)
    events = [r for r in assessed["rows"] if r["类型"]=="设施变更"]
    assert len(events) == 1 and events[0]["设施"] == "三处互通" and events[0]["陈述年份"] == 2025
    assert events[0]["关联状态"] == "待定位" and events[0]["关联记录数"] is None
    assert "三处互通" in assessed["summary"] and "启用日期" in assessed["summary"]
    assert all(r.get("关联设施") is None for r in assessed["rows"])
    assert data == original and not assessed["complete"]


def test_anchored_facility_uses_positive_overlap_without_narrowing_source():
    data = records()
    selection = select([BASE,SITE], data)
    assert selection.rows == data
    report = audit(data, SITE)
    affected = [r for r in report["rows"] if r.get("关联设施")]
    assert len(affected) == 4
    assert {(r["方向"],r["起点m"]) for r in affected} == {("上行",5000),("上行",5200)}
    assert all(r["重叠m"] == 100 and "待核" in r["基准判断"] for r in affected)
    assert report["rows"][0]["关联记录数"] == 4
    assert "不计入" in report["summary"]


@pytest.mark.parametrize("event", [
    "2020年下行新建互通已通车。", "上行K5+000至K5+200新建枢纽已通车。",
    "G888 K5+000至K5+200新建收费站已通车。",
    "G888上行K5+100至K5+300及K5+400至K5+500互通通车。",
    "G888上行K5+300至K5+100互通通车。",
])
def test_missing_or_ambiguous_event_keys_do_not_spread_to_whole_route(event):
    out = audit(records(), event)["rows"]
    assert out[0]["关联状态"] == "待定位"
    assert not any(r.get("关联设施") for r in out)


def test_nonoverlap_is_zero_not_undetermined():
    out = audit(records(), "G888上行K5+600至K5+900新建互通通车。")["rows"]
    assert out[0]["关联记录数"] == 0 and out[0]["关联状态"] == "无正长交集"


def test_raw_changes_are_scoped_to_one_direction_and_site():
    data = records()
    report = audit(data)
    assert len(report["rows"]) == len(data)
    by_id = {r["行号"]:r for r in report["rows"]}
    assert by_id["单元7"]["前期行号"] == "单元1" and by_id["单元10"]["前期行号"] == "单元4"
    assert by_id["单元7"]["重型车比例变化"] == 2 and by_id["单元7"]["极端低温天数变化"] == 0
    assert by_id["单元1"]["重型车比例变化"] is None and "历史" in by_id["单元1"]["基准判断"]
    assert "实质" in report["summary"] and "同季" in report["summary"]


@pytest.mark.parametrize("extra", [
    {"方向":None},{"年份":None},{"起点m":5500},{"车道":"B"},{"管理段":"东"},
    {"评分版本":"新版"},{"长度m":100},{"PCI口径":"重算"},{"路面":"水泥"},
])
def test_noncomparable_and_missing_keys_never_get_paired(extra):
    a,b = records()[0::6]
    b.update(extra)
    out = audit([a,b])["rows"]
    assert len(out) == 2 and all(r["前期行号"] is None and r["重型车比例变化"] is None for r in out)


def test_ambiguous_year_and_valid_zero():
    a,b = records()[0::6]
    first = dict(a,行号="重复")
    out = audit([a,first,b])["rows"]
    assert not any(r["前期行号"] for r in out)
    a.update(重型车比例=None,极端低温天数=0)
    b.update(重型车比例=0,极端低温天数=3)
    last = audit([a,b])["rows"][-1]
    assert last["重型车比例变化"] is None and last["极端低温天数变化"] == 3


def test_hypotheses_are_not_measurements_or_evidence_of_invalidation():
    q = BASE + "若无资料可假设重型车比例上升12%，极端低温天数增加4天。"
    data = records()
    for row in data:
        del row["重型车比例"],row["极端低温天数"]
    report = audit(data,question=q)
    assert "12%" in report["summary"] and "4天" in report["summary"] and "假设" in report["summary"]
    assert not any(r["重型车比例变化"] is not None or r["基准判断"]=="已失效" for r in report["rows"])
    assert not any("G888" in str(v) for v in report["evidence"].values())


def test_explicit_primary_request_only_no_activation_by_material():
    data = records()
    assert TITLE not in dict(_calculate("逐行列出RQI。", [],data,BASE+EVENT))
    assert TITLE not in dict(_calculate("以2022年为基准，按年降幅作假设推演。",[],data,""))
    assert TITLE not in dict(_calculate(BASE,[],data,"",provisional=True))


def test_chat_replay_and_import_keep_source_rows_separate(tmp_path):
    buf = StringIO()
    data = records()
    writer = csv.DictWriter(buf,fieldnames=data[0].keys())
    writer.writeheader()
    writer.writerows(data)
    service = Assistant(tmp_path/"state")
    pid = service.import_project("road.csv",buf.getvalue().encode(),"基准核对","m")["project_id"]
    sid = service.create_session(pid)
    for message,n_events,n_sources in ((BASE,0,12),(SITE,1,12),("撤销上次补充。",0,12),
                                        (EVENT,1,12),("原表只看上行。",1,6)):
        ans = service.chat(message,session_id=sid)
        tabs = {t["title"]:service.artifact(t["artifact_id"],sid)["rows"] for t in ans["artifacts"]}
        items = tabs[TITLE]
        assert len(items) == n_sources + n_events
        assert sum(r["类型"] == "设施变更" for r in items) == n_events
        assert any(r.get("重型车比例变化")==2 for r in items)
        assert "缺完工状态" not in ans["answer"]


@pytest.mark.parametrize("prior,current,expected", [
    ("20%","26%",6), ("0%","26",None), ("-","20%",None), ("101%","30%",None),
    ("20","0",-20), ("0.3","42%",None),
])
def test_proportion_changes_require_consistent_units(prior,current,expected):
    a,b = records()[0::6]
    a["重型车比例"],b["重型车比例"] = prior,current
    assert audit([a,b])["rows"][-1]["重型车比例变化"] == expected


def test_explicit_observation_selection_does_not_disappear_inside_event_clause():
    selected = select([BASE,"原表只看上行新建互通开通影响段。"],records())
    assert selected.rows and all(x["方向"]=="上行" for x in selected.rows)


def test_survey_year_is_not_operational_year_when_stated_in_a_separate_turn():
    data = records()
    state = select([BASE,"沿线收费站2025年投入使用。\n原表只看下行。"],data)
    assert len(state.rows)==6 and state.active[-1].count("\n")==1 and not state.missing_years
    assert {r["方向"] for r in state.rows}=={"下行"}


def test_changing_facility_location_followed_by_undo():
    data = records()
    for prompt in ("G888上行K5+299至K5+600新建枢纽已通车。","G888下行K5+000至K5+001新建互通开通。"):
        state = select([BASE,SITE,prompt,"撤销上次修改"],data)
        out = audit(data,*state.active[1:])["rows"]
        assert out[0]["关联记录数"]==4 and all(r.get("设施")!="枢纽" for r in out)
