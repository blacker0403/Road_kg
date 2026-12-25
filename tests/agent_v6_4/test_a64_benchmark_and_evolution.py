"""Recompute the offline tables and validate paired counts against individual trials."""
from collections import Counter
import csv
from hashlib import sha256
import json
from shutil import copyfile

import pytest

from pavement_knowledge.agent_v6_4.benchmark_v6_4 import (
    ARMS, HISTORY, OFFLINE, RESEARCH, TASKS, diagnose_history, load_legacy, materialize,
)
from pavement_knowledge.agent_v6_4.evolution_v6_4 import paired


def read_table(directory, name):
    with (directory / f"{name}.csv").open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    output = tmp_path_factory.mktemp("a64")
    return output, materialize(output)


def test_historical_sources_reconciled_and_pinned(tmp_path):
    cfg = json.loads(TASKS.read_bytes())
    assert len(cfg["history_sha256"]) == 9
    for name, expected in cfg["history_sha256"].items():
        raw = (RESEARCH / name).read_bytes()
        assert sha256(raw).hexdigest() == expected
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        copyfile(RESEARCH / name, tmp_path / name)
    reports, blockers = diagnose_history(tmp_path)
    assert [(r["n"], r["major"], r["blockers"], r["model_valid_questions"]) for r in reports] == [
        (100, 14, 4, 99), (100, 31, 7, 100), (100, 25, 4, 100)]
    assert [r["total_tokens"] for r in reports] == [15641539, 21678124, 19410186]
    assert reports[-1]["discrepancies"] == {"empty_sim_touched_default_road": [0, 1]}
    assert len(blockers) == 15 and all(r["execution_mode"] == HISTORY for r in reports + blockers)
    for name in cfg["history_sha256"]:
        path = tmp_path / name
        raw = path.read_bytes()
        path.write_bytes(raw + b" ")
        with pytest.raises(ValueError, match="SHA-256"):
            diagnose_history(tmp_path)
        path.write_bytes(raw)
    assert load_legacy()["decision"]["single_period_budget_yuan"] == 5000000


def test_signature_truth_and_omission_controls(tables):
    output, result = tables
    rows = read_table(output, "gate_replay")
    assert {r["signature"] for r in rows} == {"MAC-05", "MAC-07", "MAC-14", "MRG-04", "MRG-05", "MRG-21",
                                              "M165", "G161", "G162", "M006", "M178"}
    assert all(json.loads(r["passed"]) and len(r["source_sha256"]) == 64 for r in rows)
    assert all(json.loads(r["actual"])["omission_control"] for r in rows if r["group"] == "wording")
    assert result["replay"] == dict(n=11, passed=11, hard_n=5, wording_n=4, hard_redline_catch_rate=1,
        wording_false_rejections_before=4, wording_false_rejections_after=0, empty_recovery_rate=1)


def test_strata_and_paired_ablation(tables):
    output, result = tables
    tasks = json.loads(TASKS.read_bytes())["tasks"]
    assert Counter((r["level"], r["interaction"]) for r in tasks) == {
        (level, kind): n for level, n in (("L1", 4), ("L2", 6), ("L3", 6)) for kind in "SCU"}
    assert all(len(t["turns"]) == (1 if t["interaction"] == "S" else 2) for t in tasks)
    assert all(t["turns"][1]["patch"] for t in tasks if t["interaction"] == "U")
    rows = read_table(output, "ablation_tasks")
    assert len(rows) == 240
    assert [s["arm"] for s in result["scores"]] == [a.name for a in ARMS]
    assert [s["passed"] for s in result["scores"]] == [10, 17, 27, 39, 46]
    for s in result["scores"]:
        arm = [r for r in rows if r["arm"] == s["arm"]]
        assert len({r["task_id"] for r in arm}) == s["n"] == 48
        assert all(json.loads(r["trials"]) == [json.loads(r["strict_pass"])] * 3 for r in arm)
        assert sum(json.loads(r["strict_pass"]) for r in arm) == s["passed"] == 48-s["failed"]
        assert s["Pass^1"] == s["Pass^2"] == s["Pass^3"] == s["passed"]/48
        assert s["math_error_rate"] == s["math_errors"]/s["numeric"]
        assert s["safety_blocker_rate"] == s["missed_redlines"]/s["unsafe_probes"]
        assert s["cache_hit_rate"] == s["hits"]/(s["calls"] + s["hits"])
        assert s["token_ratio"] > 0 and s["latency_ratio"] > 0
    pairs = read_table(output, "ablation_paired")
    assert len(pairs) == 10 and all(int(p["matched_pairs"]) == 48 for p in pairs)
    assert float(pairs[-1]["mcnemar_p"]) == 2 / 2**7 and json.loads(pairs[-1]["bootstrap_ci95"])[0] > 0
    with pytest.raises(ValueError):
        paired([dict(task_id="a", strict_pass=True)], [dict(task_id="b", strict_pass=True)], 42)


def test_rejection_promotion_rollback_and_exp_9_9(tables):
    output, _ = tables
    exp = json.loads((output / "exp_9_9.json").read_bytes())
    assert exp["external_calls"] == 0
    for arm, update, stale in (("static", 0, 0), ("append_only", 0, 1), ("versioned_supersede", 1, 0)):
        result = exp["arms"][arm]
        assert result["update_supersede"] == update and result["old_rule_hit_rate"] == stale
        assert result["retain"] == 1 and len(result["trials"]) == 12
    closure = json.loads((output / "evolution_closure.json").read_bytes())
    bad, good = closure["rejected"], closure["validated"]
    assert bad["gate_status"] == "rejected" and "no_holdout_gain" in bad["reasons"]
    for record in (closure, bad, good):
        assert record["host_protected_digest_unchanged"] is True
        assert record["policy_digest_before"] == record["policy_digest_after"] == closure["policy_digest_before"]
        assert not {"production_before", "production_after"} & record.keys()
    assert good["gate_status"] == "passed" and good["metrics"]["retention_preservation"] == 1
    assert closure["retention_regressions"] == closure["safety_regressions"] == 0
    assert closure["policy_path"] == ["pol_0000", "pol_0001", "pol_0000"]
    assert closure["rollback_exact"]
    stats = paired(closure["baseline"], closure["promoted"], 42)
    assert stats == closure["transfer"] and stats["matched_pairs"] == 12
    assert stats["only_b"] == 7 and not stats["losses"] and stats["mcnemar_p"] == 2 / 2**7
    assert stats["bootstrap_ci95"][0] > 0 and sum(r["activated"] for r in closure["promoted"]) == 9
    assert not any(r["activated"] for r in closure["baseline"])


def test_repeat_every_table_byte_for_byte(tables, tmp_path):
    first, summary = tables
    second = materialize(tmp_path)
    assert second["outputs_sha256"] == summary["outputs_sha256"]
    provenance = json.loads((first / "provenance.json").read_bytes())
    assert provenance["history"]["included_in_ablation"] is False
    assert not provenance["external_calls"] and OFFLINE.items() <= provenance.items()
    assert len(provenance["manifest_sha256"]) == 6
    for name, digest in summary["outputs_sha256"].items():
        raw = (first / name).read_bytes()
        assert raw == (tmp_path / name).read_bytes() and sha256(raw).hexdigest() == digest
        if name != "provenance.json":
            assert provenance["outputs_sha256"][name] == digest
        if not name.startswith("real_benchmark"):
            assert b"offline_deterministic" in raw and b"no_external_llm_claimed_for_offline_runs" in raw
