"""Host-bound A1–A4 subgraph. Each option permits one read of one registered route."""

import asyncio
from dataclasses import dataclass
from getpass import getuser
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from pavement_knowledge.agent.contracts import (
    ActionOption,
    ActionProposal,
    EvidenceRef,
    Issue,
    RunContext,
    ToolResult,
)
from pavement_knowledge.agent.tools import ReadTool, Rejected, ToolRegistry, digest

from ..model import Pause
from ..workspace import report
from . import SPECIALS, annual, diagnosis, evidence, investment, register

READS = {
    "inventory_check": evidence.inventory_check,
    "group_gaps": evidence.group_gaps,
    "trace_source": evidence.trace_source,
    "find_cases": evidence.find_cases,
    "lookup_rule": diagnosis.lookup_rule,
    "assess_need": diagnosis.assess_need,
    "check_counterevidence": diagnosis.check_counterevidence,
    "compare_methods": diagnosis.compare_methods,
    "check_cost": lambda w, r, u: investment.unit_finance(w, r, u, "check_cost"),
    "compare_options": lambda w, r, u: investment.unit_finance(w, r, u, "compare_options"),
    "rank_group": investment.rank_group,
    "check_register": register.register_slice,
    "compare_schedule": annual.schedule,
    "assemble_draft": annual.draft_slice,
    "review_needs": annual.need_slice,
}
ACTIONS = {
    **SPECIALS,
    "review_needs": ("A2", "核对需求覆盖", False),
    "intake": ("A1", "本机暂存预检", False),
    "register_edit": ("A4", "本机版本试验", False),
}
OWNERS = {"A1": "资料管理人", "A2": "路面专业工程师", "A3": "造价与计划工程师", "A4": "年度计划复核人"}
ANNUAL = ("inventory_check", "group_gaps", "review_needs", "rank_group", "assemble_draft")


@dataclass(frozen=True)
class Job:
    parent: str
    revision: int
    scope: tuple[str, ...]
    action: str
    role: str
    route: str
    ref: str = ""
    question: str = ""


def bind_job(ws, job, handler, proposal=None):
    original = ws.bound["ctx"]
    if (
        original.principal != getuser()
        or original.base_plan_version != ws.folder.name
        or not ws.current()
        or job.route not in job.scope
        or not set(job.scope) <= set(original.allowed_routes)
    ):
        raise Rejected("outside_scope")
    if job.action not in ACTIONS or ACTIONS[job.action][0] != job.role:
        raise Rejected("permission_denied")
    if job.ref and ws.units.get(job.ref, {}).get("route_id") != job.route:
        raise Rejected("outside_scope")
    if ACTIONS[job.action][2] and not job.ref:
        raise Rejected("missing_subject")
    cap = "client_read_" + job.action
    ctx = RunContext(
        **{
            **original.model_dump(),
            "allowed_routes": (job.route,),
            "role": job.role,
            "capabilities": (cap,),
            "time_mode": "retrospective",
            "scenario_id": "draft-" + ws.folder.name,
        }
    )
    ref = EvidenceRef(evidence_id="snapshot-" + ws.folder.name, content_hash=ws.snapshot_sha)
    option = ActionOption(option_id="option_1", tool=job.action, evidence_refs=(ref.evidence_id,))
    issue = Issue(
        issue_id=digest([job.parent, job.revision, job.action, job.route, job.ref, job.question]),
        revision=job.revision,
        org_scope=ctx.org_scope,
        route_id=job.route,
        subject_id=job.ref or job.route,
        stage="client_research",
        evidence=(ref,),
        options=(option,),
    )
    registry = ToolRegistry(
        [
            ReadTool(
                name=job.action,
                version="5.0",
                roles=(job.role,),
                stages=(issue.stage,),
                capability=cap,
                handler=handler,
            )
        ]
    )
    choices = registry.choices(ctx, issue)
    if choices != (option,):
        raise Rejected("denied")
    selected = proposal or ActionProposal(
        issue_id=issue.issue_id,
        revision=job.revision,
        option_id=option.option_id,
        evidence_refs=option.evidence_refs,
    )
    return registry.bind(ctx, issue, selected)


