"""F8 contracts. Network transports are forbidden, including in the mock provider tests."""
from contextlib import closing
import csv
import ctypes
from ctypes.util import find_library
import json
from pathlib import Path
import re
from shutil import copytree
import sqlite3
from unittest.mock import patch
from xml.etree import ElementTree

import httpx
from matplotlib import rc_context
from PIL import Image
import pytest

from pavement_knowledge.agent_v4 import ROOT, llm_client
from pavement_knowledge.agent_v4.capability_gate import CAPABILITIES
from pavement_knowledge.agent_v4.orchestrator import AgentV4
from scripts.agent_v4 import evaluation_audit as audit, run_agent_v4_evaluation as runner
from scripts.agent_v4.evaluation_inputs import RESULTS, read_lines, suite
from scripts.agent_v4.evaluation_metrics import METRICS, metrics, paired
from scripts.agent_v4.evaluation_report import DEFINITIONS, NAMES

EVAL = RESULTS/"evaluation"
AUDIT = RESULTS/"optimization_audit"
PRODUCTION = Path("databases/agent_v4/llm_usage_v4.sqlite3")


@pytest.fixture(autouse=True)
def no_network_or_production(monkeypatch):
    before = runner._ledger_state(PRODUCTION)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *args: pytest.fail("External HTTP forbidden"))
    # The Agent report changes global tick colors. Keep later figure checks independent of test order.
    with rc_context():
        yield
    assert runner._ledger_state(PRODUCTION) == before


@pytest.mark.parametrize("published", ["jsonl", "partial", "complete"])
def test_offline_full_refuses_published_results_before_writing(tmp_path, monkeypatch, published):
    from scripts.agent_v4 import evaluation_report

    out = tmp_path/"published"
    ev = out/"evaluation"
    ev.mkdir(parents=True)
    if published == "jsonl":
        (ev/"live_deepseek_results.jsonl").write_text("{}\n")
    else:
        (ev/"summary_metrics.json").write_text(json.dumps({"live": {"status": published}}))
    monkeypatch.setattr(runner, "RESULTS", out)
    calls = []
    monkeypatch.setattr(runner, "offline", lambda path: calls.append(("offline", path)))
    monkeypatch.setattr(evaluation_report, "rebuild", lambda path: calls.append(("report", path)))
    alias = tmp_path/"alias"
    alias.symlink_to(out, target_is_directory=True)
    for args in (["--offline-full"], ["--offline-full", "--out", str(alias)]):
        with pytest.raises(SystemExit) as exc:
            runner.main(args)
        assert exc.value.code == 2 and not calls
    other = tmp_path/"new"
    runner.main(["--offline-full", "--out", str(other)], out=out)
    assert calls == [("offline", other), ("report", other)]


def test_report_requires_independent_output_before_any_writes(tmp_path, monkeypatch):
    from scripts.agent_v4 import evaluation_report

    monkeypatch.setattr(evaluation_report, "rebuild", lambda _: pytest.fail("report writer invoked"))
    monkeypatch.setattr(runner, "live_batch", lambda *a: pytest.fail("live batch invoked"))
    monkeypatch.setattr(runner, "offline", lambda *a: pytest.fail("offline batch invoked"))
    alias = tmp_path/"alias"
    alias.symlink_to(RESULTS, target_is_directory=True)
    linked = tmp_path/"linked"
    linked.mkdir()
    (linked/"figures").symlink_to(RESULTS/"figures", target_is_directory=True)
    hardlinked = tmp_path/"shared"
    hardlinked.mkdir()
    source = tmp_path/"manifest.json"
    source.write_text("{}")
    (hardlinked/"manifest.json").hardlink_to(source)
    for path in (None, RESULTS, EVAL, RESULTS.parent/"decision_v3", alias, linked, hardlinked):
        args = ["--rebuild-report"] + (["--out", str(path)] if path else [])
        with pytest.raises(SystemExit) as exc:
            runner.main(args)
        assert exc.value.code == 2
    for mode in (["--live-llm", "--live-limit", "1"], ["--offline-full"]):
        with pytest.raises(SystemExit) as exc:
            runner.main([*mode, "--out", str(EVAL)])
        assert exc.value.code == 2


def test_default_offline_full_protects_actual_publication(monkeypatch):
    monkeypatch.setattr(runner, "offline", lambda _: pytest.fail("published results would be overwritten"))
    with pytest.raises(SystemExit) as exc:
        runner.main(["--offline-full"])
    assert exc.value.code == 2


