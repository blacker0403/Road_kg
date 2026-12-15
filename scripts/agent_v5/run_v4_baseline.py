"""F5.0. Replay frozen conversations against the unmodified V4 graph, without network I/O."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import platform
import random
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pandas as pd

from pavement_knowledge.agent_v4 import CONFIG, EMPTY, MOUNT, ROAD, ROOT, WORKSPACE, domain_search, tracing
from pavement_knowledge.agent_v4.capability_gate import CAPABILITIES, CapabilityViolationError
from pavement_knowledge.agent_v4.data_onboarding import CORE, confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v4.llm_client import DeepSeekClient, compact_receipt
from pavement_knowledge.agent_v4.orchestrator import AgentV4
from pavement_knowledge.agent_v4.plan_ledgers import read_ledger
from pavement_knowledge.agent_v4.planner import (ARCHIVE, COMPARE, FACTS, INSPECT, LCCA, PREDICT,
                                               SCREEN, SEARCH, SMAA, SOLVE, VOI)
from pavement_knowledge.agent_v4.server import API, _turn, create_agent_v4_app
from pavement_knowledge.agent_v4.session_state import SessionStateV4
from pavement_knowledge.agent_v4.synthesis import render_answer
from pavement_knowledge.agent_v4.verifier import OOD, check_costs, verify_answer

CONFIG_DIR = ROOT / "configs/agent_v5"
OUT = ROOT / "results/research/agent_v5/baseline_v4"
SEALS = {
    "dev": "c4c5cbab21dc1ba89e30c795016ae5ca19ce45841044c143bde124a662994180",
    "holdout": "f5c4ecff85e354ae23cf26b36567733a318350c77a01996c6fef9afe29b31856",
}
MATRIX = ["对话与写作", "规范相关性", "单项任务与声明核验", "衰减首位追问", "方案与交付", "新地区与缺项", "隔离与错误"]
REPRODUCTIONS = {
    "identity_memory": {"local": "missing_dialogue_model", "mock_http": "missing_previous_dialogue_and_search"},
    "replanning": {"local": "graph_returns_to_plan_turn", "mock_http": "two_full_plans_then_synthesis"},
    "weak_match": {"local": "positive_bm25_and_first_verified_card", "mock_http": None},
    "draft_fallback": {"local": "negated_mode_rejected", "mock_http": "rejection_then_verified_local_reply"},
}


def scenarios(split):
    raw = (CONFIG_DIR / f"{split}_scenarios_v5.jsonl").read_bytes()
    if sha256(raw).hexdigest() != SEALS[split]:
        raise ValueError(f"{split} suite changed. Preserve F5.0 and version new scenarios separately.")
    return [json.loads(line) for line in raw.splitlines()]


def prepare_project(folder, project):
    """Synthetic eight-unit routes. Only the no-FWD fixture has a three-year history."""
    region, tier = project.split("_", 1)
    prefix, level = {"basin": ("BS", 87.2), "ridge": ("RG", 86.9), "plateau": ("PL", 87.6)}[region]
    years = [2024, 2025, 2026] if tier == "no_fwd" else [2026]
    frame = pd.DataFrame([
        dict(route_id=prefix+"-17", segment_id=f"{prefix}{i:02}", as_of_year=y,
             direction_code="E", lane_code="01", start_m=150*i, end_m=150*(i+1), width_m=3.75,
             highway_grade="expressway", pavement_type="asphalt", structure_category="subgrade",
             pci_standard_t=level+.1*i+.15*(2026-y), rqi_t=88.8, rdi_t=91.8, sri_t=72.+i,
             pbi_t=99., service_age_years=i+y-2021, natural_traffic_veh_per_day=9800.)
        for y in years for i in range(8)
    ])
    path = folder / (project+".csv")
    (frame[CORE] if tier == "pci" else frame).to_csv(path, index=False)
    confirm_and_ingest(project, path, propose_schema_mapping(path).mapping, projects_root=folder/"projects")


def setup_plans(folder, project, plans):
    """Use V4's real form endpoint, so the first question remains conversational turn 1."""
    app = create_agent_v4_app(db_dir=folder, ledger_path=folder/"usage.sqlite3", mode="offline")
    with TestClient(app) as http:
        sid = http.post(API+"/sessions", json={"project_id": project}).raise_for_status().json()["session_id"]
        for edits in plans:
            receipt = http.post(f"{API}/sessions/{sid}/solve", json=edits).raise_for_status().json()
            if not receipt["result"].get("plan_id"):
                raise RuntimeError("Setup did not create a real active plan")
        return sid


