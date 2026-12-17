"""Typed decisions and public action summaries. No private reasoning or raw previews."""
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AliasChoices, Field, model_validator

from ..decision_loop_v1.goal import Goal
from ..engineering_state import ToolCall
from ..schemas import Contract, DecayModel, Strategy, TypedClaim
from . import CAPABILITIES, MAX_CANDIDATES

CandidateId = Annotated[str, Field(pattern=r"^C[1-9][0-9]*$")]
ReceiptId = Annotated[str, Field(pattern=r"^E[1-9]\d*$")]
TreatmentId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]
CheckpointKind = Literal["confirm_parameters", "mid_course_branch", "final_approval"]
Action = Literal["load_skill", "call_tools", "request_human_checkpoint", "submit_recommendation"]
DecisionMode = Literal["agentic_v5_3", "decision_loop_v1"]
CHECKPOINTS = {"confirm_parameters": "HITL-1", "mid_course_branch": "HITL-2", "final_approval": "HITL-3"}
IMPACT_METRICS = {
    "low_carbon": ("carbon_t", "carbon_delta_t", "施工碳排放", "吨 CO₂e"),
    "net_benefit": ("net_benefit_yuan", "net_benefit_delta_yuan", "净收益现值", "元"),
    "service": ("service", "service_delta", "交通服务改善量", "分·车公里"),
}
IMPACT_UNITS = {field: unit for field, _, _, unit in IMPACT_METRICS.values()}
DELTA_UNITS = {delta: unit for _, delta, _, unit in IMPACT_METRICS.values()}


class HitlCheckpoint(Contract):
    checkpoint_id: str = Field(default_factory=lambda: uuid4().hex)
    kind: CheckpointKind
    hitl_id: Literal["HITL-1", "HITL-2", "HITL-3"]
    parameter_version: str
    prompt: str
    choices: list[str]
    turn_idx: int
    missing: list[str] = []
    candidate_id: CandidateId | None = None

    @model_validator(mode="after")
    def coherent(self):
        if self.hitl_id != CHECKPOINTS[self.kind]:
            raise ValueError("人工确认阶段不匹配。")
        return self


class PlanningMission(Contract):
    mission_id: str = Field(default_factory=lambda: uuid4().hex)
    session_id: str
    project_id: str
    data_version: str
    parameter_version: str
    goal: Goal
    focus: Literal["funding","models","requests","changes","previous","actions","mileage","recovery"] | None = None
    skip_hitl_if_confirmed: bool = False
    selected_model: DecayModel | None = None
    active_skills: list[str] = []
    checkpoint: HitlCheckpoint | None = None
    high_sensitivity: list[TreatmentId] = []
    confirmed: bool = False


class CandidateSummary(Contract):
    candidate_id: CandidateId
    title: str
    kind: Literal["baseline", "exchange", "variant"]
    base_candidate_id: CandidateId | None = None
    parameter_version: str
    selection_digest: str = Field(pattern="^[a-f0-9]{64}$")
    is_counterfactual: Literal[False] = False
    horizon: Literal[1, 5]
    metric: Literal["PQI", "MQI"]
    strategy: Strategy
    decay_model: DecayModel
    priority: Literal["network", "expressway"] = "network"
    excluded_treatments: list[TreatmentId] = []
    investment_yuan: float | None = None
    hold_spending_of: CandidateId | None = None
    selected_available: bool
    solver_status: str
    demand_count: int
    pending_count: int
    scheduled_sections: int
    funded_units: int
    spend_yuan: float = Field(ge=0)
    pv_yuan: float | None = None
    passed_km_year: float | None = None
    shortfall_km_year: float | None = None
    mean_gap_score_km_year: float | None = None
    score_km_year: float | None = None
    improvement_per_wan: float | None = None
    carbon_t: float | None = None
    net_benefit_yuan: float | None = None
    service: float | None = None
    metric_units: dict[str, str] = {}
    treatment_counts: dict[str, int] = {}
    probe_treatments: list[TreatmentId] = []
    limitations: list[str] = []


class GroundedReason(Contract):
    summary: str = Field(min_length=1, max_length=240)
    claims: list[TypedClaim] = Field(min_length=1, max_length=8)


class RejectedAlternative(Contract):
    candidate_id: CandidateId
    reason: GroundedReason


class NextEngineeringAction(Contract):
    level: Literal["L1", "L2", "L3"]
    action: str = Field(min_length=1, max_length=200)
    receipt_id: str = Field(pattern=r"^E[1-9]\d*$")


class RecommendationPackage(Contract):
    recommended_candidate_id: CandidateId
    parameter_version: str
    reason_receipt_ids: list[ReceiptId] = Field(default_factory=list, max_length=4)
    reasons: list[GroundedReason] = Field(min_length=1, max_length=8)
    rejected_alternatives: list[RejectedAlternative] = Field(default_factory=list, max_length=MAX_CANDIDATES-1)
    next_actions: list[NextEngineeringAction] = []
    high_sensitivity: list[TreatmentId] = []
    warnings: list[str] = []
    disclosures: list[str] = []


class AgentStepDecision(Contract):
    """The model chooses operations and evidence. It never supplies engineering values as prose."""
    action: Action = Field(validation_alias=AliasChoices("action", "action_kind"))
    skill_id: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list, max_length=4,
                                       validation_alias=AliasChoices("tool_calls", "tools", "actions"))
    checkpoint_kind: Literal["confirm_parameters", "mid_course_branch"] | None = None
    recommended_candidate_id: CandidateId | None = None
    reason_receipt_ids: list[ReceiptId] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def one_decision(self):
        arguments = dict(load_skill=self.skill_id, call_tools=self.tool_calls,
                         request_human_checkpoint=self.checkpoint_kind,
                         submit_recommendation=self.recommended_candidate_id)
        if [k for k, v in arguments.items() if v] != [self.action]:
            raise ValueError("每步只能选择一个有效动作。")
        if any(c.tool not in CAPABILITIES for c in self.tool_calls):
            raise ValueError("本任务只能选择地区规划工具。")
        if self.reason_receipt_ids and self.action != "submit_recommendation":
            raise ValueError("仅提交建议时选择依据。")
        return self


class StepTrace(Contract):
    step: int = Field(ge=1)
    action: Action
    status: Literal["running", "completed", "paused", "failed"]
    thought_summary: str = Field(min_length=1, max_length=240)
    skill_id: str | None = None
    skill_name: str | None = None
    tool_calls: list[ToolCall] = []
    receipt_ids: list[str | None] = []
    receipt_summaries: list[str] = []
    hitl: Literal["HITL-1", "HITL-2", "HITL-3"] | None = None

    def record(self, receipt):
        """Keep one slot per completed call, including missing or invalid results."""
        self.receipt_ids.append(receipt.receipt_id if receipt else None)
        self.receipt_summaries.append(receipt.summary if receipt else "未返回有效回执")


class Resume(Contract):
    expected_version: str = Field(min_length=1)
    checkpoint_id: str | None = None
    choice: Literal["confirm_parameters", "continue", "hold_spending", "solve_constrained_variant",
                    "exclude_treatment", "adopt", "preview"] = "continue"
    candidate_id: CandidateId | None = None
    excluded_treatments: list[TreatmentId] = Field(default_factory=list, max_length=24)
    hold_spending_of: CandidateId | None = None
    priority: Literal["network", "expressway"] | None = None
    investment_yuan: float | None = Field(None, gt=0, strict=True)

    def variant(self):
        return self.model_dump(include={"excluded_treatments", "hold_spending_of", "priority", "investment_yuan"},
                               exclude_none=True, exclude_defaults=True)
