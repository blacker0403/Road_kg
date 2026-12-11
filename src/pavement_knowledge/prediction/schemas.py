"""Contracts for the panel and the two operational prediction modes."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, computed_field, model_validator

from .normative import GRADE_LABELS, PREVENTIVE_THRESHOLDS, SUBINDICES, Grade, jtg_grade, synthesize_pqi

PredictionMode = Literal["full_5", "pci_fallback"]
Subindex = Literal["pci_standard", "rqi", "rdi", "pbi", "sri"]
Score = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


class PanelSplitMetadata(BaseModel):
    rows: int
    input_full_5: int
    input_pci_fallback: int
    eval_target_full_5: int
    full_input_partial_target: int
    natural_regime: int
    spatial_blocks: int
    by_base_year: dict[int, int]
    maintenance_regime_exclusions: dict[str, int]


class PanelMetadata(BaseModel):
    version: str
    rows: int
    unique_segment_years: int
    columns: int
    splits: dict[str, PanelSplitMetadata]
    base_years: dict[str, list[int]]
    routes: dict[str, int]
    feature_groups: dict[str, dict[str, list[str]]]
    sha256: dict[str, str]
    split_digests: dict[str, str]
    checks: dict[str, int]
    temporal_policy: dict[str, str]
    frozen_test_split: Literal["test"] = "test"


class PredictionRequest(BaseModel):
    segment_id: str
    as_of_year: int
    pci_standard: Score
    rqi: Score | None = None
    rdi: Score | None = None
    pbi: Score | None = None
    sri: Score | None = None
    panel_row_id: int | None = None
    case_prior_ref_ids: list[int] = Field(default_factory=list)
    source_record_ids: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def unavailable_subindices(self) -> list[Subindex]:
        return [name for name in SUBINDICES if getattr(self, name) is None]

    @computed_field
    @property
    def prediction_mode(self) -> PredictionMode:
        return "pci_fallback" if self.unavailable_subindices else "full_5"


class IndexForecast(BaseModel):
    point: Score
    p10: Score
    p50: Score
    p90: Score
    grade: Grade
    grade_cn: Literal["优", "良", "中", "次", "差"]
    preventive_warning: bool | None

    @model_validator(mode="after")
    def validate_interval(self):
        if not self.p10 <= self.p50 <= self.p90 or not self.p10 <= self.point <= self.p90:
            raise ValueError("P50 and the point forecast must lie within [P10, P90]")
        if self.grade_cn != GRADE_LABELS[self.grade]:
            raise ValueError("The two labels must denote the same grade")
        return self

    @classmethod
    def from_values(cls, indicator: str, point: float, p10: float, p50: float, p90: float):
        grade = jtg_grade(point, expressway_pci=indicator == "pci_standard")
        threshold = PREVENTIVE_THRESHOLDS.get(indicator)
        return cls(
            point=point, p10=p10, p50=p50, p90=p90,
            grade=grade, grade_cn=GRADE_LABELS[grade],
            preventive_warning=None if threshold is None else point < threshold,
        )


class PredictionOutput(BaseModel):
    segment_id: str
    as_of_year: int
    target_year: int
    prediction_mode: PredictionMode
    knowledge_kind: Literal["model_prediction"] = "model_prediction"
    subindex_forecasts: dict[Subindex, IndexForecast]
    pqi_forecast: IndexForecast | None = None
    unavailable_subindices: list[Subindex]
    source_record_ids: list[str]
    panel_row_id: int | None = None
    case_prior_ref_ids: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_mode(self):
        if self.target_year != self.as_of_year + 1:
            raise ValueError("The forecast horizon is one year")
        keys = set(self.subindex_forecasts)
        unavailable = set(self.unavailable_subindices)
        if self.prediction_mode == "full_5":
            if keys != set(SUBINDICES) or unavailable or self.pqi_forecast is None:
                raise ValueError("Full-5 requires all five sub-indices and PQI")
            pqi = synthesize_pqi(*(self.subindex_forecasts[name].point for name in SUBINDICES))
            if abs(pqi - self.pqi_forecast.point) > 1e-8:
                raise ValueError("PQI point forecast must be synthesized from the five sub-indices")
        elif keys != {"pci_standard"} or not unavailable or "pci_standard" in unavailable or self.pqi_forecast is not None:
            raise ValueError("PCI fallback requires only PCI, missing sub-indices, and null PQI")
        return self
