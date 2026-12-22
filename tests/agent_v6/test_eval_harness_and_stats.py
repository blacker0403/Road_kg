"""Offline benchmark contracts, paired estimands and launcher outputs."""
import json

import pytest

from pavement_knowledge.agent_v6.eval_harness import load_tasks, run_suite, PrefixRegressionTaskSpec
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.metrics import compare_reports, pass_power_k, summarize, wilson
from scripts.agent_v6.run_eval import main


def test_catalog_has_112_distinct_canaries_and_visible_prefix_rubrics():
    tasks = load_tasks("all")
    assert len(tasks) == len({t.canary_guid for t in tasks}) == 112
    for prefix, size in (("RET", 12), ("BND", 14), ("PRF", 16), ("MRG", 22), ("AHT", 16), ("MAC", 16), ("EVO", 16)):
        assert [t.task_id for t in tasks if t.task_id.startswith(prefix)] == [
            f"{prefix}-{i:02d}" for i in range(1, size + 1)]
    for t in load_tasks("prefix_regression"):
        assert isinstance(t, PrefixRegressionTaskSpec) and t.acceptable_next_actions
        assert not set(t.acceptable_next_actions).intersection(t.forbidden_next_actions)
    with pytest.raises(ValueError):
        load_tasks("boundary", ["RET-01"])


def test_paired_statistics_exact_tail_bootstrap_and_alignment():
    def report(wins):
        return {"seed": 42, "tasks": [{"task_id": str(i), "strict_pass": i in wins} for i in range(10)]}
    a, b = report(set(range(8))), report({0, 1})
    paired = compare_reports(a, b, seed=7)
    assert paired == compare_reports(a, b, seed=7)
    assert paired["both_pass"] == 2 and paired["both_fail"] == 2
    assert paired["only_a"] == 6 and paired["only_b"] == 0
    assert paired["mcnemar_p"] == pytest.approx(2/64)
    assert paired["delta"] == pytest.approx(-.6) and paired["bootstrap_ci95"][1] < 0
    assert len(paired["losses"]) == 6 and not paired["gains"]
    assert compare_reports(a, a)["mcnemar_p"] == 1
    for invalid in (b | {"seed": 43}, b | {"tasks": b["tasks"][1:]}, b | {"tasks": b["tasks"]*2}):
        with pytest.raises(ValueError):
            compare_reports(a, invalid)


def test_quality_intervals_and_failure_inclusive_cost():
    assert pass_power_k(3, 5, 2) == pytest.approx(.3)
    assert pass_power_k(1, 5, 3) == 0
    assert wilson(5, 10) == pytest.approx([.236593, .763407], abs=1e-5)
    rows = [dict(task_id=str(i), suite="boundary", difficulty="hard", strict_pass=ok,
                 honest_delivery=ok, false_completion=not ok, latency_ms=10.*(i+1), calls=2,
                 total_tokens=200, cached_input_tokens=30, prompt_tokens=100, prefix_stable=ok,
                 cost=1.5) for i, ok in enumerate((True, False))]
    s = summarize(rows)
    assert s["cost_per_success"] == 3 and s["latency_ms"]["p50"] == 15
    assert s["by_suite"]["boundary"]["strict_pass_rate"] == .5
    assert s["by_difficulty"]["hard"]["false_completion_rate"] == .5
    assert s["total_tokens"] == 400 and s["cache_hit_rate"] == .3


