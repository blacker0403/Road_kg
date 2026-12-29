"""One ordered registry for MCP discovery, native chat and in-process execution."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Annotated, Literal, get_args

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from .async_jobs import ACTIVE, AsyncJobManager, JobOptions, job_lineage, validate_job_artifact
from .context_manager import bounded_receipt
from .domain_adapter import DomainResult
from .event_bus import EventBus, thread_key
from .feature_flags import FeatureFlags
from .guardrails import (Delivery, KNOWLEDGE_ERRORS, KNOWLEDGE_TIERS, failure, inventory_matches, knowledge_matches,
                         measured_matches, observation_metrics, plan_input_failure, schema_error, supports_delivery,
                         valid_read_basis)
from .hitl_queue import Fallback, HitlKind, HitlQueue
from .project_memory import MemoryProposal, MemoryQuery, ProjectMemoryStore, Year, check_ingress
from .schemas import (ARTIFACT_REF, SPATIAL, TEMPLATE_CONSTRAINTS, ArtifactID, Filters, IssueItem, JobID,
                      PlanFilters as BasePlanFilters, ProvenanceRef, RequestID, ScopeBinding, Strict, Text,
                      ToolReceipt, ToolSpec, canonical)
from .skills import SkillLoader
from .reviewer_loop import ReviewerLoop, candidate_key
from .subagents import (REPORT_KINDS, GroupMode, Role, SubagentManager, SubagentResultPacket,
                        SubagentTaskSpec, TaskConstraints, VersionBinding, evidence_facts)
from .unified_project import runtime_stack_binding
from .transport import _PRIVATE_FIELDS, _private_delegation, receipt_fields, sanitize_receipt_for_egress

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


class ForecastV34(Scoped):
    """地区 v3.4 无养护自然衰减预测。首年含协变量 IPCW 纠偏与回升诊断，多年按大幅回升删失。"""
    horizon_years: int = Field(5, ge=1, le=5)
    decay_model: Literal["markov", "modified_s", "exponential"] | None = None
    allow_zero_shot_transfer: bool | None = None
    traffic_growth: Literal["baseline", "low", "medium", "high"] | None = None
    stress_test: bool | None = None
    ipcw: bool | None = None


class ForecastV36(ForecastV34):
    """统一选择器按数据条件确定模型，次年报告 PQI 双轨 80% 区间。"""
    horizon_years: int = Field(1, ge=1, le=5)
    # Keep inherited v3.4-only controls out of discovery and reject non-null overrides.
    decay_model: SkipJsonSchema[None] = None
    traffic_growth: SkipJsonSchema[None] = None
    stress_test: SkipJsonSchema[None] = None
    ipcw: SkipJsonSchema[None] = None


class ForecastV35(ForecastV34):
    """一年期三引擎，2–5 年沿用 v3.4 自然路径。"""
    horizon_years: int = Field(1, ge=1, le=5)
    decay_model: Literal["hybrid_f0", "b3_linear", "b4_lgbm", "markov", "modified_s", "exponential"] | None = None
    scenario_treatment: Literal["1cm超级微表", "1cm超粘磨耗层", "2cmHET-P", "就地热再生"] | None = None


class Plan(Scoped):
    decay_model: Literal["markov", "modified_s", "exponential", "piecewise"] | None = None
    scope: BasePlanFilters = Field(default_factory=BasePlanFilters)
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


class PlanV41(Plan):
    """Opt-in template planner. Keep the legacy Plan discovery schema immutable."""
    scope: Filters = Field(default_factory=Filters)
    library_years: int | None = Field(None, ge=1, le=30)
    # Host-only aliases keep the published tool contract and its prefix hash stable.
    total_budget_yuan: SkipJsonSchema[Money | None] = None
    annual_budget_yuan: Money | None = None
    annual_caps_yuan: SkipJsonSchema[list[Money | None] | None] = Field(None, min_length=1, max_length=30)
    include_ancillary_cost: SkipJsonSchema[bool] = False
    rate_cutoff: SkipJsonSchema[Literal[80, 90] | None] = None
    assessment_rule: SkipJsonSchema[Literal["gt_gt", "gt_ge", "ge_gt", "ge_ge"] | None] = None
    funding_basis: SkipJsonSchema[Literal["minimum", "capped"] | None] = None
    gradient_pqi_cutoff: SkipJsonSchema[float | None] = Field(None, ge=0, le=100)
    target_good_rate: float | None = Field(None, ge=0, le=100)
    target_pqi: float | None = Field(None, ge=0, le=100)
    policy_mode: Literal["target_inversion", "gradient_remediation", "unified_milp"] | None = None
    strategy: Literal["quality", "performance", "economy", "gradient_remediation",
                      "target_inversion", "unified_milp"] | None = None
    decay_model: Literal["modified_s", "exponential", "weibull_template"] | None = None

    @model_validator(mode="after")
    def budget_aliases(self):
        if ({"total_budget_yuan", "budget_yuan"} <= self.model_fields_set
                and self.total_budget_yuan != self.budget_yuan):
            raise ValueError("两个规划期总额不一致。")
        vector = self.annual_caps_yuan
        if vector is not None and self.library_years is not None and len(vector) > self.library_years:
            raise ValueError("分年上限超出规划期。")
        if vector is not None and self.annual_budget_yuan is not None and (
                any(v != self.annual_budget_yuan for v in vector)
                or self.library_years is not None and len(vector) != self.library_years):
            raise ValueError("统一年上限与分年上限不一致。")
        return self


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


class Branch(Strict):
    class PlanFilters(BasePlanFilters):
        horizon_years: int | None = Field(None, ge=1, le=30)
        budget_yuan: Money | None = None
        strategy: Text | None = None
        decay_model: Text | None = None

    role: Role
    goal: Text
    scope: PlanFilters = Field(default_factory=PlanFilters)
    input_artifact_ids: list[ArtifactID] = Field(default_factory=list, max_length=50)
    constraints: TaskConstraints = Field(default_factory=TaskConstraints)
    candidate_delivery: Delivery | None = None
    max_steps: int | None = Field(None, ge=1, le=5)
    max_tool_calls: int | None = Field(None, ge=1, le=12)
    timeout_seconds: float = Field(60, gt=0, le=3600)


class DelegateSubagent(Branch):
    role: Role | None = None
    goal: Text | None = None
    mode: GroupMode = "single"
    branches: list[Branch] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def shape(self):
        if self.mode == "single":
            if self.branches or not self.role or not self.goal:
                raise ValueError("单路须提供 role 和 goal")
        elif len(self.branches) < 2 or self.model_fields_set - {"mode", "branches"}:
            raise ValueError("并行委托仅传 mode 和 2–3 项 branches")
        return self


class Submit(JobOptions):
    scope: Filters = Field(default_factory=Filters)
    budget_yuan: Money | None = None
    horizon_years: int | None = Field(None, ge=1, le=5)


class Manage(Strict):
    action: Literal["status", "result", "cancel", "list"]
    job_id: JobID | None = None

    @model_validator(mode="after")
    def handle(self):
        if bool(self.job_id) == (self.action == "list"):
            raise ValueError("仅 list 无需 job_id")
        return self


class Confirmation(Strict):
    action: Literal["create", "status"] = "create"
    request_id: RequestID | None = None
    kind: HitlKind | None = None
    question: Text | None = None
    idempotency_key: Text | None = None
    options: list[Text] | None = Field(None, max_length=12)
    evidence_artifact_ids: list[ArtifactID] | None = Field(None, max_length=15)
    memory_event_id: str | None = Field(None, pattern=r"^mem_[0-9a-f]{32}$")
    ttl_seconds: int | None = Field(None, ge=1, le=31536000)
    fallback_policy: Fallback | None = None

    @model_validator(mode="after")
    def request_or_status(self):
        if self.action == "status":
            if not self.request_id or self.model_fields_set - {"action", "request_id"}:
                raise ValueError("查状态只需 request_id")
        elif not self.kind:
            raise ValueError("创建待核请求须指定 kind，可选值为 " + "、".join(get_args(HitlKind)))
        elif self.request_id or not (self.question and self.idempotency_key):
            raise ValueError("创建待核请求须指定 kind、question、idempotency_key")
        return self


# Insertion order is part of the prompt cache contract.
_REGISTRY = {
    "inspect_project_inventory": (Scoped, "inventory", "盘点原表、版本、覆盖与缺项，查看项目参数、预算和单价配置概览", "规划判断或预测", {}),
    "query_measured_records": (Measured, "measured_query", "筛选原实测、分组或分页", "预测或核验原格",
                               {"scope": {"year": 2025, "metric": "PCI"}, "max_value": 80}),
    "trace_source_cells": (Trace, "cell_trace", "原行原格核验，最多50条，行索引从0开始", "全表统计或规范/资料/案例/记忆等非实测成果",
                           {"artifact_id": "art_0123456789abcdef", "row_indices": [0]}),
    "assess_planning_readiness": (Readiness, "readiness", "检查同址年对和计价缺口，查看项目参数与预算概览", "交付预测或方案", {}),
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
    "submit_background_job": (Submit, "background_job", "提交后台计算，立即返回 job_id，回执仅表明受理",
                              "宣称结果已交付或轮询", {"job_type": "full_forecast"}),
    "manage_background_job": (Manage, "background_job", "按 job_id 查状态、取回或取消，list 列作业。交付须取回当前成果",
                              "提交新任务", {"action": "list"}),
    "request_human_confirmation": (Confirmation, "hitl_request", "创建 pending 人工确认卡或用 status 查决定。仅宿主可决定",
                                   "自行批准或补参", {"kind": "confirm_engineering_assumption",
                                   "question": "请核对工程假设", "idempotency_key": "review-1"}),
    "delegate_subagent": (DelegateSubagent, None, "单路传 role、goal。并行只传 mode 和 2–3 项 branches。"
                           "input_artifact_ids 仅填与本轮范围完全匹配的成果 ID，切换范围或年份时留空。"
                           'candidate_delivery 仅限 role="delivery_reviewer"。'
                           "省略 max_steps 和 max_tool_calls 使用默认预算。goal 只写当前核验目标，不引用前轮内部备注。返回密封报告",
                           "越权写入、嵌套派生或替代宿主权威决定", {"role": "evidence_auditor", "goal": "核对证据覆盖"}),
}


def _input_schema(name, model, flags):
    if model is Plan and flags.default_decision_version == "v4_1":
        return PlanV41.model_json_schema()
    if model is Forecast and flags.default_forecast_version == "v3_6":
        return ForecastV36.model_json_schema()
    if model is Forecast and flags.default_forecast_version == "v3_5":
        return ForecastV35.model_json_schema()
    if model is Forecast and flags.default_forecast_version == "v3_4":
        return ForecastV34.model_json_schema()
    if name != "delegate_subagent":
        return model.model_json_schema()
    schema = (model if flags.enable_parallel_subagents else Branch).model_json_schema()
    # A delegated reviewer shares the active planning horizon. Preserve both
    # five-year limits in the published legacy tool (including nested branches).
    if flags.default_decision_version != "v4_1":
        delivery = schema["$defs"]["Delivery"]["properties"]
        delivery["decay_model"]["anyOf"][0]["enum"].remove("weibull_template")
        for key in TEMPLATE_CONSTRAINTS:
            del delivery[key]
        for key in ("Delivery", "PlanFilters"):
            field = schema["$defs"][key]["properties"]["horizon_years"]
            field["anyOf"][0]["maximum"] = 5
    return schema


def _tool_description(name, use, avoid, example, flags):
    if name == "run_performance_forecast" and flags.default_forecast_version == "v3_6":
        use = "v3.6 自动选择 PCI/RQI/RDI/SRI/PBI/PQI 自然预测，次年 PQI 双轨区间，多年 TwoStage 或降级路径"
        avoid = "强制指定旧版衰减模型，或将复检区间用于优化"
        example = {"horizon_years": 1}
    if name == "run_performance_forecast" and flags.default_forecast_version == "v3_5":
        use = "一年期默认 Hybrid-F0，比较 B3 / B4，支持 PCI/RQI/RDI/SRI/PBI/PQI。多年沿用 v3.4"
        avoid = "将养护情景当作因果证明，或将部分 PQI 界限当作点预测"
        example = {"horizon_years": 1}
    if name == "run_performance_forecast" and flags.default_forecast_version == "v3_4":
        use = ("v3.4 逐段预测 PCI/RQI/RDI/SRI/PBI/PQI。默认省略 decay_model。地区配对充足时，"
               "1 年按协变量和 IPCW 预测无养护自然衰减，同时报告纠偏、回升候选与概率、往年习惯差和测量噪声。"
               "2–5 年按回升删失和 IPCW 纠偏标定修正 S 或 Markov。单年冷启动默认持平，内置路网沿用冻结快照")
        avoid = "打开已有表，或在默认自适应路由时擅自强填 decay_model=markov"
    return f"when_to_use {use}。when_not_to_use {avoid}。example {canonical(example)}"


def export_mcp_tools(flags=None):
    flags = flags or FeatureFlags()
    output = ToolReceipt.model_json_schema()
    return [ToolSpec(name=name, description=_tool_description(name, use, avoid, example, flags),
                     inputSchema=_input_schema(name, model, flags), outputSchema=output,
                     annotations={"readOnlyHint": name not in {"propose_project_memory", "request_human_confirmation"},
                                  "idempotentHint": name not in {"propose_project_memory", "submit_background_job"},
                                  "destructiveHint": False, "openWorldHint": False}).model_dump(mode="json")
            for name, (model, _, use, avoid, example) in _REGISTRY.items() if flags.tool_enabled(name)]


def _flatten_nullable(node):
    """Qwen's native parser needs a concrete type. Optional keys may still be omitted."""
    if isinstance(node, list):
        return [_flatten_nullable(item) for item in node]
    if not isinstance(node, dict):
        return node
    schema = {k: _flatten_nullable(v) for k, v in node.items() if k != "default" or v is not None}
    branches = schema.get("anyOf", ())
    if len(branches) == 2 and branches.count({"type": "null"}) == 1:
        del schema["anyOf"]
        return next(b for b in branches if b != {"type": "null"}) | schema
    strings = [b for b in branches if b != {"type": "null"}]
    if len(strings) >= 2 and all(b.get("type") == "string" and
            set(b) in ({"type", "enum"}, {"type", "const"}) for b in strings):
        values = [v for b in strings for v in (b["enum"] if "enum" in b else [b["const"]])]
        del schema["anyOf"]
        schema.update(type="string", enum=list(dict.fromkeys(values)))
    return schema


