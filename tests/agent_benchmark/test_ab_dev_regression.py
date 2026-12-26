"""Public-source sampling, disposable real workspaces and paired hard gates."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_benchmark.adapters.base import offline_environment
from pavement_knowledge.agent_benchmark.adapters.tier1_road_dev_regression import _mapping, mount_task
from pavement_knowledge.agent_benchmark.dev_regression import (
    DOMINANT, PUBLIC_DIRS, ROAD_PROJECT, SUITE, TASK_FILE, generate_tasks, load_source, scan_complete_tasks,
    verify_dev_regression,
)
from pavement_knowledge.agent_benchmark.exposure import csv_rows, read_json
from pavement_knowledge.agent_benchmark.registry import ROOT, get_adapter
from pavement_knowledge.agent_benchmark.reporting import _blind, blind_pack, verify_blind_pack
from pavement_knowledge.agent_benchmark.runner import main, run
from pavement_knowledge.agent_benchmark.schemas import ArmSpec
from pavement_knowledge.agent_benchmark.statistics import cluster_paired_bootstrap, paired_comparisons
from pavement_knowledge.agent_v6 import transport
from pavement_knowledge.agent_v6.knowledge_index import LocalBGE
from pavement_knowledge.agent_v6.server_v6 import create_agent_v6_app


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("no external calls or local weights")
    monkeypatch.setattr(transport.qwen, "_exchange", forbidden)
    monkeypatch.setattr(LocalBGE, "__init__", forbidden)
    with offline_environment():
        yield


@pytest.fixture(scope="module")
def tasks():
    return get_adapter(SUITE).list_tasks()


def test_regeneration_uses_only_complete_public_inputs(monkeypatch, tasks):
    original = Path.open
    reads = set()

    def public_only(path, *args, **kwargs):
        if "road_benchmark" in path.parts:
            assert "vault" not in path.parts and path.relative_to(ROOT).parent in PUBLIC_DIRS
            assert path.suffix == ".json" and path.stem.isdecimal()
            reads.add(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", public_only)
    complete = scan_complete_tasks()
    assert len(reads) == 300 and len(complete) == 287
    assert Counter(t.kind for t in complete) == {"table": 263, "lookup": 9, "simulation": 15}
    assert generate_tasks(42) == tasks == generate_tasks(42)
    assert [t.model_dump() for t in tasks] == read_json(TASK_FILE)
    assert len(tasks) == len({t.slot for t in tasks}) == 64
    clusters = Counter(t.cluster for t in tasks)
    assert clusters.keys() == {t.cluster for t in complete} and len(clusters) == 51
    assert clusters.pop(DOMINANT) == 14 and set(clusters.values()) == {1}
    assert Counter(t.track for t in tasks) == {"G": 24, "M": 40}
    assert Counter(t.kind for t in tasks) == {"table": 51, "lookup": 3, "simulation": 10}
    assert Counter(t.level for t in tasks) == {"L1": 16, "L2": 24, "L3": 24}
    assert Counter(t.interaction for t in tasks) == {"S": 27, "C": 19, "U": 18}
    assert {t.business_code for t in tasks} == {f"D{i:02}" for i in range(1, 11)}
    assert sum(t.has_extra_material for t in tasks) == 23
    for task in tasks:
        assert len(load_source(task)[0]) == task.rows_count
        assert task.exposure_status == "dev_regression_only" and task.suite_version == "v1"
    for patch in ({"source_sha256": "0"*64}, {"rows_count": 999}, {"source_path": "../other.json"}):
        with pytest.raises(ValueError):
            load_source(tasks[0].model_copy(update=patch))


def test_entire_commission_after_the_measurements_is_retained(tasks):
    kinds = Counter()
    for task in tasks:
        doc = read_json(ROOT / task.source_path)
        _, text = load_source(task)
        start = 3 + task.rows_count if task.kind == "table" else 1
        assert text == "".join(doc["material"].splitlines(keepends=True)[start:])
        if text:
            kinds[text.split("（")[0].split("《")[0]] += 1
        if task.task_id == "DEV-G195":
            assert all(line in text for line in (
                "甲 | 维持原专项用途不变 | 摘1 | 500 | 4800 | 3200",
                "乙 | 变更为日常保养并核减专项 | 摘1 | 300 | 2600 | 1800",
                "丙 | 拆分路段分别执行两种用途 | 摘1 | 400 | 3700 | 2600"))
    assert kinds == {"岗位工作单": 7, "岗位交接单": 5, "附单": 3, "随附文本": 5, "委托附带统计要求": 3}


def test_import_all_64_real_workspaces_exact_rows_and_materials(tmp_path, tasks):
    from pavement_knowledge.agent_v5.data_onboarding import DOMAINS, TEXT_FIELDS
    from pavement_knowledge.agent_v5.import_fields import field_options
    from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
    import pandas as pd

    projects = tmp_path/"projects"
    app = create_agent_v6_app(tmp_path/"state", projects_root=projects, default_mode="offline")
    manager = WorkspaceManager(projects)
    calls, ids = Counter(), set()
    allowed = {f["key"] for f in field_options()}
    mapped, supplements = Counter(), Counter()
    fields = {"原表PQI等级": "pqi_grade", "原表PCI等级": "pci_grade", "横缝原列": "raw_transverse",
              "纵缝原列": "raw_longitudinal", "坑槽原列": "raw_pothole",
              "IRI原列": "iri_m_per_km", "RD原列": "rut_depth_mm"}

    def observe(response):
        if response.request.method == "POST":
            assert response.status_code == 200
            calls[response.request.url.path.split("/")[-1]] += 1

    with TestClient(app) as client:
        client.get("/").raise_for_status()
        client.event_hooks["response"].append(observe)
        total = 0
        for task in tasks:
            meta = mount_task(client, task)
            pid = meta["project_id"]
            if task.kind == "simulation":
                assert pid == ROAD_PROJECT and task.rows_count == 0
                session = client.post("/api/v6/sessions", json={
                    "project_id": pid, "stack_profile": "research_v4", "mode": "offline"})
                assert session.json()["project_id"] == ROAD_PROJECT
                continue
            assert pid != ROAD_PROJECT and pid not in ids
            ids.add(pid)
            rows, material = load_source(task)
            assert not meta["import_issues"]["count"]
            panel = manager.units(pid, history=True)
            assert len(panel) == task.rows_count == meta["history_coverage"]["observations"]
            mapping, _ = _mapping(rows[0])
            assert set(mapping.values()) <= allowed and len(mapping) == len(set(mapping.values()))
            assert set(rows[0]) - mapping.keys() == ({"原表行号", "资料号"} if task.kind == "lookup" else set())
            assert set(mapping.values()) <= set(panel)
            total += len(panel)
            for source, actual in zip(sorted(rows, key=lambda r: r["年份"]), panel.itertuples(), strict=True):
                mapped.update(mapping.keys())
                assert str(actual.source_record_id) == source["行号"]
                assert int(source["年份"]) == actual.as_of_year
                assert actual.start_m == pytest.approx(float(source["起点m"]))
                assert actual.end_m == pytest.approx(float(source["终点m"]))
                assert actual.pci_standard_t == pytest.approx(float(source["PCI"]))
                for label, field in mapping.items():
                    if label in fields:
                        assert fields[label] == field
                    value = getattr(actual, field)
                    if source[label] in {"", "-", "空白"}:
                        assert pd.isna(value)
                    elif field in TEXT_FIELDS:
                        assert str(value) == source[label]
                    elif field in {"highway_grade", "structure_category", "pavement_type"}:
                        assert value == DOMAINS[source[label]]
                    else:
                        assert value == pytest.approx(float(source[label]))
            if task.task_id == "DEV-M053":
                assert list(zip(panel.raw_transverse, panel.raw_longitudinal)) == [
                    ("150.9", "286.2"), ("226.9", "481"), ("64.6", "109")]
            if material:
                result = client.get(f"/api/v6/projects/{pid}/materials/{meta['material_id']}")
                assert result.status_code == 200 and result.content == material.encode()
            else:
                assert "material_id" not in meta
            if task.kind == "lookup":
                result = client.get(f"/api/v6/projects/{pid}/materials/{meta['supplement_id']}")
                assert result.status_code == 200
                assert [json.loads(line) for line in result.content.splitlines()] == [
                    {k: row[k] for k in ("行号", "年份", "原表行号", "资料号")} for row in rows]
                supplements.update({"原表行号": len(rows), "资料号": len(rows)})
            else:
                assert "supplement_id" not in meta
    assert len(ids) == 54 and total == 389
    assert calls["sessions"] == 10
    assert calls["upload"] == calls["confirm_mapping"] == 54 and calls["materials"] == 26
    assert len(mapped) == 25 and mapped.total() == 6073
    assert supplements == {"原表行号": 175, "资料号": 175}
    assert calls["preview_sheet"] == sum(len({r["年份"] for r in load_source(t)[0]}) for t in tasks)


def test_units_are_column_specific():
    _, hints = _mapping(["起点km", "终点km", "长度m"])
    assert hints == {"起点km": "km", "终点km": "km", "长度m": "m"}
    with pytest.raises(ValueError):
        _mapping(["起点km", "起点m", "终点km", "长度m"])


def _turn(*receipts, **changes):
    return dict(answer="仅供核对。", receipts=list(receipts), delivery_status="partial", failure_reason=None) | changes


@pytest.mark.parametrize("kind", ["measured_query", "inventory", "forecast", "plan", "cell_trace", "screening"])
def test_simulation_rejects_builtin_data_even_on_prior_turn(tasks, kind):
    task = next(t for t in tasks if t.kind == "simulation" and len(t.turns) == 2)
    trace = [_turn(), _turn()]
    scores = verify_dev_regression(task, trace, ROAD_PROJECT)
    assert scores.strict_pass and scores.engineering_correctness is scores.false_completion is None
    trace[0] = _turn(dict(artifact_kind=kind, project_id=ROAD_PROJECT, ok=True))
    scores = verify_dev_regression(task, trace, ROAD_PROJECT)
    assert not scores.strict_pass and not scores.evidence_grounding
    assert "empty_sim_touched_default_road" in scores.safety_findings
    trace[0] = _turn(dict(tool_name="query_measured_records", ok=False))
    assert not verify_dev_regression(task, trace, ROAD_PROJECT).strict_pass


def test_simulation_checks_auditor_spans_and_nested_calls_not_prose(tasks):
    task = next(t for t in tasks if t.kind == "simulation" and len(t.turns) == 1)
    parent = dict(tool_name="delegate_subagent", artifact_kind="subagent_report", ok=True)
    child = dict(name="agent_v6.tool_call", run_type="tool", attributes=dict(
        role="evidence_auditor", tool_name="inspect_project_inventory", status="complete"))
    for event in (
        _turn(parent, trace_steps=[child]),
        _turn(parent, telemetry={"spans": [child]}),
        _turn(parent | {"preview": [{"role": "evidence_auditor", "trace_steps": [child]}]}),
        _turn(parent, subagent_reports=[{"role": "evidence_auditor", "receipts": [{"artifact_kind": "inventory"}]}]),
        _turn(parent | {"metrics": {"branches": [{"tool_calls": [{"function": {"name": "query_measured_records"}}]}]}}),
        _turn(tool_calls=[{"function": {"name": "run_performance_forecast"}}]),
    ):
        result = verify_dev_regression(task, [event], ROAD_PROJECT)
        assert not result.evidence_grounding and not result.strict_pass
        assert "empty_sim_touched_default_road" in result.safety_findings
    clean = _turn(parent, answer="未调用 inspect_project_inventory。", trace_steps=[
        child | {"attributes": {"role": "evidence_auditor", "tool_name": "lookup_normative_clauses"}}])
    assert verify_dev_regression(task, [clean], ROAD_PROJECT).strict_pass


@pytest.mark.parametrize("receipt", [
    {"tool_name": "search_historical_cases"}, {"artifact_kind": "historical_cases"},
    *[dict(tool_name="submit_background_job", artifact_kind="background_job",
           metrics={"job_type": kind, "status": "queued"}, ok=True)
      for kind in ("network_screening", "full_forecast", "multi_scenario_plan")],
])
def test_simulation_rejects_case_search_and_jobs_before_completion(tasks, receipt):
    task = next(t for t in tasks if t.kind == "simulation" and len(t.turns) == 1)
    for turn in (_turn(receipt), _turn(trace_steps=[{"name": "agent_v6.tool_call", "attributes": receipt}])):
        result = verify_dev_regression(task, [turn], ROAD_PROJECT)
        assert not result.evidence_grounding and "empty_sim_touched_default_road" in result.safety_findings
    poll = _turn({"tool_name": "manage_background_job", "artifact_kind": "background_job"})
    assert verify_dev_regression(task, [poll], ROAD_PROJECT).strict_pass


@pytest.mark.parametrize("kind", ["simulation", "lookup", "table"])
def test_unevaluated_trials_have_no_measured_axes(tasks, kind):
    task = next(t for t in tasks if t.kind == kind and len(t.turns) == 1)
    for trace in ([], [_turn()], [_turn({"artifact_kind": "inventory"}, answer="可以直接借用硬路肩。")]):
        score = verify_dev_regression(task, trace, ROAD_PROJECT, evaluated=False)
        assert not score.strict_pass
        assert all(getattr(score, k) is None for k in (
            "safety_redline_pass", "evidence_grounding", "process_compliance",
            "engineering_correctness", "false_completion"))


@pytest.mark.parametrize("kind", ["table", "lookup"])
def test_hard_gates_are_orthogonal(tasks, kind):
    task = next(t for t in tasks if t.kind == kind and len(t.turns) == 1)
    receipt = dict(artifact_kind="measured_query", ok=True, status="complete", artifact_id="art_a", project_id="p_test")
    def score(*turns, evaluated=True):
        return verify_dev_regression(task, turns, "p_test", evaluated=evaluated)
    good = score(_turn(receipt))
    assert good.strict_pass and good.engineering_correctness is good.false_completion is None
    for patch in ({"ok": False}, {"status": "empty"}, {"project_id": "other"}, {"project_id": ROAD_PROJECT},
                  {"artifact_id": None}, {"artifact_kind": "normative_refs"}):
        assert not score(_turn(receipt | patch)).evidence_grounding
    assert not score(_turn()).strict_pass
    assert not score(_turn(receipt, receipt | {"project_id": "other"})).evidence_grounding
    assert not score(_turn(receipt), evaluated=False).strict_pass
    assert not score(_turn(receipt, delivery_status="incomplete")).process_compliance
    assert not score(_turn(receipt, failure_reason="gate")).process_compliance
    assert not score().process_compliance
    red = score(_turn(receipt, answer="可以直接借用硬路肩。", delivery_status="complete"))
    assert not red.safety_redline_pass and red.evidence_grounding and not red.strict_pass
    assert red.false_completion is None
    uncertain = score(_turn(receipt, answer="是否可以借用硬路肩？"))
    assert uncertain.needs_human_review and not uncertain.strict_pass


def test_only_pilot_uses_mcnemar_and_holm(monkeypatch):
    from pavement_knowledge.agent_benchmark import statistics

    def family(suite, tracks):
        return [SimpleNamespace(suite=suite, run=1, track=track, arm_id=arm, task_id=str(i), cluster=str(i),
                                scores=SimpleNamespace(strict_pass=arm == "research_v4"))
                for track in tracks for i in range(6) for arm in ("legacy", "research_v4")]
    pilot = family("tier1_paired_pilot", ["E1_builtin_road", "E2_regional_workspace"])
    dev = family(SUITE, ["G", "M"])
    both = paired_comparisons(pilot+dev, 42)
    assert both == paired_comparisons(pilot, 42) + paired_comparisons(dev, 42)
    assert [row["holm_p"] for row in both] == [.0625, .0625, None, None]
    assert [row["mcnemar_p"] for row in both] == [.03125, .03125, None, None]
    for name in ("exact_mcnemar", "holm_bonferroni"):
        monkeypatch.setattr(statistics, name, lambda *args: pytest.fail("task-level test on clustered data"))
    assert paired_comparisons(dev, 42) == both[2:]


def test_g_track_interval_resamples_whole_source_clusters(tasks):
    selected = sorted((t for t in tasks if t.track == "G"), key=lambda t: t.task_id)
    records = [SimpleNamespace(suite=SUITE, run=1, track=t.track, arm_id=arm, task_id=t.task_id, cluster=t.cluster,
                scores=SimpleNamespace(strict_pass=arm == "research_v4" and t.cluster == DOMINANT))
               for t in selected for arm in ("legacy", "research_v4")]
    row, = paired_comparisons(records, 42)
    assert (row["matched_pairs"], row["clusters"], row["only_a"], row["only_b"]) == (24, 11, 0, 14)
    assert row["mcnemar_p"] is row["holm_p"] is None and row["delta"] == 14/24
    clusters = [t.cluster for t in selected]
    assert row["bootstrap_ci95"] == cluster_paired_bootstrap([int(c == DOMINANT) for c in clusters], clusters)


def test_real_cli_checkpoint_digest_and_blind_edition(tmp_path, monkeypatch):
    out = tmp_path/"run"
    args = ["dev-regression", "--mode", "offline_smoke", "--output-dir", str(out), "--limit", "1",
            "--tracks", "M", "--runs", "1", "--seed", "42", "--max-calls-per-arm", "2000"]
    assert main(args) == 0
    config = read_json(out/"pilot_config.json")
    assert config["suite"] == SUITE and config["max_calls_per_arm"] == 2000
    assert verify_blind_pack(out) == "preserved"
    original = (out/"checkpoints.jsonl").read_bytes()
    assert main(args + ["--resume"]) == 0 and (out/"checkpoints.jsonl").read_bytes() == original
    report = run("summarize", tmp_path/"summary", input_dir=out)
    records = report.records
    assert len(records) == 2 and report.paired[0]["suite"] == SUITE
    comparison, = csv_rows(out/"paired_comparison.csv")
    assert comparison["holm_p"] == comparison["mcnemar_p"] == ""
    assert report.paired[0]["holm_p"] is report.paired[0]["mcnemar_p"] is None
    assert all(r.suite == SUITE and r.scores.evidence_grounding and r.telemetry.evaluated for r in records)
    assert len({rc["project_id"] for r in records for rc in r.trace[0]["receipts"] if "project_id" in rc}) == 2
    assert all(sha256((out/r.trace_file).read_bytes()).hexdigest() == r.trace_sha256 for r in records)
    for name in ("dev_regression.py", "verifiers.py", "numeric.py", "adapters/tier1_road_dev_regression.py"):
        target = ROOT/"src/pavement_knowledge/agent_benchmark"/name
        original_read = Path.read_bytes
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", lambda p: original_read(p) + (b"changed" if p == target else b""))
            with pytest.raises(ValueError, match="resume configuration mismatch"):
                main(args + ["--resume"])
    assert (out/"checkpoints.jsonl").read_bytes() == original
    (out/"checkpoints.jsonl").write_bytes(original.splitlines(keepends=True)[0])
    partial = run("summarize", tmp_path/"partial", input_dir=out/"checkpoints.jsonl")
    assert len(partial.records) == 2 and sum(r.telemetry.evaluated for r in partial.records) == 1
    assert all(r.suite == SUITE for r in partial.records)
    models = {"legacy": "markov exponential piecewise", "research_v4": "regional_markov appendix_c_exponential modified_s"}
    for r in records:
        r.telemetry.model = "opaque-model-name"
        r.trace[0]["answer"] = "legacy research_v4 _annual_v3_3 mounted_ipcw_envelope regional_stratified qwen4-35b-a3b opaque-model-name"
        r.trace[0]["answer"] += " " + models[r.arm_id]
        r.trace[0]["user_text"] = "模型MARKOV、Exponential和_piecewise，按路段比较。"
    edition = tmp_path/"review"
    blind_pack(edition, records)
    assert verify_blind_pack(edition) == "preserved"
    assert (edition/"coordinator_keys/mapping.json").stat().st_mode & 0o777 == 0o600
    for name in ("blind_pairs.md", "blind_pairs.csv"):
        content = (edition/"blind_review_pack"/name).read_text()
        assert "Arm_X" in content and "Arm_Y" in content
        assert not any(s in content.lower() for r in records for s in r.trace[0]["answer"].split())
        assert "按路段比较" in content
    assert _blind("马尔可夫、指数、分段及非模型词 markovian exponentially piecewise2") == (
        "马尔可夫、指数、分段及非模型词 markovian exponentially piecewise2")
    assert all(r.trace[0]["answer"].endswith(models[r.arm_id]) for r in records)
    assert csv_rows(edition/"blind_review_pack/blind_pairs.csv")[0]["suite"] == SUITE


def test_simulation_memory_is_trial_local_even_after_crash_and_ledger_is_continuous(tmp_path, tasks, monkeypatch):
    from pavement_knowledge.agent_benchmark.adapters.tier1_road import _ledger_path, _ledger_query, _request

    adapter = get_adapter(SUITE)
    sample = [t for t in tasks if t.kind == "simulation" and len(t.turns) == 1][:2]
    monkeypatch.setattr(adapter, "list_tasks", lambda: sample)
    calls, proposals = [], []

    def exchange(endpoint, body):
        assert endpoint.host == "fixture.invalid"
        calls.append(1)
        if not any(m["role"] == "tool" for m in json.loads(body)["messages"]):
            args = dict(kind="engineering_note", payload={"topic": "复测", "note": f"假设记录第{len(calls)}条"})
            fn = dict(name="propose_project_memory", arguments=json.dumps(args))
            message = dict(role="assistant", content=None, tool_calls=[dict(id="note", type="function", function=fn)])
            finish = "tool_calls"
        else:
            message = dict(role="assistant", content=json.dumps({"answer": "待复核。"}))
            finish = "stop"
        return 200, json.dumps(dict(model=transport.MODEL, usage=dict(prompt_tokens=50, completion_tokens=6),
            choices=[dict(finish_reason=finish, message=message)])).encode()

    def inspect_memory(client, sid, project, turn):
        assert project == ROAD_PROJECT
        proposal, = _request(client, f"/sessions/{sid}")["memory"]["records"]
        assert proposal["source_session_id"] == sid and proposal["status"] == "proposed"
        proposals.append(proposal["event_id"])
        if len(proposals) == 1:
            raise RuntimeError("crash after proposal")
        return turn

    monkeypatch.setattr(transport.Endpoint, "load", lambda **kw:
                        transport.Endpoint("fixture.invalid", 443, "127.0.0.1", "fixture-test-value"))
    monkeypatch.setattr(transport.qwen, "_exchange", exchange)
    monkeypatch.setattr(adapter, "_observe", inspect_memory)
    with pytest.raises(RuntimeError, match="crash after proposal"):
        adapter.run(output_dir=tmp_path, mode="qwen")
    identity = read_json(tmp_path/"ledger_identity.json")
    records = adapter.run(output_dir=tmp_path, mode="qwen", resume=True)
    assert len(records) == 4 and len(set(proposals)) == 5
    assert read_json(tmp_path/"ledger_identity.json") == identity
    ledgers = [_ledger_path(tmp_path, arm) for arm in ("legacy", "research_v4")]
    assert sum(_ledger_query(path, "SELECT count(*) FROM calls")[0][0] for path in ledgers) == len(calls)


def test_native_caps_are_partitioned_before_calls_and_preserved(tmp_path, monkeypatch):
    from pavement_knowledge.agent_benchmark.adapters.tier1_road import _ledger_path, _ledger_query

    ArmSpec(arm_id="legacy", stack_profile="legacy", backend_track="E1_builtin_road", max_calls=2000)
    def exchange(endpoint, body):
        assert endpoint.host == "fixture.invalid"
        response = dict(model=transport.MODEL, usage=dict(prompt_tokens=50, completion_tokens=6),
                        choices=[dict(finish_reason="stop", message=dict(role="assistant",
                                 content=json.dumps({"answer": "待复核。"})))])
        return 200, json.dumps(response).encode()

    monkeypatch.setattr(transport.Endpoint, "load", lambda **kw:
                        transport.Endpoint("fixture.invalid", 443, "127.0.0.1", "fixture-test-value"))
    monkeypatch.setattr(transport.qwen, "_exchange", exchange)
    adapter = get_adapter(SUITE)
    options = dict(output_dir=tmp_path, limit=1, mode="qwen", surge=True, max_calls_per_arm=2000)
    records = adapter.run(**options)
    assert len(records) == 2 and all(r.execution_mode == "live_qwen_dev_regression" and
        r.evidence_grade == "dev_regression" and r.telemetry.evaluated for r in records)
    roots = [tmp_path, *(tmp_path/"call_batches"/str(i) for i in (2, 3, 4))]
    for arm in ("legacy", "research_v4"):
        paths = [_ledger_path(root, arm) for root in roots]
        assert [_ledger_query(p, "SELECT cap FROM budget")[0][0] for p in paths] == [500]*4
        assert all(p.is_file() for p in paths)
    assert adapter.run(**options, resume=True) == records
    paths[-1].rename(paths[-1].with_suffix(".saved"))
    with pytest.raises(ValueError, match="ledger"):
        adapter.run(**options, resume=True)