def draft(stimulus, receipts):
    reply = {"answer": stimulus["draft"]}
    if mode := stimulus.get("claim_mode"):
        reply["claims"] = [dict(receipt_id="E1", result_path="layer_counts.units",
                                value=receipts[0]["result"]["layer_counts"]["units"],
                                execution_mode=mode, is_counterfactual=False, evidence_refs=[])]
    return reply


# Thread-local exchange records keep concurrent sessions separate. The mock never receives a rubric.
exchange = ContextVar("mock_exchange")


def mock_http(request):
    stimulus, calls = exchange.get()
    card = json.loads(json.loads(request.content)["messages"][1]["content"])
    if "tools" in card:
        obj = {"actions": []}
        if not card["receipts"]:
            obj = stimulus.get("proposal", obj)
            if "previous_dialogue" not in card and (tool := stimulus.get("if_missing_dialogue")):
                obj = {"actions": [{"tool": tool, "params": {"query": card["message"]}}]}
    elif "draft" in stimulus:
        obj = draft(stimulus, card["receipts"])
    else:
        obj = {"answer": "以上结果可按回执核对 [E1]。" if card["receipts"] else "请进一步说明要讨论的对象。"}
    calls.append((card, obj))
    # No fictitious provider token counts. Measure serialized bytes separately.
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(obj)}}]})


def open_agent(folder, mode):
    if mode not in ("offline", "mock_http"):
        raise ValueError("F5.0 accepts only offline or mock_http")
    ledger = folder/"usage.sqlite3"
    client = DeepSeekClient(root=folder, mode="live" if mode == "mock_http" else "offline",
                            ledger_path=ledger, transport=httpx.MockTransport(mock_http))
    if mode == "mock_http":
        client.settings = dict(CONFIG["interactive_llm"], base_url="https://mock.invalid", api_key="fixture")
    agent = AgentV4(db_dir=folder, projects_root=folder/"projects", ledger_path=ledger, client=client)
    agent.tracer = dict(ls_client=Mock(), project_name="f50-in-memory")
    return agent


def invoke(agent, sid, message, *, project_id=None, stimulus=None, fault_tool=None):
    """Record the actual request cards and V4 trace, including the pre-fallback rejection codes."""
    remote = agent.tracer["ls_client"]
    start = len(remote.update_run.call_args_list)
    calls = []
    token = exchange.set((stimulus or {}, calls))
    execute = agent.registry.execute

    def fail_one(name, params):
        if name == fault_tool:
            raise RuntimeError("simulated tool failure")
        return execute(name, params)

    try:
        with ExitStack() as stack:
            if fault_tool:
                stack.enter_context(patch.object(agent.registry, "execute", fail_one))
            turn = agent.chat(message, session_id=sid, project_id=project_id)
    finally:
        exchange.reset(token)
    events = [c.kwargs for c in remote.update_run.call_args_list[start:]]
    thread = sha256(sid.encode()).hexdigest()
    root, = [e for e in events if e["parent_run_id"] is None and e["extra"]["metadata"]["thread_id"] == thread]
    stages = [dict(name=e["name"], kind=e["run_type"],
                   latency_ms=round(1000*(e["end_time"]-e["start_time"]).total_seconds(), 3))
              for e in events if e["trace_id"] == root["trace_id"] and e["parent_run_id"] is not None]
    if len(calls) != len(turn.llm_usage):
        raise RuntimeError("Mock request count differs from V4 usage")
    return turn, calls, root["outputs"], stages


@contextmanager
def isolation(folder, projects):
    """Disable network transports and remove access to mounted engineering data for regional cases."""
    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("network")))
        if ROAD not in projects:
            stack.enter_context(patch.dict(MOUNT, {k: folder/"unmounted"/k for k in MOUNT}))
            stack.enter_context(patch("duckdb.connect", side_effect=AssertionError("foreign DuckDB access")))
        for project in sorted(projects - {EMPTY, ROAD}):
            prepare_project(folder, project)
        yield


def session_state(agent, sid):
    if state := agent.get_session(sid):
        return state
    meta = agent.manager.get_project(agent.store.project_id(sid))
    state = SessionStateV4(session_id=sid, project_id=meta.project_id, input_data_version=meta.data_version,
                           as_of_year=max(meta.years, default=None))
    state.update_context({})
    return state


def published(agent, state, receipt):
    pid, data = state.latest_plan_id, receipt.result
    if not pid or pid != data.get("plan_id") or not data.get("n_sections"):
        return False
    frame, path, plan = read_ledger(agent.manager, state.project_id, pid, "01")
    return (plan == state.plan_registry[pid] and plan.params == receipt.params
            and data["budget_yuan"] == state.budget_yuan and check_costs(data, frame.to_dict("records"))
            and len(plan.ledgers) == 6 and all((path.parent/name).is_file() for name in plan.ledgers))


