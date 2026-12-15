"""Synthetic gateway contract failures. No network, engineering files or model credentials."""

from copy import deepcopy
from datetime import date

import pytest

from pavement_knowledge.agent import s1
from pavement_knowledge.agent.contracts import RunContext
from pavement_knowledge.agent.tools import Rejected


@pytest.fixture
def ctx():
    return RunContext(principal="tester", org_scope="local", allowed_routes=["R1"], role="A1",
                      capabilities=["inventory_read"], time_mode="operational_forecast",
                      fact_cutoff=s1.CUTOFF, decision_date=date(2026, 12, 12), scenario_id="synthetic",
                      base_plan_version="none", artifact_manifest="v1", policy_version="1",
                      review_ttl_seconds=60)


class Client:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.calls = []

    def post(self, path, *, json):
        self.calls.append((path, json))
        self.data = next(self.pages)
        return self

    status_code = 200

    def json(self):
        return self.data


def valid():
    return dict(status="ok",
                temporal_context=dict(knowledge_time_mode="operational_forecast",
                                      effective_as_of_date=s1.CUTOFF.isoformat(),
                                      annual_cutoff_year=s1.ORIGIN, as_of_year=s1.ORIGIN),
                data_quality=dict(status="not_flagged", decision_evidence_excluded=False,
                                  prediction_excluded=False))


def item(i):
    return dict(segment_id=str(i), route_id="R1", direction_code="UP", lane_code="A",
                knowledge_kind="model_prediction", advisory_only=True, as_of_year=s1.ORIGIN,
                input_mode="full_5", data_quality=valid()["data_quality"],
                observed_facts=dict(source_record_id="source" + str(i), pavement_type="asphalt",
                                    **{k + "_t": 90 for k in s1.COMPONENTS}),
                decision_limits=dict(pci_trend_only=False, pqi_available=True,
                                     can_rule_out_maintenance=False, human_review_required=True),
                structural_maintenance_context=dict(has_thickness_conflict=False,
                                                    has_maint_conflict_le_t=False,
                                                    structure_effective_time_unknown=True),
                model_predictions={"sri": {"point": 77}},
                rules=[], normative_status="not_evaluated", recommendation_status="not_applicable")


def page(number=1, total=1):
    offset = (number - 1)*50
    return dict(**valid(), total=total, has_next=number*50 < total, page=number, limit=50,
                items=[item(i) for i in range(offset, min(offset+50, total))])


def test_pagination_and_minimal_projection(ctx):
    client = Client(page(1, 51), page(2, 51))
    units, n = s1.read_route(client, ctx, "R1", {str(i) for i in range(52)})
    assert n == 2 and len(units) == 51 and "51" not in units
    assert all("model_predictions" not in u and u["observed"]["sri"] == 90 for u in units.values())
    assert [q["page"] for _, q in client.calls] == [1, 2]
    assert all(q["route_id"] == "R1" and q["as_of_date"] == s1.CUTOFF.isoformat()
               and q["evaluation_limit"] == 0 and q["limit"] == 50 for _, q in client.calls)


