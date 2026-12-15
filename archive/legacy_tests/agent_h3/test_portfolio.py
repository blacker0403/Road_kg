"""A13, A14, A17 and A18. All amounts below are artificial, in yuan."""

from datetime import date
from decimal import Decimal
import json

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent.h3_examples import controls
from pavement_knowledge.agent.portfolio import (
    Charge, Scheme, Window, available, combination, conflicts, ledger, road_km, sensitivity,
)
from pavement_knowledge.agent.tools import Rejected

BASIS = dict(year=2026, pool="X", basis="local-2026")
DEMAND = {"A": (100, None), "B": (120, None)}
SLOT = dict(start=date(2026, 1, 1), end=date(2026, 1, 3), crew="crew1", diversion="d1", permits_verified=True)


def charge(**kw):
    data = dict(line_id="contract", category="routine", contract="c", basis="b", scope="R-UP",
                work=("patch", "sweep"), start_m=10, end_m=110, start=date(2026, 1, 1), end=date(2027, 1, 1),
                quantity=10, unit="km", rate_yuan=100, rate_unit="km")
    return Charge(**{**data, **kw})


def scheme(**kw):
    data = dict(**BASIS, option_id="p", needs=("A",), main_yuan=100, extra_yuan=None,
                prerequisite="included", feasible_method=True, window=Window(**SLOT))
    return Scheme(**{**data, **kw})


def test_directional_km_and_included_work():
    sample = controls()["fees"]
    assert sample["road_km"] == "20" and sample["periodic_lane_km"] == "60"
    assert sample["result"]["included"] == {"work_order": "comprehensive", "bill": "comprehensive"}
    assert sample["result"]["by_category_yuan"] == dict(inspection="10000.00", routine="20000.00", engineering=None)
    assert road_km([("R", "up", "A", 0, 100), ("R", "up", "B", 90, 130)]) == Decimal("0.13")
    assert road_km([]) is None
    with pytest.raises(Rejected):
        road_km([("R", "up", None, 0, 100)], per_lane=True)


@pytest.mark.parametrize("change", [dict(contract="different"), dict(basis="other"), dict(scope="R-DOWN"),
                                    dict(work=("inspect",)), dict(start_m=5), dict(end=date(2028, 1, 1))])
def test_invalid_inclusions(change):
    with pytest.raises(Rejected, match="invalid_inclusion"):
        ledger([charge(), charge(line_id="line", included_in="contract", **change)])


def test_overlap_blocks_and_disjoint_work_survives():
    a = charge()
    b = charge(line_id="b", category="engineering", start_m=100, end_m=200, contract="second")
    assert ledger([a, b])["gaps"] == ["overlap:contract:b"]
    assert all(x is None for x in ledger([b, a])["by_category_yuan"].values())
    c = charge(line_id="other", work=("cut",), quantity=0, category="engineering")
    assert ledger([a, c])["by_category_yuan"]["engineering"] == "0.00"
    assert ledger([charge(quantity=None)])["gaps"] == ["unpriced:contract"]
    with pytest.raises(Rejected, match="duplicate_line"):
        ledger([a, a])
    with pytest.raises(ValidationError):
        charge(rate_unit="m2")


def test_unknown_is_not_zero_and_special_funds_not_charged_twice():
    known = dict(inspection=20, routine=30, reserved=40, committed_net=12)
    assert available("total", 100, **known) == -2
    assert available("total", 100, **{**known, "reserved": None}) is None
    assert available("preventive", 100, **known) == 100
    assert available("preventive", None) is None
    assert sensitivity(None, 95, 0, 15) == {"status": "unknown"}
    assert sensitivity(100, 95, 0, 5)["status"] == "within"
    assert sensitivity(100, 95, 5, 6)["status"] == "flips"
    assert sensitivity(100, 95, 5.01, 15)["status"] == "over"
    with pytest.raises(Rejected):
        sensitivity(100, 95, 15, 5)


def test_budget_edge_deferral_and_scheduling():
    sample = controls()["resources"]
    assert sample["sensitivity"]["extra_limit_yuan"] == "50000.00"
    assert [(x["complete_yuan"], x["over_budget"]) for x in sample["prework"]] == [
        ("950000.00", False), ("1000000.00", False), ("1000100.00", True),
        ("1070000.00", True), ("1100000.00", True)]
    assert sample["defer_b"]["remainder_yuan"] is None
    assert sample["defer_b"]["known_yuan"] == "720000.00"
    assert sample["defer_b"]["deferred"] == ["B"]
    assert sample["routine_rechecked"]["remainder_yuan"] == "260000.00"
    assert sample["exhausted_then_defer"]["remainder_yuan"] == "-20000.00"
    assert sample["overlapping"]["resource_issues"] == ["diversion:A:B"]
    assert not sample["overlapping"]["feasible"] and sample["shifted"]["feasible"]


def test_earmarked_funds_cannot_pay_daily_work():
    result = combination([scheme()], {"A": (100, 0), "B": (120, 50)}, **BASIS, balance=100,
                         budget_kind="preventive")
    assert result["remainder_yuan"] == "0.00" and not result["over_budget"]
    assert result["enhanced_routine_yuan"] == {"B": 50}
    assert "separate_routine_funding:B" in result["gaps"] and not result["feasible"]


@pytest.mark.parametrize("change", [dict(year=2027, window=None), dict(pool="other"), dict(basis="other"),
                                    dict(needs=("C",)), dict(needs=("A", "B"))])
def test_no_double_options_or_cross_pool(change):
    with pytest.raises(Rejected):
        combination([scheme(), scheme(option_id="q", **change)], DEMAND, **BASIS, balance=100)


@pytest.mark.parametrize("change", [dict(main_yuan=None), dict(prerequisite="extra"), dict(prerequisite="unknown")])
def test_missing_price_or_prework_never_implies_free(change):
    result = combination([scheme(**change)], {"A": (100, 0)}, **BASIS, balance=1000)
    assert not result["feasible"] and result["complete_yuan"] is result["over_budget"] is None


def test_conflict_across_accounts_permits_and_date_range():
    b = scheme(pool="Y", needs=("B",), option_id="q")
    assert conflicts([scheme(), b]) == ["diversion:p:q", "crew:p:q"]
    for status in (None, False):
        row = scheme(window=Window(**{**SLOT, "permits_verified": status}))
        assert conflicts([row])
    assert conflicts([scheme(window=None)])
    with pytest.raises(ValidationError):
        scheme(year=2027)
    with pytest.raises(ValidationError):
        scheme(extra_yuan=100)
    with pytest.raises(ValidationError):
        scheme(main_yuan=-1)


def test_unverified_technical_condition_cannot_be_signed_by_arithmetic():
    r = combination([scheme(feasible_method=None)], {"A": (100, 0)}, **BASIS, balance=100)
    assert r["remainder_yuan"] == "0.00" and not r["feasible"]
    assert r["gaps"] == ["method_unknown:p"]
    assert json.loads(json.dumps(r)) == r