def execute_job(ws, job, read=None):
    data = {}

    def handler(call):
        if (
            call.subject_id != (job.ref or job.route)
            or call.route_id != job.route
            or call.fact_cutoff.isoformat() != ws.s["fact_cutoff"]
            or call.decision_date.isoformat() != ws.s["decision_date"]
        ):
            raise Rejected("stale_selection")
        data.update((read or READS[job.action])(ws, call.route_id, job.ref))
        if data.get("released") or data.get("tool", job.action) != job.action:
            raise Rejected("wrong_receipt")
        flags = sorted(set(data.get("signals", ())) - {"has_items", "has_candidate"})
        status = (
            "quality_blocked"
            if "isolated" in flags
            else "no_data"
            if "no_sample" in flags
            else "needs_review"
            if flags
            else "ok"
        )
        return ToolResult(status=status, result_ref=digest(data), gaps=tuple(flags))

    binding = bind_job(ws, job, handler)
    result = ToolResult.model_validate(binding.tool.handler(binding.call))
    receipt = {
        "investigation_id": binding.issue.issue_id,
        "parent_task": job.parent,
        "revision": job.revision,
        "role": job.role,
        "operation": job.action,
        "question": job.question or ACTIONS[job.action][1],
        "scope_ref": job.route,
        "subject": job.ref or job.route,
        "snapshot_ref": ws.snapshot_sha,
        "allowed_options": ["option_1"],
        "action_id": binding.call.action_id,
        "budget": {"reads": 1, "remote": 0},
        "stop_when": "one_receipt",
        "execution": "ok",
        "tool_result": result.model_dump(mode="json"),
        "decision": result.status,
        "evidence_refs": list(binding.call.evidence_refs),
        "gaps": list(result.gaps),
        "supported": [result.result_ref],
        "counterevidence": [
            x
            for x in result.gaps
            if x in ("isolated", "pending_reference", "case_reference_only", "has_safety", "ranking_pending")
        ],
        "changes_if_resolved": {
            "A1": ["资料可用范围"],
            "A2": ["需求去向", "工法条件"],
            "A3": ["费用与排序"],
            "A4": ["建议计划"],
        }[job.role],
        "next_owner": OWNERS[job.role] if result.gaps else None,
    }
    return data, receipt


def merge_findings(receipts):
    """Same input and question cannot become stronger through duplicate reads."""
    grouped = {}
    for item in receipts:
        key = (
            item["snapshot_ref"],
            item["scope_ref"],
            item["subject"],
            item["operation"],
            tuple(sorted(item["evidence_refs"])),
        )
        bucket = grouped.setdefault(key, {})
        evidence = tuple(tuple(sorted(item[k])) for k in ("supported", "counterevidence", "gaps"))
        bucket.setdefault((item["decision"], evidence), item)
    return [dict(v, conflict=len(bucket) > 1) for bucket in grouped.values() for v in bucket.values()]


class State(TypedDict, total=False):
    jobs: list
    outcomes: list


