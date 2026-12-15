"""A17/A18 and 7.4.2. All decisions and prices here are deliberately synthetic."""

from copy import deepcopy
import json

from pydantic import ValidationError
import pytest

from pavement_knowledge.agent.annual_trial import AnnualTrial, simulate
from pavement_knowledge.agent.tools import Rejected


def slot(day, crew="A", diversion="shared"):
    return dict(start=f"2027-03-{day:02}", end=f"2027-03-{day+2:02}", crew=crew, diversion=diversion,
                permits_verified=True, construction_verified=True, traffic_verified=True)


SURVEY = {k: "test_"+k for k in ("distress", "structure", "function", "cause", "scope", "quantity", "price", "engineer")}
PLAN = dict(plan_id="test", years=[2027], survey=SURVEY, projects=[
    dict(project_id=k, route_id=f"route{k}", owner="owner", lane_m=100, need_ids=["n"+k], status="candidate",
         methods={"m": "示例"}, proposed_year=None, proposed_method=None) for k in ("p1", "p2")])


def line(k, cost, crew):
    work = dict(work_id="w"+k, quantity=2, unit="次", work="加密检查", rate_yuan=10000, responsible="test",
                recheck="2027-03-22", slot=slot(12 if k == "p1" else 15, "other"))
    return dict(project_id=k, method="m", pool="A", priority="normal", prior="new" if k == "p1" else "carry",
                threshold_confirmed=True, quantity_km=.1, cost_yuan=cost, slots=[slot(2, crew)],
                survey=SURVEY.copy(), finding="unchanged", enhancement=work)


@pytest.fixture
def trial():
    return dict(plan_id="test", year=2027, previous_review="prior", basis="same", source="synthetic",
                items=[line("p1", 400000, "X"), line("p2", 600000, "Y")],
                pools=[dict(pool="A", kind="total", budget_yuan=1100000, inspection_yuan=10000,
                            routine_yuan=50000, reserved_yuan=30000, committed_net_yuan=10000,
                            factors=dict(cost_yuan=dict(direction="lower", weight=1.0)))])


def run(data, plan=PLAN):
    return simulate(AnnualTrial.model_validate_json(json.dumps(data)), plan)


def test_shared_corridor_shift_and_cost_rerank(trial):
    before = deepcopy(PLAN)
    first = run(trial)
    assert first["lines"]["p2"]["gaps"] == ["traffic:diversion:p1"]
    assert first["enhanced"][0]["required_yuan"] == "20000.00"
    assert first["ledgers"]["A"]["remaining_yuan"] == "580000.00"
    f = first["ledgers"]["A"]["funding"]
    assert f["budget_yuan"]-sum(f[k] for k in ("inspection_yuan","routine_yuan","reserved_yuan","committed_net_yuan")) == 1000000
    trial["items"][1]["slots"].append(slot(4, "Y"))
    result = run(trial)
    assert result["all_suggested"] and not result["released"] and not result["resource_review_required"]
    assert result["status"] == "conditional_only"
    assert result["lines"]["p2"]["attempts"][0]["issues"] == ["traffic:diversion:p1"]
    assert result["lines"]["p2"]["selected_slot"]["start"] == "2027-03-04"
    assert result["ledgers"]["A"]["remaining_yuan"] == "0.00"
    assert result["lines"]["p2"]["prior"] == "carry"
    trial["items"][0]["cost_yuan"] = 700000
    rerank = run(trial)
    assert rerank["ledgers"]["A"]["ranking"]["projects"]["p2"]["rank"] == 1
    assert rerank["lines"]["p1"]["gaps"] == ["funding:shortfall"]
    assert PLAN == before


def test_enhancement_reopens_exhausted_budget(trial):
    trial["pools"][0]["budget_yuan"] = 500000
    result = run(trial)
    a = result["ledgers"]["A"]
    assert (a["engineering_yuan"], a["enhanced_yuan"], a["remaining_yuan"]) == ("400000.00","20000.00","-20000.00")
    assert result["enhanced"][0]["needs"] == ["np2"]
    assert result["resource_review_required"] and "unfunded_gap" in a["gaps"]
    assert result["status"] == "resource_gap"
    assert not result["released"]
    trial["items"][1]["enhancement"] = None
    missing = run(trial)
    assert missing["ledgers"]["A"]["remaining_yuan"] is None
    assert "enhanced_work_required" in missing["enhanced"][0]["resource_issues"]


def test_preventive_allocation_never_funds_routine(trial):
    trial["pools"] = [dict(pool="A", kind="preventive", budget_yuan=400000, factors=trial["pools"][0]["factors"])]
    a = run(trial)["ledgers"]["A"]
    assert a["remaining_yuan"] == "0.00" and a["separate_routine_remaining_yuan"] is None
    assert "routine_funding_missing" in a["gaps"]
    trial["pools"][0]["separate_routine_available_yuan"] = 19000
    a = run(trial)["ledgers"]["A"]
    assert a["separate_routine_remaining_yuan"] == "-1000.00" and "routine_funding_shortfall" in a["gaps"]


@pytest.mark.parametrize("key,role", [("cause","A2"),("new_measurement","A1"),("price","A3"),
                                      ("method","A3"),("quantity","A3"),("budget","A3"),("window","A4")])
