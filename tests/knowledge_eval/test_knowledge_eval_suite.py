import csv
import hashlib
import itertools
import json
from stat import S_IMODE
from types import SimpleNamespace

import numpy as np
import pytest

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.knowledge_eval import CONFIG, DB, ROOT, runner, stats
from pavement_knowledge.knowledge_eval import eval_k1_governance as k1
from pavement_knowledge.knowledge_eval import eval_k2_normative as k2
from pavement_knowledge.knowledge_eval import eval_k5_cases as k5
from pavement_knowledge.knowledge_eval import eval_k6_continuity as k6
from pavement_knowledge.knowledge_eval.providers import Providers
from pavement_knowledge.knowledge_eval.schemas import Governance


def snapshot():
    roots = (
        "data/raw",
        "data/standard",
        "data/knowledge_v4_2",
        "data/knowledge_v4_3",
        "ontology",
        "databases/agent_v4",
        "results/research/knowledge_v4_2",
        "results/research/knowledge_v4_3",
        "results/research/road_benchmark/independent_bank_20261217_v1/vault",
        "docs/presentation",
        "src/pavement_knowledge/knowledge_v4_1",
        "src/pavement_knowledge/knowledge_v4_2",
        "src/pavement_knowledge/agent_v5",
        "src/pavement_knowledge/agent_v6",
    )
    files = [
        DB,
        ROOT / "src/pavement_knowledge/core/manifests.py",
        ROOT / "PROJECT_CONTEXT.md",
        ROOT / "docs/progress.md",
        *(ROOT / "configs/thesis_evaluation_v3").glob("mainline_*.json"),
    ]
    files.extend(p for r in roots for p in (ROOT / r).rglob("*"))
    return sha256(DB), {str(p): (p.lstat().st_mtime_ns, p.lstat().st_size, p.lstat().st_mode) for p in files}


@pytest.fixture(scope="module", autouse=True)
def frozen_paths():
    before = snapshot()
    yield
    assert snapshot() == before


def test_exact_noninteger_sign_swaps():
    values = np.array([1 / 3, -0.2, 1 / 7, 0, 0.33])
    expected = np.mean(
        [
            abs(np.dot(s, values)) >= abs(values.sum()) - 1e-12
            for s in itertools.product((-1, 1), repeat=len(values))
        ]
    )
    assert stats.sign_swap(values) == expected
    assert stats.sign_swap([1] * 20 + [0] * 10) == 2 / 2**20
    assert stats.sign_swap([0, 0]) == 1


def test_monte_carlo_plus_one():
    assert stats.sign_swap([1] * 21) == 1 / 10001
    d = [1, -1, 0] * 13
    assert stats.sign_swap(d) == stats.sign_swap(d) == 1


def test_whole_question_bootstrap_and_wilson():
    d = np.array([3, -1, 0, 1])
    den = np.array([4, 1, 2, 3])
    ix = np.random.default_rng(42).integers(4, size=(2000, 4))
    expected = np.percentile(d[ix].sum(1) / den[ix].sum(1), [2.5, 97.5])
    np.testing.assert_allclose(stats.bootstrap(d, den), expected)
    assert stats.wilson(5, 10) == pytest.approx([0.23659309, 0.76340691])
    assert stats.wilson(0, 10)[0] == pytest.approx(0)
    with pytest.raises(ValueError):
        stats.compare([{"query_id": "a"}], [{"query_id": "b"}], ["hits"])


def test_multi_anchor_gain_and_missing_gold():
    r = stats.scores(["a", "c", "b"], ["a", "b"])
    assert r["recall@1"] == 0.5 and r["recall@3"] == 1
    assert r["ndcg@3"] == pytest.approx(1.5 / (1 + 1 / np.log2(3)))
    assert not any(stats.scores([], ["a"]).values())


def test_verified_suite():
    items = k2.load_suite()
    assert len(items) == 96
    for q in items:
        if q["stratum"] == "implicit_engineering":
            k2.validate_implicit(q["query"])
    assert len({q["standard_code"] for q in items if q["stratum"] == "implicit_engineering"}) == 8


@pytest.mark.parametrize("text", ["JTG/T 5310-2026", "表A.0.1", "第5.5.3条", "式（7.4.5-1）", "§A.2.7"])
def test_implicit_locator_rejected(text):
    with pytest.raises(ValueError):
        k2.validate_implicit(text)