@pytest.mark.parametrize("change", [
    {"role": "A2"}, {"capabilities": ()}, {"allowed_routes": ("R2",)},
    {"time_mode": "strict_as_of"}, {"time_mode": "retrospective"},
    {"fact_cutoff": date(2025, 6, 1)}, {"fact_cutoff": date(2026, 1, 1)},
])
def test_prohibited_before_read(ctx, change):
    client = Client()
    with pytest.raises(Rejected):
        s1.read_route(client, ctx.model_copy(update=change), "R1", set())
    assert not client.calls


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(has_next=True),
    lambda p: p.update(total=2),
    lambda p: p.update(items=[]),
    lambda p: p.update(page=0),
    lambda p: p.update(status="partial"),
    lambda p: p.update(status="quality_blocked"),
    lambda p: p.update(status="time_unavailable"),
    lambda p: p["temporal_context"].update(effective_as_of_date="2024-12-31"),
    lambda p: p["temporal_context"].update(knowledge_time_mode="retrospective"),
    lambda p: p["items"][0].update(route_id="R2"),
    lambda p: p["items"][0].update(segment_id="unlisted"),
    lambda p: p["items"][0].update(as_of_year=2024),
    lambda p: p["items"][0].update(recommendation_status="recommended"),
    lambda p: p["items"][0]["decision_limits"].update(pci_trend_only=True),
    lambda p: p["items"][0]["decision_limits"].update(pqi_available=None),
    lambda p: p["items"][0]["decision_limits"].update(human_review_required=False),
    lambda p: p["items"][0]["data_quality"].update(decision_evidence_excluded=True),
    lambda p: p["items"][0]["observed_facts"].pop("rqi_t"),
    lambda p: p["items"][0]["structural_maintenance_context"].update(has_maint_conflict_le_t="false"),
])
def test_incomplete_or_wrong_page(ctx, mutation):
    response = page()
    mutation(response)
    with pytest.raises(Rejected):
        s1.read_route(Client(response), ctx, "R1", {"0", "1"})


def test_duplicate_and_total_change_between_pages(ctx):
    last = page(2, 51)
    last["items"][0]["segment_id"] = "0"
    for second in (last, page(2, 52)):
        with pytest.raises(Rejected):
            s1.read_route(Client(page(1, 51), second), ctx, "R1", {str(i) for i in range(52)})


def knowledge():
    location = dict(segment_id="unit", route_id="R1", direction_code="UP", lane_code="A",
                    start_stake_m=0, end_stake_m=100)
    unit = dict(**location, source_record_id="ref", inspection_id="obs", source_locator="p!R1",
                inspection_date=None, pavement_type="asphalt", **{k: None for k in s1.OBSERVED})
    row = dict(**unit, source_table_type="PQI", confidence_status="verified_lane_unit",
               evaluation_year=s1.ORIGIN)
    card = dict(**location, candidate_id="obs", source_id="ref", source_locator="p!R1",
                kind="inspection_history", evaluation_year=s1.ORIGIN)
    body = dict(**valid(), segments=[location], snapshot_id="snap", allowed_modules=[1],
                cloud_calls=0, include_pending_standards=False, conflicts=[], missing_information=[],
                engineering_facts={"inspection_history": [row]}, evidence=dict(cards=[card], dropped_due_to_budget=[]))
    return unit, body


def test_source_needs_both_exact_row_and_card():
    unit, body = knowledge()
    client = Client(body)
    result = s1.read_source(client, unit, "snap")
    assert result["source_record_id"] == "ref"
    path, query = client.calls[0]
    assert path == "/api/v2/knowledge/query"
    assert query["privacy_mode"] == "strict_local" and query["allowed_modules"] == [1]
    assert not query["llm_assist"] and not query["include_pending_standards"]


@pytest.mark.parametrize("mutation", [
    lambda b: b.update(snapshot_id="different"),
    lambda b: b.update(status="partial"),
    lambda b: b.update(cloud_calls=1),
    lambda b: b.update(include_pending_standards=True),
    lambda b: b.update(allowed_modules=[1, 2]),
    lambda b: b.update(conflicts=[{"id": "conflict"}]),
    lambda b: b["segments"][0].update(lane_code="B"),
    lambda b: b["engineering_facts"]["inspection_history"][0].update(source_record_id="foreign"),
    lambda b: b["engineering_facts"]["inspection_history"][0].update(sri=0),
    lambda b: b["engineering_facts"]["inspection_history"].append(
        deepcopy(b["engineering_facts"]["inspection_history"][0])),
    lambda b: b["evidence"].update(cards=[], dropped_due_to_budget=["obs"]),
    lambda b: b["evidence"]["cards"][0].update(segment_id="another"),
])
def test_reject_source_or_card_inconsistency(mutation):
    unit, body = knowledge()
    mutation(body)
    with pytest.raises(Rejected):
        s1.read_source(Client(body), unit, "snap")
