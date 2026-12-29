"""Aggregate the private outer folds without copying surveys, notes or per-unit results."""
from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path
import json

import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v3_1 import SUBINDICES
from pavement_knowledge.prediction_v3_1.panel_adapter import WEIGHTS
from pavement_knowledge.prediction_v3_4.planning_v1 import (
    calibrate, calibrated_probability, couple, deployment_gate, measure, VERSION,
)

SEED = 42
EXPLORATORY_YEAR = 2025


def bands(frame, estimates):
    output = []
    for field, groups in (("route",frame.route_id),
                          ("age",pd.cut(frame.service_age_years,[-1,5,10,15,np.inf]).astype(str)),
                          ("distance_to_90",pd.cut(abs(frame.base-90.), [-1,1,2,5,np.inf]).astype(str))):
        for name, ids in groups.groupby(groups, observed=True).indices.items():
            subset = frame.iloc[ids]
            output.append(dict(by=field, value=str(name),
                               estimates={arm:measure(subset,values[ids]) for arm,values in estimates.items()}))
    return output


def resample(frame, candidate, *, count=399):
    """Paired route and kilometre cluster bootstrap, never individual independent rows."""
    d = frame[["route_id","block","length_m"]].copy()
    d["mae"] = (np.abs(candidate-frame.observed)-np.abs(frame.long-frame.observed))*frame.length_m
    d["cross"] = frame.length_m * (((candidate>90)!=frame.observed.gt(90)).astype(float)
                                  -(frame.long.gt(90)!=frame.observed.gt(90)).astype(float))
    records = d.groupby(["route_id","block"])[["length_m","mae","cross"]].sum()
    routes = [s.to_numpy(float) for _,s in records.groupby(level=0)]
    rng = np.random.default_rng(SEED)
    draws = []
    for _ in range(count):
        samples = rng.integers(0,len(routes),size=len(routes))
        combined = sum((routes[i][rng.integers(0,len(routes[i]),size=len(routes[i]))].sum(axis=0)
                        for i in samples), np.zeros(3))
        draws.append([combined[1]/combined[0],100*combined[2]/combined[0]])
    lo, hi = np.percentile(draws,[2.5,97.5],axis=0)
    return dict(seed=SEED, draws=count, routes=len(routes), clusters=len(records),
                delta_mae=[float(lo[0]),float(hi[0])], delta_wrong_rate_pp=[float(lo[1]),float(hi[1])])


def stitched(frame, alpha):
    """Compare alternatives component by component on a complete set of long knots."""
    keys = ["route_id","segment_id","direction_code","lane_code","start_m","end_m"]
    d = frame.sort_values(keys+["horizon"]).copy()
    h = int(d.horizon.max())
    if d.duplicated([*keys,"horizon"]).any() or not d.groupby(keys).size().eq(h).all():
        raise ValueError("Incomplete physical paths")
    for strategy,weight in [("annual_first",1.),("blend",alpha)]:
        total = np.zeros(len(d))
        for k,w in zip(SUBINDICES, WEIGHTS, strict=True):
            long = d[k].to_numpy(float).reshape((-1,h))
            annual = d[k+"_annual"].to_numpy(float)[::h]
            pred = couple(long,annual,weight=weight).ravel()
            total += np.where(d[w].gt(0.),pred*d[w],0.)
        d[strategy] = total
    return d


def residual_paths(d, history):
    """Benchmarks with only previously observable lead-specific empirical losses."""
    out = d.copy()
    if history.empty:
        out["piecewise"] = out.base
        out["adjusted_s"] = out.long
        return out
    stats = {}
    for h, rows in history.groupby("horizon"):
        w = rows.length_m
        stats[h] = (max(0.,float(np.average(rows.base-rows.observed,weights=w))),
                    float(np.average(rows.observed-rows.long,weights=w)))
    h = int(d.horizon.max())
    loss = np.maximum.accumulate([stats.get(k,(0.,0.))[0] for k in range(1,h+1)])
    adjustment = [stats.get(k,(0.,0.))[1] for k in range(1,h+1)]
    out["piecewise"] = (out.base-loss[out.horizon.to_numpy(int)-1]).clip(0.,100.)
    values = np.minimum(out.base, out.long + np.asarray(adjustment)[out.horizon.to_numpy(int)-1])
    out["adjusted_s"] = np.minimum.accumulate(np.asarray(values).reshape(-1,h),axis=1).ravel().clip(0.,100.)
    return out


