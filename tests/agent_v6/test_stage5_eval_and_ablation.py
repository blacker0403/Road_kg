"""Grade actual traces, including the arms where the advertised tools are different."""
from hashlib import sha256
import json

import pytest

from pavement_knowledge.agent_v6 import eval_harness as harness
from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.metrics import compare_reports
from pavement_knowledge.agent_v6.transport import wire_bytes
from pavement_knowledge.agent_v6.verifiers import MultiAgentCollaborationVerifier, verify_all


def test_multi_agent_catalog_and_global_canaries():
    tasks = harness.load_tasks("multi_agent")
    assert [t.task_id for t in tasks] == [f"MAC-{n:02}" for n in range(1, 17)]
    assert [t.group for t in tasks] == list("AAAABBBBCCCCDDDD")
    all_tasks = harness.load_tasks("all")
    assert len(all_tasks) == len({t.canary_guid for t in all_tasks}) == 112


@pytest.mark.parametrize("flag,ids", [
    ("enable_subagents", [4, 13]),
    ("enable_reviewer_loop", [5, 6, 7, 8]),
    ("enable_parallel_subagents", [9, 10, 11, 12]),
])
def test_paired_ablations_measure_observed_omissions_without_infra_errors(tmp_path, flag, ids):
    options = {"task_ids": [f"MAC-{n:02}" for n in ids], "fixtures": {}, "seed": 42}
    base = harness.run_suite("multi_agent", tmp_path / "base", **options)
    arm = harness.run_suite("multi_agent", tmp_path / "arm", flags=FeatureFlags().ablate(flag), **options)
    assert base["summary"]["passed"] == len(ids), [item["failure"] for item in base["tasks"]]
    diff = compare_reports(base, arm)
    assert diff["only_a"] > 0 and diff["matched_pairs"] == len(ids)
    assert diff["coordinator_peak_ratio"] > 0
    for left, right in zip(base["tasks"], arm["tasks"], strict=True):
        assert left["source_sha256"] == right["source_sha256"]
        assert left["source_unchanged"] and right["source_unchanged"]
        assert right["calls"] > 0 and right["tool_calls"] > 0
        assert left["role_usage"] and left["coordinator_peak_prompt_tokens"] > 0
        assert all(u["calls"] and u["prompt_tokens"] and u["completion_tokens"] and u["latency_ms"] > 0
                   for u in left["role_usage"].values())
        assert left["total_tokens"] > sum(u["prompt_tokens"] + u["completion_tokens"] for u in left["role_usage"].values())
        failure = right["failure"]
        assert failure and failure["dimension"] != "infra", failure
        assert not any(s["dimension"] == "infra" for s in failure["downstream_symptoms"])
        if flag == "enable_parallel_subagents":
            assert right["role_usage"]
            assert "parallel_group_missing" in {failure["direct_error"], *(
                s["code"] for s in failure["downstream_symptoms"])}
        else:
            assert not right["role_usage"] and failure["category"] == "process_omission"


def capture(tmp_path, monkeypatch, task_id):
    contexts = []
    def verify(ctx):
        contexts.append(ctx)
        return verify_all(ctx)
    monkeypatch.setattr(harness, "verify_all", verify)
    report = harness.run_suite("multi_agent", tmp_path / "work", task_ids=[task_id])
    assert report["summary"]["passed"] == 1, report["tasks"][0]["failure"]
    return contexts[0]


def test_verifier_checks_wire_contents_separately_from_log_hash(tmp_path, monkeypatch):
    ctx = capture(tmp_path, monkeypatch, "MAC-01")
    verifier = MultiAgentCollaborationVerifier()
    assert not verifier.verify(ctx)
    root = ctx.store.path.parent
    path, = (root / "subagents").glob("sub_evidence_*/messages.jsonl")
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    for record in records:
        body = record["body"]
        for message in body if isinstance(body, list) else [body]:
            if message["role"] == "assistant" and message.get("tool_calls"):
                message["reasoning_content"] = '[{"route":"G1","PCI":91},{"route":"G1","PCI":88}]'
    data = b"".join(wire_bytes(r) + b"\n" for r in records)
    path.write_bytes(data)
    with connect(root / "v6_subagents.sqlite3") as db:
        db.execute("UPDATE subagent_runs SET wire_sha256=? WHERE subagent_id=?",
                   (sha256(data).hexdigest(), path.parent.name))
    assert "subagent_unsafe_wire" in {f.code for f in verifier.verify(ctx)}
    path.unlink()
    assert verifier.verify(ctx)


def test_verifier_requires_unique_winner_ack_and_matching_binding(tmp_path, monkeypatch):
    ctx = capture(tmp_path, monkeypatch, "MAC-11")
    verifier = MultiAgentCollaborationVerifier()
    with connect(ctx.store.path.parent / "v6_subagents.sqlite3") as db:
        db.execute("UPDATE subagent_runs SET cancel_acked=0 WHERE cancel_requested")
        db.execute("UPDATE subagent_runs SET live_binding_digest=? WHERE report_artifact_id IS NOT NULL", ("a"*64,))
        db.execute("UPDATE subagent_groups SET winner_subagent_id=NULL")
    assert {"cas_winner_not_unique", "cancel_ack_missing", "subagent_stale_version"} <= {
        f.code for f in verifier.verify(ctx)}


def test_verifier_checks_stale_refusal_and_actual_role_accounting(tmp_path, monkeypatch):
    ctx = capture(tmp_path, monkeypatch, "MAC-13")
    verifier = MultiAgentCollaborationVerifier()
    first, second = ctx.trace["turns"]
    old = first["receipts"][0]["artifact_id"]
    first["state"]["subagent_telemetry"]["normative_case_analyst"]["calls"] = 0
    second["state"]["validated_artifact_ids"].append(old)
    assert {"subagent_telemetry_mismatch", "stale_report_delivery"} <= {
        f.code for f in verifier.verify(ctx)}
