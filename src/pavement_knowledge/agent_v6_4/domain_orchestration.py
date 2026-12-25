"""Host-side protocol. Specialist functions are sequential, read-only projections of existing V6 roles."""
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType
from typing import Literal

from pydantic import Field

from ..agent_v6.guardrails import Delivery
from ..agent_v6.schemas import ScopeBinding, Strict, canonical
from ..agent_v6.subagents import ROLE_TOOL_ALLOWLIST, Role, SubagentTaskSpec, VersionBinding
from . import road_engineering_primitives as road
from .stack_unification import ROOT, load_research_stack_summary

STAGES = ("diagnose", "safety_precheck", "dual_forecast", "optimize_and_voi", "l1_l2_l3_deliver")
Level = Literal["L1", "L2", "L3"]
SKILLS = ROOT / "configs/agent_v6_4/skills"


@dataclass(frozen=True, slots=True)
class SpecialistProfile:
    name: str
    role: Role
    stage: str

    @property
    def tools(self):
        return ROLE_TOOL_ALLOWLIST[self.role]

    def bind(self, binding: VersionBinding, scope: ScopeBinding, prefix: str, *, artifacts=(), candidate=None):
        """Construct a native handoff only. Authority, wire and dispatch remain with V6."""
        if binding.stack_profile != "research_v4":
            raise ValueError("research_v4 binding required")
        if self.role == "delivery_reviewer" and (candidate is None or not artifacts):
            raise ValueError("review_candidate_required")
        if candidate is not None and not Delivery.model_validate(candidate).references() <= set(artifacts):
            raise ValueError("review_scope_mismatch")
        return SubagentTaskSpec(role=self.role, goal=self.name, scope=scope, depth=1,
                                binding=binding, parent_prefix_sha256=prefix,
                                input_artifact_ids=list(artifacts), candidate_delivery=candidate)


SPECIALISTS = MappingProxyType({p.name: p for p in (
    SpecialistProfile("pavement_diagnostics_specialist", "evidence_auditor", STAGES[0]),
    SpecialistProfile("normative_safety_specialist", "normative_case_analyst", STAGES[1]),
    SpecialistProfile("portfolio_risk_voi_specialist", "delivery_reviewer", STAGES[3]),
)})


def route_complexity(level: Level):
    if level not in ("L1", "L2", "L3"):
        raise ValueError("invalid decision level")
    return dict(level=level, mode="single" if level == "L1" else "multi_specialist",
                specialists=[] if level == "L1" else list(SPECIALISTS), depth=0 if level == "L1" else 1)


class DecisionRequest(Strict):
    level: Level
    as_of_year: int = Field(ge=1900)
    intervals: list[list[int | str]] = Field(default_factory=list)
    other_intervals: list[list[int | str]] = Field(default_factory=list)
    operation: Literal["union", "intersection", "difference"] = "union"
    lane_width_m: float = Field(default=road.ROAD["lane_width_m"]["value"], gt=0)
    lane_count: int = Field(default=1, gt=0)
    milling_depth_mm: float = Field(default=0, ge=0)
    overlay_depth_mm: float = Field(default=0, ge=0)
    structure_type: Literal["unknown", "road", "tunnel", "bridge"] = "unknown"
    treatment_type: Literal["unknown", "functional_overlay", "mill_and_repave", "seal"] = "unknown"
    unit_price_yuan_m2: float | None = Field(None, ge=0)
    distress_scope: list[int] | None = Field(None, min_length=2, max_length=2)
    cells: list[road.DistressCell] = Field(default_factory=list)
    cross_section: road.CrossSection = Field(default_factory=road.CrossSection)
    artifact_rows: list[dict] = Field(default_factory=list)
    plan_claims: dict | None = None


def diagnose(case):
    result = {}
    if case.intervals or case.other_intervals:
        result["quantities"] = road.compute_stake_interval_quantities(**case.model_dump(include={
            "intervals", "other_intervals", "operation", "lane_width_m", "lane_count",
            "milling_depth_mm", "overlay_depth_mm", "unit_price_yuan_m2"}))
    if case.distress_scope is not None:
        result["coverage"] = road.audit_distress_spatial_coverage(case.distress_scope, case.cells)
    elif case.cells:
        raise ValueError("missing distress scope")
    if case.plan_claims is not None:
        result["audit"] = road.audit_plan_numeric_and_spatial_consistency(case.artifact_rows, case.plan_claims)
    return result


