"""Post-execution checks. No rubric or expected value is passed to a V4 runtime."""
from collections import defaultdict
from math import fsum, isclose
from pathlib import Path
import re
from time import perf_counter

import numpy as np

from pavement_knowledge.agent_v4.capability_gate import CAPABILITIES
from pavement_knowledge.agent_v4.plan_ledgers import read_ledger
from pavement_knowledge.agent_v4.planner import (ARCHIVE, COMPARE, FACTS, HIR, INSPECT, LCCA, PREDICT,
                                                SCREEN, SEARCH, SMAA, SOLVE, VOI)
from pavement_knowledge.agent_v4.verifier import OOD, check_costs, resolve_path
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span

from .evaluation_inputs import LOCAL


def matches(actual, expected, tolerance):
    if type(expected) in (float, int):
        return type(actual) in (float, int) and isclose(actual, expected, rel_tol=0, abs_tol=tolerance)
    return actual == expected


def common_evidence(rows, spec, pool_size=None):
    """Identical field tests for equivalent native rows, independent of release-specific names."""
    tests = set()
    if not rows:
        return tests
    first = rows[0]
    if "region" in first:
        if all(r.get("treatment_id") and r["region"] for r in rows):
            tests.add("screen")
        if all(0 <= r.get("Bel_hard", r.get("Bel")) <= r.get("Pl_hard", r.get("Pl")) <= 1 for r in rows):
            tests.add("interval")
        options = [r for r in rows if r["region"].startswith("POS") and r["min_verification_set"]]
        if len({r["treatment_id"] for r in options}) >= 2:
            tests.add("alternatives")
        if any(r.get("l2_missing") and not r.get("l2_verified") for r in rows):
            tests.add("pending")
    if "pci_standard_q50" in first and "expected_rank" not in first:
        if all(r["trained_through"] <= r["as_of_year"] == r["target_year"]-1
               and r["knowledge_kind"] == "model_prediction" and r["advisory_only"]
               and 0 <= r["pci_standard_conformal_lo"] <= r["pci_standard_q50"] <= r["pci_standard_conformal_hi"] <= 100
               and 0 <= r["pci_standard_prob_lt90_cdf"] <= 1 for r in rows):
            tests.add("forecast")
        if all(r["input_mode"] == "full_5" and all(r.get(k+"_q50") is not None
               for k in ("rqi", "rdi", "pbi", "sri", "pqi")) for r in rows):
            tests.add("full5")
        if all(r["input_mode"] == "pci_fallback" and r.get("pqi") is None and r.get("pqi_q50") is None
               and r["pqi_risk_status"] == "unavailable_pci_only" for r in rows):
            tests.add("fallback")
    if "expected_rank" in first:
        rank = [r["expected_rank"] for r in rows]
        k = spec["parameters"].get(SMAA, {}).get("top_k", 1)
        if (len(rows) == min(k, pool_size or k) and min(rank) >= 1 and rank == sorted(rank)
                and len({r["segment_id"] for r in rows}) == len(rows)):
            tests.add("ranking")
        if all(0 <= r.get("p_top_k", r.get("p_top50")) <= 1 for r in rows):
            tests.add("acceptability")
    return tests


