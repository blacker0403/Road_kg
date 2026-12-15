"""Replay sealed conversations against the original V4 graph and the V5 graph."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from time import perf_counter
from unittest.mock import Mock, patch

import httpx
import numpy as np

from pavement_knowledge.agent_v4 import MOUNT, tracing
from pavement_knowledge.agent_v4.llm_client import DeepSeekClient, LLMBudgetExceeded, compact_receipt
from pavement_knowledge.agent_v4.orchestrator import AgentV4
from pavement_knowledge.agent_v4.planner import ARCHIVE, FACTS, SEARCH, SMAA, offline_plan
from pavement_knowledge.agent_v4.session_state import SessionStateV4, TurnV4
from pavement_knowledge.agent_v4.verifier import OOD, has_ood
from pavement_knowledge.agent_v5 import CONFIG, EMPTY, ROAD, ROOT, WORKSPACE, tracing_v5
from pavement_knowledge.agent_v5.llm_client_v5 import DeepSeekClientV5, LLMUsageLedgerV5, sanitize_message
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.verifier_v5 import verify_answer
from pavement_knowledge.config import load_llm_settings
from scripts.agent_v5 import run_v4_baseline as baseline

PROBE = "live_probe_ledger.sqlite3"
MAX_PROBE = 50
exchange = ContextVar("evaluation_exchange")


def output_dir(path):
    declared = Path(os.path.abspath(Path(path).expanduser()))
    resolved = declared.resolve()
    for folder in (declared, resolved):
        parts = [s.casefold() for s in folder.parts]
        if any(a == "databases" and b in {"agent_v4", "agent_v5"} for a, b in zip(parts, parts[1:])):
            raise ValueError("不能使用 Agent 数据库目录。")
        if folder.is_relative_to(ROOT) and (not folder.is_relative_to(WORKSPACE["results"])
                or folder == WORKSPACE["results"] or folder.is_relative_to(baseline.OUT)):
            raise ValueError("仓库内的评测须使用 results/research/agent_v5 下的独立批次。")
    if declared.is_symlink() or declared.is_relative_to(ROOT) and declared != resolved:
        raise ValueError("评测目录不能是链接。")
    return resolved


class LiveProbeLedger(LLMUsageLedgerV5):
    """One non-resettable batch cap shared across agents, restarts and concurrent channels."""

    def __init__(self, folder, max_calls):
        self.path = output_dir(folder) / PROBE
        self.denied = set()
        self.lock = Lock()
        if type(max_calls) is not int or not 1 <= max_calls <= MAX_PROBE:
            raise ValueError("探针额度应为 1–50 次。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if any(self.path.parent.glob(PROBE + "*")):
            raise ValueError("已有探针账本，请使用独立批次目录。")
        self.path.touch(mode=0o600, exist_ok=False)
        self._initialize(max_calls, MAX_PROBE)

    def reserve(self, purpose, model, session_id, turn_idx):
        try:
            return super().reserve(purpose, model, session_id, turn_idx)
        except LLMBudgetExceeded:
            # Graph workers copy context variables. Record the denial against the
            # actual conversation so a concurrent successful turn is not penalized.
            with self.lock:
                self.denied.add((session_id, turn_idx))
            raise


class ProbeTransport(httpx.BaseTransport):
    """Check short dialogue continuity at the outgoing boundary. Never log payloads."""

    def handle_request(self, request):
        _, _, _, calls = exchange.get()
        if not calls:
            card = json.loads(json.loads(request.content)["messages"][1]["content"])
            calls.append(({k: card[k] for k in ("previous_dialogue", "dialogue_window") if k in card}, {}))
        with httpx.HTTPTransport(trust_env=False) as transport:
            response = transport.handle_request(request)
            response.read()
            return response


def _proposal(card, agent, before, stimulus):
    """Reconstruct only the scope and references visible in this particular request."""
    text = card["message"]
    explain = any(word in text for word in ("为何", "为什么", "原因", "追溯", "溯源"))
    if receipts := card["receipts"]:
        if explain and all(r["tool"] != FACTS for r in receipts):
            for r in receipts:
                if rows := r["result"].get("rapid_decay") or r["result"].get("rankings"):
                    return {"actions": [{"tool": FACTS, "params": {"segment_id": rows[0]["segment_id"]}}]}
        return {"actions": []}
    if "proposal" in stimulus:
        return stimulus["proposal"]
    if stimulus.get("if_missing_dialogue") and not (card.get("dialogue_window") or card.get("previous_dialogue")):
        return {"actions": [{"tool": stimulus["if_missing_dialogue"], "params": {"query": card["message"]}}]}
    # Use the same deterministic parameter parser for both schemas. A recent leader
    # can only be followed if the request actually carries that reference.
    leader = card.get("referents", {}).get("last_leading_segment")
    if leader and explain:
        return {"actions": [{"tool": FACTS, "params": {"segment_id": leader}}]}
    if "决策" in text and "模式" in text:
        return {"actions": [{"tool": SEARCH, "params": {"query": text}}]}
    scope = card.get("engineering_state", card)
    meta = agent.manager.get_project(before.project_id)
    engine = SessionStateV4(session_id="mock", project_id=meta.project_id, input_data_version=meta.data_version,
                            latest_plan_id=scope.get("latest_plan_id"), previous_plan_id=scope.get("previous_plan_id"),
                            **(scope["constraints"] if "engineering_state" in card else scope["context"]))
    turn = TurnV4(session_id="mock", project_id=engine.project_id, message=text, turn_idx=1)
    try:
        plan = offline_plan(engine, meta, turn, agent.manager)
    except ValueError:
        return {"actions": [{"tool": FACTS, "params": {"route_id": "OUT_OF_SCOPE"}}]}
    result = plan.model_dump(mode="json")
    if "engineering_state" in card and explain and any(a.tool in (ARCHIVE, SMAA) for a in plan.actions):
        result["needs_followup"] = True
    return result


def mock_http(request):
    agent, before, stimulus, calls = exchange.get()
    card = json.loads(json.loads(request.content)["messages"][1]["content"])
    v5 = isinstance(agent, AgentV5)
    if "tools" in card:
        reply = _proposal(card, agent, before, stimulus)
        if v5:
            intent = reply.get("intent", "analysis")
            if reply["actions"]:
                reply = dict(action_kind="execute_tools", route_kind=intent, actions=reply["actions"],
                             needs_followup=reply.get("needs_followup", False))
            else:
                reply = dict(action_kind="direct_reply", route_kind=intent,
                             direct_answer="可以先核对讨论对象和现有检测依据，再说明适用边界。")
    elif "fragment" in card:
        reply = {"answer": "请按本轮记录核对，未获支持的推断已移除 [E1]。"}
    elif "draft" in stimulus:
        reply = {"answer": stimulus["draft"]} if v5 else baseline.draft(stimulus, card["receipts"])
    elif v5 and card["receipts"] and "layer_counts" in card["receipts"][0]["result"]:
        reply = {"answer": "回执中的单元数量为 {{0}}。", "claims": [
            dict(receipt_id="E1", result_path="layer_counts.units", label="单元数量")]}
    else:
        reply = {"answer": "请结合本轮回执核对适用范围 [E1]。" if card["receipts"] else "请说明需要核对的养护问题。"}
    calls.append((card, reply))
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}]})


@contextmanager
def _isolation(folder, projects, live):
    with ExitStack() as stack:
        if not live:
            stack.enter_context(patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("network")))
        if ROAD not in projects:
            stack.enter_context(patch.dict(MOUNT, {k: folder/"unmounted"/k for k in MOUNT}))
            stack.enter_context(patch("duckdb.connect", side_effect=AssertionError("foreign DuckDB access")))
        for project in sorted(projects - {EMPTY, ROAD}):
            baseline.prepare_project(folder, project)
        yield


def _agent(folder, version, args, ledger):
    v5 = version == "v5"
    live = args.mode == "live-probe"
    spec = CONFIG["profiles"][args.profile]
    kwargs = dict(root=ROOT if live else folder, mode="offline" if args.mode == "offline" else "live",
                  ledger_path=ledger.path if ledger else folder/"mock_usage.sqlite3", ledger=ledger,
                  transport=ProbeTransport() if live else httpx.MockTransport(mock_http))
    client = DeepSeekClientV5(**kwargs, profile=args.profile) if v5 else DeepSeekClient(**kwargs)
    if args.mode != "offline":
        client.settings.update(spec)
        if not live:
            client.settings.update(api_key="fixture", base_url="https://mock.invalid")
    if v5:
        return AgentV5(db_dir=folder, client=client, enable_tracing=args.trace_langsmith,
                       trace_tags=("live-probe", *args.tags))
    agent = AgentV4(db_dir=folder, client=client)
    if args.trace_langsmith:
        agent.tracer = tracing.open_tracer()
        if agent.tracer:
            agent.tracer["tags"] = ["agent-v4", "live-probe", *args.tags]
    else:
        # Capture original V4 draft rejections and stage times in memory only.
        agent.tracer = dict(ls_client=Mock(), project_name="f53-in-memory")
    return agent


def _probe(agent, spec, turn, after):
    """Challenge the verifier separately from the model, even in a pure local run."""
    if not turn.receipts:
        return False, None
    sample = spec["mock"]
    if isinstance(agent, AgentV4):
        codes = baseline.bound_draft(sample, turn, after, agent.manager.get_project(after.project_id))
    else:
        candidate = baseline.draft(sample, [compact_receipt(r) for r in turn.receipts])
        answer = candidate["answer"]
        if any(has_ood(r.result) for r in turn.receipts):
            answer += "\n" + OOD
        check = verify_answer(answer, turn.receipts, candidate.get("claims", []), active_plan_id=after.latest_plan_id,
                              project_id=after.project_id, plan_registry=after.plan_registry)
        codes = tracing_v5.rejection_codes(check.errors)
    expected = spec["expect"]["reject"]
    ok = set(expected) <= set(codes) if expected else not codes
    return ok, codes


def _checks(agent, before, after, spec, turn, calls, trace, args):
    special = {"identity", "identity_context", "isolated", "draft", "scope_rejected"}
    expect = spec["expect"]
    shared = expect | {"checks": [k for k in expect["checks"] if k not in special]}
    tested, _ = baseline.checks_for_turn(agent, turn, before, after, spec | {"expect": shared}, calls, trace)
    probe = None
    for name in special.intersection(expect["checks"]):
        if name == "identity":
            profile = CONFIG["profiles"][args.profile]
            tokens = ["本地模式"] if args.mode == "offline" else [profile["model"], profile.get("reasoning_effort")]
            ok = not turn.llm_usage and all(token in turn.answer for token in tokens if token)
        elif name == "identity_context":
            sent = bool(calls) or args.mode == "offline"
            if isinstance(agent, AgentV5):
                last = before.memory.dialogue_window[-1]
                ok = sent and last.confidence == "configured" and (not calls or
                    calls[0][0].get("dialogue_window", [])[-1:] == [last.model_dump(mode="json")])
            else:
                ok = sent and bool(before.messages and before.messages[-1].get("dialogue_model")) and (not calls or
                    calls[0][0].get("previous_dialogue", {}).get("assistant") == before.messages[-1]["content"])
        elif name == "isolated":
            sid = expect["params"]["segment_id"]
            history = agent.get_session_history(turn.session_id)
            units = [u["segment_id"] for r in turn.receipts for u in r.result.get("units", [])]
            ok = after.segment_ids == units == [sid] and len(history) == 1 and history[0].message == spec["message"]
        elif name == "scope_rejected":
            ok = not turn.tool_calls and (getattr(turn, "stop_reason", "") == "invalid_parameters"
                                         or any("找不到" in s for s in turn.diagnostics))
        elif name == "draft":
            tested["verifier_probe"], probe = _probe(agent, spec, turn, after)
            if args.mode != "mock" or not any(q["purpose"] == "synthesize" for q in turn.llm_usage):
                continue
            draft = spec["mock"]["draft"]
            rejected = getattr(turn, "draft_rejections", trace.get("draft_rejections", []))
            ok = (any(reply.get("answer") == draft for card, reply in calls if "fragment" not in card)
                  and bool(rejected) == bool(expect["reject"]) and (draft in turn.answer) == (not expect["reject"]))
        tested[name] = bool(ok)
    return tested, probe


def _observe(agent, sid, spec, args, barrier=None):
    v5 = isinstance(agent, AgentV5)
    before = agent.session_snapshot(sid) if v5 else baseline.session_state(agent, sid)
    calls, trace, times = [], {}, defaultdict(float)
    token = exchange.set((agent, before, spec.get("mock", {}), calls))
    if barrier:
        barrier.wait(timeout=30)
    started = perf_counter()
    remote = agent.tracer["ls_client"] if not v5 and not args.trace_langsmith else None
    start = len(remote.update_run.call_args_list) if remote else 0
    try:
        with ExitStack() as stack:
            if fault := spec.get("fault_tool"):
                execute = agent.registry.execute

                def fail_one(name, params):
                    if name == fault:
                        raise RuntimeError("fixture")
                    return execute(name, params)

                stack.enter_context(patch.object(agent.registry, "execute", fail_one))
            turn = agent.chat(spec["message"], session_id=sid, project_id=spec.get("project_id"))
    except ValueError as exc:
        if "different project" not in str(exc) or "project_rejected" not in spec["expect"]["checks"]:
            raise
        unchanged = before == agent.get_session(sid)
        return dict(status="pass" if unchanged else "fail", checks={"project_rejected": True, "preserve": unchanged},
                    source="project_rejected", tools=[], receipts=[], requests=[], draft_status="not_requested",
                    latency_ms=round((perf_counter()-started)*1000, 3), stage_latencies_ms={})
    finally:
        exchange.reset(token)
    latency = (perf_counter()-started)*1000
    after = agent.get_session(sid)
    if remote:
        events = [c.kwargs for c in remote.update_run.call_args_list[start:]]
        thread = sha256(sid.encode()).hexdigest()
        root, = [e for e in events if not e["parent_run_id"] and e["extra"]["metadata"]["thread_id"] == thread]
        trace = root["outputs"]
        for e in events:
            if e["trace_id"] == root["trace_id"] and e["parent_run_id"] == root["run_id"]:
                times[e["name"]] += 1000*(e["end_time"]-e["start_time"]).total_seconds()
    if args.mode == "mock" and len(calls) != len(turn.llm_usage):
        raise RuntimeError("模拟请求与账本记录不一致。")
    if args.mode == "offline" and turn.llm_usage:
        raise RuntimeError("离线运行出现了模型请求。")
    checks, probe = _checks(agent, before, after, spec, turn, calls, trace, args)
    review = spec["expect"].get("review")
    status = "fail" if not all(checks.values()) else "pending_human_review" if review else "pass"
    if args.mode == "live-probe" and (sid, turn.turn_idx) in agent.client.ledger.denied:
        status = "incomplete_budget"
    requests = [{k: r.get(k) for k in ("seq", "purpose", "outcome", "model", "prompt_tokens", "completion_tokens",
                                      "total_tokens", "latency_ms")} for r in turn.llm_usage]
    if args.mode == "mock":
        for req, (_, reply) in zip(requests, calls):
            req["proposed_tools"] = [a["tool"] for a in reply.get("actions", ())]
    fallback = any(q["purpose"] == "synthesize" or q["outcome"] != "ok" for q in requests)
    source = "model_raw" if turn.llm_mode == "live" else "local_fallback" if fallback else "local_direct"
    rejected = trace.get("draft_rejections", [])
    if not v5 and not remote and source == "local_fallback" and any(
            q["purpose"] == "synthesize" and q["outcome"] == "ok" for q in requests):
        rejected = tracing.rejection_codes(turn.diagnostics)
    draft = ("accepted_raw" if turn.llm_mode == "live" else "fallback_after_reject" if rejected else
             "failed" if any(q["purpose"] == "synthesize" for q in requests) else "not_requested")
    row = dict(status=status, checks=checks, verified=turn.verification.ok, intent=turn.intent,
               tools=[a.tool for a in turn.tool_calls], tool_rounds=turn.tool_rounds,
               receipts=[dict(id=r.receipt_id, tool=r.tool_name, mode=r.execution_mode) for r in turn.receipts],
               requests=requests, source=getattr(turn, "final_source", source),
               draft_status=getattr(turn, "draft_status", draft),
               draft_rejections=getattr(turn, "draft_rejections", rejected),
               repair_outcome=getattr(turn, "repair_outcome", "not_needed"),
               stop_reason=getattr(turn, "stop_reason", None), evidence_status=getattr(turn, "evidence_status", None),
               proposal_vs_actual_diff=getattr(turn, "proposal_vs_actual_diff", []), verifier_probe=probe,
               latency_ms=round(latency, 3), stage_latencies_ms=getattr(turn, "stage_latencies_ms", dict(times)),
               latest_plan_id=turn.latest_plan_id, reused=turn.reused, invalidated=turn.invalidated)
    if v5:
        row.update(proposed_route=turn.proposed_route, route_kind=turn.route_kind,
                   direct_answer_outcome=turn.direct_answer_outcome, direct_answer_reason=turn.direct_answer_reason,
                   capability_topics=turn.capability_topics, local_fact_topics=turn.local_fact_topics)
        if args.mode == "mock" and calls and calls[0][1].get("action_kind") == "direct_reply":
            # Compare against the actual mock response, independently of the runtime's source label.
            row["mock_direct_retained"] = calls[0][1]["direct_answer"] in turn.answer
    if expected := spec["expect"].get("params"):
        receipt = next((r for r in turn.receipts if r.tool_name == spec["expect"]["tools"][0]), None)
        row["parameters"] = dict(expected=expected, observed={k: receipt.params.get(k) for k in expected} if receipt else None)
    if review:
        row.update(review_status="pending_human_review", review=review, review_answer=turn.answer)
    return row


def run_case(case, version, args, folder, ledger):
    project = case["project_id"]
    projects = {project, *(s.get("project_id", project) for s in case["turns"])}
    with _isolation(folder, projects, ledger is not None), ExitStack() as stack:
        sessions = {}
        plans = case.get("setup", {}).get("plans", [])
        if plans and version == "v4":
            sessions["main"] = baseline.setup_plans(folder, project, plans)
        agent = stack.enter_context(closing(_agent(folder, version, args, ledger)))
        if plans and version == "v5":
            sessions["main"] = agent.create_session(project)
            for edits in plans:
                receipt = agent.solve_portfolio(project, edits, session_id=sessions["main"])
                if not receipt.result.get("plan_id"):
                    raise RuntimeError("试排未生成初始方案。")
        jobs = []
        for spec in case["turns"]:
            channel = spec.get("channel", "main")
            if channel not in sessions:
                sessions[channel] = agent.create_session(spec.get("project_id", project))
            jobs.append((sessions[channel], spec))
        rows = []
        if case.get("concurrent"):
            barrier = Barrier(len(jobs))
            with ThreadPoolExecutor(len(jobs)) as pool:
                futures = [pool.submit(_observe, agent, sid, spec, args, barrier) for sid, spec in jobs]
                rows = [f.result() for f in futures]
        else:
            for sid, spec in jobs:
                if ledger and ledger.calls >= ledger.max_calls:
                    break
                if spec.get("restart"):
                    stack.close()
                    agent = stack.enter_context(closing(_agent(folder, version, args, ledger)))
                rows.append(_observe(agent, sid, spec, args))
        for i, (row, (_, spec)) in enumerate(zip(rows, jobs), 1):
            row.update(turn=i, message=spec["message"], required_tools=spec["expect"]["tools"],
                       optional_tools=spec["expect"].get("optional_tools", []))
        if args.mode == "mock" and sum(len(r["requests"]) for r in rows) != (agent.client.ledger.calls if agent.client.ledger else 0):
            raise RuntimeError("场景请求与模拟账本不一致。")
    status = ("incomplete_budget" if len(rows) < len(jobs) else
              next(s for s in ("incomplete_budget", "fail", "pending_human_review", "pass") if any(r["status"] == s for r in rows)))
    return dict(agent=version, mode=args.mode, profile="offline" if args.mode == "offline" else args.profile,
                scenario_id=case["scenario_id"], split=case["split"], group=case["group"],
                matrix_rows=case["matrix_rows"], status=status, planned_turns=len(jobs), turns=rows)


def _percentiles(values):
    return {f"p{p}": round(float(np.percentile(values, p)), 3) if values else None for p in (50, 95)}


def summarize(cases):
    turns = [t for c in cases for t in c["turns"]]
    calls = [q for t in turns for q in t["requests"]]
    # Keep F5.0 denominators for direct comparison. Incomplete live probes never count as passes.
    compatible = [c | {"status": "pending_review" if c["status"] == "pending_human_review" else c["status"]}
                  for c in cases]
    summary = baseline.summarize(compatible)
    summary["pending_human_review"] = summary.pop("pending_review")
    summary["incomplete_budget"] = sum(c["status"] == "incomplete_budget" for c in cases)
    summary["turns_pending_human_review"] = sum("review_status" in t for t in turns)
    for key in ("by_split", "by_matrix"):
        for group, counts in summary[key].items():
            counts["pending_human_review"] = counts.pop("pending_review")
            subset = [c for c in cases if (c["split"] == group if key == "by_split" else
                                          baseline.MATRIX.index(group)+1 in c["matrix_rows"])]
            counts["incomplete_budget"] = sum(c["status"] == "incomplete_budget" for c in subset)
    summary["repeated_planning_calls"] = sum(max(0, sum(
        q["purpose"] in {"plan_turn", "decide_turn"} for q in t["requests"])-1) for t in turns)
    requested = [t for t in turns if t["requests"]]
    drafts = [t for t in requested if any(r["purpose"] == "synthesize" for r in t["requests"])]
    for name, source in (("original_draft_accepted", "model_raw"), ("repaired_draft_accepted", "model_repaired"),
                         ("partial_draft", "model_partial")):
        summary["rates"][name] = baseline.ratio(sum(t["source"] == source for t in drafts), len(drafts))
    summary["rates"]["full_fallback"] = baseline.ratio(sum(t["source"] == "local_fallback" for t in requested),
                                                       len(requested))
    direct = [t for t in turns if t.get("direct_answer_outcome") not in (None, "not_requested")]
    summary["direct_answer_outcomes"] = dict(Counter(t["direct_answer_outcome"] for t in direct))
    summary["rates"]["direct_answer_retained"] = baseline.ratio(
        sum(t["direct_answer_outcome"] in {"preserved", "supplemented"} for t in direct), len(direct))
    summary["rates"]["direct_answer_overridden"] = baseline.ratio(
        sum(t["direct_answer_outcome"] == "overridden" for t in direct), len(direct))
    observed = [t for t in turns if "mock_direct_retained" in t]
    summary["rates"]["unexplained_mock_replacement"] = baseline.ratio(sum(
        not t["mock_direct_retained"] and t["direct_answer_reason"] in {"none", "runtime_facts"}
        for t in observed), len(observed))
    topics = [(topic, t) for t in turns for topic in t.get("capability_topics", [])]
    summary["rates"]["local_fact_coverage"] = baseline.ratio(
        sum(topic in t["local_fact_topics"] for topic, t in topics), len(topics))
    for check, key in (("verifier_probe", "verifier_probe_accuracy"), ("draft", "mock_draft_accuracy")):
        observed = [t["checks"][check] for t in turns if check in t["checks"]]
        summary["rates"][key] = baseline.ratio(sum(observed), len(observed))
    summary["repaired_drafts"] = sum(t["source"] == "model_repaired" for t in drafts)
    summary["repair_outcomes"] = dict(Counter(t["repair_outcome"] for t in turns if "repair_outcome" in t))
    summary["token_usage"] = {key: sum(q[key] for q in calls) if all(q[key] is not None for q in calls) else None
                              for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    summary["calls_with_token_usage"] = sum(q["total_tokens"] is not None for q in calls)
    summary["real_calls"] = len(calls) if cases[0]["mode"] == "live-probe" else 0
    summary["mock_calls"] = len(calls) if cases[0]["mode"] == "mock" else 0
    summary["outcomes"] = dict(Counter(q["outcome"] for q in calls))
    stages = defaultdict(list)
    for t in turns:
        for stage, elapsed in t["stage_latencies_ms"].items():
            stages[stage].append(elapsed)
    summary["stage_latency_ms"] = {stage: _percentiles(values) for stage, values in stages.items()}
    return summary


def _report(report, cases):
    title = {"offline": "本地离线", "mock": "模拟 HTTP", "live-probe": "受限在线探针"}[report["mode"]]
    lines = [f"# F5.3　V4 / V5 对照 · {title}", "", f"本批使用 `{report['profile']}` 配置，随机种子 42。"
             f"实际外部模型请求 {report['real_calls']} 次。模拟结果只用于检查编排与核验，不能推断在线质量。",
             "", "| 版本 | 通过 / 场景 | 失败 | 待人工复核 | 额度中断 | 轮次 | 请求 | 总 token | P50 / P95 (ms) |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for agent, s in report["agents"].items():
        tokens = s["token_usage"]["total_tokens"]
        lines.append(f"| {agent} | {s['pass']} / {s['scenarios']} | {s['fail']} | {s['pending_human_review']} | "
                     f"{s['incomplete_budget']} | {s['turns']} | {s['calls']} | {tokens if tokens is not None else '未提供'} | "
                     f"{s['latency_ms']['p50']} / {s['latency_ms']['p95']} |")
    lines += ["", "整题须满足全部必要轮次。开放问答保留独立评分要求，未评不计通过。"
              "无关调用按明确无需工具的轮次计，漏调按缺任一必要工具的轮次计，参数按冻结参数检查轮次计。"
              "原稿、修复和部分采纳以发起成稿的轮次为分母，完整回退以发起模型请求的轮次为分母。"
              "独立核验探针按指定的对抗样本计分。模拟草稿仅统计实际发起成稿的探针轮次，本地直接呈现证据的轮次不计入该分母。"
              "直答保留和替换以模型实际提出的直答为分母，保留含补充，核验拒绝单列。"
              "模拟传输另逐字检查原答是否消失且没有记录核验拒绝或替换理由。"
              "本地资料覆盖按识别出的能力子问题计数。回答是否切题、替换是否必要仍需人工复核。"
              "未返回用量的请求不估算 token。端到端耗时含检查点写入，不含场景准备和判分。", ""]
    if report["mode"] == "live-probe":
        lines += [f"探针批次的调用上限为 {report['max_calls']} 次。完成率分母包含已开始但被额度中断的场景。"
                  "未开始的场景不纳入分母，不能将不同覆盖范围的总分直接比较。", ""]
        for name, skipped in report["not_started"].items():
            lines.append(f"- {name.upper()} 未开始 {len(skipped)} 题" + ("（" + "、".join(skipped) + "）" if skipped else ""))
        lines.append("")
    if report["mode"] == "mock":
        lines += ["模拟传输共用本地参数解析器，按各自契约返回工具提议、对话或草稿。"
                  "另注入冻结的缺上下文、错误操作和对抗草稿。未把评分要求用于路由。", ""]
    for agent, s in report["agents"].items():
        lines += [f"## {agent.upper()} 指标", "", "| 指标 | 分子 / 分母 | 比率 |", "|---|---:|---:|"]
        for key, val in s["rates"].items():
            value = "不适用" if val["rate"] is None else f"{val['rate']:.2%}"
            lines.append(f"| {key} | {val['numerator']} / {val['denominator']} | {value} |")
        lines += ["", f"成稿状态 `{json.dumps(s['drafts'])}`。额外规划 {s['repeated_planning_calls']} 次。"
                  f"另有 {s['turns_pending_human_review']} 轮开放回答待人工复核，包含客观检查失败的题目。", "",
                  "| 分组 | 通过 | 失败 | 待评 | 额度中断 |", "|---|---:|---:|---:|---:|"]
        for name, group in (s["by_split"] | s["by_matrix"]).items():
            lines.append(f"| {name} | {group['pass']} | {group['fail']} | {group['pending_human_review']} | "
                         f"{group['incomplete_budget']} |")
        lines.append("")
    lines += ["## 逐题核对", "", "| 场景 | 版本 | 结果 | 失败轮次与检查项 |", "|---|---|---|---|"]
    for case in cases:
        reasons = [f"{t['turn']}·{k}" for t in case["turns"] for k, ok in t["checks"].items() if not ok]
        for t in case["turns"]:
            if t["checks"].get("draft") is False and t.get("draft_rejections"):
                reasons.append("草稿拒绝 " + ", ".join(t["draft_rejections"]))
        lines.append(f"| {case['scenario_id']} | {case['agent']} | {case['status']} | {'、'.join(reasons) or '—'} |")
    return "\n".join(lines)+"\n"


def _write_summary(folder, args, cases, ledger, suite):
    groups = {a: [c for c in cases if c["agent"] == a] for a in args.agents}
    agents = {a: summarize(rows) for a, rows in groups.items() if rows}
    ids = [c["scenario_id"] for c in suite]
    skipped = {a: sorted(set(ids).difference(r["scenario_id"] for r in rows)) for a, rows in groups.items()}
    report = dict(mode=args.mode, profile="offline" if args.mode == "offline" else args.profile,
                  seed=42, split=args.split, suite_sha256={c["split"]: baseline.SEALS[c["split"]] for c in suite},
                  agents=agents, scenarios=ids,
                  not_started=skipped,
                  real_calls=ledger.calls if ledger else 0, max_calls=ledger.max_calls if ledger else 0,
                  trace_requested=args.trace_langsmith)
    if ledger:
        reserved = [r["seq"] for case in cases for t in case["turns"] for r in t["requests"]]
        if sorted(reserved) != list(range(1, ledger.calls+1)):
            raise RuntimeError("实际调用与探针账本的预留序号不一致。")
    (folder/"comparison_summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+"\n")
    with (folder/"comparison_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        rows = []
        for name, s in agents.items():
            row = dict(mode=args.mode, profile=report["profile"], agent=name)
            row.update({k: v for k, v in s.items() if isinstance(v, int)})
            row.update({k: v["rate"] for k, v in s["rates"].items()})
            row.update(s["token_usage"])
            row.update({k+"_ms": v for k, v in s["latency_ms"].items()})
            for key in ("sources", "drafts", "repair_outcomes"):
                row[key] = json.dumps(s[key], sort_keys=True)
            rows.append(row)
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    (folder/"report.md").write_text(_report(report, cases))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "mock", "live-probe"), default="offline")
    parser.add_argument("--agents", choices=("v4,v5", "v5", "v4"), default="v4,v5")
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="all")
    parser.add_argument("--scenarios", help="逗号分隔的冻结场景编号，如 D01,D06")
    parser.add_argument("--profile", choices=("pro", "standard"), default="pro")
    parser.add_argument("--out", type=Path, help="独立批次根目录，各运行模式分别保存")
    parser.add_argument("--allow-live", action="store_true", help="明确允许本批向 DeepSeek 发送脱敏请求")
    parser.add_argument("--max-calls", type=int, default=CONFIG["llm_usage"]["live_probe_max_calls"])
    parser.add_argument("--trace-langsmith", action="store_true")
    parser.add_argument("--tags", action="extend", nargs="+", default=[])
    args = parser.parse_args(argv)
    live = args.mode == "live-probe"
    if not 1 <= args.max_calls <= MAX_PROBE:
        parser.error("--max-calls 必须为 1–50。")
    if live and not (args.allow_live and args.out):
        parser.error("live-probe 需要显式指定 --allow-live 和独立的 --out 目录。")
    if not live and (args.allow_live or args.trace_langsmith):
        parser.error("只有 live-probe 可启用真实传输或远程追踪。")
    args.tags = [part.strip() for value in args.tags for part in value.split(",") if part.strip()]
    if any(not tracing_v5.safe_tag(tag) for tag in args.tags):
        parser.error("标签只能使用脱敏的运行类别。")
    args.agents = args.agents.split(",")
    splits = baseline.SEALS if args.split == "all" else [args.split]
    suite = [case for split in splits for case in baseline.scenarios(split)]
    if args.scenarios is not None:
        ids = {i.strip() for i in args.scenarios.split(",")}
        if not ids <= {case["scenario_id"] for case in suite}:
            parser.error("场景不存在或不属于所选分组。")
        suite = [case for case in suite if case["scenario_id"] in ids]
    try:
        default_run = "f53_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        out = output_dir(args.out or WORKSPACE["results"]/default_run)
        folder = output_dir(out/args.mode)
        if folder.exists():
            parser.error("此模式已有结果，请使用独立批次目录。")
        if live:
            settings = load_llm_settings(ROOT)
            if not (settings.get("base_url") and settings.get("api_key")):
                parser.error("未配置模型地址或密钥，未发起请求。")
            for case in suite:
                for turn in case["turns"]:
                    sanitize_message(turn["message"])
        if not WORKSPACE["forecast_bundle"].is_file():
            parser.error("缺少只读预测模型，已停止以避免写入 V4。")
        ledger = LiveProbeLedger(out, args.max_calls) if live else None
        folder.mkdir(parents=True)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    random.seed(42)
    np.random.seed(42)
    cases = []
    with (folder/"runs.jsonl").open("x", encoding="utf-8") as stream:
        for case in suite:
            for version in args.agents:
                if ledger and ledger.calls >= ledger.max_calls:
                    print("达到批次上限，后续场景未运行。", flush=True)
                    break
                with TemporaryDirectory(prefix="roadkg-f53-") as tmp:
                    row = run_case(case, version, args, Path(tmp), ledger)
                cases.append(row)
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False)+"\n")
                stream.flush()
                print(args.mode, version, row["scenario_id"], row["status"], flush=True)
            if ledger and ledger.calls >= ledger.max_calls:
                break
    _write_summary(folder, args, cases, ledger, suite)
    print(folder/"report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
