"""Canonical H4 read model. Tables, case views, submissions and reports share these rows."""

from collections import Counter, defaultdict
import json

from pavement_knowledge.prediction_v2.interval_rules import CHECKS

from .annual_evidence import read_rows, target_review
from .annual_review import FEEDBACK
from .inventory import ACTIVE
from .needs import calendar
from .plan_library import check_partition
from .tools import Rejected, digest


def daily_work(routes, year, repairs):
    rows = []
    for w in calendar(routes, year):
        rows.append(dict(work_id="D-"+digest(w)[:20], **w, quantity=None, cost_yuan=None, segment_id=None))
    owners = {r["route_id"]: r["management_unit"] for r in routes}
    for r in repairs:
        rows.append(dict(work_id="R-"+r["work_id"], task="局部维修复查 · "+r["name"], route_id=r["route_id"],
                         owner=owners[r["route_id"]], segment_id=r["segment_id"], window_start=None, window_end=None,
                         scope="核原病害位置、最新现况及已处治清单", basis=r["locator"], status="复核线索，待核时限和合同",
                         quantity=None, cost_yuan=None))
    if len(set(w["work_id"] for w in rows)) != len(rows):
        raise Rejected("duplicate_daily_work")
    return rows


def project_rows(register, atoms, units, h3_tasks):
    check_partition(register, atoms)
    by_id = {u["segment_id"]: u for u in units}
    requests = defaultdict(list)
    for task in h3_tasks:
        for pid in task["members"]:
            requests[pid].append(task["task_id"])
    lines = []
    for pid, row in sorted(register.items()):
        members = sorted([atoms[m] for m in row["members"]], key=lambda a: a["start_stake_m"])
        first, last = members[0], members[-1]
        methods = {o["treatment_id"]: o["treatment"] for o in first["options"]}
        holds = ["地方阈值与最新实测待核", "上年执行、补查签认、量价与四类资源待核"]
        safety_checks = []
        for p in members:
            u = by_id.get(p["segment_id"])
            if (not u or u["project_id"] is not None or u["reference"] != "yes" or p["score_source"] != u["source"]
                    or p["route_id"] != u["route_id"] or p["released"] is not False
                    or p["status"] != "research_only" or p["year"] is not None
                    or set(methods) != {o["treatment_id"] for o in p["options"]}):
                raise Rejected("h3_atom_mismatch")
            u["project_id"] = pid
        if any("safety_recheck" in a["actions"] for a in members):
            holds.insert(0, "先核安全现况和处治回执")
            safety_checks.append("safety_recheck")
        if any("rehab_review" in a["actions"] for a in members):
            holds.append("转修复或专项核查")
            safety_checks.append("rehab_review")
        if any(a["area_gaps"] for a in members):
            holds.append("核结构分界和桥隧专用条件")
            safety_checks.append("structure_boundary")
        if row["pending_findings"]:
            holds.append("补查改变原依据，待 " + row["review_route"] + " 更新上游结论")
        if len(members) > 1:
            holds.append("合并仅为提议，须重核数量、共用工序与交通影响")
        lines.append(dict(**row, owner=first["owner"], route_id=first["route_id"], start_m=first["start_stake_m"],
                          end_m=last["end_stake_m"], direction=first["direction_code"], lane=first["lane_code"],
                          lane_m=sum(a["lane_m"] for a in members), need_ids=[a["need_id"] for a in members],
                          segments=[a["segment_id"] for a in members], methods=methods, holds=holds,
                          upstream_checks=safety_checks,
                          h3=sorted({k for m in row["members"] for k in requests[m]}), threshold_confirmed=None,
                          year=None, quantity_km=None, cost_yuan=None, window=None, selected=False, survey=None))
    if any((u["reference"] == "yes") != bool(u["project_id"]) for u in units):
        raise Rejected("missing_draft")
    return lines