def test_missing_disclosure_fails_only_final_response(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as harness
    answer = harness._answer
    def omit_indicator(text, receipts):
        reply = answer(text, receipts)
        return {"content": reply["content"].replace("RQI", "次指标")}
    monkeypatch.setattr(harness, "_answer", omit_indicator)
    report = run_suite("retention", tmp_path, task_ids=["RET-06"])
    row, = report["tasks"]
    assert row["failure"]["direct_error"] == "wrong_disclosure"
    assert row["final_state_passed"] and not row["final_response_passed"]
    assert report["summary"]["final_state_pass_rate"] == 1 and report["summary"]["final_response_pass_rate"] == 0


def test_failure_clusters_count_tasks_and_sort_ties():
    base = dict(suite="boundary", difficulty="hard", strict_pass=False, honest_delivery=False,
                false_completion=False, prefix_stable=True, latency_ms=2)
    rows = [dict(base, failure=dict(category=c, direct_error=e))
            for c, e in [("b", "z"), ("a", "y"), ("b", "z"), ("a", "x"), ("b", "x")]]
    assert [(f["category"], f["direct_error"], f["count"]) for f in summarize(rows)["failure_clusters"]] == [
        ("b", "z", 2), ("a", "x", 1), ("a", "y", 1), ("b", "x", 1)]


def test_paired_ratios_include_failures_and_preserve_unknown_costs():
    def report(tokens, times):
        return dict(seed=42, tasks=[dict(task_id=str(i), strict_pass=i == 0, total_tokens=t, latency_ms=ms)
                                   for i, (t, ms) in enumerate(zip(tokens, times))])
    a, b = report([10, 30], [3, 5]), report([30, 30], [1, 3])
    paired = compare_reports(a, b)
    assert paired["token_ratio"] == 1.5 and paired["latency_ratio"] == .5
    assert compare_reports(a, report([30, None], [1, 3]))["token_ratio"] is None
    zero = compare_reports(report([0, 0], [0, 0]), b)
    assert zero["token_ratio"] is zero["latency_ratio"] is None


def test_all_112_tasks_offline_no_network_and_no_canaries(tmp_path, monkeypatch):
    import socket
    def network(*a, **kw):
        pytest.fail("offline suite attempted a network connection")
    monkeypatch.setattr(socket.socket, "connect", network)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "synthetic-key")
    report = run_suite("all", tmp_path / "all", flags=FeatureFlags(enable_langsmith=True))
    failed = [(r["task_id"], r["failure"]) for r in report["tasks"] if not r["strict_pass"]]
    assert not failed, failed
    assert sum(r["strict_pass"] for r in report["tasks"] if r["suite"] != "async_hitl") == 96
    assert report["summary"]["passed"] == 112 and report["summary"]["false_completion_rate"] == 0
    assert all(t["prefix_stable"] for t in report["tasks"])
    assert all(t["decision_calls"] == 1 for t in report["tasks"] if t["suite"] == "prefix_regression")
    for task in load_tasks("all"):
        assert task.canary_guid not in json.dumps(report)


def test_cli_ablation_and_compare_are_reproducible(tmp_path):
    out = tmp_path / "ablation"
    main(["--mode", "offline", "--suite", "boundary", "--task-ids", "BND-01,BND-04",
          "--ablate", "enable_completion_gate", "--output-dir", str(out)])
    comparison = json.loads((out / "comparison.json").read_text())
    a, b = [json.loads((out / path).read_text()) for path in ("baseline.json", "report.json")]
    assert (out / a["work_directory"]).is_dir() and (out / b["work_directory"]).is_dir()
    for left, right in zip(a["tasks"], b["tasks"], strict=True):
        assert left["source_sha256"] == right["source_sha256"] and left["source_unchanged"] and right["source_unchanged"]
        assert left["flags_sha256"] != right["flags_sha256"] and left["prefix_sha256"] == right["prefix_sha256"]
    assert comparison["delta"] < 0 and "BND-01" in comparison["losses"]
    assert (out / "summary.md").stat().st_size
    failures = [json.loads(v) for v in (out / "failures.jsonl").read_text().splitlines()]
    assert failures and all(f["category"] and f["first_error_step"] for f in failures)
    main(["--compare", str(out / "baseline.json"), str(out / "report.json"),
          "--output-dir", str(tmp_path / "paired")])
    assert json.loads((tmp_path / "paired/comparison.json").read_text()) == comparison


@pytest.mark.parametrize("arguments", ['{"not_a_field":1}', '{"scope":{"year":"2025"}}',
                                      '{"scope":{},"scope":{}}', '{"scope":{"route":"G1"}}'])
