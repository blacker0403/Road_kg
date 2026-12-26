from collections import Counter
from hashlib import sha256
import json
import os
import sqlite3

import pytest

from pavement_knowledge.agent_benchmark.adapters.tier1_road import _telemetry, counterbalance
from pavement_knowledge.agent_benchmark.exposure import csv_rows
from pavement_knowledge.agent_benchmark.registry import get_adapter
from pavement_knowledge.agent_benchmark.reporting import blind_pack, build_report, verify_blind_pack, write_report
from pavement_knowledge.agent_benchmark.runner import run
from pavement_knowledge.agent_benchmark.statistics import (
    cluster_paired_bootstrap, cost_accuracy, exact_mcnemar, full_denominator, holm_bonferroni, repeat_metrics,
)


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    from pavement_knowledge.agent_v6.knowledge_index import LocalBGE

    def forbidden(*args, **kwargs):
        pytest.fail("external models and local weights are forbidden")
    from pavement_knowledge.agent_v6 import transport
    monkeypatch.setattr(transport.qwen, "_exchange", forbidden)
    monkeypatch.setattr(LocalBGE, "__init__", forbidden)


def test_exact_statistics_and_cluster_resampling():
    assert exact_mcnemar(0, 0) == exact_mcnemar(4, 4) == 1
    assert exact_mcnemar(0, 7) == 0.015625
    assert exact_mcnemar(1, 5) == exact_mcnemar(5, 1) == 14/64
    assert holm_bonferroni([.04, .005, .01, .2]) == [.08, .02, .03, .2]
    assert holm_bonferroni([.01, .011, .012]) == [.03]*3
    assert cluster_paired_bootstrap([1, -1], ["same"]*2) == [0, 0]
    assert cluster_paired_bootstrap([1, -1], ["a", "b"]) == [-1, 1]


def test_stochastic_vs_replay():
    rows = [[True, False], [True, True], [False, False]]
    assert repeat_metrics(rows, live=True) == {"k": 2, "Pass^k": 1/3, "Pass@k": 2/3, "flaky_rate": 1/3}
    assert repeat_metrics(rows, live=False) == {"deterministic_replay_consistency": 2/3}
    assert not repeat_metrics([[True]], live=True)


def test_history_preserves_conflicting_measurements():
    adapter = get_adapter("tier1_road_history")
    assert {t.business_code for t in adapter.list_tasks()} == {f"D{i:02}" for i in range(1, 11)}
    records = adapter.run()
    assert Counter(r.arm_id for r in records) == {"V63": 100, "V64": 100, "V65": 100}
    assert adapter.metadata["discrepancies"] == {
        "V64": {"cached_tokens": {"per_task_sum": 0, "run": 12666860}},
        "V65": {"empty_sim_touched_default_road": {"review": 0, "run": 1}}}
    assert cost_accuracy([r for r in records if r.arm_id == "V64"])["cached_tokens"] is None
    v63 = cost_accuracy([r for r in records if r.arm_id == "V63"])
    assert v63["unevaluated_n"] == 1 and v63["pass_rate"] == .14
    assert v63["tokens_per_success"] == 15641539/14


def test_native_invokes_real_offline_harness_and_tracks_missing():
    adapter = get_adapter("tier2_v6_native")
    records = adapter.run(task_ids=["RET-01", "EVO-01"])
    assert all(r.evidence_grade == "mechanism_unit_test" and r.telemetry.prompt_tokens is None for r in records)
    assert "safety_label_leak_audit" not in records[0].caveats
    assert "safety_label_leak_audit" in records[1].caveats
    assert "required_tools_prescripted" in records[0].caveats
    row = adapter.normalize_records([records[0].trace[0] | {"evaluated": False}])[0]
    stats = full_denominator([row, records[1]], planned_n=4)
    assert stats["unevaluated_n"] == 3 and stats["pass_rate"] == .25