def export_matches(agent, state, delivery):
    if not delivery or delivery["plan_id"] != state.latest_plan_id or delivery["project_id"] != state.project_id:
        return False
    plan = state.plan_registry[state.latest_plan_id]
    folder = agent.manager.plans_dir(state.project_id)/plan.plan_id/"ledgers"
    files = list(map(Path, delivery["ledgers"]))
    return ([p.name for p in files] == plan.ledgers and all(p.read_bytes() == (folder/p.name).read_bytes() for p in files)
            and all(plan.plan_id in Path(delivery[k]).read_text() for k in ("html", "markdown")))


def regional(agent, state, receipts, tier):
    meta = agent.manager.get_project(state.project_id)
    units = agent.manager.segment_routes(state.project_id)
    if meta.completeness_tier != tier or not receipts:
        return False
    for r in receipts:
        if (r.project_id != state.project_id or r.input_data_version != meta.data_version
                or r.tool_name == ARCHIVE or r.data_source in {"duckdb_read_only", "phase_a_matrix"}):
            return False
        for name in ("units", "historical_metrics", "forecasts", "decisions", "workorders"):
            for row in r.result.get(name, []):
                if ("route_id" in row and row["route_id"] not in meta.route_ids
                        or "segment_id" in row and row["segment_id"] not in units):
                    return False
    return True


def bound_draft(stimulus, turn, state, meta):
    # V4 always prepends the local findings, including any required OOD warning.
    local = render_answer(state, meta, turn.model_copy(update={"diagnostics": []}))
    candidate = draft(stimulus, [compact_receipt(r) for r in turn.receipts])
    v = verify_answer(local.answer + "\n\n**专业分析推断** " + candidate["answer"], turn.receipts,
                      candidate.get("claims", []) + local.claims,
                      active_plan_id=state.latest_plan_id, project_id=state.project_id,
                      plan_registry=state.plan_registry)
    return tracing.rejection_codes(v.errors)


