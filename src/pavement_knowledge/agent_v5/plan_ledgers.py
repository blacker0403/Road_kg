"""Publish only complete plans. Compare physical extents, not renumbered work-zone IDs."""
from contextvars import ContextVar
import json
from pathlib import Path
import re
from shutil import rmtree
from tempfile import TemporaryDirectory
from threading import Lock

import pandas as pd

from pavement_knowledge.decision_v3.engineering_ledger_exporter import export_ledgers

from . import MOUNT, ROAD
from .schemas import PlanSnapshot
from .workspace_manager import records

_PLAN = re.compile(r"plan_v([1-9]\d*)")
_publish_lock = Lock()
pending_plan = ContextVar("pending_plan", default=None)


class PendingPlan:
    """One turn's private ledger root, accessible only to the receipt verifier."""
    path = None

    def plans_dir(self, project_id):
        return self.path.parent

    def publish(self):
        self.path.rename(self.path.parents[1] / self.path.name)

    def close(self):
        if self.path is not None:
            rmtree(self.path.parent)


def save_plan(manager, meta, params, metrics, pool, options, snapshot, cfg, catalog, voi):
    root = manager.plans_dir(meta.project_id)
    root.mkdir(parents=True, exist_ok=True)
    # Pandas preserves string dtype when mapping an empty special-asset queue to numeric rates.
    pool.units["special_kind"] = pool.units.special_kind.astype(object)
    # Phase C finds backups in evidence, including unpriced alternatives outside options.
    pool.evidence = pool.evidence[pool.evidence.Bel_eff.ge(cfg["bel_eff_threshold"])]
    # Its workbook divides percentages by 100. Numeric missing cells render blank, while JSON keeps null.
    frontier = pd.DataFrame([metrics]).astype({"gain_vs_best_greedy_pct": float, "gain_at_greedy_spend_pct": float})
    with TemporaryDirectory(dir=root) as temp:
        out = Path(temp)
        details = export_ledgers(out, pool, options, snapshot, frontier,
                                 pool.units.route_id.unique(), cfg, catalog, voi=voi)
        ledgers = sorted(p.name for p in (out/"ledgers").iterdir())
        details["voi_cost_yuan"] = float(details["voi_cost_yuan"])
        metrics = dict(metrics, **details)
        with _publish_lock:
            # An overlapping turn must skip versions still awaiting verification.
            version = 1 + max((int(m[1]) for p in root.iterdir()
                               if (m := _PLAN.fullmatch(p.name.removeprefix(".pending-")))), default=0)
            plan = PlanSnapshot(project_id=meta.project_id, plan_id=f"plan_v{version}",
                                  project_parameters=meta.parameters,
                                  input_data_version=meta.data_version, params=params, metrics=metrics, ledgers=ledgers)
            (out/"snapshot.json").write_text(plan.model_dump_json(indent=2))
            destination = root / plan.plan_id
            if (pending := pending_plan.get()) is not None:
                staging = root / f".pending-{plan.plan_id}"
                staging.mkdir()
                destination = pending.path = staging / plan.plan_id
            out.rename(destination)
    return plan


def _folder(manager, project_id, plan_id):
    if plan_id == "archived" and project_id == ROAD:
        return MOUNT["decision"] / "ledgers", None
    if not _PLAN.fullmatch(plan_id):
        raise ValueError("Expected a saved plan_vN or a mounted archive")
    root = manager.plans_dir(project_id) / plan_id
    path = root / "snapshot.json"
    if root.is_symlink() or path.is_symlink() or (root/"ledgers").is_symlink() or not path.is_file():
        raise ValueError("Unknown or unsafe plan path")
    plan = PlanSnapshot.model_validate_json(path.read_text())
    if plan.project_id != project_id or plan.plan_id != plan_id:
        raise ValueError("Plan belongs to a different project or version")
    return root/"ledgers", plan


