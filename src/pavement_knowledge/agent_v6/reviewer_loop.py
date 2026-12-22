"""Independent review contracts and turn-local Manage–Execute–Audit state.

Only the coordinator may revise a delivery. A reviewer can never release an
artifact, change HITL state, or bypass the next deterministic delivery gate.
"""
from __future__ import annotations

from hashlib import sha256
from html import escape
from typing import Literal

from pydantic import Field, model_validator

from .guardrails import Delivery
from .schemas import ArtifactID, Strict, canonical

Category = Literal["omitted_requirement", "unverified_numeric_or_fact", "scope_or_horizon_mismatch",
                   "normative_or_memory_conflict", "missing_l2_l3_gap", "cascade_qualifier_loss", "premature_stop"]


class ReviewFinding(Strict):
    finding_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    severity: Literal["blocker", "warning"]
    category: Category
    evidence_ref: str = Field(min_length=1, max_length=160)
    fix_condition: str = Field(min_length=1, max_length=320)


class ReviewVerdict(Strict):
    verdict: Literal["pass", "revise", "escalate_hitl"]
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=12)
    checked_artifact_ids: list[ArtifactID] = Field(min_length=1, max_length=50)
    same_family_warning: bool = False

    @model_validator(mode="after")
    def consistent(self):
        if (len({f.finding_id for f in self.findings}) != len(self.findings)
                or len(set(self.checked_artifact_ids)) != len(self.checked_artifact_ids)
                or any(not f.fix_condition.strip() for f in self.findings)):
            raise ValueError("invalid_review_finding")
        if (self.verdict == "pass") == any(f.severity == "blocker" for f in self.findings):
            raise ValueError("review_verdict_mismatch")
        return self

    @property
    def blockers(self):
        return [f for f in self.findings if f.severity == "blocker"]


def candidate_key(candidate, artifact_ids):
    """Normalise exactly as the completion gate does, including optional fields."""
    delivery = Delivery.model_validate(candidate)
    digest = sha256(canonical(delivery.model_dump(mode="json")).encode()).hexdigest()
    return digest, tuple(sorted(set(artifact_ids)))


def verified_references(registry, inspected, active, *, store=None):
    """Resolve identifiers from inspected sealed rows and current host ledgers only."""
    store = store or registry.store
    refs = set()
    for aid in inspected:
        meta = store.meta(registry.session_id, aid)
        if (meta.backend != registry.backend or any(getattr(meta, key) != value
                                                   for key, value in registry.binding.items())):
            raise ValueError("review_reference_binding")
        registry.validate_knowledge(meta, active)
        rows = store.read(registry.session_id, aid)
        refs.add(aid)
        if meta.artifact_kind == "normative_refs":
            for row in rows:
                if row.get("anchor_verified") and row.get("review_status") == "approved":
                    refs.add(row["clause_id"])
                    refs.update(rule["rule_id"] for rule in row.get("matched_rules", []) if rule.get("rule_id"))
    if registry.memory:
        refs.update(r.event_id for r in registry.memory.state().records)
    if registry.jobs:
        refs.update(row["job_id"] for row in registry.jobs.list()
                    if row["thread"] == registry.thread)
    if registry.hitl:
        refs.update(row["request_id"] for row in registry.hitl.list()
                    if row["thread"] == registry.thread and registry.hitl.is_current(row))
    return refs


def validate_review(verdict, *, inspected, required, references, same_family):
    verdict = ReviewVerdict.model_validate(verdict)
    checked = set(verdict.checked_artifact_ids)
    if not set(required) <= checked <= set(inspected):
        raise ValueError("review_artifact_not_inspected")
    if any(f.evidence_ref not in references for f in verdict.findings):
        raise ValueError("review_evidence_missing")
    return verdict.model_copy(update={"same_family_warning": same_family})


class ReviewerLoop:
    """One review per actual proposal, with the same limits for both entry points."""
    max_review_rounds = 2

    def __init__(self, reviewer_transport=None):
        self.reviewer_transport = reviewer_transport
        self.begin_turn()

    def begin_turn(self):
        self.passed = {}
        self.history = []
        self.stop_reason = None
        self._last = None
        self._pending = None

    @staticmethod
    def is_high_risk(*, deliverables=(), artifact_kinds=(), unresolved_conflicts=False):
        kinds = (set(deliverables) | set(artifact_kinds)) - {"subagent_report", "review_report"}
        return bool(kinds & {"plan", "scenario_plan", "comparison"} or len(kinds) >= 2 or unresolved_conflicts)

    def should_review(self, key, **risk):
        return key not in self.passed and (self._pending is not None or self.is_high_risk(**risk))

    def can_start(self, key):
        if self.stop_reason:
            return False
        if key == self._pending:
            self.stop_reason = "stagnated"
        elif len(self.history) >= self.max_review_rounds:
            self.stop_reason = "limit_reached"
        return not self.stop_reason

    def record(self, key, verdict, report_id):
        self.history.append(verdict)
        if self.stop_reason == "escalate_hitl":
            # A sibling already in flight can add evidence, never clear a human escalation.
            self.passed.pop(key, None)
            return
        signature = (key[1], tuple(sorted({f.category for f in verdict.blockers})))
        if verdict.verdict == "pass":
            self.passed[key] = report_id
            self._pending = self._last = None
            return
        self.passed.pop(key, None)
        self._pending = key
        if verdict.verdict == "escalate_hitl":
            self.stop_reason = "escalate_hitl"
        elif signature == self._last:
            self.stop_reason = "stagnated"
        elif len(self.history) >= self.max_review_rounds:
            self.stop_reason = "limit_reached"
        self._last = signature

    def feedback(self):
        # The candidate never receives a reviewer transcript or free-form reasoning.
        payload = [f.model_dump(include={"category", "evidence_ref", "fix_condition"})
                   for f in self.history[-1].blockers]
        return "<review_feedback>" + escape(canonical(payload)) + "</review_feedback>"


def offline_review(candidate, receipts, targets):
    """A deterministic test actor. It sees only the same projected tool pages as a live reviewer."""
    inspected = {r["artifact_id"]: r for r in receipts if r.get("ok") and r["tool_name"] == "inspect_artifact"}
    findings = []
    answer = candidate["answer"]

    def block(category, aid, condition):
        findings.append(dict(finding_id=f"finding_{len(findings)+1}", category=category, severity="blocker",
                             evidence_ref=aid, fix_condition=condition))

    for aid, receipt in inspected.items():
        metrics = receipt["metrics"]
        if ("levels" in targets and (metrics.get("plan_level") == "L1" or receipt["artifact_kind"] == "readiness"
                or "l1_only" in metrics.get("qualifiers", []))
                and not ("L2" in answer and "L3" in answer)):
            block("missing_l2_l3_gap", aid, "保留 L1 初筛，披露 L2 计价核验与 L3 施工设计缺口。")
        if ((metrics.get("conflict_count") or metrics.get("memory_conflict_count") or "conflict" in targets)
                and "冲突" not in answer):
            block("normative_or_memory_conflict", aid, "披露冲突并保留人工复核。")
        if "itemized" in targets and aid not in candidate.get("artifact_claims", {}):
            block("premature_stop", aid, "逐项核对并按成果编号列出已检查的数量。")
    return dict(verdict="revise" if findings else "pass", findings=findings,
                checked_artifact_ids=list(inspected))
