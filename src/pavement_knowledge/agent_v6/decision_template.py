"""Read-only mapping between the V6 project contract and the rolling decision template."""
from dataclasses import dataclass
from math import fsum, isfinite

from .schemas import TEMPLATE_CONSTRAINTS
from ..prediction_v3_6.contract import ForecastAudit
from ..decision_v4_1 import load_config
from ..decision_v4_1.admin_summary import ADMIN_CLASS_ORDER, normalize_grade_label
from ..decision_v4_1.grade_assumptions import INFERRED_GRADE_SOURCE
from ..decision_v4_1.rolling_unified_planner import RollingPlanRequest, RollingPlanResult
from ..decision_v4_1.template_exporter import build_template_library


def _first(*values):
    return next((v for v in values if v is not None), None)


@dataclass(frozen=True)
class WorkbenchForecastAudit(ForecastAudit):
    """Local projection of the sealed v3.6 audit, shared by both workbench tools."""
    training_years: int = 0
    recorded_events: int = 0

    def forecast_fields(self):
        first = "B4-H" if self.model == "TwoStage(B4-H)" else self.model
        tail = None
        if self.horizon > 1:
            methods = set()
            for index, guard in self.guard.items():
                if index == "pbi":
                    continue
                methods.add(guard["method"])
                if guard.get("missing_age") or guard.get("hierarchy_rejected_rows"):
                    methods.add(guard.get("missing_method", guard["method"]))
            tail = "+".join(sorted(methods)) if self.model == "TwoStage(B4-H)" else self.model
        return dict(forecast_release_version="v3_6", forecast_model=self.model,
                    forecast_first_year_model=first, forecast_tail_model=tail,
                    forecast_calibration_mode=self.calibration_mode, forecast_warning_flags=list(self.warnings),
                    forecast_input_digest=self.cache_key, forecast_route=self.scenario,
                    forecast_validation_status=self.validation_status,
                    forecast_support_counts=dict(roster_n=self.roster_n, natural_n=self.natural_n,
                        maintenance_n=self.maintenance_n, recorded_events=self.recorded_events,
                        n_cal_nat=self.n_cal_nat, n_cal_obs=self.n_cal_obs, donor_routes=len(self.donor_routes),
                        excluded_donor_rows=self.excluded_donor_rows))

    def planning_summary(self):
        fields = self.forecast_fields()
        return dict(**fields, long_model=self.model, short_model=fields["forecast_first_year_model"],
                    input_digest=self.cache_key, knowledge_kind=self.knowledge_kind, mode=self.mode,
                    origin=self.origin, horizon=self.horizon, train_max_year=self.train_max_year,
                    cal_max_year=self.cal_max_year, cal_years=list(self.cal_years), guard=self.guard,
                    code_sha256=self.code_sha256, config_sha256=self.config_sha256,
                    seed=self.seed, probability_calibrated=False)


@dataclass
class _WorkbenchPlanRequest(RollingPlanRequest):
    """Keep the origin of each amount beside the request until the artifact is sealed."""

    funding_basis: str | None = None
    gradient_pqi_cutoff: float | None = None
    budget_source: str | None = None
    annual_cap_sources: tuple[str | None, ...] = ()
    assessment_rule: str | None = None
    forecast_evidence: dict | None = None
    forecast_comparison: dict | None = None
    forecast_nodes: dict | None = None


