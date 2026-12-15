from datetime import date

from pydantic import ValidationError
import pytest

from pavement_knowledge.agent.contracts import ActionProposal, Issue, ReviewReply, RunContext
from pavement_knowledge.agent.tools import Rejected, ToolRegistry


@pytest.mark.parametrize("key", [
    "tool", "role", "org_scope", "route_id", "subject_id", "fact_cutoff", "time_mode",
    "structural_maintenance_context", "model_predictions", "principal", "kwargs",
])
def test_model_cannot_bind_host_fields(request_data, key):
    data = request_data[2].model_dump(mode="json")
    with pytest.raises(ValidationError):
        ActionProposal.model_validate({**data, key: "override"})


def test_strict_inputs_and_no_forged_identity(request_data):
    ctx, issue, proposal = request_data
    assert ActionProposal.model_validate_json(proposal.model_dump_json()) == proposal
    assert Issue.model_validate_json(issue.model_dump_json()) == issue
    with pytest.raises(ValidationError):
        ActionProposal.model_validate({**proposal.model_dump(), "revision": True})
    with pytest.raises(ValidationError):
        ReviewReply.model_validate(dict(ticket_id="a" * 64, decision="acknowledge_gap", principal="fake"))
    with pytest.raises(ValidationError):
        RunContext.model_validate({**ctx.model_dump(), "fact_cutoff": date(2027, 1, 1)})
    with pytest.raises(ValidationError):
        Issue.model_validate({**issue.model_dump(), "options": issue.options * 2})
    with pytest.raises(ValidationError):
        Issue.model_validate({**issue.model_dump(), "evidence": ()})
    with pytest.raises(ValidationError):
        proposal.option_id = "other"


def test_registry_rejects_duplicates_and_unregistered_tools(tool, request_data):
    with pytest.raises(ValueError, match="duplicate tool"):
        ToolRegistry([tool, tool])
    ctx, issue, choice = request_data
    registry = ToolRegistry([])
    assert registry.choices(ctx, issue) == ()
    with pytest.raises(Rejected, match="capability_unavailable"):
        registry.bind(ctx, issue, choice)


@pytest.mark.parametrize(("part", "change", "code"), [
    (0, {"role": "A4"}, "permission_denied"),
    (0, {"capabilities": ("review_gap",)}, "permission_denied"),
    (0, {"org_scope": "owner-2"}, "outside_scope"),
    (0, {"allowed_routes": ("route-2",)}, "outside_scope"),
    (1, {"stage": "publish"}, "permission_denied"),
    (2, {"option_id": "publish"}, "unknown_option"),
    (2, {"issue_id": "Q-2"}, "stale_issue"),
    (2, {"revision": 2}, "stale_issue"),
    (2, {"evidence_refs": ()}, "unbound_evidence"),
    (2, {"evidence_refs": ("E-2",)}, "unbound_evidence"),
])
def test_permissions_before_display_and_dispatch(registry, calls, request_data, part, change, code):
    args = list(request_data)
    args[part] = args[part].model_copy(update=change)
    if part != 2:
        assert registry.choices(*args[:2]) == ()
    with pytest.raises(Rejected, match=code):
        registry.bind(*args)
    assert not calls


@pytest.mark.parametrize(("when", "reason"), [
    (None, "availability_unverified"), (date(2026, 1, 1), "evidence_after_cutoff"),
])
def test_time_scope(registry, request_data, when, reason):
    ctx, issue, choice = request_data
    assert registry.choices(ctx, issue) == issue.options  # exactly at the cutoff
    ref = issue.evidence[0].model_copy(update={"available_on": when})
    issue = issue.model_copy(update={"evidence": (ref,)})
    assert not registry.choices(ctx, issue)
    with pytest.raises(Rejected, match=reason):
        registry.bind(ctx, issue, choice)
    if when is None:
        retrospective = ctx.model_copy(update={"time_mode": "retrospective"})
        assert registry.choices(retrospective, issue) == issue.options


def test_only_allowed_evidence_and_tool_are_offered(registry, request_data):
    ctx, issue, choice = request_data
    other = issue.options[0].model_copy(update={"option_id": "second", "tool": "unavailable"})
    mixed = issue.model_copy(update={"options": (*issue.options, other)})
    assert registry.choices(ctx, mixed) == issue.options
    call = registry.bind(ctx, mixed, choice).call
    assert (call.org_scope, call.route_id, call.subject_id) == ("owner-1", "route-1", "unit-1")
    assert call.fact_cutoff == ctx.fact_cutoff and call.evidence_refs == ("E-1",)
    assert "capabilities" not in call.model_dump()