def safety_precheck(case):
    result = road.verify_workzone_and_clearance_preconditions(case.cross_section,
        milling_depth_mm=case.milling_depth_mm, overlay_depth_mm=case.overlay_depth_mm)
    # JTG 5142-2019 §12.1.4 applies to the treatment, including equal-depth replacement.
    treatment = case.treatment_type
    if treatment == "unknown" and case.overlay_depth_mm:
        treatment = "mill_and_repave" if case.milling_depth_mm else "functional_overlay"
    checks = []
    if case.structure_type == "unknown":
        checks.append("structure_pending_review")
    if case.structure_type == "tunnel" and treatment in {"functional_overlay", "mill_and_repave"}:
        checks.append("net_headroom_check")
    if case.structure_type == "bridge":
        if treatment in {"functional_overlay", "seal"}:
            checks.append("bridge_load_check")
        elif treatment == "mill_and_repave":
            checks.append("bridge_thickness_check")
            if case.overlay_depth_mm > case.milling_depth_mm:
                checks.append("bridge_load_check")
    return dict(result, structure_checks=checks)


def review_portfolio(d):
    """Compare like-for-like published alternatives. This role cannot run the solver."""
    return dict(budget_slack_yuan=d["budget_yuan"] - sum(d["annual_spend"]),
                annual_reconciled=abs(sum(d["annual_spend"]) - d["spend_yuan"]) <= .01,
                minimax=min(d["regret"], key=lambda r: r["worst_regret_yuan"])["strategy"],
                cvar=min(d["regret"], key=lambda r: r["cvar_regret_yuan"])["strategy"],
                top_evsi=max(d["evsi_packages"], key=lambda r: r["evsi_yuan"])["package_id"],
                net_positive=sum(r["net_value_yuan"] > 0 for r in d["evsi_packages"]),
                voi_ordered=all(0 <= r["evsi_yuan"] <= d["evpi_yuan"] for r in d["evsi_packages"]),
                undetermined_years=sum(r["mean_pqi_status"] == "undetermined" for r in d["jtg5110_manski_bounds"]))


@cache
def _verified_content():
    # Cache only the immutable serialization of a separately verified local snapshot.
    return canonical(load_research_stack_summary())


def run_protocol(request: DecisionRequest | dict, *, summary=None):
    case = DecisionRequest.model_validate(request)
    route = route_complexity(case.level)
    if summary is None:
        summary = load_research_stack_summary()
    elif canonical(summary) != _verified_content():
        raise ValueError("invalid research stack")
    if summary["prediction"]["as_of_year"] != case.as_of_year:
        raise ValueError("snapshot cutoff mismatch")
    facts = diagnose(case)
    facts["regions"] = summary["knowledge"]["evidence_regions"]
    safety = safety_precheck(case)
    p, d = summary["prediction"], summary["decision"]
    forecast = {k: p[k] for k in ("as_of_year", "knowledge_kind", "dual_track", "joint_n", "joint_adjusted_n",
                                  "joint_subset_violations", "copula", "joint_event", "pci_fallback")}
    portfolio = dict(plan_id=d["plan_id"], spend_yuan=d["spend_yuan"], evpi_yuan=d["evpi_yuan"])
    if route["specialists"]:
        portfolio.update(review_portfolio(d))
    delivery = dict(L1="screening", L2=safety["required_field_verification_items"],
                    L3="design_verification_required", status="partial")
    stages = dict(zip(STAGES, (facts, safety, forecast, portfolio, delivery), strict=True))
    reviews = {name: dict(role=SPECIALISTS[name].role, depth=1, stage=SPECIALISTS[name].stage,
                          findings=stages[SPECIALISTS[name].stage]) for name in route["specialists"]}
    return dict(route=route, stages=stages, reviews=reviews,
                metadata={k: summary[k] for k in ("stack_profile", "manifest_sha256", "advisory_only",
                          "not_administrative_approval", "is_reference_cost_only")})
