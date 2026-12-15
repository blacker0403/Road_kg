"""Host-owned read capabilities. No tool names or keyword arguments from the model."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import hashlib
import json

from pydantic import Field

from .contracts import (
    ActionOption, ActionProposal, Contract, Id, Ids, Issue, RunContext, ToolCall, ToolResult,
)


def digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


class Rejected(ValueError):
    """Stable refusal code, safe to report without echoing model or tool content."""


class ReadTool(Contract):
    name: Id
    version: Id
    roles: Ids = Field(min_length=1)
    stages: Ids = Field(min_length=1)
    capability: Id
    handler: Callable[[ToolCall], ToolResult] = Field(exclude=True, repr=False)


@dataclass(frozen=True)
class Binding:
    context: RunContext
    issue: Issue
    tool: ReadTool
    call: ToolCall
    thread_id: str
    scope_hash: str


class ToolRegistry:
    def __init__(self, tools: Iterable[ReadTool]):
        self._tools = {}
        for tool in tools:
            tool = ReadTool.model_validate(tool)
            if tool.name in self._tools:
                raise ValueError("duplicate tool name")
            self._tools[tool.name] = tool

    def _authorize(self, ctx: RunContext, issue: Issue, option: ActionOption) -> ReadTool:
        if ctx.org_scope != issue.org_scope or issue.route_id not in ctx.allowed_routes:
            raise Rejected("outside_scope")
        tool = self._tools.get(option.tool)
        if tool is None:
            raise Rejected("capability_unavailable")
        if (ctx.role not in tool.roles or issue.stage not in tool.stages
                or tool.capability not in ctx.capabilities):
            raise Rejected("permission_denied")
        for ref in issue.evidence:
            if ref.evidence_id not in option.evidence_refs:
                continue
            if ref.available_on is None:
                if ctx.time_mode == "strict_as_of":
                    raise Rejected("availability_unverified")
            elif ref.available_on > ctx.fact_cutoff:
                raise Rejected("evidence_after_cutoff")
        return tool

    def choices(self, ctx: RunContext, issue: Issue) -> tuple[ActionOption, ...]:
        """Offer only allowed options. Execution independently rechecks the selection."""
        ctx, issue = RunContext.model_validate(ctx), Issue.model_validate(issue)
        visible = []
        for option in issue.options:
            try:
                self._authorize(ctx, issue, option)
            except Rejected:
                continue
            visible.append(option)
        return tuple(visible)

    def bind(self, ctx: RunContext, issue: Issue, proposal: ActionProposal) -> Binding:
        ctx, issue = RunContext.model_validate(ctx), Issue.model_validate(issue)
        proposal = ActionProposal.model_validate(proposal)
        if (proposal.issue_id, proposal.revision) != (issue.issue_id, issue.revision):
            raise Rejected("stale_issue")
        option = next((o for o in issue.options if o.option_id == proposal.option_id), None)
        if option is None:
            raise Rejected("unknown_option")
        tool = self._authorize(ctx, issue, option)
        if option.evidence_refs != proposal.evidence_refs:
            raise Rejected("unbound_evidence")

        # Scope changes must invalidate the same task, not silently create another approval.
        thread_id = digest([ctx.org_scope, ctx.principal, ctx.scenario_id,
                            issue.issue_id, issue.revision, option.option_id])
        scope_hash = digest([ctx.model_dump(mode="json"), issue.model_dump(mode="json"),
                             tool.model_dump(mode="json")])
        call = ToolCall(
            action_id=digest([thread_id, scope_hash]), org_scope=issue.org_scope,
            route_id=issue.route_id, subject_id=issue.subject_id, stage=issue.stage,
            time_mode=ctx.time_mode, fact_cutoff=ctx.fact_cutoff, decision_date=ctx.decision_date,
            artifact_manifest=ctx.artifact_manifest, policy_version=ctx.policy_version,
            evidence_refs=option.evidence_refs,
        )
        return Binding(ctx, issue, tool, call, thread_id, scope_hash)