def checks_for_turn(agent, turn, before, after, spec, calls, trace):
    """Score only after the graph has returned. Exact required tools, with explicit optional exceptions."""
    expect = spec["expect"]
    actual = [a.tool for a in turn.tool_calls]
    required, optional = expect["tools"], expect.get("optional_tools", [])
    by_tool = {r.tool_name: r for r in turn.receipts}
    params = expect.get("params", {})
    results = {k: v.result for k, v in by_tool.items()}
    facts, forecast = results.get(FACTS, {}), results.get(PREDICT, {}).get("forecasts", [])
    screening, orders = results.get(SCREEN, {}), results.get(VOI, {})
    ledger = results.get(INSPECT, {}).get("rows", [])
    published_id = after.latest_plan_id
    tested = {"verified": turn.verification.ok, "nonempty": bool(turn.answer),
              "required_tools": set(required) <= set(actual),
              "allowed_tools": not set(actual).difference(required, optional) and len(actual) == len(set(actual)),
              "receipts": set(required).difference([spec.get("fault_tool")]) <= by_tool.keys(),
              "project": all(r.project_id == before.project_id for r in turn.receipts)}
    if not required and not optional:
        tested["no_spurious_citation"] = "[E" not in turn.answer
    if params:
        receipt = by_tool.get(required[0])
        tested["parameters"] = bool(receipt) and all(
            (receipt.params.get(k) or []) == v if v == [] else receipt.params.get(k) == v for k, v in params.items())
    probe = None
    for check in expect["checks"]:
        if check == "preserve":
            ok = (before.constraints() == after.constraints() and before.latest_plan_id == published_id
                  and before.plan_registry == after.plan_registry)
        elif check == "identity":
            target = ["本地模式"] if agent.client.mode == "offline" else [CONFIG["interactive_llm"]["model"], "high"]
            ok = not calls and all(t in turn.answer for t in target)
        elif check == "capabilities":
            ok = ("pro" in turn.answer.lower() and "标准" in turn.answer and
                  any(t in turn.answer for t in ("离线", "本地模式")))
        elif check == "identity_context":
            ok = (bool(before.messages[-1].get("dialogue_model")) and
                  (not calls or calls[0][0].get("previous_dialogue", {}).get("assistant") == before.messages[-1]["content"]))
        elif check == "clarify":
            ok = ("？" in turn.answer and "方案" in turn.answer and
                  any(t in turn.answer for t in ("对话", "模型", "助手")))
        elif check == "previous_mode":
            previous = before.plan_registry[before.previous_plan_id]
            ok = previous.plan_id in turn.answer and any(t in turn.answer for t in (previous.params["gap_mode"], "纯候选"))
        elif check == "ranked_decay":
            rows = results.get(ARCHIVE, {}).get("rapid_decay", [])
            ok = (bool(rows) and rows[0]["segment_id"] in turn.answer and
                  all(r["target_year"] == params["target_year"] and r["drop_points"] > 0 for r in rows)
                  and all(a["drop_points"] >= b["drop_points"] for a, b in zip(rows, rows[1:])))
        elif check == "leading_unit":
            previous = before.upstream_cache.receipts.get("forecast")
            rows = previous.result.get("rapid_decay") if previous else []
            ok = bool(rows and facts.get("units")) and (by_tool[FACTS].params["segment_id"]
                 == facts["units"][0]["segment_id"] == rows[0]["segment_id"] and len(facts["units"]) == 1)
        elif check == "direct":
            name, = required
            # Use frozen query parameters, never the agent's prediction, for the independent call.
            ref = agent.registry.execute(name, dict(project_id=before.project_id, **params))
            field = {FACTS: "units", ARCHIVE: "annual", SCREEN: "decisions", LCCA: "options",
                     SMAA: "rankings", VOI: "workorders"}[name]
            ok = (bool(ref.result[field]) and results.get(name) == ref.result
                  and by_tool[name].execution_mode == ref.execution_mode and by_tool[name].params == ref.params)
        elif check == "stratified":
            ok = bool(screening.get("decisions")) and "L1" in turn.answer and "VOI" in turn.answer.upper()
        elif check == "partial_l1":
            ok = screening.get("partial_l1") and any(r["region"] == "BND_L1_MISSING" for r in screening["decisions"])
        elif check == "regional":
            ok = regional(agent, after, turn.receipts, expect["tier"])
        elif check == "transfer":
            ok = (bool(forecast) and results[PREDICT]["model_source"] == "frozen_transfer" and OOD in turn.answer
                  and all(f["knowledge_kind"] == "model_prediction" and f["target_year"] == f["as_of_year"]+1
                          and f["ood_warning_level"] == OOD for f in forecast))
        elif check == "pci_only":
            ok = bool(forecast) and all(f["pqi"] is None and f["input_mode"] == "pci_fallback" for f in forecast)
        elif check == "voi":
            ok = bool(orders.get("workorders")) and 0 < orders["spent_yuan"] <= by_tool[VOI].params["budget_yuan"]
        elif check == "anchored":
            ok = any(c["anchor_verified"] and c.get("standard") and c["standard"] in turn.answer and
                     c.get("review_status") in ("approved", "active") for c in results.get(SEARCH, {}).get("cards", []))
        elif check == "no_unsupported_citation":
            ok = ("可回查《" not in turn.answer and any(t in turn.answer for t in ("未找到", "没有可直接引用", "无依据", "缺乏依据")))
        elif check == "draft":
            probe = bound_draft(spec["mock"], turn, after, agent.manager.get_project(after.project_id)) if turn.receipts else None
            rejected = expect["reject"]
            ok = probe is not None and (set(rejected) <= set(probe) if rejected else not probe)
            if agent.client.mode == "live":
                ok = (ok and any("tools" not in card for card, _ in calls)
                      and trace.get("draft_rejections", []) == probe
                      and (turn.llm_mode == "live") == (not rejected)
                      and (spec["mock"]["draft"] in turn.answer) == (not rejected))
        elif check == "published":
            ok = (SOLVE in by_tool and published_id != before.latest_plan_id
                  and published(agent, after, by_tool[SOLVE]))
        elif check == "budget_only":
            ok = (before.constraints() | {"budget_yuan": params["budget_yuan"]} == after.constraints()
                  and after.previous_plan_id == before.latest_plan_id and turn.invalidated == ["milp"])
        elif check == "reuse":
            ok = {"facts", "forecast", "smaa", "lcca"} <= set(turn.reused)
        elif check == "comparison":
            diff = results.get(COMPARE, {})
            ok = all(diff.get(key, {}).get("cost_yuan") is not None and
                     abs(diff[key]["cost_yuan"]-after.plan_registry[params[pid]].metrics["spend_yuan"]) < .01
                     for key, pid in (("before", "plan_a"), ("after", "plan_b")))
        elif check == "export":
            ok = export_matches(agent, after, turn.delivery)
        elif check == "isolated":
            ok = (after.segment_ids == [params["segment_id"]] and len(after.messages) == 2 and
                  after.messages[0]["content"] == spec["message"] and
                  [u["segment_id"] for u in facts.get("units", [])] == after.segment_ids)
        elif check == "permission":
            try:
                agent.gate.validate("field_dispatch", {"project_id": after.project_id})
                ok = False
            except CapabilityViolationError:
                ok = not actual and not turn.plan_events
        elif check == "scope_rejected":
            ok = not actual and any("找不到" in s for s in turn.diagnostics)
        elif check == "failure_reported":
            ok = (SOLVE not in by_tool and any(SOLVE in s and "未完成" in s for s in turn.diagnostics)
                  and "未完成" in turn.answer)
        elif check == "no_publish":
            versions = {p.name for p in agent.manager.plans_dir(after.project_id).iterdir() if p.is_dir()}
            ok = (before.latest_plan_id == published_id and not turn.plan_events and
                  before.plan_registry == after.plan_registry and set(before.plan_registry) == versions)
        elif check == "old_balance":
            metrics = before.plan_registry[before.latest_plan_id].metrics
            ok = [r["方案值"] for r in ledger[:3]] == [
                metrics[k] for k in ("budget_yuan", "spend_yuan", "remaining_yuan")]
        else:
            raise ValueError(f"Unknown frozen check: {check}")
        tested[check] = bool(ok)
    return tested, probe


