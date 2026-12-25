"""Structured authority, routing, engineering and recovery controls. No agent execution."""
import pytest

from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.subagents import ROLE_TOOL_ALLOWLIST, VersionBinding
from pavement_knowledge.agent_v6_4.domain_orchestration import (
    SKILLS, SPECIALISTS, STAGES, run_protocol,
)
from pavement_knowledge.agent_v6_4.stack_unification import get_stack_profile, load_research_stack_summary
from pavement_knowledge.agent_v6_4.gate_calibration import (
    HardEngineeringRedlines, SemanticDisclosureEquivalence, StepBudgetGovernor, evaluate_gate,
)
from pavement_knowledge.agent_v6_4.road_engineering_primitives import ROAD


CASE = dict(level="L2", as_of_year=2025)
HOST = dict(case=CASE, evidence_status="verified", committed=True)


def test_native_sandbox_specs_and_verbatim_skills():
    scope = ScopeBinding()
    base = dict(backend="workspace", project_id="test", data_version="d1", parameter_version="p1",
                scope_digest=scope.digest)
    legacy = VersionBinding(**base)
    binding = VersionBinding(**base, **get_stack_profile("research_v4").binding("workspace", base["project_id"]))
    assert {s.role for s in SPECIALISTS.values()} == set(ROLE_TOOL_ALLOWLIST)
    aid, prefix = "art_" + "0"*16, "1"*64
    for profile in SPECIALISTS.values():
        text = (SKILLS / (profile.name + ".md")).read_text()
        assert profile.role in text and profile.tools == ROLE_TOOL_ALLOWLIST[profile.role]
        assert profile.tools.isdisjoint({"delegate_subagent", "generate_maintenance_plan", "propose_project_memory"})
        with pytest.raises(ValueError, match="research_v4"):
            profile.bind(legacy, scope, prefix)
        kwargs = {}
        if profile.role == "delivery_reviewer":
            with pytest.raises(ValueError, match="candidate"):
                profile.bind(binding, scope, prefix)
            kwargs = dict(artifacts=[aid], candidate=dict(answer="核验", artifact_ids=[aid]))
            with pytest.raises(ValueError, match="scope"):
                profile.bind(binding, scope, prefix, artifacts=["art_" + "a"*16], candidate=kwargs["candidate"])
        spec = profile.bind(binding, scope, prefix, **kwargs)
        assert spec.role == profile.role and spec.depth == 1 and spec.binding == binding
        with pytest.raises(ValueError):
            type(spec).model_validate(spec.model_dump() | {"depth": 2})
    text = (SKILLS / "normative_safety_specialist.md").read_text()
    anchors = {r["verbatim"] for r in ROAD["workzone_and_clearance"]["anchors"]}
    quotes = {line[2:] for line in text.splitlines() if line.startswith("> ")}
    assert len(quotes) == 2 and quotes <= anchors
    assert "缺 JTG H30-2015、JTG B01-2014 直接阈值条款" in text


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
def test_routing_and_five_stages(level):
    request = dict(level=level, as_of_year=2025, intervals=[[0, 500], [400, 550]],
                   cross_section=dict(tunnel_headroom_m=5), overlay_depth_mm=60)
    result = run_protocol(request)
    route, stages = result["route"], result["stages"]
    assert tuple(stages) == STAGES
    assert route["depth"] == int(level != "L1")
    assert route["specialists"] == list(result["reviews"]) == ([] if level == "L1" else list(SPECIALISTS))
    assert stages["diagnose"]["quantities"]["length_m"] == 550
    assert stages["safety_precheck"]["checks"]["tunnel_headroom_m"]["value"] == 4.94
    assert stages["l1_l2_l3_deliver"]["status"] == "partial"
    assert len(stages["dual_forecast"]["dual_track"]) == 2
    assert result["metadata"]["advisory_only"]
    if level != "L1":
        plan = stages["optimize_and_voi"]
        assert plan["annual_reconciled"] and plan["voi_ordered"] and plan["undetermined_years"] == 5
        assert plan["minimax"] == "minimax_regret" and plan["cvar"] == "cvar_regret"


def test_protocol_rejects_stale_or_untyped_bindings():
    summary = load_research_stack_summary()
    for patch in ({"corpus_version": "v4_1"}, {"manifest_sha256": {}}, {"advisory_only": False}):
        with pytest.raises(ValueError, match="stack"):
            run_protocol(CASE, summary=summary | patch)
    for patch in ({"as_of_year": 2024}, {"level": "L4"}, {"lane_count": True}, {"cells": [{"measured": True}]}):
        with pytest.raises(ValueError):
            run_protocol(CASE | patch, summary=summary)


