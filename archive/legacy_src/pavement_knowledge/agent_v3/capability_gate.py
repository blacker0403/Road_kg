"""Closed, read-only capability set. No command interpretation or dynamic imports."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.json_schema import SkipJsonSchema

from pavement_knowledge.agent_client.model import Operation


class CapabilityViolationError(ValueError):
    pass


class CapabilitySpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tool_name: str
    description: str
    access_mode: Literal["read_only"]
    can_approve: Literal[False] = False
    can_dispatch: Literal[False] = False
    can_mutate_db: Literal[False] = False
    authority_level: Literal["L1_screen", "L2_audit", "research_trial", "general_knowledge"]
    epistemic_tags: tuple[str, ...]
    input_schema: SkipJsonSchema[type[BaseModel]] = Field(exclude=True)


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class EvidentialQuerySpec(StrictInput):
    route_id: str | None = None
    segment_id: str | None = None
    treatment_id: str | None = None
    top_k_voi: int = Field(default=5, ge=1, le=20)


class NormativeAnchorSpec(StrictInput):
    standard_id: str | None = None
    rule_id: str | None = None
    treatment_id: str | None = None
    include_edges: bool = True


class ForecastQuerySpec(StrictInput):
    route_id: str | None = None
    segment_id: str | None = None
    mode: Literal["all", "full_5", "pci_fallback"] = "all"
    risk_threshold: float = Field(default=0.5, ge=0, le=1)
    top_k: int = Field(default=10, ge=1, le=50)


class RobustRankingSpec(StrictInput):
    pool: Literal["full_5factor_unified", "full_5factor_safety_tier", "pure_appendix_d_3factor",
                  "same_year_traffic_164"] = "full_5factor_unified"
    regime: Literal["W_ordinal", "W_interval", "W_uniform"] = "W_ordinal"
    tier: Literal["ALL", "CERTAIN_TOP50", "CONTESTED_TOP50", "CERTAIN_DEFER_TOP50"] = "ALL"
    route_id: str | None = None
    top_k: int = Field(default=10, ge=1, le=50)
    include_dedicated_queue: bool = False


class BudgetParetoSpec(StrictInput):
    budget_yuan: int = Field(default=5000000, ge=500000, le=10000000)
    objective: Literal["risk_area_mitigated", "smaa_urgency_area", "conformal_deficit_area"] = "risk_area_mitigated"
    include_corridor: bool = True
    include_epistemic_frontier: bool = False


class WorkspaceReadSpec(StrictInput):
    tool: str
    route: str = ""
    ref: str = ""
    limit: int = Field(default=20, ge=0, le=15000)
    query_params: dict | None = None

    def operation(self):
        params = self.query_params or {}
        if "tool" in params or "index" in params or (params and self.tool != "query"):
            raise CapabilityViolationError("unexpected_query_parameters")
        return Operation(tool=self.tool, **params)


CAPABILITIES = {
    "evidential_screening": (EvidentialQuerySpec, "L1_screen", "三支决策与补测排序", ("Bel_Pl", "L2_pending")),
    "normative_anchor_lookup": (NormativeAnchorSpec, "L2_audit", "逐字条文核对", ("normative_rule",)),
    "performance_forecast": (ForecastQuerySpec, "research_trial", "下一年度区间预测", ("model_prediction",)),
    "robust_ranking": (RobustRankingSpec, "research_trial", "SMAA-2 排名稳定性", ("decision_analysis",)),
    "budget_pareto": (BudgetParetoSpec, "research_trial", "参考费用组合比较", ("decision_analysis",)),
    "workspace_read": (WorkspaceReadSpec, "L2_audit", "登记底册只读核查", ("workspace_snapshot",)),
}


class ToolRegistryV3:
    def __init__(self, ws=None):
        self.ws = ws
        self.specs = {}
        for name, (schema, level, description, tags) in CAPABILITIES.items():
            self.register(CapabilitySpec(tool_name=name, description=description, access_mode="read_only",
                                         authority_level=level, epistemic_tags=tags, input_schema=schema))

    def register(self, spec):
        if (not isinstance(spec, CapabilitySpec) or spec.tool_name not in CAPABILITIES
                or spec.access_mode != "read_only" or spec.can_approve is not False
                or spec.can_dispatch is not False or spec.can_mutate_db is not False
                or (spec.input_schema, spec.authority_level) != CAPABILITIES[spec.tool_name][:2]):
            raise CapabilityViolationError("invalid_capability")
        self.specs[spec.tool_name] = spec

    def validate(self, name, params):
        if name not in self.specs:
            raise CapabilityViolationError("unknown_tool")
        schema = self.specs[name].input_schema
        try:
            obj = schema.model_validate(params.model_dump() if isinstance(params, schema) else params)
            if isinstance(obj, WorkspaceReadSpec):
                obj.operation()
            return obj
        except (ValidationError, TypeError) as exc:
            raise CapabilityViolationError(str(exc)) from exc

    def execute(self, name, params, receipt_id="E1"):
        from .research_tools import run_tool
        return run_tool(self.specs.get(name), self.validate(name, params), receipt_id, self.ws)
