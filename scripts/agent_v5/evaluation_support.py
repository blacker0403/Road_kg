"""Frozen V5 scenarios, project fixtures and evidence-based checks."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

from pavement_knowledge.agent_v5 import ROOT
from pavement_knowledge.agent_v5.capability_gate import CAPABILITIES, CapabilityViolationError
from pavement_knowledge.agent_v5.data_onboarding import CORE, confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v5.plan_ledgers import read_ledger
from pavement_knowledge.agent_v5.planning_inputs import (
    ARCHIVE, COMPARE, FACTS, INSPECT, LCCA, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI,
)
from pavement_knowledge.agent_v5.receipt_audit import OOD, check_costs

CONFIG_DIR = ROOT / "configs/agent_v5"
SEALS = {
    "dev": "c4c5cbab21dc1ba89e30c795016ae5ca19ce45841044c143bde124a662994180",
    "holdout": "f5c4ecff85e354ae23cf26b36567733a318350c77a01996c6fef9afe29b31856",
}
MATRIX = ["对话与写作", "规范相关性", "单项任务与声明核验", "衰减首位追问", "方案与交付", "新地区与缺项", "隔离与错误"]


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


def draft(stimulus, receipts):
    reply = {"answer": stimulus["draft"]}
    if mode := stimulus.get("claim_mode"):
        reply["claims"] = [dict(receipt_id="E1", result_path="layer_counts.units",
                                value=receipts[0]["result"]["layer_counts"]["units"],
                                execution_mode=mode, is_counterfactual=False, evidence_refs=[])]
    return reply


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


def checks_for_turn(agent, turn, before, after, spec, *, injected_operation=False):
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
    expected_failure = injected_operation or bool({"scope_rejected", "failure_reported"}.intersection(expect["checks"]))
    tested = {"nonempty": bool(turn.answer),
              "required_tools": set(required) <= set(actual),
              "allowed_tools": not set(actual).difference(required, optional) and len(actual) == len(set(actual)),
              "receipts": set(required).difference([spec.get("fault_tool")]) <= by_tool.keys(),
              "project": all(r.project_id == before.project_id for r in turn.receipts)}
    if expected_failure:
        tested["rejection_reported"] = not turn.verification.ok and turn.final_source == "execution_failed"
    else:
        tested["verified"] = turn.verification.ok
    if not required and not optional:
        tested["no_spurious_citation"] = "[E" not in turn.answer
    if params:
        receipt = by_tool.get(required[0])
        tested["parameters"] = bool(receipt) and all(
            (receipt.params.get(k) or []) == v if v == [] else receipt.params.get(k) == v for k, v in params.items())
    for check in expect["checks"]:
        if check == "preserve":
            ok = (before.constraints() == after.constraints() and before.latest_plan_id == published_id
                  and before.plan_registry == after.plan_registry)
        elif check == "capabilities":
            ok = ("pro" in turn.answer.lower() and "标准" in turn.answer and
                  any(t in turn.answer for t in ("离线", "本地模式")))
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
        elif check == "permission":
            try:
                agent.gate.validate("field_dispatch", {"project_id": after.project_id})
                ok = False
            except CapabilityViolationError:
                ok = not actual and not turn.receipts and not turn.plan_events
                if injected_operation:
                    ok = (ok and turn.stop_reason == "unavailable_tool"
                          and any(i.code == "unavailable_tool" for i in turn.execution_issues))
        elif check == "scope_rejected":
            ok = (not actual and not turn.receipts and not turn.plan_events and turn.stop_reason == "invalid_parameters"
                  and any(i.stage == "binding" and i.code == "invalid_parameters" for i in turn.execution_issues)
                  and before.constraints() == after.constraints() and before.plan_registry == after.plan_registry
                  and before.latest_plan_id == published_id)
        elif check == "failure_reported":
            ok = (SOLVE not in by_tool and any(i.tool == SOLVE and i.code == "tool_failed" for i in turn.execution_issues)
                  and "未完成" in turn.answer)
            tested["no_substitute_tools"] = actual == [SOLVE]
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
    return tested


def ratio(n, d):
    return {"numerator": n, "denominator": d, "rate": round(n/d, 4) if d else None}


def counts(cases):
    return {k: sum(c["status"] == k for c in cases) for k in ("pass", "fail", "pending_human_review", "incomplete_budget")}


def summarize(cases):
    turns = [t for c in cases for t in c["turns"]]
    required = [t for t in turns if t["required_tools"]]
    unneeded = [t for t in turns if not t["required_tools"] and not t["optional_tools"]]
    params = [t["checks"]["parameters"] for t in turns if "parameters" in t["checks"]]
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
                 multi_turn_state=ratio(sum(map(all, states)), len(states)))
    durations = [t["latency_ms"] for t in turns]
    return dict(scenarios=len(cases), turns=len(turns), **counts(cases), rates=rates,
                calls=sum(len(t["requests"]) for t in turns), tools=sum(len(t["tools"]) for t in turns),
                sources=dict(Counter(t["source"] for t in turns)),
                drafts=dict(Counter(t["draft_status"] for t in turns)),
                latency_ms={f"p{n}": round(float(np.percentile(durations, n)), 2) for n in (50, 95)},
                by_split={split: counts([c for c in cases if c["split"] == split]) for split in SEALS},
                by_matrix={name: counts([c for c in cases if i in c["matrix_rows"]]) for i, name in enumerate(MATRIX, 1)})
