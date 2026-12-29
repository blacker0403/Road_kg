"""Independent small-network enumeration, conditional renewal and immutable prefixes."""
from copy import deepcopy
from itertools import product

import pytest

from pavement_knowledge.agent_v6.decision_template import planning_inputs, decision_metrics
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
from tests.planning_v1.test_corridors import unit, M


def problem(h=3, *, rate=88, cap=None, life=2):
    args = dict(library_years=h, target_good_rate=rate, rate_cutoff=90, assessment_rule="gt_gt",
                funding_basis="minimum" if cap is None else "capped", policy_mode="target_inversion")
    if cap is not None:
        args["annual_caps_yuan"] = cap
    cfg, req = planning_inputs(args, {}, 2025, h, None)
    spec = cfg["treatments"][M]
    spec.update(price_hi=2., min_length_m=200., setup_yuan=30., life_years=[life,life],
                recovery=dict.fromkeys(("pci","rqi","sri","pbi","rdi"),1.), post_cap_pci=100.)
    cfg["treatments"] = {M:spec}
    return cfg,req,args


def test_renew_only_after_expiry_preserve_per_year_costs_area_and_section_ids():
    cfg,req,args=problem()
    result=planner.run_unified_rolling_plan([unit(0),unit(1)],req,cfg)
    assert result.metadata["funding_status"]=="minimum_verified"
    assert result.total_spend_yuan == 3060.
    assert [x["spend_yuan"] for x in result.yearly_panel]==[1530.,0.,1530.]
    assert [x["setup_yuan"] for x in result.yearly_panel]==[30.,0.,30.]
    assert result.scheduled_sections==2 and result.total_treated_km==.4
    assert result.metadata["assessment"]["renewal_actions"]==2
    assert result.metadata["assessment"]["funding"]["indicator_only_yuan"]==3060.
    row = result.unit_schedule[0]
    assert [y["method_id"] for y in row["yearly"]] == [M,None,M]
    assert [a["year"] for a in row["interventions"]]==[2026,2028]
    assert [a["construction_section_id"] for a in row["interventions"]]==["2026-0001","2028-0001"]
    assert row["yearly"][2]["initial_pci"]==90 and row["yearly"][2]["post_pci"]==100.
    assert row["mobilizations"]==2 and row["setup_yuan"]==60.
    m=decision_metrics(result,req,args)
    assert m["area_m2"]==1500. and m["cost_breakdown"]["primary_yuan"]==3000.
    assert m["route_summary"][0]["scheduled_sections"]==2
    assert [v["preventive_cost_yuan"] for v in m["yearly_panel"]]==[1530.,0.,1530.]
    assert m["present_value_yuan"]==round(sum(r["present_value_yuan"] for r in result.unit_schedule),2)


def test_locked_annual_choices_include_locked_empty_space_and_allow_later_renewal():
    cfg,req,_=problem(cap=[2000.,0.,2000.])
    units=[unit(0),unit(1)]
    frozen=planner.LockedYears(1,frozenset({("0",0,M),("1",0,M)}))
    r=planner.run_unified_rolling_plan(units,req,cfg,locked=frozen)
    assert r.metadata["funding_status"]=="minimum_verified"
    assert [p["spend_yuan"] for p in r.yearly_panel]==[1530.,0.,1530.]
    assert r.metadata["assessment"]["locked_through"]==2026
    no_jobs=planner.LockedYears(1,frozenset())
    no=planner.run_unified_rolling_plan(units,req,cfg,locked=no_jobs)
    assert no.metadata["funding_status"]=="cap_infeasible"
    assert no.yearly_panel[0]["spend_yuan"]==0.
    with pytest.raises(ValueError,match="锁定"):
        planner.run_unified_rolling_plan(units,req,cfg,locked=planner.LockedYears(1,frozenset({("0",0,M)})))