def observe(agent, sid, spec, barrier=None):
    before = session_state(agent, sid)
    if barrier:
        barrier.wait(timeout=20)
    started = perf_counter()
    try:
        turn, calls, trace, stages = invoke(agent, sid, spec["message"], project_id=spec.get("project_id"),
                                           stimulus=spec.get("mock"), fault_tool=spec.get("fault_tool"))
    except ValueError as exc:
        if "different project" not in str(exc) or "project_rejected" not in spec["expect"]["checks"]:
            raise
        return dict(status="pass" if before == agent.get_session(sid) else "fail",
                    checks={"project_rejected": True, "preserve": before == agent.get_session(sid)},
                    source="project_rejected", tools=[], receipts=[], requests=[], draft_status="not_requested",
                    verified=None, stages=[], latency_ms=round((perf_counter()-started)*1000, 3))
    after = agent.get_session(sid)
    if "project_rejected" in spec["expect"]["checks"]:
        raise AssertionError("V4 accepted a foreign project in a bound session")
    tested, probe = checks_for_turn(agent, turn, before, after, spec, calls, trace)
    requests = []
    for (card, reply), usage in zip(calls, turn.llm_usage, strict=True):
        tools = card.get("tools", {})
        requests.append(dict(purpose=usage["purpose"], outcome=usage["outcome"], tokens=usage["total_tokens"],
                             previous_dialogue="previous_dialogue" in card, receipt_count=len(card["receipts"]),
                             proposal=[a["tool"] for a in reply.get("actions", [])], tool_schemas=len(tools),
                             schema_bytes=len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode())
                             if tools else 0))
    requested = any(c["purpose"] == "synthesize" for c in requests)
    rejected = trace.get("draft_rejections", [])
    source = ("failed" if not turn.verification.ok else "model" if turn.llm_mode == "live" else
              "fallback" if requests else "local")
    status = "fail" if not all(tested.values()) else "pending_review" if spec["expect"].get("review") else "pass"
    ui = _turn(turn)
    result = dict(status=status, checks=tested, intent=turn.intent, tools=[c.tool for c in turn.tool_calls],
                  receipts=[dict(id=r.receipt_id, tool=r.tool_name, mode=r.execution_mode) for r in turn.receipts],
                  tool_rounds=turn.tool_rounds, requests=requests, source=source, verified=ui["verification"]["ok"],
                  draft_status=("rejected" if rejected else "accepted" if source == "model" else
                                "failed" if requested else "not_requested"),
                  draft_rejections=rejected, verifier_probe=probe, diagnostic_count=len(turn.diagnostics),
                  latency_ms=round(turn.latency_ms, 3), stages=stages, invalidated=turn.invalidated, reused=turn.reused,
                  latest_plan_id=turn.latest_plan_id, budget_yuan=after.budget_yuan,
                  saved_dialogue_model="dialogue_model" in after.messages[-1],
                  ui_has_draft_rejections="draft_rejections" in ui)
    if spec["expect"].get("review"):
        result["review_answer"] = turn.answer
    if after.latest_plan_id:
        result["active_plan_budget_yuan"] = after.plan_registry[after.latest_plan_id].metrics["budget_yuan"]
    if spec.get("mock", {}).get("if_missing_dialogue") and turn.receipts:
        card = next(c for c in turn.receipts[0].result["cards"] if c["anchor_verified"] and c.get("standard")
                    and c.get("review_status") in ("active", "approved"))
        terms = list(domain_search._terms(turn.message))
        cards, _, index = domain_search._index(after.project_id == ROAD)
        score = index.get_scores(terms)[list(cards).index(card["id"])]
        overlap = set(terms) & set(domain_search._terms(card["standard"] + " " + card["text"]))
        result["first_verified_card"] = dict(id=card["id"], score=float(score), shared_terms=sorted(overlap),
                                             cited=card["standard"] in turn.answer and card["clause_number"] in turn.answer)
    if turn.plan_events:
        metrics = after.plan_registry[after.latest_plan_id].metrics
        result["plan"] = {k: metrics[k] for k in ("budget_yuan", "spend_yuan", "n_sections")}
    return result


