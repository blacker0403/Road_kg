"""Prospective PCI scenarios fitted strictly inside one imported network."""
from functools import lru_cache
from threading import Lock

import numpy as np
import pandas as pd

from pavement_knowledge.core.forecast_primitives import PCI
from pavement_knowledge.prediction_v3_1 import CFG, META
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import forecast_envelope
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter

from .data_onboarding import KEY, SCORES
from .history_interpolation import ALIGN, interpolate
from .import_fields import REFERENCE_FIELDS
from .portfolio_v2 import decay
from .quality_targets import standards
from .workspace_manager import WorkspaceManager, records, select_rows

_fit_lock = Lock()


def observations(manager, meta, origin, *, fill_gaps=False):
    fields = [c for c in meta.columns if c not in REFERENCE_FIELDS]
    df = manager.units(meta.project_id, history=True, columns=fields or None, filters=[("as_of_year", "<=", origin)])
    # The annual supervised learner consumes measured labels only. The
    # prospective Markov scenario can also use explicitly identified midpoints.
    if fill_gaps:
        df, _ = interpolate(df)
    df = df.loc[df.pci_standard_t.notna()].copy()
    traffic = ["natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day"]
    if any(k in df for k in traffic):
        year = df.reindex(columns=["traffic_year"]).traffic_year
        use = year.le(df.as_of_year) & year.ge(1900)
        if all(k in df for k in traffic):
            use &= ~df[traffic[1]].gt(df[traffic[0]])
        df.loc[~use.fillna(False), df.columns.intersection(traffic)] = np.nan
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


def _lowest_band(roster, boundary):
    """Fit a continuous loss inside the imported network's absorbing PCI band.

    In the no-new-maintenance scenario improvements contribute zero loss, as
    in the natural chain. Estimate sum(w * loss) / sum(w * baseline PCI)
    using training origins only. Weight retained pairs back to their observed
    year, road class and pavement mix. No outcome from a missing pair is imputed.
    """
    low = roster.loc[roster.partition.ne("prob") & roster.pci_standard_t.lt(boundary)
                     & roster.pci_standard_t.gt(0)]
    pairs = low.loc[low.retained]
    info = dict(boundary=float(boundary), training_pairs=len(pairs), origins=len(low),
                annual_loss=None, min_loss=None, max_loss=None)
    if pairs.empty:
        return info
    retention = low.groupby(["as_of_year", "highway_grade", "pavement_type"], dropna=False,
                            observed=True).retained.transform("mean")
    weights = 1 / retention.loc[pairs.index].clip(lower=CFG["markov"]["propensity_floor"]).to_numpy()
    base = pairs.pci_standard_t.to_numpy(float)
    loss = np.maximum(base - pairs.target_pci_standard_t1.to_numpy(float), 0.)

    def estimate(w):
        return float((w @ loss) / (w @ base))

    rate = estimate(weights)
    rates = [rate, estimate(np.ones(len(base))), estimate(np.minimum(weights, np.quantile(weights, .95)))]
    return info | dict(annual_loss=rate, min_loss=min(rates), max_loss=max(rates),
                       declining_pairs=int((loss > 0).sum()))


def _within_band(paths, fit):
    """The frozen chain only resolves state changes. Replace its flat lowest-band origins."""
    positive = paths.pci_standard_t.gt(0) & paths.pci_standard_t.lt(fit["boundary"])
    if fit["annual_loss"] is None:
        return paths.loc[~positive].copy()
    base, years = paths.loc[positive, "pci_standard_t"], paths.loc[positive, "horizon"]
    for metric, key in (("pci_stabilized_ipcw", "annual_loss"), ("pci_min", "max_loss"), ("pci_max", "min_loss")):
        paths.loc[positive, metric] = base * (1. - fit[key]) ** years
    return paths