def read_ledger(manager, project_id, plan_id, ledger_id, sheet_name=None):
    folder, plan = _folder(manager, project_id, plan_id)
    code = str(ledger_id).zfill(2)
    if not re.fullmatch("0[1-6]", code):
        raise ValueError("Ledger number must be 01 to 06")
    paths = list(folder.glob(f"{code}_*"))
    if len(paths) != 1 or paths[0].is_symlink() or (plan and paths[0].name not in plan.ledgers):
        raise ValueError("Missing or ambiguous ledger")
    path = paths[0]
    if code == "06":
        with pd.ExcelFile(path) as book:
            sheet = sheet_name or book.sheet_names[0]
            frame = pd.read_excel(book, sheet_name=sheet, header=4).drop(columns="Unnamed: 0", errors="ignore")
    else:
        frame = pd.read_csv(path, dtype={"segment_id": str, "route_id": str, "lane": str, "direction": str},
                            keep_default_na=False, na_values=[""])
    return frame, path, plan


def ledger_rows(manager, project_id, plan_id, ledger_id, sheet_name, route_id, segment_id, limit):
    frame, path, _ = read_ledger(manager, project_id, plan_id, ledger_id, sheet_name)
    if route_id is not None:
        name = "route_id" if "route_id" in frame else "路线"
        if name not in frame:
            raise ValueError("Choose the route allocation sheet to filter by route")
        frame = frame[frame[name] == route_id]
    if segment_id is not None:
        if "segment_id" in frame:
            frame = frame[frame.segment_id == segment_id]
        elif "section_id" in frame:
            sections = read_ledger(manager, project_id, plan_id, "01")[0]
            match = sections.segment_ids.map(lambda ids: segment_id in json.loads(ids))
            frame = frame[frame.section_id.isin(sections[match].section_id)]
        else:
            raise ValueError("This summary has no unit dimension")
    return dict(plan_id=plan_id, ledger=path.name, row_count=len(frame), rows=records(frame.head(limit)))


def _plan_view(manager, project_id, plan_id):
    sections, _, plan = read_ledger(manager, project_id, plan_id, "01")
    safety = read_ledger(manager, project_id, plan_id, "02")[0]
    units, areas = {}, {}
    for r in sections.itertuples():
        key = (r.route_id, r.direction, r.lane, r.start_m, r.end_m)
        areas[key] = dict(section_id=r.section_id, route_id=r.route_id, direction=r.direction, lane=r.lane,
                          start_m=r.start_m, end_m=r.end_m, treatment_id=r.primary_treatment_id)
        for sid in json.loads(r.segment_ids):
            units[sid] = r.primary_treatment_id
    totals = dict(cost_yuan=float(sections.total_cost_yuan.sum()), risk_m2=float(sections.delta_risk_m2.sum()),
                  safety_covered=int(safety.covered.sum()), sections=len(sections))
    return units, areas, totals, plan


def diff_plans(manager, project_id, plan_a, plan_b):
    a, left, old, _ = _plan_view(manager, project_id, plan_a)
    b, right, new, plan = _plan_view(manager, project_id, plan_b)
    params = plan.params if plan else {}
    removed = sorted(a.keys()-b.keys())
    reasons = {}
    for sid in removed:
        if a[sid] in (params.get("excluded_treatments") or []) or (
                params.get("allowed_treatments") is not None and a[sid] not in params["allowed_treatments"]):
            reason = "previous_method_excluded"
        elif plan and sid in plan.metrics.get("unavailable_units", {}):
            reason = plan.metrics["unavailable_units"][sid]
        elif params.get("segment_ids") and sid not in params["segment_ids"]:
            reason = "outside_segment_scope"
        else:
            reason = "not_selected_under_current_budget_and_constraints"
        reasons[sid] = reason
    return dict(plan_a=plan_a, plan_b=plan_b, added_units=sorted(b.keys()-a.keys()), removed_units=removed,
                method_changed_units=[dict(segment_id=s, previous=a[s], current=b[s])
                                      for s in sorted(a.keys() & b.keys()) if a[s] != b[s]],
                added_sections=[right[k] for k in sorted(right.keys()-left.keys())],
                removed_sections=[left[k] for k in sorted(left.keys()-right.keys())],
                method_changed_sections=[dict(previous=left[k], current=right[k])
                                         for k in sorted(left.keys() & right.keys())
                                         if left[k]["treatment_id"] != right[k]["treatment_id"]],
                cancellation_reasons=reasons, before=old, after=new,
                cost_delta_yuan=round(new["cost_yuan"]-old["cost_yuan"], 2),
                risk_delta_m2=new["risk_m2"]-old["risk_m2"],
                safety_delta=new["safety_covered"]-old["safety_covered"])