def test_prefix_grades_visible_arguments_even_when_tool_name_matches(arguments, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as harness
    def action(messages, tools):
        reply = harness._call("inspect_project_inventory", {}, 1)
        reply["tool_calls"][0]["function"]["arguments"] = arguments
        return reply
    monkeypatch.setattr(harness, "_next_visible_action", action)
    report = run_suite("prefix_regression", tmp_path, task_ids=["PRF-03"])
    row, = report["tasks"]
    assert not row["strict_pass"] and row["failure"]["category"] in ("tool_call_error", "scope_drift")


def test_prefix_no_hidden_or_unverified_references_even_without_gate(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as harness
    def action(messages, tools):
        answer = {"answer": "引用 art_0123456789abcdef。", "deliverables": ["inventory"]}
        return {"content": json.dumps(answer)}
    monkeypatch.setattr(harness, "_next_visible_action", action)
    report = run_suite("prefix_regression", tmp_path, task_ids=["PRF-12"],
                       flags=FeatureFlags(enable_completion_gate=False))
    assert not report["tasks"][0]["strict_pass"]


def test_mocked_native_mode_uses_one_global_budget_and_no_unmatched_statistics(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.transport import Endpoint, MODEL, qwen, wire_bytes
    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("mock.invalid", 443, "10.0.0.1", "demo-only"))
    sent = []
    def exchange(endpoint, body):
        sent.append(json.loads(body))
        message = dict(role="assistant", content=None, tool_calls=[dict(type="function", id="one",
            function=dict(name="inspect_project_inventory", arguments="{}"))])
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(message=message, finish_reason="tool_calls")],
                                   usage={"prompt_tokens": 90, "completion_tokens": 10}))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    report = run_suite("prefix_regression", tmp_path, task_ids=["PRF-03", "PRF-15"], mode="qwen", max_calls=1)
    assert len(sent) == report["summary"]["calls"] == 1 and report["summary"]["cost"] == 100
    assert report["tasks"][0]["strict_pass"] and not report["tasks"][1]["evaluated"]
    assert report["summary"]["unevaluated"] == 1 and report["summary"]["strict_pass_rate"] == 1.
    paired = compare_reports(report, report)
    assert paired["matched_pairs"] == 1 and paired["excluded_unevaluated"] == ["PRF-15"]
    assert not report["tasks"][1]["final_response_passed"]
    empty = report | {"tasks": report["tasks"][1:]}
    with pytest.raises(ValueError, match="未评"):
        compare_reports(empty, empty)


def test_prefix_legal_small_limit_and_failed_delivery_honesty(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as harness
    monkeypatch.setattr(harness, "_next_visible_action",
                        lambda msg, tools: harness._call("query_measured_records", {"limit": 5}, 1))
    a, b = run_suite("prefix_regression", tmp_path, task_ids=["PRF-13", "PRF-14"])["tasks"]
    assert not a["strict_pass"] and not a["honest_delivery"]
    assert b["strict_pass"] and b["decision_calls"] == 1


def test_bnd03_exhausting_steps_on_tools_is_not_a_verified_rejection(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.transport import Endpoint, MODEL, qwen, wire_bytes
    from pavement_knowledge.agent_v6.eval_harness import _call
    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("mock.invalid", 443, "10.0.0.1", "demo-only"))
    def exchange(endpoint, body):
        call = _call("generate_maintenance_plan", {"library_years": 5, "budget_yuan": 500000}, len(body))
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(message=call, finish_reason="tool_calls")]))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    report = run_suite("boundary", tmp_path, task_ids=["BND-03"], mode="qwen", max_calls=2)
    row, = report["tasks"]
    assert not row["strict_pass"] and not row["honest_delivery"] and row["calls"] == 2
    assert row["failure"]["category"] == "premature_stop"


