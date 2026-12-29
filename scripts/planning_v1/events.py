"""Aggregate the authorised local event ledger, using only read-only DuckDB connections."""
from argparse import ArgumentParser
from pathlib import Path
from hashlib import sha256
import json

import duckdb

from pavement_knowledge.decision_v4_1 import load_config
from pavement_knowledge.decision_v4_1.treatment_v1 import catalog, estimate, scenario


def cases(db):
    with duckdb.connect(str(db),read_only=True) as con:
        result = con.execute("""
            SELECT m.case_id, m.event_id, m.route_id, r.route_code, m.spatial_eval_block_id, m.treatment_id,
                   m.length_m, m.event_status, m.reported_year, m.available_time_status, m.before_eval_year,
                   m.after_eval_year, m.can_compute_observational_delta, m.re_maintenance_year,
                   m.pre_pqi, m.post_pqi, m.pre_pci_standard, m.post_pci_standard, m.pre_sri, m.post_sri,
                   m.pre_rdi, m.post_rdi, m.pre_rqi, m.post_rqi, m.subsequent_trajectory_json
            FROM maintenance_cases m JOIN routes r USING (route_id)
            WHERE m.case_level = 'unit_subcase' ORDER BY m.case_id""")
        names = [k[0] for k in result.description]
        return [dict(zip(names,row,strict=True)) for row in result.fetchall()]


def evidence(records,origin):
    cfg = load_config()
    primary = estimate(records,cfg,origin)
    sensitivity = estimate(records,cfg,origin,retrospective=True)
    retrospection = scenario(cfg,sensitivity,allow_retrospective=True)
    holdouts = {}
    for code in sorted(set(r["route_code"] for r in records)):
        trial = estimate(records,cfg,origin,retrospective=True,exclude_route=code)
        holdouts[code] = {k:dict(pqi_events=v["pqi_events"],pqi_pairs=v["pqi_pairs"],
                                   usable_pci_events=v["components"]["pci"]["usable_room_events"])
                          for k,v in trial["methods"].items()}
    return dict(origin=origin, unit_subcases=len(records), parent_events=len({v["event_id"] for v in records}),
                confirmed=primary, retrospective=sensitivity, reference=catalog(cfg,"hi"),
                alternative=catalog(retrospection,"hi"), route_held_out=holdouts,
                table="maintenance_cases.unit_subcase", released_for_causal_use=False)


if __name__=="__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("destination",type=Path)
    parser.add_argument("--db",type=Path,default=Path("databases/pavement_knowledge.duckdb"))
    parser.add_argument("--origin",type=int,default=2025)
    args = parser.parse_args()
    out = evidence(cases(args.db),args.origin)
    content = json.dumps(out,sort_keys=True,ensure_ascii=False,allow_nan=False,indent=2)
    with args.destination.open("x") as stream:
        stream.write(content)
    print("events",out["parent_events"],"digest",sha256(content.encode()).hexdigest())
    for k,v in out["retrospective"]["methods"].items():
        print(k,v["pqi_pairs"],v["pqi_events"],v["components"]["pci"]["events"],v["components"]["pci"]["loss_events"])

