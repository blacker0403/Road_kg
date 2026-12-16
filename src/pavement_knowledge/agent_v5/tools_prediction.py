"""A3 annual forecasts and scenario envelopes. Observations are never overwritten."""
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v3_1 import CFG, META, SUBINDICES
from pavement_knowledge.prediction_v3_1.forecast import fit_forecaster
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter, split_history

from . import MOUNT, ROAD
from .capability_gate import _number
from .data_onboarding import KEY, SCORES
from .forecast_inputs import mounted_annual, structural_availability, with_history
from .model_bundle import CACHE, CUTOFF, ORIGIN, load_frozen_bundle, mounted_priors
from .regional_forecast import annual_pairs, observations, regional_projection
from .registry import output, tool
from .tools_prediction_v3_2 import available_v3_2, load_v3_2_unit_forecast
from .workspace_manager import WorkspaceManager, records, select_rows

DISPLAY = [*KEY, "direction_code", "lane_code", "source_record_id", "input_mode", "target_year",
           "trained_through", "knowledge_kind", "advisory_only", "pci_standard_t", "pci_standard_q50",
           "pci_standard_conformal_lo", "pci_standard_conformal_hi", "pci_standard_prob_lt90_cdf",
           "tau_crit", "pci_standard_prob_lt_threshold_cdf", "pqi_q50", "pqi_risk_status",
           "engineering_role", "ood_warning_level", "route_mode_hist_support", "ood_widen_factor", "calibration",
           "rqi_q50", "rdi_q50", "sri_q50", "pbi_q50"]


class ForecastUnavailable(ValueError):
    """An origin, training fold or transfer model is unavailable."""


def _display(frame):
    data = frame[frame.columns.intersection(DISPLAY)].copy()
    data["pqi"] = frame.pqi_q50.mask(frame.input_mode.eq("pci_fallback"))
    return records(data)


def _validate(frame):
    if (not frame.trained_through.le(frame.as_of_year).all() or
            not frame.knowledge_kind.eq("model_prediction").all() or not frame.advisory_only.eq(True).all()):
        raise ValueError("Invalid forecast origin or provenance")


