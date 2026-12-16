"""Public, JSON-serializable contracts for the advisory tool boundary."""
from typing import Literal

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


class ProjectMetadata(Contract):
    project_id: str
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


class TypedClaim(Contract):
    receipt_id: str
    result_path: str
    value: JsonValue
    unit: str | None = None
    execution_mode: ExecutionMode
    is_counterfactual: bool
    evidence_refs: list[str]