@lru_cache(maxsize=4)
def _project_paths(root, project_id, data_version, origin, decay_model="markov"):
    # Projects are immutable after confirmation. A replacement has a new version.
    manager = WorkspaceManager(root)
    meta = manager.get_project(project_id)
    if meta.data_version != data_version:
        raise ValueError("项目版本已变化，请重新选择项目。")
    if decay_model not in decay.NAMES:
        raise ValueError("请选择已支持的衰变模型。")
    raw = observations(manager, meta, origin, fill_gaps=decay_model == "markov")
    if "interpolated_pci" not in raw:
        raw["interpolated_pci"] = False
    if not raw.as_of_year.eq(origin).any():
        raise ValueError("该起报年没有有效的实测 PCI，不使用以后年度记录补算起点。")
    keep = [*KEY, *SCORES, "start_stake_m", "start_m", "end_m", "direction_code", "lane_code", "region_name", "highway_grade", "pavement_type",
            "service_age_years", "heavy_vehicle_veh_per_day", "tau_crit", "source_locator", "interpolated_pci"]
    panel = PanelForecastAdapter().adapt(raw[raw.columns.intersection(keep)]).reset_index(drop=True)
    current = panel[panel.as_of_year.eq(origin)]
    roster = annual_pairs(panel)
    paired = roster[roster.retained]
    trained_routes = set(paired.loc[paired.partition.ne("prob"), "route_id"])
    estimated = panel.loc[panel.interpolated_pci, KEY].copy()
    estimated["as_of_year"] -= 1
    touches_fill = roster.interpolated_pci | pd.MultiIndex.from_frame(roster[KEY]).isin(
        pd.MultiIndex.from_frame(estimated))
    observed_pairs = int((roster.target_pci_standard_t1.notna() & ~touches_fill).sum())
    interpolated_pairs = int((roster.retained & touches_fill).sum())
    stats = dict(decay_model=decay_model, model_name=decay.NAMES[decay_model],
                 eligible_pairs=len(paired), candidate_origins=len(roster),
                 observed_pairs=observed_pairs, interpolated_pairs=interpolated_pairs,
                 interpolated_pci=len(estimated), measured_pairs=len(paired)-interpolated_pairs,
                 surface_changes=int(roster.target_pci_standard_t1.notna().sum()) - len(paired),
                 observed_years=sorted(map(int, panel.loc[~panel.interpolated_pci, "as_of_year"].unique())),
                 series_years=sorted(map(int, panel.as_of_year.unique())),
                 training_pairs=int(paired.partition.ne("prob").sum()))
    past = panel.reindex(columns=[*KEY, "pci_standard_t", "source_locator", "interpolated_pci", "direction_code", "region_name",
                                  "lane_code", "start_m", "end_m"])
    past = past.merge(paired[KEY].assign(paired=True), how="left", on=KEY, validate="1:1")
    if current.empty or not stats["training_pairs"]:
        return past, None, trained_routes, stats
    measured = roster
    if decay_model == "markov":
        # Gaps in subindices may be interpolated even on a row with measured PCI.
        # Fit them from the source panel before any such interpolation.
        measured_rows = observations(manager, meta, origin)
        measured = annual_pairs(PanelForecastAdapter().adapt(
            measured_rows[measured_rows.columns.intersection(keep)]).reset_index(drop=True))
    stats["component_fits"] = decay.component_fits(decay_model, measured, current)
    if decay_model != "markov":
        standards()
        paths, fits = decay.forecast(decay_model, roster, current)
        stats.update(traffic_scenarios=False, calibration=fits,
                     lowest_band=dict(boundary=min(PCI.lower_bounds), training_pairs=0, annual_loss=None))
        if decay_model != "exponential":
            stats.update(pci_model_floor=decay.LEVELS[-1], pci_model_ceiling=decay.LEVELS[0])
        return past, paths, trained_routes, stats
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
    # forecast_envelope splits the existing states at every operational warning threshold.
    boundary = min(min(PCI.lower_bounds), current.tau_crit.min())
    stats["lowest_band"] = _lowest_band(roster, boundary)
    result = _within_band(result, stats["lowest_band"])
    result["drop_points"] = result.pci_standard_t - result.pci_stabilized_ipcw
    stats["traffic_scenarios"] = bool(use_growth)
    return past, result, trained_routes, stats