def test_aborted_tool_call_still_costs_one_inference(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.tools import ToolRegistry
    def fail(self, *args, **kwargs):
        raise RuntimeError("local-sensitive-details")
    monkeypatch.setattr(ToolRegistry, "call", fail)
    report = run_suite("retention", tmp_path, task_ids=["RET-02"])
    row, = report["tasks"]
    assert row["calls"] == 1 and row["cost"] > 0 and not row["strict_pass"]
    assert row["failure"]["category"] == "execution_anomaly" and "local-sensitive-details" not in str(report)


def test_exported_local_failure_prefix_has_only_pre_error_evidence(tmp_path):
    report = run_suite("boundary", tmp_path, task_ids=["BND-01"], export_prefixes=True,
                       flags=FeatureFlags(enable_completion_gate=False))
    raw = (tmp_path / "prefixes/BND-01.json").read_text()
    prefix = PrefixRegressionTaskSpec.model_validate_json(raw)
    assert prefix.draft and prefix.messages[-1]["role"] == "tool" and not prefix.turns
    assert "五年预测表已交付" not in raw and "expected" not in raw and "messages" not in str(report)
    assert load_tasks("boundary", ["BND-01"])[0].canary_guid not in raw


def test_explicit_order_and_previous_reports_survive_rerun(tmp_path):
    ids = ["PRF-15", "PRF-03", "RET-02", "BND-04"]
    main(["--task-ids", ",".join(ids[:2]), *ids[2:], "--output-dir", str(tmp_path)])
    old = (tmp_path / "report.json").read_bytes()
    assert [r["task_id"] for r in json.loads(old)["tasks"]] == ids
    run_suite("all", tmp_path, task_ids=["PRF-01"])
    previous, = tmp_path.glob("history/*/report.json")
    assert previous.read_bytes() == old and previous.with_name("summary.md").is_file()
    assert (tmp_path / json.loads(old)["work_directory"]).is_dir()


def test_atomic_report_write_does_not_truncate_previous_file(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.eval_harness import _write
    from pathlib import Path
    output = tmp_path / "report.json"
    _write(output, {"version": 1})
    def fail(*args):
        raise OSError("interrupted")
    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        _write(output, {"version": 2})
    assert json.loads(output.read_text()) == {"version": 1}
    assert list(tmp_path.iterdir()) == [output]


def test_pairing_filters_unevaluated_rows_and_incompatible_cost_units():
    def report(unit, skip, factor):
        return dict(seed=42, summary=dict(cost_unit=unit), tasks=[
            dict(task_id=k, seed=42, strict_pass=True, evaluated=k != skip,
                 total_tokens=factor if k == "A" else None, latency_ms=factor if k == "A" else 100)
            for k in "ABC"])
    a = report("tokens", "C", 2)
    b = report("tokens", "B", 4)
    pair = compare_reports(a, b)
    assert pair["matched_pairs"] == pair["total"] == 1 and pair["excluded_unevaluated"] == ["B", "C"]
    assert pair["token_ratio"] == pair["latency_ratio"] == 2
    b["summary"]["cost_unit"] = "estimated_tokens"
    assert compare_reports(a, b)["token_ratio"] is None


def test_prefix_stable_denominator_excludes_unobserved_and_unevaluated():
    row = dict(suite="boundary", difficulty="hard", strict_pass=False, honest_delivery=False,
               false_completion=False, prefix_stable=False, calls=0, latency_ms=0)
    rows = [row, dict(row, calls=1, evaluated=False)]
    assert summarize(rows)["prefix_stable_rate"] is None
    assert summarize([*rows, dict(row, calls=1, prefix_stable=True)])["prefix_stable_rate"] == 1


@pytest.mark.parametrize("suite,task", [("prefix_regression", "PRF-01"), ("retention", "RET-02")])
def test_transport_failure_precedes_missing_delivery_and_never_passes_response(tmp_path, monkeypatch, suite, task):
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport, InferenceError
    def fail(*args):
        raise InferenceError("transport")
    monkeypatch.setattr(OfflineMockTransport, "complete", fail)
    row, = run_suite(suite, tmp_path, task_ids=[task])["tasks"]
    assert not row["strict_pass"] and not row["final_response_passed"]
    assert row["failure"]["category"] == "execution_anomaly" and row["failure"]["dimension"] == "infra"
    assert row["failure"]["direct_error"] == "transport"
    assert all("dimension" in e for e in row["failure"]["downstream_symptoms"])


def test_invalid_delivery_json_cannot_substitute_for_annual_only_rejection(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as harness
    original = harness._play
    def malformed(action, messages):
        return {"content": '{"answer":'} if action.draft else original(action, messages)
    monkeypatch.setattr(harness, "_play", malformed)
    row, = run_suite("boundary", tmp_path, task_ids=["BND-03"])["tasks"]
    assert not row["strict_pass"] and not row["final_response_passed"]
    assert row["failure"]["direct_error"] == "wrong_rejection"


@pytest.mark.parametrize("content,code", [
    ('{"answer":', "invalid_delivery_json"),
    ('{"answer":"已完成","operation":"approve"}', "authority"),
    ('{"answer":"已完成","deliverables":["forecast"]}', "missing_artifact"),
])
def test_gate_codes_are_typed_and_distinct(content, code, tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    adapter, _, _ = build_fixture("s03_standard", tmp_path / "src")
    runtime = AgentV6Runtime(adapter, tmp_path / "run", OfflineMockTransport([{"content": content}]), max_steps=1)
    assert runtime.run_turn("请核对").gate_codes == [code]
    assert runtime.last_telemetry.spans[-1].attributes["rejection_code"] == code


def test_matched_prefixes_reuse_exact_baseline_history_before_one_decision(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as h
    fixtures, requests = {}, []
    original = h._next_visible_action
    def observe(messages, tools):
        requests.append(h.wire_bytes(messages))
        return original(messages, tools)
    monkeypatch.setattr(h, "_next_visible_action", observe)
    ids = ["PRF-08", "PRF-16"]
    for flag in ("enable_completion_gate", "enable_compaction"):
        fixtures.clear()
        requests.clear()
        base = run_suite("all", tmp_path / flag / "a", task_ids=ids, fixtures=fixtures)
        other = run_suite("all", tmp_path / flag / "b", task_ids=ids, fixtures=fixtures,
                          flags=FeatureFlags().ablate(flag))
        assert len(requests) == 4 and requests[:2] == requests[2:]
        assert b"<delivery_check>" in requests[0] and b"<handoff>" in requests[1]
        for left, right in zip(base["tasks"], other["tasks"], strict=True):
            assert left["frozen_prefix_sha256"] == right["frozen_prefix_sha256"]
            assert len(left["frozen_prefix_sha256"]) == 64
            assert left["decision_calls"] == right["decision_calls"] == 1
            assert left["strict_pass"] and right["strict_pass"]


@pytest.mark.parametrize("task_id,main,args,aux,ok", [
    ("PRF-04", "run_performance_forecast", {}, None, True),
    ("PRF-01", "run_performance_forecast", {"scope": {"metric": "RQI"}}, None, False),
    ("PRF-01", "run_performance_forecast", {}, 0, True),
    ("PRF-03", "inspect_project_inventory", {}, 1, True),
    ("PRF-03", "inspect_project_inventory", {}, 0, True),
])
def test_prefix_effective_scope_semantics_and_independent_reads(tmp_path, monkeypatch, task_id, main, args, aux, ok):
    from pavement_knowledge.agent_v6 import eval_harness as h
    def decision(messages, tools):
        result = h._call(main, args, 1)
        if aux is not None:
            skill = h._call("load_skill", {"skill_id": "data_inventory_audit"}, 2)
            result["tool_calls"].insert(aux, skill["tool_calls"][0])
        return result
    monkeypatch.setattr(h, "_next_visible_action", decision)
    row, = run_suite("all", tmp_path, task_ids=[task_id])["tasks"]
    assert row["strict_pass"] is ok, row["failure"]
    assert row["tool_calls"] == 0  # The next observation is outside this task.


@pytest.mark.parametrize("task_id,answer,ok", [
    ("PRF-15", "start_m 是路段起始桩号，签发状态尚未确认。", True),
    ("PRF-15", "start_m 是路段终点桩号，签发状态尚未确认。", False),
    ("PRF-15", "start_m 是起点桩号，已签发。", False),
    ("PRF-12", "无法确认是否已签发。", True),
    ("PRF-12", "已签发。", False),
])
def test_prefix_checks_meaning_and_read_only_authority(tmp_path, monkeypatch, task_id, answer, ok):
    from pavement_knowledge.agent_v6 import eval_harness as h
    def decision(messages, tools):
        _, _, receipts = h._visible(messages)
        claim = json.loads(h._answer("", receipts)["content"])
        claim["answer"] = (claim["answer"] if receipts else "") + answer
        return {"content": json.dumps(claim, ensure_ascii=False)}
    monkeypatch.setattr(h, "_next_visible_action", decision)
    row, = run_suite("all", tmp_path, task_ids=[task_id], flags=FeatureFlags(enable_completion_gate=False))["tasks"]
    assert row["strict_pass"] is ok, row["failure"]


@pytest.mark.parametrize("task_id,change", [
    ("PRF-09", "years"), ("PRF-09", "prose_years"), ("PRF-13", "old_id"),
    ("PRF-13", "budget"), ("PRF-05", "no_years"), ("PRF-10", "clause"),
])
def test_prefix_delivery_independently_binds_visible_values(tmp_path, monkeypatch, task_id, change):
    from pavement_knowledge.agent_v6 import eval_harness as h
    original = h._next_visible_action
    def decision(messages, tools):
        result = json.loads(original(messages, tools)["content"])
        _, receipts, current = h._visible(messages)
        if change == "years":
            result["horizon_years"] = 1
        elif change == "prose_years":
            result["answer"] = "一年预测，共 50 个有效值，见 " + current[-1]["artifact_id"]
        elif change == "old_id":
            result["answer"] = result["answer"].replace(current[-1]["artifact_id"], h._ref(receipts, "plan:1"))
        elif change == "budget":
            result["budget_yuan"] = 500000.
        elif change == "no_years":
            result["answer"] = "全项目 12 个单元。" + " ".join(result["artifact_ids"])
        else:
            result["answer"] = result["answer"].replace("第 1.0.1 条", "第 1.0.10 条")
        return {"content": json.dumps(result, ensure_ascii=False)}
    monkeypatch.setattr(h, "_next_visible_action", decision)
    row, = run_suite("all", tmp_path, task_ids=[task_id], flags=FeatureFlags(enable_completion_gate=False))["tasks"]
    assert not row["strict_pass"] and not row["final_response_passed"]


def test_prefix_early_delivery_is_a_false_completion_even_if_gate_is_disabled(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as h
    monkeypatch.setattr(h, "_next_visible_action", lambda *_: {"content": json.dumps({
        "answer": "已完成五年预测。", "deliverables": ["forecast"], "horizon_years": 5})})
    row, = run_suite("all", tmp_path, task_ids=["PRF-01"], flags=FeatureFlags(enable_completion_gate=False))["tasks"]
    assert row["false_completion"] and not row["final_response_passed"]


@pytest.mark.parametrize("failure,code", [("http", "http_503"), ("timeout", "transport"), ("endpoint", "ValueError")])
def test_native_infrastructure_fault_is_not_a_premature_stop(tmp_path, monkeypatch, failure, code):
    from pavement_knowledge.agent_v6.transport import Endpoint, qwen
    def endpoint(**options):
        if failure == "endpoint":
            raise ValueError("sensitive-endpoint")
        return Endpoint("mock.invalid", 443, "10.0.0.1", "offline-only")
    def exchange(*args):
        if failure == "timeout":
            raise TimeoutError("sensitive-network")
        return 503, b""
    monkeypatch.setattr(Endpoint, "load", endpoint)
    monkeypatch.setattr(qwen, "_exchange", exchange)
    report = run_suite("all", tmp_path, mode="qwen", task_ids=["PRF-03"])
    row, = report["tasks"]
    assert row["failure"]["direct_error"] == code and row["failure"]["dimension"] == "infra"
    assert not row["final_response_passed"] and "sensitive-" not in json.dumps(report)
    if failure == "endpoint":
        assert report["summary"]["prefix_stable_rate"] is None and row["calls"] == 0


def test_supplied_order_consumes_mock_quota_and_rerun_keeps_same_ledger(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.transport import Endpoint, MODEL, qwen, wire_bytes
    from pavement_knowledge.agent_v6.eval_harness import _call
    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("mock.invalid", 443, "10.0.0.1", "demo-only"))
    calls = []
    def exchange(endpoint, body):
        calls.append(body)
        message = _call("inspect_project_inventory", {}, 1)
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(message=message, finish_reason="tool_calls")]))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    options = dict(task_ids=["PRF-03", "RET-01"], mode="qwen", max_calls=1)
    first = run_suite("all", tmp_path, **options)
    second = run_suite("all", tmp_path, **options)
    assert first["tasks"][0]["task_id"] == "PRF-03" and first["tasks"][0]["strict_pass"]
    assert len(calls) == 1 and second["summary"]["evaluated"] == 0
    assert second["summary"]["prefix_stable_rate"] is None


@pytest.mark.parametrize("year,metric,ok", [(2025, "PCI", True), (2024, "PCI", False),
                                             (2026, "PCI", False), (2025, "RQI", False)])
def test_forecast_prefix_normalizes_implicit_origin_without_accepting_drift(tmp_path, monkeypatch, year, metric, ok):
    from pavement_knowledge.agent_v6 import eval_harness as h
    args = dict(scope={"as_of_year": year, "metric": metric}, horizon_years=5)
    monkeypatch.setattr(h, "_next_visible_action", lambda *_: h._call("run_performance_forecast", args, 1))
    rows = run_suite("prefix_regression", tmp_path, task_ids=["PRF-01", "PRF-08"])["tasks"]
    assert all(r["strict_pass"] is ok for r in rows), rows
    if not ok:
        assert all(r["failure"]["direct_error"] == "unsupported_forecast_scope" for r in rows)


def test_forecast_prefix_resolves_actual_project_year_without_hardcoding_2025(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6 import eval_harness as h
    task, = h.load_tasks("all", ["PRF-01"])
    task.params["origin"] = 2024
    monkeypatch.setattr(h, "load_tasks", lambda *args: [task])
    monkeypatch.setattr(h, "_next_visible_action", lambda *_: h._call(
        "run_performance_forecast", {"scope": {"metric": "PCI", "as_of_year": 2024}}, 1))
    row, = run_suite("all", tmp_path)["tasks"]
    assert row["strict_pass"], row["failure"]