@tool
def query_archived_forecast(project_id, route_id=None, segment_id=None, *, route_ids=None, segment_ids=None,
                            direction_code=None, scenario="medium", aggregate_by="direction",
                            target_year=None, rapid_decay_threshold=None, top_k=20, scenarios=None,
                            target_years=None, projects_root=None):
    growth = CFG["markov"]["growth"]
    comparing = scenarios is not None or target_years is not None
    if (scenarios is not None and scenario != "medium") or (target_years is not None and target_year is not None):
        raise ValueError("Choose one or multiple values for each comparison dimension")
    if scenarios is None:
        scenarios = list(growth) if scenario == "all" else [scenario]
    years = target_years if target_year is None else [target_year]
    if (aggregate_by not in ("route", "direction") or not isinstance(scenarios, list) or not scenarios
            or not all(isinstance(s, str) and s in growth for s in scenarios)):
        raise ValueError("Expected route/direction aggregation and a known traffic scenario")
    if years is not None and (not isinstance(years, list) or not years or any(type(y) is not int for y in years)):
        raise ValueError("Expected integer forecast years")
    annual = select_rows(pd.read_parquet(MOUNT["forecasts"]), [route_id] if route_id else route_ids,
                         [segment_id] if segment_id else segment_ids)
    if direction_code is not None:
        annual = annual[annual.direction_code == direction_code]
    if annual.empty:
        raise ForecastUnavailable("No archived operational units for this selection")
    _validate(annual)
    filters = [("scenario", "in", scenarios)]
    if years is not None:
        filters.append(("target_year", "in", years))
    paths = pd.read_parquet(MOUNT["envelope"], filters=filters or None)
    if paths.empty or years and not set(years) <= set(paths.target_year):
        raise ForecastUnavailable("No forecast for this scenario/year")
    _validate(paths)
    keys = [*KEY, "input_mode"]
    paths = paths.merge(annual[keys+["direction_code", "pci_standard_t"]], on=keys, validate="m:1")
    groups = ["route_id"] + (["direction_code"] if aggregate_by == "direction" else [])
    paths["drop_points"] = paths.pci_standard_t - paths.pci_stabilized_ipcw
    metrics = ["pci_min", "pci_stabilized_ipcw", "pci_max", "risk_min", "risk_stabilized_ipcw", "risk_max",
               "drop_points"]
    grouped = paths.groupby(groups+["scenario", "traffic_growth", "horizon", "target_year"])
    envelope = grouped[metrics].mean().assign(units=grouped.size()).reset_index()
    rapid = paths[paths.target_year.eq(paths.target_year.max()) & paths.drop_points.gt(0)]
    if rapid_decay_threshold is not None:
        rapid = rapid[rapid.drop_points >= rapid_decay_threshold]
    rapid = rapid.nlargest(top_k, "drop_points")
    rows = annual.nlargest(top_k, "pci_standard_prob_lt90_cdf")
    payload = dict(**META, unit_count=len(annual), annual=_display(rows), envelope=records(envelope),
                   ood_warnings=annual.ood_warning_level.value_counts().to_dict(),
                   rapid_decay=records(rapid[[*KEY, "direction_code", "scenario", "target_year", *metrics]]))
    sid = segment_id or (segment_ids[0] if segment_ids and len(segment_ids) == 1 else None)
    if comparing:
        # Compare identical populations. Aggregating direction means equally
        # would give small and large corridors the same weight.
        grouped = paths.groupby(["target_year", "scenario"])
        comparison = grouped[metrics].mean().assign(units=grouped.size()).reset_index()
        if (len(comparison) != len(set(scenarios)) * len(set(years or paths.target_year))
                or not comparison.units.eq(len(annual)).all() or not grouped.segment_id.nunique().eq(len(annual)).all()):
            raise ForecastUnavailable("Incomplete or duplicated scenario/year coverage")
        payload.update(comparison=records(comparison), rapid_decay=[])
    elif project_id == ROAD and sid is not None and len(annual) == 1 and available_v3_2():
        try:
            payload["v3_2_preview"] = load_v3_2_unit_forecast(
                sid, scenario="medium" if scenario == "all" else scenario,
            )
        except KeyError:
            pass
    return output(payload,
                  f"{len(annual)} 个运营单元，{len(envelope)} 组情景年度均值。", mode="archived_query",
                  source="prediction_v3_1+markov_5yr_v2_1", units="单元等权均值，PCI 为分，风险为概率",
                  refs=[MOUNT[k].name for k in ("forecasts", "envelope")],
                  uncertainty={"envelope": "censoring sensitivity, not a confidence interval",
                               "rapid_decay": "origin PCI minus final selected IPCW PCI, descending"})


def _has_forward_fold(history, cutoff):
    fit, _, interval = split_history(history, cutoff)
    if (fit.empty or interval.empty) and history.attrs.get("auto_partition"):
        # fit_forecaster uses strictly temporal calibration on a single spatial fold.
        return history.as_of_year.nunique() >= 2
    return any(not split_history(history, year)[0].empty for year in interval.as_of_year.unique())


@lru_cache(maxsize=1)
def _prepared_project(root, project_id, data_version, origin):
    """Keep local fitting independent of the unit selected in the chart."""
    manager = WorkspaceManager(root)
    meta = manager.get_project(project_id)
    if meta.data_version != data_version:
        raise ValueError("项目版本已变化，请重新选择项目。")
    df = observations(manager, meta, origin)
    if origin < CUTOFF and df.as_of_year.nunique() < 3:
        raise ForecastUnavailable(f"trained_through={CUTOFF} > as_of_year={origin}; need local annual history")
    if not df.as_of_year.eq(origin).any():
        raise ForecastUnavailable(f"No observations for as_of_year={origin}")
    df = with_history(df)
    if df.as_of_year.nunique() >= 3:
        pairs = annual_pairs(df)
        paired = pairs.loc[pairs.retained].drop(columns="retained")
        if paired.as_of_year.nunique() >= 2:
            cutoff = int(paired.as_of_year.max()) + 1
            history = PanelForecastAdapter().adapt(paired, cutoff=cutoff)
            if _has_forward_fold(history, cutoff):
                bundle, *_ = fit_forecaster(history, cutoff=cutoff)
                return df, bundle
    return df, None