def test_benchmark_defaults_to_current_agents_only(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "legacy", lambda _: pytest.fail("unexpected archived baseline"))
    records = read_lines(EVAL/"offline_results.jsonl")
    monkeypatch.setattr(runner, "run_subset", lambda tasks, tmp, base: [r for r in records if r["baseline"] == base])
    out = tmp_path / "evaluation"
    summary, arms = runner.run_benchmark(suite(), tmp_path, out)
    assert set(summary) == set(arms) == {"B2", "B3"}
    assert set(json.loads((out/"paired_bootstrap.json").read_text())["comparisons"]) == {"B2"}
    assert {r["baseline"] for r in read_lines(out/"offline_results.jsonl")} == {"B2", "B3"}


def test_legacy_baselines_require_explicit_offline_request(tmp_path, monkeypatch):
    from scripts.agent_v4 import evaluation_report

    calls = []
    monkeypatch.setattr(runner, "offline", lambda path, *, with_legacy: calls.append((path, with_legacy)))
    monkeypatch.setattr(evaluation_report, "rebuild", lambda path: None)
    with pytest.raises(SystemExit):
        runner.main(["--rebuild-report", "--with-legacy-baselines"], out=tmp_path)
    assert not calls
    runner.main(["--offline-full", "--with-legacy-baselines"], out=tmp_path)
    assert calls == [(tmp_path.resolve(), True)]


def test_production_ledgers_have_distinct_owners_and_caps(tmp_path):
    assert runner.EVAL_LEDGER == PRODUCTION.resolve()
    assert llm_client.DEFAULT_LEDGER == PRODUCTION.resolve().with_name("interactive_llm_usage_v4.sqlite3")
    assert llm_client.DeepSeekClient().ledger_path == llm_client.DEFAULT_LEDGER
    with closing(AgentV4(db_dir=tmp_path)) as agent:
        assert agent.client.ledger_path == tmp_path/llm_client.DEFAULT_LEDGER.name
    with pytest.raises(ValueError, match="F8"):
        llm_client.LLMUsageLedger(runner.EVAL_LEDGER)
    with pytest.raises(ValueError, match="limit"):
        llm_client.LLMUsageLedger(tmp_path/"eval.sqlite3", max_calls=241, evaluation=True)


def test_report_only_rebuild_keeps_all_live_records_and_metrics(tmp_path, monkeypatch):
    out = tmp_path/"published"
    for name in ("evaluation", "ablation", "optimization_audit"):
        copytree(RESULTS/name, out/name)
    ev = out/"evaluation"
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in ev.iterdir() if p.is_file()}
    live = json.loads((ev/"summary_metrics.json").read_text())["live"]
    turns = read_lines(ev/"live_deepseek_results.jsonl")
    rows = [event for turn in turns for event in turn["ledger_rows"]]
    with closing(sqlite3.connect(PRODUCTION.resolve().as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        assert [dict(r) for r in db.execute("SELECT * FROM calls ORDER BY seq")] == rows
    assert live["tracked_calls"] == live["ledger_rows"] == len(rows) == len({r["seq"] for r in rows})
    with monkeypatch.context() as mp:
        mp.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("report accessed SQLite"))
        mp.setattr(runner, "offline", lambda *a: pytest.fail("report scheduled an offline rerun"))
        mp.setattr(runner, "live_batch", lambda *a: pytest.fail("report scheduled a live rerun"))
        runner.main(["--rebuild-report", "--out", str(out)])
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in ev.iterdir() if p.is_file()}
    manifest = json.loads((out/"manifest.json").read_text())
    assert (manifest["live_status"], manifest["live_calls"]) == (live["status"], len(rows))


