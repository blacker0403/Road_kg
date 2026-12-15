"""Render the trusted evidence independently of the narrative."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import CFG


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class EpistemicBanner(StrictModel):
    authority_status: Literal["research_decision_support_only"] = "research_decision_support_only"
    action_executed: Literal[False] = False
    is_reference_cost_only: Literal[True] = True
    not_causal_lift: Literal[True] = True
    not_administrative_approval: Literal[True] = True
    evidence_levels: list[str]
    missing_fields: list[str]
    voi_recommendations: list[str]
    disclaimers: list[str]


class TypedClaimV3(StrictModel):
    claim_type: Literal["metric_lookup", "comparison", "interval_bound", "rank_stability",
                        "budget_tradeoff", "normative_citation"]
    source_ref: str = Field(pattern=r"^E[1-9]\d?$")
    entity: str | None = None
    other_entity: str | None = None
    field: str
    relation: Literal["eq", "gt", "lt", "in_interval"]
    expected_value: float | list[float] | tuple[float, float] | str | None = None


class VerificationResult(StrictModel):
    audit_status: Literal["verified", "verified_with_soft_notes", "blocked_hard_violation"]
    hard_violations: list[dict]
    soft_notes: list[dict]
    typed_claims_audit: list[dict]


class StructuredDeliveryV3(VerificationResult):
    epistemic_banner: EpistemicBanner
    evidence_tables: list[dict]
    narrative_synthesis: str


def deliver_v3(answer, receipts, typed_claims=None, *, prior_receipts=None, prior_refs=None, ws=None):
    from .verifier import verify_delivery_v3
    result = verify_delivery_v3(answer, receipts, typed_claims, prior_receipts=prior_receipts,
                                prior_refs=prior_refs, ws=ws)
    evidence = receipts or [r for r in prior_receipts or [] if r.receipt_id[1:] in (prior_refs or [])]
    banner = EpistemicBanner(
        **{k: v for k, v in CFG["metadata"].items() if k != "knowledge_kind"},
        evidence_levels=list(dict.fromkeys(r.authority_level for r in evidence)) or ["general_knowledge"],
        missing_fields=sorted({s for r in evidence for s in r.missing_fields + [f"{y}年缺预测" for y in r.missing_years]}),
        voi_recommendations=list(dict.fromkeys(s for r in evidence for s in r.voi_recommendations)),
        disclaimers=["仅供研究辅助决策，参考费用不代表结算价，暴露覆盖不代表因果改善，不构成批复或派工。"]
                    if evidence else ["通用工程知识，未核实本地路况。"])
    tables = [{**r.structured_table, "source_ref": r.receipt_id, "tool_name": r.tool_name,
               "provenance_sha256": r.provenance_sha256, "summary": r.summary_text,
               "epistemic_tags": r.epistemic_tags, "missing_years": r.missing_years,
               "allowed_years": r.allowed_years, "numeric_facts": r.numeric_facts} for r in evidence]
    return StructuredDeliveryV3(**result.model_dump(), epistemic_banner=banner, evidence_tables=tables,
                                narrative_synthesis="" if result.hard_violations else answer)