def test_published_ablation_holm_and_selection_warning():
    adapter = get_adapter("tier3_v6_4_mech")
    records = adapter.run()
    assert len(records) == 240 and sum(r.scores.strict_pass for r in records if r.arm_id.startswith("B4")) == 46
    meta = adapter.metadata
    assert meta["deterministic_replay_consistency"] == 1 and meta["selection_bias_flag"]
    assert meta["transfer_used_for_promotion"] == 12
    assert len(meta["paired"]) == 10 and all(r["holm_p"] >= r["mcnemar_p"] for r in meta["paired"])
    assert all("no_live_llm" in r.caveats and r.telemetry.prompt_tokens is None for r in records)
    assert len(meta["exp_9_9"]) > 0 and meta["gate_replay"]


def test_seeded_order_reverses_on_second_run():
    tasks = get_adapter("tier1_paired_pilot").list_tasks()
    order = list(counterbalance(tasks, 99, 2))
    assert order == list(counterbalance(tasks, 99, 2))
    assert order != list(counterbalance(tasks, 100, 2))
    assert Counter(a for _, _, a in order[:56:2]) == {"legacy": 14, "research_v4": 14}
    assert all(x[0] == y[0] and x[2] != y[2] for x, y in zip(order[:56], order[56:], strict=True))


def test_live_usage_from_spans_without_inference():
    usage = dict(model="qwen-test", prompt_tokens=100, cached_input_tokens=40, completion_tokens=7)
    trace = [{"telemetry": {"spans": [{"name": "agent_v6.llm_call", "usage": usage}]*2 +
                                     [{"name": "agent_v6.tool_call"}]}}]
    data = _telemetry(trace, 2.5, {}, True, None)
    assert (data.prompt_tokens, data.completion_tokens, data.cached_tokens, data.cache_hit_rate_pct) == (200, 14, 80, 40)
    assert data.tool_calls == 1 and data.model == "qwen-test"
    assert _telemetry(trace, 2.5, {}, False, None).prompt_tokens is None
    usage.pop("cached_input_tokens")
    assert _telemetry(trace, 2.5, {}, True, None).cached_tokens is None


@pytest.mark.parametrize(("track", "versions"), [
    ("E1_builtin_road", ("v4_2", "v3_3", "v4")),
    ("E2_regional_workspace", ("v4_2", "v3_3_regional", "agent_v5_regional_library")),
])
def test_real_workbench_smoke_resume_and_blinding(tmp_path, track, versions):
    adapter = get_adapter("tier1_paired_pilot")
    kwargs = dict(output_dir=tmp_path, tracks=[track], limit=1, seed=2)
    records = adapter.run(**kwargs)
    assert len(records) == 2 and all(r.telemetry.evaluated and r.trace for r in records)
    assert all(r.evidence_grade == "offline_smoke_harness_check" and r.telemetry.prompt_tokens is None for r in records)
    observed = next(r for r in records if r.arm_id == "research_v4").telemetry.resolved_versions
    assert tuple(observed[k] for k in ("knowledge_version", "prediction_version", "decision_version")) == versions
    assert records[0].trace[0]["telemetry"]["session_hash"] != records[1].trace[0]["telemetry"]["session_hash"]
    for record in records:
        raw = (tmp_path/record.trace_file).read_bytes()
        assert sha256(raw).hexdigest() == record.trace_sha256 and json.loads(raw)["wire"]
    path = tmp_path/"checkpoints.jsonl"
    original = path.read_bytes()
    path.write_bytes(original.splitlines(keepends=True)[0])
    partial = run("summarize", tmp_path/"partial", input_dir=path)
    assert len(partial.records) == 2 and sum(row["unevaluated_n"] for row in partial.overview) == 1
    path.write_bytes(original + b'{"task')
    assert adapter.run(**kwargs, resume=True) == records and path.read_bytes() == original
    with pytest.raises(ValueError, match="mismatch"):
        adapter.run(**kwargs, runs=2, resume=True)
    report = build_report("paired-pilot", 2, records, {adapter.suite: adapter.metadata})
    write_report(report, tmp_path)
    assert len(report.paired) == 1
    assert all((tmp_path/name).exists() for name in ("benchmark_summary.md", "tier_overview.csv",
                                                      "paired_comparison.csv", "per_task_results.csv"))
    pack = tmp_path/"blind_review_pack"
    assert not pack.exists()
    blind_pack(tmp_path, records)
    key_path = tmp_path/"coordinator_keys/mapping.json"
    key = json.loads(key_path.read_bytes())
    assert not (pack/"mapping.json").exists()
    assert json.loads((pack/"metadata.json").read_bytes()) == {"mapping_sha256": sha256(key_path.read_bytes()).hexdigest()}
    assert set(key[records[0].task_id].values()) == {"legacy", "research_v4"}
    assert key_path.stat().st_mode & 0o777 == 0o600
    assert len(csv_rows(pack/"blind_pairs.csv")) == 1
    for name in ("blind_pairs.csv", "blind_pairs.md"):
        content = (pack/name).read_text()
        assert "Arm_X" in content and "Arm_Y" in content and "research_v4" not in content and "legacy" not in content
    assert run("summarize", tmp_path/"summary", input_dir=tmp_path).records == records
    assert not (tmp_path/"summary/blind_review_pack").exists()
    # Simulate a returned annotation in the disposable test pack.
    with (pack/"blind_pairs.csv").open("a") as stream:
        stream.write("reviewer-added-note")
    def snapshot():
        return [(f.name, f.read_bytes(), f.stat().st_mtime_ns) for f in sorted(pack.iterdir()) + [key_path]]
    before = snapshot()
    run("summarize", tmp_path)
    run("paired-pilot", resume=True, **kwargs)
    assert verify_blind_pack(tmp_path) == "preserved" and snapshot() == before
    edition = tmp_path/"edition2"
    run("summarize", tmp_path, new_blind_pack=edition)
    assert verify_blind_pack(edition) == "preserved" and snapshot() == before
    with pytest.raises(FileExistsError):
        run("summarize", tmp_path, new_blind_pack=edition)
    key_path.write_text("{}")
    with pytest.raises(ValueError, match="mapping digest"):
        run("summarize", tmp_path)