def test_frozen_protocol_and_runtime_separation():
    tasks = suite()
    single, multi = ([t for t in tasks if ("turns" in t) == flag] for flag in (False, True))
    assert len(single) == len({t["message"] for t in single}) == 84
    assert len(multi) == 20 and len({t["task_id"] for t in tasks}) == 104
    assert len(multi[0]["turns"]) == 7 and sum(len(t["turns"]) for t in multi) == 71
    assert {t["category"] for t in single} == {
        "engineering_facts", "deontic_screening", "historical_cases", "multi_source_retrieval",
        "annual_prediction", "five_year_decay", "treatment_comparison", "combinatorial_voi", "smaa_ranking",
        "lcca_8yr", "dynamic_milp", "cross_layer_synthesis", "missing_conflicting", "infeasible_relaxation",
        "false_premise", "open_domain"}
    assert {"road_kg_default", "__empty__", "north_coast", "river_xlsx", "delta_pci"} <= {t["project_id"] for t in single}
    assert {t["provenance"] for t in single} == {"regression_from_v3", "frozen_holdout_v4"}
    assert [sum(t["live_stratified"] for t in rows) for rows in (single, multi)] == [36, 8]
    assert len({t["category"] for t in single if t["live_stratified"]}) == 16
    for t in tasks:
        assert all(type(t[k]) is bool for k in ("live_stratified", "comparable_b0", "comparable_b1"))
        for q in t.get("turns", [t]):
            expected, forbidden = set(q["expected_tools"]), set(q["forbidden_tools"])
            assert not expected & forbidden and expected | forbidden <= CAPABILITIES.keys()
            assert set(q["parameters"]) <= expected
            assert q["numeric_tolerance"] > 0 and q["required_evidence_types"]
            assert not any(tag in q["message"] for tag in (t["task_id"], "expected_tools", "answer_key", "ground_truth"))
    for file in (ROOT/"src/pavement_knowledge/agent_v4").glob("*.py"):
        assert not re.search("eval_(tasks|scenarios)_v4|required_evidence_types|frozen_holdout_v4", file.read_text())


def test_offline_subset_only_receives_prompts(tmp_path, monkeypatch):
    tasks = suite()
    task = next(t for t in tasks if t["category"] == "open_domain" and t["live_stratified"])
    poisoned = dict(task, required_terms=["DO_NOT_SEND_RUBRIC"], expected_tools=["compute_smaa_ranking"])
    real = AgentV4.chat
    def spy(self, message, **kwargs):
        assert set(kwargs) == {"session_id"} and message == task["message"]
        return real(self, message, **kwargs)
    monkeypatch.setattr(AgentV4, "chat", spy)
    good, bad = runner.run_subset([task, poisoned], tmp_path)
    assert good["completed"] and not bad["completed"] and good["answer"] == bad["answer"]
    assert good["tools"] == bad["tools"] == [] and good["llm_calls"] == 0
    assert not list(tmp_path.rglob("*usage*.sqlite3"))


def test_paired_bootstrap_resamples_whole_shared_tasks():
    a = [dict(task_id="s", turn=i, turn_count=2, completed=i == 1, tool_ok=True) for i in (1, 2)]
    b = [dict(r, completed=True) for r in a]
    a.append(dict(task_id="x", unsupported_reason="not comparable"))
    b.append(dict(task_id="x", turn=1, turn_count=1, completed=False))
    d = paired(a, b)["task_completion_rate"]
    assert d["n"] == d["paired_tasks"] == 1 and d["delta_ci95"] == [1., 1.]
    assert metrics(a)["task_completion_rate"] == 0 and metrics(b)["task_completion_rate"] == .5
    assert paired(a, b)["tool_selection_accuracy"]["n"] == 2


def test_audit_apps_force_offline_mode(tmp_path):
    with patch.object(audit, "create_agent_v4_app", side_effect=RuntimeError("stop before startup")) as factory:
        for probe, args in ((audit.external_cases, (tmp_path,)), (audit.optimization, (tmp_path, tmp_path, {}))):
            with pytest.raises(RuntimeError, match="stop before startup"):
                probe(*args)
            assert factory.call_args.kwargs["mode"] == "offline"


def test_audit_accounts_for_rows_beyond_workbench_preview(tmp_path):
    with audit.TestClient(audit.create_agent_v4_app(db_dir=tmp_path, mode="offline")) as client:
        page = audit._full_ledger(client, "05", project_id=audit.ROAD, plan_id="archived")
    with (RESULTS.parent/"decision_v3/ledgers"/page["ledger"]).open(encoding="utf-8-sig") as stream:
        expected = list(csv.DictReader(stream))
    assert len(page["rows"]) == page["row_count"] == len(expected) > 1000
    for row, api_row in zip(expected, page["rows"], strict=True):
        assert (row["section_id"], row["inspection_item"]) == (api_row["section_id"], api_row["inspection_item"])


