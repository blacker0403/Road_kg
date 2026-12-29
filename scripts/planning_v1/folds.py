"""Local forward/leave-route-out scoring. Keep per-unit folds in private scratch only."""
from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path
import json
import os
import time

import numpy as np
import pandas as pd

from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager
from pavement_knowledge.prediction_v3_1 import SUBINDICES
from pavement_knowledge.prediction_v3_1.panel_adapter import WEIGHTS
from pavement_knowledge.prediction_v3_4.planning_v1 import fit_pair
from pavement_knowledge.prediction_v3_4 import CFG

KEY = ["segment_id", "route_id", "direction_code", "lane_code", "start_m", "end_m"]


def read_project(folder):
    manager = UnifiedProjectManager(folder / "projects")
    pid, = [p.name for p in (folder / "projects").glob("p_*") if p.is_dir()]
    adapter = DomainAdapter("workspace", manager, pid, forecast_version="v3_4", decision_version="v4_1")
    return manager, pid, adapter


def scored(fit, source, origin):
    keys = KEY + [k for k in ("score_version", "management_unit", "pavement_type") if k in source]
    metadata = keys + ["pqi_t", "as_of_year", "quality_blocked", "route_name"]
    truth = source.loc[~source.quality_blocked.fillna(False) & source.pavement_type.eq("asphalt"), metadata].copy()
    base = truth.loc[truth.as_of_year.eq(origin)].drop(columns=["as_of_year", "quality_blocked"])
    base = base.rename(columns={"pqi_t": "base"})
    observed = truth.loc[truth.as_of_year.gt(origin), [*keys, "as_of_year", "pqi_t"]].rename(
        columns={"as_of_year": "target_year", "pqi_t": "observed"})
    current = fit.current[[*KEY,"panel_row_id","spatial_block_id","service_age_years",*WEIGHTS,
                           *[i+"_t" for i in SUBINDICES]]].rename(columns={"spatial_block_id":"block"})
    current = current.merge(base, on=KEY, validate="one_to_one")
    long = fit.long[["panel_row_id","horizon","target_year","pqi_point",*SUBINDICES]].rename(columns={"pqi_point":"long"})
    columns = {"pqi_point":"annual", "pqi_prob_le90_raw":"raw", "pqi_conformal_lo":"lo",
               "pqi_conformal_hi":"hi", "pqi_observed_habit_mean":"habit",
               **{key+"_mean_forecast":key+"_annual" for key in SUBINDICES}}
    if not fit.short.empty:
        short = fit.short[["panel_row_id", *columns]].rename(columns=columns).reset_index(drop=True)
        current = current.merge(short,on="panel_row_id",validate="one_to_one")
    else:
        current = current.assign(**dict.fromkeys(columns.values(), np.nan))
    result = current.merge(long, on="panel_row_id", validate="one_to_many")
    result = result.merge(observed, on=[*keys, "target_year"], how="left", validate="one_to_one")
    result["length_m"] = result.end_m - result.start_m
    result["origin"] = origin
    if not result.length_m.gt(0).all() or not result.target_year.eq(origin + result.horizon).all():
        raise ValueError("Invalid chainage or forecast knot")
    return result.drop(columns=["panel_row_id"])


def run(folder, scratch, *, spatial=True, availability="lagged"):
    manager, pid, adapter = read_project(folder)
    source = adapter._v34_eligible_panel(manager.units(pid,history=True))
    scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
    years = sorted(int(y) for y in source.as_of_year.unique())
    routes = sorted(source.route_id.unique()) if spatial else []
    for route in (None,*routes):
        for origin in years[:-1]:
            if route and (origin == years[0] or not source.loc[source.as_of_year.eq(origin),"route_id"].eq(route).any()):
                continue
            name = f"{availability}-{route or 'temporal'}-{origin}"
            if not all(c.isalnum() or c in "-_" for c in name):
                raise ValueError("Invalid route code")
            proof = scratch / (name + ".json")
            if proof.exists():
                continue
            print(name, "fitting",flush=True)
            start = time.monotonic()
            fit = fit_pair(source, origin, exclude_route=route, score_training=True, availability=availability)
            out = scored(fit, source, origin)
            if route and route in fit.audit["training_routes"]:
                raise ValueError("holdout contamination")
            out.to_parquet(scratch / (name + ".parquet"), index=False)
            with proof.open("x") as f:
                json.dump(dict(fit.audit, seed=CFG["seed"], project_version=adapter.data_version), f,
                          allow_nan=False, sort_keys=True)
            print(name, f"{time.monotonic()-start:.2f}s",len(out),flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--temporal-only", action="store_true")
    parser.add_argument("--availability", choices=["lagged","same_year","confirmed"], default="lagged")
    args = parser.parse_args()
    run(args.folder, args.scratch, spatial=not args.temporal_only, availability=args.availability)

