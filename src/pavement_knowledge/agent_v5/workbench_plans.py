"""Read project-owned snapshots and their original engineering ledgers."""
from inspect import signature
import json

import pandas as pd

from . import MOUNT, ROAD
from .delivery import LABELS
from .plan_ledgers import _PLAN, _folder, read_ledger
from .tools_decision import compare_portfolio_plans, solve_sectional_portfolio
from .workspace_manager import json_value, records

ARCHIVE = "archived"
READ = "archived_query"
METRICS = ("budget_yuan", "total_cost_yuan", "n_sections", "n_units", "safety_covered",
           "delta_risk_m2", "delta_area_pqi_m2_yr", "net_benefit_m2", "gap_mode")


def _point(plan):
    # Wave 1 records the original arguments, including defaults, in every snapshot.
    defaults = signature(solve_sectional_portfolio).parameters
    scenario = any(v != defaults[k].default for k, v in plan.params.items()
                   if k not in ("project_id", "budget_yuan", "route_ids", "segment_ids")
                   and not (k == "excluded_treatments" and not v))
    return dict(plan_id=plan.plan_id, execution_mode=READ, source_execution_mode="live_optimization",
                is_counterfactual=scenario,
                **{k: plan.metrics[k] for k in METRICS}, spend_yuan=plan.metrics["spend_yuan"])


