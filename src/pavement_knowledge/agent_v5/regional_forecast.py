"""Prospective PCI scenarios fitted strictly inside one imported network."""
from functools import lru_cache
from threading import Lock

import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v3_1 import CFG, META
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import forecast_envelope
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter

from .data_onboarding import KEY, SCORES
from .import_fields import REFERENCE_FIELDS
from .workspace_manager import WorkspaceManager, records, select_rows

_fit_lock = Lock()


def observations(manager, meta, origin):
    fields = [c for c in meta.columns if c not in REFERENCE_FIELDS]
    df = manager.units(meta.project_id, history=True, columns=fields or None, filters=[("as_of_year", "<=", origin)])
    for field in ("highway_grade", "pavement_type"):
        if field not in df:
            df[field] = "unknown"
    if "start_m" in df:
        df["start_stake_m"] = df.start_m
    if "pssi" in df:
        df["pssi_t"] = df.pssi
    thresholds = meta.overrides.get("threshold_overrides", {})
    if "tau_crit" in thresholds:
        df["tau_crit"] = thresholds["tau_crit"]
    elif thresholds:
        tau = df.highway_grade.map(thresholds).fillna(thresholds.get("default", np.nan))
        df["tau_crit"] = tau.fillna(df["tau_crit"]) if "tau_crit" in df else tau
    return df


def annual_pairs(df):
    """Left join preserves all origins for modelling loss to follow-up."""
    targets = df[[*KEY, "pavement_type", *[c for c in SCORES if c in df]]].rename(
        columns={"pavement_type": "next_surface", **{c: "target_" + c + "1" for c in SCORES}})
    targets["as_of_year"] -= 1
    roster = df[df.as_of_year < df.as_of_year.max()].merge(targets, on=KEY, how="left", validate="1:1")
    observed = roster.target_pci_standard_t1.notna()
    before, after = roster.pavement_type, roster.pop("next_surface")
    changed = before.notna() & after.notna() & before.ne("unknown") & after.ne("unknown") & before.ne(after)
    roster["retained"] = observed & ~changed
    roster["after_eval_year"] = roster.as_of_year + 1
    return roster


METRICS = ["pci_stabilized_ipcw", "pci_min", "pci_max", "risk_stabilized_ipcw", "risk_min", "risk_max"]


@lru_cache(maxsize=1)
def _project_paths(root, project_id, data_version, origin):
    # Projects are immutable after confirmation. A replacement has a new version.
    manager = WorkspaceManager(root)
    meta = manager.get_project(project_id)
    if meta.data_version != data_version:
        raise ValueError("项目版本已变化，请重新选择项目。")
    raw = observations(manager, meta, origin)
    keep = [*KEY, *SCORES, "start_stake_m", "start_m", "end_m", "direction_code", "lane_code", "region_name", "highway_grade", "pavement_type",
            "service_age_years", "heavy_vehicle_veh_per_day", "tau_crit", "source_locator"]
    panel = PanelForecastAdapter().adapt(raw[raw.columns.intersection(keep)]).reset_index(drop=True)
    current = panel[panel.as_of_year.eq(origin)]
    roster = annual_pairs(panel)
    paired = roster[roster.retained]
    trained_routes = set(paired.loc[paired.partition.ne("prob"), "route_id"])
    observed_pairs = int(roster.target_pci_standard_t1.notna().sum())
    stats = dict(eligible_pairs=len(paired), candidate_origins=len(roster),
                 observed_pairs=observed_pairs, surface_changes=observed_pairs - len(paired),
                 observed_years=sorted(map(int, panel.as_of_year.unique())),
                 training_pairs=int(paired.partition.ne("prob").sum()))
    past = panel.reindex(columns=[*KEY, "pci_standard_t", "source_locator", "direction_code", "region_name",
                                  "lane_code", "start_m", "end_m"])
    past = past.merge(paired[KEY].assign(paired=True), how="left", on=KEY, validate="1:1")
    if current.empty or not stats["training_pairs"]:
        return past, None, trained_routes, stats
    # A numeric growth scenario requires measured heavy traffic. Categorical traffic
    # or an entirely absent series does not represent zero observed vehicles.
    traffic = "heavy_vehicle_veh_per_day"
    use_growth = (traffic in panel and paired.loc[paired.partition.ne("prob"), traffic].notna().any()
                  and current[traffic].notna().any())
    cfg = CFG if use_growth else CFG | {"markov": CFG["markov"] | {"growth": {"baseline": 0.}}}
    roster.loc[~roster.retained, "target_pci_standard_t1"] = np.nan
    envelope, _ = forecast_envelope(roster, current, cutoff=origin, cfg=cfg)
    cols = [*KEY, "scenario", "traffic_growth", "horizon", "target_year", "tau_crit", *METRICS]
    result = envelope[cols].merge(current[[*KEY, "pci_standard_t"]], on=KEY, validate="m:1")
    result["drop_points"] = result.pci_standard_t - result.pci_stabilized_ipcw
    stats["traffic_scenarios"] = bool(use_growth)
    return past, result, trained_routes, stats


