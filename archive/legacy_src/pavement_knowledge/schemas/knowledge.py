"""Validated knowledge service input and output shared by Python and HTTP."""

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)

Identifier = Annotated[
    str, Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.:-]+$")
]
Number = Annotated[float, Field(allow_inf_nan=False, strict=True)]
TimeMode = Literal["retrospective", "strict_as_of"]


class Measurement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Number
    unit: str | None = Field(default=None, max_length=50)


class DistressFeature(BaseModel):
    model_config = ConfigDict(extra="forbid")
    distress_code: Identifier
    distress_name_cn: str | None = Field(default=None, max_length=80)
    severity: str = Field(max_length=50)
    unit: str = Field(max_length=30)
    measured_value: Number = Field(ge=0)


class CaseFeatures(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route_id: Identifier | None = None
    segment_id: Identifier | None = None
    pre_pavement_type: Literal["asphalt", "cement", "composite", "unknown"] | None = (
        None
    )
    pre_structure_category: (
        Literal["subgrade", "bridge", "tunnel", "unknown"] | None
    ) = None
    pre_base_category: Identifier | None = None
    pre_wearing_material_code: Identifier | None = None
    pre_base_material_code: Identifier | None = None
    pre_pci_standard: Number | None = Field(default=None, ge=0, le=100)
    pre_rqi: Number | None = Field(default=None, ge=0, le=100)
    pre_rdi: Number | None = Field(default=None, ge=0, le=100)
    pre_sri: Number | None = Field(default=None, ge=0, le=100)
    pre_natural_traffic_veh_per_day: Number | None = Field(default=None, ge=0)
    pre_heavy_vehicle_ratio_pct: Number | None = Field(default=None, ge=0, le=100)
    pre_service_age_years: Number | None = Field(default=None, ge=0)
    pre_prior_treatment_count: StrictInt | None = Field(default=None, ge=0)
    pre_latest_prior_treatment_id: Identifier | None = None
    pre_distress_observation_status: str | None = Field(default=None, max_length=80)
    pre_distress_items: list[DistressFeature] = Field(
        default_factory=list, max_length=100
    )


class KnowledgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(default="", max_length=500)
    segment_id: Identifier | None = None
    route_id: Identifier | None = None
    case_id: Identifier | None = None
    treatment_id: Identifier | None = None
    source_id: Identifier | None = None
    node_id: Identifier | None = None
    include_candidates: StrictBool = False
    locator: str | None = Field(default=None, min_length=1, max_length=500)
    as_of_date: date | None = None
    knowledge_time_mode: TimeMode = "retrospective"
    year: StrictInt | None = Field(default=None, ge=1900, le=2100)
    limit: StrictInt = Field(default=10, ge=1, le=50)
    page: StrictInt = Field(default=1, ge=1, le=1000)
    hops: StrictInt = Field(default=3, ge=1, le=3)
    level: Literal["unit_subcase", "parent_corridor_case"] = "unit_subcase"
    cross_road: StrictBool = False
    retrieval_strategy: Literal["legacy", "fixed", "adaptive", "langchain"] = "legacy"
    llm_assist: StrictBool = False
    query_enhance: StrictBool = True
    reasoning_enabled: StrictBool = True
    clause_expansion_enabled: StrictBool = False
    case_ranker: Literal["E3-5", "E3-6", "E3-7"] = "E3-5"
    use_v2_index: StrictBool = False
    use_reranker: StrictBool = True
    include_pending_standards: StrictBool = True
    privacy_mode: Literal["strict_local", "normative_synthesis", "full_synthesis"] = "normative_synthesis"
    standard: str | None = Field(default=None, min_length=1, max_length=100)
    features: CaseFeatures | None = None
    inputs: dict[Identifier, StrictBool | Number | str | Measurement | None] = Field(
        default_factory=dict, max_length=50
    )

    @model_validator(mode="after")
    def validate_scope(self):
        if self.knowledge_time_mode == "strict_as_of" and self.as_of_date is None:
            raise ValueError("严格历史截面需要明确 as_of_date")
        if self.case_id and self.features is not None:
            raise ValueError("case_id 与 features 只能提供一项")
        return self

    @property
    def strict(self) -> bool:
        return self.knowledge_time_mode == "strict_as_of"

    @property
    def cutoff(self) -> str | None:
        return self.as_of_date.isoformat() if self.as_of_date else None


class Pagination(BaseModel):
    page: int
    limit: int
    total: int
    has_next: bool


class KnowledgeResponse(BaseModel):
    status: Literal["ok", "partial", "no_data", "unavailable", "invalid_request"]
    data: dict[str, Any] | None = None
    source_ids: list[str] = Field(default_factory=list)
    message: str | None = None
    page: Pagination | None = None