def regional_projection(manager, meta, origin, *, route_ids=None, segment_ids=None, scenario="medium",
                        horizon=None, limit=20, region=None, direction_code=None, decay_model=None):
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
    kind = decay_model or meta.parameters.planning.decay_model
    with _fit_lock:
        past, paths, trained_routes, support = _project_paths(manager.projects_root, meta.project_id, meta.data_version, origin, kind)
    selected = select_rows(past, route_ids, segment_ids)
    if region:
        selected = selected[selected.region_name.eq(region)]
    if direction_code:
        selected = selected[selected.direction_code.eq(direction_code)]
    current = selected[selected.as_of_year.eq(origin)]
    if current.empty:
        raise ValueError("所选范围在起报年没有实测记录。")
    measured = selected[~selected.interpolated_pci]
    history = measured.groupby("as_of_year").pci_standard_t.agg(["mean", "count"]).reset_index()
    history.columns = ["year", "pci_mean", "unit_count"]
    filled = selected[selected.interpolated_pci].groupby("as_of_year").pci_standard_t.agg(["mean", "count"]).reset_index()
    filled.columns = ["year", "pci_mean", "unit_count"]
    if len(current) == 1 and selected.segment_id.nunique() == 1:
        history["source_locator"] = measured.sort_values("as_of_year").source_locator.to_list()
    no_support = set(current.route_id) - trained_routes
    complete = measured.groupby("segment_id").size().eq(len(support["observed_years"]))
    # A management boundary can move between two inspections. Count the pair
    # in the selected region only if both measurements belong to it.
    pairs = selected.loc[selected.paired.notna(), KEY].copy()
    pairs["as_of_year"] += 1
    scope_pairs = len(pairs.merge(selected[KEY], on=KEY, validate="1:1")) if region else len(pairs)
    stats = support | dict(routes_without_training=len(no_support), scope_pairs=scope_pairs,
                           current_all_years=int(current.segment_id.isin(complete.index[complete]).sum()),
                           current_with_history=int(current.segment_id.isin(measured.loc[measured.as_of_year < origin, "segment_id"]).sum()))
    data = dict(**META, decay_model=kind, model_name=decay.NAMES[kind],
                as_of_year=origin, unit_count=len(current), annual_observations=records(history),
                annual_interpolations=records(filled),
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
    band = support["lowest_band"]
    stats["low_origins"] = int(current.pci_standard_t.between(0, band["boundary"], inclusive="neither").sum())
    stats["projected_units"] = int(scoped.segment_id.nunique())
    if scoped.empty:
        data["projection_note"] = ("本项目缺少同路面类型的实测训练配对，保留实测记录。" if kind != "markov" else
                                   "当前单元处于最低分档，项目内没有该档可训练的相邻年配对。保留实测记录，暂不估计多年降幅。")
        return data
    data["projection_baseline"] = float(scoped.loc[scoped.horizon.eq(1), "pci_standard_t"].mean())
    groups = scoped.groupby(["target_year", "horizon", "scenario", "traffic_growth"])
    summary = groups[METRICS + ["drop_points"]].mean().assign(units=groups.size()).reset_index()
    last = scoped[scoped.horizon.eq(horizon) & scoped.drop_points.gt(0)].nlargest(limit, "drop_points")
    last = last.merge(current[[*KEY, "start_m", "end_m", "direction_code", "lane_code"]], on=KEY, validate="1:1")
    note = "仅用本项目相邻年同单元数据估计无新增养护情景，历史养护可能未完整记录。敏感性范围反映不同失访处理。"
    if stats["interpolated_pairs"]:
        note += "模型包含单年线性插值，插值前后两次转移共享端点，不是独立实测样本。"
    if current.pci_standard_t.eq(0).all():
        note += "该范围的起报 PCI 已为零，达到指标下限。"
    if stats["low_origins"]:
        if stats["projected_units"] < len(current):
            note += "最低分档缺少可训练配对，已从预测及降幅基准中排除无支持单元，实测统计仍保留。"
        elif band["annual_loss"] == 0:
            note += "最低分档训练样本未观察到下降，水平线不能证明实际路况不再衰退。"
        elif band["annual_loss"] is not None:
            note += "最低分档按本项目同档的年损失比例估算，回升按零损失计。实测回升较多时可能低估路况，该档不区分交通增长。"
    if kind != "markov":
        note = (decay.NAMES[kind] + "按本项目同路面、同等级相邻年实测标定，无同等级配对时合并同路面等级。"
                "回升按零损失计，未模拟交通增长。水泥路面为同公式的项目试算。")
        if kind != "exponential":
            note += f"起报不高于 {stats['pci_model_floor']:g} 分的单元保留原值。"
        if kind == "modified_s":
            note += "满分起点在模型上界保持不变。"
        if stats["projected_units"] < len(current):
            note += "缺少同路面训练配对的单元未计入预测均值。"
    elif not stats["traffic_scenarios"]:
        note += "缺少可用的重车流量序列，按基准情景计算。"
    if no_support:
        note += f"有 {len(no_support)} 条路线缺少可训练的相邻年配对，使用项目整体转移规律，需现场复核。"
    data.update(model_source="regional_markov" if kind == "markov" else "regional_curves",
                model="regional_markov_interpolation_v1" if kind == "markov" else f"regional_{kind}_v2", trained_through=origin,
                envelope=records(summary), rapid_decay=records(last), projection_note=note)
    return data


def _score_hindcast(part, prediction):
    observed, predicted, initial = part.actual, part[prediction], part.pci_standard_t
    mse = float(np.square(predicted-observed).mean())
    variance = float(np.square(observed-observed.mean()).mean())
    return dict(count=len(part), observed=float(observed.mean()), rmse=mse**.5,
                r2=1-mse/variance if variance else None, predicted=float(predicted.mean()),
                bias=float((predicted-observed).mean()), mae=float((predicted-observed).abs().mean()),
                unchanged_mae=float((initial-observed).abs().mean()),
                increased_percent=float(100*(observed>initial).mean()))


def hindcast(manager, meta, through, decay_model=None, *, compare_models=False, route_id=None):
    """Compare last year's frozen-in-time scenario with matched, observed outcomes only."""
    if meta.data_source != "project_parquet" or through not in meta.years:
        raise ValueError("请选择地区项目中的实测年份。")
    origin = through - 1
    kind = decay_model or meta.parameters.planning.decay_model
    result = dict(origin=origin, target_year=through, rows=[], knowledge_kind="model_prediction",
                  decay_model=kind, model_name=decay.NAMES[kind],
                  scope="全项目", note="全项目同口径实测配对，按单元等权。以已导入的年度为截断，资料当时是否已可用未知。"
                                    "实测变化可能包含养护、检测和样本差异，不能由此验证无新增养护的因果效果或五年精度。")
    if route_id:
        result.update(scope=route_id, note="以项目历年数据拟合，仅在所选路线同口径实测单元上等权回看。"
                      "按年度截断，资料当时是否已可用未知。次年误差不能验证五年精度或养护因果效果。")
    if origin not in meta.years or min(meta.years) >= origin:
        return result | {"reason": "需要上一年、所选年以及更早的实测记录，才能独立回看一期。"}
    keys = ["route_id", "segment_id", *[k for k in ALIGN if k in meta.columns]]
    cols = [*keys, "pci_standard_t", "as_of_year"]
    raw = manager.units(meta.project_id, history=True, columns=cols,
                        filters=[("as_of_year", "in", [origin, through])]).dropna(subset=["pci_standard_t"])
    if route_id:
        raw = raw.loc[raw.route_id.eq(route_id)]
    base = raw.loc[raw.as_of_year.eq(origin), [*keys, "pci_standard_t"]]
    if base.empty:
        return result | {"reason": "上一年没有有效实测 PCI，不能把插值当作预测起点。"}
    measured = raw.loc[raw.as_of_year.eq(through), [*keys, "pci_standard_t"]].rename(columns={"pci_standard_t":"actual"})
    observed = base.merge(measured, on=keys, validate="1:1")
    common, models = observed, []
    for model in ([kind] + [m for m in decay.NAMES if m != kind] if compare_models else [kind]):
        with _fit_lock:
            _, paths, _, stats = _project_paths(manager.projects_root, meta.project_id, meta.data_version, origin, model)
        if paths is None:
            continue
        scenario = "medium" if stats["traffic_scenarios"] else "baseline"
        forecast = paths.loc[paths.scenario.eq(scenario) & paths.horizon.eq(1),
                             ["segment_id", "route_id", "pci_stabilized_ipcw"]].dropna().rename(
                                 columns={"pci_stabilized_ipcw":model})
        if route_id:
            forecast = forecast.loc[forecast.route_id.eq(route_id)]
        common = common.merge(forecast, on=["segment_id","route_id"], validate="1:1")
        models.append(model)
        if model == kind:
            matched = common
            limit = stats["lowest_band"]["boundary"]
            result.update(origin_units=len(base), projected_units=len(forecast), matched_units=len(matched),
                          training_pairs=stats["training_pairs"], scenario=scenario)
    if compare_models:
        result["comparison"] = [dict(model=m, name=name, **_score_hindcast(common,m))
                                for m,name in [*decay.NAMES.items(), ("pci_standard_t","沿用上一年")]
                                if m in common and not common.empty and models]
        result["missing_models"] = [name for m,name in decay.NAMES.items() if m not in models]
    if kind not in models:
        return result | {"reason": "上一年及以前缺少训练配对，不能利用所选年实测补足训练。"}
    if matched.empty:
        return result | {"reason": "没有同时具备上年预测和本年同口径实测的单元。"}
    low = matched.pci_standard_t.between(0., limit, inclusive="neither")
    for label, part in (("全部匹配单元", matched), (f"起报 0 < PCI < {limit:g}", matched[low])):
        if not len(part):
            continue
        result["rows"].append(dict(group=label, **_score_hindcast(part,kind)))
    return result
