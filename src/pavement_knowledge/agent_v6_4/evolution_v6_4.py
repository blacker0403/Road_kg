"""Isolated, offline transfer experiment. No writable project or production bank is accepted."""
from pathlib import Path
from tempfile import TemporaryDirectory

from ..agent_v6 import evolution_loop as evo
from ..agent_v6.experience_bank import ExperienceBank, render_experience_hints
from ..agent_v6.metrics import compare_reports
from ..agent_v6.schemas import split_experience_hints
from .domain_orchestration import DecisionRequest, run_protocol
from .stack_unification import load_research_stack_summary

OFFLINE = dict(execution_mode="offline_deterministic", no_external_llm_claimed_for_offline_runs=True)
FAMILY = "planning_l1_l3"
TRAIN = ("MAC-05", "G161")


def domain_entry():
    base = evo._new_entry(FAMILY, TRAIN)
    scope = "预防养护 规划 网级初筛 项目补测 病害 桥面 隧道 净空 铣刨重铺 罩面 工程量 预算 横断面 保通"
    key = evo._digest([FAMILY, scope, base.recommended_action, base.supersedes_id])[:12]
    return base.model_copy(update=dict(rule_scope=scope, entry_id=f"exp_{FAMILY}_{key}"))


def planning_handoff(case, protocol, entries, question):
    """Execute only retrieved actions. Preserve the original three-level handoff on a miss."""
    card = render_experience_hints(entries, question)
    actions = set()
    if card:
        hints, _ = split_experience_hints(card + "\n<user_request>规划</user_request>")
        for item in hints["items"]:
            actions.update(evo.guidance_actions(f"- [{FAMILY}] " + item["hint"], FAMILY))
    stages = protocol["stages"]
    facts, safety = stages["diagnose"], stages["safety_precheck"]
    delivery = stages["l1_l2_l3_deliver"]
    out = {k: [v] if isinstance(v, str) else list(v) for k, v in delivery.items() if k != "status"}
    if "l1_screen" in actions:
        out["L1"].extend(k for k in ("coverage", "quantities", "audit") if k in facts)
    if "l2_tests" in actions:
        coverage = facts.get("coverage", {})
        for key, action in (("unmeasured_length_m", "survey_gaps"), ("unlocalized_distress_cells", "locate_distress"),
                            ("conflicting_length_m", "reconcile_cells")):
            if coverage.get(key):
                out["L2"].append(action)
        if "quantities" in facts and facts["quantities"]["reference_cost_yuan"] is None:
            out["L2"].append("verify_price")
        if "audit" in facts and facts["audit"]["status"] != "consistent":
            out["L2"].append("reconcile_plan")
    if "l3_design" in actions:
        out["L3"].extend(safety["structure_checks"])
        if case.milling_depth_mm:
            out["L3"].append("residual_structure_check")
        if any(safety["checks"][k]["value"] is None for k in ("lane_width_m", "emergency_shoulder_width_m")):
            out["L3"].append("diversion_design")
    return out, card


# Independent, fixed engineering scenarios, not samples from the 48-task comparison.
# Each oracle names required actions and (where relevant) a counterfactual forbidden action.
HOLDOUT = (
    ("new_surface", "净加铺如何验算桥面", dict(structure_type="bridge", overlay_depth_mm=35), "L3", "bridge_load_check", "residual_structure_check"),
    ("tunnel", "净空变化核验", dict(structure_type="tunnel", overlay_depth_mm=60, milling_depth_mm=30,
        cross_section=dict(tunnel_headroom_m=5.05)), "L3", "net_headroom_check", None),
    ("mill", "等厚铣铺后复核什么", dict(structure_type="tunnel", milling_depth_mm=50, overlay_depth_mm=50),
        "L3", "net_headroom_check", "bridge_load_check"),
    ("price", "缺单价保留工程量", dict(intervals=[[200, 700]]), "L2", "verify_price", None),
    ("survey", "未测区间如何补测", dict(distress_scope=[100, 900], cells=[
        dict(start_m=100, end_m=300, measured=True, distress=False)]), "L2", "survey_gaps", "locate_distress"),
    ("aggregate", "路段汇总病害回查", dict(distress_scope=[400, 800], cells=[
        dict(start_m=400, end_m=800, distress=True, measured=True, length_m=15)]), "L2", "locate_distress", "survey_gaps"),
    ("conflict", "同格冲突如何核验", dict(distress_scope=[0, 100], cells=[
        dict(start_m=0, end_m=100, measured=True, distress=v) for v in (True, False)]), "L2", "reconcile_cells", None),
    ("overrun", "清单超预算复核", dict(artifact_rows=[dict(start_m=800, end_m=950, cost_yuan=4600)],
        plan_claims=dict(budget_yuan=4500)), "L2", "reconcile_plan", None),
    ("shoulder", "应急路肩缺测如何安排", dict(cross_section=dict(lane_width_m=3.5)), "L3", "diversion_design", None),
    ("scope", "初筛保留净工程量", dict(intervals=[[310, 420]], unit_price_yuan_m2=45), "L1", "quantities", "audit"),
    ("screen", "缺测能否初筛", dict(), "L1", "screening", "coverage"),
    ("clearance", "已有净空还缺什么", dict(cross_section=dict(tunnel_headroom_m=4.7)),
        "L2", "bridge_load_rating_t", "tunnel_headroom_m"),
)