def _budget_inputs(args, scope, horizon, parameters):
    """Resolve each control independently. A one-year project allowance expires at H > 1."""
    policy = parameters.planning if parameters else None
    prior = scope if scope.get("horizon_years", horizon) == horizon else {}
    if "total_budget_yuan" in args and "budget_yuan" in args and args["total_budget_yuan"] != args["budget_yuan"]:
        raise ValueError("两个规划期总额不一致。")
    explicit = args.get("total_budget_yuan", args.get("budget_yuan", prior.get("budget_yuan")))
    total = _first(explicit, policy.total_yuan if policy else None)
    source = None
    if explicit is not None:
        source = "request" if "budget_yuan" in args or "total_budget_yuan" in args else "inherited"
    elif total is not None:
        source = "project"

    vector = args.get("annual_caps_yuan")
    scalar = args.get("annual_budget_yuan")
    from_prior = not {"annual_caps_yuan", "annual_budget_yuan"}.intersection(args)
    if from_prior:
        vector = prior.get("annual_caps_yuan")
    if vector is not None:
        if (not isinstance(vector, (list, tuple)) or not 1 <= len(vector) <= horizon
                or scalar is not None and (len(vector) != horizon or any(v != scalar for v in vector))):
            raise ValueError("请核对分年上限与规划年限。")
        caps = list(vector) + [None] * (horizon - len(vector))
        sources = [("inherited" if from_prior else "request") if v is not None else None for v in caps]
    else:
        if from_prior:
            scalar = prior.get("annual_budget_yuan")
        if scalar is not None:
            caps = [scalar] * horizon
            sources = ["request" if "annual_budget_yuan" in args else "inherited"] * horizon
        else:
            configured = policy.annual_yuan if policy else ()
            caps = [configured[t] if t < len(configured) else None for t in range(horizon)]
            if horizon == 1 and parameters and explicit is None and caps[0] is None:
                caps[0] = parameters.budget_yuan
            sources = ["project" if v is not None else None for v in caps]
    if any(v is not None and (type(v) not in (int, float) or not isfinite(v) or v < 0)
           for v in [total, *caps]):
        raise ValueError("预算金额须为有限非负数。")
    if total is None and None not in caps:
        total, source = round(fsum(caps), 2), "annual_sum"
    return total, caps, source, tuple(sources)


def _scoped_targets(cfg, policy, args, rate, mean):
    """Compile project floors into the planner's grade and administrative groups."""
    rules = [r for r in policy.planning_requirements if r.metric == "PQI" and (r.grade or r.road_class)]
    # Explicit scenario targets override the corresponding field only.
    use_rate = args.get("target_good_rate") is None and any(r.target_percent is not None for r in rules)
    use_mean = args.get("target_pqi") is None and any(r.mean is not None for r in rules)
    if not (use_rate or use_mean):
        return rate, mean

    roads = {"national": "国道", "provincial": "省道", "rural": "县乡及其他"}
    groups = {}
    targets = cfg["kpi_targets"]
    for base, spec in list(targets.items()):
        # A project-wide value becomes the baseline of every subgroup. Passing
        # it as a request override would mask all of the more specific floors.
        if use_rate and rate is not None:
            spec["PQI"] = rate
        if use_mean and mean is not None:
            spec["PQI_mean"] = mean
        for grade in spec["grades"]:
            for admin in ADMIN_CLASS_ORDER:
                if (grade == "expressway") != (admin == "高速公路"):
                    continue
                road = roads.get(policy.road_class, admin) if grade != "expressway" else admin
                matches = [r for r in rules if r.grade in (None, grade)
                           and (not r.road_class or roads[r.road_class] == road)
                           and (use_rate and r.target_percent is not None or use_mean and r.mean is not None)]
                if not matches:
                    continue
                name = normalize_grade_label(grade) if any(r.grade for r in matches) else base
                if any(r.road_class for r in matches):
                    name += " · " + road
                groups.setdefault(grade, {})[admin] = name
                group = spec.copy()
                for key, enabled, values in (("PQI", use_rate, [r.target_percent for r in matches]),
                                             ("PQI_mean", use_mean, [r.mean for r in matches])):
                    if enabled:
                        group[key] = max((v for v in [spec.get(key), *values] if v is not None), default=None)
                targets[name] = group
    cfg["scoped_kpi_groups"] = groups
    return None if use_rate else rate, None if use_mean else mean


def project_inversion(args, parameters):
    """An explicit human commission supersedes the opt-in project default."""
    policy = parameters.planning if parameters else None
    if (not policy or getattr(policy,"inversion_profile",None) != "gd_strict_v1"
            or args.get("policy_mode") not in (None, "target_inversion")
            or args.get("funding_basis") not in ("minimum", "capped")
            or any(args.get(k) is not None for k in ("target_pqi", "target_good_rate", "assessment_rule", "rate_cutoff"))):
        return args
    if policy.metric != "PQI":
        raise ValueError("严格路率配置仅适用于 PQI。")
    return dict(args,policy_mode="target_inversion",target_good_rate=88.,rate_cutoff=90,assessment_rule="gt_gt")


