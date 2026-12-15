"""Version-specific A4 requests, H0 receipts and a bounded, optional evidence choice."""

import json
from pathlib import Path

from langsmith import tracing_context
from pydantic import ValidationError

from .contracts import ActionOption, ActionProposal, EvidenceRef, Issue, ToolResult
from .runtime import Harness
from .s1 import authorize
from .tools import ReadTool, Rejected, ToolRegistry, digest

SKILL = Path("docs/agent_harness/skills/pavement-annual-review/SKILL.md")
MATERIALS = {
    "planning": ("养护规划", "规划与投资负责人", "核实规划目标、适用期、对策与量价、年度安排和建设计划衔接。"),
    "rating": ("年度技术状况检测评定结果", "检测与评定负责人", "追索最新外部评定、委托范围、检测日期、分项有效里程和隔离处置。"),
    "annual": ("年度养护计划", "养护和资源负责人", "核查日常作业、工法补查、排名、资金池及施工、分流和环保约束。"),
    "execution": ("上一年度养护计划执行情况", "计划与合同负责人", "核对上年批复、完工证据、计量、未完成原因、取消和结转清单。"),
}
FEEDBACK = {
    "routine": "日常工单号、实施范围、计量单和考核记录，核合同已含项",
    "completion": "工程批复、实际开完工日期、实施范围、数量及变更凭据",
    "inspection": "5220 第 3 章、附录 A 划分，核工法分节、实测项目、外观、质保资料和交验结论",
    "assessment": "独立的实施前后观测、检测条件和同期干扰记录，不推断因果效益",
}


def tasks_for(routes, plan_id):
    for r in routes:
        rid = r["route_id"]
        for kind, (title, reviewer, request) in MATERIALS.items():
            yield dict(task_id="H4-" + digest([plan_id, rid, kind])[:20], route_id=rid, kind=kind,
                       title=title, reviewer=reviewer, owner=r["owner"], request=request,
                       evidence_hash=digest([r, kind, request, plan_id]))


def task_action(ctx, db, revision, task, operation="start", reply=None):
    route, ref = task["route_id"], task["task_id"]
    authorize(ctx, "A4", "review_plan", route)

    def bundle(_):
        return ToolResult(status="needs_review", result_ref=task["evidence_hash"], gaps=(task["kind"],))

    registry = ToolRegistry([ReadTool(name="review_plan", version="1", roles=("A4",), stages=("annual",),
                                     capability="review_plan", handler=bundle)])
    issue = Issue(issue_id=ref, revision=revision, org_scope=ctx.org_scope, route_id=route, subject_id=ref,
                  stage="annual", evidence=(EvidenceRef(evidence_id=ref, content_hash=digest(task)),),
                  options=(ActionOption(option_id="review", tool="review_plan", evidence_refs=(ref,)),))
    option, = registry.choices(ctx, issue)
    proposal = ActionProposal(issue_id=ref, revision=revision, option_id=option.option_id, evidence_refs=(ref,))
    harness = Harness(db, registry)
    if operation == "start":
        return harness.start(ctx, issue, proposal)
    if operation == "status":
        return harness.status(ctx, issue, proposal)
    if operation == "resume" and reply is not None:
        return harness.resume(ctx, issue, proposal, reply)
    raise Rejected("invalid_review_operation")


def investigate(root, revision, *, safety=False, changed=None, model=None):
    """No file names, rows, amounts or untrusted free text in model context."""
    if safety:
        return dict(first="safety_recheck", reason="safety_first")
    if changed in ("A1", "A2", "A3"):
        return dict(first=changed, reason="upstream_recheck")
    if model is None:
        return dict(first="execution", reason="previous_year_required")
    options = {f"C{i}": k for i, k in enumerate(MATERIALS, 1)}
    packet = dict(issue_id="Q1", revision=revision, evidence_refs=["E1"], allowed=[*options, "defer"],
                  tasks={alias: MATERIALS[k][2] for alias, k in options.items()}, timing_change=changed == "A4",
                  prior_execution_missing=True, external_rating_missing=True)
    prompt = (root / SKILL).read_text() + "\n仅输出含 issue_id、revision、option_id、evidence_refs 的 JSON。"
    try:
        with tracing_context(enabled=False):
            reply = model.invoke([("system", prompt), ("human", json.dumps(packet, ensure_ascii=False))])
        proposal = ActionProposal.model_validate_json(reply.content)
    except ValidationError:
        return dict(first="defer", reason="invalid_proposal")
    except Exception:
        return dict(first="execution", reason="model_unavailable")
    if (proposal.issue_id != "Q1" or proposal.revision != revision or proposal.evidence_refs != ("E1",)
            or proposal.option_id not in packet["allowed"]):
        return dict(first="defer", reason="unauthorized_proposal")
    return dict(first=options.get(proposal.option_id, "defer"), reason="model")