def test_changed_survey_returns_upstream(trial, key, role):
    trial["items"][0]["finding"] = key
    row = run(trial)["lines"]["p1"]
    assert row["next_role"] == role
    assert row["status"] == ("conditional_suggestion" if role == "A4" else "return_for_review")
    assert not row["released"]


def test_price_recheck_survives_funding_shortfall(trial):
    trial["pools"][0]["budget_yuan"] = 500000
    trial["items"][1]["finding"] = "price"
    result = run(trial)
    row = result["lines"]["p2"]
    assert row["next_role"] == "A3" and row["status"] == "return_for_review"
    assert set(row["gaps"]) == {"funding:shortfall", "repeat_review:price"}
    assert result["status"] == "resource_gap" and not row["selected_slot"]


@pytest.mark.parametrize("check,role", [("safety_recheck","A2"),("rehab_review","A2"),("structure_boundary","A1")])
def test_hypothetical_survey_cannot_override_upstream(trial, check, role):
    plan = deepcopy(PLAN)
    plan["projects"][0]["upstream_checks"] = [check]
    result = run(trial,plan)
    p = result["lines"]["p1"]
    assert p["next_role"] == role and p["status"] == "return_for_review"
    assert p["gaps"] == ["upstream:"+check] and p["selected_slot"] is None
    assert result["ledgers"]["A"]["engineering_yuan"] == "600000.00"


def test_proposed_carry_cannot_be_relabelled_new(trial):
    plan = deepcopy(PLAN)
    plan["projects"][0]["carry_from"] = 2026
    with pytest.raises(Rejected,match="outside_h4_draft"):
        run(trial,plan)


def test_new_trial_keeps_prior_price_review(trial):
    plan = deepcopy(PLAN)
    plan["projects"][0]["pending_findings"] = ["price"]
    row = run(trial,plan)["lines"]["p1"]
    assert row["status"] == "return_for_review" and row["next_role"] == "A3"
    assert row["gaps"] == ["repeat_review:price"]


@pytest.mark.parametrize("key", list(SURVEY))
def test_partial_survey_never_becomes_annual_line(trial, key):
    del trial["items"][0]["survey"][key]
    row = run(trial)["lines"]["p1"]
    assert row["status"] == "initial_pending_survey" and row["missing_survey"] == [key]


@pytest.mark.parametrize("field,kind", [("construction_verified","construction"), ("permits_verified","environment"),
                                       ("traffic_verified","traffic")])
@pytest.mark.parametrize("value,suffix", [(False,"conflict"), (None,"missing")])
def test_resource_not_assumed(trial, field, kind, value, suffix):
    trial["items"][0]["slots"][0][field] = value
    assert kind+":"+suffix in run(trial)["lines"]["p1"]["gaps"]


def test_cross_pool_diversion_and_enhanced_crew(trial):
    trial["pools"].append(dict(trial["pools"][0], pool="B"))
    trial["items"][1]["pool"] = "B"
    trial["items"][1]["enhancement"]["slot"] = slot(3, "X", "different")
    out = run(trial)
    assert out["lines"]["p2"]["gaps"] == ["traffic:diversion:p1"]
    assert out["enhanced"][0]["resource_issues"] == ["construction:crew:p1"]
    assert out["resource_review_required"]


def test_pending_previous_and_threshold_do_not_auto_defer(trial):
    trial["previous_review"] = None
    trial["items"][0]["threshold_confirmed"] = None
    out = run(trial)
    assert out["lines"]["p1"]["status"] == "pending"
    assert set(out["lines"]["p1"]["gaps"]) == {"previous_execution_missing", "threshold_unconfirmed"}
    assert [x["project_id"] for x in out["enhanced"]] == ["p2"]


@pytest.mark.parametrize("prior", ["cancelled","completed"])
def test_previous_closure_excluded_from_rank(trial, prior):
    trial["items"][0].update(prior=prior, threshold_confirmed=False)
    result = run(trial)
    assert result["lines"]["p1"]["status"] == "prior_closed"
    assert result["ledgers"]["A"]["engineering_yuan"] == "600000.00"
    assert not result["enhanced"]


@pytest.mark.parametrize("change", ["same_project","same_work","wrong_year","wrong_method","unbound","approval",
                                    "other_owner","excess_quantity","negative","unverified_slot","extra_input"])
def test_reject_invalid_input(trial, change):
    plan = deepcopy(PLAN)
    row = trial["items"][1]
    if change == "same_project":
        row["project_id"] = "p1"
    elif change == "same_work":
        row["enhancement"]["work_id"] = "wp1"
    elif change == "wrong_year":
        trial["year"] = 2026
    elif change == "wrong_method":
        row["method"] = "not-bound"
    elif change == "unbound":
        trial["plan_id"] = "unknown"
    elif change == "approval":
        row["released"] = True
    elif change == "other_owner":
        plan["projects"][1]["owner"] = "other"
    elif change == "excess_quantity":
        row["quantity_km"] = .11
    elif change == "negative":
        row["cost_yuan"] = -1
    elif change == "unverified_slot":
        row["slots"][0].update(start="2026-12-31")
    else:
        row["survey"]["optional_approval"] = "bogus"
    with pytest.raises((Rejected, ValidationError)):
        run(trial, plan)