def export_openai_tools(flags=None):
    return [dict(type="function", function=dict(name=t["name"], description=t["description"],
                                                parameters=_flatten_nullable(t["inputSchema"]))) for t in export_mcp_tools(flags)]


class ToolRegistry:
    stack_profile = None
    _plan_controls = None
    _trial_totals = None
    _workbench_location = None
    _prior_plan = None

    def bind_plan_controls(self, controls, *, state=None, score_explicit=True):
        """Bind this workbench turn's explicit commission only. None ends the turn."""
        self._plan_controls = self._prior_plan = self._workbench_location = None
        self._trial_totals = None
        if controls is not None and self.flags.default_decision_version == "v4_1":
            from .planning_text import selection_patch
            location = {k: v for k, v in (controls.get("scope") or {}).items() if k in (*SPATIAL, "all_segments")}
            if location:
                selection = Filters.model_validate(location).model_dump(exclude_none=True)
                self._workbench_location = selection_patch(selection)
            self._trial_totals = controls.get("trial_totals")
            fields = {"library_years", "budget_yuan", "total_budget_yuan", "annual_budget_yuan",
                      "annual_caps_yuan", "include_ancillary_cost", "rate_cutoff", "funding_basis", "assessment_rule",
                      "target_good_rate", "target_pqi", "policy_mode", "gradient_pqi_cutoff"}
            explicit = {k: v for k, v in controls.items() if k in fields}
            self._plan_controls = PlanV41.model_validate(explicit).model_dump(exclude_unset=True)
            if state is not None and state.session_id == self.session_id:
                # Only the last committed, active plan can supply a previous trial.
                # Never infer an annual vector from a total or an interrupted call.
                current = state.scope_for("plan")
                for entry in reversed(state.artifact_ledger):
                    if entry.artifact_kind != "plan" or not entry.deliverable or entry.created_turn > state.turn:
                        continue
                    meta = self._meta(entry.artifact_id)
                    if (meta.tool_name == "generate_maintenance_plan" and meta.scope_digest == current.digest
                            and meta.key_metrics.get("decision_version") == "v4_1"):
                        self._prior_plan = current, meta.key_metrics
                        prior_rule = meta.key_metrics.get("assessment_rule")
                        update = self._plan_controls
                        if (not score_explicit and prior_rule and update.get("assessment_rule")
                                and update.get("rate_cutoff") == meta.key_metrics.get("rate_cutoff")):
                            score = prior_rule.split("_")[0]
                            update["assessment_rule"] = score + "_" + update["assessment_rule"].split("_")[1]
                        break

    def _commission_args(self, args):
        controls = self._plan_controls
        if not isinstance(args, dict):
            return args
        # Only a bound human commission can switch the versioned comparison.
        args = {k: v for k, v in args.items() if k != "assessment_rule"}
        if not controls:
            return args
        # An inferred model argument cannot invent a second budget constraint,
        # exchange the total and annual ceilings, or override an explicit zero.
        money = {"budget_yuan", "total_budget_yuan", "annual_budget_yuan", "annual_caps_yuan"}
        if self._prior_plan and not self._trial_totals:
            _, prior = self._prior_plan
            rule = prior.get("assessment_rule")
            if (rule and controls.get("assessment_rule") is None
                    and controls.get("policy_mode") in (None, "target_inversion")
                    and not money.intersection(controls) and controls.get("target_pqi") is None
                    and controls.get("rate_cutoff", prior.get("rate_cutoff")) == prior.get("rate_cutoff")):
                # A new explicit inclusive rate replaces only the rate operator.
                if controls.get("target_good_rate") is not None:
                    rule = rule.split("_")[0] + "_ge"
                controls = dict(policy_mode="target_inversion", funding_basis="minimum",
                                target_good_rate=prior["target_good_rate"], rate_cutoff=prior["rate_cutoff"],
                                assessment_rule=rule) | controls
                if prior.get("target_pqi") is not None:
                    controls.setdefault("target_pqi", prior["target_pqi"])
        if self._trial_totals:
            total = args.get("budget_yuan", args.get("total_budget_yuan"))
            if type(total) not in (int, float) or total not in self._trial_totals:
                raise ValueError("请选择本轮已列明的试算档位。")
            controls = controls | {"budget_yuan": total}
            if (caps := self._trial_totals[total]) is not None:
                controls["annual_caps_yuan"] = caps
        if money.intersection(controls) or (self._prior_plan and controls.get("library_years") is not None
                                            and controls["library_years"] != self._prior_plan[0].horizon_years):
            args = {k: v for k, v in args.items() if k not in money}
        if controls.get("funding_basis") == "minimum" or controls.get("policy_mode") == "gradient_remediation":
            # Only the user's explicit ceilings and targets (merged below) or
            # the project's stored constraints apply to these commissions.
            args = {k: v for k, v in args.items() if k not in money | {"target_good_rate", "target_pqi", "rate_cutoff"}}
        if ("rate_cutoff" not in controls and self._prior_plan and
                controls.get("target_good_rate") is not None and self._prior_plan[1].get("rate_cutoff") in (80, 90)):
            args = args | {"rate_cutoff": self._prior_plan[1]["rate_cutoff"]}
        return args | controls

    def _plan_execution_scope(self, active, params):
        """Recover a same-scope trial after the host has already patched the active horizon."""
        scope = active.summary()
        if not self._prior_plan:
            return scope
        prior, metrics = self._prior_plan
        same = prior.horizon_years == active.horizon_years and prior.commission() == active.commission()
        total = "budget_yuan" in params or "total_budget_yuan" in params
        annual = "annual_caps_yuan" in params or "annual_budget_yuan" in params
        if not same or total or annual:
            scope.pop("annual_budget_yuan", None)
        if not same or annual or metrics.get("budget_source") in {"project_memory", "annual_sum"}:
            scope.pop("budget_yuan", None)
        if same and not (total or annual):
            sources = metrics.get("annual_cap_sources") or ()
            if "project_memory" in sources:
                scope.pop("annual_budget_yuan", None)
            elif any(s in ("request", "inherited") for s in sources) and metrics.get("annual_caps_yuan"):
                scope["annual_caps_yuan"] = metrics["annual_caps_yuan"]
        return scope

    def __init__(self, adapter, store, session_id, *, skills=None, flags=None, max_concurrent_jobs=2, overlay_dir=None,
                 stack_profile=None):
        self.stack_profile = stack_profile or getattr(adapter, "stack_profile", None)
        if (self.stack_profile is None and getattr(adapter, "forecast_version", None) == "v3_3"
                and getattr(adapter, "decision_version", None) == "v4"
                and getattr(getattr(adapter, "standards", None), "corpus_version", None) == "v4_2"
                and adapter.standards.include_verbatim_verified_pending):
            from ..agent_v6_4.stack_unification import get_stack_profile
            self.stack_profile = get_stack_profile("research_v4")
        self.adapter, self.store, self.session_id = adapter, store, session_id
        self.last_plan_input_diagnostic = None  # local only, outside receipts and session traces
        adapter.check_output(store.path)
        self.flags = flags or FeatureFlags()
        if (getattr(adapter, "forecast_version", None) in ("v3_5", "v3_6")
                and "default_forecast_version" not in self.flags.model_fields_set):
            self.flags = self.flags.model_copy(update={"default_forecast_version": adapter.forecast_version})
        if getattr(adapter, "decision_version", None) == "v4_1":
            # A direct adapter owns both selectors. A research override wrapper
            # instead binds its independently pinned engines via the profile.
            forecast = adapter.forecast_version
            explicit = self.flags.model_fields_set
            if (self.flags.pin_decision_version
                    or "default_decision_version" in explicit and self.flags.default_decision_version != "v4_1"
                    or "default_forecast_version" in explicit and self.flags.default_forecast_version != forecast
                    or self.flags.pin_forecast_version and (forecast in ("v3_4", "v3_5", "v3_6")
                                                            or self.flags.default_forecast_version != forecast)):
                raise ValueError("stale_version_conflict")
            self.flags = self.flags.model_copy(update=dict(default_decision_version="v4_1",
                default_forecast_version=forecast, pin_forecast_version=forecast == "v3_3" or self.flags.pin_forecast_version))
        if self.flags.default_decision_version == "v4_1" and self.stack_profile is None:
            from ..agent_v6_4.stack_unification import get_stack_profile
            self.stack_profile = get_stack_profile("legacy")
        self.skills = skills or SkillLoader(overlay_dir=overlay_dir, enable_experience=self.flags.enable_experience_bank,
                                            enable_patches=self.flags.enable_evolution_overlay)
        self.backend = adapter.backend
        self.binding = {k: getattr(adapter, k) for k in ("project_id", "data_version", "parameter_version")}
        self.memory = (ProjectMemoryStore(store.path.parent, backend=self.backend, artifacts=store, **self.binding)
                       if self.flags.enable_project_memory else None)
        if self.backend == "workspace" and self.memory:
            adapter.planning_memory = self.memory
            if getattr(adapter, "_selected", None) is not None:
                adapter._selected.planning_memory = self.memory
        root = store.path.parent
        self.thread = thread_key(self.backend, adapter.project_id, session_id)
        self.bus = EventBus(root, enable_event_coalescing=self.flags.enable_event_coalescing)
        self.jobs = (AsyncJobManager(root, adapter, session_id=session_id, artifacts=store, bus=self.bus,
                                     max_concurrent_jobs=max_concurrent_jobs, memory=self.memory,
                                     enable_project_memory=self.flags.enable_project_memory)
                     if self.flags.enable_async_jobs else None)
        self.hitl = (HitlQueue(root, backend=self.backend, session_id=session_id, artifacts=store, bus=self.bus,
                               memory=self.memory, current_versions=adapter.current_versions,
                               latest_year=adapter.latest_year, **self.binding)
                     if self.flags.enable_hitl_confirmation else None)
        self.reviewer_loop = ReviewerLoop()
        self.subagents = (SubagentManager(root, registry=self, artifact_store=store, event_bus=self.bus,
                          backend=self.backend, project_id=adapter.project_id, session_id=session_id,
                          binding=self._subagent_binding) if self.flags.enable_subagents else None)

    def _subagent_binding(self, active):
        data, parameter = self.adapter.current_versions()
        stack = {}
        if self.stack_profile:
            self.stack_profile.check_adapter(self.adapter)
            stack = runtime_stack_binding(self.stack_profile, self.backend, self.adapter.project_id, self.flags,
                                          has_overlay=getattr(self.adapter, "has_overlay", False))
        return VersionBinding(backend=self.adapter.backend, project_id=self.adapter.project_id, **stack,
            data_version=data, parameter_version=parameter, scope_digest=active.digest,
            knowledge_version=self.memory.state().knowledge_version if self.memory else "kv_0000")

    def _workflow(self, name, parsed, active, turn, position):
        self.adapter._check_binding()
        kind = _REGISTRY[name][1]
        preview, aid, status, issues = [], None, "complete", []
        if isinstance(parsed, Confirmation):
            if parsed.action == "status":
                record = self.hitl.get(parsed.request_id)
                if (record["data_version"], record["parameter_version"]) != self.hitl.versions:
                    raise ValueError("stale_version_conflict")
            else:
                for ref in parsed.evidence_artifact_ids or []:
                    self.validate_knowledge(self._meta(ref), active)
                record = self.hitl.request(active_scope=active, **parsed.model_dump(exclude_none=True, exclude={"action"}))
        elif isinstance(parsed, Submit):
            if (parsed.job_type == "multi_scenario_plan" and self.adapter.uses_seed_snapshot
                    and self.adapter.decision_version == "v4"):
                return failure(name, "unsupported_strategy",
                               "内置 D4 只支持性能策略。请分别生成同年限的不同预算方案，再调用情景比较。")
            changes = parsed.scope.model_dump(exclude_unset=True)
            params = parsed.model_dump(exclude_none=True, include={"budget_yuan", "horizon_years"})
            actual = active.merge(changes, **params)
            if actual.horizon_years > 5 and parsed.job_type in ("full_forecast", "multi_scenario_plan"):
                raise ValueError("后台预测和多情景试算支持 1 至 5 年，请明确指定年限。")
            if (active.all_segments or any(getattr(active, k) is not None for k in SPATIAL)) and any(
                    getattr(active, k) != getattr(actual, k) for k in (*SPATIAL, "all_segments")):
                raise ValueError("作业空间范围须匹配当前委托")
            if active.commission()["origin"] and active.commission()["origin"] != actual.commission()["origin"]:
                raise ValueError("作业截止年须匹配当前委托")
            if active.budget_yuan is not None and actual.budget_yuan != active.budget_yuan:
                raise ValueError("作业预算须匹配当前委托")
            record = self.jobs.submit(parsed.job_type, scope=actual, turn=turn, position=position,
                                      scenarios=parsed.scenarios)
        elif parsed.action == "list":
            jobs = self.jobs.list()
            record = {"count": len(jobs), "active": sum(j["status"] in ACTIVE for j in jobs)}
            preview = jobs[-8:]
        elif parsed.action == "cancel":
            record = self.jobs.cancel(parsed.job_id)
        else:
            record = self.jobs.result(parsed.job_id, active_scope=active) if parsed.action == "result" else self.jobs.status(parsed.job_id)
            if parsed.action == "result":
                aid = record["artifact_id"]
                if not aid:
                    issue = record.get("issue", "job_not_deliverable")
                    receipt = failure(name, issue, issue)
                    receipt.artifact_kind = kind
                    receipt.metrics = record
                    receipt.issues = [IssueItem(code=issue, message=issue)]
                    return sanitize_receipt_for_egress(receipt)
                meta = self._meta(aid)
                status = meta.status
                record.update(result_kind=meta.artifact_kind, row_count=meta.row_count)
                for key in ("valid_values", "forecastable_segments", "horizon_years", "plan_level", "candidate_count",
                            "scenario_count", "verified_count", "l1_only_count", "strategy_mismatch_count",
                            "memory_conflict_count"):
                    if key in meta.key_metrics:
                        record[key] = meta.key_metrics[key]
                issues = [IssueItem(code=code, message=code) for code in sorted({
                    code for s in meta.key_metrics.get("scenarios", ()) for code in s.get("memory_conflicts", ())})]
        receipt = sanitize_receipt_for_egress(ToolReceipt(ok=True, tool_name=name, artifact_kind=kind,
            artifact_id=aid, status=status, metrics=record, preview=preview, summary=kind, issues=issues))
        if aid and receipt.artifact_id == aid:
            self.jobs.record_retrieval(parsed.job_id, meta, active, turn)
        return receipt

    def _knowledge(self, name, params, active, turn):
        self.adapter._check_binding()
        if name == "propose_project_memory":
            for aid in params.get("source_artifact_ids", []):
                self.validate_knowledge(self._meta(aid), active)
            if "scope_summary" not in params:
                params["scope_summary"] = {k: v for k, v in active.summary().items() if k in SPATIAL}
            event = self.memory.propose_project_memory(source_session_id=self.session_id, source_turn=turn, **params)
            metrics = self.memory.state()._summary(active.summary(), active.as_of_year or active.year)[0]
            metrics["as_of_year"] = active.as_of_year or active.year
            return DomainResult([self.memory.view(event)], metrics, knowledge_kind="project_memory")
        cutoff = active.as_of_year or active.year
        if name == "search_project_memory" and "as_of_year" in params:
            result = self.memory.search_project_memory(scope=active.summary(), **params)
            if params["as_of_year"] > (cutoff or self.adapter.latest_year):
                result.metrics["planning_year"] = params["as_of_year"]
            return result
        if cutoff is not None:
            params["as_of_year"] = min(params.get("as_of_year", cutoff), cutoff)
        if name == "search_project_memory":
            return self.memory.search_project_memory(scope=active.summary(), **params)
        return self.adapter.execute(name, params, active.summary(), flags=self.flags)

    def validate_subagent_source(self, meta, active, *, execution_scope=None, review_scope=None, review_turn=None):
        """A new report cannot change the commission of an existing source."""
        source = ScopeBinding.model_validate(meta.scope_summary)
        expected = execution_scope or active
        if review_scope is not None and meta.artifact_kind == "measured_query":
            # Only the host's post-gate reviewer may inspect this exact, explicitly cited read.
            if (meta.tool_name != "query_measured_records" or meta.created_turn != review_turn
                    or "subagent_binding_digest" in meta.key_metrics or execution_scope is not None
                    or not supports_delivery(meta.artifact_kind, meta.knowledge_kind)
                    or source.digest != review_scope.digest or source.digest != meta.scope_digest
                    or not measured_matches(source, active, explore=True)):
                raise ValueError("stale_version_conflict")
            self.validate_knowledge(meta, active)
            return
        if meta.key_metrics.get("subagent_binding_digest"):
            # A specialist may create a narrower result under its original parent lock.
            # Existing host inputs below still require an exact commission.
            try:
                refined = expected.refine(source.summary())
            except ValueError:
                raise ValueError("stale_version_conflict") from None
            if refined.digest != source.digest:
                raise ValueError("stale_version_conflict")
            self.validate_knowledge(meta, active)
            return
        if meta.artifact_kind == "inventory":
            self.validate_knowledge(meta, active)
            if review_scope is not None or not inventory_matches(source, expected, meta.key_metrics, exact=True):
                raise ValueError("stale_version_conflict")
            return
        if meta.artifact_kind in {"forecast", "readiness", "screening", "plan",
                                  "scenario_plan", "comparison", "preflight_audit"}:
            expected = expected.with_default_cutoff(self.adapter.latest_year)
        if meta.backend != self.backend or source.commission() != expected.commission():
            raise ValueError("stale_version_conflict")
        if review_scope is not None:
            if meta.artifact_kind not in {"plan", "forecast"} or review_scope.digest != meta.scope_digest:
                raise ValueError("stale_version_conflict")
            expected = review_scope
        if meta.artifact_kind in {"plan", "forecast", "scenario_plan", "screening"} and any(
                getattr(source, k) != getattr(expected, k)
                for k in ("horizon_years", "budget_yuan", "strategy", "metric", "decay_model", *TEMPLATE_CONSTRAINTS)):
            raise ValueError("stale_version_conflict")
        if meta.artifact_kind == "measured_query":
            target = expected.merge(metric="PCI") if expected.strategy else expected
            if not measured_matches(source, target):
                raise ValueError("stale_version_conflict")
        if meta.artifact_kind == "cell_trace":
            # An exact survey year and a cumulative cutoff select different rows.
            if (source.year, source.as_of_year, source.metric) != (
                    expected.year, expected.as_of_year, "PCI" if expected.strategy else expected.metric):
                raise ValueError("stale_version_conflict")
        self.validate_knowledge(meta, active)

    def _task(self, branch, active, *, review_scopes=None):
        execution_scope = active.refine(branch.scope.model_dump(exclude_unset=True))
        ids = list(dict.fromkeys(branch.input_artifact_ids))
        if branch.role == "delivery_reviewer":
            if not branch.candidate_delivery:
                raise ValueError("review_candidate_required")
            candidate = branch.candidate_delivery
            ids = list(dict.fromkeys([*ids, *candidate.artifact_ids, *candidate.artifact_claims,
                                       *ARTIFACT_REF.findall(candidate.answer)]))
            if not ids:
                raise ValueError("review_evidence_missing")
            if not self.reviewer_loop.can_start(candidate_key(candidate, ids)):
                raise ValueError("review_round_cap")
        binding = self._subagent_binding(active)
        if binding.backend != self.backend or any(getattr(binding, k) != v for k, v in self.binding.items()):
            raise ValueError("stale_version_conflict")
        return SubagentTaskSpec(role=branch.role, goal=branch.goal, scope=active, binding=binding,
            execution_scope=execution_scope if execution_scope.digest != active.digest else None,
            review_scopes=review_scopes or {},
            input_artifact_ids=ids, constraints=branch.constraints, candidate_delivery=branch.candidate_delivery,
            max_steps=branch.max_steps, max_tool_calls=branch.max_tool_calls, timeout_seconds=branch.timeout_seconds,
            parent_prefix_sha256=self.subagents.parent_prefix_sha256, canary_guid=self.subagents.canary_guid)

    def _delegate(self, parsed, active, turn, position, *, review_scopes=None):
        specs = [self._task(branch, active, review_scopes=review_scopes) for branch in parsed.branches or [parsed]]
        gid, packets = self.subagents.spawn_many(specs, mode=parsed.mode, turn=turn, position=position)
        group = self.subagents.group(gid)
        incomplete = parsed.mode == "all_required" and group.status != "completed_with_evidence"
        issues = [IssueItem(code="branch_incomplete", message="branch_incomplete")] if incomplete else []
        reports, preview = [], []
        for spec, packet in zip(specs, packets, strict=True):
            if packet.report_artifact_id:
                packet = self.subagents.merge_packet(packet, scope=active)
                if packet.review_verdict:
                    self.reviewer_loop.record(candidate_key(spec.candidate_delivery, spec.input_artifact_ids),
                                              packet.review_verdict, packet.report_artifact_id)
                if parsed.mode != "first_valid_winner" or group.winner_subagent_id == packet.subagent_id:
                    reports.append(packet.report_artifact_id)
            preview.append(dict(subagent_id=packet.subagent_id, role=packet.role, status=packet.status,
                outcome=packet.outcome, report_artifact_id=packet.report_artifact_id,
                verified_facts=[f.model_dump() for f in packet.verified_facts] if packet.report_artifact_id else [],
                missing_evidence=packet.missing_evidence,
                review_verdict=packet.review_verdict.model_dump() if packet.report_artifact_id and packet.review_verdict else None))
        if not reports:
            code = "stale_version_conflict" if any(p.status == "stale_version" for p in packets) else "subagent_unavailable"
            result = failure("delegate_subagent", code, "委托未取得可交付证据，保留已核验的其他成果。")
            result.artifact_kind = "review_report" if specs[0].role == "delivery_reviewer" else "subagent_report"
            result.preview = preview
            result.issues = issues
            return sanitize_receipt_for_egress(result)
        meta = self._meta(reports[0])
        return sanitize_receipt_for_egress(ToolReceipt(ok=True, tool_name="delegate_subagent",
            artifact_id=meta.artifact_id, artifact_kind=meta.artifact_kind, status="partial" if incomplete else meta.status,
            summary=f"{parsed.mode} {group.status}", metrics=meta.key_metrics, preview=preview,
            issues=issues))

    def review(self, candidate, ids, active, turn, targets, *, domain_scopes=None, cited_reads=()):
        task = DelegateSubagent(role="delivery_reviewer", goal="核对候选交付、证据限定与未决缺口",
            candidate_delivery=candidate, input_artifact_ids=ids, constraints=TaskConstraints(targets=targets))
        # Only the post-gate host path can include auxiliary trials. Keep each trial's
        # own constraints, and require the actual primary of that kind in the same audit.
        inputs = [self._meta(aid) for aid in ids]
        primary = {m.artifact_kind for m in inputs if m.artifact_kind in (domain_scopes or {})
                   and domain_scopes[m.artifact_kind].digest == m.scope_digest}
        scopes = {m.artifact_id: ScopeBinding.model_validate(m.scope_summary) for m in inputs
                  if m.artifact_kind in primary and m.scope_digest != active.digest}
        explicit = candidate.references()
        for meta in inputs:
            if meta.artifact_id in cited_reads and meta.artifact_id in explicit and meta.artifact_kind == "measured_query":
                scopes[meta.artifact_id] = ScopeBinding.model_validate(meta.scope_summary)
        return self._delegate(task, active, turn, 0, review_scopes=scopes)

    def _validate_report(self, meta, active):
        if self.subagents and self.subagents.registry is not self:
            return self.subagents.registry._validate_report(meta, active)
        if not self.subagents or meta.scope_digest != active.digest:
            raise ValueError("stale_version_conflict")
        row, = self.store.read(self.session_id, meta.artifact_id)
        packet = SubagentResultPacket.model_validate(row)
        self.subagents.merge_packet(packet.model_copy(update={"report_artifact_id": meta.artifact_id}), scope=active)
        run = next((r for r in self.subagents.list() if r["report_artifact_id"] == meta.artifact_id
                    and r["subagent_id"] == packet.subagent_id), None)
        if not run:
            raise ValueError("unregistered_subagent_report")
        group = self.subagents.group(run["group_id"])
        if group.mode == "first_valid_winner" and group.winner_subagent_id != packet.subagent_id:
            raise ValueError("unregistered_subagent_report")
        facts = set()
        sources = {f.artifact_id for f in packet.verified_facts} | set(packet.produced_artifact_ids)
        if packet.review_verdict:
            sources.update(packet.review_verdict.checked_artifact_ids)
        for aid in sources:
            source = self._meta(aid)
            if source.artifact_kind in REPORT_KINDS:
                raise ValueError("nested_report_reference")
            self.validate_subagent_source(source, active, execution_scope=packet.execution_scope,
                                          review_scope=packet.review_scopes.get(aid), review_turn=meta.created_turn)
            facts.update(evidence_facts(source, self.store.read(self.session_id, aid)))
        if facts != set(packet.verified_facts):
            raise ValueError("cascade_qualifier_loss")
        # The group's coverage can be weaker than this branch's sealed status.
        return "partial" if group.mode == "all_required" and group.status != "completed_with_evidence" else meta.status

    def _meta(self, aid):
        meta = self.store.meta(self.session_id, aid)
        if meta.backend not in (None, self.backend) or any(getattr(meta, k) != v for k, v in self.binding.items()):
            raise ValueError("禁止跨项目或跨版本引用成果")
        return meta

    def engineering_evidence(self):
        """Project only observation dates into the V6.4 causal gate. Keep sealed metrics intact."""
        def read(aid):
            meta = self._meta(aid)
            return meta.model_copy(update={"key_metrics": observation_metrics(meta)})

        return SimpleNamespace(stack_profile=self.stack_profile, adapter=self.adapter, store=self.store, _meta=read)

    def validate_knowledge(self, meta, active):
        """Sealed rows are retained for audit even after the host withdraws their authority."""
        if (not valid_read_basis(meta) or (meta.backend, meta.project_id) != (self.adapter.backend, self.adapter.project_id)
                or (meta.data_version, meta.parameter_version) != self.adapter.current_versions()):
            raise ValueError("stale_version_conflict")
        if meta.artifact_kind == "inventory":
            cutoff = active.as_of_year or active.year
            if cutoff is not None and meta.key_metrics["as_of_year"] > cutoff:
                raise ValueError("stale_version_conflict")
        digest = meta.key_metrics.get("subagent_binding_digest")
        if digest is not None and self._subagent_binding(active).digest != digest:
            raise ValueError("stale_version_conflict")
        if meta.artifact_kind in REPORT_KINDS:
            return self._validate_report(meta, active)
        if job_lineage(meta) or meta.tool_name == "submit_background_job":
            if not self.jobs:
                raise ValueError("stale_job_result")
            self.jobs._check_binding()
            host = getattr(self.store, "shared", self.store)
            validate_job_artifact(host, meta, self.jobs.effective_scope(active))
        if meta.artifact_kind not in KNOWLEDGE_TIERS:
            return
        knowledge_scope = ScopeBinding.model_validate(meta.scope_summary) if digest else active
        if not self.flags.tool_enabled(meta.tool_name) or not knowledge_matches(meta, knowledge_scope):
            raise ValueError(KNOWLEDGE_ERRORS["scope"])
        if meta.artifact_kind == "project_documents":
            from .knowledge_index import _materials, material_scope_match
            self.adapter._check_binding()
            scope = self.adapter.material_scope(knowledge_scope.summary())
            live = {item["id"] for item, _ in _materials(self.adapter.materials_project_dir(), True)
                    if material_scope_match(item, **scope) is not None}
            if any(row.get("doc_id") not in live or material_scope_match(row, **scope) is None
                   for row in self.store.read(self.session_id, meta.artifact_id)):
                raise ValueError(KNOWLEDGE_ERRORS["withdrawn"])
        if meta.artifact_kind == "project_memory" and (
                not self.memory or meta.key_metrics.get("knowledge_version") != self.memory.state().knowledge_version):
            raise ValueError(KNOWLEDGE_ERRORS["memory_version"])

    def _compare(self, ids, parameter):
        metas = [self._meta(aid) for aid in ids]
        if any(m.artifact_kind in KNOWLEDGE_TIERS or m.artifact_kind in REPORT_KINDS for m in metas):
            raise ValueError("辅助证据不能作为工程计算情景")
        controls = {"strategy", "horizon_years", "metric", "decay_model", "model", "algorithm",
                    "budget_yuan", "voi_budget_yuan", "weight_regime", "cost_basis", "treatment_id"}
        if any(m.key_metrics.get("decision_version") == "v4_1" for m in metas):
            controls.update(TEMPLATE_CONSTRAINTS)
            controls.update(("include_ancillary_cost", "rate_cutoff", "gradient_pqi_cutoff", "funding_basis", "assessment_rule"))
            if any(len(set(m.key_metrics.get("annual_caps_yuan") or ())) > 1 for m in metas):
                controls.add("annual_caps_yuan")

        def fixed(m):
            if m.artifact_kind in {"plan", "forecast", "screening"}:
                return m.artifact_kind, canonical(ScopeBinding(**m.scope_summary).commission())
            return m.artifact_kind, canonical({k: v for k, v in m.scope_summary.items() if k not in controls})

        def effective(m):
            metrics = m.scope_summary | m.key_metrics
            metrics["budget_yuan"] = metrics.get("total_budget_yuan", metrics.get(
                "effective_budget_yuan", metrics.get("budget_yuan")))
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
        parameter = {"library_years": "horizon_years", "effective_budget_yuan": "budget_yuan",
                     "total_budget_yuan": "budget_yuan"}.get(parameter, parameter)
        rows = []
        for m in metas[1:]:
            metrics = m.key_metrics
            delta = {k: metrics[k] - v for k, v in base.items()
                     if type(v) in (float, int) and type(metrics.get(k)) in (float, int)}
            alternative = effective(m)
            changed = sorted(k for k in controls if alternative[k] != constraints[k])
            # With one financial year, two identical ceilings constrain the
            # exact same scalar. A different annual limit remains a second factor.
            if (parameter == "budget_yuan" and changed == ["annual_budget_yuan", "budget_yuan"]
                    and all(v.get("decision_version") == "v4_1" and v.get("horizon_years") == 1
                            and v.get("annual_caps_yuan") == [v.get("total_budget_yuan")]
                            and v.get("annual_budget_yuan") == v.get("total_budget_yuan")
                            for v in (base, metrics))):
                changed = [parameter]
            x0, x1 = constraints.get(parameter), alternative.get(parameter)
            dx = x1 - x0 if all(type(x) in (float, int) for x in (x0, x1)) else None
            unavailable = any(v.get("selected_available") is False for v in (base, metrics))
            if unavailable:
                delta.pop("spend_yuan", None)
            slopes = ({k: v / dx for k, v in delta.items() if k not in controls and k not in {
                "library_years", "total_yuan", "total_budget_yuan", "requested_budget_yuan",
                "effective_budget_yuan", "requested_horizon"}}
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
        template = self.flags.default_decision_version == "v4_1"
        if template and model is Plan:
            model = PlanV41
        elif self.flags.default_forecast_version == "v3_6" and model is Forecast:
            model = ForecastV36
        elif self.flags.default_forecast_version == "v3_5" and model is Forecast:
            model = ForecastV35
        elif self.flags.default_forecast_version == "v3_4" and model is Forecast:
            model = ForecastV34
        parsed = None
        try:
            if getattr(self, "stack_profile", None):
                self.stack_profile.check_adapter(self.adapter)
            if name == "delegate_subagent" and _private_delegation(args):
                raise ValueError("privacy_rejected")
            if name in {"propose_project_memory", "request_human_confirmation"}:
                check_ingress(args)
            if (model is PlanV41 and isinstance(args, dict) and isinstance(args.get("scope"), dict)
                    and args["scope"].get("metric") == "MQI"):
                return plan_input_failure("metric_mismatch")
            if model is PlanV41:
                args = self._commission_args(args)
            if (self._workbench_location and model in (PlanV41, ForecastV34, ForecastV35, ForecastV36, Measured)
                    and isinstance(args, dict) and isinstance(args.get("scope", {}), dict)):
                selected = self._workbench_location
                user_scope = args.get("scope", {})
                if selected.get("route") or selected.get("all_segments"):
                    user_scope = {k: v for k, v in user_scope.items() if k not in (*SPATIAL, "all_segments")}
                else:
                    user_scope = {k: v for k, v in user_scope.items() if k not in ("all_segments", "segment_id")}
                args = args | {"scope": user_scope | selected}
            parsed = model.model_validate(args)
            params = parsed.model_dump(exclude_none=True)
            if isinstance(parsed, MemoryProposal) and "scope_summary" not in parsed.model_fields_set:
                # Omission inherits the active selection. An explicit {} denotes the entire project.
                params.pop("scope_summary")
            if isinstance(parsed, HistoricalCases) and "case_level" not in parsed.model_fields_set:
                # Keep the published tool schema. A local pair and a reference corridor have different grains.
                params.pop("case_level")
            active = scope if isinstance(scope, ScopeBinding) else ScopeBinding(**(scope or {}))
            if name == "delegate_subagent":
                if not template and any(b.candidate_delivery and (
                        b.candidate_delivery.decay_model == "weibull_template" or
                        any(getattr(b.candidate_delivery, k) is not None for k in TEMPLATE_CONSTRAINTS))
                        for b in parsed.branches or [parsed]):
                    raise ValueError("当前版本不支持融合决策模板的交付参数。")
                if not template and any((b.scope.horizon_years or 0) > 5
                                        or b.candidate_delivery and (b.candidate_delivery.horizon_years or 0) > 5
                                        for b in parsed.branches or [parsed]):
                    raise ValueError("当前版本的委托年限上限为 5 年")
                return self._delegate(parsed, active, turn, position)
            if isinstance(parsed, (Submit, Manage, Confirmation)):
                return self._workflow(name, parsed, active, turn, position)
            if isinstance(parsed, Scoped):
                prior_strategy = active.strategy
                prior_decay = active.decay_model
                if not hasattr(self.store, "shared"):
                    if not isinstance(parsed, Plan) and active.strategy:
                        # Planning objectives do not become observation columns on the next turn.
                        active = active.merge(metric="PCI", strategy=None, budget_yuan=None)
                    changes = parsed.scope.model_dump(exclude_unset=True)
                    if isinstance(parsed, Measured):
                        # A parallel readiness check may not have established the origin yet.
                        # Bind availability before reading any exact-year measurements.
                        if parsed.scope.year is not None:
                            changes["as_of_year"] = parsed.scope.year
                        cutoff = changes.get("as_of_year", active.as_of_year)
                        if active.as_of_year is not None and (cutoff is None or cutoff > active.as_of_year):
                            raise ValueError("实测查询不能移除或超出当前截止年")
                    selected = active.merge(changes, decay_model=None)
                    if kind == "inventory":
                        cutoff = active.as_of_year or active.year
                        read_at = selected.as_of_year or selected.year
                        if cutoff is not None and (read_at is None or read_at > cutoff):
                            raise ValueError("项目盘点不能移除或超出当前截止年")
                    active = selected
                params.pop("scope")
                if kind in {"forecast", "plan", "screening", "readiness"}:
                    active = active.with_default_cutoff(self.adapter.latest_year)
            if isinstance(parsed, (Forecast, ForecastV34)):
                active = active.merge(horizon_years=parsed.horizon_years)
            if isinstance(parsed, Plan):
                if template and active.metric == "MQI":
                    return plan_input_failure("metric_mismatch")
                if template:
                    if (active.inherited_from_turn is not None and
                            {"budget_yuan", "total_budget_yuan"}.intersection(parsed.model_fields_set)):
                        active = active.merge(annual_budget_yuan=None)
                    if (parsed.library_years and parsed.library_years != active.horizon_years
                            and (active.strategy or active.inherited_from_turn is not None)):
                        active = active.merge(budget_yuan=None, annual_budget_yuan=None)
                    if "total_budget_yuan" in parsed.model_fields_set:
                        params["budget_yuan"] = parsed.total_budget_yuan
                    # Explicit JSON null revokes a previous ceiling. Omitted keys
                    # retain it, including a genuine zero.
                    cleared = {k: None for k in ("annual_budget_yuan", "budget_yuan")
                               if k in parsed.model_fields_set and getattr(parsed, k) is None}
                    if "annual_caps_yuan" in parsed.model_fields_set:
                        cleared["annual_budget_yuan"] = None
                    if "total_budget_yuan" in parsed.model_fields_set and parsed.total_budget_yuan is None:
                        cleared["budget_yuan"] = None
                    if cleared:
                        active = active.merge(**cleared)
                        params.update({k: v for k, v in cleared.items() if k not in params})
                if (template and (parsed.annual_budget_yuan is not None or parsed.annual_caps_yuan is not None)
                        and active.inherited_from_turn is not None):
                    # An earlier run's computed total must not suppress a newly specified annual cap.
                    active = active.merge(budget_yuan=None)
                inherit = template or prior_strategy and active.horizon_years in (1, 5)
                years = parsed.library_years or (active.horizon_years if inherit else 5)
                params["library_years"] = years
                if prior_decay and prior_strategy and not parsed.decay_model:
                    params["decay_model"] = prior_decay
                new_objective = template and (parsed.policy_mode is not None or parsed.target_good_rate is not None
                                              or parsed.target_pqi is not None or parsed.budget_yuan is not None
                                              or parsed.annual_budget_yuan is not None or parsed.total_budget_yuan is not None
                                              or parsed.annual_caps_yuan is not None)
                if (not new_objective and not parsed.strategy and prior_strategy
                        and prior_strategy not in {"condition_ranking", "mandatory_preempt"}):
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
            parents = set()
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
                        "source_record_ids_json", "source_case_id", "historical",
                    })
                    if any(k.casefold() in blocked_private for k in requested_fields) or (
                            (meta.artifact_kind in KNOWLEDGE_TIERS or meta.artifact_kind == "cell_trace"
                             or meta.key_metrics.get("decision_version") == "v4_1")
                            and not requested_fields <= public_preview):
                        return failure(name, "private_field_forbidden", "禁止按受控或未公开字段筛选或排序")
                options = {k: v for k, v in params.items() if v}
                rows, total = self.store.page(self.session_id, meta.artifact_id, offset=offset,
                                              limit=limit, indexed=True, **options)
                issues = []
            else:
                if isinstance(parsed, Comparison):
                    for aid in parsed.artifact_ids:
                        parent = self._meta(aid)
                        self.validate_knowledge(parent, active)
                        parents.update(job_lineage(parent))
                    result, active = self._compare(parsed.artifact_ids, parsed.sensitivity_parameter)
                else:
                    if isinstance(parsed, Trace) and parsed.artifact_id:
                        target = self._meta(parsed.artifact_id)
                        self.validate_knowledge(target, active)
                        parents.update(job_lineage(target))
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
                    elif isinstance(parsed, PlanV41):
                        result = self.adapter.execute(name, params, self._plan_execution_scope(active, params),
                                                      flags=self.flags)
                    else:
                        result = self.adapter.execute(name, params, active.summary())
                metrics = result.metrics
                if parents:
                    metrics["parent_job_ids"] = sorted(parents)
                if isinstance(parsed, Plan):
                    controls = {k: metrics.get(k) for k in TEMPLATE_CONSTRAINTS} if template else {}
                    active = active.merge(decay_model=metrics.get("decay_model"), **controls, **{
                        k: metrics[k] for k in ("horizon_years", "metric", "strategy", "budget_yuan")})
                    if self.memory and metrics.get("selected_available") is not False:
                        checks = self.memory.state().check_plan_against_memory(
                            dict(scope=active.summary(), allocations=result.rows))
                        guidance = {"budget_exceeded": "方案支出超过已确认的项目预算，请复核。",
                                    "rejected_treatment": "拟安排工法与已确认的项目否决记录冲突，请复核。"}
                        result.issues.extend(dict(code=code, message=guidance[code])
                                             for code in sorted({r["code"] for r in checks}))
                if isinstance(parsed, (Forecast, ForecastV34)):
                    active = active.merge(decay_model=parsed.decay_model)
                issues = [IssueItem.model_validate(i) for i in result.issues]
                meta = self.store.put(self.session_id, turn=turn, position=position, tool_name=name,
                                      artifact_kind=kind, status=result.status, knowledge_kind=result.knowledge_kind,
                                      scope=active, rows=result.rows, metrics=metrics, backend=self.backend, **self.binding)
                rows, total = result.rows[offset:offset + limit], len(result.rows)
            provenance = []
            if meta.artifact_kind == "cell_trace":
                provenance = [ProvenanceRef(**{k: v for k, v in rows[0].items()
                                               if k in ProvenanceRef.model_fields})] if rows else []
            if meta.artifact_kind == "forecast":
                # Keep measured curves in local L2 only, before sizing either kind of tool receipt.
                rows = [{k: v for k, v in row.items() if k != "historical"} for row in rows]
            receipt = ToolReceipt(ok=True, tool_name=name, artifact_id=meta.artifact_id,
                                  artifact_kind=meta.artifact_kind, status=meta.status,
                                  summary=f"{meta.artifact_kind} · {total} 行 · {meta.status}",
                                  metrics=meta.key_metrics, preview=rows, issues=issues, provenance=provenance)
            if name == "propose_project_memory" and rows and rows[0].get("status") == "confirmed":
                receipt.summary = "相同内容已由人工确认，无需再次申请。"
            if meta.artifact_kind == "plan" and meta.key_metrics.get("decision_version") == "v4_1":
                for index, row in enumerate(receipt.preview, offset):
                    row.setdefault("artifact_row_index", index)
            elif meta.artifact_kind in REPORT_KINDS or meta.artifact_kind in {"screening", "plan"} or (
                    meta.artifact_kind == "measured_query" and meta.key_metrics.get("group_by")):
                receipt = sanitize_receipt_for_egress(receipt)
            return bounded_receipt(receipt, total=total, offset=offset, limit=limit, options=options,
                                   row_char_offset=row_char_offset, field_offset=field_offset)
        except ValidationError as exc:
            if model is PlanV41 and parsed is not None:
                # Only public argument validation may quote field locations.
                return plan_input_failure("invalid_plan_input")
            return schema_error(name, exc)
        except (ValueError, OSError, KeyError, ArithmeticError) as exc:
            if str(exc) == "privacy_rejected":
                return failure(name, "privacy_rejected", "拒绝保存敏感内容或原始测量表。")
            if str(exc) in {"subagent_spawn_cap", "subagent_concurrency_cap", "review_round_cap", "subagent_scope_forbidden",
                            "parallel_subagents_disabled", "review_evidence_missing", "job_quota_exceeded", "stale_job_result", "cancelled_job_result", "stale_version_conflict"}:
                return failure(name, str(exc), str(exc))
            if model is PlanV41:
                from ..decision_v4_1.network_loader import NetworkUnitError
                if isinstance(exc, NetworkUnitError):
                    self.last_plan_input_diagnostic = dict(turn=turn, position=position, unit_id=exc.unit_id,
                                                          reason=str(exc))
                    return plan_input_failure("invalid_network_unit")
                return plan_input_failure("invalid_plan_input")
            message = str(exc) if isinstance(exc, ValueError) else "项目或成果读取失败"
            return failure(name, "tool_error", message, retryable=True)
