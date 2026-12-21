"""One ordered registry for MCP discovery, native chat and in-process execution."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from .context_manager import bounded_receipt
from .domain_adapter import DomainResult
from .feature_flags import FeatureFlags
from .guardrails import KNOWLEDGE_TIERS, failure, knowledge_matches, schema_error
from .project_memory import MemoryProposal, MemoryQuery, ProjectMemoryStore, Year, check_ingress
from .schemas import (SPATIAL, ArtifactID, Filters, PlanFilters, ScopeBinding, Strict, Text, ToolReceipt, ToolSpec,
                      canonical, IssueItem, ProvenanceRef)
from .skills import SkillLoader
from .transport import _PRIVATE_FIELDS, receipt_fields, sanitize_receipt_for_egress

Money = Annotated[float, Field(ge=0)]
Index = Annotated[int, Field(ge=0)]


class Scoped(Strict):
    scope: Filters = Field(default_factory=Filters)


class Paged(Strict):
    offset: Index = 0
    limit: int = Field(15, ge=1, le=15)


class Measured(Scoped, Paged):
    min_value: float | None = None
    max_value: float | None = None
    group_by: list[Literal["route", "section", "direction", "lane", "year", "segment_id", "state"]] = []

    @model_validator(mode="after")
    def bounds(self):
        if self.min_value is not None and self.max_value is not None and self.min_value > self.max_value:
            raise ValueError("指标上下限颠倒")
        return self


class Trace(Strict):
    fact_id: Text | None = None
    row_key: Text | None = None
    fact_ids: list[Text] | None = Field(None, min_length=1, max_length=50)
    row_keys: list[Text] | None = Field(None, min_length=1, max_length=50)
    artifact_id: ArtifactID | None = None
    row_indices: list[Index] | None = Field(None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def locator(self):
        if (sum(map(bool, (self.fact_id, self.row_key, self.fact_ids, self.row_keys, self.artifact_id))) != 1
                or bool(self.artifact_id) != bool(self.row_indices)):
            raise ValueError("指定一种来源，成果行号从 0 起算")
        return self


class Readiness(Scoped):
    budget_yuan: Money | None = None


class Screening(Scoped):
    treatment_id: Text | None = Field(None, description="工法编码，如 TRT_MICRO_SURFACING")
    voi_budget_yuan: Money | None = None


class Normative(Strict):
    query: Text
    top_k: int = Field(3, ge=1, le=15)
    standard_code: Text | None = None
    treatment_id: Text | None = Field(None, description="工法编码，如 TRT_MICRO_SURFACING")
    as_of_year: Year | None = None
    include_rules: bool = True
    expand_edges: bool = True
    expand_neighbors: bool = False


class ProjectDocuments(Strict):
    query: str = Field("", max_length=160)
    kind: Literal["climate", "traffic", "maintenance", "inspection", "standard", "planning", "other"] | None = None
    route: Text | None = None
    as_of_year: Year | None = None
    include_unknown_availability: bool = False
    list_only: bool = False
    top_k: int = Field(5, ge=1, le=15)


class HistoricalCases(Strict):
    treatment_id: Text | None = Field(None, description="工法编码，如 TRT_MICRO_SURFACING")
    pavement_type: Literal["asphalt", "cement", "unknown"] = "asphalt"
    structure_category: Text | None = None
    pre_pci_min: float | None = Field(None, ge=0, le=100)
    pre_pci_max: float | None = Field(None, ge=0, le=100)
    case_level: Literal["parent_corridor_case", "unit_subcase", "all"] = "parent_corridor_case"
    as_of_year: Year | None = None
    exclude_route_id: Text | None = None
    exclude_spatial_block_id: Text | None = None
    include_lower_grade: bool = False
    top_k: int = Field(5, ge=1, le=15)

    @model_validator(mode="after")
    def bounds(self):
        if self.pre_pci_min is not None and self.pre_pci_max is not None and self.pre_pci_min > self.pre_pci_max:
            raise ValueError("PCI 上下限颠倒")
        return self


class Forecast(Scoped):
    horizon_years: int = Field(5, ge=1, le=5)
    decay_model: Literal["markov", "modified_s", "exponential", "piecewise"] | None = None


class Plan(Scoped):
    scope: PlanFilters = Field(default_factory=PlanFilters)
    library_years: Literal[1, 5] | None = None
    budget_yuan: Money | None = None
    strategy: Literal["quality", "performance", "economy", "low_carbon", "net_benefit", "service"] | None = None

    @field_validator("library_years", mode="before")
    @classmethod
    def integer_years(cls, value):
        # Literal[1] alone also accepts True and 1.0 under Python equality.
        if value is not None and type(value) is not int:
            raise ValueError("规划年限须为整数")
        return value


class Comparison(Strict):
    artifact_ids: list[ArtifactID] = Field(min_length=2, max_length=12)
    sensitivity_parameter: Text = "budget_yuan"


class Inspect(Paged):
    artifact_id: ArtifactID
    filters: dict[Text, Text | float | int | bool | None] = Field(default_factory=dict, max_length=4)
    sort_by: Text | None = None
    descending: bool = False
    row_char_offset: Index | None = None
    field_offset: Index | None = None


class LoadSkill(Strict):
    skill_id: Text
    reference: Text | None = None


# Insertion order is part of the prompt cache contract.
_REGISTRY = {
    "inspect_project_inventory": (Scoped, "inventory", "盘点原表、版本、覆盖与缺项", "规划判断或预测", {}),
    "query_measured_records": (Measured, "measured_query", "筛选原实测、分组或分页", "预测或核验原格",
                               {"scope": {"year": 2025, "metric": "PCI"}, "max_value": 80}),
    "trace_source_cells": (Trace, "cell_trace", "原行原格核验，最多50条，行索引从0开始", "全表统计或规范/资料/案例/记忆等非实测成果",
                           {"artifact_id": "art_0123456789abcdef", "row_indices": [0]}),
    "assess_planning_readiness": (Readiness, "readiness", "检查同址年对和计价缺口", "交付预测或方案", {}),
    "screen_treatments_and_voi": (Screening, "screening", "分层筛查工法和补测优先级", "养护资金分配",
                                  {"voi_budget_yuan": 10000}),
    "lookup_normative_clauses": (Normative, "normative_refs", "检索已审核条款锚点、规则卡与人工边（外发回执仅含结构化字段，无需再查正文或原格）", "推定现场满足条件",
                                 {"query": "微表处", "top_k": 3}),
    "run_performance_forecast": (Forecast, "forecast", "按起报年实际计算逐段逐年标准PCI及未算原因", "打开已有表",
                                 {"scope": {"as_of_year": 2025}, "horizon_years": 5}),
    "generate_maintenance_plan": (Plan, "plan", "按约束试排候选库及连续段，缺项保留L1", "写入项目库或审批",
                                  {"library_years": 5, "budget_yuan": 100000}),
    "compare_scenarios_and_sensitivity": (Comparison, "comparison", "比较同范围已有结果及差分敏感度", "新建方案",
                                          {"artifact_ids": ["art_0123456789abcdef", "art_fedcba9876543210"]}),
    "inspect_artifact": (Inspect, None, "按ID查看、筛选和排序已有明细（field_offset仅用于screening/plan/forecast或带规则卡条款分页）", "重算或改变原表",
                         {"artifact_id": "art_0123456789abcdef", "offset": 0, "limit": 10}),
    "load_skill": (LoadSkill, None, "按需读取技能正文或指定参考文件", "查工程事实",
                   {"skill_id": "data_inventory_audit"}),
    "search_project_documents": (ProjectDocuments, "project_documents", "查本项目补充资料目录或段落（已自动排除撤回与跨项目资料；默认仅含可用期已知资料，仅需单列待核线索时设include_unknown_availability=true）",
                                 "认定国家规范或更改预算", {"query": "车辙", "kind": "inspection"}),
    "search_historical_cases": (HistoricalCases, "historical_cases", "按条件统计全队列分布并附代表案例（top_k仅限代表案例条数，不影响全队列统计）",
                                "推断因果效果或规范适用性", {"as_of_year": 2024, "case_level": "all"}),
    "search_project_memory": (MemoryQuery, "project_memory", "核对已确认前提、草稿、冲突及版本预警",
                              "查询原始实测或签发", {"kind": "annual_budget_cap"}),
    "propose_project_memory": (MemoryProposal, "project_memory", "仅提出待人工确认的项目记忆草稿",
                               "确认前提、修改工程库或审批", {"kind": "engineering_note",
                               "payload": {"topic": "调查", "note": "复测排水"}}),
}


def export_mcp_tools(flags=None):
    flags = flags or FeatureFlags()
    output = ToolReceipt.model_json_schema()
    return [ToolSpec(name=name, description=f"when_to_use {use}。when_not_to_use {avoid}。example {canonical(example)}",
                     inputSchema=model.model_json_schema(), outputSchema=output,
                     annotations={"readOnlyHint": name != "propose_project_memory",
                                  "idempotentHint": name != "propose_project_memory",
                                  "destructiveHint": False, "openWorldHint": False}).model_dump(mode="json")
            for name, (model, _, use, avoid, example) in _REGISTRY.items() if flags.tool_enabled(name)]


def export_openai_tools(flags=None):
    return [dict(type="function", function=dict(name=t["name"], description=t["description"],
                                                parameters=t["inputSchema"])) for t in export_mcp_tools(flags)]


class ToolRegistry:
    def __init__(self, adapter, store, session_id, *, skills=None, flags=None):
        self.adapter, self.store, self.session_id = adapter, store, session_id
        adapter.check_output(store.path)
        self.skills = skills or SkillLoader()
        self.flags = flags or FeatureFlags()
        self.backend = adapter.backend
        self.binding = {k: getattr(adapter, k) for k in ("project_id", "data_version", "parameter_version")}
        self.memory = (ProjectMemoryStore(store.path.parent, backend=self.backend, artifacts=store, **self.binding)
                       if self.flags.enable_project_memory else None)

    def _knowledge(self, name, params, active, turn):
        self.adapter._check_binding()
        if name == "propose_project_memory":
            for aid in params.get("source_artifact_ids", []):
                self.validate_knowledge(self._meta(aid), active)
            if not params.get("scope_summary"):
                params["scope_summary"] = {k: v for k, v in active.summary().items() if k in SPATIAL}
            event = self.memory.propose_project_memory(source_session_id=self.session_id, source_turn=turn, **params)
            metrics = self.memory.state()._summary(active.summary(), active.as_of_year or active.year)[0]
            metrics["as_of_year"] = active.as_of_year or active.year
            return DomainResult([self.memory.view(event)], metrics, knowledge_kind="project_memory")
        cutoff = active.as_of_year or active.year
        if cutoff is not None:
            params["as_of_year"] = min(params.get("as_of_year", cutoff), cutoff)
        if name == "search_project_memory":
            return self.memory.search_project_memory(scope=active.summary(), **params)
        return self.adapter.execute(name, params, active.summary(), flags=self.flags)

    def _meta(self, aid):
        meta = self.store.meta(self.session_id, aid)
        if meta.backend not in (None, self.backend) or any(getattr(meta, k) != v for k, v in self.binding.items()):
            raise ValueError("禁止跨项目或跨版本引用成果")
        return meta

    def validate_knowledge(self, meta, active):
        """Sealed rows are retained for audit even after the host withdraws their authority."""
        if meta.artifact_kind not in KNOWLEDGE_TIERS:
            return
        if not self.flags.tool_enabled(meta.tool_name) or not knowledge_matches(meta, active):
            raise ValueError("知识成果与本轮范围或截止年不符，请按当前范围重新检索")
        if meta.artifact_kind == "project_documents":
            from .knowledge_index import _materials
            self.adapter._check_binding()
            live = {item["id"] for item, _ in _materials(self.adapter.materials_project_dir(), True)}
            if any(row["doc_id"] not in live for row in self.store.read(self.session_id, meta.artifact_id)):
                raise ValueError("项目资料已撤回或不可用，请重新检索当前资料")
        if meta.artifact_kind == "project_memory" and (
                not self.memory or meta.key_metrics.get("knowledge_version") != self.memory.state().knowledge_version):
            raise ValueError("项目记忆版本已变化，请重新核对当前前提")

    def _compare(self, ids, parameter):
        metas = [self._meta(aid) for aid in ids]
        if any(m.artifact_kind in KNOWLEDGE_TIERS for m in metas):
            raise ValueError("辅助证据不能作为工程计算情景")
        controls = {"strategy", "horizon_years", "metric", "decay_model", "model", "algorithm",
                    "budget_yuan", "voi_budget_yuan", "weight_regime", "cost_basis", "treatment_id"}
        def fixed(m):
            if m.artifact_kind in {"plan", "forecast", "screening"}:
                return m.artifact_kind, canonical(ScopeBinding(**m.scope_summary).commission())
            return m.artifact_kind, canonical({k: v for k, v in m.scope_summary.items() if k not in controls})

        def effective(m):
            metrics = m.scope_summary | m.key_metrics
            metrics["budget_yuan"] = metrics.get("effective_budget_yuan", metrics.get("budget_yuan"))
            if "horizon_years" not in m.key_metrics and "library_years" in metrics:
                metrics["horizon_years"] = metrics.get("effective_years", metrics["library_years"])
            return {k: metrics.get(k) for k in controls}

        if len(set(ids)) != len(ids) or len({fixed(m) for m in metas}) != 1:
            raise ValueError("请提供同类型、同范围的不同成果")
        for aid in ids:
            self.store.read(self.session_id, aid)
        # Secant slopes at fixed data version and scope. Never extrapolate an unobserved scenario.
        base = metas[0].key_metrics
        constraints = effective(metas[0])
        parameter = {"library_years": "horizon_years", "effective_budget_yuan": "budget_yuan"}.get(parameter, parameter)
        rows = []
        for m in metas[1:]:
            metrics = m.key_metrics
            delta = {k: metrics[k] - v for k, v in base.items()
                     if type(v) in (float, int) and type(metrics.get(k)) in (float, int)}
            alternative = effective(m)
            changed = sorted(k for k in controls if alternative[k] != constraints[k])
            x0, x1 = constraints.get(parameter), alternative.get(parameter)
            dx = x1 - x0 if all(type(x) in (float, int) for x in (x0, x1)) else None
            unavailable = any(v.get("selected_available") is False for v in (base, metrics))
            if unavailable:
                delta.pop("spend_yuan", None)
            slopes = ({k: v / dx for k, v in delta.items() if k not in controls and k not in {
                "library_years", "total_yuan", "requested_budget_yuan", "effective_budget_yuan", "requested_horizon"}}
                      if not unavailable and changed == [parameter] and dx else {})
            note = ("方案不可用，不能计算敏感性" if unavailable else "多因素同时变化，仅列情景差值"
                    if len(changed) > 1 else "" if slopes else "缺少单一数值约束的有效变化")
            rows.append(dict(baseline=ids[0], alternative=m.artifact_id, delta=delta,
                             sensitivity=slopes, parameter=parameter, delta_parameter=dx,
                             changed_constraints=changed, note=note))
        return DomainResult(rows, {"scenario_count": len(ids)}, "complete" if all(
            r["sensitivity"] for r in rows) else "partial", "scenario_comparison"), ScopeBinding(**metas[0].scope_summary)

    def call(self, name, args, *, turn=1, scope=None, position=0):
        if name not in _REGISTRY:
            return failure(name, "unknown_tool", "工具未注册")
        if not self.flags.tool_enabled(name):
            return failure(name, "disabled", "本会话未启用该工具")
        model, kind, *_ = _REGISTRY[name]
        try:
            if name == "propose_project_memory":
                check_ingress(args)
            parsed = model.model_validate(args)
            params = parsed.model_dump(exclude_none=True)
            active = scope if isinstance(scope, ScopeBinding) else ScopeBinding(**(scope or {}))
            if isinstance(parsed, Scoped):
                prior_strategy = active.strategy
                if not isinstance(parsed, Plan) and active.strategy:
                    # Planning objectives do not become observation columns on the next turn.
                    active = active.merge(metric="PCI", strategy=None, budget_yuan=None)
                active = active.merge(parsed.scope.model_dump(exclude_unset=True), decay_model=None)
                params.pop("scope")
                if kind in {"forecast", "plan", "screening", "readiness"} and not (active.year or active.as_of_year):
                    active = active.merge(as_of_year=self.adapter.latest_year)
            if isinstance(parsed, Forecast):
                active = active.merge(horizon_years=parsed.horizon_years)
            if isinstance(parsed, Plan):
                years = parsed.library_years or (active.horizon_years if prior_strategy and active.horizon_years in (1, 5) else 5)
                params["library_years"] = years
                if not parsed.strategy and prior_strategy and prior_strategy not in {"condition_ranking", "mandatory_preempt"}:
                    params["strategy"] = prior_strategy
                active = active.merge(horizon_years=years)
                if parsed.scope.metric or active.metric not in {"PCI", "net_benefit_m2"}:
                    params["metric"] = active.metric
            if isinstance(parsed, LoadSkill):
                text = self.skills.load(**params)
                return ToolReceipt(ok=True, tool_name=name, summary=parsed.skill_id, status="complete",
                                   metrics=params, preview=[{"text": text}])
            offset, limit = params.pop("offset", 0), params.pop("limit", 15)
            options = {}
            row_char_offset = None
            field_offset = None
            if isinstance(parsed, Inspect):
                meta = self._meta(params.pop("artifact_id"))
                self.validate_knowledge(meta, active)
                row_char_offset = params.pop("row_char_offset", None)
                field_offset = params.pop("field_offset", None)
                if field_offset is not None and row_char_offset is not None:
                    raise ValueError("请选择一种行内分页方式")
                requested_fields = set(parsed.filters) | ({parsed.sort_by} if parsed.sort_by else set())
                if requested_fields:
                    probe = ToolReceipt(ok=True, tool_name=meta.tool_name, artifact_kind=meta.artifact_kind,
                                        status="complete", summary="", metrics=meta.key_metrics)
                    public_preview = set(receipt_fields(probe)[1]) - {"_omitted_fields", "field_slice"}
                    blocked_private = (_PRIVATE_FIELDS | {
                        "route_id", "route_display_name", "start_stake_m", "end_stake_m", "filename",
                        "local_locator", "summary_text", "text", "table_footnotes", "contextual_prefix",
                        "footnote_locators", "primary_source_locator", "primary_source_record_id",
                        "source_record_ids_json", "source_case_id",
                    })
                    if any(k.casefold() in blocked_private for k in requested_fields) or (
                            (meta.artifact_kind in KNOWLEDGE_TIERS or meta.artifact_kind == "cell_trace")
                            and not requested_fields <= public_preview):
                        return failure(name, "private_field_forbidden", "禁止按受控或未公开字段筛选或排序")
                options = {k: v for k, v in params.items() if v}
                rows, total = self.store.page(self.session_id, meta.artifact_id, offset=offset,
                                              limit=limit, indexed=True, **options)
                issues = []
            else:
                if isinstance(parsed, Comparison):
                    result, active = self._compare(parsed.artifact_ids, parsed.sensitivity_parameter)
                else:
                    if isinstance(parsed, Trace) and parsed.artifact_id:
                        target = self._meta(parsed.artifact_id)
                        active = ScopeBinding(**target.scope_summary)
                        original = self.store.read(self.session_id, parsed.artifact_id)
                        if max(parsed.row_indices) >= len(original):
                            raise ValueError("成果行索引超界")
                        selected = [original[i] for i in parsed.row_indices]
                        ids = {}
                        indicators = {}
                        for row in selected:
                            for metric, info in row.get("indicator_sources", {}).items():
                                indicators.setdefault(metric, {}).update(dict.fromkeys(info["fact_ids"]))
                            keys = row.get("fact_ids") or [row.get("fact_id")]
                            if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
                                raise ValueError("所选行没有可核验的实测事实 ID")
                            ids.update(dict.fromkeys(keys))
                            if len(ids) > 50:
                                raise ValueError("分组展开后超过 50 条事实，请缩小所选行范围")
                        if sum(map(len, indicators.values())) > 50:
                            raise ValueError("各指标展开后原格超过 50 条")
                        params = ({"indicator_facts": {k: list(v) for k, v in indicators.items()}}
                                  if indicators else {"fact_ids": list(ids)})
                    if self.adapter.backend != self.backend or any(getattr(self.adapter, k) != v for k, v in self.binding.items()):
                        raise ValueError("项目绑定已改变")
                    if isinstance(parsed, (Normative, ProjectDocuments, HistoricalCases, MemoryQuery, MemoryProposal)):
                        result = self._knowledge(name, params, active, turn)
                    else:
                        result = self.adapter.execute(name, params, active.summary())
                metrics = result.metrics
                if isinstance(parsed, Plan):
                    active = active.merge(**{k: metrics[k] for k in ("horizon_years", "metric", "strategy", "budget_yuan")})
                    if self.memory and metrics.get("selected_available") is not False:
                        checks = self.memory.state().check_plan_against_memory(
                            dict(scope=active.summary(), allocations=result.rows))
                        guidance = {"budget_exceeded": "方案支出超过已确认的项目预算，请复核。",
                                    "rejected_treatment": "拟安排工法与已确认的项目否决记录冲突，请复核。"}
                        result.issues.extend(dict(code=code, message=guidance[code])
                                             for code in sorted({r["code"] for r in checks}))
                if isinstance(parsed, Forecast):
                    active = active.merge(decay_model=metrics["decay_model"])
                issues = [IssueItem.model_validate(i) for i in result.issues]
                meta = self.store.put(self.session_id, turn=turn, position=position, tool_name=name,
                                      artifact_kind=kind, status=result.status, knowledge_kind=result.knowledge_kind,
                                      scope=active, rows=result.rows, metrics=metrics, backend=self.backend, **self.binding)
                rows, total = result.rows[offset:offset + limit], len(result.rows)
            provenance = []
            if meta.artifact_kind == "cell_trace":
                provenance = [ProvenanceRef(**{k: v for k, v in rows[0].items()
                                               if k in ProvenanceRef.model_fields})] if rows else []
            receipt = ToolReceipt(ok=True, tool_name=name, artifact_id=meta.artifact_id,
                                  artifact_kind=meta.artifact_kind, status=meta.status,
                                  summary=f"{meta.artifact_kind} · {total} 行 · {meta.status}",
                                  metrics=meta.key_metrics, preview=rows, issues=issues, provenance=provenance)
            if meta.artifact_kind in {"screening", "plan"} or (
                    meta.artifact_kind == "measured_query" and meta.key_metrics.get("group_by")):
                receipt = sanitize_receipt_for_egress(receipt)
            return bounded_receipt(receipt, total=total, offset=offset, limit=limit, options=options,
                                   row_char_offset=row_char_offset, field_offset=field_offset)
        except ValidationError as exc:
            return schema_error(name, exc)
        except (ValueError, OSError, KeyError, ArithmeticError) as exc:
            if str(exc) == "privacy_rejected":
                return failure(name, "privacy_rejected", "拒绝保存敏感内容或原始测量表。")
            message = str(exc) if isinstance(exc, ValueError) else "项目或成果读取失败"
            return failure(name, "tool_error", message, retryable=True)
