"""Untrusted changes cannot add arbitrary members or promote an H3 hypothesis."""

from copy import deepcopy
from datetime import date
import json

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent.plan_library import Change, check_partition, initial, refresh, revise
from pavement_knowledge.agent.tools import Rejected

YEARS = list(range(2027, 2032))
AS_OF = date(2026, 12, 12)


def atom(i, direction="UP"):
    return dict(project_id=f"P{i}", need_id=f"N{i}", owner="O", route_id="R", direction_code=direction, lane_code="A",
                start_stake_m=i*100, end_stake_m=(i+1)*100, lane_m=100, year=None, pool=None, window=None,
                area_gaps=[], actions=["preventive_review"], options=[dict(treatment_id="M", precondition=None)],
                measurement=dict(section="test", layer="asphalt", area_m2=375, structures=[dict(structure_id="test")]))


ATOMS = {"P0": atom(0), "P1": atom(1), "P2": atom(2, "DOWN")}
DRAFT = initial(ATOMS)


def change(action, projects=("P0",), **fields):
    return Change.model_validate_json(json.dumps(dict(action_id="test", action=action, projects=projects,
                                                      reason="test", evidence=["receipt"], **fields)))


def apply(c, reg=DRAFT, feedback=()):
    return revise(reg, ATOMS, c, YEARS, AS_OF, ["R"], feedback, ["D-future"])


def test_merge_split_and_one_need_once():
    before = deepcopy(DRAFT)
    merged, delta = apply(change("merge", ["P1","P0"]))
    pid, = delta["after"]
    assert sorted(merged) == [pid, "P2"] and merged[pid]["members"] == ["P0", "P1"]
    assert delta["before"] == ["P0","P1"] and DRAFT == before
    split, reverse = apply(change("split", [pid]), merged)
    assert split == before and reverse["after"] == ["P0", "P1"]
    with pytest.raises(Rejected):
        apply(change("merge", ["P0","P2"]))
    with pytest.raises(Rejected):
        apply(change("split"))
    with pytest.raises(Rejected):
        apply(change("withdraw"), merged)


def test_adjust_method_year_and_carry_require_review():
    adjusted, _ = apply(change("method", method="M"))
    moved, delta = apply(change("move", year=2029), adjusted)
    assert delta["next_role"] == "A4" and moved["P0"]["proposed_year"] == 2029
    carried, _ = apply(change("carry", year=2026), moved)
    assert carried["P0"]["proposed_year"] == 2027 and carried["P0"]["carry_from"] == 2026
    assert carried["P0"]["annual"] == "pending" and carried["P0"]["design"] == "unverified"
    assert not carried["P0"]["released"]
    removed, _ = apply(change("withdraw"), carried)
    assert removed["P0"]["status"] == "withdrawn" and removed["P0"]["members"] == ["P0"]
    assert removed["P0"]["proposed_year"] is None and removed["P0"]["proposed_method"] is None
    restored, _ = apply(change("add"), removed)
    assert restored == DRAFT


@pytest.mark.parametrize("action,extra", [("method",dict(method="forged")), ("move",dict(year=2026)),
                                           ("move",dict(year=2032)), ("carry",dict(year=2025)), ("add",{}),
                                           ("withdraw",dict(year=2027)), ("move",{}), ("approve",{}),
                                           ("resurvey",dict(finding="auto_pass")), ("withdraw",dict(released=True))])
def test_invalid_edits(action, extra):
    with pytest.raises((Rejected, ValidationError)):
        apply(change(action, **extra))


@pytest.mark.parametrize("bad", ["missing","double","released","completed","changed_id"])
def test_partition(bad):
    out = deepcopy(DRAFT)
    if bad == "missing":
        del out["P1"]
    elif bad == "double":
        out["P1"]["members"].append("P0")
    elif bad == "released":
        out["P0"]["released"] = True
    elif bad == "completed":
        out["P0"]["implementation"] = "completed"
    else:
        out["P0"]["project_id"] = "P1"
    with pytest.raises(Rejected):
        check_partition(out, ATOMS)


def test_refresh_resets_stale_membership_and_timing():
    moved, _ = apply(change("move", year=2029))
    merged, _ = apply(change("merge", ["P0","P1"]))
    new = {"P0": atom(0), "P3": atom(3)}
    for previous in [merged, moved]:
        out, delta = refresh(previous, ATOMS, new)
        assert delta["added"] == ["N3"] and delta["removed"] == ["N1","N2"] and delta["recheck"] == ["N0"]
        assert out == initial(new) and not out["P0"]["proposed_year"]


def test_refresh_keeps_withdrawal_by_need_even_when_project_id_changes():
    withdrawn, _ = apply(change("withdraw"))
    new = {"P9": dict(atom(0), project_id="P9"), "P3": atom(3)}
    out, delta = refresh(withdrawn, ATOMS, new)
    assert out["P9"]["status"] == "withdrawn" and out["P3"]["status"] == "candidate"
    assert delta["retained_withdrawals"] == ["N0"]
    with pytest.raises(Rejected, match="duplicate_underlying_need"):
        refresh(withdrawn, ATOMS, {**new, "P0": atom(0)})


def test_change_of_year_or_reentry_cannot_clear_pending_diagnosis():
    revised, _ = apply(change("resurvey", finding="cause"))
    for edit in (change("move", year=2027), change("withdraw"), change("add"),
                 change("resurvey", finding="unchanged")):
        revised, _ = apply(edit, revised)
        assert revised["P0"]["pending_findings"] == ["cause"] and revised["P0"]["review_route"] == "A2"
    with pytest.raises(Rejected, match="incompatible_merge"):
        apply(change("merge", ["P0","P1"]), revised)


def feedback(kind, rid, **fields):
    return change("feedback", [] if kind == "routine" else ["P0"], feedback=dict(
        kind=kind, record_id=rid, observed_on="2026-08-01", **fields))


def test_independent_feedback_receipts_no_completion_inferred():
    completion = feedback("completion", "C", started_on="2026-07-28", approval="A", actual_scope="scope", quantities="qty")
    current, receipt = apply(completion)
    assert current["P0"]["implementation"] == "unverified" and receipt["next_role"] == "A1"
    for method, rule in (("TRT_MICRO_SURFACING","5220 5.3"), ("TRT_HOT_IN_PLACE_RECYCLING","5220 5.5")):
        c = feedback("inspection","I",completion_id="C",method=method,stage="handover",unit_division="d",quality_record="q")
        with pytest.raises(Rejected):
            apply(c)
        unchanged, item = apply(c,current,[receipt])
        assert item["quality_basis"] == rule and unchanged == current
    assessment = feedback("assessment","F",completion_id="C",before="b",after="a",conditions="t",interference="traffic")
    _, item = apply(assessment,current,[receipt])
    assert item["review"] == "pending" and not item["released"] and "benefit" not in item
    with pytest.raises(Rejected):
        apply(completion,current,[receipt])
    with pytest.raises(Rejected):
        apply(assessment,current,[dict(receipt,atoms=["P1"])])


def test_actual_work_only():
    args = dict(route_id="R",work_id="external_2026",measurement="sheet",assessment="review")
    current, delta = apply(feedback("routine","D",**args))
    assert current == DRAFT and delta["routes"] == ["R"] and delta["atoms"] == []
    for patch in (dict(route_id="other"),dict(work_id="D-future"),dict(assessment="sheet")):
        with pytest.raises(Rejected):
            apply(feedback("routine","D",**{**args, **patch}))
    with pytest.raises(Rejected):
        apply(change("feedback",[],feedback=dict(kind="routine",record_id="D",observed_on="2027-01-01",**args)))