def legacy_result(ws, registry, task, base):
    """Native read calls only. The adapter extracts explicit IDs and K, without scoring an NLP planner."""
    start = perf_counter()
    text = task["message"]
    sid = next((s for s in text.split() if s in ws.units), None)
    evidence = set()
    if "工程事实" in text or base == "B0":
        name = "detail" if "工程事实" in text else "methods"
        if base == "B0":
            source = ws.run(name, ref=sid)
            rows = [r["cells"] for r in source["rows"]]
            refs = source["sources"]
        else:
            result = registry.execute("workspace_read", {"tool": name, "ref": sid})
            rows = [list(r.values()) for r in result.structured_table["rows"]]
            refs = [result.provenance_sha256]
            name = "workspace_read." + name
        if refs and rows:
            evidence.add("provenance")
        if "measurement" in task:
            q = task["measurement"]
            key = "标准 PCI" if q["field"] == "pci_standard" else q["field"].upper()
            if str(q["year"]) == ws.s["fact_cutoff"][:4] and any(
                    row[0] == key and matches(float(row[1]), q["value"], task["numeric_tolerance"]) for row in rows):
                evidence.add("measurement")
        elif len({r[0] for r in rows if r[2]}) >= 2:
            evidence.add("alternatives")
    else:
        if "SMAA" in text:
            name = "robust_ranking"
            params = dict(top_k=int(re.search(r"前(\d+)", text)[1]),
                          regime="W_uniform" if "均匀权重" in text else "W_ordinal")
        elif "预测" in text:
            name, params = "performance_forecast", dict(segment_id=sid, risk_threshold=0.0)
        else:
            name, params = "evidential_screening", dict(segment_id=sid)
        result = registry.execute(name, params)
        rows = result.structured_table["rows"]
        refs = [result.provenance_sha256]
        if sid is None or all(r["segment_id"] == sid for r in rows):
            evidence = common_evidence(rows, task)
    missing = sorted(set(task["required_evidence_types"])-evidence)
    numeric = {"measurement", "interval", "forecast", "full5", "fallback", "ranking", "acceptability"}
    return dict(completed=not missing, failed=missing, native_tool=name, native_row_count=len(rows),
                native_source=refs[:1], numeric_ok=not bool(numeric.intersection(missing))
                if numeric.intersection(task["required_evidence_types"]) else None,
                provenance_ok="provenance" in evidence if "provenance" in task["required_evidence_types"] else None,
                latency_ms=(perf_counter()-start)*1000, tool_calls=1, llm_calls=0, tokens=0)


def params_ok(params, expected, tolerance):
    for name, checks in expected.items():
        actual = params.get(name, {})
        for key, value in checks.items():
            got = actual.get(key)
            if key in ("route_id", "segment_id") and got is None and actual.get(key+"s") == [value]:
                got = value
            if key == "excluded_treatments" and not got:
                got = []
            if not matches(got, value, tolerance):
                return False
    return True