def _external_panel(manager, meta, origin):
    df, bundle = _prepared_project(manager.projects_root, meta.project_id, meta.data_version, origin)
    if bundle is not None:
        return df, bundle, "local_fit"
    if origin < CUTOFF:
        raise ForecastUnavailable(f"trained_through={CUTOFF} > as_of_year={origin}; no local forward CQR fold")
    if not Path(CACHE).is_file():
        raise ForecastUnavailable("No prepared transfer bundle or eligible local forward CQR fold")
    return df, load_frozen_bundle(CACHE), "frozen_transfer"


def forecast_frame(project_id, manager, *, route_ids=None, segment_ids=None, as_of_year=None, overrides=None):
    adapter = PanelForecastAdapter()
    changes = overrides or {}
    for key, value in changes.items():
        index = key in (*SCORES, "pssi_t", "tau_crit")
        if not index and key not in ("service_age_years", "natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day"):
            raise ValueError(f"Unsupported forecast override: {key}")
        if value is not None or key == "pci_standard_t":
            _number(value, key, zero=key != "tau_crit", upper=100 if index else None)
    changed_scores = bool(changes.keys() & set(SCORES))
    past = None
    if project_id == ROAD:
        origin = as_of_year or ORIGIN
        if origin < CUTOFF:
            raise ForecastUnavailable(f"trained_through={CUTOFF} > as_of_year={origin}")
        if origin not in (ORIGIN, CUTOFF):
            raise ForecastUnavailable(f"No mounted observations for as_of_year={origin}")
        bundle, source = load_frozen_bundle(), "frozen_mounted"
        if origin == CUTOFF:
            raw, past = mounted_annual(context=True)
        else:
            raw = adapter.adapt(MOUNT["features"], origin=origin)
            if changed_scores:
                past = mounted_annual(context=False)
            # The deployed model uses K1. Do not carry unused, stale K2 spatial summaries into scenarios.
            fields = [*KEY, *bundle.model.columns, "source_record_id", "start_stake_m", "traffic_year",
                      "highway_grade", "pavement_type", "input_mode", "panel_row_id"]
            raw = raw[raw.columns.intersection(fields)]
    else:
        meta = manager.get_project(project_id)
        origin = as_of_year or max(meta.years)
        raw, bundle, source = _external_panel(manager, meta, origin)
        if changed_scores:
            past = raw[raw.as_of_year.lt(origin)]
    current = raw[raw.as_of_year.eq(origin)]
    scope = select_rows(current, route_ids, segment_ids)
    if scope.empty:
        raise ForecastUnavailable("No observations in the requested project, scope and year")
    if bundle.model.cutoff > origin:
        raise ForecastUnavailable("trained_through must be <= as_of_year")
    # RouteModeOOD must see every unit in each requested route/mode, even for a one-unit receipt.
    query = current[current.route_id.isin(scope.route_id)].copy()
    selected = query.segment_id.isin(scope.segment_id)
    for key, value in changes.items():
        # Mounted age is integral, but a scenario can specify a fractional year or clear a field.
        values = query[key].astype(float) if key in query else pd.Series(np.nan, index=query.index)
        query[key] = values.mask(selected, np.nan if value is None else value)
    if changed_scores:
        query = query.drop(columns="input_mode", errors="ignore")
    if past is not None:
        query = with_history(query, past)
    if "pci_repaired_t" in query:
        query["patch_gap_t"] = query.pci_repaired_t - query.pci_standard_t
    if "pssi_t" in query:
        query["mask_pssi_t"] = query.pssi_t.notna()
    if source == "frozen_transfer":
        # Scope even coincident route codes to their external network, including OOD and CQR blocks.
        query["route_id"] = project_id + "/" + query.route_id
    query = adapter.adapt(query.reset_index(drop=True), origin=origin)
    for indicator in set(SUBINDICES) - bundle.model.heads.keys():
        query.loc[query["pqi_weight_"+indicator] > 0, "input_mode"] = "pci_fallback"
    query.loc[query.input_mode == "pci_fallback", "pqi_t"] = np.nan
    if project_id == ROAD:
        query = mounted_priors(query)
    pred, _ = bundle.predict(query)
    if source == "frozen_transfer":
        query["route_id"] = query.route_id.str.slice(len(project_id)+1)
        if not pred.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").all():
            raise ValueError("Transfer must have zero local route-mode support")
    keys = [*KEY, "input_mode", "pci_standard_t", "pqi_t", "tau_crit", "direction_code", "lane_code",
            "source_record_id"]
    frame = query[query.columns.intersection(keys)].join(pred)
    if project_id == ROAD:
        frame["structure_effective_time_unknown"], frame["undated_thickness_used"] = structural_availability(query, bundle)
    _validate(frame)
    return select_rows(frame, segment_ids=segment_ids).reset_index(drop=True), source


