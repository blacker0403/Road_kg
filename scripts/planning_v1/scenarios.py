"""Local paired decision scenarios, shock fields and minimum-cost opportunity losses."""
from argparse import ArgumentParser
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import gc
import json
import os
from pathlib import Path
import resource
import time

import numpy as np
import pandas as pd

from pavement_knowledge.agent_v5.project_parameters import pricing_geometry
from pavement_knowledge.agent_v6.decision_template import (planning_inputs, restore_pavement_aliases, overlay_review_fields)
from pavement_knowledge.agent_v6.planning_premises import resolve_premises
from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
from pavement_knowledge.decision_v4_1.treatment_v1 import estimate, scenario
from pavement_knowledge.prediction_v3_1 import SUBINDICES
from pavement_knowledge.prediction_v3_4.planning_v1 import (fit_pair,calibrate,calibrated_probability,couple,
                                                           shock_scenarios)
from scripts.planning_v1.folds import read_project
from scripts.planning_v1.events import cases

MICRO = "TRT_MICRO_SURFACING"


def prefix(source,year):
    return source.loc[~source.quality_blocked.fillna(False) & source.pavement_type.ne("cement")
                      & source.as_of_year.le(year)]


def as_units(frame, short, long, w, parameters, origin, h):
    ids=long.loc[long.horizon.eq(1),"segment_id"].tolist()
    index=short.set_index("segment_id").reindex(ids)
    if len(set(ids))!=len(ids) or not long.segment_id.eq(np.repeat(ids,5)).all():
        raise ValueError("The long forecast is not uniquely keyed")
    cols={}
    for key in SUBINDICES:
        cols[key]=couple(long[key].to_numpy(float).reshape(-1,5),index[key+"_mean_forecast"].to_numpy(float),
                         weight=w)
    paths={sid:{k:path[i,:h].tolist() for k,path in cols.items() if np.isfinite(path[i,0])}
           for i,sid in enumerate(ids)}
    units=units_from_regional_frame(frame,natural_paths_by_unit=paths,highway_grades=parameters.highway_grades)
    for u in units:
        if u.natural_paths:
            u.forecast_model, u.forecast_origin="scenario_v1",origin
    return units


def score_rows(units,solution,cfg,req):
    """Replay a frozen allocation on the other arm. Infeasible choices cannot save money."""
    annual=np.zeros(req.horizon_years,dtype=float)
    evaluated=np.zeros_like(annual)
    for u,r in zip(units,solution.unit_schedule,strict=True):
        if u.segment_id!=r["segment_id"]:
            raise ValueError("Different physical support")
        if u.pavement_type!="asphalt" or u.input_mode=="pci_fallback" or u.quarantined:
            continue
        state=planner.build_natural_paths(u,req.horizon_years,req.decay_model,cfg)
        for t,record in enumerate(r["yearly"]):
            if record["method_id"]:
                state=planner.treated_component_series(state,t,cfg["treatments"][record["method_id"]],
                         req.horizon_years,req.decay_model,req.post_decay_mode,cfg,req.life_case)
        for t in range(req.horizon_years):
            value=planner._pqi_at(u,state,t,cfg)
            if value is not None:
                evaluated[t]+=u.length_m
                annual[t]+=u.length_m*(value>90.)
    required=np.floor(evaluated*22/25)+1
    return dict(evaluated_m=evaluated.tolist(),good_m=annual.tolist(),shortfall_m=np.maximum(0,required-annual).tolist())


def trial(units,request,cfg,label):
    start=time.monotonic()
    r=planner.run_unified_rolling_plan(units,request,cfg)
    audit=r.metadata
    receipt=audit["assessment"]
    counts=Counter()
    cash=Decimal(0)
    for row in r.unit_schedule:
        for event in row["yearly"]:
            cash+=Decimal(str(event["spend_yuan"]))
            if event["method_id"]:
                counts[event["method_id"]]+=row["length_m"]
    if cash!=Decimal(str(r.total_spend_yuan)):
        raise ValueError("Continuous sections do not reconcile")
    info=dict(label=label, horizon=request.horizon_years, units=len(units), sections=r.scheduled_sections,
              amount_yuan=r.total_spend_yuan, status=audit["funding_status"], lower_yuan=audit["funding_lower_bound_yuan"],
              upper_yuan=r.total_spend_yuan if audit["funding_status"] in ("minimum_verified","feasible_bound") else None,
              gap_yuan=audit["funding_gap_yuan"], funding=receipt["funding"],methods=dict(sorted(counts.items())),
              setup_yuan=receipt["cost_components"]["setup_yuan"],expansion=receipt["search"],
              renewals=receipt["renewal_actions"], seconds=round(time.monotonic()-start,3),coverage=receipt["coverage"],
              years=[{k:v for k,v in y.items() if k!="routes"} for y in receipt["years"]])
    print(label,info["status"],r.total_spend_yuan,r.scheduled_sections,info["seconds"],flush=True)
    return r,info


