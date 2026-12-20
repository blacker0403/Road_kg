"""A projection must reflect the latest explicit order, without borrowing a planning year."""
from pavement_knowledge.agent_v5.orchestration_v5_5.scope import select
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


def records():
    return [{"年份":y,"路线":r,"管理段":s,"地区":g,"方向":d,"车道":l}
            for y in (2021,2022,2024) for r in ("S12","G3")
            for s,g in (("松岭","林区"),("松岭东","海区"))
            for d in ("上行","下行") for l in ("A","B")]


def test_explicit_mean_filters_year_and_addition_does_not_broaden_other_dimensions():
    result=select(["计算2021年PCI均值，只看S12上行A车道。","把2024年也纳入同口径统计。"],records())
    assert {r["年份"] for r in result.rows}=={2021,2024}
    assert all(r["方向"]=="上行" and r["车道"]=="A" and r["路线"]=="S12" for r in result.rows)
    s=select(["计算2024年规划投资，列出全期检测记录。"],records())
    assert len(s.rows)==len(records())
    s=select(["只查2022年，按年份列出PCI。","把2023年也纳入同口径统计。"],records())
    assert s.missing_years==[2023] and {r["年份"] for r in s.rows}=={2022}


def test_change_or_release_of_scope_is_per_dimension():
    original="S12上行A车道逐年核算。"
    s=select([original,"换成B车道，只看松岭东管理段。"],records())
    assert len(s.rows)==3 and all(r["管理段"]=="松岭东" and r["车道"]=="B" for r in s.rows)
    s=select([original,"换成B车道，只看松岭东管理段。","不限车道，全部路线。"],records())
    assert len(s.rows)==12 and {r["方向"]for r in s.rows}=={"上行"}
    s=select([original,"只看海区。","恢复原始条件。"],records())
    assert len(s.rows)==6
    s=select(["只查林区，分路线列出。"],records())
    assert {r["地区"] for r in s.rows}=={"林区"}
    s=select(["只看松岭管理段，统计指标。"],records())
    assert {r["管理段"]for r in s.rows}=={"松岭"}


def test_named_unknown_section_cannot_silently_select_all_rows():
    assert not select(["只看冰河管理段，列出指标。"],records()).rows


def test_absent_requested_year_keeps_prior_results_and_explains_unavailable_difference(tmp_path):
    agent=Assistant(tmp_path/"state")
    csv="年份,路线,方向,起点m,终点m,长度m,RQI\n2024,G3,上行,300,500,200,84\n"
    project=agent.import_project("a.csv",csv.encode(),"示例","m")
    sid=agent.create_session(project["project_id"])
    agent.chat("按年份和方向统计RQI最小值。",session_id=sid)
    answer=agent.chat("把2022年也纳入同口径统计，算出年均变化。",session_id=sid)
    assert "2022" in answer["answer"] and "2024" in answer["answer"]
    assert "未见" in answer["answer"] and "变化" in answer["answer"]
    assert answer["artifacts"] and answer["delivery_status"]=="partial"
    assert answer["warnings"] and all(r["年份"]==2024 for r in answer["artifacts"][0]["preview"])
