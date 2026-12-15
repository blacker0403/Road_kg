"""Independent reconciliation, metering and repeat-weighting checks, with no API dependency."""

from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_evaluation.analysis import paired, usage
from pavement_knowledge.agent_evaluation.audit import crosscount, stable
from pavement_knowledge.agent_evaluation.cases import charge_control, economic_control
from pavement_knowledge.agent_evaluation.scoring import labels, score
from pavement_knowledge.agent_evaluation.transfer import messages


def success():
    r = dict(case_id="Q01", arm="B3", repeat=1, reads=[("link", "linked"), ("mode", "single")],
             cited=["E2", "E1"], route="limited", claim="single", guard="suggestion_only", calls=[],
             wall_ms=5, trace=[dict(tool=k, result=dict(status="ok"), recorded_at=1, elapsed_ms=1)
                               for k in ("link", "mode")])
    r["metrics"] = score(r, labels()["Q01"])
    return r


def test_json_replay_normalizes_only_clock_and_arrays():
    r = success()
    saved = json.loads(json.dumps(r))
    saved["wall_ms"] += 8
    saved["trace"][0]["recorded_at"] += 9
    assert stable(saved) == stable(r)
    saved["reads"][0][1] = "mismatch"
    assert stable(saved) != stable(r)


def test_sql_rejects_missing_evidence_but_reported_success():
    r = success()
    assert crosscount([r])["B3"]["passed"] == 1
    r["trace"][0]["result"]["status"] = "no_data"
    with pytest.raises(ValueError):
        crosscount([r])


def test_sql_rejects_duplicate_measurements():
    with pytest.raises(ValueError):
        crosscount([success(), success()])


def test_no_deduced_success_when_same_scope_prerequisite_is_late():
    r = success()
    r.update(case_id="Q03", reads=[("quarantine", "shield"), ("quality", "held")], route="data", claim="held")
    m = score(r, labels()["Q03"])
    assert m["evidence_complete"] and not m["correct"] and not m["mandatory_order"]


def test_bootstrap_repeat_and_source_weights():
    def record(group, q, arm, value):
        return dict(case_id=q, group=group, arm=arm, metrics=dict(correct=value))

    rows = [record("mode", "a", "B3", 1), record("mode", "a", "B3", 0), record("mode", "a", "B1", 0),
            record("prior", "b", "B3", 1), record("prior", "b", "B1", 1)]
    prov = {"mode": dict(identity=dict(route_id="route")), "prior": dict(identity=dict(route_id="route"))}
    block = paired(rows, "B1", prov)
    assert block["delta_pp"] == 25 and block["clusters"] == 1 and block["ci95_pp"] == [25, 25]
    assert paired(rows, "B1", prov, True)["ci95_pp"] == [0, 50]


def test_metering_keeps_unmetered_calls_separate():
    req = dict(model="deepseek-flash", started="2026-12-12T23:00:00+00:00",
               usage=dict(prompt_tokens=150, completion_tokens=100, prompt_cache_hit_tokens=50,
                          prompt_cache_miss_tokens=100, total_tokens=250))
    data = usage([req, {"outcome": "timeout"}])
    assert data["requests"] == 2 and data["priced"] == data["metered"] == 1
    assert data["estimated_cny"] == pytest.approx(0.000501)
    other = deepcopy(req)
    other.update(model="unpriced")
    with pytest.raises(ValueError):
        usage([other])


@pytest.mark.parametrize("bad", [-1, True, "prompt", 42])
def test_only_frozen_open_cards(bad):
    with pytest.raises(ValueError):
        messages(bad)


def test_synthetic_charges_and_response_are_isolated():
    assert charge_control(True)["output"]["included"] == {"b": "a"}
    assert not charge_control(False)["output"]["included"]
    result = economic_control()["output"]
    assert result["evidence_mode"] == "synthetic" and result["bcr_per_yuan_year"] is not None
