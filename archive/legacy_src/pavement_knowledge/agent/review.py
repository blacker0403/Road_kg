"""H1 task tickets and one optional, bounded A2 investigation, using the H0 harness."""

from hashlib import sha256
import json
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langsmith import tracing_context
from pydantic import ValidationError
import yaml

from .contracts import ActionOption, ActionProposal, EvidenceRef, Issue, ReviewReply, ToolResult
from .inventory import ACTIVE, raw_path
from .preflight import check_s1
from .runtime import Harness
from .s1 import authorize, read_source
from .tools import ReadTool, Rejected, ToolRegistry, digest
from .workbook import verify_rows

SKILL = Path("docs/agent_harness/skills/pavement-evidence-review/SKILL.md")


def skill(root):
    content = (root / SKILL).read_text(encoding="utf-8")
    _, front, instructions = content.split("---", 2)
    info = yaml.safe_load(front)
    if info["name"] != SKILL.parent.name or not instructions.strip():
        raise Rejected("invalid_skill")
    return dict(name=info["name"], version=info["metadata"]["version"],
                sha256=sha256(content.encode()).hexdigest()), instructions


def _binding(ctx, db, subject, route, revision, operation, ref, content_hash, handler):
    authorize(ctx, "A2", operation, route)
    tool = ReadTool(name=operation, version="1", roles=("A2",), stages=("evidence_review",),
                    capability=operation, handler=handler)
    registry = ToolRegistry([tool])
    issue = Issue(issue_id=operation + "-" + subject, revision=revision, org_scope=ctx.org_scope,
                  route_id=route, subject_id=subject, stage="evidence_review",
                  evidence=(EvidenceRef(evidence_id=ref, content_hash=content_hash),),
                  options=(ActionOption(option_id=operation, tool=operation, evidence_refs=(ref,)),))
    option, = registry.choices(ctx, issue)
    proposal = ActionProposal(issue_id=issue.issue_id, revision=revision,
                              option_id=option.option_id, evidence_refs=option.evidence_refs)
    return Harness(db, registry), issue, proposal


def task_action(ctx, db, revision, task, operation="start", reply: ReviewReply | None = None):
    """Acknowledging the request never changes a source row or closes its evidence gaps."""
    def bundle(_):
        return ToolResult(status="needs_review", result_ref=task["evidence_hash"], gaps=task["gaps"])

    harness, issue, proposal = _binding(
        ctx, db, task["task_id"], task["route_id"], revision, "review_bundle",
        task["task_id"], digest(task), bundle)
    if operation == "start":
        return harness.start(ctx, issue, proposal)
    if operation == "status":
        return harness.status(ctx, issue, proposal)
    if operation == "resume" and reply is not None:
        return harness.resume(ctx, issue, proposal, reply)
    raise Rejected("invalid_review_operation")


def choose_action(model: BaseChatModel | None, instructions, unit):
    """Only the host can supply a trusted model. The packet contains no location or raw text."""
    if model is None:
        return "inspect_source", "deterministic"
    packet = dict(issue_id="Q1", revision=1, evidence_refs=["E1"], input_mode=unit["status"],
                  missing_components=unit["missing_components"], allowed=["inspect_source", "defer"])
    prompt = (instructions + "\n只输出四个字段 issue_id、revision、option_id、evidence_refs 的 JSON。"
              "选择 allowed 中的一个动作。只能原样引用给定问题和证据编号。")
    try:
        with tracing_context(enabled=False):
            reply = model.invoke([("system", prompt), ("human", json.dumps(packet))])
        proposal = ActionProposal.model_validate_json(reply.content)
    except ValidationError:
        return "defer", "invalid_proposal"
    except Exception:
        return "inspect_source", "model_unavailable"
    if (proposal.issue_id != "Q1" or proposal.revision != 1 or proposal.evidence_refs != ("E1",)
            or proposal.option_id not in packet["allowed"]):
        return "defer", "unauthorized_proposal"
    return proposal.option_id, "model"


def inspect(root, client, ctx, db, revision, unit, route, snapshot_id, skill_version, directory,
            *, model=None):
    """One H0 read, or explicit deferral. No commands are built from model arguments."""
    authorize(ctx, "A2", "inspect_source", unit["route_id"])
    if unit["status"] not in ACTIVE:
        return dict(phase="blocked", reason=unit["status"])
    current_skill, instructions = skill(root)
    if skill_version != current_skill:
        raise Rejected("stale_skill")
    if sha256(raw_path(root, unit["relative_path"]).read_bytes()).hexdigest() != unit["file_sha256"]:
        raise Rejected("source_hash_mismatch")
    action, reason = choose_action(model, instructions, unit)
    if action == "defer":
        return dict(phase="deferred", reason=reason, skill=current_skill)

    def investigate(call):
        try:
            check_s1(client)
            source = read_source(client, unit, snapshot_id)
            cells = verify_rows(root, [unit], [route], detail=True)["cells"][call.subject_id]
        except Rejected as error:
            if str(error) in ("time_unavailable", "quality_blocked"):
                return ToolResult(status=str(error), result_ref=unit["source_record_id"])
            return ToolResult(status="needs_review", result_ref=unit["source_record_id"],
                              gaps=(str(error),))
        detail = dict(**source, segment_id=call.subject_id, cells=cells,
                      missing_components=unit["missing_components"], inspection_date=unit["inspection_date"],
                      component_extents_verified=unit["component_extents_verified"],
                      forecast_limit=unit["forecast_limit"], file_sha256=unit["file_sha256"])
        # Persist the immutable result before its receipt. Replays verify the content hash.
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        content = json.dumps(detail, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        path = directory / (call.action_id + ".json")
        if path.exists() and path.read_text() != content:
            raise Rejected("lookup_conflict")
        if not path.exists():
            temp = path.with_suffix(".tmp")
            temp.write_text(content, encoding="utf-8")
            temp.replace(path)
        return ToolResult(status="ok", result_ref=digest(detail))

    harness, issue, proposal = _binding(
        ctx, db, unit["segment_id"], unit["route_id"], revision, action, unit["source_record_id"],
        digest([unit, snapshot_id, current_skill]), investigate)
    out = harness.start(ctx, issue, proposal)
    result = dict(phase=out.phase, selection=reason, skill=current_skill,
                  receipt=out.receipt.model_dump(mode="json"))
    if out.phase == "completed":
        path = directory / (out.receipt.action_id + ".json")
        detail = json.loads(path.read_text())
        if digest(detail) != out.receipt.result.result_ref:
            raise Rejected("lookup_conflict")
        result["verified_source"] = detail
    return result
