"""Frozen prompts and small, purely synthetic project inputs for the V4 evaluation."""
import csv
import json
from pathlib import Path

import pandas as pd

from pavement_knowledge.agent_v4 import EMPTY, ROAD, ROOT
from pavement_knowledge.agent_v4.data_onboarding import CORE, confirm_and_ingest, propose_schema_mapping

CONFIG = ROOT / "configs/agent_v4"
RESULTS = ROOT / "results/research/agent_v4"
TRACE = "G80_GUANGYUN_DOWN_B_67500_67600"
LOCAL = {"LOCAL_WEAR": ("滨海磨耗层", 47.25), "RIVER_SKIN": ("河谷薄层", 53.5)}


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def suite():
    return read_lines(CONFIG/"eval_tasks_v4.jsonl") + read_lines(CONFIG/"eval_scenarios_v4.jsonl")


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def table(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def synthetic(project):
    """Two or three unfamiliar routes. The collision probe reuses IDs, never observations."""
    years = (2024, 2025, 2026) if project in ("coast_full", "coast_no_fwd") else (2026,)
    routes = ["NC-1", "NC-2", "NC-3"] if project == "river_xlsx" else ["NC-1", "NC-2"]
    if project == "collision_g80":
        routes = ["G80_GUANGYUN", "G80"]
    rows = []
    for y in years:
        for k, route in enumerate(routes):
            start = 1800*k
            for i in range(8):
                length = (125, 150, 175)[i % 3]
                sid = TRACE if project == "collision_g80" and k == i == 0 else f"NC{8*k+i+1:02}"
                rows.append(dict(route_id=route, segment_id=sid, direction_code="E", lane_code="01",
                                 start_m=start, end_m=start+length, as_of_year=y, highway_grade="expressway",
                                 pavement_type="asphalt", structure_category="subgrade", width_m=3.75,
                                 pci_standard_t=87.2+.1*i+.2*k+.15*(2026-y), rqi_t=89.+.1*i, rdi_t=91.8,
                                 sri_t=72.+i, pbi_t=99., service_age_years=i+y-2021,
                                 natural_traffic_veh_per_day=9300.+200*k, distress_items="表面磨耗"))
                start += length
    frame = pd.DataFrame(rows)
    if project == "coast_full":
        frame = frame.assign(pssi=97., structural_strength_adequate=True)
    if project == "delta_pci":
        frame = frame[CORE]
    return frame.rename(columns={"pci_standard_t": "损坏分原始口径", "route_id": "道路编号", "segment_id": "单元编号"})


def regional_input(folder, project):
    xlsx = project == "river_xlsx"
    path = Path(folder) / (project + (".xlsx" if xlsx else ".csv"))
    frame = synthetic(project)
    if xlsx:
        frame.to_excel(path, index=False)
    else:
        frame.to_csv(path, index=False)
    method = "RIVER_SKIN" if xlsx else "LOCAL_WEAR"
    name, rate = LOCAL[method]
    overrides = dict(treatment_overrides={method: dict(rule_treatment="TRT_NOVACHIP", name=name, min_length_m=150)},
                     cost_overrides={method: rate})
    return path, overrides


def prepare(manager, project):
    project = EMPTY if project == "__empty__" else project
    if project not in (EMPTY, ROAD) and not manager.project_dir(project).exists():
        path, overrides = regional_input(manager.projects_root.parent, project)
        proposal = propose_schema_mapping(path)
        mapping = proposal.mapping | {"损坏分原始口径": "pci_standard_t"}
        confirm_and_ingest(project, path, mapping, overrides, manager.projects_root)
    return project
