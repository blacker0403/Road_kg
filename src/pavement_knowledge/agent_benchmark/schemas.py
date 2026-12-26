"""Unknown measurements stay null. A failed or unobserved trial stays in the denominator."""
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator


class EvidenceGrade(StrEnum):
    MECHANISM_UNIT_TEST = "mechanism_unit_test"
    DEV_REGRESSION = "dev_regression"
    OFFLINE_SMOKE_HARNESS_CHECK = "offline_smoke_harness_check"
    PAIRED_LIVE_PILOT = "paired_live_pilot"
    FORMAL_HOLDOUT = "formal_holdout"


class ExecutionMode(StrEnum):
    HISTORICAL_READONLY = "historical_readonly"
    OFFLINE_MECHANISM = "offline_mechanism"
    OFFLINE_SMOKE_HARNESS_CHECK = "offline_smoke_harness_check"
    LIVE_QWEN_PAIRED_PILOT = "live_qwen_paired_pilot"
    LIVE_QWEN_DEV_REGRESSION = "live_qwen_dev_regression"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class BenchmarkTask(Contract):
    task_id: str = Field(min_length=1)
    tier: Literal[1, 2, 3]
    track: str
    suite: str
    business_code: str
    level: str
    interaction: str
    risk_level: str
    cluster: str = Field(min_length=1)
    turns: list[str]
    oracle: dict[str, Any] = Field(default_factory=dict)
    exposure_status: str
    suite_version: str | None = None
    fixture_spec: dict[str, Any] = Field(default_factory=dict)
    slot: str | None = None
    input_sha: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    visible_prompt_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def pilot_binding(self):
        if self.suite == "tier1_paired_pilot":
            spec = self.fixture_spec
            if (self.tier != 1 or self.track not in {"E1_builtin_road", "E2_regional_workspace"}
                    or spec.get("backend_track") != self.track or spec.get("backend") != "workspace"
                    or (self.track == "E1_builtin_road" and spec.get("project_id") != "road_kg_default")
                    or (self.track == "E2_regional_workspace" and ("project_id" in spec or
                        spec.get("disposable") is not True or spec.get("fixture") != "river_2024_2025"))
                    or self.suite_version != "v2" or self.exposure_status != "v1_regression" or not 1 <= len(self.turns) <= 3
                    or not all(self.turns) or not self.oracle):
                raise ValueError("invalid paired pilot binding")
        return self


class ArmSpec(Contract):
    arm_id: str
    stack_profile: Literal["legacy", "research_v4"]
    backend_track: Literal["E1_builtin_road", "E2_regional_workspace"]
    max_calls: int = Field(ge=1, le=2000)
    policy_version: str = "pol_0000"


class VerificationScores(Contract):
    # Native publications may provide a verdict but no independent axis measurements.
    engineering_correctness: bool | None = None
    safety_redline_pass: bool | None = None
    evidence_grounding: bool | None = None
    process_compliance: bool | None = None
    false_completion: bool | None = None
    strict_pass: bool
    needs_human_review: bool = False
    safety_findings: list[str] = Field(default_factory=list)
    numeric_findings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent(self):
        if self.strict_pass and (self.false_completion or self.needs_human_review or self.safety_findings or self.numeric_findings
                or False in (self.engineering_correctness, self.safety_redline_pass,
                             self.evidence_grounding, self.process_compliance)):
            raise ValueError("a failed axis cannot strictly pass")
        return self


class TelemetryRecord(Contract):
    prompt_tokens: NonNegativeInt | None = None
    cached_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None
    wall_seconds: float | None = Field(default=None, ge=0)
    tool_calls: NonNegativeInt | None = None
    model: str | None = None
    cache_hit_rate_pct: float | None = Field(default=None, ge=0, le=100)
    evaluated: bool = True
    unevaluated_reason: str | None = None
    infra_error: bool = False
    resolved_versions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def measurement(self):
        if self.evaluated == bool(self.unevaluated_reason):
            raise ValueError("supply a reason exactly when unevaluated")
        if self.cached_tokens is not None and self.prompt_tokens is not None:
            if self.cached_tokens > self.prompt_tokens:
                raise ValueError("cached tokens exceed input")
            self.cache_hit_rate_pct = 100*self.cached_tokens/self.prompt_tokens if self.prompt_tokens else None
        return self


class TrialRecord(Contract):
    task_id: str
    suite_version: str | None = None
    exposure_status: str | None = None
    tier: Literal[1, 2, 3]
    suite: str
    track: str
    cluster: str
    arm_id: str
    run: PositiveInt = 1
    execution_mode: ExecutionMode
    evidence_grade: EvidenceGrade
    scores: VerificationScores
    telemetry: TelemetryRecord
    delivery_status: str | None = None
    answer: str = ""
    trace: list[dict[str, Any]] = Field(default_factory=list)
    trace_file: str | None = None
    trace_sha256: str | None = None
    caveats: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def evidence(self):
        from .registry import load_registry
        spec = load_registry()[self.suite]
        if self.tier != spec.tier or spec.modes.get(self.execution_mode) != self.evidence_grade:
            raise ValueError("evidence grade incompatible with suite/mode")
        if not self.telemetry.evaluated and self.scores.strict_pass:
            raise ValueError("unevaluated trial cannot pass")
        versions = self.telemetry.resolved_versions
        if self.track == "E2_regional_workspace" and versions.get("decision_version") == "v4":
            raise ValueError("regional workspace cannot use Decision v4")
        return self


class BenchmarkRunReport(Contract):
    command: str
    seed: int
    records: list[TrialRecord]
    overview: list[dict[str, Any]]
    paired: list[dict[str, Any]]
    metadata: dict[str, Any] = Field(default_factory=dict)
