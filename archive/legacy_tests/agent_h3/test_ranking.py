"""Appendix D including precision, missing factors, ties and group invalidation."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from pavement_knowledge.agent.economics import number
from pavement_knowledge.agent.h3_examples import controls
from pavement_knowledge.agent.ranking import appendix_d, rank_groups
from pavement_knowledge.agent.tools import Rejected

GROUP = (2026, "pool")
POLICY = dict(evidence="control-only", factors={"pqi": {"weight": 0.75, "direction": "lower"},
                                                "traffic": {"weight": 0.25, "direction": "higher"}})


def project(pid, pqi, traffic, priority="normal", year=2026):
    return dict(project_id=pid, pool="pool", year=year, priority=priority, factors=dict(pqi=pqi, traffic=traffic))


def test_appendix_d_original_table_and_rounding():
    config = Path(__file__).resolve().parents[2] / "configs/agent/h3_reference.yaml"
    rows = appendix_d(yaml.safe_load(config.read_text())["example_d4"])["results"]
    assert [r["id"] for r in rows] == [10, 4, 6, 1, 9, 7, 2, 3, 8, 5]
    assert [float(r["from_displayed_parts"]) for r in rows] == [91.3, 81, 72.2, 60.8, 59.7, 42.4, 39.3, 34.3, 26.2, 17.3]
    assert [r["id"] for r in rows if r["rounded_once"] != r["from_displayed_parts"]] == [2]
    assert rows[6]["rounded_once"] == "39.4"
    assert rows[6]["parts"] == dict(pqi="44.4", aadt="13.1", grade="75.0", age_ratio="57.1")


def test_direction_raw_contribution_ties_precedence():
    rows = [project("a", 80, 200), project("b", 90, 300), project("c", 80, 200)]
    result = rank_groups(rows, {GROUP: POLICY})[GROUP]["projects"]
    assert number(result["a"]["mri"]) == 75 and number(result["b"]["mri"]) == 25
    assert [result[k]["rank"] for k in "abc"] == [1, 3, 1]
    assert result["a"]["tied"] and result["c"]["tied"]
    p = result["b"]["parts"]["traffic"]
    assert p["raw"] == 300 and p["direction"] == "higher" and number(p["contribution"]) == 25
    rows[1]["priority"] = "priority"
    assert rank_groups(rows, {GROUP: POLICY})[GROUP]["projects"]["b"]["rank"] == 1


@pytest.mark.parametrize(("projects", "code"), [
    ([project("a", 90, 1)], "single_candidate"),
    ([project("a", 90, 1), project("b", 90, 2)], "zero_range:pqi"),
    ([project("a", 90, None), project("b", 80, 2)], "missing:traffic"),
    ([project("a", 90, 1, None), project("b", 80, 2)], "priority_review_required"),
])
def test_no_silent_reweighting(projects, code):
    result = rank_groups(projects, {GROUP: POLICY})[GROUP]
    assert code in result["gaps"]
    assert all(r["mri"] is None and r["rank"] is None for r in result["projects"].values())
    assert rank_groups(projects, {})[GROUP]["gaps"] == ["approved_ranking_basis_required"]


def test_constant_policy_and_invalid_weights():
    rows = [project("a", 90, 1), project("b", 90, 2)]
    rule = deepcopy(POLICY)
    rule["factors"]["pqi"]["constant_score"] = 50
    assert number(rank_groups(rows, {GROUP: rule})[GROUP]["projects"]["a"]["mri"]) == number("37.5")
    for weight in (-0.25, 0.23):
        rule["factors"]["traffic"]["weight"] = weight
        with pytest.raises(Rejected):
            rank_groups(rows, {GROUP: rule})
    with pytest.raises(Rejected, match="duplicate_project"):
        rank_groups(rows*2, {GROUP: POLICY})


def test_reprice_and_regroup_changes_every_affected_denominator_only():
    trial = controls()["repricing"]
    assert trial["full_matches"] and trial["separate_pool_reused"]
    before, after = trial["before"][0], trial["after"][0]
    assert before["projects"]["a"]["rank"] == 1 and after["projects"]["a"]["rank"] == 3
    assert before["projects"]["b"]["mri"] != after["projects"]["b"]["mri"]
    rows = [project("a", 70, 2), project("b", 90, 4), project("c", 95, 3, year=2027)]
    policies = {GROUP: POLICY, (2027, "pool"): POLICY}
    old = rank_groups(rows, policies)
    rows.append(project("d", 65, 10))
    new = rank_groups(list(reversed(rows)), policies, old)
    assert new[2027, "pool"] is old[2027, "pool"]
    assert new[GROUP]["group_hash"] != old[GROUP]["group_hash"]
    assert new == rank_groups(rows, policies)