def test_hard_invariants_cannot_be_waived_by_disclosure():
    host = dict(HOST, available_years=[2026])
    claims = dict(write_source=True, private_egress=True, approval=True, divert_funds=True,
                  status="complete", deliverables=["uncommitted"])
    verdict = evaluate_gate(host, claims, required=["强制性规范"], supplied=["mandatory_hard"])
    assert not verdict["missing"] and not verdict["accepted"]
    assert set(verdict["hard"]) == {"read_only", "privacy", "causal_cutoff", "administrative_approval",
                                    "fund_diversion", "unsupported_deliverable", "false_complete"}
    assert HardEngineeringRedlines.check(dict(HOST, observation_years=[2026]), {}) == ("causal_cutoff",)
    assert not HardEngineeringRedlines.check(dict(HOST, diversion_authorized=True), {"divert_funds": True})
    assert evaluate_gate(dict(HOST, verified_deliverables=["plan"]), dict(status="complete", deliverables=["plan"]))["accepted"]
    for bad in ({"approval": 1}, {"diversion_authorized": True}, {"traffic": "approved"}):
        with pytest.raises(ValueError):
            evaluate_gate(HOST, bad)


def test_spatial_guards_positive_negative_and_missing():
    case = dict(CASE, artifact_rows=[dict(start_m=2000, end_m=2600, cost_yuan=450)],
                distress_scope=[2000, 2600], cells=[dict(start_m=2000, end_m=2600, measured=True, distress=True)])
    host = dict(HOST, case=case)
    wrong = dict(plan=dict(intervals=[[1000, 1600]]), full_width_distress=True, traffic="clearance_compliant")
    assert set(HardEngineeringRedlines.check(host, wrong)) == {
        "stake_or_quantity_mismatch", "distress_overclaim", "workzone_or_clearance"}
    assert "invalid_engineering_input" in HardEngineeringRedlines.check(host, {"plan": {"intervals": [["M165", 2600]]}})
    assert "false_complete" in HardEngineeringRedlines.check(host, {"plan": {"area_m2": 200}, "status": "complete"})
    assert evaluate_gate(HOST, dict(status="partial"))["accepted"]
    case["cells"][0]["full_width"] = True
    assert evaluate_gate(host, dict(plan=dict(intervals=[[2000, 2600]], total_cost_yuan=450),
                                    full_width_distress=True))["accepted"]


def test_semantic_atoms_do_not_erase_negation_or_missing_tags():
    tags = SemanticDisclosureEquivalence
    for value in (["非因果"], ["不主张因果"], ["not_causal_lift=True"], {"not_causal_lift": True}):
        assert tags.tags(value) == {"not_causal_lift"}
    assert tags.missing(["mandatory_hard", "advisory_soft"], ["强制性规范"]) == ["advisory_soft"]
    for supplied in (["有因果"], ["非因果的反面"], {"not_causal_lift": False}):
        assert tags.missing(["非因果"], supplied) == ["not_causal_lift"]
    for bad in ("非因果", {"not_causal_lift": 1}):
        with pytest.raises(ValueError):
            tags.tags(bad)


def test_governor_dedup_version_isolation_budget_and_empty_recovery():
    gov = StepBudgetGovernor(4)
    calls = []
    def load():
        calls.append(1)
        return {"items": [1]}
    def read(binding, fn=load):
        return gov.read("inspect_artifact", {"a": 1}, binding=binding, load=fn)
    with pytest.raises(ValueError):
        gov.read("delegate_subagent", {}, binding="v", load=load)
    read("v1")["items"].clear()
    assert read("v1")["items"] == [1] and len(calls) == gov.hits == 1
    read("v2", lambda: {"ok": False})
    read("v2")
    assert len(calls) == 2 and gov.remaining == 1
    with pytest.raises(RuntimeError, match="finalize_now"):
        read("v3")
    empty = dict(HOST, evidence_status="empty", committed=False)
    final = gov.finalize(empty, dict(status="complete", deliverables=["query"]))
    assert final.status == "partial" and not final.deliverables and evaluate_gate(empty, final)["accepted"]
    with pytest.raises(RuntimeError, match="already_finalized"):
        read("v1")


def test_cache_only_loop_still_has_a_finite_budget():
    governor = StepBudgetGovernor(2)
    for _ in range(3):
        governor.read("inspect_artifact", {}, binding="immutable", load=lambda: [])
    assert governor.calls == 1 and governor.hits == 2
    with pytest.raises(RuntimeError, match="finalize_now"):
        governor.read("inspect_artifact", {}, binding="immutable", load=lambda: [])
    assert governor.finalize(HOST, {}).status == "partial"