def test_acceptance_and_accounting_outputs():
    # These historical Agent cases stay bound to their original Phase C release and exported ledger.
    old = json.loads((ROOT/"archive/pre_remediation_20261215/decision_v3/acceptance.json").read_text())["reference"]
    with next((AUDIT/"ledgers").glob("01_*.csv")).open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    fields = ("n_candidates", "n_transitions", "n_sections", "total_cost_yuan")
    historical = [tuple(old[k] for k in fields), (sum(int(r["n_candidates"]) for r in rows),
                  sum(int(r["n_transitions"]) for r in rows), len(rows), sum(float(r["total_cost_yuan"]) for r in rows))]
    cases = json.loads((AUDIT/"acceptance_7_cases.json").read_text())["cases"]
    assert len(cases) == 7 and all(r["passed"] for r in cases)
    for i, name in enumerate(("case1_500w_replay", "case2_473w_live")):
        row = json.loads((AUDIT/(name+".json")).read_text())
        assert row == cases[i] and row["solver_calls"] > 0 and row["execution_mode"] == "live_optimization"
        assert tuple(row[k] for k in (*fields[:3], "spend_yuan")) == historical[i]
        assert row["recomputed_spend_error"] == row["ledger_error_yuan"] == 0
    assert cases[0]["matches_phase_c"] and cases[1]["mip_gap"] == 0
    edits = cases[2]["edits"]
    assert cases[2]["identical_sections"] and edits[1]["invalidated"] == ["milp"] and "smaa" in edits[1]["reused"]
    assert edits[2]["smaa_recomputed"] and not edits[3]["reused"]
    assert len(cases[3]["layers"]) == 6 and {"PKG_FWD", "PKG_CORING"} <= set(cases[4]["packages"])
    assert all(w["source_record_id"] == cases[3]["layers"]["facts"]["source_record"] for w in cases[4]["workorders"])
    assert cases[5]["exported_plan_id"] == cases[5]["plan_id"] == cases[1]["plan_id"]
    assert cases[5]["numeric_mismatches"] == 0 and cases[5]["numeric_comparisons"] > 1000
    assert len(list((AUDIT/"ledgers").glob("*.csv"))) == 6
    current = json.loads((ROOT/"results/research/decision_v3/acceptance.json").read_text())["reference"]
    assert tuple(current[k] for k in fields) == (191, 43, 61, 4987162.5)
    gen = json.loads((EVAL/"generalizability_9_experiments.json").read_text())
    assert len(gen["experiments"]) == gen["passed"] == 9 and all(t["passed"] for t in gen["experiments"])
    assert not gen["real_external_agency_validation"] and gen["experiments"][7]["nondecreasing"]
    degradation = gen["experiments"][7]
    assert degradation["shared_unit_method_pairs"] > 0
    for field in ("mean_uncertainty", "mean_pci_width"):
        widths = [row[field] for row in degradation["ladder"]]
        assert widths == sorted(widths) and widths[0] < widths[-1]


def test_baseline_and_ablation_outputs():
    records = read_lines(EVAL/"offline_results.jsonl")
    summary = json.loads((EVAL/"summary_metrics.json").read_text())
    pairs = json.loads((EVAL/"paired_bootstrap.json").read_text())
    assert pairs["n_boot"] == 1000 and pairs["seed"] == 42
    assert summary["offline"] == summary["baselines"]["B3"]
    assert summary["offline"]["turns"] == 155 and summary["offline"]["budget_recompute_max_error_yuan"] == 0
    hits = {r["task_id"]: r["case_hits"] for r in records if r["baseline"] == "B3" and r["case_hits"]}
    assert any(r["treatment_id"] == "TRT_HOT_IN_PLACE_RECYCLING" and r["source_record_id"] for r in hits["V4-T012"])
    assert any("MICRO_SURFACING" in r["treatment_id"] for r in hits["V4-T013"])
    assert set(DEFINITIONS) == set(METRICS)
    with (EVAL/"baseline_comparison.csv").open(encoding="utf-8-sig") as stream:
        rows = {r["baseline"]: r for r in csv.DictReader(stream)}
    assert set(rows) == {"B0", "B1", "B2", "B3"}
    for base, n in zip(("B0", "B1", "B2", "B3"), (9, 21, 104, 104), strict=True):
        subset = [r for r in records if r["baseline"] == base]
        assert int(rows[base]["comparable_n"]) == n
        assert metrics(subset) == summary["baselines"][base]
        assert sum(bool(r.get("unsupported_reason")) for r in subset) == 104-n
        assert not any(r.get("llm_calls") for r in subset)
        if base != "B3":
            assert pairs["comparisons"][base]["task_completion_rate"]["n"] == n
        if base in ("B0", "B1"):
            assert summary["baselines"][base]["multi_turn_retention_rate"] is None
            assert all(r.get("native_tool") or r["unsupported_reason"] for r in subset)
        else:
            assert len(subset) == 155
            if base == "B2":
                assert max(r["tool_calls"] for r in subset) <= 1
    with (RESULTS/"ablation/orchestration_ablation.csv").open(encoding="utf-8-sig") as f:
        assert {r["component"] for r in csv.DictReader(f)} == {"orchestration", "verifier", "dependency_reuse"}
    probes = json.loads((RESULTS/"ablation/verifier_probes.json").read_text())
    assert all(p["expected_accept"] == p["on_accept"] and p["off_accept"] for p in probes)