def summaries(bound, units, projects, daily, predictions):
    routes, rolling, resources = [], [], []
    directions = list(read_rows(bound["h2"] / "directions.jsonl"))
    if any(r["route_id"] not in bound["ctx"].allowed_routes for r in directions):
        raise Rejected("outside_scope")
    accounts = {r["route_id"]: r for r in json.loads((bound["h3"] / "accounts.json").read_text())}
    years, policy = bound["years"], bound["policy"]
    for r in bound["routes"]:
        rid = r["route_id"]
        scope = [u for u in units if u["route_id"] == rid]
        ps = [p for p in projects if p["route_id"] == rid and p["status"] == "candidate"]
        planned = [w for w in daily if w["route_id"] == rid and w["window_start"]]
        audit = target_review([x for x in directions if x["route_id"] == rid], r, policy["targets"])
        counts = Counter(u["status"] for u in scope)
        if counts != r["units_by_status"] or sum(u["length_m"] for u in scope) != r["grid_lane_m"]:
            raise Rejected("grid_reconciliation_failed")
        routes.append(dict(route_id=rid, name=r["display_name"], code=r["route_code"], owner=r["management_unit"],
                           start_m=r["start_stake_m"], end_m=r["end_stake_m"], road_km=r["route_length_km"],
                           scope_review=r["scope_review"], locator=r["source_locator"], grid=len(scope),
                           counts=dict(counts), operational=sum(counts[k] for k in ACTIVE), rating=audit,
                           actions=dict(Counter(k for u in scope for k in u["actions"])),
                           references=dict(Counter(u["reference"] for u in scope if u["reference"])),
                           distress=dict(Counter(d["name"] for u in scope for d in u.get("distress", []))),
                           account={k: accounts[rid][k] for k in ("road_km", "bridge_m", "tunnel_m")},
                           project_ids=[p["project_id"] for p in ps], candidate_m=sum(p["lane_m"] for p in ps),
                           selected=[], cost_yuan=None, calendar=len(planned),
                           repair_items=len(accounts[rid]["repair_checks"]), previous_year=years[0]-1,
                           previous={k: None for k in ("approved", "completed", "cancelled", "carry", "reason")},
                           external_rating=None, review="pending"))
        for year in years:
            scenarios = [s for s in predictions["scenarios"] if s["route_id"] == rid and s["target_year"] == year]
            def span(name):
                values = [s[name] for s in scenarios if s[name] is not None]
                return [min(values), max(values)] if values else None
            rolling.append(dict(route_id=rid, year=year, calendar=sum(1 for _ in calendar([r], year)),
                                pci=span("pci_mean"), pqi=span("full_5_pqi_mean"), warning=span("warning_lane_km"),
                                units=scenarios[0]["units"] if scenarios else None,
                                full_5=scenarios[0]["full_5"] if scenarios else None, scenarios=len(scenarios),
                                proposed=[p["project_id"] for p in ps if p["proposed_year"] == year],
                                selected=[], cost_yuan=None, target_gap=None,
                                status="预测储备待复核" if scenarios else "缺该年预测，待更新"))
        for kind, request in policy["resources"].items():
            resources.append(dict(route_id=rid, year=years[0], kind=kind, status="缺资料", owner=r["management_unit"],
                                  request=request, required=None, available=None, used=None, remaining=None))
    return routes, rolling, resources


def assemble(bound, state):
    units, daily, atoms, register = (state[k] for k in ("units", "daily", "atoms", "register"))
    tasks = json.loads((bound["h3"] / "tasks.json").read_text())
    projects = project_rows(register, atoms, units, tasks)
    routes, rolling, resources = summaries(bound, units, projects, daily, state["forecast"])
    required = bound["audit"]
    if (len(units) != required["grid"] or len(atoms) != required["projects"]
            or len({u["segment_id"] for u in units+state["variants"]}) != len(units)+len(state["variants"])
            or sum(r["repair_items"] for r in routes) != sum(w["segment_id"] is not None for w in daily)
            or sum(r["operational"] for r in routes) != required["operational"]
            or sum(p["lane_m"] for p in projects) != required["lane_m"]):
        raise Rejected("annual_scope_mismatch")
    audit = dict(grid=len(units), historical_variants=len(state["variants"]), operational=required["operational"],
                 held=dict(Counter(u["status"] for u in units if u["status"] not in ACTIVE)),
                 needs=len(atoms), projects=len(projects), active=sum(len(r["project_ids"]) for r in routes),
                 candidate_m=sum(r["candidate_m"] for r in routes), options=required["options"],
                 calendar=sum(r["calendar"] for r in routes), repair_items=sum(r["repair_items"] for r in routes),
                 actions=dict(Counter(k for u in units for k in u["actions"])), resources=len(resources),
                 forecast_rows=state["forecast"]["records"], forecast_years=state["forecast"]["years"],
                 direction_m=sum(r["rating"]["valid_m"] for r in routes),
                 unavailable_direction_m=sum(r["rating"]["unavailable_m"] for r in routes),
                 released=0, selected=0, confirmed_deferred=0, cost_yuan=None, submissions=0)
    policy = bound["policy"]
    return dict(plan_id=bound["plan_id"], revision=bound["revision"], parent=bound["parent"],
                delta=state["delta"], audit=audit, routes=routes, projects=projects, units=units,
                variants=state["variants"], rolling=rolling, daily=daily, resources=resources,
                forecasts=state["forecast"], targets=policy["targets"], survey=policy["survey"],
                feedback_requirements=FEEDBACK, feedback=state["feedback"], years=bound["years"],
                fact_cutoff=bound["ctx"].fact_cutoff.isoformat(), decision_date=bound["ctx"].decision_date.isoformat(),
                h3_run=bound["h3"].name, h2_run=bound["h2"].name, kind="research_draft", released=False,
                checks={k: CHECKS.get(k, k) for p in atoms.values() for o in p["options"] for k in o["method_gaps"]},
                atoms=atoms, enhanced=[], priority_approved=False)