def planning_inputs(args, scope, origin, horizon, parameters):
    """A total is a single envelope. An annual ceiling is never silently spent in another year."""
    cfg = load_config()
    args = project_inversion(args, parameters)
    policy = parameters.planning if parameters else None
    # Scope carries the host's commission on follow-up turns. An explicit
    # objective can change mode independently of the other numerical controls.
    inherited = {k: scope[k] for k in TEMPLATE_CONSTRAINTS if scope.get(k) is not None}
    if (args.get("strategy") and args["strategy"] != scope.get("strategy")
            or any(args.get(k) is not None for k in ("target_good_rate", "target_pqi"))):
        inherited.pop("policy_mode", None)
    # A supplied null clears inherited trial controls. Project limits still
    # apply unless the caller has supplied a replacement scenario value.
    total, caps, source, cap_sources = _budget_inputs(args, scope, horizon, parameters)
    minimum = args.get("funding_basis") == "minimum"
    if minimum:
        if any(args.get(k) is not None for k in ("budget_yuan", "total_budget_yuan", "annual_budget_yuan", "annual_caps_yuan")):
            raise ValueError("最低资金反求与带上限试算须分别指定。")
        inherited = {}
        total, caps, source, cap_sources = None, [None]*horizon, None, (None,)*horizon
    args = inherited | {k: v for k, v in args.items() if v is not None}
    target_rate = _first(args.get("target_good_rate"), policy.target_percent
                         if policy and policy.metric == "PQI" else None)
    target_mean = args.get("target_pqi")
    if policy:
        # A project-wide PQI requirement can tighten either target. Never treat
        # a road-class-specific or MQI requirement as a universal PQI target.
        general = [r for r in policy.planning_requirements if r.metric == "PQI" and not r.grade and not r.road_class]
        if args.get("target_good_rate") is None:
            target_rate = max((v for v in [target_rate, *(r.target_percent for r in general)]
                               if v is not None), default=None)
        if target_mean is None:
            target_mean = max((r.mean for r in general if r.mean is not None), default=None)
        cfg["discount_rate"] = policy.discount_rate
    cutoff = args.get("rate_cutoff", policy.cutoff if policy and policy.metric == "PQI" else None)
    if cutoff is not None:
        if type(cutoff) not in (int, float) or not 0 <= cutoff <= 100:
            raise ValueError("评定分界值须在 0 到 100 之间。")
        for spec in cfg["kpi_targets"].values():
            spec["cutoff"] = cutoff
            spec["rate_label"] = {90: "优等路率", 80: "优良路率"}.get(cutoff, f"项目达标率（≥{cutoff:g}）")

    strategy = args.get("strategy")
    mode = args.get("policy_mode")
    if not mode:
        if (args.get("target_good_rate") is not None or target_mean is not None
                or strategy in ("quality", "target_inversion")):
            mode = "target_inversion"
        elif strategy == "gradient_remediation":
            mode = strategy
        elif strategy or total is not None or any(cap is not None for cap in caps):
            mode = "unified_milp"
        elif target_rate is not None or policy and policy.strategy == "quality":
            mode = "target_inversion"
        else:
            mode = "unified_milp"

    # Each call gets a fresh catalog. Copy only recognized numeric prices and
    # physical parameters, never project quote aliases or their descriptions.
    priced = False
    if parameters:
        target_rate, target_mean = _scoped_targets(cfg, policy, args, target_rate, target_mean)
        for key, spec in cfg["treatments"].items():
            rate = parameters.rates.get(key)
            scenario = policy.scenarios.get(key)
            effect = policy.effects.get(key) or scenario
            if rate:
                spec.update(rate.model_dump(exclude={"source"}))
                spec["price_basis"] = "project"
            if scenario:
                spec.update(setup_yuan=scenario.setup_yuan, price_basis="project_scenario",
                            **dict.fromkeys(("price_lo", "price_mid", "price_hi"), scenario.price_yuan_m2))
            if effect:
                if effect.min_length_m is not None:
                    spec["min_length_m"] = effect.min_length_m
                if effect.life_years is not None:
                    spec["life_years"] = [effect.life_years] * 2
                    spec["life_basis"] = "project"
                spec["recovery"].update(effect.recovery)
                if effect.recovery:
                    spec["recovery_basis"] = "project"
            priced |= bool(rate or scenario)
    rule = args.get("assessment_rule")
    if (minimum or rule) and (args.get("target_good_rate") is not None or args.get("target_pqi") is not None):
        target_mean, target_rate = args.get("target_pqi"), args.get("target_good_rate")
        for spec in cfg["kpi_targets"].values():
            if target_mean is None:
                spec["PQI_mean"] = None
            if target_rate is None:
                spec["PQI"] = None
    if rule is not None:
        from ..decision_v4_1.assessment_v1 import binding
        if mode != "target_inversion" or args.get("funding_basis") not in ("minimum", "capped"):
            raise ValueError("严格路率请使用达标反求，并明确是否有上限。")
        binding(cfg, rule, cutoff, target_rate, target_mean)
    req = _WorkbenchPlanRequest(as_of_year=origin, horizon_years=horizon, mode=mode, assessment_rule=rule,
                             funding_basis=args.get("funding_basis"), gradient_pqi_cutoff=args.get("gradient_pqi_cutoff"),
                             decay_model=args.get("decay_model") or "modified_s",
                             total_budget_yuan=total, annual_caps_yuan=caps,
                             budget_source=source, annual_cap_sources=cap_sources,
                             include_ancillary_cost=args.get("include_ancillary_cost", False),
                             lane_width_m=parameters.width_m if parameters else None,
                             target_rate_pct=target_rate, target_mean_pqi=target_mean,
                             prefer_template_methods=not priced, cost_basis=policy.cost_basis if policy else "hi")
    return cfg, req