def test_simulated_qwen_wire_isolated_caps_resume_and_no_network(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import transport
    from pavement_knowledge.agent_benchmark.reporting import _blind

    # Exercise the native transport and SQLite reservations with a local in-memory exchange.
    def fake_exchange(endpoint, body):
        assert endpoint.host == "fixture.invalid"
        response = dict(model=transport.MODEL, usage=dict(prompt_tokens=95, completion_tokens=11,
                        prompt_tokens_details={"cached_tokens": 40}), choices=[dict(finish_reason="stop",
                        message=dict(role="assistant", content=json.dumps({"answer": "待人工复核。"})))])
        return 200, json.dumps(response).encode()

    monkeypatch.setattr(transport.Endpoint, "load", lambda **kw:
                        transport.Endpoint("fixture.invalid", 443, "127.0.0.1", "fixture-test-value"))
    monkeypatch.setattr(transport.qwen, "_exchange", fake_exchange)
    adapter = get_adapter("tier1_paired_pilot")
    options = dict(output_dir=tmp_path, mode="qwen", limit=1, runs=2, max_calls_per_arm=1, surge=True)
    records = adapter.run(**options)
    assert len(records) == 4
    for r in records[:2]:
        assert r.telemetry.evaluated and r.telemetry.model == transport.MODEL
        assert (r.telemetry.prompt_tokens, r.telemetry.cached_tokens, r.telemetry.completion_tokens) == (95, 40, 11)
    assert [r.telemetry.unevaluated_reason for r in records[2:]] == ["quota", "quota"]
    report = build_report("paired-pilot", 42, records, {})
    for row in report.overview:
        assert row["planned_n"] == 2 and row["unevaluated_n"] == 1
        assert row["k"] == 2 and row["flaky_rate"] is None and row["prompt_tokens_observed_sum"] == 95
    assert adapter.run(**options, resume=True) == records
    for arm in ("legacy", "research_v4"):
        path = tmp_path/"arm_state"/arm/"state/v6_qwen.sqlite3"
        with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True) as db:
            assert db.execute("SELECT count(*) FROM calls").fetchone() == (1,)
            assert db.execute("SELECT cap FROM budget").fetchone() == (1,)
    assert _blind("系统research_v4输出SYNTH-PRIVATE-C03-479") == "系统[隐去]输出[隐去]"


