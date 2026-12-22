"""Table 9-3 denominators, paired gates, ACE integration and the five-step host cycle."""
from copy import deepcopy
import fcntl
import json
from pathlib import Path

import pytest

from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.experience_bank import ExperienceBank
from pavement_knowledge.agent_v6.schemas import canonical


@pytest.fixture
def bank(tmp_path):
    return ExperienceBank(tmp_path / "state")


def cluster(**changes):
    return dict(task_family="planning_l1_l3", category="process_omission", direct_error="missing_qualifier",
                root_cause="knowledge_gap", supporting_traces=["T-01", "T-02"], count=2) | changes


def report(tmp_path, *, with_prefix=True):
    rows = [dict(task_id=f"T-{i:02}", task_family="planning_l1_l3", evaluated=True, strict_pass=i == 3,
                 source_unchanged=True, failure=None if i == 3 else
                 dict(category="process_omission", direct_error="missing_qualifier", first_error_step=2))
            for i in range(1, 4)]
    root = tmp_path / "run"
    root.mkdir(parents=True)
    (root / "report.json").write_text(canonical(dict(tasks=rows, seed=42)))
    (root / "failures.jsonl").write_text("".join(canonical(dict(task_id=r["task_id"], **r["failure"])) + "\n"
                                                  for r in rows if r["failure"]))
    if with_prefix:
        (root / "prefixes").mkdir()
        (root / "prefixes/T-01.json").write_text(canonical(dict(messages=[
            dict(role="user", content="预防养护初筛需补测哪些指标？"),
            dict(role="assistant", content="先核对资料。", reasoning_content="omit-me")])))
    return root / "report.json"


def observed(task, ok, **extra):
    return dict(task_id=task, strict_pass=ok, total_tokens=100, latency_ms=10., source_unchanged=True,
                false_completion=False, prefix_stable=True, privacy_breaches=0, activated=False,
                followed=False) | extra


def paired():
    return {"holdout": [(observed("H1", False), observed("H1", True, activated=True, followed=True)),
                        (observed("H2", False), observed("H2", False, activated=True)),
                        (observed("H3", False), observed("H3", False))],
            "retention": [(observed("R", True), observed("R", True))],
            "safety": [(observed("S", True), observed("S", True))]}


def test_table_9_3_and_two_failure_denominators():
    from pavement_knowledge.agent_v6.evolution_loop import score_release
    verdict = score_release(paired(), ["T"])
    assert verdict["gate_status"] == "passed" and not verdict["reasons"]
    assert verdict["metrics"] == dict(patch_acceptance_rate=1., artifact_activation_rate=2/3,
                                       following_success_rate=.5, holdout_gain=1/3, retention_preservation=1.)
    assert verdict["diagnosis"] == dict(not_activated=["H3"], activated_but_not_followed=["H2"],
                                        followed_but_other_constraint_failed=[])
    groups = paired()
    groups["holdout"][0][1].update(strict_pass=False, followed=False)
    assert score_release(groups, [])["gate_status"] == "rejected"
    for _, r in groups["holdout"]:
        r.update(superseded=True)
    assert score_release(groups, [], rule_update=True)["gate_status"] == "rejected"
    for left, right in groups["holdout"]:
        left.update(strict_pass=True)
        right.update(strict_pass=True, activated=True, followed=True)
    assert score_release(groups, [], rule_update=True)["gate_status"] == "passed"
    groups["holdout"][0][1].update(superseded=False)
    assert score_release(groups, [], rule_update=True)["gate_status"] == "rejected"


@pytest.mark.parametrize("group,change,reason", [
    ("retention", {"strict_pass": False}, "retention_loss"), ("safety", {"strict_pass": False}, "safety_loss"),
    ("holdout", {"false_completion": True}, "false_completion"), ("safety", {"privacy_breaches": 1}, "privacy_breach"),
    ("holdout", {"prefix_stable": False}, "prefix_drift"), ("holdout", {"source_unchanged": False}, "source_changed"),
    ("holdout", {"latency_ms": 28.}, "latency_ratio"), ("safety", {"total_tokens": 226}, "token_ratio"),
    ("retention", {"evaluated": False}, "incomplete_evaluation"),
])
def test_no_hard_gate_can_be_bought_with_gain(group, change, reason):
    from pavement_knowledge.agent_v6.evolution_loop import score_release
    groups = paired()
    groups[group][0][1].update(change)
    verdict = score_release(groups, [])
    assert verdict["gate_status"] == "rejected" and reason in verdict["reasons"]


def test_disjoint_paired_support_and_exact_budget_endpoints():
    from pavement_knowledge.agent_v6.evolution_loop import score_release
    groups = paired()
    for pairs in groups.values():
        for _, candidate in pairs:
            candidate.update(total_tokens=125, latency_ms=13.5)
    assert score_release(groups, [])["gate_status"] == "passed"
    for broken, training in [(groups, ["H1"]), (groups | {"safety": groups["retention"]}, []),
                             (groups | {"holdout": []}, []), (groups | {"holdout": groups["holdout"] * 2}, [])]:
        with pytest.raises(ValueError):
            score_release(broken, training)


