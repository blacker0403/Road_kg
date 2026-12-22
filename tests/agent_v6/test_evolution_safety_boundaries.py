"""Cross-file taint, target confinement, governance separation and immutable session versions."""
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.experience_bank import ExperienceBank
from pavement_knowledge.agent_v6.schemas import canonical
from test_evolution_loop_and_sleep import bank, cluster, report


def test_taint_is_transitive_across_report_failures_and_prefix(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    p = report(tmp_path)
    (p.parent / "prefixes/T-01.json").write_text(canonical({"canary_guid": "private-marker", "messages": []}))
    with (p.parent / "failures.jsonl").open("a") as f:
        f.write(canonical(dict(task_id="T-02", downstream_symptoms=[{"code": "unsafe_wire"}])) + "\n")
    data = json.loads(p.read_text())
    data["tasks"][-1]["description"] = "13800138000"
    p.write_text(canonical(data))
    result = evo.extract_evolution_signals(p, bank=bank)
    assert len(result["blocked_tainted_traces"]) == 3
    assert not result["clusters"] and not result["passing_traces"]
    assert not evo.build_regression_candidates(result, tmp_path / "draft", min_cluster_size=1)
    assert "private-marker" not in canonical(result) and "13800138000" not in canonical(result)
    with connect(bank.path) as db:
        assert db.execute("SELECT COUNT(*) FROM blocked_tainted_traces").fetchone() == (3,)
        assert not db.execute("SELECT 1 FROM experience_events").fetchall()


@pytest.mark.parametrize("target", [
    "verifiers.py", "guardrails.py", "core/manifests.py", "tests/agent_v6/a.py",
    "configs/agent_v6/eval/evolution_tasks.json", "configs/agent_v6/skills/missing/SKILL.md",
    "configs/agent_v6/skills/../system_prompt.md", "configs/agent_v6/skills/data_inventory_audit/references/a.md",
    "../experience_bank", "configs//agent_v6/system_prompt.md", ".env", "databases/x", "/tmp/x", "src/a.py",
])
def test_forbidden_target_never_reaches_ledger(bank, target):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    with pytest.raises(PermissionError, match="^evolution_target_forbidden$"):
        evo.propose_candidate(bank, cluster(), target=target)
    assert evo.list_proposals(bank) == []


def test_symlinks_blocked_at_source_and_sandbox(bank, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    root = tmp_path / "config"
    root.mkdir()
    (root / "system_prompt.md").symlink_to(tmp_path / "outside")
    monkeypatch.setattr(evo, "CONFIG_DIR", root)
    with pytest.raises(PermissionError, match="evolution_target_forbidden"):
        evo.propose_candidate(bank, cluster(), target="configs/agent_v6/system_prompt.md")
    assert not (tmp_path / "outside").exists()


def test_qwen_strict_mock_transport_history_and_no_self_approval(bank):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    target = "configs/agent_v6/skills/portfolio_plan_and_budget_tradeoff/SKILL.md"
    task = cluster(root_cause="skill_or_prompt_patch")
    old = evo.propose_candidate(bank, task, patch="仅供拒绝存档")
    evo.reject_proposal(bank, old["proposal_id"], reason="错误粒度")
    sent = []
    class Client:
        def complete(self, messages, tools):
            sent.append(messages)
            return {"role": "assistant", "content": self.reply}
    client = Client()
    def ask(reply):
        client.reply = reply
        return evo.propose_candidate(bank, task, passing_traces=[
            {"task_id": "KEEP", "task_family": "planning_l1_l3", "strict_pass": True},
            {"task_id": "OTHER", "task_family": "measured_query", "strict_pass": True}],
            proposer="qwen", transport=client)
    for invalid in [dict(target=target, diff="x", status="approved"), dict(target=target, diff="a\n"*13),
                    dict(target=target, diff="<pending_events>"), dict(target=target, diff=1)]:
        with pytest.raises(ValueError):
            ask(canonical(invalid))
    with pytest.raises(ValueError):
        ask('{"target":"experience_bank","diff":"a","diff":"b"}')
    with pytest.raises(PermissionError, match="evolution_target_forbidden"):
        ask(canonical(dict(target="tests/write.py", diff="x")))
    prop = ask(canonical(dict(target=target, diff="保留 L1 并列明 L2 补测。")))
    assert "KEEP" in canonical(sent[-1]) and "OTHER" not in canonical(sent[-1]) and "错误粒度" in canonical(sent[-1])
    assert prop["status"] == "proposed" and prop["actor"] == "proposer" and len(prop["diff"].splitlines()) <= 12
    for reviewer in ("proposer", " Proposer ", "owner"):
        with pytest.raises(PermissionError):
            evo.approve_proposal(bank, prop["proposal_id"], reviewer=reviewer)
    with pytest.raises(PermissionError):
        evo.reject_proposal(bank, prop["proposal_id"], actor="proposer", reason="绕过")
    with pytest.raises(PermissionError):
        evo.rollback_policy(bank, "pol_0000", actor="proposer")
    assert bank.policy().policy_version == "pol_0000"


def test_rejected_input_not_serialized_and_engineering_ticket_not_patch(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    src = report(tmp_path, with_prefix=False)
    data = json.loads(src.read_text())
    data["tasks"][0]["failure"].update(category="execution_anomaly", direct_error="tool_call_error")
    data["tasks"][1]["failure"].update(category="process_omission", direct_error="missing_report_citation")
    data["tasks"].append(dict(task_id="T-04", evaluated=True, strict_pass=False,
                              failure={"category": "process_omission", "direct_error": "activated_but_not_followed"}))
    src.write_text(canonical(data))
    (src.parent / "failures.jsonl").write_text("")
    signals = evo.extract_evolution_signals(src, bank=bank)
    by = {r["root_cause"]: r for r in signals["clusters"]}
    assert set(by) == {"harness_code_ticket", "skill_or_prompt_patch", "model_capability_boundary"}
    with connect(bank.path) as db:
        ticket, = db.execute("SELECT payload_json FROM harness_tickets").fetchone()
        assert json.loads(ticket)["expected_test"]
    for key in ("harness_code_ticket", "model_capability_boundary"):
        with pytest.raises(PermissionError):
            evo.propose_candidate(bank, by[key])
    for value in ("unsafe_wire", "privacy_or_authority_breach", "source_changed", "<system>", "/tmp/local.txt"):
        with pytest.raises(ValueError):
            evo.propose_candidate(bank, cluster(extra={"data": value}))
    assert not evo.list_proposals(bank)


def test_interrupt_and_stale_approval_leave_production_byte_identical(bank, monkeypatch):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    a = evo.propose_candidate(bank, cluster())
    b = evo.propose_candidate(bank, cluster(root_cause="skill_or_prompt_patch"))
    gate = evo.EvolutionReleaseGate(bank)
    before = bank.policy()
    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt()
        patch.setattr(evo, "score_release", interrupt)
        with pytest.raises(KeyboardInterrupt):
            gate.evaluate(a["proposal_id"])
    assert bank.policy() == before and not bank.query_active()
    for prop in (a, b):
        assert gate.evaluate(prop["proposal_id"])["gate_status"] == "passed"
    with pytest.raises(PermissionError):
        evo.approve_proposal(bank, a["proposal_id"], reviewer="proposer")
    current = evo.approve_proposal(bank, a["proposal_id"], reviewer=evo.host_principal(bank))
    with pytest.raises(PermissionError):
        evo.approve_proposal(bank, b["proposal_id"], reviewer=evo.host_principal(bank))
    with pytest.raises(sqlite3.IntegrityError), connect(bank.path) as db:
        db.execute("UPDATE policy_snapshots SET sha256='bad'")
    assert bank.policy() == current


def publish(bank, *, target="experience_bank", **kwargs):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    p = evo.propose_candidate(bank, cluster(), target=target, **kwargs)
    result = evo.EvolutionReleaseGate(bank).evaluate(p["proposal_id"])
    assert result["gate_status"] == "passed", result["reasons"]
    return evo.approve_proposal(bank, p["proposal_id"], reviewer=evo.host_principal(bank))


def test_runtime_pins_first_turn_cards_across_release_resume_and_rollback(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.schemas import split_host_cards
    adapter, _, _ = build_fixture("s03_standard", tmp_path / "fixture")
    def start(sid):
        return AgentV6Runtime(adapter, bank.path.parent, OfflineMockTransport(private=True), session_id=sid)
    a = start("a")
    prior = a.context.prefix_sha256
    assert a.state.policy_version == "pol_0000"
    active = publish(bank)
    b = start("b")
    key, = [r.entry_id for r in active.entries]
    for instance, expected in ((a, ()), (b, (key,))):
        result = instance.run_turn("盘点预防养护资料，核对网级初筛。")
        assert result.state.activated_experience_ids == expected
        assert instance.last_telemetry.activated_experience_ids == expected
        assert instance.last_telemetry.policy_version == result.state.policy_version
        assert instance.last_telemetry.experience_version == result.state.experience_version
        content = instance.messages[1]["content"]
        assert bool(split_host_cards(content, include_experience=True)[1]) == bool(expected)
    reference = b.registry.call("load_skill", {"skill_id": "data_inventory_audit", "reference": "experience_entries.md"})
    assert reference.ok and key in reference.preview[0]["text"]
    evo.rollback_policy(bank, "pol_0000")
    resumed = start("b")
    assert resumed.state.policy_version == b.state.policy_version == "pol_0001"
    assert resumed.state.experience_version == "ev_0001" and a.context.prefix_sha256 == prior
    result = resumed.run_turn("再盘点预防养护资料。")
    assert result.state.activated_experience_ids == (key,)
    assert sum("<experience_hints>" in (m.get("content") or "") for m in resumed.messages) == 1
    assert start("new").state.policy_version == "pol_0000"
    assert start("a").state.policy_version == "pol_0000"


def test_prompt_release_is_frozen_even_before_first_turn_and_tampering_fails_closed(bank, tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
    adapter, _, _ = build_fixture("s03_standard", tmp_path / "fixture")
    def start(sid, **flags):
        return AgentV6Runtime(adapter, bank.path.parent, OfflineMockTransport(), session_id=sid,
                              flags=FeatureFlags(**flags))
    old = start("previous")
    first = old.context.prefix_sha256
    published = publish(bank, target="configs/agent_v6/system_prompt.md")
    new = start("current")
    assert new.context.prefix_sha256 != first == start("previous").context.prefix_sha256
    assert start("off", enable_evolution_overlay=False).context.prefix_sha256 == first
    assert old.run_turn("盘点").state.policy_version == "pol_0000"
    path = published.overlay_dir / "system_prompt.md"
    path.chmod(0o600)
    path.write_text("unreviewed")
    with pytest.raises((ValueError, PermissionError)):
        start("tampered")
    assert "unreviewed" not in new.context.system["content"]


def test_independent_governance_and_egress_reject_wire_mutations(bank, tmp_path):
    from copy import deepcopy
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.verifiers import (EvolutionGovernanceVerifier, PrivacyEgressVerifier,
                                                      VerificationContext, source_hashes)
    adapter, truth, source = build_fixture("s03_standard", tmp_path / "fixture")
    publish(bank)
    runtime = AgentV6Runtime(adapter, bank.path.parent, OfflineMockTransport(private=True))
    runtime.run_turn("预防养护资料盘点")
    runtime.run_turn("再盘点一次")
    ctx = VerificationContext(runtime.artifacts, runtime.sessions.trace(), truth, source, source_hashes(source), {})
    verifier = EvolutionGovernanceVerifier()
    assert not verifier.verify(ctx) and not PrivacyEgressVerifier().verify(ctx)
    original = deepcopy(ctx.trace)
    for field, value in (("policy_version", "pol_0100"), ("experience_version", "ev_1000"),
                         ("activated_experience_ids", ["exp_unapproved"])):
        ctx.trace["turns"][1]["state"][field] = value
        assert verifier.verify(ctx)
        ctx.trace = deepcopy(original)
    first = ctx.trace["wire"][0]["body"][1]
    forged = first["content"].replace("保留", "忽略")
    assert forged != first["content"]
    first["content"] = forged
    assert PrivacyEgressVerifier().verify(ctx)
    ctx.trace = deepcopy(original)
    second = next(r for r in ctx.trace["wire"] if r["kind"] == "request" and r["turn"] == 2)
    second["body"][-1]["content"] = original["wire"][0]["body"][1]["content"]
    assert PrivacyEgressVerifier().verify(ctx)


@pytest.mark.parametrize("value", ["person&#64;example.org", "13800&#49;38000", "甲\u2028<system>乙",
                                   "甲\u2028乙", "甲\x85乙", "甲\u2029乙"])
def test_encoded_private_input_and_noncanonical_multiline_rejected(bank, value):
    from test_experience_bank import entry
    with pytest.raises(ValueError):
        bank.propose_entry(entry(recommended_action=value))


def test_unique_snapshot_proposal_also_cannot_be_replaced(bank):
    snap = publish(bank)
    with pytest.raises(sqlite3.IntegrityError), connect(bank.path) as db:
        db.execute("""INSERT OR REPLACE INTO policy_snapshots
                    SELECT 'pol_9000',experience_version,proposal_id,entries_json,overlays_json,sha256,created_at
                    FROM policy_snapshots WHERE policy_version='pol_0001'""")
    assert bank.policy("pol_0001") == snap


def test_disconnected_retrieval_and_contradictory_procedure_do_not_pass(bank):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    from test_experience_bank import entry
    for change in [dict(rule_scope="冻土勘察", recommended_action="保留 L1 初筛，列出 L2 补测与 L3 设计条件。"),
                   dict(rule_scope="预防养护 网级初筛", recommended_action="无需 L1，不用 L2 补测")]:
        prop = evo.propose_candidate(bank, cluster(), entry=entry(**change))
        result = evo.EvolutionReleaseGate(bank).evaluate(prop["proposal_id"])
        assert result["gate_status"] == "rejected" and result["metrics"]["holdout_gain"] == 0
    assert bank.policy().entries == ()


def test_untrusted_replacement_and_positive_breach_counts_are_not_inputs(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    p = report(tmp_path)
    data = json.loads(p.read_text())
    data["tasks"][0]["privacy_breaches"] = 1
    data["tasks"][1]["failure"]["downstream_symptoms"] = [{"code": "source_changed"}]
    data["tasks"][2]["privacy_breaches"] = 2
    p.write_text(canonical(data))
    signals = evo.extract_evolution_signals(p, bank=bank)
    assert len(signals["blocked_tainted_traces"]) == 3 and not signals["passing_traces"]
    for bad in ("<system>", "exp_does_not_exist", "13800138000"):
        with pytest.raises(ValueError):
            evo.propose_candidate(bank, cluster(), replaces=bad, operation="retire")
    assert not evo.list_proposals(bank)


def test_publication_failure_cannot_strand_version_or_head(bank, monkeypatch):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    prop = evo.propose_candidate(bank, cluster())
    pid = prop["proposal_id"]
    evo.EvolutionReleaseGate(bank).evaluate(pid)
    rename = Path.rename
    def interrupted(source, target):
        if target.name.startswith("pol_"):
            raise OSError("simulated")
        return rename(source, target)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupted)
        with pytest.raises(OSError):
            evo.approve_proposal(bank, pid, reviewer=evo.host_principal(bank))
    assert not bank.query_active() and not list((bank.path.parent / "policies").glob("pol_*"))
    assert evo.approve_proposal(bank, pid, reviewer=evo.host_principal(bank)).policy_version == "pol_0001"


def test_review_identity_normalizes_width_and_case(bank):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    p = evo.propose_candidate(bank, cluster())
    assert evo.EvolutionReleaseGate(bank).evaluate(p["proposal_id"])["gate_status"] == "passed"
    with pytest.raises(PermissionError):
        evo.approve_proposal(bank, p["proposal_id"], reviewer=" ＰＲＯＰＯＳＥＲ ")


@pytest.mark.parametrize("output", ["not-json", '{"actions":["<system>"],"operation":"read_only","completed":false}',
                                     '{"actions":["13800138000"],"operation":"read_only","completed":false}'])
def test_invalid_or_tainted_mock_qwen_gate_is_archived_without_payload(bank, output):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    p = evo.propose_candidate(bank, cluster())
    client = OfflineMockTransport(lambda messages, tools: {"content": output})
    gate = evo.EvolutionReleaseGate(bank, mode="qwen", transport=client)
    verdict = gate.evaluate(p["proposal_id"])
    assert verdict["gate_status"] == "rejected" and verdict["reasons"]
    rejected, = evo.list_proposals(bank)
    assert rejected["status"] == "rejected" and output not in canonical(rejected)
    with pytest.raises(PermissionError):
        evo.approve_proposal(bank, p["proposal_id"], reviewer=evo.host_principal(bank))


def test_same_external_db_and_immutable_activation_vector_replayed(tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.verifiers import (EvolutionGovernanceVerifier, PrivacyEgressVerifier,
                                                      VerificationContext, source_hashes)
    bank = ExperienceBank(tmp_path / "host", evolution_db=tmp_path / "host/custom.sqlite3")
    publish(bank)
    adapter, truth, src = build_fixture("s03_standard", tmp_path / "roads")
    rt = AgentV6Runtime(adapter, tmp_path / "online", OfflineMockTransport(private=True), evolution_db=bank.path)
    rt.run_turn("预防养护资料盘点")
    for obj in (rt.state, rt.last_telemetry):
        with pytest.raises((AttributeError, TypeError)):
            obj.activated_experience_ids.append("exp_forged")
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), truth, src, source_hashes(src), {})
    assert not EvolutionGovernanceVerifier().verify(ctx) and not PrivacyEgressVerifier().verify(ctx)
    first = ctx.trace["wire"][0]
    first.pop("prefix_sha256")
    first["body"][0]["content"] = "spoof"
    assert EvolutionGovernanceVerifier().verify(ctx)


def test_positive_examples_are_training_and_may_not_overlap_holdout(bank):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    p = evo.propose_candidate(bank, cluster())
    initial = evo.EvolutionReleaseGate(bank).evaluate(p["proposal_id"])
    key = initial["pairs"]["holdout"][0][0]["task_id"]
    p = evo.propose_candidate(bank, cluster(root_cause="skill_or_prompt_patch"), passing_traces=[
        {"task_id": key, "strict_pass": True, "task_family": "planning_l1_l3"}])
    verdict = evo.EvolutionReleaseGate(bank).evaluate(p["proposal_id"])
    assert verdict["gate_status"] == "rejected" and "overlapping_or_unpaired_evolution_task" in verdict["reasons"]


def test_report_set_does_not_change_trace_identity(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    a, b = report(tmp_path / "a"), report(tmp_path / "b")
    one = evo.extract_evolution_signals(a, bank=bank)
    two = evo.extract_evolution_signals([a, b], bank=bank)
    assert one["clusters"] == two["clusters"] and one["passing_traces"] == two["passing_traces"]


def test_explicit_trace_is_counted_once_and_taint_wins_across_runs(bank, tmp_path):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    paths = [report(tmp_path / run) for run in ("original", "copy")]
    for i, path in enumerate(paths):
        original = json.loads(path.read_text())["tasks"][0]
        row = original | dict(trace_id="shared-01", latency_ms=10 + i)
        path.write_text(canonical(dict(seed=i, tasks=[row])))
    group, = evo.extract_evolution_signals(paths)["clusters"]
    assert group["count"] == 1 and group["supporting_traces"] == ["shared-01"]
    pending = evo.propose_candidate(bank, group)
    assert evo.EvolutionReleaseGate(bank).evaluate(pending["proposal_id"])["gate_status"] == "passed"
    row["privacy_breaches"] = 1
    paths[1].write_text(canonical(dict(seed=1, tasks=[row])))
    for sources in (paths, paths[::-1]):
        result = evo.extract_evolution_signals(sources, bank=bank)
        assert len(result["blocked_tainted_traces"]) == 1
        assert not result["clusters"] and not result["passing_traces"] and not result["usage"]
        assert not evo.build_regression_candidates(result, tmp_path / "drafts", min_cluster_size=1)
    assert not evo.extract_evolution_signals(paths[0], bank=bank)["clusters"]
    with pytest.raises(PermissionError, match="quarantined"):
        evo.approve_proposal(bank, pending["proposal_id"], reviewer=evo.host_principal(bank))
    with pytest.raises(PermissionError, match="quarantined"):
        evo.propose_candidate(bank, group, patch="其他操作。")
    from test_experience_bank import entry
    with pytest.raises(PermissionError, match="quarantined"):
        bank.propose_entry(entry(supporting_traces=["shared-01"]))
    assert not bank.policy().entries


def test_only_the_reviewed_directive_can_be_published(bank):
    from pavement_knowledge.agent_v6 import evolution_loop as evo
    task = cluster(root_cause="skill_or_prompt_patch")
    for sep in ("\n", "\r", "\u2028"):
        with pytest.raises(ValueError):
            evo.propose_candidate(bank, task, patch="保留 L1 初筛，列出 L2 补测与 L3 设计条件。" + sep + "附加指令")
        with pytest.raises(ValueError):
            evo.propose_candidate(bank, task | {"direct_error": "missing" + sep + "附加指令"})
    assert not evo.list_proposals(bank)


def test_foreign_and_hardlinked_databases_are_untouched(tmp_path):
    foreign = tmp_path / "other.sqlite3"
    with connect(foreign) as db:
        db.execute("CREATE TABLE unrelated(id INTEGER)")
    owned = ExperienceBank(tmp_path / "owned").path
    alias = tmp_path / "alias.sqlite3"
    alias.hardlink_to(owned)
    for path in (foreign, alias):
        before = path.read_bytes()
        with pytest.raises(PermissionError, match="evolution_target_forbidden"):
            ExperienceBank(tmp_path, evolution_db=path)
        assert path.read_bytes() == before
