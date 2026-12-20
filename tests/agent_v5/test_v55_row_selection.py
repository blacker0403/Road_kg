"""Independent population boundaries for the local table tool."""
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def rows():
    return [dict(行号=f"点{i}", 年份=2020, 路线="S789", 方向="上行", 车道="A",
                 起点m=125*i, 终点m=125*(i+1), 长度m=125, 构造物=structure, 路面=surface,
                 PCI=score, PQI=100-score)
            for i,(structure,surface,score) in enumerate((
                ("路基","沥青",73), ("桥梁","水泥",80), ("桥梁","沥青路面",91), ("隧道","水泥混凝土路面",71)),1)]


def ids(value):
    return [r["行号"] for r in value["rows"] if r["类型"]=="逐行核查"]


BASE = "筛出PCI低于75的区段，逐段列出PCI。"


@pytest.mark.parametrize("question,wanted", [
    ("仅查构造物为桥梁的区段，逐段列出PCI。", [2,3]),
    ("只看水泥路面，列出PCI。", [2,4]),
    ("仅保留路基和隧道段。", [1,4]),
    ("仅查沥青路面，且只保留桥梁段，逐条列PCI。", [3]),
    ("仅查构造物为涵洞的记录。", []),
    (BASE+"\n改为仅保留桥梁段，列出PCI。", [2,3]),
    (BASE+"\n筛选条件改为PCI低于81。", [1,2,4]),
    (BASE+"\n改为只看水泥路面。\n改为仅保留桥梁段。", [2,3]),
    (BASE+"\n再只保留水泥路面。", [4]),
    ("只查隧道段，逐段列出PCI。\n筛选条件改为PCI低于81。", [1,2,4]),
    ("当时按PCI低于75筛选，方案乙改为仅纳入含桥梁构造物的区段，路基段延后。", [2,3]),
    ("逐段列出PCI。方案中桥梁和路基的调查费用另核。", [1,2,3,4]),
    ("只核对原表，逐段列出PCI，桥梁构造物改为路基是否有依据？", [1,2,3,4]),
])
def test_explicit_populations_do_not_change_the_source(question,wanted):
    source = rows()
    copy = deepcopy(source)
    out = analyze_table(question,source)
    assert ids(out)==[f"点{n}" for n in wanted],out["summary"]
    assert out["complete"] and source==copy


def test_selected_population_controls_summary_and_model_evidence():
    result = analyze_table(BASE+"\n改为只看隧道段，统计PCI均值。",rows())
    assert ids(result)==["点4"]
    group, = [r for r in result["rows"] if "PCI均值" in r]
    assert (group["PCI均值"],group["记录数"],group["长度m"])==(71,1,125)
    assert result["evidence"]["matched"]==1 and result["evidence"]["metrics"]["PCI"]["mean"]==71
    assert "隧道" in result["summary"] and "125米" in result["summary"]


def test_named_scenario_cannot_inherit_other_sites_costs():
    result = analyze_table("方案甲全部，方案乙筛选PCI低于75的段，共6人日、3万元，逐段列出PCI。\n"
                           "原来用PCI低于75筛选，方案乙改为仅补入含桥梁构造物的区段，重新计算资源占用和长度。",rows())
    assert ids(result)==["点2","点3"]
    assert "250米" in result["summary"] and "50%" in result["summary"]
    assert "方案乙" in result["summary"] and not result["complete"]
    assert "3万元" not in result["summary"] and any("费用" in x and "人日" in x for x in result["warnings"])


def test_full_sheet_aggregate_retains_independent_denominator():
    result = analyze_table("只列出桥梁段的PCI，另求全表PCI均值。",rows())
    assert ids(result)==["点2","点3"]
    group, = [r for r in result["rows"] if "PCI均值" in r]
    assert (group["PCI均值"],group["记录数"])==(78.75,4)