def test_early_safety_contract_can_be_renewed_for_one_late_binding_floor():
    cfg,req,_=problem()
    units=[unit(0,95.,safety_recheck=True),unit(1,95.)]
    for u in units:
        u.natural_paths={k:[95.,94.,90.] for k in ("pci","rqi","rdi","pbi","sri")}
    r=planner.run_unified_rolling_plan(units,req,cfg)
    assert [p["spend_yuan"] for p in r.yearly_panel]==[1530.,0.,1530.]
    assert r.metadata["assessment"]["funding"]["base_yuan"]==1530.
    assert r.metadata["assessment"]["funding"]["increment_yuan"]==1530.
    assert r.metadata["assessment"]["funding"]["indicator_only_yuan"]==1530.


def brute(baseline, rate, caps):
    """Exhaust binary unit/year choices with two-year support. No optimizer helper used."""
    h,n=len(baseline),len(baseline[0])
    best=None
    for schedule in product(product([0,1],repeat=n), repeat=h):
        bill=0
        for t,current in enumerate(schedule):
            previous=schedule[t-1] if t else [0]*n
            if any(a and b for a,b in zip(current,previous)):
                break
            cells=(0,*current,0)
            if any(cells[i:i+3]==(0,1,0) for i in range(n)):
                break
            starts=sum(cells[i:i+2]==(0,1) for i in range(n))
            cost=750*sum(current)+30*starts
            if caps is not None and cost>caps[t]:
                break
            if sum(v>90 or a or b for v,a,b in zip(baseline[t],current,previous))*100<=rate*n:
                break
            bill+=cost
        else:
            best=bill if best is None else min(bill,best)
    return best


@pytest.mark.parametrize("rate,caps",[(33,None),(66,None),(75,None),(88,[3050,0,2300]),(88,[2000,2000,2000])])
def test_joint_solver_matches_exhaustive_cross_year_optimum(rate,caps):
    baseline=[[90,93,94,91],[90,90,93,91],[90,90,90,90]]
    cfg,req,_=problem(rate=rate,cap=caps)
    units=[unit(i,baseline[0][i]) for i in range(4)]
    for i,u in enumerate(units):
        u.natural_paths={key:[row[i] for row in baseline] for key in ("pci","rqi","rdi","pbi","sri")}
    result=planner.run_unified_rolling_plan(units,req,cfg)
    best=brute(baseline,rate,caps)
    if best is None:
        assert result.metadata["funding_status"] in ("cap_infeasible","infeasible")
    else:
        assert result.metadata["funding_status"]=="minimum_verified"
        assert result.metadata["minimum_required_yuan"]==best
        assert all(y["evaluated_target_met"] for y in result.yearly_panel)


def test_repeated_treatments_reconcile_saved_history_and_audit():
    import pandas as pd
    from pavement_knowledge.agent_v6.rolling_revision import compare
    from pavement_knowledge.agent_v6.rolling_library import page
    from pavement_knowledge.agent_v6.section_audit import check
    cfg,req,args=problem()
    r=planner.run_unified_rolling_plan([unit(0),unit(1)],req,cfg)
    m=decision_metrics(r,req,args)
    merged=compare([],r.unit_schedule)
    assert len(merged["annual"])==2 and merged["annual"][-1]["current_yuan"]==1530.
    assert merged["spend_change_yuan"]==3060. and compare(r.unit_schedule,r.unit_schedule)["count"]==0
    result=check(r.unit_schedule)
    assert result["sections"]==2 and result["area_m2"]==1500. and result["setup"]==60.
    assert result["scheduled"]==4 and result["cash"]==3060.
    paged=page(m,pd.DataFrame(r.unit_schedule),year=2028)
    assert paged["count"]==2 and sum(r["total_spend_yuan"] for r in paged["rows"])==1530.
    assert paged["rows"][0]["scheduled_year"]==2028


def test_limit_is_uncertain_not_zero_not_infeasible():
    cfg,req,_=problem()
    cfg["solver_limits"]={"offers":1}
    r=planner.run_unified_rolling_plan([unit(0),unit(1)],req,cfg)
    assert r.metadata["funding_status"]=="unresolved"
    assert r.metadata["assessment"]["search"]["limit_reason"]=="offer_limit"
    assert r.metadata["minimum_required_yuan"] is None and r.metadata["assessment"]["funding"]["increment_yuan"] is None


