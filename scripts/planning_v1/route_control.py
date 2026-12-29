"""Independent route-only comparison; no route floor is imposed on the whole network."""
from argparse import ArgumentParser
from math import fsum
from pathlib import Path
import json
import os
import resource
import time

from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from scripts.planning_v1.folds import read_project


def run(folder,route):
    _,_,adapter=read_project(folder)
    year = adapter.latest_year
    args=_route_workbench("五年期规划，PQI大于90为优等路，优等路率高于88%，反求最低养护资金。", origin=year)
    start=time.monotonic()
    result=adapter.execute("generate_maintenance_plan",args,dict(route=route))
    elapsed=time.monotonic()-start
    audit=result.metrics
    assert {r["route_id"] for r in result.rows}=={route}
    a = audit["template_metadata"]["assessment"]
    assert a["rule"]=="gt_gt" and len(a["years"])==5
    years=[]
    for t,y in enumerate(a["years"]):
        spend=round(fsum(r["yearly"][t]["spend_yuan"] for r in result.rows),2)
        improvement=fsum(r["yearly"][t].get("assessment_good_m") or 0 for r in result.rows)
        assert spend==audit["yearly_panel"][t]["spend_yuan"] and improvement==y["good_m"]
        years.append({k:v for k,v in y.items() if k!="routes"} |
                     dict(shortfall_m=max(0,y["required_m"]-y["good_m"]), spend_yuan=spend))
    keys=("scheduled_units","scheduled_sections","spend_yuan","funding_status","funding_lower_bound_yuan",
          "funding_gap_yuan","minimum_required_yuan","funding_constraints")
    return dict(route=route, network_restriction=False, comparison_only=True, project_version=adapter.data_version,
                elapsed_s=round(elapsed,3), process_peak_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                years=years, coverage=a["coverage"], search=a["search"], funding=a["funding"],
                renewal_actions=a["renewal_actions"], **{key:audit[key] for key in keys})


if __name__=="__main__":
    os.umask(0o077)
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--route",default="G80")
    args=parser.parse_args()
    receipt=run(args.folder,args.route)
    with args.output.open("x") as stream:
        json.dump(receipt,stream,ensure_ascii=False,indent=2,allow_nan=False)
    print(receipt["funding_status"],receipt["minimum_required_yuan"],receipt["search"])

