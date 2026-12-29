"""Ordered, lane-specific screening units and priced offers for strict regional inversion."""
from dataclasses import replace
from io import BytesIO

import pytest

from pavement_knowledge.agent_v6.decision_template import planning_inputs
from pavement_knowledge.decision_v4_1.rolling_unified_planner import run_unified_rolling_plan
from pavement_knowledge.decision_v4_1 import corridors_v1 as c
from tests.planning_v1.test_assessment import segment, strict_plan

M = "TRT_MICRO_SURFACING"


def unit(i,score=90.,**kw):
    return segment(str(i),i*100,100,score,is_special=False,eligible_methods=[M],**kw)


def test_ordered_segments_keep_every_atom_and_preserve_hard_breaks():
    units = [unit(i,97. if i<4 else 79.) for i in range(12)]
    units[6].structure_thickness_conflict = True
    units[8].lane = "2"
    units[10].structure_category = "different"
    blocks = c.partition(units, [[x.pqi_t]*5 for x in units])
    assert sorted(i for b in blocks for i in b)==list(range(len(units)))
    assert blocks[0] == [0,1,2,3] and blocks[1] == [4,5]
    assert all([i] in blocks for i in (6,7,8,9,10,11))
    reverse = c.partition(units[::-1], [[x.pqi_t]*5 for x in units[::-1]])
    assert sorted([[11-i for i in b] for b in reverse]) == sorted(blocks)


def test_soft_score_seam_allows_one_job_hard_structure_seam_does_not():
    units=[unit(0,90.),unit(1,90.),unit(2,98.)]
    plan,_,_=strict_plan(units)
    assert plan.scheduled_sections==1 and plan.yearly_panel[0]["evaluated_target_met"]
    assert len({s["homogeneous_section_id"] for s in plan.unit_schedule})==2
    assert len({s["construction_section_id"] for s in plan.unit_schedule})==1
    units[2].structure_category = "cement-treated"
    plan,_,_=strict_plan(units)
    assert plan.metadata["funding_status"]=="infeasible" and plan.scheduled_sections==0


def test_missing_price_is_visible_and_never_costed_as_zero():
    args = dict(library_years=1,target_good_rate=88,rate_cutoff=90,
                assessment_rule="gt_gt",funding_basis="minimum",policy_mode="target_inversion")
    cfg, req=planning_inputs(args,{},2025,1,None)
    cfg["treatments"][M]["price_hi"]=None
    plan=run_unified_rolling_plan([unit(i) for i in range(3)],req,cfg)
    assert plan.metadata["funding_status"]=="unresolved" and plan.metadata["minimum_required_yuan"] is None
    assert plan.metadata["assessment"]["unpriced_methods"] == [M]
    assert plan.total_spend_yuan==0 and not plan.yearly_panel[0]["evaluated_target_met"]


def test_work_package_costs_reference_effects_and_scoped_candidates():
    result,_,_=strict_plan([unit(i) for i in range(3)])
    info=result.metadata["assessment"]
    assert info["sections"]["units"]==3 and info["sections"]["ordered_segments"]==1
    assert info["methods"][M]["price_basis"]=="proxy"
    assert info["methods"][M]["life_years"]==[4,5]
    assert info["funding"]["indicator_only_yuan"]==result.total_spend_yuan
    assert info["cost_components"]["setup_yuan"]+info["cost_components"]["area_yuan"]==result.total_spend_yuan
    assert all(r["yearly"][0]["recovery_assumption"]=="reference" for r in result.unit_schedule)
    assert all(r["yearly"][0]["immediate_gain"]["pci"]>0 for r in result.unit_schedule)


def test_short_run_needs_physical_evidence_and_discloses_the_exception():
    from pavement_knowledge.decision_v4_1.template_exporter import build_template_library, export_template_csv
    short = unit(0,90.,physical_pocket=True,corridor_length_m=145.)
    r,_,_=strict_plan([short])
    assert r.metadata["funding_status"] == "minimum_verified"
    exc, = r.metadata["assessment"]["length_exceptions"]
    assert exc["section_id"]=="2026-0001" and exc["length_m"]==100.
    assert exc["minimum_m"]>exc["corridor_m"]==145.
    assert "实体障碍物" in r.unit_schedule[0]["verification_note"]
    assert "实体障碍物" in export_template_csv(build_template_library(result=r)).decode("utf-8-sig")
    for unknown in (replace(short,physical_pocket=False),replace(short,corridor_length_m=None)):
        trial,_,_=strict_plan([unknown])
        assert trial.scheduled_sections==0 and trial.metadata["funding_status"]=="infeasible"
        assert not trial.metadata["assessment"].get("length_exceptions")

