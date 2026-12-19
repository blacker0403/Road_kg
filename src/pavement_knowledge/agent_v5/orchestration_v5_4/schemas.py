"""Small wire contracts and local business objects. Only wire contracts go to the decoder."""
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True)


class ToolErrorDetail(Closed):
    stage: str
    field_path: str = "$"
    received: str = "未披露"
    expected_hint: str = "请核对参数类型和必需字段"
    retryable: bool = False
    next_step: str = "请根据字段提示更正后重试"
    code: str = ""
    available_columns: list[str] = []


class ConstraintRecord(Closed):
    field: str
    value: Any = None
    provenance: Literal["user_explicit", "project_confirmed", "scenario_temp", "unknown", "conflict"]
    source_version: str = ""
    unit: str | None = None


class ArtifactHandle(Closed):
    artifact_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    version: Literal["5.4"] = "5.4"
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    csv_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    row_count: int = Field(ge=0)
    project_id: str
    data_version: str
    session_id: str = ""


class TurnStatusV5_4(Closed):
    op_status: Literal["pending", "success", "partial", "failed", "paused"] = "pending"
    verify_status: Literal["pending", "passed", "failed", "not_applicable"] = "pending"
    delivery_status: Literal["pending", "delivered", "partial", "paused_hitl", "blocked_missing_data", "failed"] = "pending"
    hitl_status: Literal["none", "HITL-1", "HITL-2", "HITL-3", "resolved"] = "none"


class DeliverableItem(TurnStatusV5_4):
    kind: str
    route: Literal["direct_explain", "deterministic_workflow", "sql_artifact_query", "controlled_agentic_loop"]
    level: Literal["L1", "L2", "L3"] = "L1"
    summary: str = ""
    receipt_ids: list[str] = []
    artifact_id: str | None = None
    error: ToolErrorDetail | None = None
    details: dict[str, Any] = {}


class HitlHandoffCard(Closed):
    checkpoint_id: str = Field(default_factory=lambda: uuid4().hex)
    hitl_id: Literal["HITL-1", "HITL-2", "HITL-3"]
    expected_version: str
    # The task, steps, result, failure and pending decision are independent of CAS tokens.
    mandate: str
    completed: list[str]
    completed_steps: list[str] = []
    current_result: str = ""
    failure_reason: str | None = None
    pending_decision: str = ""
    missing: list[str]
    choices: list[str] = Field(min_length=1)
    consequence: str = Field(min_length=1)
    candidate_id: str | None = None


class PendingParameterWrite(Closed):
    """Durable outbox entry. The final receipt supersedes it in the same ledger transaction."""
    request_hash: str
    target_version: str
    status: Literal["outcome_unknown"] = "outcome_unknown"


class TaskLedgerV5_4(Closed):
    session_id: str
    project_id: str
    data_version: str
    parameter_version: str
    revision: int = 0
    mandate: dict[str, Any] = {}
    pending_write: PendingParameterWrite | None = None
    constraints: list[ConstraintRecord] = []
    deliverables: list[DeliverableItem] = []
    checkpoint: HitlHandoffCard | None = None
    mission: dict[str, Any] | None = None
    base_candidate_id: str | None = None
    reviewed_candidate_id: str | None = None
    last_status: TurnStatusV5_4 = TurnStatusV5_4()


Kind = Literal["lookup_table", "data_gaps", "planning_loop", "constraint_delta",
               "engineering_facts", "prediction", "ranking", "direct_explain", "clarify", "workflow"]


class IntentEnvelope(Closed):
    kind: Literal["deliver", "clarify", "direct_explain", "constraint_delta", "workflow"]
    deliverables: list[Kind] = Field(default_factory=list, max_length=8)
    scope_mode: Literal["all", "group_by", "filter", "ambiguous"] = "all"
    clarify_target: str = Field(default="", max_length=120)

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.deliverables)) != len(self.deliverables) or (self.kind == "deliver" and not self.deliverables):
            raise ValueError("必须列出互异的交付项")
        kinds = set(self.deliverables)
        if self.kind!="deliver" and kinds and kinds!={self.kind}:
            raise ValueError("意图与动作不一致")
        if {"constraint_delta","planning_loop"} <= kinds or "clarify" in kinds and len(kinds)>1:
            raise ValueError("约束变更、重新规划或追问须分开处理")
        return self


class DirectAnswerPayload(Closed):
    answer: str = Field(min_length=1, max_length=800)


class ClarifyPayload(Closed):
    question: str = Field(min_length=1, max_length=200)


class ConstraintDeltaPayload(Closed):
    field: Literal["total_yuan", "annual_yuan", "budget_yuan", "excluded_treatments", "scope", "metric", "model"]
    operation: Literal["reduce", "increase", "set", "exclude"]
    expression: str = Field(min_length=1, max_length=80)


class SynthesisPayload(Closed):
    explanation: str = Field(min_length=1, max_length=600)
    citations: list[str] = Field(min_length=1, max_length=8)


class PlanningStep(Closed):
    action: Literal["request_human_checkpoint", "submit_recommendation", "ask_user"]
    candidate_id: str = Field(default="", max_length=12)
    reason_receipt_ids: list[str] = Field(default_factory=list, max_length=4)
    question: str = Field(default="", max_length=160)

    @model_validator(mode="after")
    def one(self):
        if self.action == "submit_recommendation":
            if not self.candidate_id or self.question:
                raise ValueError("推荐须绑定候选")
        elif self.candidate_id or self.reason_receipt_ids:
            raise ValueError("确认步骤不得同时推荐")
        return self


class LegacyAction(Closed):
    tool: str = Field(min_length=1, max_length=80)
    arguments_json: str = Field(max_length=8192)


class ResumeRequest(Closed):
    expected_version: str = Field(min_length=1, max_length=128)
    checkpoint_id: str = Field(min_length=1, max_length=128)
    dedupe_key: str = Field(min_length=1, max_length=128)
    choice: Literal["confirm_parameters", "continue", "exclude_treatment", "preview", "adopt", "hold_spending",
                    "solve_constrained_variant"]
    investment_yuan: float | None = Field(default=None, gt=0)
    priority: Literal["network", "expressway"] | None = None
    hold_spending_of: str | None = Field(default=None,pattern=r"^C[1-9][0-9]*$")
    excluded_treatments: list[str] = Field(default_factory=list, max_length=24)
    candidate_id: str | None = None
    parameters: dict[str, Any] | None = None


class TurnResult(TurnStatusV5_4):
    session_id: str
    parameter_version: str = ""
    answer: str
    deliverables: list[DeliverableItem]
    checkpoint: HitlHandoffCard | None = None
    recommendation: dict[str, Any] | None = None
    steps: list[str] = []
    warnings: list[str] = []
    local_only: bool = False
    revision: int = 0
    evidence: dict[str, str] = {}