@pytest.mark.parametrize("bad",[None,"—","公式结果不可用","待核","桥头过渡段"])
def test_unusable_or_mixed_labels_do_not_become_in_or_out(bad):
    values=rows()
    values[0]["构造物"]=bad
    result=analyze_table("只查桥梁，逐段列出PCI。",values)
    assert ids(result)==["点2","点3"] and not result["complete"]
    assert "待核1条" in "".join(result["warnings"])


def test_no_matching_or_available_values_are_distinct():
    data=rows()
    absent=analyze_table("仅统计涵洞段的PCI均值。",data)
    for r in data:
        r.pop("构造物")
    missing=analyze_table("仅统计涵洞段的PCI均值。",data)
    assert absent["complete"] and not absent["rows"] and "0条" in absent["summary"]
    assert not missing["complete"] and not missing["rows"] and "待核4条" in "".join(missing["warnings"])


def test_repeated_edits_then_undo_follow_actual_turn_order(tmp_path):
    import csv
    import io
    text=io.StringIO()
    writer=csv.DictWriter(text,fieldnames=rows()[0].keys())
    writer.writeheader()
    writer.writerows(rows())
    agent=Assistant(tmp_path/"isolated")
    pid=agent.import_project("segments.csv",text.getvalue().encode(),"合成试算","m")["project_id"]
    sid=agent.create_session(pid)
    bridge="改为只查桥梁段。"
    for prompt,wanted in ((BASE,[1,4]),(bridge,[2,3]),("改为只查隧道段。",[4]),(bridge,[2,3]),
                          ("撤销上次修改",[4]),("恢复原始条件",[1,4])):
        response=agent.chat(prompt,session_id=sid)
        table=next(agent.artifact(a["artifact_id"],sid) for a in response["artifacts"] if a["title"]=="指标与原表核查")
        assert ids(table)==[f"点{i}" for i in wanted]


@pytest.mark.parametrize("query,expected", [
    ("只查桥梁，筛出PCI低于83的路段。\nPCI低于83调整为PCI低于94。", [2,3]),
    ("只查桥梁，筛出PCI低于83的路段。\n把PCI低于83改为PCI低于90。", [2]),
    ("只查隧道，列出PCI。\n再加入桥梁段。", [2,3,4]),
    ("只查隧道，列出PCI。\n取消构造物限制。", [1,2,3,4]),
    ("查桥梁路段的PCI。", [2,3]),
    ("只查桥梁和路基，逐段列出PCI。\n改为只查涵洞。\n改为只查桥梁和路基。", [1,2,3]),
    ("仅查水泥路面，筛出PCI低于76的记录。\n构造物限定为隧道。", [4]),
    ("只查桥梁，筛出PCI低于85或PQI低于15的行。\nPCI低于85改为PCI低于75。", [3]),
    ("只查隧道，另求全表PCI均值。", [4]),
])
def test_field_edits_keep_unrelated_filters(query, expected):
    result=analyze_table(query,rows())
    assert ids(result)==[f"点{i}" for i in expected],result["summary"]


def test_partial_unknown_survives_even_when_no_rows_match_and_aggregate_is_global():
    source=rows()
    source[0]["构造物"]=None
    result=analyze_table("只列出涵洞段的PCI，另求全表PCI均值。",source)
    assert not result["complete"] and not ids(result)
    assert any(r.get("PCI均值")==78.75 for r in result["rows"])


def test_cannot_silently_take_one_arm_of_a_disjunction_or_unresolved_type():
    for query in ("只查桥梁或水泥路面，逐条列PCI。","只查桥梁和未单列的构造物，逐条列PCI。",
                  "只查构造物为高架连接部的区段，逐条列PCI。","只查路面为桥梁的区段，逐条列PCI。",
                  "只查桥梁，只查隧道，逐条列PCI。"):
        result=analyze_table(query,rows())
        assert result["warnings"] and not result["complete"] and not result["rows"],query


def test_aliased_columns_cannot_disagree_or_revert_to_a_default():
    data=rows()
    data[1]["structure_type"]="路基"
    result=analyze_table("只看桥梁，列出PCI。",data)
    assert ids(result)==["点3"] and not result["complete"]
    assert "待核1条" in "".join(result["warnings"])