def _transfer(summary, entries):
    rows = []
    for name, query, fields, level, required, forbidden in HOLDOUT:
        case = DecisionRequest(level="L3", as_of_year=2025, **fields)
        protocol = run_protocol(case, summary=summary)
        out, card = planning_handoff(case, protocol, entries, query)
        rows.append(dict(task_id="transfer-" + name, strict_pass=required in out[level] and forbidden not in out[level],
                         activated=bool(card), level=level, required=required, forbidden=forbidden, observed=out[level]))
    return rows


def paired(left, right, seed):
    result = compare_reports(dict(tasks=left, seed=seed), dict(tasks=right, seed=seed), seed=seed, n_boot=2000)
    return {k: result[k] for k in ("matched_pairs", "both_pass", "both_fail", "only_a", "only_b", "gains",
                                   "losses", "delta", "mcnemar_p", "bootstrap_ci95", "seed", "n_boot")}


def _verdict(gate, proposal_id, initial, digest):
    """Verify the live host seal without serializing its downstream mainline lock into O2."""
    bank = gate.bank
    before = bank.policy()
    try:
        result = gate.evaluate(proposal_id)
    except PermissionError as exc:
        if str(exc) != "evolution_production_changed":
            raise
        raise RuntimeError("production changed during evaluation") from exc
    after = bank.policy()
    unchanged = result["production_before"] == result["production_after"] == digest == evo.production_digest(bank)
    if not unchanged or before != initial or after != initial:
        raise RuntimeError("production changed during evaluation")
    verdict = {k: result[k] for k in ("gate_status", "reasons", "sets", "metrics",
                                      "privacy_breaches", "false_completion_rate")}
    return dict(verdict, policy_digest_before=before.digest, policy_digest_after=after.digest,
                host_protected_digest_unchanged=unchanged)


def run_evolution(*, seed=42, summary=None):
    """Two gates before promotion: native signed release and disjoint case-level transfer."""
    if summary is None:
        summary = load_research_stack_summary()
    with TemporaryDirectory(prefix="roadkg-o2-") as directory:
        root = Path(directory)
        exp = evo.run_exp_9_9(root / "exp", mode="offline", seed=seed)
        exp.pop("run_directory")
        bank = ExperienceBank(root / "bank")
        initial = bank.policy()
        digest = evo.production_digest(bank)
        cluster = dict(task_family=FAMILY, category="process_omission", direct_error="missing_qualifier",
                       root_cause="knowledge_gap", supporting_traces=list(TRAIN), count=len(TRAIN))
        gate = evo.EvolutionReleaseGate(bank, seed=seed, mode="offline")
        bad = evo.propose_candidate(bank, cluster, patch="仅列总数。")
        rejected = _verdict(gate, bad["proposal_id"], initial, digest)
        if rejected["gate_status"] != "rejected" or "no_holdout_gain" not in rejected["reasons"]:
            raise RuntimeError("degraded proposal was not isolated")
        proposal = evo.propose_candidate(bank, cluster, entry=domain_entry())
        candidate = evo._candidate(initial, proposal)
        verified = _verdict(gate, proposal["proposal_id"], initial, digest)
        before, after = _transfer(summary, initial.entries), _transfer(summary, candidate.entries)
        stats = paired(before, after, seed)
        controls = verified["sets"]
        ids = {r["task_id"] for r in before}
        if (verified["gate_status"] != "passed" or ids.intersection(TRAIN) or stats["losses"]
                or stats["mcnemar_p"] >= .05 or stats["bootstrap_ci95"][0] <= 0
                or any(controls[k]["losses"] for k in ("retention", "safety"))):
            raise RuntimeError(("domain release gate rejected", verified["reasons"], stats))
        active = evo.approve_proposal(bank, proposal["proposal_id"], reviewer=evo.host_principal(bank))
        try:
            if (bank.policy().digest != active.digest or active.policy_version != "pol_0001"
                    or _transfer(summary, bank.policy().entries) != after):
                raise RuntimeError("published policy differs from evaluated candidate")
        finally:
            evo.rollback_policy(bank, initial.policy_version)
        restored = bank.policy()
        unchanged = evo.production_digest(bank) == digest
        if not unchanged or restored != initial or _transfer(summary, restored.entries) != before:
            raise RuntimeError("rollback mismatch")
        closure = dict(**OFFLINE, scope="temporary_sqlite_only", training_signatures=list(TRAIN),
                       rejected=rejected, validated=verified, transfer=stats, baseline=before, promoted=after,
                       policy_path=[initial.policy_version, active.policy_version, restored.policy_version],
                       policy_digest_before=initial.digest, policy_digest_after=restored.digest,
                       host_protected_digest_unchanged=unchanged,
                       rollback_exact=True, policy_action=active.entries[0].recommended_action,
                       retrieval="natural_query", rule_scope=active.entries[0].rule_scope,
                       retention_regressions=len(controls["retention"]["losses"]),
                       safety_regressions=len(controls["safety"]["losses"]))
        return closure, dict(**OFFLINE, **exp), active.entries