def regional_projection(manager, meta, origin, *, route_ids=None, segment_ids=None, scenario="medium",
                        horizon=None, limit=20, region=None, direction_code=None):
    if meta.data_source != "project_parquet":
        raise ValueError("请先选择已导入的地区项目。")
    horizon = CFG["markov"]["horizons"] if horizon is None else horizon
    if type(horizon) is not int or not 1 <= horizon <= CFG["markov"]["horizons"]:
        raise ValueError("本项目规划期支持一至五年。")
    if scenario not in CFG["markov"]["growth"]:
        raise ValueError("请选择已配置的交通增长情景。")
    if origin not in meta.years:
        raise ValueError("项目在该起报年没有实测记录。")
    # Concurrent views of a cold project must share the same fitted panel.
    with _fit_lock:
        past, paths, trained_routes, support = _project_paths(manager.projects_root, meta.project_id, meta.data_version, origin)
    selected = select_rows(past, route_ids, segment_ids)
    if region:
        selected = selected[selected.region_name.eq(region)]
    if direction_code:
        selected = selected[selected.direction_code.eq(direction_code)]
    current = selected[selected.as_of_year.eq(origin)]
    if current.empty:
        raise ValueError("所选范围在起报年没有实测记录。")
    history = selected.groupby("as_of_year").pci_standard_t.agg(["mean", "count"]).reset_index()
    history.columns = ["year", "pci_mean", "unit_count"]
    if len(current) == 1 and selected.segment_id.nunique() == 1:
        history["source_locator"] = selected.sort_values("as_of_year").source_locator.to_list()
    no_support = set(current.route_id) - trained_routes
    complete = selected.groupby("segment_id").size().eq(len(support["observed_years"]))
    # A management boundary can move between two inspections. Count the pair
    # in the selected region only if both measurements belong to it.
    pairs = selected.loc[selected.paired.notna(), KEY].copy()
    pairs["as_of_year"] += 1
    scope_pairs = len(pairs.merge(selected[KEY], on=KEY, validate="1:1")) if region else len(pairs)
    stats = support | dict(routes_without_training=len(no_support), scope_pairs=scope_pairs,
                           current_all_years=int(current.segment_id.isin(complete.index[complete]).sum()),
                           current_with_history=int(current.segment_id.isin(selected.loc[selected.as_of_year < origin, "segment_id"]).sum()))
    data = dict(**META, as_of_year=origin, unit_count=len(current), annual_observations=records(history),
                scope=dict(route_ids=route_ids, segment_ids=segment_ids, region=region, direction_code=direction_code),
                history_support=stats, horizon_years=horizon, envelope=[], rapid_decay=[])
    if paths is None:
        data["projection_note"] = ("相邻年同单元记录均在校准分组，缺少独立训练样本。请补充其他路段的年度表。"
                                   if support["eligible_pairs"] else
                                   "缺少可用于拟合的相邻年同单元记录。请合并年度表并核对方向、车道、桩号和路面类型。")
        return data
    if not stats["traffic_scenarios"]:
        scenario = "baseline"
    scoped = paths[paths.segment_id.isin(current.segment_id)]
    scoped = scoped[scoped.scenario.eq(scenario) & scoped.horizon.le(horizon)]
    groups = scoped.groupby(["target_year", "horizon", "scenario", "traffic_growth"])
    summary = groups[METRICS + ["drop_points"]].mean().assign(units=groups.size()).reset_index()
    last = scoped[scoped.horizon.eq(horizon) & scoped.drop_points.gt(0)].nlargest(limit, "drop_points")
    last = last.merge(current[[*KEY, "start_m", "end_m", "direction_code", "lane_code"]], on=KEY, validate="1:1")
    note = "仅用本项目相邻年同单元数据估计无新增养护情景，历史养护可能未完整记录。敏感性范围反映不同删失处理。"
    if not stats["traffic_scenarios"]:
        note += "缺少可用的重车流量序列，按基准情景计算。"
    if no_support:
        note += f"有 {len(no_support)} 条路线缺少可训练的相邻年配对，使用项目整体转移规律，需现场复核。"
    data.update(model_source="regional_markov", model="markov_5yr_v2_1", trained_through=origin,
                envelope=records(summary), rapid_decay=records(last), projection_note=note)
    return data