def test_auxiliary_tools_follow_global_scope_but_keep_comparison_arms():
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
    queue="逐项追档与补测队列"
    base="逐段列出PCI，并对这些路段逐段给出补测顺序。"
    for phrase,wanted in (("只查隧道段，",["点4"]),("只查桥梁段，",["点2","点3"]),
                          ("只查涵洞段，",[]),("只查路面为桥梁的记录，",[])):
        outputs=dict(_calculate(phrase+base,[],rows(),""))
        assert sorted(set(r["行号"] for r in outputs.get(queue,{}).get("rows",[])))==wanted
        assert ids(outputs["指标与原表核查"])==wanted
    named=dict(_calculate("方案甲全段，方案乙仅纳入桥梁段，"+base,[],rows(),""))
    assert ids(named["指标与原表核查"])==["点2","点3"]
    assert len({r["行号"] for r in named[queue]["rows"]})==4
    assert "其他" in named["指标与原表核查"]["summary"]


def test_all_unknown_categories_have_no_coverage_estimate():
    result=analyze_table("只看隧道，列出PCI。",[{**r,"构造物":None} for r in rows()])
    assert "记录占比" not in result["summary"] and "未能判定" in result["summary"]
    assert not result["complete"] and not result["rows"]


@pytest.mark.parametrize("scope,wanted", [
    ("本次评估范围缩小，只关注PCI低于80的路段。", [1,4]),
    ("仅保留PCI不高于80分的记录。", [1,2,4]),
    ("只看PCI<75或PQI低于15的区段。", [1,3,4]),
    ("只看PCI>=73且PQI>20的区段。", [1]),
    ("只看PCI低于75的记录。\n将PCI低于75改为PCI低于83。", [1,2,4]),
    ("只看PCI低于75的记录。\n改为只保留PCI高于88。", [3]),
    ("只看PCI低于75的记录。\n取消PCI限制。", [1,2,3,4]),
    ("范围限定为PCI低于81的路段。", [1,2,4]),
    ("只看桥梁段，且只关注PCI低于81的路段。", [2]),
    ("只看PCI低于81的路段。\n改为只查桥梁段。", [2,3]),
    ("只看PCI低于71的记录。", []),
])
def test_score_scope_is_shared_by_primary_and_dependent_tools(scope,wanted):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
    source=rows()
    query="逐段对照PCI和PQI，给出补测顺序及队列。"
    tools=dict(_calculate(query,scope.splitlines(),source,""))
    table=tools["指标与原表核查"]
    expected=[f"点{i}" for i in wanted]
    assert ids(table)==expected and table["evidence"]["matched"]==len(expected)
    queue=tools.get("逐项追档与补测队列",{}).get("rows",[])
    assert sorted({r["行号"] for r in queue})==expected
    assert rows()==source


@pytest.mark.parametrize("text",[
    "方案甲覆盖全段，方案乙只关注PCI低于75的路段。",
    "若PCI低于75则触发现场检查。",
    "假设每年降低2分，测算何年PCI低于75。",
    "统计PCI低于75的记录占比，另算全表均值。",
    "先逐段评估，另列出PCI低于75的路段清单。",
])
def test_local_predicates_do_not_change_the_shared_population(text):
    from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import observation_rows
    assert observation_rows(text,rows())==rows()


def test_shared_scope_keeps_full_aggregate_separate():
    out=analyze_table("只关注PCI低于75的路段，逐段列出PCI，另求全表PCI均值。",rows())
    assert ids(out)==["点1","点4"]
    group,=[r for r in out["rows"] if "PCI均值" in r]
    assert (group["PCI均值"],group["记录数"])==(78.75,4)
    out=analyze_table("仅保留PCI低于75的路段，统计PCI均值。",rows())
    assert [r["PCI均值"] for r in out["rows"] if "PCI均值" in r]==[72]
    assert out["evidence"]["matched"]==2