def restore_pavement_aliases(panel, project_dir):
    """Recover isolated material labels only on an unambiguous, same-survey row."""
    import json
    from collections import defaultdict
    import pandas as pd
    from ..decision_v4_1.rolling_unified_planner import normalize_pavement_type
    from .supplemental_tables import _local

    if "pavement_type" not in panel or not panel.pavement_type.isna().any():
        return panel
    audit = _local(project_dir / "import_issues.jsonl")
    if audit.is_file():
        with audit.open(encoding="utf-8") as stream:
            issues = [json.loads(line) for line in stream if line.strip()]
    else:
        audit = _local(project_dir / "audit.json")
        if not audit.is_file():
            return panel
        issues = json.loads(audit.read_text(encoding="utf-8"))
        if isinstance(issues, dict):
            issues = issues.get("issues", issues.get("audit", []))

    def identity(row):
        year = str(row.get("as_of_year")).removesuffix(".0")
        sid = str(row.get("segment_id") or "").strip()
        locator = row.get("source_locator")
        if not locator and row.get("source_file") and row.get("source_row") is not None:
            sheet = row.get("source_sheet")
            locator = row["source_file"] + (f"#sheet={sheet}" if sheet else "") + f'!R{row["source_row"]}'
        return year, sid, locator

    by_source, by_unit = defaultdict(list), defaultdict(list)
    for issue in issues:
        if issue.get("field") != "pavement_type" or issue.get("reason") != "unknown_category":
            continue
        year, sid, locator = identity(issue)
        value = issue.get("original_value")
        if locator:
            by_source[year, locator].append((sid, value))
        elif sid:
            by_unit[year, sid].append((sid, value))

    data = panel.copy()
    data["pavement_type"] = data.pavement_type.astype(object)
    if "raw_pavement_label" not in data:
        data["raw_pavement_label"] = None
    data["raw_pavement_label"] = data.raw_pavement_label.astype(object)
    fields = ["as_of_year", "segment_id", "source_locator", "source_file", "source_sheet", "source_row"]
    keys = data[[k for k in fields if k in data]].astype(object)
    keys = keys.where(keys.notna(), None)
    duplicates = keys.duplicated(["segment_id", "as_of_year"], keep=False)
    for pos in data.pavement_type.isna().to_numpy().nonzero()[0]:
        year, sid, locator = identity(keys.iloc[pos])
        candidates = by_source.get((year, locator), [])
        if not duplicates.iloc[pos]:
            candidates = candidates + by_unit.get((year, sid), [])
        if len(candidates) != 1 or candidates[0][0] not in ("", sid):
            continue
        raw = candidates[0][1]
        material = normalize_pavement_type(raw)
        if material != "unknown":
            data.iat[pos, data.columns.get_loc("pavement_type")] = material
            data.iat[pos, data.columns.get_loc("raw_pavement_label")] = raw
    return data