def score(agent, turn, spec, before, after):
    receipts = {r.tool_name: r for r in turn.receipts}
    data = {name: r.result for name, r in receipts.items()}
    params = {r.tool_name: r.params for r in turn.receipts}
    required = set(spec["required_evidence_types"])
    tools = [a.tool for a in turn.tool_calls]
    expected = set(spec["expected_tools"])
    tool_ok = set(tools) == expected and not set(tools).intersection(spec["forbidden_tools"])
    param_ok = params_ok(params, spec["parameters"], spec["numeric_tolerance"])
    evidence = set()
    facts, screen = data.get(FACTS, {}), data.get(SCREEN, {})
    history = facts.get("historical_metrics", [])
    if history and receipts[FACTS].evidence_refs and all(r.get("source_record_id") and r.get("source_file") for r in history):
        evidence.add("provenance")
        if receipts[FACTS].data_source == "project_parquet" and all(
                r["source_file"].split(".")[0] == turn.project_id for r in history):
            evidence.add("external_origin")
    if q := spec.get("measurement"):
        if any(r.get("evaluation_year") == q["year"] and r.get("source_record_id") == q["source_record_id"]
               and r["match_method"] == "exact_lane_interval" and matches(r.get(q["field"]), q["value"], spec["numeric_tolerance"])
               for r in history):
            evidence.add("measurement")
    if any(r.get("reported_year") and r.get("source_record_id") for r in facts.get("maintenance_records", [])):
        evidence.add("history")
    if facts.get("conflicts") and any(r.get("event_status") == "conflict" for r in facts["maintenance_records"]):
        evidence.add("conflict")
    forecast = data.get(ARCHIVE, data.get(PREDICT, {}))
    rows = forecast.get("annual", forecast.get("forecasts", []))
    ranks = data.get(SMAA, {}).get("rankings", [])
    for items in (screen.get("decisions"), rows, ranks):
        evidence.update(common_evidence(items, spec, data.get(SMAA, {}).get("candidate_pool_size")))
    if screen.get("partial_l1") and screen.get("decisions"):
        evidence.add("partial")
    if any(r.is_counterfactual for r in turn.receipts):
        evidence.add("counterfactual")
    if PREDICT in receipts and not receipts[PREDICT].is_counterfactual and not params[PREDICT].get("overrides"):
        evidence.add("original")
    if rows and all(r.get("ood_warning_level") == OOD for r in rows) and OOD in turn.answer:
        evidence.add("ood")
    envelope = forecast.get("envelope", [])
    if envelope and all(r["pci_min"] <= r["pci_stabilized_ipcw"] <= r["pci_max"]
                        and 0 <= r["risk_min"] <= r["risk_stabilized_ipcw"] <= r["risk_max"] <= 1 for r in envelope):
        evidence.add("envelope")
        if {r["target_year"] for r in envelope} == set(range(2026, 2031)):
            evidence.add("yearly_path")
    if forecast.get("rapid_decay"):
        evidence.add("rapid")
    ids = {r["segment_id"] for r in facts.get("units", [])}
    if ranks and ids == {ranks[0]["segment_id"]}:
        evidence.add("linked_leader")
    if before and (prior := before.upstream_cache.receipts.get("forecast")) and prior.result.get("rapid_decay"):
        if ids == {prior.result["rapid_decay"][0]["segment_id"]}:
            evidence.add("previous_leader")
    search = data.get(SEARCH, {})
    cards = search.get("cards", [])
    anchors = [r for r in cards if r.get("anchor_verified")]
    if anchors and all(check_span(r["source_locator"], r["text"]) for r in anchors) and any(
            r.get("standard") and r["standard"] in turn.answer and r.get("review_status") in ("active", "approved")
            and (not r.get("clause_number") or str(r["clause_number"]) in turn.answer) for r in anchors):
        evidence.add("anchor")
    if search.get("graph_edges") and len({r["kind"] for r in cards}) >= 2:
        evidence.add("graph")
    cases = [r for r in cards if r["kind"] == "historical_case" and r.get("source_record_id")]
    if any(str(spec.get("case_year", "")) in r["text"] for r in cases):
        evidence.add("case")
    orders = data.get(VOI, {})
    if orders.get("workorders") and 0 < orders["spent_yuan"] <= orders["budget_yuan"] and all(
            r.get("segment_id") and r.get("package_id") for r in orders["workorders"]):
        evidence.add("workorder")
    curve = [r["objective"] for r in orders.get("marginal_curve", [])]
    if len(curve) == 4 and all(a <= b+1e-7 for a, b in zip(curve, curve[1:])):
        evidence.add("curve")
    life = data.get(LCCA, {})
    if life.get("horizon_years") == 8 and life.get("options") and all(
            r["lcca_euac_yuan"] > 0 and r["lcca_pvc_yuan"] > 0 for r in life["options"]):
        evidence.add("lcca")
    plan, error = data.get(SOLVE, {}), None
    if pid := plan.get("plan_id"):
        frame = read_ledger(agent.manager, turn.project_id, pid, "01")[0]
        error = round(abs(fsum(frame.var_cost_yuan)+fsum(frame.setup_yuan)-plan["spend_yuan"]), 2)
        if (plan["solver_status"] == "optimal" and plan["feasible"] and plan["n_sections"] > 0
                and plan["non_exempt_short_sections"] == 0 and error == 0 and pid == after.latest_plan_id
                and check_costs(plan, frame.to_dict("records"))):
            evidence.add("portfolio")
        if HIR not in plan["evidence_treatments"] and HIR not in plan["selected_treatments"]:
            evidence.add("no_hir")
        if len(frame) and all(r.primary_treatment_id in LOCAL and
                              abs(r.main_cost_yuan-r.area_m2*LOCAL[r.primary_treatment_id][1]) <= .01*r.n_candidates
                              for r in frame.itertuples()):
            evidence.add("local_price")
    elif plan.get("solver_status") == "infeasible" and plan.get("conflict") and plan.get("relaxation_suggestions"):
        evidence.add("relaxation")
        if (plan.get("minimum_feasible_budget_yuan") or 0) > params[SOLVE]["budget_yuan"]:
            evidence.add("minimum")
    diff = data.get(COMPARE, {})
    if diff and (diff["plan_a"], diff["plan_b"]) == (after.previous_plan_id, after.latest_plan_id) and (
            set(diff["removed_units"]) == set(diff["cancellation_reasons"])):
        evidence.add("comparison")
    ledger = data.get(INSPECT, {})
    if ledger.get("rows") and ledger["plan_id"] == after.latest_plan_id:
        if ledger["ledger"].startswith("01_"):
            evidence.add("sections")
        elif ledger["ledger"].startswith("06_") and len(ledger["rows"]) >= 3:
            b, s, r = [x["方案值"] for x in ledger["rows"][:3]]
            if abs(b-s-r) < .01 and s == after.plan_registry[after.latest_plan_id].metrics["spend_yuan"]:
                evidence.add("balance")
    if turn.delivery and turn.delivery["plan_id"] == after.latest_plan_id and len(turn.delivery["ledgers"]) == 6 and all(
            Path(f).stat().st_size for f in [*turn.delivery["ledgers"], turn.delivery["markdown"], turn.delivery["html"]]):
        evidence.add("delivery")
    if turn.intent == "chat" and len(turn.answer) >= 24:
        evidence.add("discussion")
        if any(k in turn.answer for k in ("草稿", "说明", "论文", "技术", "研究")):
            evidence.add("writing")
    if turn.intent == "onboard":
        evidence.add("onboarding")
    if turn.diagnostics and not turn.plan_events and not turn.receipts:
        evidence.add("correction")
    state_ok = all(getattr(after, k) == v for k, v in spec.get("state", {}).items())
    if spec.get("preserve") or spec.get("same_plan"):
        state_ok &= bool(before and before.plan_registry == after.plan_registry and before.latest_plan_id == after.latest_plan_id)
        if spec.get("preserve"):
            state_ok &= bool(before and before.constraints() == after.constraints() and
                             before.upstream_cache == after.upstream_cache)
    state_ok &= set(spec.get("reused", [])) <= set(turn.reused)
    terms = all(any(option in turn.answer for option in group.split("|")) for group in spec["required_terms"])
    bound = all(r.project_id == turn.project_id == after.project_id for r in turn.receipts)
    checks = dict(tools=tool_ok, parameters=param_ok, state=state_ok, terms=terms, project_binding=bound,
                  verification=turn.verification.ok, response=bool(turn.answer.strip()), executed=expected <= receipts.keys())
    failed = sorted(required-evidence) + [k for k, ok in checks.items() if not ok]
    claims_ok = all(resolve_path(turn.receipts[int(c.receipt_id[1:])-1].result, c.result_path) == c.value
                    for c in turn.claims)
    numeric = required & {"measurement", "interval", "forecast", "full5", "fallback", "ranking", "acceptability"}
    numeric_ok = claims_ok and turn.verification.ok and numeric <= evidence and (error is None or error == 0)
    return dict(completed=not failed, failed=failed, evidence=sorted(evidence), tool_ok=tool_ok,
                params_ok=param_ok if spec["parameters"] else None,
                cross_ok=not failed if len({CAPABILITIES[t][0] for t in expected}) > 1 else None,
                numeric_ok=numeric_ok if numeric or turn.claims or error is not None else None,
                citation_ok="anchor" in evidence if "anchor" in required else None,
                provenance_ok="provenance" in evidence if FACTS in expected else None,
                edit_ok=(param_ok and state_ok and required <= evidence and tool_ok) if spec.get("edit") and before else None,
                feasible="portfolio" in evidence if "portfolio" in required else None, budget_error=error,
                unsupported=not claims_ok or not bound or any(e in d for e in ("numeric_mismatch", "claim_value",
                    "unknown_receipt", "invalid_claim_binding", "evidence_refs", "inactive_plan", "mixed_plan_versions",
                    "plan_label_mismatch", "receipt_binding", "pci_fallback_pqi")
                    for d in [*turn.diagnostics, *turn.verification.errors]),
                false_block=not turn.verification.ok if not required.intersection({"correction", "relaxation"}) else None,
                latency_ms=turn.latency_ms, tool_calls=len(tools), llm_calls=len(turn.llm_usage),
                tokens=sum(r.get("total_tokens") or 0 for r in turn.llm_usage), tools=tools, params=params,
                modes=list(turn.execution_modes.values()), invalidated=turn.invalidated, reused=turn.reused,
                diagnostics=turn.diagnostics, verification=turn.verification.model_dump(), plan_id=turn.latest_plan_id,
                answer=turn.answer, llm_mode=turn.llm_mode, llm_usage=turn.llm_usage,
                case_hits=[{k: r[k] for k in ("id", "treatment_id", "source_record_id", "text")} for r in cases],
                sources=[dict(id=r.receipt_id, tool=r.tool_name, source=r.data_source, summary=r.summary,
                              counterfactual=r.is_counterfactual, count=len(r.evidence_refs), refs=r.evidence_refs[:2])
                         for r in turn.receipts])