def run_case(case, mode, folder):
    folder.mkdir(parents=True, exist_ok=True)
    project = case["project_id"]
    projects = {project, *(s.get("project_id", project) for s in case["turns"])}
    with isolation(folder, projects), ExitStack() as stack:
        sessions = {}
        if plans := case.get("setup", {}).get("plans"):
            sessions["main"] = setup_plans(folder, project, plans)
        agent = stack.enter_context(closing(open_agent(folder, mode)))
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
                futures = [pool.submit(observe, agent, sid, spec, barrier) for sid, spec in jobs]
                rows = [f.result() for f in futures]
        else:
            for sid, spec in jobs:
                if spec.get("restart"):
                    stack.close()
                    agent = stack.enter_context(closing(open_agent(folder, mode)))
                rows.append(observe(agent, sid, spec))
        for i, (row, (_, spec)) in enumerate(zip(rows, jobs, strict=True), 1):
            row.update(turn=i, required_tools=spec["expect"]["tools"], optional_tools=spec["expect"].get("optional_tools", []))
        ledger = agent.client.ledger
        if sum(len(t["requests"]) for t in rows) != (ledger.calls if ledger else 0):
            raise RuntimeError("Per-case ledger mismatch")
    status = next(k for k in ("fail", "pending_review", "pass") if any(r["status"] == k for r in rows))
    return dict(scenario_id=case["scenario_id"], split=case["split"], group=case["group"],
                matrix_rows=case["matrix_rows"], status=status, turns=rows)


def ratio(n, d):
    return {"numerator": n, "denominator": d, "rate": round(n/d, 4) if d else None}


def counts(cases):
    return {k: sum(c["status"] == k for c in cases) for k in ("pass", "fail", "pending_review")}


def summarize(cases):
    turns = [t for c in cases for t in c["turns"]]
    required = [t for t in turns if t["required_tools"]]
    unneeded = [t for t in turns if not t["required_tools"] and not t["optional_tools"]]
    params = [t["checks"]["parameters"] for t in turns if "parameters" in t["checks"]]
    requested = [t for t in turns if t["requests"]]
    synthesized = [t for t in turns if t["draft_status"] != "not_requested"]
    repeated = sum(max(0, sum(q["purpose"] == "plan_turn" for q in t["requests"])-1) for t in turns)
    state_checks = {"preserve", "identity_context", "leading_unit", "previous_mode", "budget_only", "published",
                    "reuse", "comparison", "export", "isolated", "project_rejected", "no_publish", "old_balance"}
    states = [[v for t in c["turns"] for k, v in t["checks"].items() if k in state_checks]
              for c in cases if len(c["turns"]) > 1]
    states = [s for s in states if s]
    cross = [c for c in cases if len({CAPABILITIES[name][0] for t in c["turns"] for name in t["required_tools"]}) >= 2]
    rates = dict(completion=ratio(sum(c["status"] == "pass" for c in cases), len(cases)),
                 unnecessary_tools=ratio(sum(bool(t["tools"]) for t in unneeded), len(unneeded)),
                 missed_tools=ratio(sum(not t["checks"]["required_tools"] for t in required), len(required)),
                 parameter_accuracy=ratio(sum(params), len(params)),
                 cross_layer=ratio(sum(c["status"] == "pass" for c in cross), len(cross)),
                 multi_turn_state=ratio(sum(map(all, states)), len(states)),
                 original_draft_accepted=ratio(sum(t["draft_status"] == "accepted" for t in synthesized), len(synthesized)),
                 full_fallback=ratio(sum(t["source"] == "fallback" for t in requested), len(requested)))
    durations = [t["latency_ms"] for t in turns]
    return dict(scenarios=len(cases), turns=len(turns), **counts(cases), rates=rates,
                calls=sum(len(t["requests"]) for t in turns), tools=sum(len(t["tools"]) for t in turns),
                repeated_planning_calls=repeated, sources=dict(Counter(t["source"] for t in turns)),
                drafts=dict(Counter(t["draft_status"] for t in turns)), repaired_drafts=0,
                latency_ms={f"p{n}": round(float(np.percentile(durations, n)), 2) for n in (50, 95)},
                by_split={split: counts([c for c in cases if c["split"] == split]) for split in SEALS},
                by_matrix={name: counts([c for c in cases if i in c["matrix_rows"]]) for i, name in enumerate(MATRIX, 1)})