@pytest.mark.parametrize("bad", [{"PCI":None},{"PCI":""},{"PCI值":15},{"PCI单位":"毫米"},{"PCI":"未检测"}])
def test_unknown_score_not_a_hit_or_a_negative(bad):
    from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import observation_rows
    data=rows()
    data[0].update(bad)
    prompt="只关注PCI低于80分的记录。"
    out=analyze_table(prompt,data)
    assert ids(out)==["点4"] and not out["complete"]
    assert "待核1条" in "".join(out["warnings"])
    assert observation_rows(prompt,data)==data[3:]


def test_shared_scope_through_published_handoff_and_undo(tmp_path):
    import csv
    import io
    source=rows()
    text=io.StringIO()
    writer=csv.DictWriter(text,fieldnames=source[0].keys())
    writer.writeheader()
    writer.writerows(source)
    agent=Assistant(tmp_path/"isolated")
    pid=agent.import_project("segments.csv",text.getvalue().encode(),"合成试算","m")["project_id"]
    sid=agent.create_session(pid)
    for prompt,wanted in (("评估各段养护投入效果，逐段对比PQI和PCI，分析偏差并列清单。",[1,2,3,4]),
                          ("本轮范围缩小，只关注PCI低于80的路段。",[1,4]),
                          ("把PCI低于80改为PCI低于90。",[1,2,4]),
                          ("撤销上次修改",[1,4]),("恢复原始条件",[1,2,3,4])):
        reply=agent.chat(prompt,session_id=sid)
        tables={a["title"]:agent.artifact(a["artifact_id"],sid) for a in reply["artifacts"]}
        expected=[f"点{i}" for i in wanted]
        assert ids(tables["指标与原表核查"])==expected
        assert sorted({r["行号"] for r in tables["委托事项逐段核验"]["rows"]})==expected


def test_score_unknown_and_ambiguous_combinations_are_not_used_for_review():
    from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import observation_rows
    for q in ("只看PCI低于75或PQI大于20且RQI小于85的记录。",
              "仅看PCI低于120的路段。","只保留PCI低于75%的路段。",
              "只看PCI低于75或路基段。","只关注PCI低于阈值的记录。"):
        result=analyze_table(q,rows())
        assert result["warnings"] and not result["complete"]
        assert observation_rows(q,rows())==[]
    pending=analyze_table("只关注PCI低于阈值的记录。",rows())
    assert pending["evidence"]["provisional"] and len(pending["rows"])==4
    assert all(r["筛选结论"]=="阈值待核" for r in pending["rows"])
    assert ids(analyze_table("只关注PCI低于阈值的记录。\nPCI阈值为75。",rows()))==["点1","点4"]


def test_replacing_limit_without_repeating_verb_and_without_mutating_other_categories():
    from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import observation_rows
    q="只查桥梁，且只看PCI低于81的路段。\nPCI阈值调整为95。"
    assert ids(analyze_table(q,rows()))==["点2","点3"]
    assert observation_rows(q,rows())==rows()[1:3]
    q="只看PCI低于75的路段。\n筛选条件改为PCI不低于80。"
    assert observation_rows(q,rows())==rows()[1:3]


def test_policy_comparison_is_scoped_to_its_own_clause():
    from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import observation_rows
    q="只看PCI低于83的路段，逐段列出PCI及PQI。若PQI低于25则提示补测。"
    assert ids(analyze_table(q,rows()))==["点1","点2","点4"]
    assert observation_rows(q,rows())==[rows()[0],rows()[1],rows()[3]]


def test_new_scope_with_implicit_verb_cannot_revert_to_every_row():
    from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import observation_rows
    query="只看PCI低于76的段。\n改为PCI不低于80的段。"
    assert observation_rows(query,rows())==rows()[1:3]
    assert ids(analyze_table(query,rows()))==["点2","点3"]
    assert observation_rows("假设今年的PCI改为PCI高于90，若不满足就补测。",rows())==rows()
