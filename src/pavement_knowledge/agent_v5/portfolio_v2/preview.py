"""Read the same prospective window used by the library, without allocating money."""
import numpy as np

from ..data_onboarding import field_presence
from ..library_scenarios import scenario
from ..project_parameters import pricing_geometry
from ..regional_library import _needs
from ..tools_knowledge import screening_engine
from ..workspace_manager import json_value, records
from .choices import Countermeasures, component_after, explain
from .decay import NAMES
from .distress import investigation, node_for, statistics
from .knowledge import graph_catalog, regional_catalog
from .units import overlaps


def benefit(paths, t, spec, weights):
    """JTG/T 5142-01 A.2. A vertical jump has no area in the interval before construction."""
    series, components = {}, {}
    for key, weight in weights.items():
        baseline = paths.components[key][0]
        if not np.isfinite(baseline).all():
            continue
        after = component_after(paths,0,t,spec,key)
        series[key] = after
        area = float(np.trapezoid(baseline))
        added = float(np.trapezoid(after[t:]-baseline[t+1:]))
        components[key] = dict(area=area, added=added, standardized=added/area if area else None,
                               weight=weight)
    complete = all(components.get(k,{}).get("standardized") is not None for k in weights)
    pbi = sum(v["weight"]*v["standardized"] for v in components.values()) if complete else None
    return dict(component_paths=series, benefits=components, pbi_benefit=pbi)


def compare(manager, meta, segment_id, *, year=None, decay_model=None, traffic_scenario="medium", horizon=5,
            excluded_treatments=()):
    origin = max(meta.years)
    year = origin+1 if year is None else year
    if not origin < year <= origin+horizon:
        raise ValueError("请选择起报年之后五年内的实施年份。")
    policy = meta.parameters.planning
    if decay_model:
        policy = policy.model_copy(update={"decay_model":decay_model})
        meta = meta.model_copy(update={"parameters":meta.parameters.model_copy(update={"planning":policy})})
    frame = manager.units(meta.project_id, filters=[("segment_id","=",segment_id)]).reset_index(drop=True)
    if len(frame) != 1:
        raise ValueError("请在当前项目起报年中选择一个评定单元。")
    frame = pricing_geometry(frame, meta.parameters.width_m)
    raw = records(frame)[0]
    engine = screening_engine(meta)
    graph = graph_catalog(meta)
    cfg, catalog = regional_catalog(meta,engine)
    paths = scenario(manager,meta,frame,horizon,cfg,policy,traffic_scenario)
    trace = {}
    rows, demands, _ = _needs(frame, paths, meta, cfg, catalog, graph, trace=trace,
                              excluded_treatments=excluded_treatments)
    row, demand, t = rows[0], demands.get(0,{}), year-origin-1
    base = paths.components["pci"][0]
    event, facts, checks = trace.get(t, ({},{},[]))
    pending = [k for k in demand.get("pending",[]) if k != "同年可计价备选不足两项"]
    conflict = False
    if row["start_m"] is not None and row["end_m"] is not None:
        nearby = manager.units(meta.project_id, filters=[("route_id","=",row["route_id"]),
                      ("start_m","<",row["end_m"]),("end_m",">",row["start_m"])]).reset_index(drop=True)
        if nearby.segment_id.isin([segment_id]).loc[list(overlaps(nearby,field_presence(nearby)))].any():
            conflict = True
            pending.append("桩号重叠，需核对方向、车道与原表范围")
    matches = {}
    for name in row["distresses"]:
        node = node_for(row["pavement_type"], name) or {}
        for link in node.get("methods",[]):
            matches.setdefault(link["treatment_id"],[]).append(dict(distress=name,**link))
    rates = Countermeasures(engine, catalog, cfg, policy, graph)
    options = {d["id"]:explain(d,graph[d["id"]],raw) for d in checks}
    reason = event.get("category") or (demand.get("need_path") or [None]*5)[t]
    if not reason:
        reason = "未触发" if np.isfinite(base[t+1]) else "无同口径预测"
    if not np.isfinite(base[t+1]):
        reason = "无同口径预测"
    for tid, spec in catalog["treatments"].items():
        if row["pavement_type"] not in spec.get("pavement_types",["asphalt"]):
            continue
        entry = options.setdefault(tid, dict(id=tid, name=graph[tid]["name"], state="仅作假设", gaps=[], codes=[]))
        if np.isfinite(base[t+1]):
            entry.update(benefit(paths,t,spec,cfg["benefit_weights"]))
            entry.update(pci_path=entry["component_paths"]["pci"], score_path=paths.scores[0,1:]+paths.effect(0,t,spec))
        if entry["state"] == "可比选" and row["area_m2"] is not None and np.isfinite(base[t+1]):
            entry["estimate_yuan"] = round(rates.rate(entry)*row["area_m2"],2)
            entry["setup_yuan"] = spec["setup_yuan"]
            entry["unit_costs"] = dict(price=spec["price_"+policy.cost_basis], ancillary=rates.extra,
                pretreatment=sum(catalog["pretreatments_per_m2"][k] for k in entry["codes"]))
    for tid, entry in options.items():
        entry["family"] = graph[tid]["family"]
        entry["distress_links"] = matches.get(tid,[])
    groups = {x["family"] for x in options.values() if x["state"] == "可比选" and x.get("pci_path")}
    can_enter = (row["measurement_eligible"] and not conflict and len(groups)>=2 and
                 np.isfinite(paths.scores[0,t+1]))
    if len(groups) < 2 and demand:
        pending.append("所选年可比的技术类别不足两项")
    items = sorted(options.values(), key=lambda d:(d["state"] != "可比选", not d.get("pci_path"),
                                                   not d["distress_links"],d["name"]))
    components = {k:a[0] for k,a in paths.components.items() if np.isfinite(a[0]).all()}
    fits = {r["metric"]:r for r in paths.support.get("component_fits",[])
            if r["pavement_type"] == row["pavement_type"] and r["highway_grade"] == row["highway_grade"]}
    for key in components.keys()-{"pci"}-fits.keys():
        fits[key] = dict(model="research",pairs=0,annual_loss=cfg["annual_loss"][key])
    return json_value(dict(knowledge_kind="model_prediction", model_name=NAMES[policy.decay_model],
                           decay_model=policy.decay_model, metric=policy.metric, origin=origin, year=year,
                           years=paths.years, segment_id=segment_id, decision_unit=row["decision_unit"],
                           source_locator=row["source_locator"], area_m2=row["area_m2"], area_source=row["area_source"],
                           current_pci=base[0], pci_path=base[1:], score_path=paths.scores[0,1:],
                           components=components, component_fits=fits, benefit_weights=cfg["benefit_weights"],
                           current_score=paths.scores[0,0], analysis_years=len(paths.years),
                           category=reason, trigger=event.get("trigger"), basis_year=event.get("basis_year"),
                           facts=facts, pending=pending, methods=items, distress=statistics(frame),
                           investigation_ids=investigation(row,reason),pqi_source=row["pqi_source"],
                           budget_candidate=can_enter,estimate_level=row["estimate_level"],
                           pavement_type=row["pavement_type"], family_count=len(groups),
                           price_basis=policy.cost_basis,
                           note="按实施年无新增养护分值计算恢复量，随后按使用年限下限逐年折减。仅作假设的曲线不参加资金安排。"))
