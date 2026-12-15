"""A3 evidence requests and H0 review tickets. No authority to approve or write a project."""

from collections import defaultdict
import json
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langsmith import tracing_context
from pydantic import ValidationError

from .contracts import ActionOption, ActionProposal, EvidenceRef, Issue, ToolResult
from .runtime import Harness
from .s1 import authorize
from .tools import ReadTool, Rejected, ToolRegistry, digest

SKILL = Path("docs/agent_harness/skills/pavement-investment-review/SKILL.md")
CHECKS = {
    "routine": ("管养与合同负责人", "核实检查计划、路桥隧分界、综合指标已含作业、维修工单、当地定额和同项合同覆盖。"),
    "scope": ("路面与桥隧工程师", "核查结构与构造物分界、厚度冲突及有效时点，拆分计量并取得专用依据。"),
    "design": ("路面工程师", "先核 H2 安全、病因、需求阈值和排除项，再确认工法、厚度、处治宽度及前置工序与验收。"),
    "price": ("造价工程师", "追索同工法同地区同基期价格，核实税费、工艺差异、交通组织、预处理与主体是否重复列支。"),
    "funding": ("管养与资金负责人", "核对年度、可调配资金池、目标、已承诺净额、预留，以及优先事项、指标、方向、权重和同分规则。"),
    "resource": ("施工与交通组织负责人", "核查封闭窗口、共用分流通道、机组、许可和环境条件，比较换期或分段。"),
    "effect": ("技术经济复核人", "核实同分析期现金流、折现率、残值、绕行费用、成对措施曲线与效益权重。"),
}


def requests(projects, routes, accounts):
    groups = defaultdict(list)
    owners = {r["route_id"]: r["management_unit"] for r in routes}
    for r in accounts:
        groups[r["route_id"], "routine"].append(r["route_id"])
    for p in projects:
        for kind in ("design", "price", "funding", "resource", "effect"):
            groups[p["route_id"], kind].append(p["project_id"])
        if p["area_gaps"]:
            groups[p["route_id"], "scope"].append(p["project_id"])
    by_id = {p["project_id"]: digest(p) for p in projects}
    by_id.update({a["route_id"]: digest(a) for a in accounts})
    tasks = []
    for (route, kind), members in sorted(groups.items()):
        role, text = CHECKS[kind]
        tasks.append(dict(task_id="H3-" + digest([route, kind])[:20], route_id=route, kind=kind,
                          reviewer=role, owner=owners[route], request=text, members=sorted(members),
                          member_count=len(members), evidence_hash=digest(sorted(by_id[m] for m in members))))
    return tasks


def task_action(ctx, db, revision, task, operation="start", reply=None):
    authorize(ctx, "A3", "review_investment", task["route_id"])
    ref = task["task_id"]

    def bundle(_):
        return ToolResult(status="needs_review", result_ref=task["evidence_hash"], gaps=(task["kind"],))

    registry = ToolRegistry([ReadTool(name="review_investment", version="1", roles=("A3",),
                                     stages=("investment",), capability="review_investment", handler=bundle)])
    issue = Issue(issue_id=ref, revision=revision, org_scope=ctx.org_scope, route_id=task["route_id"],
                  subject_id=ref, stage="investment", evidence=(EvidenceRef(evidence_id=ref, content_hash=digest(task)),),
                  options=(ActionOption(option_id="review", tool="review_investment", evidence_refs=(ref,)),))
    choice, = registry.choices(ctx, issue)
    proposal = ActionProposal(issue_id=ref, revision=revision, option_id=choice.option_id, evidence_refs=(ref,))
    harness = Harness(db, registry)
    if operation == "start":
        return harness.start(ctx, issue, proposal)
    if operation == "status":
        return harness.status(ctx, issue, proposal)
    if operation == "resume" and reply is not None:
        return harness.resume(ctx, issue, proposal, reply)
    raise Rejected("invalid_review_operation")


def investigate(root, project, model: BaseChatModel | None = None):
    """A local model may order one investigation. Raw observations and amounts stay with the host."""
    if "safety_recheck" in project["actions"]:
        return dict(first="h2_safety_recheck", reason="safety_first")
    if project["area_gaps"]:
        return dict(first="scope", reason="verify_asset_boundary")
    if "rehab_review" in project["actions"]:
        return dict(first="design", reason="h2_rehab_review")
    options = project["options"]
    quoted = [o for o in options if o["main_trial"]]
    fallback = "price" if len(quoted) > 1 else "design"
    if model is None:
        return dict(first=fallback, reason="deterministic")
    choices = {f"C{i}": k for i, k in enumerate(("design", "price", "funding", "resource", "effect"), 1)}
    packet = dict(issue_id="Q1", revision=1, evidence_refs=["E1"], allowed=[*choices, "defer"],
                  options={k: CHECKS[v][1] for k, v in choices.items()}, multiple_quotes=len(quoted) > 1,
                  missing_quote=len(quoted) < len(options), prework_unverified=True, funding_unverified=True)
    prompt = (root / SKILL).read_text() + "\n仅输出含 issue_id、revision、option_id、evidence_refs 的 JSON。"
    try:
        with tracing_context(enabled=False):
            reply = model.invoke([("system", prompt), ("human", json.dumps(packet, ensure_ascii=False))])
        proposal = ActionProposal.model_validate_json(reply.content)
    except ValidationError:
        return dict(first="defer", reason="invalid_proposal")
    except Exception:
        return dict(first=fallback, reason="model_unavailable")
    if (proposal.issue_id != "Q1" or proposal.revision != 1 or proposal.evidence_refs != ("E1",)
            or proposal.option_id not in packet["allowed"]):
        return dict(first="defer", reason="unauthorized_proposal")
    return dict(first=choices.get(proposal.option_id, "defer"), reason="model")