def structural_disclosure(frame):
    if "undated_thickness_used" not in frame:
        return {}
    unknown = int(frame.structure_effective_time_unknown.sum())
    used = int(frame.undated_thickness_used.sum())
    details = dict(structure_effective_time_unknown=unknown, undated_thickness_used=used)
    if unknown:
        year = int(frame.as_of_year.iloc[0])
        details["causal_availability"] = (
            f"本次范围内 {unknown} 个单元的结构资料生效时间未知，其中 {used} 个使用了未定年厚度。"
            f"按 {year} 年截断观测不能证明这些资料当时已可用。")
    return details


@tool
def predict_pavement_performance(project_id, route_id=None, segment_id=None, *, route_ids=None, segment_ids=None,
                                 as_of_year=None, overrides=None, limit=20, horizon_years=1, traffic_scenario="medium",
                                 region=None, direction_code=None, decay_model=None, projects_root=None):
    if type(horizon_years) is not int or not 1 <= horizon_years <= CFG["markov"]["horizons"]:
        raise ValueError("本项目规划期支持一至五年。")
    manager = WorkspaceManager(projects_root)
    routes = [route_id] if route_id else route_ids
    segments = [segment_id] if segment_id else segment_ids
    projection = {}
    if project_id == ROAD and (region or direction_code):
        raise ValueError("默认路网按路线和单元进行实时预测。")
    if decay_model and (project_id == ROAD or overrides):
        raise ValueError("衰变模型选择适用于已导入的地区项目，不与独立养护诊断或改值混用。")
    if project_id != ROAD and (horizon_years > 1 or decay_model) and not overrides:
        meta = manager.get_project(project_id)
        origin = as_of_year or max(meta.years)
        projection = regional_projection(manager, meta, origin, route_ids=routes, segment_ids=segments,
                                         scenario=traffic_scenario, horizon=horizon_years, limit=limit,
                                         region=region, direction_code=direction_code, decay_model=decay_model)
        if projection["envelope"]:
            stats = projection["history_support"]
            return output(projection, f"本项目有 {stats['measured_pairs']} 对相邻年实测、"
                          f"{stats['interpolated_pairs']} 对含插值的年度转移，"
                          f"完成 {stats['projected_units']} 个单元的 {horizon_years} 年 PCI 规划预测。",
                          mode="live_inference", source=projection["model_source"], units="单元等权 PCI 期望值（分）",
                          refs=[meta.source_sha256 or meta.data_version, *[r["segment_id"] for r in projection["rapid_decay"]]],
                          dependencies=["PanelForecastAdapter", projection["model"]],
                          uncertainty={"sensitivity": projection["projection_note"]})
        projection.update(model_source="regional_history", knowledge_kind="observed_summary", forecasts=[])
        return output(projection, "保留历年实测汇总，当前范围缺少多年预测所需的配对。",
                      mode="live_inference", source="project_parquet", units="实测单元等权 PCI 均值（分）",
                      refs=[meta.source_sha256 or meta.data_version], missing=["annual_pairs"])
    if overrides and "v3_2_intervention" in overrides:
        if project_id != ROAD or set(overrides) != {"v3_2_intervention"}:
            raise ValueError("v3_2_intervention 情景仅支持默认路网单单元对比。")
        if as_of_year is not None and int(as_of_year) != ORIGIN:
            raise ForecastUnavailable(f"prediction_v3_2 隔离养护情景仅支持运营起点 {ORIGIN} 年，暂不支持 {as_of_year} 年。")
        sid = segment_id or (segment_ids[0] if segment_ids and len(segment_ids) == 1 else None)
        if not sid:
            raise ValueError("指定养护情景预测需要单个单元 ID。")
        spec = overrides["v3_2_intervention"]
        if not isinstance(spec, dict) or not (set(spec) <= {"treatment_id", "treatment_year", "timing", "scenario"}):
            raise ValueError("v3_2_intervention 参数字段不受支持。")
        tyear = spec.get("treatment_year")
        if type(tyear) is not int:
            raise ValueError("施工年份必须为整数。")
        preview = load_v3_2_unit_forecast(
            sid,
            scenario=spec.get("scenario", "medium"),
            treatment_id=spec.get("treatment_id"),
            treatment_year=tyear,
            timing=spec.get("timing", "pre_inspection"),
        )
        iv = preview["intervention"]
        summary = (
            f"单元 {sid} 指定 {iv['treatment_year']} 年实施 {iv['treatment_name']}（{iv['evidence_tier']}），"
            + ("本地严格工程不足，保留自然衰减预测。" if iv["applied_rho"] is None
               else f"参考恢复率 {iv['applied_rho']:.3f}，已生成双时序对照。")
        )
        return output(
            dict(**META, unit_count=1, input_mode=preview["input_mode"], pqi=None, forecasts=[],
                 ood_warnings={}, v3_2_preview=preview),
            summary,
            mode="live_inference",
            source="prediction_v3_2_scenario",
            units="五年潜在 PCI 与预计检测分布（分）及阈值风险概率",
            refs=[sid],
            dependencies=["prediction_v3_2.simulator.simulate"],
            counterfactual=True,
            missing=["pqi"] if preview["input_mode"] == "pci_fallback" else [],
        )
    if region or direction_code:
        meta = manager.get_project(project_id)
        fields = [c for c in (*KEY, "region_name", "direction_code") if c in meta.columns]
        frame = select_rows(manager.units(project_id, history=True, columns=fields,
                                          filters=[("as_of_year", "=", as_of_year or max(meta.years))]), routes, segments)
        for key, value in (("region_name", region), ("direction_code", direction_code)):
            if value:
                frame = frame[frame[key].eq(value)] if key in frame else frame.iloc[:0]
        segments = frame.segment_id.tolist()
        if not segments:
            raise ForecastUnavailable("所选政区或方向在起报年没有实测记录。")
    frame, source = forecast_frame(project_id, manager, as_of_year=as_of_year, route_ids=routes,
                                   segment_ids=segments, overrides=overrides)
    warnings = frame.ood_warning_level.value_counts().to_dict()
    uncertainty = {"ood": warnings, "calibration": frame.calibration.unique().tolist(), **structural_disclosure(frame)}
    caveat = uncertainty.get("causal_availability", "")
    shown = frame.head(limit)
    decay = frame[["segment_id", "target_year"]].assign(drop_points=frame.pci_standard_t - frame.pci_standard_q50)
    rapid = decay[decay.drop_points.gt(0)].nlargest(limit, "drop_points")
    return output(dict(META | projection, forecasts=_display(shown), unit_count=len(frame), model_source=source,
                       trained_through=int(frame.trained_through.max()), ood_warnings=warnings, rapid_decay=records(rapid)),
                  f"{len(frame)} 个单元完成次年预测，PCI 单指标 {int(frame.input_mode.eq('pci_fallback').sum())} 个。{caveat}",
                  mode="live_inference", source=source, units="次年指标分值与共形区间，风险为概率",
                  refs=list(dict.fromkeys([*shown.segment_id, *rapid.segment_id])),
                  dependencies=["PanelForecastAdapter", "ForecastBundle.predict"],
                  counterfactual=bool(overrides), uncertainty=uncertainty,
                  missing=["pqi"] if frame.input_mode.eq("pci_fallback").any() else [])
