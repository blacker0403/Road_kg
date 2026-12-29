"""Synthetic one-lane stress probes. Never import private measurements or use a production service."""
from argparse import ArgumentParser
from pathlib import Path
from time import monotonic
import gc
import json
import os
import resource
import sys

from pavement_knowledge.agent_v6.decision_template import planning_inputs
from pavement_knowledge.decision_v4_1.rolling_unified_planner import UnifiedUnit, run_unified_rolling_plan


def run(n, supported):
    start = monotonic()
    args=dict(policy_mode="target_inversion",assessment_rule="gt_gt",rate_cutoff=90,
              target_good_rate=88,funding_basis="minimum",library_years=5)
    cfg,req=planning_inputs(args,{},2025,5,None)
    level=95. if supported else 89.
    paths={k:[level]*5 for k in ("pci","rqi","rdi","pbi","sri")}
    units=[UnifiedUnit(segment_id=str(i),route_id="synthetic",highway_grade="expressway",
                       direction="up",lane="1",length_m=100.,start_m=100*i,end_m=100*(i+1),area_m2=375.,
                       pci_t=level,rqi_t=level,rdi_t=level,pbi_t=level,sri_t=level,natural_paths=paths,
                       natural_paths_include_origin=False) for i in range(n)]
    plan=run_unified_rolling_plan(units,req,cfg)
    a=plan.metadata["assessment"]
    assert len(plan.unit_schedule)==n and all(y["evaluated_m"]==100*n for y in a["years"])
    if supported:
        assert plan.metadata["minimum_required_yuan"]==0 and a["funding"]["increment_yuan"]==0
        assert a["search"]["interval_pairs"]>a["search"]["interval_limit"]
    else:
        assert plan.metadata["funding_status"]=="unresolved" and a["search"]["limit_reason"]=="offer_limit"
        assert plan.metadata["minimum_required_yuan"] is None and a["funding"]["increment_yuan"] is None
    peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(synthetic=True,process_peak_bytes=peak if sys.platform=="darwin" else peak*1024,
                elapsed_s=round(monotonic()-start,3),units=n,horizon=5,score=level,search=a["search"],
                minimum_required_yuan=plan.metadata["minimum_required_yuan"],
                funding_status=plan.metadata["funding_status"],evaluated_m=a["coverage"]["evaluated_m"])


if __name__=="__main__":
    os.umask(0o077)
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("--units",type=int,default=32724)
    args=parser.parse_args()
    receipts=[]
    for supported in (True,False):
        receipts.append(run(args.units,supported))
        print(receipts[-1], flush=True)
        gc.collect()
    with args.output.open("x") as stream:
        json.dump(receipts,stream,allow_nan=False,indent=2)