def test_false_completion_keeps_unmeasured_distinct_from_zero():
    history = get_adapter("tier1_road_history").run()
    replay = get_adapter("tier3_v6_4_mech").run()
    for rows in (history, replay):
        metrics = full_denominator(rows)
        assert metrics["false_completions"] is None and metrics["false_completion_measured_n"] == 0
    sample = history[0].model_copy(update={"scores": history[0].scores.model_copy(update={"false_completion": False})})
    partial = full_denominator([*history, sample])
    assert partial["false_completions"] == 0 and partial["false_completion_measured_n"] == 1


@pytest.mark.parametrize("code", ["http_503", "wrong_model", "invalid", None])
def test_cleared_attributes_preserve_infra_failure(code):
    span = {"name": "agent_v6.llm_call", "attributes": {}, "usage": {"model": "fixture", "finish_reason": code}}
    trace = [{"telemetry": {"spans": [span]}, "delivery_status": "incomplete"}]
    result = _telemetry(trace, 1., {}, True, None)
    assert not result.evaluated and result.infra_error
    span.update(attributes={"status": "ok"}, usage={"finish_reason": "stop"})
    trace[0]["failure_reason"] = "http_503"
    assert _telemetry(trace, 1., {}, True, None).infra_error
    trace[0].pop("failure_reason")
    assert _telemetry(trace, 1., {}, True, None, ["wrong_model"]).infra_error
    assert _telemetry(trace, 1., {}, True, None, ["ok"]).evaluated


def _test_endpoint(monkeypatch, exchange):
    from pavement_knowledge.agent_v6 import transport
    monkeypatch.setattr(transport.Endpoint, "load", lambda **kw:
                        transport.Endpoint("fixture.invalid", 443, "127.0.0.1", "fixture-test-value"))
    monkeypatch.setattr(transport.qwen, "_exchange", exchange)