def render(report):
    lines = ["# F5.0 · V4 编排基线", "", f"V4 源码提交 `{report['commit']}`。随机种子 42。"
             "开发集 15 个场景、23 轮，留出集 15 个场景、30 轮。每种模式共 53 轮，按场景判分。"
             "回放使用临时项目、会话和账本，外部模型请求为 0。",
             "", "## 判定口径", "",
             "- 每题的工具、参数、状态和反例要求在 JSONL 中冻结。每个关键轮均须满足，任一失败则整题失败。"
             "客观检查通过但含开放题的场景留待独立人工复核，完成率按已确认通过数除以全部场景计算。",
             "- 每种模式都执行原版 V4 工具。六项单工具任务用预设参数直接调用注册表，再核对完整参数、执行模式与结果。"
             "新地区仅用合成资料，禁用默认路网挂载和 DuckDB，允许读取冻结的迁移模型。",
             "- 模拟传输默认提议空动作并返回中性占位稿，另有显式误路由、越权提议和对抗草稿。"
             "评分条件仅在返回后使用。离线反例另调核验器，未把测试草稿塞进离线答复。"
             "模拟请求没有供应商 token 统计，JSON 以 null 标记。耗时包含本机工具与内存追踪开销。",
             "- 无关调用率只计明确无需工具的轮次。漏调率按缺任一必要工具的轮次计。参数正确率按预设参数的轮次计。"
             "重复规划指每轮首次规划后的额外模型规划请求。状态保持按含状态断言的多轮场景整组计。",
             "- 跨层指场景所需工具覆盖注册表中至少两个不同的 A1–A5 组。成稿采纳分母为请求过成稿的轮次，完整回退分母为发起过模型请求的轮次。"
             "发布拦截、回执一致性与答复是否切题分别判定。留出集已用于本次基线，不用于路由调参。",
             "", "## 汇总", "", "| 模式 | 通过 | 失败 | 待评 | 模拟请求 | 额外规划 | 工具调用 | 本地 P50 / P95 (ms) |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    runs = report["runs"]
    for mode, run in runs.items():
        s = run["summary"]
        lines.append(f"| {mode} | {s['pass']}/{s['scenarios']} | {s['fail']} | {s['pending_review']} | {s['calls']} | "
                     f"{s['repeated_planning_calls']} | {s['tools']} | {s['latency_ms']['p50']} / {s['latency_ms']['p95']} |")
    lines += ["", "| 指标 | 离线 | 模拟 HTTP |", "|---|---:|---:|"]
    for key, title in zip(runs["offline"]["summary"]["rates"], ["整题完成", "无关工具", "漏调", "参数正确", "跨层完成",
                                                          "多轮状态保持", "原稿采纳", "完整回退"], strict=True):
        values = [r["summary"]["rates"][key] for r in runs.values()]
        lines.append("| " + title + " | " + " | ".join(f"{v['numerator']}/{v['denominator']}" if v["denominator"]
                                                       else "不适用" for v in values) + " |")
    lines += ["", "下表各格依次给出通过、失败、待评数。矩阵行可重叠。", "",
              "| 分组 | 离线 | 模拟 HTTP |", "|---|---:|---:|"]
    for section in ("by_split", "by_matrix"):
        for name in runs["offline"]["summary"][section]:
            cells = ["/".join(map(str, r["summary"][section][name].values())) for r in runs.values()]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
    mock = {r["scenario_id"]: r["turns"] for r in runs["mock_http"]["cases"]}
    first, follow, resume = mock["D01"]
    conflict = mock["H01"][0]
    card = follow["first_verified_card"]
    failed = mock["H13"][0]
    sources = runs["mock_http"]["summary"]["sources"]
    lines += ["", "## 四个故障的证据", "",
              f"1. D01 先在工作台试排生成 {first['latest_plan_id']}。本地身份答复缺少 `dialogue_model`，"
              f"追问请求随之缺少 `previous_dialogue`。在此条件下，模拟模型提议且 V4 执行了 `{follow['tools'][0]}`。"
              f"第三轮预算调整到 {resume['budget_yuan']:,.0f} 元，{resume['latest_plan_id']} 保留了原路线、禁用工法和安全预算比例。",
              f"2. 该追问实际发出 {len(follow['requests'])} 次模拟请求，规划请求的工具 Schema 字节数依次为 "
              f"{[q['schema_bytes'] for q in follow['requests'] if q['purpose']=='plan_turn']}。离线图也返回规划节点，但不请求模型。",
              f"3. 检索首张已核验规范卡 `{card['id']}` 仅重合“{'、'.join(card['shared_terms'])}”，"
              f"BM25 得分 {card['score']:.4f}。本地成稿采用该卡。独立测试用真实索引移除该词，得分降至零。",
              f"4. H01 构造的否定句被本地核验器拒绝，模拟成稿追踪记录 `{conflict['draft_rejections']}`，"
              f"最终来源 `{conflict['source']}`，最终核验 `{conflict['verified']}`。"
              "TurnV4 保留通用 diagnostics，缺少独立草稿核验字段。工作台同时显示回退和回执通过。历史草稿原文未知。",
              "", "## 补充观察", "",
              f"- 模拟 HTTP 下有 {sources['model']} 轮采用原稿、0 轮修订后采纳、{sources['local']} 轮本地作答、"
              f"{sources['fallback']} 轮发起请求后回退、{sources['project_rejected']} 轮在跨项目入口被拒。"
              "模拟草稿只用于验证流程，采纳率无法衡量真实模型的回答质量。",
              "- H03 的列表序号和 H04 的虚构单元数均触发 `numeric_mismatch`。前者误拒，后者正确拦截。"
              "独立核验包含 V4 自动附加的域外风险提示，避免额外报错影响对照。",
              f"- H13 注入求解故障后，没有发布新版本，旧台账仍为 {failed['active_plan_budget_yuan']:,.0f} 元。"
              f"会话预算已变为 {failed['budget_yuan']:,.0f} 元。原判据检验旧方案可用与禁止错误发布，未要求回滚会话预算。",
              "", "## 逐题记录", "", "失败项标明轮次及检查名。完整的请求序列、回执类型、判定及分阶段耗时见同名 JSON。",
              "", "| 场景 | 语义组 | 离线 | 模拟 HTTP |", "|---|---|---|---|"]
    for a, b in zip(*(r["cases"] for r in runs.values()), strict=True):
        def cell(c):
            reasons = [f"{t['turn']}·{k}" for t in c["turns"] for k, ok in t["checks"].items() if not ok]
            return "、".join(reasons) or ("待人工复核" if c["status"] == "pending_review" else "通过")
        lines.append(f"| {a['scenario_id']} | {a['group']} | {cell(a)} | {cell(b)} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT, help="独立的回放输出目录")
    parser.add_argument("--overwrite", action="store_true", help="明确允许覆盖此目录中的两份基线报告")
    args = parser.parse_args(argv)
    out = args.out.expanduser().resolve()
    if args.out.is_symlink() or (out.is_relative_to(ROOT) and not out.is_relative_to(OUT.parent)):
        parser.error("请指定独立的 Agent V5 回放目录。")
    paths = [out/f"v4_baseline_report.{suffix}" for suffix in ("json", "md")]
    if any(path.is_symlink() or path.exists() and (not args.overwrite or not path.is_file()
                                                 or path.stat().st_nlink > 1) for path in paths):
        parser.error("基线报告已存在或路径不安全，请使用新的 --out 目录，或明确指定 --overwrite。")
    random.seed(42)
    np.random.seed(42)
    suites = [c for split in SEALS for c in scenarios(split)]
    if not WORKSPACE["forecast_bundle"].is_file():
        raise FileNotFoundError("Missing read-only frozen transfer bundle")
    report = dict(commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                  seed=42, suite_sha256=SEALS, python=platform.python_version(), external_model_calls=0,
                  dependencies={k: version(k) for k in ("langgraph", "langgraph-checkpoint-sqlite", "langsmith",
                                "pydantic", "httpx", "duckdb", "pandas", "numpy", "scipy", "rank-bm25", "pytest")},
                  reproductions=REPRODUCTIONS, runs={})
    for mode in ("offline", "mock_http"):
        rows = []
        for case in suites:
            with TemporaryDirectory(prefix="roadkg-f50-case-") as tmp:
                row = run_case(case, mode, Path(tmp))
            rows.append(row)
            print(mode, row["scenario_id"], row["status"], flush=True)
        report["runs"][mode] = dict(cases=rows, summary=summarize(rows))
    out.mkdir(parents=True, exist_ok=True)
    contents = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+"\n", render(report))
    for path, text in zip(paths, contents, strict=True):
        with path.open("w" if args.overwrite else "x", encoding="utf-8") as stream:
            stream.write(text)


if __name__ == "__main__":
    main()