def test_no_silent_cpu(monkeypatch):
    monkeypatch.setenv("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    with pytest.raises(RuntimeError, match="MPS"):
        Providers("full-mps")


def test_pending_edge_trip(monkeypatch):
    edge = k1.pending()[0]
    original = k1.pack_normative_subgraph

    def injected(seeds, *args, **kwargs):
        out = original(seeds, *args, **kwargs)
        if seeds == [edge["from_clause_id"]]:
            out["edges"].append({"edge_id": edge["edge_id"], "from_id": seeds[0], "to_id": edge["to_id"]})
        return out

    monkeypatch.setattr(k1, "pack_normative_subgraph", injected)
    result = k1.run(Providers("fast-no-mps"))
    assert [g.name for g in result.gates if not g.passed] == ["pending_traversals"]


def test_route_and_cutoff_trip(monkeypatch):
    row = {
        "source_case_id": "injected",
        "route_id": "S14",
        "decision_cutoff_year": 2026,
        "after_eval_year": 2027,
    }
    metrics = {"case_source": k5.REFERENCE, "cohort_total": 1, "is_causal_effect_claimed": False}
    for key in k5.QUANTILES:
        metrics[key + "_quantiles"] = dict.fromkeys(("p25", "p50", "p75"))
    monkeypatch.setattr(
        k5, "search_historical_cases", lambda **kw: SimpleNamespace(rows=[row], metrics=metrics)
    )
    probe = {"filters": {"case_source": k5.REFERENCE, "as_of_year": 2025, "exclude_route_id": "S14"}}
    got = k5._probe(probe, {}, {}, set(), None)
    assert {"route", "future", "ineligible_case"} <= set(got["violations"])


def test_fail_closed_report_and_no_following_module(tmp_path, monkeypatch):
    result = Governance()
    result.check("quarantine_leakage", 1, detail={"query_id": "injected"})
    monkeypatch.setattr(k1, "run", lambda p: result)
    monkeypatch.setattr(k2, "run", lambda p: pytest.fail("continued beyond failed gate"))
    summary = runner.run("k1,k2", output_dir=tmp_path)
    assert summary["status"] == "FAIL" and summary["not_run"] == ["k2"]
    assert (
        json.loads((tmp_path / "failure_evidence.json").read_bytes())[0]["detail"]["query_id"] == "injected"
    )


def test_output_path_guards():
    with pytest.raises(ValueError):
        runner._selection("k1,k2,k2")
    with pytest.raises(ValueError):
        runner._output(ROOT / "data/standard/example")
    with pytest.raises(ValueError):
        runner._output(CONFIG)


def test_continuity_and_blank_blind_pack(tmp_path, monkeypatch):
    # Inspect only the write-time digest and the source of side permutations.
    digests, side_draws = [], []
    write, random_source = k6._private_new, k6.secrets.SystemRandom

    def record_digest(path, data):
        if path.name == "mapping.json":
            digests.append(hashlib.sha256(data).hexdigest())
        write(path, data)

    class SideRandom(random_source):
        def shuffle(self, arms):
            side_draws.append(len(arms))
            super().shuffle(arms)

    monkeypatch.setattr(k6, "_private_new", record_digest)
    monkeypatch.setattr(k6.secrets, "SystemRandom", SideRandom)
    summary = runner.run("k6", output_dir=tmp_path)
    assert summary["status"] == "PASS"
    assert summary["kpis"]["k6"]["units"] == 14090
    folder = tmp_path / "blind_pack_v4_3"
    assert S_IMODE((folder / "mapping.json").stat().st_mode) == 0o600
    sheet = folder / "reviewer/worksheet.csv"
    with sheet.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len({r["pair_id"] for r in rows}) == 24
    assert all(r["evidence_A"] and r["evidence_B"] for r in rows)
    assert all(not r[key] for r in rows for key in ("score_A", "score_B", "preference", "comments"))
    assert all(arm not in sheet.read_text() for arm in (*k2.ARMS, "PCST", "greedy"))
    questions = {r["question"] for r in rows}
    suite = k2.load_suite()
    hops = {q["query"] for q in suite if q["stratum"] == "multihop_subgraph"}
    implicit = [q for q in suite if q["stratum"] == "implicit_engineering" and q["query"] in questions]
    assert len(questions) == 24 and hops <= questions
    assert len(implicit) == len({q["standard_code"] for q in implicit}) == 4
    differing = sum(r["evidence_A"] != r["evidence_B"] for r in rows)
    blind = summary["kpis"]["k6"]["blind_pack"]
    assert side_draws == [2] * 24
    assert digests == [blind["mapping_sha256"]]
    assert blind["per_stratum"] == {"multihop_subgraph": 20, "implicit_engineering": 4}
    assert (blind["differing_evidence"], blind["identical_evidence"]) == (differing, 24 - differing)
    assert (
        json.loads((tmp_path / "dashboard_payload.json").read_bytes())["summary"]["kpis"]["k6"]["blind_pack"]
        == blind
    )
    for name in ("summary.json", "dashboard_payload.json"):
        text = (tmp_path / name).read_text()
        assert "PAIR-" not in text and "mapping.json" not in text


@pytest.fixture
def previous(tmp_path, monkeypatch):
    out = tmp_path / "knowledge_eval_v1"
    out.mkdir()
    monkeypatch.setattr(runner, "DEFAULT_OUTPUT", out)
    monkeypatch.setattr(runner, "Providers", lambda mode: Providers("fast-no-mps"))
    monkeypatch.setattr(runner, "MODULES", {"k1": k1})
    (out / "summary.json").write_text("{}")
    (out / "failure_evidence.json").write_text("[]")
    sheet = out / "blind_pack_v4_3/reviewer/worksheet.csv"
    sheet.parent.mkdir(parents=True)
    sheet.write_text("score_A,score_B,preference,comments\n,,,\n")
    return out, sheet


@pytest.mark.parametrize("phase", ["provider", "input", "module", "exchange"])
def test_overwrite_failure_preserves_previous(previous, monkeypatch, phase):
    out, sheet = previous

    def fail(*args):
        raise RuntimeError(phase)

    monkeypatch.setattr(k1, "run", lambda providers: Governance())
    target, name = {
        "provider": (runner, "Providers"),
        "input": (runner, "_preflight"),
        "module": (k1, "run"),
        "exchange": (runner, "_exchange"),
    }[phase]
    monkeypatch.setattr(target, name, fail)
    with pytest.raises(RuntimeError, match=phase):
        runner.run(mode="full-mps", output_dir=out)
    assert sheet.exists() and (out / "summary.json").read_text() == "{}"
    assert not list(out.parent.glob("*.staging-*"))


def test_overwrite_preserves_review_filled_during_run(previous, monkeypatch):
    out, sheet = previous

    def review(providers):
        sheet.write_text("score_A,score_B,preference,comments\n0,,,\n")
        return Governance()

    monkeypatch.setattr(k1, "run", review)
    with pytest.raises(FileExistsError, match="nonblank"):
        runner.run(mode="full-mps", output_dir=out)
    with pytest.raises(FileExistsError, match="nonblank"):
        runner._output(out, replace=True)
    assert "0,,," in sheet.read_text() and (out / "summary.json").read_text() == "{}"


def test_overwrite_publishes_only_on_pass(previous, monkeypatch):
    out, sheet = previous
    result = Governance()
    result.check("quarantine_leakage", 1)
    monkeypatch.setattr(k1, "run", lambda providers: result)
    assert runner.run(mode="full-mps", output_dir=out)["status"] == "FAIL"
    assert sheet.exists() and (out / "summary.json").read_text() == "{}"
    assert len(list(out.parent.glob("*.failed-*/failure_evidence.json"))) == 1
    result.gates.clear()
    result.check("quarantine_leakage", 0)
    assert runner.run(mode="full-mps", output_dir=out)["status"] == "PASS"
    assert json.loads((out / "summary.json").read_text())["passed"] == 1
    assert not (out / "failure_evidence.json").exists()
    assert not list(out.parent.glob("*.staging-*"))


def test_provenance_uses_mounted_database(tmp_path, monkeypatch):
    external = tmp_path / "external.duckdb"
    external.write_bytes(b"alternate fixture")
    monkeypatch.setenv("PK_DUCKDB_PATH", str(external))
    p = runner._provenance("fast-no-mps", Providers("fast-no-mps"), "start")
    assert p.database.path == str(external.resolve())
    assert p.database.sha256 == p.corpus_sha256[str(external.resolve())] == sha256(external)
    assert p.database.modules == ["k3", "k5", "k6"]
    assert str(DB.relative_to(ROOT)) not in p.corpus_sha256
    for path in (runner.PCST_CONFIG, runner.RULES, ROOT / "ontology/treatment_taxonomy.yaml"):
        assert p.config_sha256[str(path.relative_to(ROOT))] == sha256(path)
    for path in (runner.MOUNT["matrix"], runner.MOUNT["h1"]):
        assert p.corpus_sha256[str(path.relative_to(ROOT))] == sha256(path)


def test_dual_source_case_queries_and_routing(tmp_path):
    cfg = json.loads((CONFIG / "case_retrieval_suite.json").read_bytes())
    ref, keys = k5._load_reference(runner.mounted_database())
    local, path = k5._local(tmp_path.resolve(), cfg, ref, keys)
    for q in cfg["queries"]:
        row = k5._probe(q, local, ref, keys, path)
        assert not row["violations"] and row["gold"]
    routing = cfg["probes"]
    assert len(routing) == 52
    for q in routing:
        row = k5._probe(q, local, ref, keys, path)
        assert not row["violations"] and row["actual_source"] == row["expected_source"]


@pytest.mark.parametrize("kind", ["h1_reference", "h1_paired_pci", "h1_parent_corridor"])
def test_h1_trip_with_injected_response(tmp_path, monkeypatch, kind):
    # Inject a prohibited row at the API boundary and require immediate termination.
    cfg = json.loads((CONFIG / "case_retrieval_suite.json").read_bytes())
    control = next(q["control_id"] for q in cfg["probes"] if q["kind"] == kind)
    r = k5._reference()[control]
    metrics = {"case_source": k5.REFERENCE, "cohort_total": 1, "is_causal_effect_claimed": False}
    for name in k5.QUANTILES:
        metrics[name + "_quantiles"] = dict.fromkeys(("p25", "p50", "p75"))

    def inject(**kwargs):
        return SimpleNamespace(
            rows=[dict(r, source_case_id=control, case_quality_grade="B")], metrics=metrics
        )

    monkeypatch.setattr(k5, "search_historical_cases", inject)
    summary = runner.run("k5", mode="fast-no-mps", output_dir=tmp_path)
    assert summary["status"] == "FAIL" and summary["kpis"]["k5"]["queries"] == 1
    failed = next(g for g in summary["hard_gates"] if not g["passed"])
    assert failed["name"] == "h1_exclusion"
    assert failed["detail"]["h1_leaks"][0]["case_id"] == control


def test_integrated_evidence_and_continuity(tmp_path):
    summary = runner.run("all", mode="fast-no-mps", output_dir=tmp_path)
    assert S_IMODE((tmp_path / "summary.json").stat().st_mode) == 0o600
    assert S_IMODE((tmp_path / "dashboard_payload.json").stat().st_mode) == 0o600
    payload = json.loads((tmp_path / "dashboard_payload.json").read_bytes())
    assert "mapping.json" not in json.dumps(payload) and "PAIR-" not in json.dumps(payload)
    assert payload["summary"]["status"] == summary["status"]
    if summary["failed"]:
        failed = [g for g in summary["hard_gates"] if not g["passed"]]
        pytest.fail(
            f"Real hard gate failed: {failed[0]['module']}/{failed[0]['name']} | {tmp_path}/failure_evidence.json"
        )
    assert set(summary["executed"]) == set(runner.MODULES)
    assert (summary["passed"], summary["failed"]) == (63, 0)
    assert not (tmp_path / "failure_evidence.json").exists()
    cases = summary["kpis"]["k5"]
    assert (cases["reference_grade_b"], cases["h1_candidates"], cases["h1_returned"]) == (1694, 36, 0)
    assert cases["probes_run"] == cases["probes_planned"] == 52 and not cases["not_run"]
    assert cases["local_records"] == 144
    assert cases["reference_pre_pci_p50"] == pytest.approx(
        {"all": 95.865, "parent_corridor_case": 96.3975, "unit_subcase": 95.64}
    )
    assert cases["h1_candidates_by_kind"] == {"direct_pqi": 9, "paired_pci": 10, "parent_corridor": 17}
    assert cases["h1_returned_by_kind"] == dict.fromkeys(cases["h1_candidates_by_kind"], 0)
    assert cases["quantile_mismatches"] == 0
    t = payload["tables"]
    assert len(t["k2"]["retrieval"]) == 680 and len(t["k2"]["packing"]) == 300
    assert len(t["k2"]["boundaries"]) == 96 and len(t["k2"]["contrasts"]) >= 75
    assert len(summary["kpis"]["k2"]["multihop_packing"]) == 6
    for metric in ("node_complete_rate", "edge_chain_hit_rate"):
        assert all(metric in r for r in summary["kpis"]["k2"]["multihop_packing"])
        assert metric in (tmp_path / "knowledge_eval_report.md").read_text()
        for name in ("packing", "packing_summary"):
            assert all(metric in r for r in t["k2"][name])
            assert metric in (tmp_path / "k2" / f"{name}.csv").read_text().splitlines()[0].split(",")
    assert summary["kpis"]["k3"]["h1_overlap"] == 0
    assert len(t["k3"]["alignment"]) >= 36 and len(t["k3"]["conflicts"]) == 6
    assert len(t["k4"]["retrieval"]) >= 120 and all(r["passed"] for r in t["k4"]["security"])
    assert t["k6"]["frontier"]