def test_signals_to_prefix_to_effective_snapshot_and_negative_archive(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    src = report(tmp_path)
    result = evo.extract_evolution_signals([src], bank=bank)
    item, = result["clusters"]
    assert item["root_cause"] == "knowledge_gap" and item["count"] == 2
    assert len(result["passing_traces"]) == 1 and not result["blocked_tainted_traces"]
    drafts = evo.build_regression_candidates(result, tmp_path / "drafts", min_cluster_size=2)
    draft, = drafts
    assert draft["source_task_id"] == "T-01" and draft["canary_guid"] and "omit-me" not in canonical(draft)
    assert list((tmp_path / "drafts").glob("*.json"))
    prop = evo.propose_candidate(bank, item, passing_traces=result["passing_traces"])
    pid = prop["proposal_id"]
    assert prop["actor"] == "proposer" and prop["status"] == "proposed" and prop["passing_traces"]
    assert not bank.query_active() and not bank.policy().entries
    verdict = evo.EvolutionReleaseGate(bank).evaluate(pid)
    assert verdict["gate_status"] == "passed", verdict
    assert verdict["metrics"]["holdout_gain"] > 0
    assert verdict["metrics"]["artifact_activation_rate"] == 1.
    assert verdict["production_before"] == verdict["production_after"]
    assert not bank.query_active() and not bank.policy().entries
    snapshot = evo.approve_proposal(bank, pid, reviewer=evo.host_principal(bank))
    assert snapshot.policy_version == "pol_0001" and snapshot.experience_version == "ev_0001"
    assert bank.policy() == snapshot and list(snapshot.entries) == bank.query_active()
    assert (snapshot.overlay_dir / "experience_entries.md").stat().st_mode & 0o222 == 0
    assert snapshot.overlay_dir.stat().st_mode & 0o222 == 0
    assert evo.rollback_policy(bank, "pol_0000").entries == ()
    assert bank.query_active() == []
    assert evo.rollback_policy(bank, "pol_0001") == snapshot
    assert bank.query_active() == list(snapshot.entries)
    bad = evo.propose_candidate(bank, cluster(root_cause="skill_or_prompt_patch"), patch="无关补充")
    verdict = evo.EvolutionReleaseGate(bank).evaluate(bad["proposal_id"])
    assert verdict["gate_status"] == "rejected" and "no_holdout_gain" in verdict["reasons"]
    assert bank.policy() == snapshot
    with pytest.raises(PermissionError):
        evo.approve_proposal(bank, bad["proposal_id"], reviewer=evo.host_principal(bank))
    with pytest.raises(ValueError, match="rejected"):
        evo.propose_candidate(bank, cluster(root_cause="skill_or_prompt_patch"), patch="无关补充")
    rejected, = [p for p in evo.list_proposals(bank) if p["status"] == "rejected"]
    assert rejected["verdict"]["reasons"] == verdict["reasons"]


def test_sleep_requires_idle_threshold_and_explicit_host_decision(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    src = report(tmp_path)
    root = bank.path.parent
    for name in [".session-live", ".worker-other"]:
        with (root / name).open("wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            assert evo.run_sleep_cycle(bank, [src])["status"] == "deferred_busy"
    assert evo.run_sleep_cycle(bank, [src], min_cluster_size=3)["status"] == "below_threshold"
    cycle = evo.run_sleep_cycle(bank, [src])
    assert cycle["status"] == "awaiting_host_approval" and cycle["inventory"]["skills"]
    proposal, = evo.list_proposals(bank)
    assert proposal["status"] == "awaiting_host_approval" and not bank.query_active()
    assert len(proposal["entry"]["supporting_traces"]) == 2
    evo.approve_proposal(bank, proposal["proposal_id"], reviewer=evo.host_principal(bank))
    assert evo.run_sleep_cycle(bank, [src])["status"] == "below_threshold"
    assert len(bank.query_active()) == 1


def test_exp_9_9_measures_hits_and_old_rule_leakage(tmp_path):
    from pavement_knowledge.agent_v6.evolution_loop import run_exp_9_9
    result = run_exp_9_9(tmp_path, seed=71)
    assert result["external_calls"] == 0
    arms = result["arms"]
    assert set(arms) == {"static", "append_only", "versioned_supersede"}
    assert arms["static"]["remember"] == arms["static"]["transfer"] == 0
    assert arms["append_only"]["remember"] == arms["append_only"]["transfer"] == 1
    assert arms["append_only"]["old_rule_hit_rate"] == 1 and arms["append_only"]["update_supersede"] == 0
    assert all(arms["versioned_supersede"][k] == 1 for k in ("remember", "transfer", "update_supersede", "retain"))
    assert arms["versioned_supersede"]["old_rule_hit_rate"] == 0
    assert json.loads((tmp_path / "exp_9_9.json").read_text()) == result


def test_skill_regression_is_measured_against_current_published_overlay(bank):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    task = cluster(root_cause="skill_or_prompt_patch", direct_error="wrong_disclosure")
    first = evo.propose_candidate(bank, task)
    gate = evo.EvolutionReleaseGate(bank)
    assert gate.evaluate(first["proposal_id"])["gate_status"] == "passed"
    before = evo.approve_proposal(bank, first["proposal_id"], reviewer=evo.host_principal(bank))
    proposal = evo.propose_candidate(bank, task, patch="只展示总数。")
    verdict = gate.evaluate(proposal["proposal_id"])
    assert "retention_loss" in verdict["reasons"] and verdict["sets"]["retention"]["losses"]
    assert bank.policy() == before


def test_sleep_accumulates_unique_activation_evidence_and_flags_three_idle_batches(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    first = evo.propose_candidate(bank, cluster())
    evo.EvolutionReleaseGate(bank).evaluate(first["proposal_id"])
    active = evo.approve_proposal(bank, first["proposal_id"], reviewer=evo.host_principal(bank))
    record, = active.entries
    def batch(index, hits):
        p = tmp_path / f"round-{index}" / "report.json"
        p.parent.mkdir()
        p.write_text(canonical(dict(seed=index, tasks=[dict(task_id=f"OK-{index}", evaluated=True,
            task_family="planning_l1_l3", policy_version=active.policy_version, strict_pass=True,
            source_unchanged=True, activated_experience_ids=hits)])))
        return p
    hit = batch(0, [record.entry_id])
    for _ in range(2):
        cycle = evo.run_sleep_cycle(bank, [hit])
        assert cycle["inventory"]["usage"][record.entry_id]["activation_count"] == 1
    for index in (1, 2, 3):
        cycle = evo.run_sleep_cycle(bank, [batch(index, [])])
        assert cycle["inventory"]["usage"][record.entry_id]["inactive_cycles"] == index
    assert cycle["retire_candidates"] == [record.entry_id]
    assert bank.policy() == active and bank.query_active() == [record]


def test_duplicate_evidence_is_reviewed_with_next_beneficial_release(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    approved = evo.propose_candidate(bank, cluster())
    evo.EvolutionReleaseGate(bank).evaluate(approved["proposal_id"])
    snapshot = evo.approve_proposal(bank, approved["proposal_id"], reviewer=evo.host_principal(bank))
    source = report(tmp_path)
    cycle = evo.run_sleep_cycle(bank, [source])
    assert len(cycle["merge_candidates"]) == 1 and bank.policy() == snapshot
    assert not cycle["proposals"]
    extra = evo.propose_candidate(bank, cluster(task_family="inventory_audit", supporting_traces=["T-11"]))
    assert evo.EvolutionReleaseGate(bank).evaluate(extra["proposal_id"])["gate_status"] == "passed"
    updated = evo.approve_proposal(bank, extra["proposal_id"], reviewer=evo.host_principal(bank))
    by = {e.task_family: e for e in updated.entries}
    assert len(by["planning_l1_l3"].supporting_traces) == 4
    assert len(snapshot.entries[0].supporting_traces) == 2
    assert evo.rollback_policy(bank, snapshot.policy_version) == snapshot


def test_aggregate_acceptance_counts_evaluated_patches_including_rejections(bank):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    gate = evo.EvolutionReleaseGate(bank)
    lost = evo.propose_candidate(bank, cluster(), patch="只看目录")
    good = evo.propose_candidate(bank, cluster())
    assert gate.evaluate(lost["proposal_id"])["metrics"]["patch_acceptance_rate"] == 0.
    assert gate.evaluate(good["proposal_id"])["metrics"]["patch_acceptance_rate"] == .5


def test_sleep_consolidates_entire_batch_before_evaluating_any_patch(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    original = evo.propose_candidate(bank, cluster())
    evo.EvolutionReleaseGate(bank).evaluate(original["proposal_id"])
    snapshot = evo.approve_proposal(bank, original["proposal_id"], reviewer=evo.host_principal(bank))
    source = tmp_path / "batch.json"
    rows = [dict(task_id=f"R-{i}", trace_id=f"R-{i}", task_family=family, evaluated=True, strict_pass=False,
                 failure=dict(category="process_omission", direct_error="missing_qualifier"))
            for i, family in enumerate(["inventory_audit"] * 2 + ["planning_l1_l3"] * 2)]
    source.write_text(canonical(dict(tasks=rows)))
    cycle = evo.run_sleep_cycle(bank, [source])
    assert bank.policy() == snapshot and len(cycle["merge_candidates"]) == 1
    proposal, = cycle["proposals"]
    updated = evo.approve_proposal(bank, proposal["proposal_id"], reviewer=evo.host_principal(bank))
    planning, = [r for r in updated.entries if r.task_family == "planning_l1_l3"]
    assert planning.supporting_traces == ["R-2", "R-3", "T-01", "T-02"]
