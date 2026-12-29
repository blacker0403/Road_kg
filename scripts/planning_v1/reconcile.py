"""Explain snapshot/import cash differences by removing the physical-pocket exemption.

This diagnostic never transfers a site observation to another project. It is
applicable only to the uncapped, non-binding Guangdong coverage comparison.
"""
from argparse import ArgumentParser
from collections import Counter
from dataclasses import replace
import json
import os
from pathlib import Path

from pavement_knowledge.agent_v5.project_parameters import pricing_geometry
from pavement_knowledge.agent_v6.decision_template import planning_inputs, restore_pavement_aliases
from pavement_knowledge.agent_v6.planning_premises import resolve_premises
from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from pavement_knowledge.decision_v4_1.network_loader import load_seed_network_units, units_from_regional_frame
from pavement_knowledge.decision_v4_1.rolling_unified_planner import run_unified_rolling_plan
from scripts.planning_v1.folds import read_project


def code(u):
    return u.route_id.split("_",1)[0]


def key(u):
    direction = {"上行":"UP", "下行":"DOWN"}.get(u.direction,u.direction)
    return code(u), direction, u.lane, u.start_m, u.end_m


def price_by_route(y):
    values = Counter()
    for row in y["routes"]:
        values[row["route_id"].split("_",1)[0]] += row["spend_yuan"]
    return values


def check(folder, directory):
    seed, imported = [json.loads((directory/(name+".json")).read_text())["1"] for name in ("seed","import")]
    assert seed["assessment"]["coverage"] == imported["assessment"]["coverage"]
    assert all(r["assessment"]["funding"]["increment_yuan"]==0 for r in [seed,imported])
    a,b = [price_by_route(r["assessment"]["years"][0]) for r in (seed,imported)]
    different = sorted(k for k in set(a)|set(b) if a[k]!=b[k])
    manager,pid,host=read_project(folder)
    origin = max(host.meta.years)
    assert host.data_version == json.loads((directory/"import.json").read_text())["project_version"]
    args = _route_workbench("一年期规划，PQI大于90为优等路，优等路率高于88%，反求最低资金",origin=origin)
    cfg, request = planning_inputs(args,{},origin,1,None)
    survey = host._v34_eligible_panel(restore_pavement_aliases(manager.units(pid,history=True),manager.project_dir(pid)))
    frame = pricing_geometry(survey.loc[survey.as_of_year.eq(origin)].copy(),host.meta.parameters.width_m)
    frame = resolve_premises(None,host.meta,{},origin,1).apply_grades(frame)
    raw = units_from_regional_frame(frame,highway_grades=host.meta.parameters.highway_grades)
    frozen = load_seed_network_units(as_of_year=origin,horizon_years=1)
    x,y = [[u for u in values if code(u) in different] for values in (frozen,raw)]
    left,right = [{key(u):u for u in units} for units in (x,y)]
    if len(left)!=len(x) or len(right)!=len(y) or left.keys()!=right.keys():
        raise ValueError("同一桩号范围无法一一匹配，不作替代解释。")
    facts = {k:sum(getattr(u,k)!=getattr(right[idx],k) for idx,u in left.items())
             for k in ("is_special","safety_recheck","physical_pocket","structure_category","base_intact",
                       "structural_strength_adequate","area_m2","length_m","pci_t")}
    no_exceptions = [replace(u,physical_pocket=False,corridor_length_m=None) for u in x]
    trial = run_unified_rolling_plan(no_exceptions,request,cfg)
    result = trial.metadata["assessment"]
    assert result["funding"]["increment_yuan"]==0 and trial.metadata["funding_status"]=="minimum_verified"
    constrained = price_by_route(result["years"][0])
    assert all(constrained[k] == b[k] for k in different)
    return dict(compared_units=len(x), differing_fields=facts, conditions="remove_seed_pocket_exemption_only",
                matched_geometry=True, transferred_observations=False,
                routes=[dict(code=k,frozen_yuan=a[k],imported_yuan=b[k],without_exemption_yuan=constrained[k],
                             difference_yuan=b[k]-a[k]) for k in different],
                net_difference_yuan=sum(b.values())-sum(a.values()),
                known_exceptions=seed["assessment"].get("length_exceptions",[]))


if __name__=="__main__":
    os.umask(0o077)
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("directory",type=Path)
    args=parser.parse_args()
    receipt=check(args.folder,args.directory)
    with (args.directory/"reconciliation.json").open("x") as stream:
        json.dump(receipt,stream,allow_nan=False,indent=2,ensure_ascii=False)