async def investigate(ws, catalog, action, route, ref, parent, revision, *, question="", parallel=True):
    scope = tuple(ws.scope(route))
    if action not in SPECIALS:
        raise Rejected("unknown_option")
    unit = SPECIALS[action][2]
    if unit:
        if not ref or ws.units.get(ref, {}).get("route_id") not in scope:
            raise Rejected("outside_scope")
        routes = [ws.units[ref]["route_id"]]
    else:
        routes = list(scope)
    actions = ANNUAL if action == "assemble_draft" else (action,)
    guidance = {role: catalog.guidance(role) for role in {ACTIONS[k][0] for k in actions}}
    if not all(guidance.values()):
        raise Pause("专业作业资料校验未通过，仍可在基础工具中核对已登记资料。")

    def plan(_):
        return {
            "jobs": [
                Job(parent, revision, scope, k, ACTIONS[k][0], rid, ref if unit else "", question)
                for rid in routes
                for k in actions
            ]
        }

    async def collect(state):
        # These jobs have no tools for changing state and cannot delegate further.
        capacity = asyncio.Semaphore(4 if parallel else 1)

        async def one(job):
            async with capacity:
                try:
                    data, receipt = await asyncio.to_thread(execute_job, ws, job)
                    receipt["skill"] = {k: guidance[job.role][k] for k in ("name", "sha", "version")}
                    return data, receipt
                except Exception:  # noqa: BLE001 - never send raw tool failures to a model
                    return None, {
                        "execution": "failed",
                        "scope_ref": job.route,
                        "operation": job.action,
                        "role": job.role,
                        "decision": "unavailable",
                        "next_owner": OWNERS[job.role],
                    }

        return {"outcomes": await asyncio.gather(*(one(j) for j in state["jobs"]))}

    try:
        graph = StateGraph(State)
        graph.add_node("bind_scope", plan)
        graph.add_node("read_authorized_slices", collect)
        graph.add_edge(START, "bind_scope")
        graph.add_edge("bind_scope", "read_authorized_slices")
        graph.add_edge("read_authorized_slices", END)
        runner = graph.compile(checkpointer=False)
    except (RuntimeError, ValueError, ImportError):
        # Only fall back before any job was dispatched. Never retry a started graph.
        runner = None
        parallel = False
    state = await runner.ainvoke({"jobs": []}) if runner else await collect(plan({}))
    packets = {rid: {} for rid in routes}
    ok = []
    failed = []
    for data, receipt in state["outcomes"]:
        if data is None:
            failed.append(receipt)
        else:
            packets[receipt["scope_ref"]][receipt["operation"]] = data
            ok.append(receipt)
    receipts = merge_findings(ok)
    if failed or any(r["conflict"] for r in receipts):
        # A partial read must never be promoted to a network total.
        entries = [
            (ws.label(rid), ACTIONS[k][1], "已取证" if k in parts else "读取失败，待复核")
            for rid, parts in packets.items()
            for k in actions
        ]
        result = report(
            action,
            "专业调查 · 部分资料未核实",
            "未能核齐全部范围，已保留成功分支，不汇总为全网结论。",
            ["管养路段", "调查", "执行结果"],
            [{"cells": list(e)} for e in entries],
            note="可缩小范围读取已核资料。工具失败不能解释为无养护需求。",
            signals=["partial_investigation"],
        )
        result["partial_evidence"] = [
            {"route": rid, "tool": k, "result": v}
            for rid, parts in packets.items()
            for k, v in parts.items()
            if k != "assemble_draft"
        ]
    elif action == "assemble_draft":
        result = annual.assemble(ws, route, packets)
    elif action == "check_register":
        records = {k: v for parts in packets.values() for k, v in parts[action]["register"].items()}
        result = register.render_register(ws, route, records, revision)
    else:
        results = [packet[action] for packet in packets.values()]
        result = results[0].copy()
        if len(results) > 1:
            result["rows"] = [row for part in results for row in part["rows"]]
            result["sources"] = list(dict.fromkeys(x for part in results for x in part["sources"]))
            result["signals"] = sorted({x for part in results for x in part["signals"]})
            result["answer"] = " ".join(part["answer"] for part in results)
            if action == "inventory_check":
                keys = ("grid", *evidence.STATUS_ORDER)
                counts = {k: sum(int(r["cells"][i]) for r in result["rows"]) for i, k in enumerate(keys, 1)}
                result["coverage"] = {
                    "grid": counts.pop("grid"),
                    "counts": counts,
                    "membership": digest([p["coverage"]["membership"] for p in results]),
                }
                result["answer"] = (
                    f"{ws.label(route)}核对 {result['coverage']['grid']:,} 个主网格。五项齐备 {counts['full_5']:,} 个，"
                    f"仅 PCI {counts['pci_fallback']:,} 个，隔离 {counts['quality_blocked']:,} 个，其他路面 {counts['other_pavement']:,} 个。"
                )
    if runner is None:
        result["note"] = "专业子图未能启动，已按原权限串行核查。" + result["note"]
    return {
        **result,
        "investigations": receipts + failed,
        "professional": {
            "verified": len(receipts),
            "failed": len(failed),
            "roles": sorted(guidance),
            "routes": len(routes),
            "action": action,
        },
    }


def local_review(ws, catalog, cmd, route, parent, revision, prior_table, prior_hashes):
    """Local-only commands require a bound route receipt before processing the private input."""
    from .intake import preflight

    scope = tuple(ws.scope(route))
    role = ACTIONS[cmd.action][0]
    guide = catalog.guidance(role)
    if not guide:
        raise Pause("专业作业说明未通过校验，未处理本地材料。")
    receipts = []
    try:
        for rid in scope:
            job = Job(parent, revision, scope, cmd.action, role, rid)

            def check(w, route_id, ref):
                if cmd.intake:
                    return {
                        "baseline": evidence.inventory_check(w, route_id, ref)["coverage"],
                        "signals": ["staged_only"],
                    }
                return register.register_slice(w, route_id, ref)

            _, receipt = execute_job(ws, job, check)
            receipt["skill"] = {k: guide[k] for k in ("name", "sha", "version")}
            receipts.append(receipt)
    except Rejected as exc:
        raise Pause("本次材料的范围或底册未通过授权核对，未处理。") from exc
    if cmd.intake:
        result = preflight(ws, route, cmd.intake, prior_hashes)
    else:
        result = register.preview_change(ws, route, prior_table, cmd.register_edit, revision)
    result.update(
        investigations=receipts,
        professional={
            "verified": len(receipts),
            "failed": 0,
            "roles": [role],
            "routes": len(scope),
            "action": cmd.action,
        },
    )
    return result
