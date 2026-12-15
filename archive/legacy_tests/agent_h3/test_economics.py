"""Independent direct arithmetic for Appendix C and Appendix A, with invalid inputs."""

from copy import deepcopy
from decimal import Decimal

import pytest

from pavement_knowledge.agent.economics import compare_life, evaluate, number
from pavement_knowledge.agent.tools import Rejected

COST = dict(comparable=True, price_basis="2026-Q1", evidence="synthetic:cost", review_status="synthetic", years=2,
            discount=0, initial=100, rebuild=[0, 60, 0], maintenance=[0, 3, 5],
            users=[2, 5, 2], detour_differs=True, last_life=4)
RESPONSE = dict(kind="paired_response", evidence="synthetic:curves", review_status="synthetic",
                baseline=dict(pci=[90, 80, 70], rqi=[60]*3, sri=[80]*3, rdi=[100]*3),
                treated=dict(pci=[95, 90, 85], rqi=[70, 60, 50], sri=[88]*3, rdi=[90]*3),
                weights=dict(pci=0.4, rqi=0.1, sri=0.3, rdi=0.2))


def test_zero_discount_and_signed_gains():
    r = evaluate(COST, RESPONSE)
    assert r["residual_yuan"] == "45.00" and r["pw_yuan"] == "177.00"
    assert r["pvc_yuan"] == "132.00" and r["euac_yuan"] == "66.00"
    assert number(r["components"]["pci"]["baseline_area"]) == 160
    assert number(r["components"]["rdi"]["gain_area"]) == -20
    assert number(r["pbi_benefit"]) == Decimal("0.06")
    assert number(r["bcr_per_yuan_year"]) == Decimal("0.06")/66
    assert not r["gaps"]


def test_timing_of_cashflows_and_last_treatment():
    r = evaluate({**COST, "discount": 0.1})
    pvc = 102 + (60+3+5)/1.1 + (5+2-45)/1.1**2
    assert float(r["pvc_yuan"]) == pytest.approx(pvc, abs=0.005)
    assert float(r["euac_yuan"]) == pytest.approx(pvc*0.1*1.1**2/(1.1**2-1), abs=0.005)
    assert r["pbi_benefit"] is None and r["bcr_per_yuan_year"] is None


@pytest.mark.parametrize("key", ["evidence", "price_basis", "years", "discount", "initial", "maintenance",
                                  "rebuild", "last_life", "comparable", "detour_differs"])
def test_missing_cashflow_basis_blocks_estimate(key):
    inputs = {k: v for k, v in COST.items() if k != key}
    assert evaluate(inputs, RESPONSE)["pvc_yuan"] is None


@pytest.mark.parametrize("wrong", [None, {"kind": "model_prediction", "pbi_bump": 99},
                                    {"kind": "before_after", "improvement": 80},
                                    {**RESPONSE, "evidence": None},
                                    {**RESPONSE, "weights": None},
                                    {**RESPONSE, "baseline": {"pbi": [99, 98, 97]}},
                                    {**RESPONSE, "baseline": {**RESPONSE["baseline"], "pci": [0]*3}}])
def test_historical_or_bump_index_never_counts_as_benefit(wrong):
    result = evaluate(COST, wrong)
    assert result["gaps"] and result["pvc_yuan"] == "132.00"
    assert result["pbi_benefit"] is None and result["bcr_per_yuan_year"] is None


def test_no_implicit_zero_user_cost_or_bcr_division():
    cost = {**COST, "users": None, "omission_basis": "test"}
    assert evaluate(cost, RESPONSE)["gaps"] == ["user_cost_required"]
    cost.update(detour_differs=False)
    assert evaluate(cost, RESPONSE)["pvc_yuan"] == "123.00"
    cost.update(rebuild=[0]*3, maintenance=[0]*3, initial=0)
    assert evaluate(cost, RESPONSE)["gaps"] == ["positive_euac_required"]


@pytest.mark.parametrize("patch", [dict(rebuild=[1, 0, 0]), dict(last_life=0), dict(years=0),
                                   dict(maintenance=[0, 1]), dict(discount=-1), dict(discount=float("nan"))])
def test_bad_cost_shape_or_values(patch):
    with pytest.raises(Rejected):
        evaluate({**COST, **patch}, RESPONSE)


@pytest.mark.parametrize("value", [True, "nan", "-inf", None, "1万元"])
def test_invalid_numeric_inputs(value):
    with pytest.raises(Rejected):
        number(value)


def test_matched_study_and_sensitivity():
    a = dict(cost=COST, response=RESPONSE)
    b = deepcopy(a)
    b["cost"]["initial"] = 110
    study = compare_life({"a": a, "b": b})
    assert study["b"]["pvc_yuan"] == "142.00"
    b["cost"]["price_basis"] = "other"
    with pytest.raises(Rejected, match="incomparable"):
        compare_life({"a": a, "b": b})
    b["cost"]["price_basis"] = COST["price_basis"]
    b["response"]["baseline"]["rdi"][0] = 95
    with pytest.raises(Rejected, match="incomparable"):
        compare_life({"a": a, "b": b})


def test_pending_response_and_mixed_evidence_cannot_generate_bcr():
    for status in (None, "pending_review", "approved"):
        result = evaluate(COST, {**RESPONSE, "review_status": status})
        assert result["pvc_yuan"] == "132.00" and result["pbi_benefit"] is None
        assert result["bcr_per_yuan_year"] is None
    assert evaluate({**COST, "review_status": "pending_review"}, RESPONSE)["pvc_yuan"] is None
    assert evaluate(COST, RESPONSE)["evidence_mode"] == "synthetic"
    with pytest.raises(Rejected, match="incomparable_schemes"):
        compare_life({})