class PlanViews:
    def __init__(self, manager, meta):
        self.manager, self.meta, self.project = manager, meta, meta.project_id

    def ids(self):
        if self.meta.completeness_tier == "empty":
            return []
        root = self.manager.plans_dir(self.project)
        return sorted((p.name for p in root.glob("plan_v*") if _PLAN.fullmatch(p.name)),
                      key=lambda name: int(name[6:]))

    def snapshot(self, plan_id):
        if plan_id == ARCHIVE and self.project != ROAD:
            raise ValueError("当前项目没有挂载归档方案，请先在本项目求解。")
        folder, plan = _folder(self.manager, self.project, plan_id)
        if plan and plan.input_data_version != self.meta.data_version:
            raise ValueError("方案数据版本与当前项目不符。")
        return folder, plan

    def resolve(self, plan_id=None):
        if not plan_id:
            ids = self.ids()
            plan_id = ids[-1] if ids else ARCHIVE if self.project == ROAD else None
        if plan_id:
            self.snapshot(plan_id)
        return plan_id

    def listing(self):
        plans = []
        for pid in self.ids():
            _, plan = self.snapshot(pid)
            plans.append(dict(**_point(plan), params=plan.params, ledgers=plan.ledgers,
                              project_parameters=plan.project_parameters))
        return dict(project_id=self.project, plans=plans, execution_mode=READ,
                    latest_plan_id=plans[-1]["plan_id"] if plans else None,
                    archived_available=self.project == ROAD)

    def assignments(self, pid):
        if not pid:
            return {}
        rows = read_ledger(self.manager, self.project, pid, "01")[0]
        return {sid: dict(section_id=r.section_id, treatment_id=r.primary_treatment_id,
                          treatment_name=r.treatment_name, station_range=r.station_range)
                for r in rows.itertuples() for sid in json.loads(r.segment_ids)}

    def compare(self, plan_a, plan_b):
        for pid in (plan_a, plan_b):
            self.snapshot(pid)
        receipt = compare_portfolio_plans(self.project, plan_a, plan_b, projects_root=self.manager.projects_root)
        data = receipt.result
        return dict(**data, project_id=self.project, execution_mode=receipt.execution_mode,
                    is_counterfactual=receipt.is_counterfactual,
                    section_delta=data["after"]["sections"] - data["before"]["sections"])

    def pareto(self, plan_id, route_id):
        if route_id and route_id not in self.meta.route_ids:
            raise ValueError("该路线不在当前项目中。")
        if plan_id:
            self.snapshot(plan_id)
        points = []
        if self.project == ROAD and plan_id in (None, ARCHIVE):
            d = pd.read_csv(MOUNT["decision"] / "pareto_budget_frontier.csv")
            if route_id:
                # Route contributions to each network plan, never a new route-only solve.
                f = pd.read_parquet(MOUNT["decision"] / "frontier_selected_options.parquet",
                                    filters=[("route_id", "=", route_id)])
                f["total_cost_yuan"] = f.var_cost_yuan + f.charged_setup_yuan
                f["net_benefit_m2"] -= f.setup_penalty_m2.where(f.is_start, 0)
                f.loc[f.is_transition, ["delta_risk_m2", "delta_area_pqi_m2_yr"]] = 0.
                f["safety_covered"] = f.safety_recheck & f.restores_skid
                d = f.groupby(["gap_mode", "budget_yuan"], as_index=False).agg(
                    total_cost_yuan=("total_cost_yuan", "sum"), net_benefit_m2=("net_benefit_m2", "sum"),
                    n_sections=("section_id", "nunique"), n_units=("segment_id", "size"),
                    safety_covered=("safety_covered", "sum"), delta_risk_m2=("delta_risk_m2", "sum"),
                    delta_area_pqi_m2_yr=("delta_area_pqi_m2_yr", "sum"))
            points.extend(dict(**r, plan_id=ARCHIVE, execution_mode=READ, is_counterfactual=False,
                               spend_yuan=r["total_cost_yuan"]) for r in records(d[list(METRICS)]))
        for pid in self.ids():
            if plan_id and plan_id != pid:
                continue
            _, plan = self.snapshot(pid)
            point = _point(plan)
            if route_id and plan.params.get("route_ids") != [route_id]:
                sections = read_ledger(self.manager, self.project, pid, "01")[0]
                scoped = sections[sections.route_id.eq(route_id)]
                if scoped.empty:
                    continue
                safety = read_ledger(self.manager, self.project, pid, "02")[0]
                cost = float(scoped.total_cost_yuan.sum())
                # Ledger 01 has risk and PQI area gains, but no route-level MRI component.
                point.update(n_sections=len(scoped), n_units=int((scoped.n_candidates + scoped.n_transitions).sum()),
                             safety_covered=int(safety.loc[safety.route_id.eq(route_id), "covered"].sum()),
                             spend_yuan=cost, total_cost_yuan=cost, delta_risk_m2=float(scoped.delta_risk_m2.sum()),
                             delta_area_pqi_m2_yr=json_value(scoped.delta_area_pqi_m2_yr.sum(min_count=1)),
                             net_benefit_m2=None)
            points.append(point)
        return dict(project_id=self.project, route_id=route_id, execution_mode=READ, points=points,
                    notice="预算为方案总上限，路线贡献按入选清单汇总。" if route_id else
                           "" if points else "尚无方案，请先设置预算并求解。")

    def ledgers(self, plan_id):
        pid = self.resolve(plan_id)
        items = []
        if pid:
            folder, plan = self.snapshot(pid)
            names = plan.ledgers if plan else sorted(p.name for p in folder.glob("0[1-6]_*"))
            for i, (label, name) in enumerate(zip(LABELS, names, strict=True), 1):
                items.append(dict(ledger_id=f"{i:02d}", label=label, filename=name))
        return dict(project_id=self.project, plan_id=pid, execution_mode=READ, ledgers=items,
                    notice="" if items else "本项目尚无台账，请先求解连片方案。")

    def ledger(self, plan_id, ledger_id, sheet, limit, download):
        pid = self.resolve(plan_id)
        if not pid:
            raise ValueError("本项目尚无可读取的方案。")
        frame, path, _ = read_ledger(self.manager, self.project, pid, ledger_id, sheet)
        if download:
            return path
        sheets = []
        if path.suffix == ".xlsx":
            with pd.ExcelFile(path) as book:
                sheets = book.sheet_names
        return dict(project_id=self.project, plan_id=pid, ledger=path.name, execution_mode=READ,
                    sheets=sheets, sheet=sheet or (sheets[0] if sheets else None),
                    columns=list(frame.columns), row_count=len(frame), rows=records(frame.head(limit)))