def test_unrestricted_certificate_reused_only_when_all_budget_checks_pass():
    units=[unit(0,95.,safety_recheck=True),unit(1,95.)]
    cfg,req,_=problem(cap=[5000.,5000.,5000.])
    cfg["solver_limits"]={"offers":1}
    result=planner.run_unified_rolling_plan(units,req,cfg)
    assert result.metadata["funding_status"]=="minimum_verified"
    assert result.metadata["assessment"]["search"]["caps_checked"] is True
    assert result.total_spend_yuan==1530.
    # 35% of 4,000 fails the safety cap, even though the total envelope is large enough.
    cfg,req,_=problem(cap=[4000.,5000.,5000.])
    r=planner.run_unified_rolling_plan(units,req,cfg)
    assert [v["spend_yuan"] for v in r.yearly_panel]==[0.,1530.,0.]
    cfg,req,_=problem()
    req.safety_budget_cap_ratio=0.
    assert planner.run_unified_rolling_plan(units,req,cfg).total_spend_yuan==0.


def test_solver_limit_rejects_a_locked_bill_above_the_proposed_ceiling():
    cfg,req,_=problem(cap=[500.,10000.,10000.])
    cfg["solver_limits"]={"offers":1}
    frozen=planner.LockedYears(1,frozenset({("0",0,M),("1",0,M)}))
    with pytest.raises(ValueError,match="锁定"):
        planner.run_unified_rolling_plan([unit(i,95.,safety_recheck=i==3) for i in range(4)],req,cfg,locked=frozen)


def test_recovery_is_auditable_in_export_including_later_repeat_and_price_source():
    from io import BytesIO, StringIO
    import csv
    from openpyxl import load_workbook
    from pavement_knowledge.decision_v4_1.template_exporter import (
        build_template_library, export_template_csv, export_template_xlsx,
    )
    cfg, req, _ = problem()
    result = planner.run_unified_rolling_plan([unit(0),unit(1)],req,cfg)
    template = build_template_library(result=result)
    csv_row = next(csv.DictReader(StringIO(export_template_csv(template).decode("utf-8-sig"))))
    book = load_workbook(BytesIO(export_template_xlsx(template)))
    table, notes = book.worksheets[0], book.worksheets[-1]
    xlsx_row = dict(zip((c.value for c in table[1]),(c.value for c in table[2]),strict=True))
    for row in (xlsx_row,csv_row):
        assert float(row["2026年无新增养护PQI"]) == 90.
        assert float(row["2026年养护情景PQI差值"]) == 10.
        assert 0 < float(row["2027年养护情景PQI差值"]) < 10
        assert float(row["2028年养护情景PQI差值"]) == 10.
        assert "PCI +10" in row["2026年分项回升与后续衰减"]
        assert not row["2027年分项回升与后续衰减"]
        assert "参考" in row["2028年分项回升与后续衰减"]
        assert "代理" in row["2028年计价依据"]
    text = " ".join(str(c.value) for r in notes for c in r)
    assert "最多安排一次" not in text and "寿命到期" in text and "CREF_012" in text


def test_saved_section_audit_separates_expired_renewal_from_a_real_station_collision():
    from pavement_knowledge.agent_v6.section_audit import check
    cfg,req,_=problem()
    r=planner.run_unified_rolling_plan([unit(0),unit(1)],req,cfg)
    rows = [{k:v for k,v in row.items() if k!="yearly"} for row in r.unit_schedule]
    reviewed = check(rows)
    assert reviewed["physical_scheduled"]==2 and reviewed["scheduled"]==4
    assert reviewed["renewal_actions"]==2 and reviewed["overlap_units"]==0
    assert reviewed["cross_year_units"]==reviewed["duplicate_units"]==0
    assert sum(item["renewals"] for item in reviewed["items"])==2
    assert all(item["method"] and not item["issues"] for item in reviewed["items"])
    foreign = deepcopy(rows[0])
    foreign.update(segment_id="other",interventions=None,construction_section_id="foreign",scheduled_year=2029)
    conflict = check([*rows,foreign])
    assert conflict["overlap_units"]==conflict["cross_year_units"]==3
    assert conflict["duplicate_units"]>=2
    tampered=deepcopy(rows)
    tampered[0]["interventions"][0]["service_life_years"]=5
    altered=check(tampered)
    assert altered["renewal_actions"]==1 and altered["cross_year_units"]==2

