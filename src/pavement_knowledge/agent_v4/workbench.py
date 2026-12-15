"""Project-bound projections for the V4 strip, inspector and scientific charts."""
from functools import lru_cache

import pandas as pd

from pavement_knowledge.decision_v3.smaa_full_archive import run_smaa
from pavement_knowledge.knowledge_v4_1 import load_config
from pavement_knowledge.prediction_v3_1 import META

from . import MOUNT, ROAD
from .capability_gate import CapabilityGate, CapabilityViolationError
from .data_onboarding import SCORES
from .decision_inputs import MissingInputs, NoCurrentObservations, _mounted_flags, decision_pool, settings
from .plan_ledgers import read_ledger
from .planner import PREDICT
from .tools_knowledge import (L1_KEYS, optimize_combinatorial_voi, query_engineering_facts,
                              run_deontic_screening)
from .tools_prediction import ForecastUnavailable, _display, forecast_frame, query_archived_forecast, structural_disclosure
from .tools_prediction_v3_2 import available_v3_2, load_v3_2_unit_evidence, load_v3_2_unit_forecast
from .workbench_plans import READ, PlanViews
from .workspace_manager import records

EMPTY_NOTICE = "当前项目没有工程观测。可先咨询规范或导入地区检测数据。"
QUANTILES = [f"pci_standard_q{q}" for q in ("05", "10", "25", "50", "75", "90", "95")]


def _missing(meta, notice=EMPTY_NOTICE, fields=None, **data):
    return dict(project_id=meta.project_id, status="unavailable", notice=notice, execution_mode=READ,
                is_counterfactual=False, missing_fields=fields or meta.missing_fields, **data)


def _result(receipt):
    return dict(**receipt.result, execution_mode=receipt.execution_mode, project_id=receipt.project_id,
                is_counterfactual=receipt.is_counterfactual, missing_fields=receipt.missing_fields,
                data_source=receipt.data_source, uncertainty=receipt.uncertainty)


def _local_safety(frame, meta, cfg):
    limits = {(m["pavement_type"], g): row["skid_lt"] for m in cfg["matrix"]
              for g in m["grades"] for row in m["rows"] if "skid_lt" in row}
    override = meta.overrides.get("threshold_overrides", {}).get("skid_lt")
    pairs = frame.reindex(columns=["pavement_type", "highway_grade"]).itertuples(index=False, name=None)
    threshold = pd.Series([override if override is not None else limits.get(p) for p in pairs],
                          index=frame.index, dtype=float)
    skid = frame.reindex(columns=["sri_t", "pwi_t", "pwi"]).min(axis=1)
    flags = frame.reindex(columns=["safety_recheck", "poor_skid_resistance"])
    known = flags.notna().any(axis=1) | (skid.notna() & threshold.notna())
    return (flags.eq(True).any(axis=1) | skid.lt(threshold)).astype("boolean").where(known)


