"""Research scenario API. No review, model or project-library authority in user inputs."""

from copy import deepcopy
from datetime import date
import json

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent.scenario import Scenario, simulate
from pavement_knowledge.agent.tools import Rejected


def project(i, owner="u"):
    return dict(project_id=f"p{i}", need_id=f"n{i}", lane_m=100, owner=owner, h2_tasks=[f"T{i}"],
                options=[{"option_id": f"a{i}"}, {"option_id": f"b{i}"}],
                condition=dict(pqi=92-i, pci_standard=85+i), released=False)


PROJECTS = [project(1), project(2), project(3, "v")]
DATA = dict(run_id="v1", year=2026, pool="pool", basis="test", assumption_source="synthetic", budget_kind="total",
            budget_yuan=1200000, inspection_yuan=50000, routine_yuan=100000, reserved_yuan=30000, committed_net_yuan=20000,
            factors=dict(cost_yuan={"weight": 0.7, "direction": "lower"}, pqi={"weight": 0.3, "direction": "lower"}),
            items=[dict(option_id="a1", selected=True, main_yuan=600000, prerequisite="extra", extra_yuan=50000,
                        deferred_routine_yuan=None, priority="normal",
                        window=dict(start="2026-07-02", end="2026-07-10", crew="a", diversion="D", permits_verified=True)),
                   dict(option_id="a2", selected=True, main_yuan=350000, prerequisite="included", extra_yuan=None,
                        deferred_routine_yuan=None, priority="normal",
                        window=dict(start="2026-07-04", end="2026-07-12", crew="b", diversion="D", permits_verified=True))])


def run(data):
    return simulate(Scenario.model_validate_json(json.dumps(data)), "v1", PROJECTS, decision_date=date(2026, 1, 1))


def test_hypothesis_has_no_release_path_or_scope_expansion():
    local = deepcopy(PROJECTS)
    r = run(DATA)
    assert r["kind"] == "user_hypothesis_only" and not r["released"]
    assert r["submitted_needs"] == 2 and r["outside_subset"] == 1
    assert r["conditional_ranking"]["projects"]["p2"]["rank"] == 1
    trial = r["comparison"]
    assert trial["remainder_yuan"] == "0.00" and not trial["over_budget"]
    assert "diversion:a1:a2" in trial["resource_issues"]
    assert "method_unknown:a1" in trial["gaps"] and not trial["feasible"]
    data = deepcopy(DATA)
    data["items"][0]["extra_yuan"] = 50100
    assert run(data)["comparison"]["over_budget"]
    assert local == PROJECTS


def test_missing_approval_inputs_are_visible():
    data = deepcopy(DATA)
    data["reserved_yuan"] = None
    data["items"][0]["priority"] = None
    data["items"][1]["selected"] = False
    result = run(data)
    assert "priority_review_required" in result["conditional_ranking"]["gaps"]
    assert result["balance_yuan"] is None and result["comparison"]["remainder_yuan"] is None
    assert result["comparison"]["deferred"] == ["n2"]
    assert "enhanced_routine:n2" in result["comparison"]["gaps"]


@pytest.mark.parametrize("option", ["b1", "a3", "unknown"])
def test_unknown_cross_owner_and_mutex_options(option):
    data = deepcopy(DATA)
    data["items"][1]["option_id"] = option
    with pytest.raises(Rejected):
        run(data)


@pytest.mark.parametrize("patch", [dict(main_yuan=0.001), dict(main_yuan=-1), dict(main_yuan=True),
                                   dict(main_yuan="100"), dict(extra_yuan=float("inf")),
                                   dict(approved=True), dict(feasible_method=True)])
def test_bypass_and_invalid_money_rejected(patch):
    data = deepcopy(DATA)
    data["items"][0].update(patch)
    with pytest.raises(ValidationError):
        run(data)


def test_wrong_run_and_unapproved_factor():
    with pytest.raises(Rejected, match="wrong_scenario_version"):
        run({**DATA, "run_id": "older"})
    with pytest.raises(ValidationError):
        run({**DATA, "factors": {"pbi_benefit": dict(weight=1, direction="higher")}})


def test_operational_evidence_cannot_be_backdated():
    scenario = Scenario.model_validate_json(json.dumps(DATA))
    for decision_date in (date(2027, 1, 1), date(2026, 7, 3)):
        with pytest.raises(Rejected, match="scenario_before_decision"):
            simulate(scenario, "v1", PROJECTS, decision_date=decision_date)


def test_comparison_tracks_change_and_keeps_original_need():
    from pavement_knowledge.agent.scenario import compare_scenarios
    original = Scenario.model_validate_json(json.dumps(DATA))
    data = deepcopy(DATA)
    data["items"][1].update(selected=False, deferred_routine_yuan=20000)
    new = Scenario.model_validate_json(json.dumps(data))
    options = dict(run_id="v1", projects=PROJECTS, decision_date=date(2026, 1, 1))
    delta = compare_scenarios(original, new, **options)
    assert delta["balance_change_yuan"] == "330000.00"
    assert delta["newly_deferred"] == ["n2"] and not delta["newly_covered"]
    assert not delta["after"]["comparison"]["resource_issues"]
    assert delta["project_changes"]["p2"]["changed_fields"] == ["deferred_routine_yuan", "selected"]
    with pytest.raises(Rejected, match="incomparable_funding_basis"):
        compare_scenarios(original, new.model_copy(update={"pool": "another"}), **options)
    with pytest.raises(Rejected, match="incomparable_demand_sets"):
        compare_scenarios(original, new.model_copy(update={"items": new.items[:1]}), **options)
