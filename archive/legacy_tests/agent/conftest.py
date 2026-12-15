from datetime import date

import pytest

from pavement_knowledge.agent.contracts import (
    ActionOption, ActionProposal, EvidenceRef, Issue, RunContext, ToolResult,
)
from pavement_knowledge.agent.tools import ReadTool, ToolRegistry, digest


@pytest.fixture
def request_data():
    context = RunContext(
        principal="engineer-1", org_scope="owner-1", role="A1",
        capabilities=("read_source", "review_gap"), allowed_routes=("route-1",),
        time_mode="strict_as_of", fact_cutoff=date(2025, 12, 31), decision_date=date(2026, 2, 1),
        artifact_manifest="data-v1", policy_version="policy-v1", base_plan_version="plan-v1",
        scenario_id="scenario-1", review_ttl_seconds=60,
    )
    issue = Issue(
        issue_id="Q-1", revision=1, org_scope="owner-1", route_id="route-1",
        subject_id="unit-1", stage="check",
        evidence=(EvidenceRef(evidence_id="E-1", content_hash=digest("source"),
                              available_on=context.fact_cutoff),),
        options=(ActionOption(option_id="lookup", tool="read", evidence_refs=("E-1",)),),
    )
    proposal = ActionProposal(issue_id="Q-1", revision=1, option_id="lookup", evidence_refs=("E-1",))
    return context, issue, proposal


@pytest.fixture
def calls():
    return []


@pytest.fixture
def tool(calls):
    def read(call):
        calls.append(call)
        return ToolResult(status="needs_review", result_ref="report-1", gaps=("inspection_date",))

    return ReadTool(name="read", version="v1", roles=("A1",), stages=("check",),
                    capability="read_source", handler=read)


@pytest.fixture
def registry(tool):
    return ToolRegistry([tool])