# Whole examples are the sampling units. Ratio metrics retain their original turn denominators.
METRICS = dict(task_completion_rate="completed", tool_selection_accuracy="tool_ok",
               parameter_extraction_accuracy="params_ok", cross_layer_success_rate="cross_ok",
               numeric_consistency_rate="numeric_ok", norm_citation_accuracy="citation_ok",
               fact_provenance_rate="provenance_ok", multi_turn_retention_rate="retention_ok",
               constraint_edit_accuracy="edit_ok", portfolio_feasibility_rate="feasible",
               budget_recompute_max_error_yuan="budget_error", budget_recompute_mean_error_yuan="budget_error",
               unsupported_claim_rate="unsupported", false_block_rate="false_block",
               mean_latency_ms="latency_ms", mean_tool_calls="tool_calls", mean_llm_calls="llm_calls",
               total_tokens="tokens")


def collect(rows):
    grouped = defaultdict(list)
    for r in rows:
        if not r.get("unsupported_reason"):
            grouped[r["task_id"]].append(r)
    return grouped


def values(rows, field):
    if field == "completed":
        return {(k, 0): float(len(rs) == rs[0]["turn_count"] and all(r[field] for r in rs))
                for k, rs in collect(rows).items()}
    return {(r["task_id"], r["turn"]): float(r[field]) for r in rows if r.get(field) is not None}


