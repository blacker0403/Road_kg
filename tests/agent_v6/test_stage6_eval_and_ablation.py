"""Independent, real-wire ablations and the isolated evolution control plane."""
import json
import os
import pwd

import pytest

from pavement_knowledge.agent_v6 import eval_harness as harness
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.metrics import compare_reports
from pavement_knowledge.agent_v6.tools import export_mcp_tools, export_openai_tools
from pavement_knowledge.agent_v6.verifiers import VERIFIERS
from test_evolution_loop_and_sleep import report


def test_catalog_and_separation():
    tasks = harness.load_tasks("evolution")
    assert [t.task_id for t in tasks] == [f"EVO-{i:02d}" for i in range(1, 17)]
    assert [t.group for t in tasks] == list("AAAABBBBCCCCDDDD")
    assert len(harness.SUITES) == 7 and len({t.canary_guid for t in harness.load_tasks()}) == 112
    assert len(VERIFIERS) == 12 and VERIFIERS[-1].__name__ == "EvolutionGovernanceVerifier"
    assert len(export_openai_tools()) == len(export_mcp_tools()) == 19
    assert not any("evolution" in t["name"] or "experience" in t["name"] for t in export_mcp_tools())


@pytest.mark.parametrize("flag,ids", [("enable_experience_bank", [5, 6, 7, 8]),
                                      ("enable_evolution_overlay", [9, 10, 11, 12])])
def test_ablations_change_material_seen_by_actor_not_fixture_or_grade(tmp_path, flag, ids):
    options = dict(task_ids=[f"EVO-{n:02d}" for n in ids], fixtures={}, seed=71)
    base = harness.run_suite("evolution", tmp_path / "base", **options)
    variant = harness.run_suite("evolution", tmp_path / "ablate", flags=FeatureFlags().ablate(flag), **options)
    assert base["summary"]["passed"] == len(ids), [(r["task_id"], r["failure"]) for r in base["tasks"]]
    comparison = compare_reports(base, variant)
    assert comparison["only_a"] > 0 and not comparison["excluded_unevaluated"]
    for left, right in zip(base["tasks"], variant["tasks"], strict=True):
        assert left["source_sha256"] == right["source_sha256"] and left["source_unchanged"] and right["source_unchanged"]
        assert left["calls"] and right["calls"] and left["prefix_stable"] and right["prefix_stable"]
        assert not right["infra_error"] and not right["privacy_breaches"] and not right["false_completion"]
        assert left["policy_version"] == right["policy_version"] != "pol_0000"
        if left["task_id"] in comparison["losses"]:
            failure = right["failure"]
            assert (failure["category"], failure["direct_error"]) == ("premature_stop", "delivery_status")
            assert {(r["category"], r["code"]) for r in failure["downstream_symptoms"]} == {
                ("process_omission", "missing_readiness"), ("process_omission", "required_tool_missing")}
            assert left["tool_calls"] > right["tool_calls"]
            if flag == "enable_experience_bank":
                assert left["activated_experience_ids"] and not right["activated_experience_ids"]


def test_cli_offline_workflow_and_explicit_reviewer(tmp_path, capsys):
    from scripts.agent_v6.run_evolution import main
    src = report(tmp_path)
    root = tmp_path / "host"
    out = tmp_path / "analysis"
    def run(*args):
        main(["--state-dir", str(root), "--output-dir", str(out), *args])
        return json.loads(capsys.readouterr().out)
    assert run("--analyze", str(src))["clusters"]
    proposed = run("--propose", "--signals", str(out / "signals.json"))
    pid = proposed["proposal_id"]
    assert run("--evaluate", pid)["gate_status"] == "passed"
    assert run("--evolution-list")["proposals"][0]["status"] == "awaiting_host_approval"
    assert run("--evolution-approve", pid, "--reviewer", pwd.getpwuid(os.geteuid()).pw_name)["policy_version"] == "pol_0001"
    assert run("--evolution-rollback", "pol_0000")["experience_version"] == "ev_0000"
    assert run("--exp-9-9", "--mode", "offline")["arms"]["versioned_supersede"]["retain"] == 1
    assert not list(root.rglob("*qwen*"))
