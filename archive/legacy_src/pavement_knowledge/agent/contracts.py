"""H0 contracts. Trusted scope and work are separate from the model's choice."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Id = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"^\S+$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


def _unique(values: tuple[str, ...]) -> tuple[str, ...]:
    if len(values) != len(set(values)):
        raise ValueError("duplicate identifier")
    return tuple(sorted(values))


Ids = Annotated[
    tuple[Id, ...],
    BeforeValidator(lambda v: tuple(v) if isinstance(v, list) else v),
    AfterValidator(_unique),
]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, hide_input_in_errors=True,
        revalidate_instances="always",
    )


class RunContext(Contract):
    """Rebuild from trusted configuration and current grants on every invocation."""

    principal: Id
    org_scope: Id
    allowed_routes: Ids
    role: Id
    capabilities: Ids
    time_mode: Literal["strict_as_of", "retrospective", "operational_forecast"]
    fact_cutoff: date
    decision_date: date
    scenario_id: Id
    base_plan_version: Id
    artifact_manifest: Id
    policy_version: Id
    review_ttl_seconds: int = Field(gt=0)

    @model_validator(mode="after")
    def check_dates(self):
        if self.fact_cutoff > self.decision_date:
            raise ValueError("fact cutoff is after the decision date")
        return self


class EvidenceRef(Contract):
    evidence_id: Id
    content_hash: Digest
    available_on: date | None = None


class ActionOption(Contract):
    """An action the host has made available for this issue, never a model payload."""

    option_id: Id
    tool: Id
    evidence_refs: Ids


class Issue(Contract):
    issue_id: Id
    revision: int = Field(ge=1)
    org_scope: Id
    route_id: Id
    subject_id: Id
    stage: Id
    evidence: tuple[EvidenceRef, ...]
    options: tuple[ActionOption, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_bindings(self):
        refs = _unique(tuple(e.evidence_id for e in self.evidence))
        _unique(tuple(o.option_id for o in self.options))
        if any(set(o.evidence_refs).difference(refs) for o in self.options):
            raise ValueError("option refers to evidence outside this issue")
        return self


class ActionProposal(Contract):
    """Only these four fields are executable. Narrative belongs outside the command."""

    issue_id: Id
    revision: int = Field(ge=1)
    option_id: Id
    evidence_refs: Ids


class ToolCall(Contract):
    """Trusted parameters given to a read-only handler, without credentials or grants."""

    action_id: Digest
    org_scope: Id
    route_id: Id
    subject_id: Id
    stage: Id
    time_mode: str
    fact_cutoff: date
    decision_date: date
    artifact_manifest: Id
    policy_version: Id
    evidence_refs: Ids


class ToolResult(Contract):
    status: Literal["ok", "needs_review", "no_data", "quality_blocked", "time_unavailable"]
    result_ref: Id
    gaps: Ids = ()

    @model_validator(mode="after")
    def check_gaps(self):
        if self.status == "needs_review" and not self.gaps:
            raise ValueError("review requires an explicit gap")
        if self.status == "ok" and self.gaps:
            raise ValueError("an unresolved gap cannot be reported as ok")
        return self


class ActionReceipt(Contract):
    action_id: Digest
    tool: Id
    tool_version: Id
    input_hash: Digest
    evidence_refs: Ids
    result: ToolResult | None
    failure: Literal["timeout", "invalid_output", "tool_error"] | None
    elapsed_ms: int = Field(ge=0)
    recorded_at: int

    @model_validator(mode="after")
    def check_outcome(self):
        if (self.result is None) == (self.failure is None):
            raise ValueError("a receipt must contain either a result or a failure")
        return self


class ReviewTicket(Contract):
    ticket_id: Digest
    issue_id: Id
    revision: int
    scope_hash: Digest
    receipt_hash: Digest
    base_plan_version: Id
    expires_at: int


class ReviewReply(Contract):
    ticket_id: Digest
    decision: Literal["acknowledge_gap", "return_for_check"]


class ReviewRecord(ReviewReply):
    principal: Id
    recorded_at: int


class RunResult(Contract):
    thread_id: Digest
    phase: Literal["completed", "blocked", "failed", "awaiting_review", "expired",
                   "superseded", "acknowledged", "returned"]
    receipt: ActionReceipt
    ticket: ReviewTicket | None = None
    review: ReviewRecord | None = None