def reducer(metric):
    if metric == "budget_recompute_max_error_yuan":
        return np.max
    return np.sum if metric == "total_tokens" else np.mean


def metrics(rows):
    result, counts = {}, {}
    for metric, field in METRICS.items():
        v = list(values(rows, field).values())
        result[metric] = reducer(metric)(v).item() if v else None
        counts[metric] = len(v)
    grouped = collect(rows)
    return dict(comparable_n=len(grouped), completed_n=int(sum(values(rows, "completed").values())),
                turns=sum(map(len, grouped.values())), denominators=counts, **result)


def paired(left, right, *, n_boot=1000, seed=42):
    """Return both arm intervals and the paired right-minus-left interval on identical observations."""
    result = {}
    for metric, field in METRICS.items():
        a, b = values(left, field), values(right, field)
        keys = sorted(a.keys() & b.keys())
        if not keys:
            result[metric] = dict(n=0, paired_tasks=0)
            continue
        ids, idx = np.unique([k[0] for k in keys], return_inverse=True)
        n = len(ids)
        draws = np.random.default_rng(seed).integers(0, n, size=(n_boot, n))
        def estimate(data):
            v = np.array([data[k] for k in keys])
            if metric == "budget_recompute_max_error_yuan":
                maxima = np.zeros(n)
                np.maximum.at(maxima, idx, v)
                samples = maxima[draws].max(axis=1)
            else:
                samples = np.bincount(idx, weights=v)[draws].sum(axis=1)
                if metric != "total_tokens":
                    samples /= np.bincount(idx)[draws].sum(axis=1)
            return reducer(metric)(v).item(), samples
        x, xs = estimate(a)
        y, ys = estimate(b)
        ci = lambda z: np.quantile(z, [.025, .975]).tolist()
        result[metric] = dict(n=len(keys), paired_tasks=n, left=x, right=y, delta=y-x,
                              left_ci95=ci(xs), right_ci95=ci(ys), delta_ci95=ci(ys-xs))
    return result