def overlay_review_fields(frame, config, origin):
    """Keep H2 review and PCI-only status for the *same* seed observation.

    A local copy can contain appended inspections on an old segment. The
    original record, inspection and year must all match before applying H2.
    """
    import duckdb
    import pandas as pd
    from ..decision_v4_1 import ROOT

    spec = config["seed_network"]
    identity = ["segment_id", "inspection_id", "source_record_id"]
    if origin != spec["as_of_year"] or not set(identity) <= set(frame):
        return frame
    with duckdb.connect(":memory:") as db:
        flags = db.execute("""
            SELECT o.segment_id, o.inspection_id, o.source_record_id, o.input_mode,
                   list_contains(h.need.actions, 'safety_recheck') AS safety_recheck,
                   (o.dominant_structure_coverage_t IS DISTINCT FROM 1 OR o.has_thickness_conflict
                    OR o.structure_category NOT IN ('subgrade', 'roadbed', '路基')) AS structure_review
              FROM read_parquet(?) o
              JOIN read_json(?, format='newline_delimited', columns={
                  segment_id:'VARCHAR', source_record_id:'VARCHAR', need:'STRUCT(actions VARCHAR[])'
              }) h USING (segment_id, source_record_id)
             WHERE o.as_of_year = ? AND o.evaluation_year = o.as_of_year
        """, [str(ROOT / spec["observations"]), str(ROOT / spec["h2"]), origin]).df()
    source = flags.set_index(identity).reindex(pd.MultiIndex.from_frame(frame[identity])).set_axis(frame.index)
    frame = frame.copy()
    frame["input_mode"] = source.input_mode.fillna(frame.get("input_mode", "full_5"))
    for field in ("safety_recheck", "structure_review"):
        frame[field] = source[field].eq(True) | (frame[field].eq(True) if field in frame else False)
    return frame


def _unified_paths(adapter, panel, request):
    from ..prediction_v3_6.api import natural_paths_for_planning
    from ..prediction_v3_6.contract import BANDS
    from ..agent_v5.workspace_manager import records

    origin, horizon = request.as_of_year, request.horizon_years
    result = adapter._v36_result(origin, horizon, panel=panel, planning=True)
    frame = natural_paths_for_planning(result)
    roster = result.annual.segment_id
    if (roster.astype(str).duplicated().any() or not frame.origin.eq(origin).all()
            or not frame.horizon.is_monotonic_increasing
            or not frame.target_year.eq(frame.horizon + origin).all()
            or not frame.knowledge_kind.eq("model_prediction").all()
            or len(frame) != horizon * len(roster)
            or any(not frame.loc[frame.horizon.eq(h), "segment_id"].reset_index(drop=True).equals(
                roster.reset_index(drop=True)) for h in range(1, horizon + 1))):
        raise ValueError("统一自然路径必须完整覆盖基年清册和逐年节点。")
    request.forecast_evidence = result.audit.planning_summary()
    request.forecast_comparison = {}
    request.forecast_nodes = {}
    # Separate display evidence from the five input sequences consumed by the solver.
    columns = ["segment_id", "pqi_q50", "p_pqi_le90", *BANDS]
    for annual in records(result.annual[columns]):
        sid = str(annual.pop("segment_id"))
        request.forecast_nodes[sid] = dict(annual=annual, yearly=[])
        if annual["pqi_q50"] is not None:
            request.forecast_comparison[sid] = (annual["pqi_q50"], annual["p_pqi_le90"])
    components = ("pci", "rqi", "rdi", "sri", "pbi")
    paths = {str(sid): {key: [] for key in components} for sid in roster}
    for point in frame.itertuples(index=False):
        sid = str(point.segment_id)
        for key in components:
            value = getattr(point, key + "_q50")
            paths[sid][key].append(float(value) if isfinite(value) else None)
        request.forecast_nodes[sid]["yearly"].append({
            k: float(value) if isfinite(value := getattr(point, k)) else None
            for k in ("pqi_q50", "pqi_reconciliation_gap", "pqi_bound_lo", "pqi_bound_hi")})
    return paths, result.audit.model


