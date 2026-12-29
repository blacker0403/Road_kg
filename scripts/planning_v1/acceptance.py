"""Read-only whole-network replay. Write only aggregate QA receipts to a new output file."""
from argparse import ArgumentParser
from collections import Counter
from decimal import Decimal
from math import fsum, isclose
from pathlib import Path
import gc
import json
import os
import resource
import sys
import time

from pavement_knowledge.agent_v5 import ROAD
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from pavement_knowledge.decision_v4_1 import load_config
from scripts.planning_v1.folds import read_project


def peak_bytes():
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def recalculate(row, state, weights):
    pieces = state["post_components"]
    profile = weights[row["pavement_type"]][row["highway_grade_code"]]
    total = Decimal("0")
    for k, w in profile.items():
        v = pieces[k]
        if k == "sri" and v is None:
            v = pieces["pwi"]
        total += Decimal(str(w)) * Decimal(str(v))
    return total


def plan(host, h, *, capped=False):
    start = time.monotonic()
    origin = host.latest_year
    label = f"{origin+1}年一年期" if h == 1 else f"{origin+1}年至{origin+h}年五年期"
    args = _route_workbench(label+"，按可评车道公里，PQI大于90为优等路，优等路率需要高于88%，反求最低养护资金。",origin=origin)
    if capped:
        args.update(funding_basis="capped", annual_caps_yuan=[10_000_000.] * h)
    out = host.execute("generate_maintenance_plan", args, {})
    elapsed = time.monotonic()-start
    rows, m = out.rows, out.metrics
    a = m["template_metadata"]["assessment"]
    assert m["target_pqi"] is None and a["rule"]=="gt_gt"
    assert len(rows) == len({r["segment_id"] for r in rows}) == m["scope_inventory_units"]
    total = fsum(r["length_m"] for r in rows)
    assert isclose(total,fsum(a["coverage"].values()))
    assert not any(r["scheduled_year"] for r in rows if r["quarantined"] or r["is_special"] or r["pavement_type"]!="asphalt")
    assert isclose(fsum(r["total_spend_yuan"] for r in rows),m["spend_yuan"],abs_tol=.005)
    assert isclose(m["spend_yuan"],a["cost_components"]["setup_yuan"]+a["cost_components"]["area_yuan"],abs_tol=.005)
    weights = load_config()["pqi_weights"]
    methods, actions, included, widths = Counter(), Counter(), 0, Counter()
    good_set = None
    for t, y in enumerate(a["years"]):
        support = set()
        evaluated = good = natural = cash = 0
        for r in rows:
            d, state = r["length_m"], r["yearly"][t]
            if (method := state["method_id"]):
                methods[method] += state["spend_yuan"]
                actions[method] += 1
                assert state["immediate_gain"] and state["recovery_assumption"]
            cash += state["spend_yuan"]
            if state["assessment_good_m"] is None:
                if (t==0 and r["pavement_type"]=="asphalt" and not r["quarantined"]
                        and (limits := state.get("natural_pqi_bounds")) and None not in limits):
                    widths[str(round(limits[1]-limits[0],6))] += d
                continue
            support.add(r["segment_id"])
            evaluated += d
            if state["natural_pqi"] > 90:
                natural += d
            if recalculate(r, state, weights) > Decimal("90"):
                good += d
                assert state["assessment_good_m"] == d
            else:
                assert state["assessment_good_m"] == 0
        if good_set is None:
            good_set = support
            included = len(support)
        assert good_set == support
        assert (y["good_m"],y["natural_good_m"],y["evaluated_m"]) == (good,natural,evaluated)
        assert isclose(y["unknown_m"]+evaluated,total)
        assert y["met"] == (100*good > 88*evaluated)
        assert y["required_m"] == (round(evaluated*a["length_scale"])*88//100+1)/a["length_scale"]
        assert isclose(m["yearly_panel"][t]["spend_yuan"],cash,abs_tol=.005)
        for k, v in [("good_m", good),("evaluated_m", evaluated),("total_m",total),("spend_yuan",cash)]:
            assert isclose(fsum(r[k] for r in y["routes"]),v,abs_tol=.005)
    if m["funding_status"]=="minimum_verified":
        assert m["funding_lower_bound_yuan"] == m["spend_yuan"] == m["minimum_required_yuan"]
        assert all(y["met"] for y in a["years"])
    print("seed" if host.uses_seed_snapshot else "import",h,capped,len(rows),m["spend_yuan"],
          m["funding_status"],round(elapsed,2),flush=True)
    keep = ("origin","horizon_years","scheduled_sections","scheduled_units","scope_inventory_units",
            "safety_review_units","plan_level","forecast_model","area_m2","total_treated_km","unmet_safety_recheck_count",
            "spend_yuan","annual_caps_yuan","solver_status","funding_status","minimum_required_yuan",
            "funding_lower_bound_yuan","funding_gap_yuan","forecast_backed","funding_constraints")
    yearly = [{k:r[k] for k in ("year","treated_units","sections","spend_yuan","kpi_status","evaluated_target_met")}
              for r in m["yearly_panel"]]
    return dict(assessment=a,yearly=yearly,covered_units=included,amount_by_method_yuan=methods,
                actions_by_method=actions,partial_width_m=widths,elapsed_s=round(elapsed,3),process_peak_bytes=peak_bytes(),
                **{k:m.get(k) for k in keep})


def forecast(host, h):
    start=time.monotonic()
    out=host.execute("run_performance_forecast",dict(horizon_years=h),dict(metric="PQI"))
    points=[r for r in out.rows if r["yearly"]]
    for r in points:
        assert r["knowledge_kind"]=="model_prediction" and len(r["yearly"])==h
    risk = [r["yearly"][0].get("pqi_prob_le90_raw") for r in points]
    risk = [p for p in risk if p is not None]
    assert all(0 <= p <= 1 for p in risk)
    partial=[r for r in out.rows if r.get("pqi_bounds")]
    assert all(not r["yearly"] and len(r["pqi_bounds"])==h for r in partial)
    widths=Counter()
    for r in partial:
        x = r["pqi_bounds"][0]
        widths[str(round(x["upper"]-x["lower"],6))]+=r["end_m"]-r["start_m"]
    print("forecast",h,len(points),len(risk),widths,flush=True)
    assert h!=1 or len(risk)==len(points)>0
    return dict(rows=len(out.rows), point_units=len(points), risk_units=len(risk), partial_units=len(partial),
                partial_width_m=widths,model=out.metrics["selected_model"],elapsed_s=round(time.monotonic()-start,3))


def run(folder,output,mode):
    manager, pid, host=read_project(folder)
    if mode=="seed":
        host=DomainAdapter("workspace",manager,ROAD,forecast_version="v3_4",decision_version="v4_1")
    result=dict(mode=mode, project_version=host.data_version, parameter_version=host.parameter_version,
                independent_recalculation=True)
    for h in (1,5):
        result[str(h)]=forecast(host,h) if mode=="forecast" else plan(host,h)
        gc.collect()
    if mode=="forecast":
        fresh=read_project(folder)[-1]
        for h in (1,5):
            repeat=forecast(fresh,h)
            for key in repeat.keys()-{"elapsed_s"}:
                assert repeat[key]==result[str(h)][key]
        result["reopened_replay"]=True
    else:
        assert result["1"]["assessment"]["coverage"]==result["5"]["assessment"]["coverage"]
        assert result["1"]["assessment"]["years"][0]["natural_good_m"]==result["5"]["assessment"]["years"][0]["natural_good_m"]
        if mode=="import":
            bounded=result["annual_cap_control"]=plan(host,5,capped=True)
            assert bounded["spend_yuan"]==result["5"]["spend_yuan"]
            assert bounded["assessment"]["search"]["caps_checked"]
    result.update(process_peak_bytes=peak_bytes())
    with output.open("x") as stream:
        json.dump(result,stream,ensure_ascii=False,allow_nan=False,indent=2,sort_keys=True)


if __name__=="__main__":
    os.umask(0o077)
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--mode",choices=["seed","import","forecast"],default="import")
    args=parser.parse_args()
    run(args.folder,args.output,args.mode)