def run(folder,scratch,output,db):
    m,pid,host=read_project(folder)
    meta=host.meta
    origin=max(meta.years)
    panel=host._v34_eligible_panel(restore_pavement_aliases(m.units(pid,history=True),m.project_dir(pid)))
    p=pricing_geometry(panel.loc[panel.as_of_year.eq(origin)].copy(),meta.parameters.width_m)
    cfg,request=planning_inputs(_route_workbench("五年规划，PQI大于90为优等路，优等路率高于88%，反求最低资金",
                                                origin=origin),{},origin,5,meta.parameters)
    if host.has_overlay:
        p=overlay_review_fields(p,cfg,origin)
    p=resolve_premises(None,meta,{},origin,5).apply_grades(p)
    history=pd.concat([pd.read_parquet(f) for f in sorted(scratch.glob("lagged-temporal-*.parquet"))],ignore_index=True)
    # Never tune on the already-opened 2024→2025 exploration.
    calibration_data=history.loc[history.horizon.eq(1)&history.target_year.lt(2025)].dropna(
                                subset=["long","annual","observed","base","raw"])
    policy=calibrate(calibration_data,origin)
    start=time.monotonic()
    pair=fit_pair(prefix(panel,origin),origin)
    elapsed=round(time.monotonic()-start,3)
    print("dual fit",elapsed,"alpha",policy["candidate_weight"],flush=True)
    matched=pair.long.loc[pair.long.pqi_point.notna()]
    path=matched.pqi_point.to_numpy().reshape(-1,5)
    blocks=pair.current.set_index("segment_id").loc[matched.loc[matched.horizon.eq(1),"segment_id"]].reset_index()
    blocks=blocks.rename(columns={"spatial_block_id":"block"}).assign(length_m=lambda q:q.end_m-q.start_m)
    risk=pair.short.set_index("segment_id").loc[blocks.segment_id,"pqi_prob_le90_raw"].to_numpy()
    calibrated=calibrated_probability(risk,policy)
    risk_info=dict(raw_mean=float(np.average(risk,weights=blocks.length_m)),
                   calibrated_observation_mean=float(np.average(calibrated,weights=blocks.length_m)),
                   calibrated_on=policy["last_label"],blocks=policy["blocks"],weights=policy["candidate_weight"])
    residuals=calibration_data.assign(residual=calibration_data.observed-calibration_data.long)
    shocks=shock_scenarios(blocks,path,residuals,draws=1000,seed=42)
    unknown=pair.short.loc[pair.short.pqi_point.isna() & pair.short.pqi_bound_lo.notna()].copy()
    single=unknown.loc[unknown.route_id.eq("S51") & np.isclose(unknown.pqi_bound_hi-unknown.pqi_bound_lo,10.)]
    lengths=pair.current.set_index("segment_id").loc[single.segment_id]
    partial=dict(unknown_units=len(unknown), single_missing_m=float((lengths.end_m-lengths.start_m).sum()),
                 bounds=single[["pqi_bound_lo","pqi_bound_hi"]].to_numpy().tolist())
    variants=[("long",0.),("annual",1.),("blend",policy["candidate_weight"])]
    summary,paired=[],[]
    records=cases(db)
    for group in ("network","G80"):
        frame=p if group=="network" else p.loc[p.route_id.eq(group)].copy()
        units_by_arm,decisions,values={},{},{}
        horizon=1
        req=replace(request,horizon_years=horizon,annual_caps_yuan=[None])
        for arm,w in variants:
            units=as_units(frame,pair.short,pair.long,w,meta.parameters,origin,horizon)
            ans,info=trial(units,req,cfg,f"{group}_{arm}")
            summary.append(info)
            if group=="G80":
                units_by_arm[arm],decisions[arm],values[arm]=units,ans,info
            if group=="network" and arm=="long" or group=="G80" and arm=="annual":
                for name,price,factor in (("price_21_9",21.9,1.),("price_40",40.,1.),("half_recovery",35.,.5)):
                    alternate=deepcopy(cfg)
                    alternate["treatments"][MICRO]["price_hi"]=price
                    for spec in alternate["treatments"].values():
                        spec["recovery"]={k:v*factor for k,v in spec["recovery"].items()}
                    other,check=trial(units,req,alternate,f"{group}_{arm}_{name}")
                    summary.append(check)
                    del other
                if group=="G80":
                    alt=estimate(records,cfg,origin,exclude_route=group,retrospective=True)
                    other,check=trial(units,req,scenario(cfg,alt,allow_retrospective=True),f"{group}_{arm}_event_scenario")
                    summary.append(check)
                    del other
            del units,ans
            gc.collect()
        for arm,ans in decisions.items():
            for validation,query in units_by_arm.items():
                physical=score_rows(query,ans,cfg,req)
                if physical["evaluated_m"]!=[values[validation]["years"][0]["evaluated_m"]]:
                    raise ValueError("Different denominators")
                if arm==validation and physical["good_m"]!=[values[arm]["years"][0]["good_m"]]:
                    raise ValueError("Schedule does not independently replay")
                lo,hi=values[validation]["lower_yuan"],values[validation]["upper_yuan"]
                regret=None
                if max(physical["shortfall_m"])==0 and lo is not None and hi is not None:
                    regret=[max(0.,round(ans.total_spend_yuan-v,2)) for v in (hi,lo)]
                paired.append(dict(scope=group,source=arm,scenario=validation,simulated_regret_yuan=regret,**physical))
    # Peak native macOS RSS is returned in bytes. No project identifiers are emitted.
    evidence=dict(scenarios=summary,paired=paired,shock_sensitivity=shocks,annual_review=risk_info,
                  pqi_partial=partial,training=pair.audit,fit_seconds=elapsed,
                  peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    with output.open("x") as f:
        json.dump(evidence,f,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2)


if __name__=="__main__":
    os.umask(0o077)
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("scratch",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--db",type=Path,default=Path("databases/pavement_knowledge.duckdb"))
    args=parser.parse_args()
    run(args.folder,args.scratch,args.output,args.db)