def regional_paths(adapter, panel, request):
    """v3.6 supplies every requested knot. Legacy releases provide at most five."""
    if adapter.forecast_version == "v3_6":
        return _unified_paths(adapter, panel, request)
    origin, knots = request.as_of_year, min(request.horizon_years, 5)
    if request.decay_model == "weibull_template" or not panel.as_of_year.lt(origin).any():
        return {}, None
    paths = {}
    if adapter.forecast_version in ("v3_4", "v3_5"):
        from ..prediction_v3_4.dynamic_features import build_causal_regional_panel
        from ..prediction_v3_4.adaptive_long_term import fit_and_predict_long_term

        from ..prediction_v3_4.model_cache import load_cached_forecast
        from ..prediction_v3_4.universal_selector import _scope_digest
        # Only the untreated arm enters the rolling plan, even for a one-year trial.
        # A spatial holdout or an explicit override cannot read or replace the project cache.
        shared = (adapter.exclude_route_id is None and adapter.exclude_spatial_block_id is None
                  and request.decay_model == "modified_s")
        if getattr(request, "assessment_rule", None) and request.decay_model == "modified_s":
            from ..prediction_v3_4.planning_v1 import review_pair
            full, model = review_pair(adapter, panel, request)
            frame = full.loc[full.horizon.le(knots)]
        elif shared:
            with adapter._regional_read():
                source = adapter.manager.units(adapter.project_id, history=True)
            source = adapter._v34_eligible_panel(source)
            binding = dict(project_dir=adapter.manager.project_dir(adapter.project_id), project_id=adapter.project_id,
                           data_version=adapter.data_version, origin=origin)
            digest = _scope_digest(source, origin)
            cached = load_cached_forecast(**binding)
            if cached is not None and cached.metadata.get("scope") == digest:
                full, model = cached.long_term, cached.metadata["long"][0]
            else:
                # Planning is read-only. A cold plan uses the same five-knot fit,
                # held locally until the forecasting tool publishes a dual cache.
                key = (adapter.project_id, adapter.data_version, origin, digest)
                local = getattr(adapter, "_natural_cache", None)
                if local is None or local[0] != key:
                    pairs, current, _ = build_causal_regional_panel(source, origin=origin)
                    if current.empty:
                        return {}, None
                    fit = fit_and_predict_long_term(pairs, current, origin=origin, horizon_years=5)
                    local = adapter._natural_cache = (key, fit.forecasts, fit.selected_model)
                _, full, model = local
            frame = full.loc[full.horizon.le(knots)]
        else:
            pairs, current, _ = build_causal_regional_panel(panel, origin=origin)
            if current.empty:
                return {}, None
            fit = fit_and_predict_long_term(pairs, current, origin=origin, horizon_years=knots,
                                            prefer_exponential=request.decay_model == "exponential")
            frame, model = fit.forecasts, fit.selected_model
        if (not frame.as_of_year.eq(origin).all() or frame.trained_through.gt(origin).any()
                or not frame.target_year.eq(frame.horizon + origin).all()
                or frame.duplicated(["segment_id", "horizon"]).any()):
            raise ValueError("地区自然预测路径的单元或年份不一致。")
        columns = [k for k in ("pci_standard", "rqi", "rdi", "sri", "pbi", "pwi") if k in frame]
        for sid, values in frame.sort_values("horizon").groupby("segment_id", sort=False):
            paths[sid] = {k: values[k].tolist() for k in columns if values[k].notna().any()}
        return paths, model

    if adapter.forecast_version == "v3_3":
        from ..prediction_v3_3.model_selector import regional_forecast
        # Preserve survey identity across lanes, districts, and score versions.
        history = panel.rename(columns={"direction_code": "direction", "lane_code": "lane"})
        if "management_unit" in history:
            history = history.assign(section=history.management_unit)
        model = None
        for key in ("pci", "rqi", "rdi", "sri"):
            field = "pci_standard_t" if key == "pci" else key + "_t"
            if field not in history:
                continue
            selection, curves = regional_forecast(history.assign(value=history[field]), metric=key.upper(),
                                                   origin=origin, horizon_years=knots,
                                                   prefer_exponential=request.decay_model == "exponential")
            if key == "pci":
                model = selection["selected_model"]
            for sid, years in curves.items():
                paths.setdefault(sid, {})[key] = [y[key] for y in years]
        return paths, model

    # The legacy regional forecaster reads its own panel. It cannot bind a
    # withheld route or block, so never invoke it under a holdout.
    if adapter.exclude_route_id is not None or adapter.exclude_spatial_block_id is not None:
        return {}, None
    options = {"decay_model": "exponential"} if request.decay_model == "exponential" else {}
    curves, model, _ = adapter._workspace_curves(origin, knots, options)
    return {sid: {"pci": [y["pci"] for y in years]} for sid, years in curves.items()}, model


