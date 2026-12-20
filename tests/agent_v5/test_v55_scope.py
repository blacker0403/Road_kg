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


def test_correction_after_reporting_an_earlier_typo_is_binding():
    q="附件是S12下行B车道检测数据。"
    correction="前面说的下行B车道是笔误，实际需要更正的区段是上行B车道，请按上行B车道重新出表。"
    s=select([q,correction],records())
    assert {r["方向"]for r in s.rows}=={"上行"} and {r["车道"]for r in s.rows}=={"B"}
    s=select([q,correction,"无法补充其他资料。"],[r for r in records() if r["方向"]=="下行"])
    assert not s.rows and "方向 上行" in s.description and "冲突" not in s.description


def compact_rows():
    return [dict(路线="G52",方向="上行",车道="D",起点m=3000,终点m=4000,年份=y,RQI=score)
            for y,score in ((2021,89),(2023,91))]


def test_k_compact_only_a_disclosed_alternative_never_mix_distinct_intervals():
    rows=compact_rows()
    a=select(["G52上行K3000至K4000两期检测摘录。"],rows)
    assert a.rows==rows and a.scope_note and a.constraints["interval"]==(3000,4000)
    b=select(["G52上行K3000至K3001两期检测摘录。"],rows)
    assert b.rows==rows and "原表" in b.scope_note and "待核" in b.scope_note
    remote=[dict(rows[0],起点m=3000000,终点m=4000000)]
    c=select(["G52上行K3000至K4000两期检测摘录。"],rows+remote)
    assert not c.rows and "待核" in c.description
    d=select(["G52上行K3000+000至K4000+000检测摘录。"],rows+remote)
    assert d.rows==remote and not d.scope_note
    assert select(["G52上行K3000至K4000米。"],rows+remote).rows==rows
    assert select(["G52上行K3000至K4000公里。"],rows+remote).rows==remote


def test_no_implicit_scope_widening_for_explicit_or_unrelated_k_requests():
    rows=compact_rows()
    assert not select(["只查K3000至K4000。"],rows).rows
    assert not select(["G52上行K5000至K6000。"],rows).rows
    assert not select(["G52下行K3000至K4000。"],rows).rows
    assert not select(["G52上行K3+000至K4+000。","改查K4000至K5000。"],rows).rows


def test_short_k_runtime_uses_source_only_and_does_not_reference_nonexistent_history(tmp_path):
    a=Assistant(tmp_path/"state")
    data=("年份,路线,方向,起点m,终点m,长度m,RQI\n"
          "2021,G52,上行,3000,4000,1000,89\n2023,G52,上行,3000,4000,1000,91\n")
    pid=a.import_project("s.csv",data.encode(),"合成","m")["project_id"]
    turn=a.chat("附件为G52上行K3000至K3001两条记录，逐条列出RQI和缺测比例。",session_id=a.create_session(pid))
    assert turn["artifacts"] and "桩号" in turn["answer"] and "待核" in turn["answer"]
    assert turn["delivery_status"]=="partial" and "3000000" not in turn["answer"]
    empty=a.chat("只查G52下行。",session_id=a.create_session(pid))
    assert "上一轮" not in empty["answer"] and "无匹配" in empty["answer"]


def test_paired_time_direction_filters_can_be_replaced_but_not_multiplied():
    question="只查2021年上行和只查2024年下行，分年统计。"
    s=select([question],records())
    assert {(r["年份"],r["方向"])for r in s.rows}=={(2021,"上行"),(2024,"下行")}
    assert all(r["车道"]=="A" for r in select([question,"只查A车道。"],records()).rows)
    s=select([question,"方向改为下行。"],records())
    assert {(r["年份"],r["方向"])for r in s.rows}=={(2021,"下行"),(2024,"下行")}
    assert not select([question+"又只查2022年。"],records()).rows


def test_missing_pair_report_only_for_unobserved_direction_with_present_year(tmp_path):
    agent=Assistant(tmp_path/"state")
    content=("年份,路线,方向,起点m,终点m,长度m,PCI\n"
             "2021,G42,上行,0,100,100,88\n2024,G42,下行,0,100,100,60\n")
    pid=agent.import_project("f.csv",content.encode(),"合成","m")["project_id"]
    sid=agent.create_session(pid)
    turn=agent.chat("只查2021年上行、2021年下行和2024年下行，分年分方向计算PCI均值。",session_id=sid)
    assert turn["artifacts"] and turn["delivery_status"]=="partial"
    assert "2021年下行" in turn["answer"] and "未见" in turn["answer"]
    fixed=agent.chat("只查2021年上行和2024年下行。",session_id=sid)
    assert all("2021年下行" not in w for w in fixed["warnings"])


def test_whitespace_is_a_token_boundary_between_route_year_and_station():
    for query in ("附件为G3 2021年的评定资料，上行A车道。", "请列出G3 2021年上行A车道指标。"):
        s=select([query],records())
        assert s.constraints.get("route_id")==["G3"] and s.rows
    raw=[dict(年份=2024,路线="G3",起点m=10000,终点m=10100,方向="上行")]
    s=select(["G3 上行 K10+000 至 K10+100 检测表。"],raw)
    assert s.constraints.get("route_id")==["G3"] and s.rows==raw


def test_explicit_extra_direction_does_not_replace_current_slice_and_missing_is_visible(tmp_path):
    q="只看G3上行，分方向核一下。"
    edit="上行已经看过，原批复也包含下行。请把下行方向各路段一并纳入比对范围。"
    s=select([q,edit],records())
    assert {r["方向"] for r in s.rows}=={"上行","下行"}
    assert select([q,"把下行也纳入。"],records()).constraints["direction"]==["上行","下行"]
    a=Assistant(tmp_path/"isolated")
    raw="年份,路线,方向,起点m,终点m,长度m,PCI\n2024,G3,上行,10000,10100,100,75\n"
    pid=a.import_project("test.csv",raw.encode(),"样例","m")["project_id"]
    sid=a.create_session(pid)
    a.chat(q,session_id=sid)
    r=a.chat(edit,session_id=sid)
    assert "下行" in r["answer"] and "未见" in r["answer"] and r["artifacts"]
    assert r["delivery_status"]=="partial"
    fixed=a.chat("更正为上行。",session_id=sid)
    assert not any("下行" in w for w in fixed["warnings"])


def test_declared_subject_in_absence_of_route_cannot_borrow_an_unrelated_file():
    rows=[dict(年份=2020,路线="S8",方向="上行",起点m=5000,终点m=5100,PCI=90)]
    q="附件为2023年一段水泥路的检测表，路段为K72+000至K72+500、长度0.5km。请逐项匹配。"
    s=select([q],rows)
    assert not s.rows and "72000" in s.description
    assert s.constraints["years"]==[2023]
    assert select(["假设另一路段为K72+000至K72+500，仅用作举例。"],rows).rows==rows
    assert select(["请按本表统计，规划范围是K72+000至K72+500，核查覆盖缺口。"],rows).rows==rows


def test_missing_one_of_several_requested_routes_never_implies_complete_coverage():
    q="分方向比较G3和S90的PCI均值。"
    s=select([q],records())
    assert s.rows and s.missing_dimensions==(("路线","S90"),)
    assert not select(["只看G3上行第一车道。"],[dict(路线="G3",方向="上行",车道="1")]).missing_dimensions
