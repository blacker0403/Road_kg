"""Constraint changes must invalidate their dependent numbers, not the other options."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import constraint_audit, tradeoffs
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet
from pavement_knowledge.agent_v5.orchestration_v5_5.briefing import briefing

_DATA = [dict(行号=f"段{i}",年份=2031,路线="S908",方向="下行",起点m=100*i,终点m=100*i+100,长度m=100)
         for i in range(1,4)]
_FORM="""各方案互斥。经费(万元)上限为 75。
代号 | 候选工作 | 对应记录 | 资源·经费(万元) | 效果·调查长度(米) | 负担·占用(人日)
A | 核资料 | 段1 | 20 | 45 | 3
B | 现场调查 | 段2 | 52 | 100 | 9
C | 外委核验 | 段3 | 61 | 120 | 11"""
_SHORT="作业窗口比原计划缩短，若选C方案，协调成本会额外增加，重新比较。"
_TITLE="工作单与情景试算"


def calc(*updates, question="比较候选，效果优先。", sheet=_FORM):
    return analyze_worksheet(question,_DATA,instructions=sheet,followups=updates)


def test_unknown_addition_is_not_zero_or_a_selected_frontier():
    x=calc("方案C增加协调费，具体金额还未确定。")
    a,b,c=x["rows"]
    assert b["核验"]=="资源可行" and a["余量"]==55
    assert c["原资源"]==61 and c["可容增费上限"]==14
    assert c["余量"] is None and c["资源"] is None and c["单位资源效果"] is None
    assert "增费待核" in c["核验"] and c["帕累托前沿"] is False and not x["complete"]
    assert x["evidence"]["preferred"]==["B"] and "余14" not in x["summary"]
    assert constraint_audit.audit([_SHORT],_TITLE,x)==""


def test_shared_window_quarantines_recommendations_but_preserves_each_original_cost():
    r=calc(_SHORT)
    assert len(r["rows"])==3 and r["evidence"]["feasible_count"]==0
    assert all("窗口待核" in x["核验"] and not x.get("目标优选") for x in r["rows"])
    assert r["rows"][-1]["余量"] is None and not r["complete"]
    assert "14万元" in r["summary"] and "人日" in r["summary"] and "工期" in r["summary"]
    assert "没有满足" not in r["summary"]
    assert not tradeoffs.prepare(["比较方案"],r["rows"],r["evidence"])
    guide=briefing(["比较方案",_SHORT],{_TITLE:r["evidence"]},r["warnings"])
    assert "pending" in guide.choices and "revise" not in guide.choices


def test_cost_and_window_can_be_resolved_independently_and_reverted():
    x=calc(_SHORT,"方案C协调费增加150000元。")
    assert x["rows"][2]["资源"]==76 and x["rows"][2]["余量"]==-1
    assert "超限1" in x["rows"][2]["核验"] and not x["evidence"]["preferred"]
    ready=calc(_SHORT,"方案C协调费增加10万元。","窗口恢复原计划。")
    assert ready["rows"][2]["资源"]==71 and ready["evidence"]["preferred"]==["C"]
    undo=calc(_SHORT,"方案C协调费增加10万元。","撤销上次修改。")
    assert undo["rows"][2]["余量"] is None
    assert calc(_SHORT,"恢复原始条件。")["rows"][2]["余量"]==14


def test_explicit_duration_can_clear_only_that_option():
    r=calc(_SHORT,"现可用窗口4天，A方案工期2天，方案C工期7天。")
    a,b,c=r["rows"]
    assert a["核验"]=="资源可行" and a["窗口余量天"]==2
    assert "窗口待核" in b["核验"] and b["窗口余量天"] is None
    assert "窗口超限" in c["核验"] and c["窗口余量天"]==-3
    assert r["evidence"]["preferred"]==["A"]


def test_shared_charge_does_not_become_a_per_item_price():
    r=calc("方案A、方案B共需额外协调费5万元。")
    assert [z["资源"] for z in r["rows"]]==[None,None,61]
    assert not r["complete"]


def test_paired_choice_inherits_each_members_pending_constraint_and_once_only():
    template=_FORM.replace("各方案互斥","可选一个或两个")
    r=calc("方案A需另加协调费。",sheet=template)
    assert all((z["资源"] is None)==("A" in z["组合"])for z in r["rows"])
    s=calc("方案A协调费增加2万元。",sheet=template)
    assert next(z for z in s["rows"]if z["组合"]=="A+B")["资源"]==74


def test_capacity_suffix_and_unresolved_preference_have_independent_scopes():
    x=calc("资金效率优先。",question="可用经费上限75万不够一次完成所有任务。资金效率优先还是劳力占用优先还没定。")
    assert x["evidence"]["resource_cap"]==75 and not x["evidence"]["available_unconfirmed"]
    assert x["evidence"]["preferred"]==["A"]
    assert calc(question="预算上限75万元，实际可用额度还没定。")["evidence"]["available_unconfirmed"]


@pytest.mark.parametrize("note",["方案C追加协调费4万美元。","方案C协调成本增加5至8万元。","方案C协调费增加8万元或10万元。"])
def test_unsupported_units_and_ranges_keep_base_withhold_derived_totals(note):
    c=calc(note)["rows"][2]
    assert c["原资源"]==61 and c["资源"] is None and c["余量"] is None


def test_checked_receipts_reject_unsettled_recommendation():
    raw=calc()
    c=raw["rows"][-1]
    c["增费待核"]=True
    assert constraint_audit.audit(["经费优先"],_TITLE,raw)
    c["增费待核"]=False
    c["窗口余量天"]=-1
    assert constraint_audit.audit(["经费优先"],_TITLE,raw)


def test_distinct_fee_lines_add_correct_and_undo_independently():
    turns=["方案C协调费增加2万，进场费追加35000元。","方案C协调费更正为1万元。"]
    c=calc(*turns)["rows"][2]
    assert c["新增费用"]==4.5 and c["资源"]==65.5 and c["余量"]==9.5
    assert calc(*turns,"撤销上次修改")["rows"][2]["新增费用"]==5.5
    assert calc(turns[0],"取消进场费")["rows"][2]["资源"]==63


def test_one_unsettled_item_does_not_erase_confirmed_charges():
    first="方案C增加进场费2万。"
    next_turn="方案C需另加协调成本。"
    c=calc(first,next_turn)["rows"][2]
    assert c["资源"] is None and c["已核增费小计"]==2 and c["可容增费上限"]==12
    c=calc(first,next_turn,"方案C协调费为0元")["rows"][2]
    assert c["资源"]==63 and c["余量"]==12
    assert calc(first,"方案C协调费增加2万元。")["rows"][2]["资源"]==65


def test_unallocated_fee_and_conflicting_updates_never_force_a_rank():
    for note in ("方案C另加进场费和协调费共2万。","C方案协调费增加2万，协调费增加3万元。",
                 "方案C进场费增加3-6万元。","方案C追加协调费约3万元。","方案C追加协调费3万元/日。"):
        r=calc(note)
        assert r["rows"][-1]["资源"] is None and r["evidence"]["preferred"]==["B"]


def test_window_change_can_target_one_candidate_and_unset_stale_duration():
    initial="方案C窗口调整为4天，方案C工期3天。"
    r=calc(initial)
    assert r["evidence"]["feasible_count"]==3 and r["rows"][-1]["窗口余量天"]==1
    r=calc(initial,"方案C工期延长，具体天数另报。")
    assert r["evidence"]["feasible_count"]==2 and r["rows"][-1]["窗口余量天"] is None
    assert r["evidence"]["preferred"]==["B"]
    r=calc(initial,"方案C窗口缩减为2天。")
    assert r["evidence"]["feasible_count"]==2 and r["rows"][-1]["窗口余量天"]==-1


def test_pending_flags_only_are_allowed_into_projection_and_verified_rows_still_compare():
    from pavement_knowledge.agent_v5.orchestration_v5_5.projection import project_evidence
    r=calc("方案C增加协调费，具体金额还未确定。")
    plan=tradeoffs.prepare(["比较方案"],r["rows"],r["evidence"])
    view=plan.render("资源","E2")["rows"]
    assert [z["资源距最优"] for z in view]==[0,32,None]
    assert view[-1]["资源"] is None
    visible=project_evidence({_TITLE:r["evidence"]})[_TITLE]
    assert visible["pending_amendments"] and not visible["available_unconfirmed"]
    assert "resource_cap" not in visible and "preferred" not in visible


@pytest.mark.parametrize("bad",["50-70万元","60~75万元","70至75万元","70万元或75万元","70万/季度"])
def test_range_or_non_total_budget_does_not_silently_override_a_cap(bad):
    result=calc("经费上限改为"+bad+"。")
    assert not result.get("complete") and not result["evidence"].get("preferred")


def test_survey_details_are_not_options_or_a_reason_to_hide_the_comparison():
    x=calc(question="比较方案，效果优先，同时分措施统计工程量和长度。")
    assert len(x["rows"])==6 and x["evidence"]["computed_count"]==3
    plan=tradeoffs.prepare(["比较方案"],x["rows"],x["evidence"])
    assert [r["方案"] for r in plan.rows]==list("ABC")
