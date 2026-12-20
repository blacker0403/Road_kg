"""Synthetic comparison examples. No real project, model or locked test data."""
import json
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.reconcile import (
    compare_registers, compare_positions,
)

PAIRS = ("检测数据：K1-K2裂缝12m、坑槽5个；K2-K3裂缝0米、坑槽2个。"
         "病害台账记录：K1-K2裂缝17米、坑槽8个；K2-K3裂缝0米、坑槽2个。请核对差异。")


def run(*changes, prompt=PAIRS):
    return compare_registers(prompt, [], followups=changes, instructions="")


def test_different_units_kept_separate_and_zero_not_lost():
    result = run()
    assert result["applicable"] and len(result["rows"]) == 4
    assert {(r["指标"], r["单位"], r["差值"]) for r in result["rows"] if r["起点m"] == 1000} == {
        ("裂缝","m",5), ("坑槽","个",3)}
    assert sum(r["差值"] == 0 for r in result["rows"]) == 2
    assert "漏录" in result["summary"] and "待核" in result["summary"]
    assert "K1" not in json.dumps(result["evidence"])


def test_explicit_correction_changes_only_its_own_unit_and_is_idempotent():
    fix = "台账K1-K2段坑槽8个中，有3个属相邻K2-K3段边缘病害被重复计入，请剔除后重新判定。"
    result = run(fix, fix)
    r = next(r for r in result["rows"] if r["起点m"]==1000 and r["指标"]=="坑槽")
    assert (r["台账原数"],r["扣重"],r["台账复核数"],r["差值"])==(8,3,5,0)
    assert result["evidence"]["differences"]==1
    assert "扣" in result["summary"]


@pytest.mark.parametrize("fix", [
    "台账K1-K2段坑槽8个中，有9个重复，请扣除。",
    "台账K1-K2段坑槽9个中，有1个重复，请扣除。",
    "台账K1-K2段坑槽8个中，有3米重复，请剔除。",
])
def test_ambiguous_or_impossible_change_not_applied(fix):
    result=run(fix)
    assert not result["complete"] and result["warnings"]
    assert all(r["扣重"]==0 for r in result["rows"])


def test_conflicting_station_or_unmatched_gap_never_auto_deduped():
    result=run(prompt=PAIRS.replace("K1-K2裂缝17米","K1-K2裂缝7米；K1-K2裂缝17米")
              .replace("、坑槽2个。请","。请"))
    assert not result["complete"]
    assert any(r["差值"] is None and "多条" in r["状态"] for r in result["rows"])
    assert any(r["台账原数"] is None and r["指标"]=="坑槽" for r in result["rows"])


def test_no_silent_assignment_across_direction_or_route():
    result=run(prompt="S8上行"+PAIRS.replace("病害台账","G12下行病害台账"))
    assert not result["complete"] and not result["rows"]


def test_added_points_do_not_become_damage_observations():
    rows=[{"路线":"S7","方向":"上行","起点m":k,"终点m":k+500,"行号":str(k)} for k in (0,500,1000)]
    question="汇总水损害和桥涵构造物的距离关联。"
    result=compare_positions(question,rows,followups=["桥涵位置为K0+250和K1+400。"],instructions="")
    assert [r["最近区间距离m"] for r in result["rows"]]==[0,250,0]
    assert all(r["水损害位置"]=="待核" for r in result["rows"])
    assert "近远" in result["summary"] and not result["complete"]


def test_spatial_group_contradiction_retains_gap():
    rows=[{"路线":"S7","方向":d,"起点m":0,"终点m":500,"行号":d} for d in ("上行","下行")]
    result=compare_positions("汇总水损害和桥涵距离关联",rows,followups=["桥涵位于K0+250和K1+400。"],instructions="")
    assert not result["rows"] and result["warnings"]


def test_unrelated_lists_and_scenario_do_not_activate_comparison():
    assert not run(prompt="K0-K1大修，K1-K2预防性养护。")["applicable"]


def test_wrong_route_followup_cannot_change_register_or_geometry():
    result = run("G12下行台账K1-K2段坑槽8个中，有3个重复，请扣除。", prompt="S7上行"+PAIRS)
    assert result["warnings"] and result["evidence"]["deductions"] == 0
    rows = [{"路线":"S7","方向":"上行","起点m":0,"终点m":500}]
    result = compare_positions("计算桥涵距离", rows, followups=["G12下行桥涵位于K0+250。"])
    assert result["warnings"] and not result["rows"]


CUT_A="台账K1-K2裂缝17米，其中5米重复，请扣除。"
CUT_B="台账K1-K2坑槽8个，其中3个重复，请剔除。"


@pytest.mark.parametrize("undo",["撤销上次扣除。","撤回上一轮扣重","取消刚才的去重","撤销上一次剔除","撤销上次调整"])
def test_latest_register_undo_leaves_earlier_edits_intact(undo):
    r=run(CUT_A,CUT_B,undo)
    assert {(x["指标"],x["扣重"]) for x in r["rows"] if x["起点m"]==1000}=={("裂缝",5),("坑槽",0)}
    assert r["evidence"]["differences"]==1


def test_targeted_undo_across_unrelated_turns_and_global_reset():
    r=run(CUT_B,"请再核对证据来源。","撤销上次扣除。")
    assert r["evidence"]["deductions"]==0
    assert run(CUT_A,CUT_B,"恢复原始条件")["evidence"]["deductions"]==0
    assert run(CUT_A,"核实来源","撤销上次修改")["evidence"]["deductions"]==1
    assert run(CUT_A,"撤销上次扣除",CUT_A)["evidence"]["deductions"]==1


def test_register_undo_and_global_scope_replay_do_not_pop_twice():
    from pavement_knowledge.agent_v5.orchestration_v5_5.scope import select
    active=select([PAIRS,CUT_A,CUT_B,"撤销上次扣除","撤销上一轮调整"],[]).active
    assert run(*active[1:])["evidence"]["deductions"]==2
    assert run(CUT_A,CUT_B,"撤销上次预算调整")["evidence"]["deductions"]==2