class Workbench:
    def __init__(self, manager):
        self.manager = manager
        self.root = manager.projects_root
        self.gate = CapabilityGate(self.root)
        self.knowledge = load_config()
        # Cache only immutable inputs/results inside this app, keyed by project and data version.
        self.rank_pool = lru_cache(maxsize=6)(self._rank_pool)
        self.voi_result = lru_cache(maxsize=8)(self._voi)

    def strip(self, meta, route_id, direction, lane, plan_id):
        plans = PlanViews(self.manager, meta)
        pid = plans.resolve(plan_id)
        if not meta.unit_count:
            return _missing(meta, units=[], corridors=[], plan_id=pid)
        route = route_id or meta.route_ids[0]
        if route not in meta.route_ids:
            raise ValueError("该路线不在当前项目中。")
        keys = ["segment_id", "route_id", "as_of_year", "direction_code", "lane_code", "source_record_id",
                "structure_category", *SCORES, "pqi_t"]
        if meta.project_id == ROAD:
            df = pd.read_parquet(MOUNT["observations"], filters=[("route_id", "=", route)],
                                 columns=keys + ["start_stake_m", "end_stake_m"])
            df = df.rename(columns={"start_stake_m": "start_m", "end_stake_m": "end_m"})
            df["safety_recheck"] = df.segment_id.isin(_mounted_flags()[0])
        else:
            df = self.manager.units(meta.project_id)
            df = df[df.route_id.eq(route)].copy()
            df["safety_recheck"] = _local_safety(df, meta, self.knowledge)
        df = df.reindex(columns=[*keys, "start_m", "end_m", "safety_recheck"])
        df = df.rename(columns={"direction_code": "direction", "lane_code": "lane"})
        corridors = records(df[["direction", "lane"]].drop_duplicates())
        if direction is not None:
            df = df[df.direction.eq(direction)]
        if lane is not None:
            df = df[df.lane.eq(lane)]
        assigned = plans.assignments(pid)
        units = records(df.sort_values(["direction", "lane", "start_m"], kind="stable"))
        for u in units:
            assignment = assigned.get(u["segment_id"], {})
            u.update(section_id=assignment.get("section_id"), treatment_id=assignment.get("treatment_id"),
                     treatment_name=assignment.get("treatment_name"))
        notice = "" if units else "所选路线、方向与车道在基准年没有匹配的观测。"
        if units and df[["start_m", "end_m"]].isna().any().any():
            notice = "部分单元缺少桩号，以观测顺序展示，间距不代表实际里程。"
        return dict(project_id=meta.project_id, plan_id=pid, route_id=route, corridors=corridors,
                    execution_mode=READ, is_counterfactual=False, units=units, unit_count=len(units), notice=notice)

    def forecast(self, meta, route_id=None, segment_id=None, mode="auto", target_year=None):
        project = meta.project_id
        archived = mode in ("archived", READ) or (mode == "auto" and project == ROAD)
        if archived and project != ROAD:
            raise CapabilityViolationError("当前项目没有归档预测，请使用本项目的实时推理。")
        if not meta.unit_count:
            return _missing(meta, annual=[], envelope=[])
        scope = dict(project_id=project, route_id=route_id, segment_id=segment_id)
        try:
            if archived:
                receipt = query_archived_forecast(**scope, target_year=target_year, projects_root=self.root)
                data = _result(receipt)
                filters = [(key, "=", value) for key, value in scope.items() if key != "project_id" and value]
                frame = pd.read_parquet(MOUNT["forecasts"], filters=filters or None,
                                        columns=["segment_id", *QUANTILES, "pci_standard_conformal_lo",
                                                 "pci_standard_conformal_hi"])
            else:
                self.gate.validate(PREDICT, scope)
                frame, source = forecast_frame(project, self.manager, route_ids=[route_id] if route_id else None,
                                               segment_ids=[segment_id] if segment_id else None)
                data = dict(**META, project_id=project, execution_mode="live_inference", is_counterfactual=False,
                            model_source=source, unit_count=len(frame), annual=_display(frame.head(20)), envelope=[],
                            ood_warnings=frame.ood_warning_level.value_counts().to_dict(),
                            missing_fields=["pqi"] if frame.input_mode.eq("pci_fallback").any() else [],
                            notice="实时推理只提供次年结果，未将次年分值外推为五年轨迹。")
                if target_year is not None and target_year != int(frame.target_year.iloc[0]):
                    data["notice"] = "所选年份没有可用轨迹。下方仅展示本项目的次年预测。"
                data["uncertainty"] = structural_disclosure(frame)
                data["notice"] += data["uncertainty"].get("causal_availability", "")
        except ForecastUnavailable as exc:
            return _missing(meta, f"该范围没有可用的预测。{exc}", annual=[], envelope=[])
        ids = [row["segment_id"] for row in data["annual"]]
        q = frame.set_index("segment_id").loc[ids, QUANTILES]
        grid = {r["segment_id"]: r for r in records(q.reset_index())}
        for row in data["annual"]:
            row.update(grid[row["segment_id"]])
        widths = (frame.pci_standard_conformal_hi - frame.pci_standard_conformal_lo).dropna()
        data["conformal_summary"] = dict(displayed_units=len(ids), interval_count=len(widths),
                                         mean_width=float(widths.mean()) if len(widths) else None)
        return data

    def forecast_v3_2(self, meta, segment_id=None, scenario="medium", treatment_id=None,
                      treatment_year=None, timing="pre_inspection"):
        if meta.project_id != ROAD:
            return _missing(meta, "当前外部项目仅保留本地实时预测，不借用默认路网的 prediction_v3_2 五年轨迹。",
                            v3_2_available=False, segment_id=segment_id)
        if not meta.unit_count or not available_v3_2():
            return _missing(meta, "当前范围暂无 prediction_v3_2 隔离预览数据。",
                            v3_2_available=False, segment_id=segment_id)
        if not segment_id:
            return _missing(meta, "请选择一个单元查看 prediction_v3_2 情景预测。", v3_2_available=True)
        if segment_id not in self.manager.segment_routes(ROAD):
            raise KeyError("该单元不在当前项目中。")
        try:
            preview = load_v3_2_unit_forecast(
                segment_id, scenario=scenario, treatment_id=treatment_id,
                treatment_year=treatment_year, timing=timing,
            )
        except KeyError as exc:
            return _missing(meta, str(exc.args[0]), v3_2_available=True, segment_id=segment_id)
        evidence = load_v3_2_unit_evidence(segment_id)
        return dict(
            project_id=ROAD,
            status="ok",
            v3_2_available=True,
            execution_mode="live_inference" if treatment_id else READ,
            **preview,
            evidence=evidence["transitions"],
        )

    def _rank_pool(self, project, version, route_id, regime):
        meta = self.manager.get_project(project)
        cfg, _ = settings(meta, weight_regime=regime)
        if project == ROAD and not route_id:
            rows = pd.read_csv(MOUNT["decision"] / "smaa_unit_rankings.csv")
            ranks = rows[rows.weight_regime.eq(regime)].set_index("segment_id")
            suffix = "" if regime == "W_ordinal" else "_" + regime
            matrix = pd.read_parquet(MOUNT["decision"] / f"smaa_rank_acceptability_matrix{suffix}.parquet")
            mode = READ
        else:
            pool = decision_pool(self.manager, meta, cfg, route_ids=[route_id] if route_id else None,
                                 require_area=False)
            if pool.candidates.empty:
                return None
            archive = run_smaa(pool.candidates, cfg)
            ranks, matrix, mode = archive.primary(cfg), archive.matrices[regime], "live_optimization"
        return ranks, matrix, cfg, mode

    def smaa(self, meta, route_id=None, weight_regime="W_ordinal", top_k=50, segment_id=None):
        if not meta.unit_count:
            return _missing(meta, rankings=[], contested_units=[])
        if route_id and route_id not in meta.route_ids:
            raise ValueError("该路线不在当前项目中。")
        try:
            pool = self.rank_pool(meta.project_id, meta.data_version, route_id, weight_regime)
        except (MissingInputs, NoCurrentObservations, ForecastUnavailable) as exc:
            return _missing(meta, f"保留现有初筛，排序仍需补齐输入。{exc}", getattr(exc, "fields", None),
                            rankings=[], contested_units=[])
        if pool is None:
            return _missing(meta, "当前筛查范围没有候选单元。", rankings=[], contested_units=[])
        ranks, matrix, cfg, mode = pool
        # Derive the requested K from the same draws, including contested units beyond the displayed K.
        view = ranks[["expected_rank", "expected_mri", "rank_entropy_nats"]].copy()
        view["p_top_k"] = matrix.iloc[:, :top_k].sum(axis=1).clip(0, 1)
        low, high = cfg["contested_limits"]
        view["stability"] = "CONTESTED"
        view.loc[view.p_top_k.le(low), "stability"] = "DEFER"
        view.loc[view.p_top_k.ge(high), "stability"] = "STABLE"
        contested = view.index[view.stability.eq("CONTESTED")].tolist()
        shown = view[view.index == segment_id] if segment_id else view.nsmallest(top_k, "expected_rank")
        rows = records(shown.reset_index())
        for row in rows:
            row["rank_acceptability"] = matrix.loc[row["segment_id"]].tolist()
        return dict(project_id=meta.project_id, execution_mode=mode, is_counterfactual=mode != READ and
                    weight_regime != "W_ordinal", rankings=rows, weight_regime=weight_regime, top_k=top_k,
                    samples=cfg["smaa_samples"], seed=cfg["seed"], candidate_pool_size=len(ranks),
                    contested_units=contested if not segment_id else [s for s in contested if s == segment_id])

    def _voi(self, project, version, routes, budget):
        meta = self.manager.get_project(project)
        segments, omitted = None, 0
        if project != ROAD and set(meta.missing_fields).intersection(L1_KEYS):
            units = self.manager.units(project)
            if routes:
                units = units[units.route_id.isin(routes)]
            inputs = units.reindex(columns=L1_KEYS)
            complete = inputs.notna().all(axis=1)
            if not complete.any():
                missing = inputs.columns[inputs.isna().any()].tolist() or ["current_year_observations"]
                return _missing(meta, "补测组包需要当年观测、桩号、路面类型和公路等级。可先查看工法待核项。",
                                missing, workorders=[], marginal_curve=[])
            omitted = int((~complete).sum())
            if omitted:
                segments = units.loc[complete, "segment_id"].tolist()
        receipt = optimize_combinatorial_voi(project, route_ids=list(routes) or None, segment_ids=segments,
                                             budget_yuan=budget, projects_root=self.root)
        return dict(**_result(receipt), omitted_units=omitted)

    def voi(self, meta, budget, route_ids, refresh):
        if not meta.unit_count:
            return _missing(meta, workorders=[], marginal_curve=[])
        routes = tuple(sorted(set(route_ids or [])))
        if set(routes) - set(meta.route_ids):
            raise ValueError("该路线不在当前项目中。")
        if refresh:
            self.voi_result.cache_clear()
        return self.voi_result(meta.project_id, meta.data_version, routes, budget)

    def unit(self, meta, sid, plan_id):
        project = meta.project_id
        plans = PlanViews(self.manager, meta)
        pid = plans.resolve(plan_id)
        if not meta.unit_count:
            return _missing(meta)
        if sid not in self.manager.segment_routes(project):
            raise KeyError("该单元不在当前项目中。")
        facts = query_engineering_facts(project, segment_id=sid, projects_root=self.root)
        rules = _result(run_deontic_screening(project, segment_id=sid, projects_root=self.root))
        if not rules["decisions"]:
            rules["notice"] = "该单元仅有历史记录，当前基准年没有可用于工法筛查的观测。"
        for d in rules["decisions"]:
            d["l3_missing"] = sorted(set(d["min_verification_set"]) & set(self.knowledge["layers"]["L3"]))
        packages = [k for k, spec in self.knowledge["test_packages"].items()
                    if set(spec["fields"]) & set(rules["min_verification_set"])]
        orders = []
        if pid:
            tests = read_ledger(self.manager, project, pid, "04")[0]
            orders = records(tests[tests.segment_id.eq(sid)])
        assignment = plans.assignments(pid).get(sid)
        return dict(project_id=project, segment_id=sid, execution_mode=READ, is_counterfactual=False,
                    facts=_result(facts), rules=rules, forecast=self.forecast(meta, segment_id=sid),
                    smaa=self.smaa(meta, segment_id=sid),
                    portfolio=dict(execution_mode=READ, plan_id=pid, assigned=bool(assignment), assignment=assignment),
                    voi=dict(execution_mode=READ, workorders=orders, suggested_packages=packages,
                             missing_fields=rules["min_verification_set"]))