def decision_metrics(result, req, args):
    """Keep native schedule rows locally, plus the funded-row aliases used by V6."""
    rows = result.unit_schedule
    forecast = {}
    evidence = getattr(req, "forecast_evidence", None) or {}
    if evidence.get("forecast_release_version") == "v3_6":
        forecast = {k: v for k, v in evidence.items() if k.startswith("forecast_")}
        result.metadata.update(forecast, forecast_evidence=evidence)
        for row in rows:
            nodes = req.forecast_nodes.get(row["segment_id"])
            if nodes is None:
                continue
            row["forecast_annual"] = nodes["annual"]
            for point, node in zip(row["yearly"], nodes["yearly"], strict=True):
                point.update(node)
    for row in rows:
        year = row["scheduled_year"]
        demand = next((y for y in row["yearly"] if y["demand_class"] in (
            "预防性养护", "结构性修复", "安全专项复核")), None)
        row.update(route=row["route_id"], section=row["management_unit"], year=year,
                   method_id=row["scheduled_method_id"], method=row["scheduled_method_name"] if year else None,
                   status="拟安排" if year else "待核" if row["excluded_reason"] else "储备" if demand else "监测",
                   allocated_yuan=row["total_spend_yuan"], total_cost_yuan=row["total_spend_yuan"],
                   demand_year=demand["year"] if demand else None,
                   category=demand["demand_class"] if demand else None,
                   end_pqi=row["yearly"][-1]["post_pqi"], end_mqi=row["yearly"][-1]["post_mqi"])
    for t, year in enumerate(result.yearly_panel):
        preventive = round(fsum(r["yearly"][t]["spend_yuan"] for r in rows
                                if r["yearly"][t]["action_category"] == "preventive"),2)
        year.update(cap_yuan=req.annual_caps_yuan[t],
                    target_met={"pass": True, "fail": False, "undetermined": None}[year["kpi_status"]],
                    preventive_cost_yuan=preventive, rehab_cost_yuan=round(year["spend_yuan"]-preventive, 2))
    from .engineering_summary import cost_breakdown, plan_overview
    from ..decision_v4_1.assessment_v1 import route_watch
    metadata = result.metadata
    last = metadata["extrapolated_after_horizon"]
    totals = result.admin_summary["grand_total"]
    unfunded = [r for r in rows if r["demand_year"] is not None and r["year"] is None]
    effective = req.total_budget_yuan
    if None not in req.annual_caps_yuan:
        available = round(fsum(req.annual_caps_yuan), 2)
        effective = min(available, effective) if effective is not None else available
    return dict(
        decision_version="v4_1", policy_mode=req.mode, strategy=args.get("strategy") or req.mode,
        plan_level="L2" if result.scheduled_sections and not any(
            r["scheduled_year"] and (r.get("grade_source") == INFERRED_GRADE_SOURCE or not r["l2_verified"])
            for r in rows
        ) else "L1", metric="PQI", decay_model=req.decay_model,
        origin=req.as_of_year, as_of_year=req.as_of_year, years=result.years,
        horizon_years=req.horizon_years, library_years=req.horizon_years,
        solver_status=result.solver_status, mip_gap=result.mip_gap, forecast_backed=True,
        **(forecast or {"forecast_model": metadata["forecast_model"]}),
        extrapolated_after_year=req.as_of_year+last if last else None,
        total_segments=len(rows), quality_blocked_excluded=metadata.get("quarantined_units"),
        non_asphalt_excluded=metadata.get("cement_isolated_units"), scheduled_units=totals["treated_units"],
        **{k: metadata.get(k) for k in ("cement_isolated_units", "special_structure_units", "quarantined_units",
                                       "safety_review_units", "safety_status_counts")},
        **{k: metadata.get(k) for k in ("project_managed_km", "project_lane_km", "managed_length_basis",
          "route_code_count", "management_section_count", "route_mapping", "discount_rate", "discount_convention",
          "present_value_yuan", "nominal_yuan", "setup_yuan", "verification_required_units")},
        route_summary=plan_overview(rows), cost_breakdown=cost_breakdown(rows),
        area_m2=round(fsum(r["area_m2"] * len(r.get("interventions") or [r]) for r in rows if r["scheduled_year"]),4),
        scoped_lane_km=round(fsum(r["length_m"] for r in rows) / 1000, 6),
        demand_km=round(fsum(r["length_m"] for r in rows if r["demand_year"] is not None) / 1000, 6),
        unfunded_units=len(unfunded), unfunded_km=round(fsum(r["length_m"] for r in unfunded) / 1000, 6),
        evaluated_km=round(result.yearly_panel[-1]["evaluated_m"] / 1000, 6),
        scheduled_sections=result.scheduled_sections, demand_count=sum(r["demand_year"] is not None for r in rows),
        monitored_count=sum(r["status"] == "监测" for r in rows),
        unmet_safety_recheck_count=sum(bool(r.get("safety_review_required", r.get("safety_recheck")))
                                       and not r["scheduled_year"] for r in rows),
        preventive_km=totals["preventive_km"], rehab_km=totals["rehab_km"], total_treated_km=result.total_treated_km,
        preventive_cost_yuan=round(fsum(r["preventive_spend_yuan"] for r in rows), 2),
        rehab_cost_yuan=round(fsum(r["rehab_spend_yuan"] for r in rows), 2),
        total_cost_yuan=result.total_spend_yuan, spend_yuan=result.total_spend_yuan,
        requested_budget_yuan=args.get("total_budget_yuan", args.get("budget_yuan")),
        total_budget_yuan=req.total_budget_yuan, budget_yuan=req.total_budget_yuan, effective_budget_yuan=effective,
        annual_caps_yuan=list(req.annual_caps_yuan), include_ancillary_cost=req.include_ancillary_cost,
        budget_source=req.budget_source, annual_cap_sources=list(req.annual_cap_sources),
        annual_budget_yuan=req.annual_caps_yuan[0] if len(set(req.annual_caps_yuan)) == 1 else None,
        target_good_rate=req.target_rate_pct, target_pqi=req.target_mean_pqi,
        rate_cutoff=metadata.get("assessment",{}).get("cutoff",args.get("rate_cutoff")), funding_basis=req.funding_basis,
        **({"assessment_rule": metadata["assessment"]["rule"], "route_watch": route_watch(metadata["assessment"])}
           if "assessment" in metadata else {}),
        gradient_pqi_cutoff=req.gradient_pqi_cutoff,
        **{k: metadata.get(k) for k in ("funding_status", "minimum_required_yuan", "funding_constraints",
                                       "funding_lower_bound_yuan", "funding_gap_yuan")},
        yearly_panel=result.yearly_panel, admin_summary=result.admin_summary,
        group_assessments=result.group_assessments, template_metadata=metadata,
        **{k: metadata[k] for k in ("advisory_only", "is_reference_cost_only", "not_causal_lift",
                                    "not_administrative_approval", "normative_review_status", "knowledge_kind")})


def template_from_artifact(rows, metrics):
    """Rehydrate a sealed run without reopening the project or recomputing its plan."""
    if metrics.get("decision_version") != "v4_1":
        return build_template_library(rows=rows, metrics=metrics)
    m = metrics
    result = RollingPlanResult(
        as_of_year=m["as_of_year"], horizon_years=m["horizon_years"], years=m["years"],
        mode=m["policy_mode"], decay_model=m["decay_model"], post_decay_mode=m["template_metadata"]["post_decay_mode"],
        solver_status=m["solver_status"], mip_gap=m["mip_gap"],
        total_budget_yuan=m.get("total_budget_yuan", m["effective_budget_yuan"]),
        total_spend_yuan=m["spend_yuan"], total_treated_km=m["total_treated_km"],
        scheduled_sections=m["scheduled_sections"], yearly_panel=m["yearly_panel"],
        group_assessments=m["group_assessments"], admin_summary=m["admin_summary"], unit_schedule=rows,
        metadata=m["template_metadata"])
    return build_template_library(result=result)

