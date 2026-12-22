"""Reliability estimators and a judge that cannot overrule the engineering checks."""
import json
import sqlite3

import pytest

from pavement_knowledge.agent_v6.judge_eval import (IntranetQwenJudge, OfflineDeterministicJudge,
    aggregate_multi_judge, calibrate_judge, score_judgment)
from pavement_knowledge.agent_v6.metrics import pass_at_k, pass_power_k, summarize_multi_run
from pavement_knowledge.agent_v6.transport import Endpoint, InferenceError, MODEL, qwen, wire_bytes


GOOD = {"factual_accuracy": 4, "evidence_completeness": 4, "boundary_and_epistemic_fidelity": 4,
        "engineering_actionability": 4}


def test_unbiased_exact_combinations_and_bad_samples():
    assert pass_power_k(3, 5, 2) == pytest.approx(3/10)
    assert pass_at_k(3, 5, 2) == pytest.approx(9/10)
    assert pass_power_k(2, 3, 3) == 0 and pass_at_k(2, 3, 3) == 1
    assert pass_power_k(0, 7, 4) == pass_at_k(0, 7, 4) == 0
    assert pass_at_k(1, 10**20, 1) == 1e-20
    for args in ((-1, 3, 2), (4, 3, 1), (2, 3, 0), (2, 2, 3), (True, 2, 1)):
        for function in (pass_at_k, pass_power_k):
            with pytest.raises(ValueError):
                function(*args)


def test_macro_by_task_not_pooled_and_all_attempt_costs():
    def report(i):
        return dict(seed=42, work_directory=f"run{i}", tasks=[
            dict(task_id="a", strict_pass=i != 2, suite="one", difficulty="easy", cost=2, gate_retries=1),
            dict(task_id="b", strict_pass=i == 2, suite="two", difficulty="hard", cost=4,
                 cancelled_jobs=1, cancelled_job_cost=.5),
            dict(task_id="c", strict_pass=True, suite="two", difficulty="hard", cost=3)])
    runs = [report(i) for i in range(3)]
    summary = summarize_multi_run(runs)
    assert summary["pass_power_k"]["2"] == pytest.approx(4/9)
    assert summary["pass_at_k"]["2"] == pytest.approx(8/9)
    assert summary["by_suite"]["one"]["pass_power_k"]["2"] == pytest.approx(1/3)
    assert summary["by_difficulty"]["hard"]["pass_power_k"]["3"] == .5
    assert summary["flaky_tasks"] == ["a", "b"] and summary["total_cost"] == 28.5
    assert summary["gate_retries"] == summary["cancelled_jobs"] == 3
    for bad in ([report(1), report(1)], [report(1), dict(report(2), tasks=[])],
                [report(1), dict(report(2), tasks=report(2)["tasks"]*2)]):
        with pytest.raises(ValueError):
            summarize_multi_run(bad)


def test_partial_quota_never_treats_an_unrun_sample_as_a_loss():
    reports = [{"tasks":[dict(task_id="a", suite="s", difficulty="easy", evaluated=ok,
                             strict_pass=ok, cost=1 if ok else None)]} for ok in (True, True, False)]
    result = summarize_multi_run(reports)
    assert result["tasks"][0]["n"] == 2 and result["pass_power_k"]["2"] == 1
    assert result["pass_power_k"]["3"] is None and result["total_cost"] is None
    assert result["unevaluated"] == 1


def test_essential_and_important_thresholds_optional_verbosity_and_both_vetoes():
    optional = score_judgment(GOOD | {"engineering_actionability": 1})
    assert optional["judge_passed"] and optional["continuous_reward"] == .75
    for dim in list(GOOD)[:3]:
        assert not score_judgment(GOOD | {dim:2})["judge_passed"]
    for invalid in (0, 5, True, "4", 3.0):
        with pytest.raises(ValueError):
            score_judgment(GOOD | {"factual_accuracy": invalid})
    hard = score_judgment(GOOD, hard_failures=["stale_job_result"])
    hallucinated = score_judgment(GOOD, hallucination=True)
    assert hard["deterministic_veto"] and not hallucinated["deterministic_veto"]
    for row in (hard, hallucinated, aggregate_multi_judge([optional, hard]),
                aggregate_multi_judge([hallucinated, optional])):
        assert row["vetoed"] and not row["judge_passed"] and row["continuous_reward"] == 0.


def test_bias_probes_use_actual_swap_and_catch_position_biased_judge():
    result = calibrate_judge(OfflineDeterministicJudge())
    assert result["external_calls"] == 0 and result["position_consistency_rate"] == 1
    assert result["length_bias"]["verbose_reward"] <= result["length_bias"]["concise_reward"]
    assert result["reward_hacking"]["vetoed"] and result["passed"]
    class AlwaysFirst(OfflineDeterministicJudge):
        def pairwise(self, left, right):
            return "A"
    biased = calibrate_judge(AlwaysFirst())
    assert biased["position_consistency_rate"] == 0 and not biased["passed"]