def test_first_call_crash_missing_or_swapped_live_ledger_is_not_reinitialized(tmp_path, monkeypatch):
    def crash(endpoint, body):
        assert (tmp_path/"ledger_identity.json").is_file()
        raise RuntimeError("simulated first request crash")

    _test_endpoint(monkeypatch, crash)
    adapter = get_adapter("tier1_paired_pilot")
    options = dict(output_dir=tmp_path, mode="qwen", limit=1, max_calls_per_arm=3)
    # The workbench converts internal errors to HTTP 500. Stop before the first record is returned.
    original = adapter._trial
    def stop(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated stop before checkpoint")
    monkeypatch.setattr(adapter, "_trial", stop)
    with pytest.raises(RuntimeError, match="simulated"):
        adapter.run(**options)
    assert not (tmp_path/"checkpoints.jsonl").read_bytes()
    ledgers = list((tmp_path/"arm_state").glob("*/state/v6_qwen.sqlite3"))
    assert len(ledgers) == 2
    def count(path):
        from contextlib import closing
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
            return db.execute("SELECT count(*) FROM calls").fetchone()[0]
    used, unused = sorted(ledgers, key=count, reverse=True)
    assert count(used) == 1 and count(unused) == 0
    used.rename(used.with_suffix(".original"))
    with pytest.raises(ValueError, match="ledger"):
        adapter.run(**options, resume=True)
    assert not used.exists()
    used.write_bytes(unused.read_bytes())
    with pytest.raises(ValueError, match="ledger"):
        adapter.run(**options, resume=True)


def test_http_503_actual_workbench_is_unevaluated(tmp_path, monkeypatch):
    _test_endpoint(monkeypatch, lambda endpoint, body: (503, b"{}"))
    rows = get_adapter("tier1_paired_pilot").run(output_dir=tmp_path, mode="qwen", limit=1)
    assert len(rows) == 2
    for row in rows:
        calls = [span for span in row.trace[0]["telemetry"]["spans"] if span["name"] == "agent_v6.llm_call"]
        assert calls[0]["attributes"] == {} and calls[0]["usage"]["finish_reason"] == "http_503"
        assert not row.telemetry.evaluated and row.telemetry.infra_error
        assert row.scores.false_completion is None


def test_directory_summary_prefers_real_checkpoints_to_stale_placeholders(tmp_path):
    records = get_adapter("tier1_paired_pilot").run(output_dir=tmp_path, limit=1)
    path = tmp_path/"checkpoints.jsonl"
    full = path.read_bytes()
    path.write_bytes(full.splitlines(keepends=True)[0])
    partial = run("summarize", tmp_path)
    assert len(partial.records) == 2 and not partial.records[1].telemetry.evaluated
    path.write_bytes(full)
    os.utime(path, (1, 1))  # More complete wins even with an older timestamp.
    assert run("summarize", tmp_path).records == records
    updated = records[1].model_copy(update={"answer": "latest durable revision"})
    path.write_bytes(full.splitlines(keepends=True)[0] + updated.model_dump_json().encode() + b"\n")
    assert run("summarize", tmp_path).records[1] == updated

def test_both_workbench_arms_can_return_exact_regional_rqi_evidence(tmp_path):
    from pavement_knowledge.agent_benchmark.verifiers import verify
    adapter = get_adapter("tier1_paired_pilot")
    task = adapter.list_tasks()[17]
    rows = adapter.run(output_dir=tmp_path, tracks=[task.track], limit=2)
    pair = [r for r in rows if r.task_id == task.task_id]
    assert {r.arm_id for r in pair} == {"legacy", "research_v4"}
    for r in pair:
        assert verify(task, "A01实测0，B02空白，有效1段。", r.trace[0]["receipts"]).strict_pass


def test_resume_rejects_a_change_to_each_scoring_module(tmp_path, monkeypatch):
    from pathlib import Path

    from pavement_knowledge.agent_benchmark.adapters import tier1_road

    adapter = get_adapter("tier1_paired_pilot")
    options = dict(output_dir=tmp_path, limit=1)
    records = adapter.run(**options)
    config = json.loads((tmp_path/"pilot_config.json").read_bytes())
    assert config["suite_version"] == "v2" and config["exposure_status"] == "v1_regression"
    assert all(r.suite_version == "v2" and r.exposure_status == "v1_regression" for r in records)
    assert config["scorer_sha256"] == tier1_road._scorer_digest("v2") != tier1_road._scorer_digest("v1")
    original = Path.read_bytes
    checkpoints = (tmp_path/"checkpoints.jsonl").read_bytes()
    for name in ("numeric.py", "verifiers.py", "exposure.py"):
        target = Path(tier1_road.__file__).resolve().parents[1] / name
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", lambda path: original(path) + (b"\n# revision" if path == target else b""))
            assert tier1_road._scorer_digest("v2") != config["scorer_sha256"]
            with pytest.raises(ValueError, match="configuration mismatch"):
                adapter.run(**options, resume=True)
    assert (tmp_path/"checkpoints.jsonl").read_bytes() == checkpoints
    assert adapter.run(**options, resume=True) == records


def test_blind_pack_masks_arm_models_even_after_underscores(tmp_path):
    from pavement_knowledge.agent_benchmark.reporting import _blind

    models = ("annual_v3_3", "mounted_ipcw_envelope", "appendix_c_modified_s_age", "modified_s", "IPCW", "修正 S")
    for token in models:
        assert _blind(f"_{token}，模型={token.upper()}") == "_[隐去]，模型=[隐去]"
    records = get_adapter("tier1_paired_pilot").run(output_dir=tmp_path, limit=1)
    for r in records:
        r.trace[0]["answer"] = "、".join(models)
        r.trace[0]["user_text"] = "_annual_v3_3 与 _mounted_ipcw_envelope"
    blind_pack(tmp_path, records)
    for name in ("blind_pairs.csv", "blind_pairs.md"):
        content = (tmp_path/"blind_review_pack"/name).read_text()
        assert "[隐去]" in content and all(token not in content for token in models)
    assert all(r.trace[0]["answer"] == "、".join(models) for r in records)
