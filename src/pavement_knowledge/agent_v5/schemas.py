"""Public, JSON-serializable contracts for the advisory tool boundary."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

ExecutionMode = Literal["archived_query", "live_inference", "live_optimization", "counterfactual"]
CompletenessTier = Literal["full", "no_fwd", "pci_only", "no_history", "empty"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ToolReceipt(Contract):
    receipt_id: str
    tool_name: str
    params: dict[str, JsonValue]
    input_data_version: str
    upstream_dependencies: list[str]
    applicable_scope: dict[str, JsonValue]
    execution_mode: ExecutionMode
    source_execution_mode: ExecutionMode | None = None
    reused: bool = False
    cached_reuse: bool = False
    is_counterfactual: bool
    project_id: str
    data_source: str
    result: dict[str, JsonValue]
    unit_and_scope: str
    uncertainty: dict[str, JsonValue]
    missing_fields: list[str]
    evidence_refs: list[str]
    elapsed_ms: float = Field(ge=0)
    summary: str
    reproducible_params: dict[str, JsonValue]
    authority_level: Literal["advisory_only"]

    @model_validator(mode="after")
    def check_mode(self):
        if self.reused != self.cached_reuse or self.reused != (self.source_execution_mode is not None):
            raise ValueError("Cached receipts require an original execution mode and matching reuse flags")
        if self.reused and self.execution_mode != "archived_query":
            raise ValueError("Reading a cached receipt is an archived query")
        original = self.source_execution_mode or self.execution_mode
        if original == "counterfactual" and not self.is_counterfactual:
            raise ValueError("Counterfactual mode requires an explicit flag")
        if original == "archived_query" and self.is_counterfactual:
            raise ValueError("An archive read cannot simulate changed evidence")
        return self


class SheetMapping(Contract):
    sheet_name: str = Field(min_length=1)
    mapping: dict[str, str]
    unit_hints: dict[str, str] = {}
    as_of_year: int | None = Field(None, ge=1900, le=2099)
    highway_grade: str | None = None


class TreatmentRate(Contract):
    price_lo: float = Field(gt=0, strict=True)
    price_mid: float = Field(gt=0, strict=True)
    price_hi: float = Field(gt=0, strict=True)
    setup_yuan: float = Field(ge=0, strict=True)
    source: str | None = Field(None, max_length=160, pattern=r"\S")

    @model_validator(mode="after")
    def ordered(self):
        if not self.price_lo <= self.price_mid <= self.price_hi:
            raise ValueError("工法单价需满足下限价 ≤ 中位价 ≤ 上限价。")
        return self


Score = Annotated[float, Field(ge=0, le=100, strict=True)]
Allowance = Annotated[float, Field(ge=0, strict=True)]
Indicator = Literal["pci", "rqi", "rdi", "sri", "pwi"]
Strategy = Literal["quality", "performance", "economy", "low_carbon", "net_benefit", "service"]
DecayModel = Literal["markov", "modified_s", "exponential", "piecewise"]
Recovery = dict[Literal["pci", "rqi", "rdi", "sri"], Annotated[float, Field(ge=0, le=1, strict=True)]]


class ProjectEffect(Contract):
    """Overrides can be limited to measured components, preserving all other sources."""
    source: str = Field(max_length=160, pattern=r"\S")
    life_years: int | None = Field(None, gt=0, strict=True)
    min_length_m: Allowance | None = None
    recovery: Recovery = {}


class ProjectTreatment(Contract):
    """A named local scenario for an existing reviewed method, never a new rule."""
    price_yuan_m2: float = Field(gt=0, strict=True)
    setup_yuan: Allowance
    min_length_m: Allowance
    life_years: int = Field(gt=0, strict=True)
    recovery: Recovery = Field(min_length=4)
    source: str = Field(min_length=1, max_length=160, pattern=r"\S")


class ImpactInputs(Contract):
    construction_kg_m2: Allowance | None = None
    annual_user_saving_yuan_m2: Allowance | None = None
    disruption_yuan_m2: Allowance | None = None
    source: str = Field(default="项目设置", max_length=160)


class PlanRequirement(Contract):
    """An explicit planning/document floor at the standard grade and metric scope."""
    source: str = Field(min_length=1, max_length=160, pattern=r"\S")
    metric: Literal["PQI", "MQI"]
    target_percent: Score | None = None
    mean: Score | None = None
    grade: Literal["expressway", "class_1", "class_2", "class_3", "class_4"] | None = None
    road_class: Literal["national", "provincial", "rural"] | None = None

    @model_validator(mode="after")
    def has_floor(self):
        if self.target_percent is None and self.mean is None:
            raise ValueError("请填写规划文件的比例或均值。")
        return self


class LibraryPolicy(Contract):
    planning_requirements: list[PlanRequirement] = []
    planning_region: Literal["east", "central", "west"] | None = None
    road_class: Literal["auto", "national", "provincial", "rural"] = "auto"
    maintain_current: bool = True
    decay_model: DecayModel = "markov"
    metric: Literal["PQI", "MQI"] = "PQI"
    strategy: Strategy = "quality"
    discount_rate: float = Field(.04, ge=0, le=1, strict=True)
    retention_percent: float = Field(80., gt=0, le=100, strict=True)
    carbon_cap_t: Allowance | None = None
    use_published_carbon: bool = True
    impacts: dict[str, ImpactInputs] = {}
    # Null uses the road-class-specific threshold and target, not a global average.
    cutoff: Score | None = None
    target_percent: Score | None = None
    enforce_targets: bool = False
    mqi_same_unit: bool = False
    total_yuan: Allowance | None = None
    annual_yuan: list[Allowance | None] = Field(default_factory=lambda: [None]*5, min_length=5, max_length=5)
    repair: dict[Literal["pci", "rqi", "rdi"], Annotated[float, Field(ge=70, lt=80, strict=True)]] = {}
    preventive: dict[str, dict[str, list[Score] | Score]] = {}
    method_limits: dict[str, dict[Indicator, Score]] = {}
    cost_basis: Literal["lo", "mid", "hi"] = "hi"
    allow_network_estimates: bool = True
    scenarios: dict[str, ProjectTreatment] = {}
    effects: dict[str, ProjectEffect] = {}


class ProjectParameters(Contract):
    width_m: float | None = Field(3.75, gt=0, strict=True)
    budget_yuan: float | None = Field(None, gt=0, strict=True)
    voi_budget_yuan: float | None = Field(None, ge=0, strict=True)
    rates: dict[str, TreatmentRate] = {}
    planning: LibraryPolicy = Field(default_factory=LibraryPolicy)


class ProjectMetadata(Contract):
    project_id: str
    display_name: str | None = None
    management_version: str = ""
    deleted_at: str | None = None
    data_source: Literal["empty", "read_only_mount", "project_parquet"]
    data_version: str
    completeness_tier: CompletenessTier
    route_ids: list[str] = []
    years: list[int] = []
    unit_count: int = 0
    input_coverage: dict[str, int] = {}
    import_issues: dict[str, int] = {}
    columns: list[str] = []
    missing_fields: list[str] = []
    overrides: dict[str, JsonValue] = {}
    source_file: str | None = None
    mapping: dict[str, str] = {}
    sheets: list[SheetMapping] = []
    history_coverage: dict[str, JsonValue] = {}
    source_sha256: str | None = None
    import_purpose: Literal["assessment", "portfolio"] = "assessment"
    parameters: ProjectParameters | None = None
    parameter_version: str = ""
    estimated_area_count: int = 0


class SchemaMappingProposal(Contract):
    file_path: str
    mapping: dict[str, str]  # source column -> canonical field
    unit_hints: dict[str, str]
    ambiguities: list[str]
    unmapped_columns: list[str]
    missing_fields: list[str]
    profile: dict[str, JsonValue]


class InfeasibilityReport(Contract):
    solver_status: Literal["infeasible", "solver_failed", "missing_inputs"] = "infeasible"
    conflict: str
    minimum_feasible_budget_yuan: float | None = None
    minimum_length_m: float | None = None
    relaxation_suggestions: list[str]
    missing_fields: list[str] = []
    fallback_tools: list[str] = []
    scope_unit_count: int | None = None
    located_unit_count: int | None = None
    priced_unit_count: int | None = None
    input_gaps: dict[str, list[str]] = {}


class PlanSnapshot(Contract):
    project_id: str
    plan_id: str = Field(pattern=r"^plan_v[1-9]\d*$")
    input_data_version: str
    params: dict[str, JsonValue]
    metrics: dict[str, JsonValue]
    ledgers: list[str] = Field(min_length=6, max_length=6)
    project_parameters: ProjectParameters | None = None


class TypedClaim(Contract):
    receipt_id: str
    result_path: str
    value: JsonValue
    unit: str | None = None
    execution_mode: ExecutionMode
    is_counterfactual: bool
    evidence_refs: list[str]