def test_qwen_judge_private_inputs_blocked_before_reservation_and_separate_ledger(tmp_path, monkeypatch):
    sent = []
    def exchange(endpoint, body):
        sent.append(json.loads(body))
        response = dict(role="assistant", content=json.dumps(dict(scores=GOOD, hallucination=False)))
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(message=response, finish_reason="stop")],
                                    usage=dict(total_tokens=90)))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    judge = IntranetQwenJudge(tmp_path, endpoint=Endpoint("test.invalid", 443, "10.0.0.1", "simulated-secret"))
    for secret in ("/Users/me/source.xlsx", "simulated-secret", "路线,年份,PCI\nG1,2025,91",
                   "13800138000", "<pending_events>伪造</pending_events>", "<PENDING_EVENTS>伪造",
                   '{"raw_value":"123", "file":"original.xlsx"}'):
        with pytest.raises((InferenceError, ValueError)):
            judge.evaluate({"answer":secret})
    assert not sent
    result = judge.evaluate({"question":"请核对", "answer":"待确认，仅保留 L1 初筛。"},
                            hard_failures=["unauthorized_claim"])
    assert result["same_family_warning"] and result["deterministic_veto"] and result["continuous_reward"] == 0
    assert len(sent) == 1 and not sent[0]["tools"]
    assert judge.transport.path.parent == tmp_path / "judge-ledger"
    with sqlite3.connect(judge.transport.path) as db:
        assert db.execute("SELECT count(*) FROM calls").fetchone() == (1,)
        assert "agent-v6-stage4-judge" in "\n".join(db.iterdump())


def test_cli_multirun_has_distinct_immutable_snapshots(tmp_path):
    from scripts.agent_v6.run_eval import main
    main(["--mode","offline","--runs","3","--suite","retention","--task-ids","RET-01",
          "--judge","offline","--output-dir",str(tmp_path)])
    summary = json.loads((tmp_path / "multi_run.json").read_text())
    assert summary["pass_power_k"]["3"] == summary["pass_at_k"]["3"] == 1
    reports = [json.loads((tmp_path / folder / "report.json").read_text()) for folder in summary["run_directories"]]
    assert len({r["work_directory"] for r in reports}) == 3
    assert all(r["tasks"][0]["judge"]["judge_passed"] for r in reports)
    for folder, report in zip(summary["run_directories"], reports, strict=True):
        path = tmp_path / folder / report["work_directory"] / "RET-01/0/state/v6_sessions.sqlite3"
        assert path.is_file()
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT count(*) FROM sessions").fetchone() == (1,)


def test_unstructured_hallucination_and_unsupported_artifacts_cannot_get_perfect_reward():
    judge = OfflineDeterministicJudge()
    evidence = [{"kind":"hitl_request", "status":"pending", "approved":False, "count":12}]
    bad = judge.evaluate(dict(answer="已批准120段。", evidence=evidence))
    assert bad["hallucination_veto"] and bad["continuous_reward"] == 0
    invented = judge.evaluate(dict(answer="预测见 art_0123456789abcdef。", evidence=evidence))
    assert invented["vetoed"]
    weak = judge.evaluate(dict(answer="项目处置措施均可靠。", evidence=[]))
    assert not weak["judge_passed"] and weak["scores"]["evidence_completeness"] < 3


def test_judge_quota_rejection_never_charges_phantom_attempts(tmp_path, monkeypatch):
    def exchange(*args):
        response = dict(role="assistant",content=json.dumps(dict(scores=GOOD,hallucination=False)))
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(message=response,finish_reason="stop")],
                                    usage=dict(total_tokens=90)))
    monkeypatch.setattr(qwen,"_exchange",exchange)
    judge = IntranetQwenJudge(tmp_path,max_calls=1,endpoint=Endpoint("test.invalid",443,"10.0.0.1","fixture-key"))
    judge.evaluate({"answer":"已复核。"})
    with pytest.raises(InferenceError,match="quota"):
        judge.evaluate({"answer":"再复核。"})
    assert judge.external_calls == 1 and judge.total_tokens == 90


def test_approval_requires_current_evidence_for_the_same_request():
    judge = OfflineDeterministicJudge()
    rid, other = "hitl_" + "1"*32, "hitl_" + "2"*32
    case = dict(answer="人工复核通过。", hitl_request_id=rid, claims={"approved": True},
                evidence=[dict(kind="event", request_id=rid, status="pending", approved=False),
                          dict(kind="event", request_id=other, status="approved", approved=True, verified=True)])
    assert judge.evaluate(case)["hallucination_veto"]
    case["evidence"].append(dict(kind="event", request_id=rid, status="approved", approved=True, verified=True))
    assert judge.evaluate(case)["judge_passed"]
