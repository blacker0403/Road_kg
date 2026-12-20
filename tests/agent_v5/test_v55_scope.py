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


def test_declared_corridor_excludes_touching_neighbor_with_m_and_k_notation():
    rows = [dict(路线="S99",方向="下行",车道="C",起点m=x,终点m=x+100)
            for x in (201900,202000,202100,202200)]
    for span in ("K202+000至K202+200","202000米到202200米","K202000至K202200","202000—202200米"):
        result = select([f"附件为S99下行C车道{span}共2个100米单元的检测数据"], rows)
        assert result.rows == rows[1:3], span
    assert select(["只查K202000至K202200"],rows).rows == rows[1:3]
    assert select(["S99下行C车道K202+000至K202+200逐段核查","不限桩号"],rows).rows == rows


def test_local_comparison_and_hypothesis_do_not_shrink_the_extract():
    rows = [dict(路线="G33",方向="上行",起点m=x,终点m=x+100) for x in (900,1000,1100)]
    for desc in ("其中K1+000至K1+100为匝道，比较相邻主线", "假设K1+000至K1+100退化",
                 "对照段K1+000至K1+100与其余路段比较", "摘2在桩号1000至1100米，按年对照"):
        assert select(["附件是G33上行三段检测记录，"+desc],rows).rows == rows


def test_comparative_ranges_and_partial_unit_notation_are_safe():
    rows = [dict(路线="G33",方向="上行",起点m=x,终点m=x+100) for x in (900,1000,1100)]
    assert select(["G33上行K1+000至K1+100与K1+100至K1+200作对照。"], rows).rows == rows
    assert select(["G33上行K1+000至K1+100与相邻主线比较。"],rows).rows == rows
    assert select(["假设G33上行K1+000至K1+100为试验段。"],rows).rows == rows
    assert select(["G33上行K0+900至K1+200这三段，其中K1+000至K1+100为匝道。"],rows).rows == rows


def test_natural_edits_replace_only_the_correct_dimension_in_a_combined_request():
    original = "只查2021年S12上行A车道，计算PCI均值。"
    edits = ["把2021年改为2024年，其他条件不变。","原来方向写错了，不是上行而是下行。",
             "路线不是S12，是G3，A车道改为B车道。"]
    selection = select([original,*edits],records())
    assert {(r["年份"],r["路线"],r["方向"],r["车道"]) for r in selection.rows} == {(2024,"G3","下行","B")}
    assert select([original,"A车道改为B车道，上行改成下行，S12换成G3。"],records()).rows == [
        r for r in records() if (r["年份"], r["路线"],r["方向"],r["车道"])==(2021,"G3","下行","B")]


def test_explicit_year_lists_additions_and_replacement_of_one_member():
    for q in ("只查2021、2022、2024年上行。","比较2021年、2022年及2024年的PCI均值。"):
        selection=select([q],records())
        assert selection.constraints["years"] == [2021,2022,2024]
    s=select(["只查2021和2022年的PCI。","2022年改为2024年。","再补查2022、2023年。"],records())
    assert s.constraints["years"]==[2021,2022,2023,2024] and s.missing_years==[2023]
    s=select(["只查2021年。","年份改为2022至2024年。"],records())
    assert s.constraints["years"]==[2022,2023,2024]
    s=select(["只查2021年。","追加2024年预算，不改检测条件。"],records())
    assert s.constraints["years"]==[2021]


def test_multiple_direction_requests_preserve_the_comparison_not_an_unrequested_third_group():
    data = [*records(),dict(年份=2021,路线="S12",方向="全幅",车道="C")]
    for q in ("只查上行和下行，分别统计PCI。","比较上行、下行的PCI。","上下行对比PCI。"):
        assert {x["方向"] for x in select([q],data).rows} == {"上行","下行"}
    assert {x["车道"] for x in select(["比较A车道和B车道的PCI。"],data).rows} == {"A","B"}
    assert len(select(["按所有方向统计PCI。"],data).rows) == len(data)


def test_ambiguous_edit_is_blocked_until_that_dimension_is_clarified():
    q="只查2021年S12上行。"
    for edit in ("改为上行或下行。","方向改为上行，方向改为下行。","年份改为2022年或2024年。"):
        bad=select([q,edit],records())
        assert not bad.rows and "待核" in bad.description
        assert not select([q,edit,"只看A车道。"],records()).rows
    good=select([q,"方向改为上行，方向改为下行。","更正为下行。"],records())
    assert good.rows and {r["方向"] for r in good.rows}=={"下行"}


def test_direct_year_query_never_includes_another_year_or_a_planning_target():
    for q in ("请查2024年上行，按长度统计PCI均值。","按路线分组汇总2024年上行PCI均值。"):
        assert {r["年份"] for r in select([q],records()).rows}=={2024}
    assert "years" not in select(["计算2024年养护预算，比较上行PCI。"],records()).constraints
    assert "years" not in select(["按年份列出PCI。","预算从2021年改为2024年。"],records()).constraints


def test_runtime_year_direction_correction_and_ambiguity_never_deliver_old_value(tmp_path):
    agent = Assistant(tmp_path/"synthetic")
    data = ("年份,路线,方向,车道,起点m,终点m,长度m,PCI\n"
            "2021,G9,上行,A,0,100,100,61\n2024,G9,上行,A,0,100,100,92\n"
            "2024,G9,下行,A,0,100,100,54\n")
    pid = agent.import_project("demo.csv",data.encode(),"演示","m")["project_id"]
    sid = agent.create_session(pid)
    for msg,value in (("只查2021年G9上行，计算PCI均值。",61),("把2021年改为2024年，其他不变。",92),
                      ("不是上行而是下行。",54)):
        result=agent.chat(msg,session_id=sid)
        assert result["artifacts"][0]["preview"][0]["PCI均值"]==value
    bad=agent.chat("改为上行或下行。",session_id=sid)
    assert not bad["artifacts"] and "待核" in bad["answer"] and bad["delivery_status"]!="delivered"
    good=agent.chat("改查上行。",session_id=sid)
    assert good["artifacts"][0]["preview"][0]["PCI均值"]==92


def test_correction_can_replace_a_range_and_compare_explicit_members_after_narrowing():
    s=select(["只查2021至2022年上行。","把2021至2022年改为2024年。"],records())
    assert {r["年份"] for r in s.rows}=={2024}
    s=select(["只查2021年上行。","方向改为上行和下行，年份改为2022、2024年。"],records())
    assert {r["方向"] for r in s.rows}=={"上行","下行"} and {r["年份"] for r in s.rows}=={2022,2024}
    s=select(["只查2021年上行。","不是2021年，是2024年。"],records())
    assert {r["年份"] for r in s.rows}=={2024}
    assert not select(["只查2021年。","只查2022年，又只查2024年。"],records()).rows


def test_compact_multi_dimension_edit_and_mixed_lookups():
    initial="只查2021年S12上行A车道。"
    for change in ("S12上行A车道改为G3下行B车道。","路线改为G3，方向改为下行，车道改为B。"):
        s=select([initial,change],records())
        assert {(r["路线"],r["方向"],r["车道"]) for r in s.rows}=={("G3","下行","B")}
    s=select(["只查2021年，补查2022年和2024年。"],records())
    assert s.constraints["years"]==[2021,2022,2024]
    s=select(["只查2021年。","把2021年改为2022年，再补查2024年。"],records())
    assert s.constraints["years"]==[2022,2024]
    assert not select([initial,"只查下行，又只查上行。"],records()).rows