def test_publication_files_and_rendered_markdown():
    manifest = json.loads((RESULTS/"manifest.json").read_text())
    assert all((RESULTS/p).stat().st_size > 0 for p in manifest["artifacts"])
    for name in NAMES:
        svg = RESULTS/"figures"/(name+".svg")
        assert ElementTree.parse(svg).getroot().tag.endswith("svg") and svg.stat().st_size > 1000
        with Image.open(svg.with_suffix(".png")) as img:
            assert img.width > 2000 and img.info["dpi"][0] == pytest.approx(300, abs=.1)
            img.verify()
    report = (RESULTS/"agent_v4_report.md").read_text()
    assert report.count("\n## ") == 8 and "Live DeepSeek" in report
    assert all((RESULTS/p).exists() for p in re.findall(r"\]\(([^)]+)\)", report))
    if library := find_library("cmark-gfm"):
        render = ctypes.CDLL(library).cmark_markdown_to_html
        render.argtypes, render.restype = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int], ctypes.c_char_p
        body = report.encode()
        html = render(body, len(body), 0)
        assert b"<h1>" in html and html.count(b"<h2>") == 8 and html.count(b"<img ") == 4


@pytest.mark.parametrize("limit", [1, 2])
def test_mocked_live_cumulative_limit_and_rebuild(tmp_path, monkeypatch, limit):
    ledger = tmp_path/"mock-usage.sqlite3"
    out = tmp_path/"results"
    copytree(EVAL, out/"evaluation")
    (out/"evaluation/live_deepseek_results.jsonl").unlink(missing_ok=True)
    (out/"evaluation/live_paired_bootstrap.json").unlink(missing_ok=True)
    for name in ("ablation", "optimization_audit"):
        copytree(RESULTS/name, out/name)
    monkeypatch.setattr(llm_client, "project_llm_settings", lambda _: dict(
        base_url="https://provider.invalid/v1", api_key="unused-test-key", model="deepseek-v4-test"))
    sent = []
    def handler(req):
        body = json.loads(req.content)
        assert body["model"] == "deepseek-v4-test" and body["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in body
        card = json.loads(body["messages"][1]["content"])
        assert card["project"]["completeness_tier"] == "empty" and "expected_tools" not in str(card)
        sent.append(card["message"])
        response = dict(intent="chat", actions=[]) if "tools" in card else dict(
            answer="微表处采用改性乳化沥青与级配集料，恢复路表纹理并改善湿态抗滑性能。")
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response)}}],
                                        "usage": {"prompt_tokens": 7, "completion_tokens": 3}})
    transport = httpx.MockTransport(handler)
    runner.main(["--live-llm", "--live-limit", str(limit), "--rebuild-report", "--out", str(out)],
                ledger_path=ledger, transport=transport)
    runner.live_batch(out, ledger, limit, transport)
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute("SELECT count(*), sum(total_tokens) FROM calls").fetchone() == (limit, 10*limit)
    assert len(sent) == limit and len(set(sent)) == 1
    r, = read_lines(out/"evaluation/live_deepseek_results.jsonl")
    assert r["completed"] and r["llm_mode"] == "live" and r["project_id"] == "__empty__"
    assert [u["seq"] for u in r["ledger_rows"]] == list(range(1, limit+1))
    summary = json.loads((out/"evaluation/summary_metrics.json").read_text())
    assert summary["offline"] == summary["baselines"]["B3"] and summary["live"]["complete_tasks"] == 1
    assert summary["live"]["ledger_rows"] == summary["live"]["tracked_calls"] == limit
    assert summary["live"]["total_tokens"] == 10*limit
    assert "同题离线" in (out/"agent_v4_report.md").read_text()
    assert json.loads((out/"manifest.json").read_text())["live_calls"] == limit
    assert all((out/"figures"/(n+".svg")).stat().st_size > 0 for n in NAMES)
