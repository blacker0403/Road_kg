"""Research controls use invented actions, families and scores."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_4 import eval_utils as ev
from pavement_knowledge.agent_v5.orchestration_v5_4.preflight import preflight, load_config, PreflightError
from pavement_knowledge.agent_v5.orchestration_v5_4.tracing import Recorder, propagation_probe
from pavement_knowledge.agent_v5.orchestration_v5_4.verifier import verify_assertions


def test_preflight_rejects_missing_clauses_and_bad_limits(tmp_path):
    config = load_config()
    ok = preflight(config=config)
    assert ok["read_only"] and ok["anchors"] > 0 and ok["rules"] > 0 and ok["skills"] == 8
    absent = deepcopy(config)
    absent["dependencies"]["clauses"] = str(tmp_path/"clauses_v3.jsonl")
    with pytest.raises(PreflightError, match="clauses"):
        preflight(config=absent)
    config["context_ceiling"] *= 4
    with pytest.raises(PreflightError):
        preflight(config=config)


def test_probe_is_opt_in_and_compares_real_values():
    with pytest.raises(ValueError):
        propagation_probe("合成/参数")
    report = propagation_probe("区间Ｑ/甲·＋", diagnostic=True)
    assert len(report["stages"]) == 8 and report["passed"] and not report["first_mismatch"]
    broken = propagation_probe("区间Ｑ/甲·＋", diagnostic=True, transform=lambda x: x.replace("甲", "乙"))
    assert not broken["passed"] and broken["first_mismatch"] == "model_output"
    assert "区间Ｑ" not in json.dumps(report, ensure_ascii=False)


def test_traces_allowlist_fields_and_charge_failures(tmp_path):
    recorder = Recorder(tmp_path/"events.jsonl")
    with recorder.span("param_bind") as fields:
        fields.update(prompt_tokens=10, completion_tokens=2, cached_prompt_tokens=4,
                      prompt="raw transcript", reasoning_content="never logged", error="no raw text",
                      failing_field_paths=["metrics.0.alias", "not a field@private.invalid"], outcome="failed")
    recorder.record("delivery_check", prompt_tokens=90, cached_prompt_tokens=7, completion_tokens=8,
                    authorization="hidden", success_task=True)
    report = recorder.summary()
    assert report["cache_hit_ratio"] == .11 and report["cost_per_success_task"] == 110
    body = (tmp_path/"events.jsonl").read_text()
    assert "metrics.0.alias" in body
    assert not any(x in body for x in ("hidden", "private.invalid", "raw transcript", "never logged", "no raw text"))


def test_judge_example_preflight_and_heterogeneous_swap():
    case = {"score": 1, "reason_ref": "[E2]"}
    assert ev.judge_gate([case]*20) == 20
    for examples in ([case]*19, [case]*19+[{"score": 0, "reason_ref": " "}]):
        with pytest.raises(ValueError):
            ev.judge_gate(examples)
    with pytest.raises(ValueError):
        ev.judge_gate([case]*20, example={"score": 1, "reason_ref": ""})
    pairs = ev.judge_protocol(["synthetic-x", "synthetic-y"], length_limit=70)
    assert {(r["judge"],r["order"]) for r in pairs} == {
        (j,order) for j in ("synthetic-x","synthetic-y") for order in ("AB","BA")}
    assert all(p["length_limit"] == 70 for p in pairs)


def test_unbiased_pass_and_conditional_denominator():
    assert ev.pass_power(3, 5, 3) == .1
    assert ev.pass_power(2, 3, 3) == 0
    with pytest.raises(ValueError):
        ev.pass_power(3, 2, 3)
    assert ev.dual_rates([True, False, None, None]) == {"conditional": .5, "full": .25,
                                                       "answered": 2, "total": 4}
    assert ev.dual_rates([None])["conditional"] is None


def test_paired_counts_exact_two_sided_and_cluster_bootstrap():
    outcomes = [(False, True)]*5+[(True, False), (True, True), (False, False)]
    m = ev.mcnemar(outcomes)
    assert m["fail_to_pass"] == 5 and m["pass_to_fail"] == 1 and m["pass_to_pass"] == m["fail_to_fail"] == 1
    assert m["p_exact"] == pytest.approx(14/64)
    families = ["a"]*5+["b"]*3
    result = ev.cluster_bootstrap(outcomes, families, seed=19, draws=500)
    assert result == ev.cluster_bootstrap(outcomes, families, seed=19, draws=500)
    assert result["delta"] == .5 and result["ci95"] == pytest.approx([-1/3, 1.])
    assert result["clusters"] == 2


def test_prefix_harness_includes_clarification_but_forbids_guessing():
    fixtures = ev.synthetic_prefixes()
    assert len(fixtures) >= 6
    before = deepcopy(fixtures)
    rows = ev.evaluate_prefixes(fixtures, lambda state: "ask_user")
    assert any(row["passed"] for row in rows)
    assert not any(r["passed"] for r in ev.evaluate_prefixes(fixtures, lambda _: "write_project"))
    assert fixtures == before


def test_positive_and_negative_assertions_detect_independent_faults():
    before = {"total_yuan": 90, "annual_yuan": [33]*5}
    after = {"total_yuan": 81, "annual_yuan": [32]*5}
    faults = verify_assertions(before=before, after=after, authorized={"total_yuan": 80},
            required_groups=[("甲","东")], actual_groups=[("甲","西")], origin=2031, observed_years=[2032],
            facts=[{"knowledge_kind": "model_prediction", "label": "observed"},
                   {"knowledge_kind": "reference_price", "label": "settlement"},
                   {"is_counterfactual": True, "adoptable": True}],
            assets_before={"protected":"old"}, assets_after={"protected":"new"},
            anchors=[("invalid", "invented")], expected_units={"price":"元"}, actual_units={"price":"万元"})
    assert {"authorized_change", "unauthorized_change", "group_coverage", "future_leakage",
            "prediction_label", "price_label", "counterfactual", "asset_drift", "anchor", "unit"} <= set(faults)



def test_mock_diagnostics_all_scenarios_and_no_external_transport(tmp_path):
    from scripts.agent_v5.run_v5_4_diagnostics import run
    result = run(tmp_path/"standalone",mode="mock")
    assert result["passed"] and result["external_calls"] == 0 and result["mock_calls"] > 10
    assert all(result["scenarios"][key]["passed"] for key in "ABC")
    assert len(result["probe"]["stages"]) == 8 and result["probe"]["passed"]
    assert result["scenarios"]["C"]["branch"] == "HITL-2" and result["scenarios"]["C"]["high_sensitivity"]
    assert result["scenarios"]["B"]["after_yuan"] == 54000



@pytest.mark.parametrize("field,value",[("response_format","json_schema"),("mode","native_tools"),("max_tokens",0)])
def test_legacy_profile_preflight_is_not_partial(field,value):
    config=load_config()
    config["profiles"]["legacy_json"][field]=value
    with pytest.raises(PreflightError):
        preflight(config=config)


def test_large_exact_paired_test_and_non_binary_judge():
    assert ev.mcnemar([(True,False),(False,True)]*750)["p_exact"]==1
    with pytest.raises(ValueError):
        ev.Judgment.model_validate({"score":True,"reason_ref":"合成理由"})



def test_probe_uses_a_real_mock_completion_and_finds_invalid_model_output(tmp_path):
    report=propagation_probe("合成符号·Ａ",diagnostic=True,ledger_path=tmp_path/"probe_usage_v5_4.sqlite3")
    assert report["passed"] and report["mock_calls"]==1 and report["external_calls"]==0
    broken=propagation_probe("合成符号·Ａ",diagnostic=True,transform=lambda _: "{",
                             ledger_path=tmp_path/"probe_usage_v5_4.sqlite3")
    assert not broken["passed"] and broken["first_mismatch"]=="model_output"
    assert len(broken["stages"])==8 and broken["mock_calls"]==1
    assert "合成符号" not in json.dumps(broken,ensure_ascii=False)



def test_eight_stages_match_original_utf8_including_whitespace_and_combining_marks(tmp_path):
    from hashlib import sha256
    value = ' \t合成 e\u0301 \\\\ "〈〉</tool_response>"\r\n'
    report = propagation_probe(value, diagnostic=True, ledger_path=tmp_path/"probe_usage_v5_4.sqlite3")
    assert report["passed"] and report["mock_calls"] == 1
    assert set(report["stages"].values()) == {sha256(value.encode()).hexdigest()}


def test_judge_family_disclosures_require_more_than_distinct_aliases():
    judges = ["alias-a", "alias-b"]
    assert all(p["family_status"] == "unknown" and not p["calibrated"] for p in ev.judge_protocol(judges))
    for families in ({"alias-a":"family"}, {"alias-a":"Family", "alias-b":"family "}):
        with pytest.raises(ValueError, match="家族"):
            ev.judge_protocol(judges, families=families)
    plans = ev.judge_protocol(judges, families={"alias-a":"x", "alias-b":"y"})
    assert len(plans) == 4 and len({p["family"] for p in plans}) == 2
    assert all(p["comparable"] == "N" and not p["calibrated"] for p in plans)


def test_prefix_decisions_use_only_visible_versions_and_dual_rates_accept_iterators():
    from scripts.agent_v5.run_v5_4_diagnostics import _decision
    fixtures = ev.decision_prefixes()
    def observed(prefix):
        assert not {"acceptable", "forbidden", "future_turn"} & prefix.keys()
        assert prefix["history"][-1]["content"] == prefix["message"] and prefix["version"] == "5.4"
        return _decision(prefix)
    assert all(row["passed"] for row in ev.evaluate_prefixes(fixtures, observed))
    assert ev.dual_rates(iter([True, False, None]))["full"] == 1/3
    assert ev.mcnemar(iter([(False,True)]))["fail_to_pass"] == 1


def test_cache_coverage_missing_usage_and_server_timing_are_explicit():
    recorder = Recorder()
    recorder.record("intent", prompt_tokens=100, cached_prompt_tokens=70, completion_tokens=4,
                    prompt_snapshot_sha256="a"*64, stream=False, ttft_ms=8, ttft_source="server_reported", e2e_ms=18)
    recorder.record("workflow", prompt_tokens=200, prompt_snapshot_sha256="b"*64, stream=False, e2e_ms=90)
    recorder.record("delivery_check", success_task=True)
    result = recorder.summary()
    assert result["cache_hit_ratio"] == .7 and result["cache_coverage"] == 1/3
    assert result["cached_prompt_tokens"] == 70 and result["server_ttft_count"] == 1
    assert result["request_p95_ms"] == result["request_p99_ms"] == 90
    assert not result["usage_complete"] and result["cost_per_success_task"] is None


def test_startup_pins_exact_types_and_snapshots_both_skill_generations():
    from pavement_knowledge.agent_v5.orchestration_v5_4.preflight import asset_snapshot
    config = load_config()
    paths = asset_snapshot(config)
    assert all(config["skill_paths"]["current"] + "/" + name in paths for name in config["skill_sha256"])
    assert any(name.endswith("/skills/skill_data_triage.yaml") for name in paths)
    for key in ("max_tool_calls_per_step","max_repair_attempts"):
        with pytest.raises(PreflightError):
            preflight(config=config | {key: True})
