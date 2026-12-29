"""A locked prefix is a hard scheduling constraint, including unassigned years."""
import pytest
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
from tests.decision_v4_1.test_decision_v4_1 import CFG, THIN, unit


def _plan(choices, *, caps=(200000, 0, 200000), lock=1):
    units = [unit(0), unit(1), unit(2)]
    req = planner.RollingPlanRequest(horizon_years=3, mode="unified_milp", enforce_min_length=False,
                                     annual_caps_yuan=list(caps))
    return planner.run_unified_rolling_plan(units, req, CFG,
        locked=planner.LockedYears(lock, frozenset(choices)))


def test_fixed_schedule_preserves_exact_assignments_and_absences():
    base = _plan([("U1", 0, THIN)])
    assert [r["scheduled_year"] for r in base.unit_schedule] == [2028, 2026, 2028]
    assert base.unit_schedule[1]["scheduled_method_id"] == THIN
    assert base.yearly_panel[1]["spend_yuan"] == 0
    empty = _plan([])
    assert all(r["scheduled_year"] == 2028 for r in empty.unit_schedule)


@pytest.mark.parametrize("choices", [[("U0", 0, THIN)], [("bad", 0, THIN)], [("U1", 1, THIN)]])
def test_incompatible_frozen_rows_never_disappear(choices):
    with pytest.raises(ValueError, match="锁定"):
        _plan(choices, caps=(0, 100000, 100000))