def summarize(scratch, availability="lagged"):
    proofs = {}
    for path in sorted(scratch.glob(f"{availability}-*.json")):
        audit = json.loads(path.read_text())
        if audit["version"] != VERSION or (audit["trained_through"] or 0) > audit["as_of_year"]:
            raise ValueError("Unverified or stale fit")
        route = audit["holdout"]
        if route in audit["training_routes"]:
            raise ValueError("Training routes overlap withheld examples")
        proofs[(route,audit["as_of_year"])] = (path.with_suffix(".parquet"),audit)
    if not proofs or len({v[1]["project_version"] for v in proofs.values()}) != 1:
        raise ValueError("Require one project version")
    output, long_folds, diagnostics, training, risks = [], [], [], [], []
    gates = {"annual":[],"blend":[]}
    for route in sorted({k[0] for k in proofs}, key=lambda k:k or ""):
        history = pd.DataFrame()
        for _,origin in sorted(k for k in proofs if k[0]==route):
            path, audit = proofs[(route,origin)]
            training.append(audit)
            d = pd.read_parquet(path)
            if not d.origin.eq(origin).all():
                raise ValueError("Wrong origin")
            fold = dict(origin=origin, holdout=route, scope="route_holdout" if route else "temporal")
            use = d if route is None else d.loc[d.route_id.eq(route)]
            past = history if history.empty else history.loc[history.target_year.le(origin)].copy()
            if not past.empty and route is not None:
                past = past.loc[past.route_id.ne(route)]
            if not past.empty:
                policy = calibrate(past.loc[past.horizon.eq(1)],origin,exclude_route=route)
            else:
                policy = dict(candidate_weight=0., knots=[0.,1.], probabilities=[0.,1.], observations=0,
                              last_label=None, calibrated=False, blocks=0)
            use = residual_paths(stitched(use,policy["candidate_weight"]),past)
            for h, group in use.groupby("horizon"):
                sub = group.dropna(subset=["base","observed","long"])
                if sub.empty:
                    continue
                regular = sub.dropna(subset=["annual","blend","annual_first"])
                target = regular if not regular.empty else sub
                methods = ["base","long","piecewise","adjusted_s"]
                if not regular.empty:
                    methods += ["annual_first","blend"]
                long_folds.append(dict(**fold, horizon=int(h), exploratory=origin+h>=EXPLORATORY_YEAR,
                                       matched_before_forecast=len(group.dropna(subset=["base","observed"])),
                                       models={arm:measure(target,target[arm]) for arm in methods}))
            subset = use.loc[use.horizon.eq(1)].dropna(subset=["base","annual","long","observed","raw","blend"])
            if not subset.empty:
                cal = calibrated_probability(subset.raw,policy)
                models = {k:measure(subset,subset[k]) for k in ("base","long","annual","blend")}
                if subset.habit.notna().all():
                    models["observed_habit"] = measure(subset,subset.habit)
                raw = measure(subset,subset.annual,probability=subset.raw)
                estimated = measure(subset,subset.annual,probability=cal)
                risks.append(dict(**fold, raw=raw, estimated=estimated, calibrated=policy["calibrated"]))
                roll = {k:v for k,v in policy.items() if k not in {"knots","probabilities"}}
                in_test = origin+1 < EXPLORATORY_YEAR
                output.append(dict(**fold, policy=roll, exploratory=not in_test, models=models,
                                   bootstrap={arm:resample(subset,subset[arm]) for arm in gates}))
                if not route:
                    diagnostics.append(dict(**fold, groups=bands(subset,{arm:subset[arm].to_numpy()
                                                                         for arm in ("long","annual","blend")})))
                if in_test:
                    for arm,records in gates.items():
                        records.append(dict(**fold, arm=arm, long=models["long"],candidate=models[arm],
                                            funding_regret_yuan=None))
            usable = d.dropna(subset=["base","long","observed"])
            history = pd.concat([history,usable],ignore_index=True)
    return dict(version=VERSION,availability=availability,seed=SEED,observed_endpoint="next_inspection",
                intervention_exposure="unknown",exploratory_from=EXPLORATORY_YEAR, fits=training,
                gates={k:deployment_gate(records,exposure_known=False) for k,records in gates.items()},
                first_year=output, multi_year=long_folds, risks=risks,diagnostics=diagnostics)


if __name__=="__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("scratch",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--availability",default="lagged",choices=["lagged","same_year","confirmed"])
    args = parser.parse_args()
    summary = summarize(args.scratch,args.availability)
    with args.out.open("x") as handle:
        json.dump(summary,handle,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2)
    print(len(summary["fits"]),len(summary["first_year"]),summary["gates"])

