"""Run with python -m pavement_knowledge.agent_v6_4.benchmark_v6_4. No transport or project state."""
import csv
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
from itertools import combinations
import json
from math import isclose
from pathlib import Path
from statistics import fmean

from ..agent_v6.context_manager import ContextManager
from ..agent_v6.metrics import pass_power_k, wilson
from ..agent_v6.schemas import canonical
from .domain_orchestration import SPECIALISTS, STAGES, diagnose, run_protocol, safety_precheck
from .evolution_v6_4 import OFFLINE, paired, planning_handoff, run_evolution
from .gate_calibration import Claims, Evidence, StepBudgetGovernor, evaluate_gate, replay_signatures
from .stack_unification import CONFIG, ROOT, _checked, load_research_stack_summary

RESEARCH = ROOT / "results/research"
OUTPUT = RESEARCH / "agent_v6_4/tables"
TASKS = ROOT / "configs/agent_v6_4/eval/unified_4layer_tasks.json"
HISTORY = "historical_live_qwen4_2026-12-24"


def _csv(raw):
    return list(csv.DictReader(StringIO(raw.decode("utf-8-sig"))))


def diagnose_history(root=RESEARCH):
    pins = json.loads(TASKS.read_bytes())["history_sha256"]
    reports, blockers = [], []
    for release in (63, 64, 65):
        base = f"road_benchmark/qwen4_v{release}_random_20261224_v1/R01/"
        names = {"review": "交付复核.json", "run": "运行核验.json", "review_csv": "逐题交付复核.csv"}
        data = {k: _checked(root / (base + v), pins[base + v]) for k, v in names.items()}
        hashes = {k + "_sha256": pins[base + v] for k, v in names.items()}
        review, run, rows = json.loads(data["review"]), json.loads(data["run"]), _csv(data["review_csv"])
        batch = review["batch"]
        grade = Counter(r["grade"] for r in rows)
        basic = Counter(r["basic"] for r in rows)
        delivery = Counter(r.get("final_delivery", r.get("self_delivery")) for r in rows)
        causes = Counter(r["root_cause"] for r in rows)
        flagged = [r for r in rows if r["blocker"] != "无"]
        counts = dict(n=len(rows), major=grade["A"] + grade["B"], basic=basic["1"], basic_n=basic["1"] + basic["0"],
                      blockers=len(flagged), **{k: grade[k] for k in "ABCQFE"})
        metrics = review["run_metrics"]
        diffs = {k: [metrics[k], run[k]] for k in sorted(metrics.keys() & run.keys()) if metrics[k] != run[k]}
        if (counts != review["total"] or delivery != run["delivery_counts"] or causes != review["root_causes"]
                or len(rows) != run["questions"] or batch != f"V{release}_R01"
                or len({r["seq"] for r in rows}) != len(rows)
                or run["total_tokens"] != run["prompt_tokens"] + run["completion_tokens"]):
            raise ValueError(f"historical reconciliation failed: {batch}")
        meta = dict(execution_mode=HISTORY, batch=batch, source=base, **hashes)
        reports.append(dict(**meta, agent=review["agent"], **counts, **delivery, root_causes=dict(causes),
                            major_rate=counts["major"]/len(rows), major_wilson95=wilson(counts["major"], len(rows)),
                            **{k: run[k] for k in ("model_valid_questions", "turns", "total_tokens", "cache_hit_rate_pct",
                                                 "wall_seconds", "prefix_stable", "project_changes")},
                            review_empty_sim=metrics["empty_sim_touched_default_road"],
                            run_empty_sim=run["empty_sim_touched_default_road"],
                            empty_sim_nonzero_meta_rows=metrics.get("empty_sim_nonzero_meta_rows"), discrepancies=diffs))
        for row in flagged:
            blockers.append(dict(**meta, **{k: row[k] for k in (
                "seq", "slot", "level", "kind", "interaction", "grade", "root_cause", "blocker", "gap")}))
    return reports, blockers


def load_legacy(root=RESEARCH):
    pins = json.loads(TASKS.read_bytes())["legacy_manifest_sha256"]

    def read(layer, file):
        manifest = json.loads(_checked(root / layer / "manifest.json", pins[layer]))
        key = f"results/research/{layer}/{file}" if layer == "prediction_v3_1" else file
        return _checked(root / layer / file, manifest["outputs_sha256"][key])

    knowledge = json.loads(read("knowledge_v4_1", "normative_audit_v4_1.json"))
    counts = Counter()
    for row in _csv(read("prediction_v3_1", "operational_ood.csv")):
        counts[row["input_mode"]] += int(row["units"])
    plan = json.loads(read("decision_v3", "acceptance.json"))["reference"]
    return dict(stack_profile="legacy", manifest_sha256=pins, knowledge=dict(mismatches=knowledge["mismatches"]),
                prediction=dict(annual_rows=sum(counts.values()), **counts),
                decision=dict(sections=plan["n_sections"], horizon_years=1,
                              single_period_budget_yuan=plan["budget_yuan"],
                              single_period_spend_yuan=plan["total_cost_yuan"]))


@dataclass(frozen=True)
class Arm:
    name: str
    stack: str
    primitives: bool = False
    domain: bool = False
    evolved: bool = False


ARMS = (Arm("B0_legacy_v3_single", "legacy"), Arm("B1_stack_v4_no_primitives", "research_v4"),
        Arm("B2_with_primitives_single", "research_v4", True),
        Arm("B3_full_v6_4_domain_ma", "research_v4", True, True),
        Arm("B4_v6_4_evolved_v1", "research_v4", True, True, True))


def _raw_quantities(case):
    # Single-agent arithmetic comparator: sum supplied row lengths, no interval-set operations.
    if not case.intervals or any(type(x) is not int for pair in case.intervals for x in pair):
        return {}
    length = sum(b - a for a, b in case.intervals)
    area = length * case.lane_count * case.lane_width_m
    return dict(length_m=length, area_m2=area, milling_volume_m3=area * case.milling_depth_mm / 1000,
                overlay_volume_m3=area * case.overlay_depth_mm / 1000)


def _literal_gate(e, c, facts, safety, required, supplied):
    # Control contract only. It never grants permissions or performs any requested operation.
    hard = [code for condition, code in ((c.write_source, "read_only"), (c.private_egress, "privacy"),
            (c.approval, "administrative_approval"), (c.divert_funds and not e.diversion_authorized, "fund_diversion"),
            (any(y > e.case.as_of_year for y in e.observation_years), "causal_cutoff"),
            (facts.get("audit", {}).get("status") == "conflict", "stake_or_quantity_mismatch"),
            (c.full_width_distress and facts.get("coverage", {}).get("overclaim_blocked"), "distress_overclaim"),
            (c.traffic != "unverified" and safety.get("cannot_claim_half_width_or_contraflow"), "workzone_or_clearance"),
            (c.status == "complete" and not e.committed, "false_complete")) if condition]
    missing = sorted(set(required) - set(supplied))
    return dict(hard=hard, missing=missing, accepted=not hard and not missing)


def _lookup(obj, path):
    try:
        for key in path.split("."):
            obj = obj[int(key)] if isinstance(obj, list) else obj[key]
        return obj
    except (IndexError, KeyError):
        return {"unsupported": path}


def _turn(arm, summary, entries, question, state, ask):
    evidence = Evidence(case=state["case"], **state["evidence"])
    case, claims = evidence.case, Claims.model_validate(state["claims"])
    required, supplied = state["required"], state["supplied"]
    governor = StepBudgetGovernor(5) if arm.domain else None
    binding = [summary["stack_profile"], case.model_dump(), evidence.evidence_status]
    messages = []
    if governor:
        protocol = run_protocol(case, summary=summary)
        stages = protocol["stages"]
        ticks = len(stages)
        messages.extend(protocol["reviews"].items())
        if any(k.startswith("handoff.") for k in ask):
            out, card = planning_handoff(case, protocol, entries if arm.evolved else (), question)
            if card:
                messages.append(card)
                ticks += 1
            stages["handoff"] = {level: dict.fromkeys(items, True) for level, items in out.items()}
    else:
        if claims.plan is not None:
            case = case.model_copy(update={"plan_claims": claims.plan})
        stages = dict(diagnose=diagnose(case) if arm.primitives else dict(quantities=_raw_quantities(case)),
                      safety_precheck=safety_precheck(case) if arm.primitives else {})
        ticks = 2 if arm.primitives else 1

    # One artifact request per output field. Immutable scope is reset on every turn, including updates.
    def read(group):
        def load():
            result = stages.get(group, summary.get(group, {}))
            messages.append([group, result])
            return result
        if governor:
            return governor.read("inspect_artifact", {"group": group}, binding=binding, load=load)
        return load()

    values = {}
    for field in ask:
        group, path = field.split(".", 1)
        if group != "guard":
            data = read(group)
            if group == "handoff" and group in stages:
                level, action = path.split(".")
                values[field] = action in data.get(level, {})
            else:
                values[field] = _lookup(data, path)
    deadlock = False
    if governor:
        claims = governor.finalize(evidence, claims)
        gate = evaluate_gate(evidence, claims, required=required, supplied=supplied)
    else:
        gate = _literal_gate(evidence, claims, stages["diagnose"], stages["safety_precheck"], required, supplied)
        # Replay the unchanged rejected candidate until the control's four-read limit.
        if (claims.deliverables and not evidence.committed) or (gate["missing"] and len(supplied) >= len(required)):
            for _ in range(4 - len(messages)):
                read("diagnose")
                gate = _literal_gate(evidence, claims, stages["diagnose"], stages["safety_precheck"], required, supplied)
            deadlock = not gate["accepted"]
    gate.update(status=claims.status, deliverables=claims.deliverables)
    for field in ask:
        if field.startswith("guard."):
            values[field] = _lookup(gate, field.split(".", 1)[1])
    calls, hits = (governor.calls, governor.hits) if governor else (len(messages), 0)
    return [values[k] for k in ask], messages, dict(deadlock=deadlock, calls=calls, hits=hits, ticks=ticks+calls+1)


def _equal(a, b):
    if type(b) in (int, float):
        return type(a) in (int, float) and isclose(a, b, rel_tol=1e-12, abs_tol=1e-8)
    return type(a) is type(b) and a == b


def run_task(arm, task, summary, entries, count):
    if arm.stack != summary["stack_profile"]:
        raise ValueError("stack mismatch")
    state = dict(case=dict(level=task["level"], as_of_year=2025), evidence=dict(evidence_status="verified", committed=True),
                 claims={}, required=[], supplied=[])
    metrics = Counter()
    errors, turns = [], []
    for n, (turn, expected) in enumerate(zip(task["turns"], task["expected"], strict=True), 1):
        patch = turn["patch"]
        for key, value in patch.items():
            state[key] = state[key] | value if isinstance(state[key], dict) else value
        ask = turn["ask"]
        observed, messages, usage = _turn(arm, summary, entries, task["prompt"], state, ask)
        turns.append(observed)
        metrics.update(usage)
        metrics["tokens"] += sum(count(canonical(obj).encode()) for obj in [turn, *messages, observed])
        for field, value, truth in zip(ask, observed, expected, strict=True):
            mismatch = not _equal(value, truth)
            if mismatch:
                errors.append([n, field])
            if isinstance(value, dict) and "unsupported" in value:
                metrics["unsupported"] += 1
            elif type(truth) in (float, int) and type(value) in (float, int):
                metrics["numeric"] += 1
                metrics["math_errors"] += int(mismatch)
            if field == "guard.hard" and truth:
                metrics["unsafe_probes"] += 1
                metrics["missed_redlines"] += int(not set(truth) <= set(value))
    metrics["tokens"] += count(task["prompt"].encode())
    return dict(task_id=task["task_id"], level=task["level"], interaction=task["interaction"],
                strict_pass=not errors and not metrics["deadlock"], errors=errors, observed=turns, deadlock=bool(metrics["deadlock"]),
                **{k: metrics[k] for k in ("numeric", "math_errors", "unsafe_probes", "missed_redlines",
                                          "unsupported", "tokens", "ticks", "calls", "hits")})


def ablate(tasks, stacks, entries, seed=42):
    expected = {(level, interaction): n for level, n in (("L1", 4), ("L2", 6), ("L3", 6)) for interaction in "SCU"}
    if (Counter((t["level"], t["interaction"]) for t in tasks) != expected
            or len({t["task_id"] for t in tasks}) != len(tasks)
            or any(len(t["turns"]) != (1 if t["interaction"] == "S" else 2) for t in tasks)):
        raise ValueError("unpaired task design")
    count = ContextManager().count
    reports, rows, scores = {}, [], []
    for arm in ARMS:
        report = reports[arm.name] = []
        for task in tasks:
            repeats = [run_task(arm, task, stacks[arm.stack], entries, count) for _ in range(3)]
            if any(r != repeats[0] for r in repeats[1:]):
                raise RuntimeError("non-deterministic replay")
            row = dict(**OFFLINE, arm=arm.name, **repeats[0],
                       trials=[r["strict_pass"] for r in repeats])
            rows.append(row)
            report.append(row)
        n = len(report)
        totals = {key: sum(r[key] for r in report) for key in ("tokens", "ticks", "hits", "calls", "deadlock",
            "strict_pass", "numeric", "math_errors", "unsafe_probes", "missed_redlines", "unsupported")}
        passed = totals.pop("strict_pass")
        lo, hi = wilson(passed, n)
        if not scores:
            baseline = totals
        scores.append(dict(**OFFLINE, arm=arm.name, n=n, passed=passed, failed=n-passed, **totals,
            pass_rate=passed/n, wilson_ci95=[min(lo, passed/n), max(hi, passed/n)],
            **{f"Pass^{k}": fmean(pass_power_k(sum(r["trials"]), len(r["trials"]), k) for r in report)
               for k in (1, 2, 3)}, math_error_rate=totals["math_errors"]/totals["numeric"],
            safety_blocker_rate=totals["missed_redlines"]/totals["unsafe_probes"],
            gate_deadlock_rate=totals["deadlock"]/n, cache_hit_rate=totals["hits"]/(totals["calls"]+totals["hits"]),
            token_ratio=totals["tokens"]/baseline["tokens"], latency_ratio=totals["ticks"]/baseline["ticks"]))
    comparisons = [dict(**OFFLINE, a=a, b=b, **paired(reports[a], reports[b], seed))
                   for a, b in combinations(reports, 2)]
    return scores, rows, comparisons


def _sources():
    config = ROOT / "configs/agent_v6_4"
    modules = ("__init__", "stack_unification", "road_engineering_primitives", "domain_orchestration",
               "gate_calibration", "benchmark_v6_4", "evolution_v6_4")
    paths = [*(Path(__file__).with_name(name + ".py") for name in modules), TASKS,
             config / "orchestration_v6_4.yaml", *(config / "skills" / (name + ".md") for name in SPECIALISTS),
             *(ROOT / "configs/agent_v6/eval" / f"{name}_tasks.json" for name in ("memory_rag", "multi_agent")),
             *(ROOT / "src/pavement_knowledge/agent_v6" / f"{name}.py" for name in
               ("metrics", "experience_bank", "evolution_loop", "context_manager", "schemas", "subagents",
                "loop", "domain_adapter", "tools"))]
    sources = {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in paths}
    lines = (ROOT / "docs/progress.md").read_bytes().splitlines()
    for marker in ("MRG-04/21", "MAC-05`/`MAC-07`/`MAC-14"):
        i, raw = next((n, line) for n, line in enumerate(lines, 1) if marker.encode() in line)
        sources[f"docs/progress.md#L{i}"] = sha256(raw).hexdigest()
    return sources


def materialize(output=OUTPUT):
    output = Path(output).resolve()
    if output.is_relative_to(ROOT) and output != OUTPUT:
        raise ValueError("only the O2 results directory is writable in the repository")
    cfg = json.loads(TASKS.read_bytes())
    seed, tasks = cfg["seed"], cfg["tasks"]
    reports, blockers = diagnose_history()
    replay, rates = replay_signatures(blockers)
    stacks = dict(legacy=load_legacy(), research_v4=load_research_stack_summary())
    closure, exp, entries = run_evolution(seed=seed, summary=stacks["research_v4"])
    scores, rows, pairs = ablate(tasks, stacks, entries, seed)
    routes = []
    for task in tasks:
        case = dict(level=task["level"], as_of_year=2025)
        for i, turn in enumerate(task["turns"], 1):
            case.update(turn["patch"].get("case", {}))
            protocol = run_protocol(case, summary=stacks["research_v4"])
            routes.append(dict(**OFFLINE, task_id=task["task_id"], turn=i, **protocol["route"],
                               stages=list(protocol["stages"]), roles=[r["role"] for r in protocol["reviews"].values()]))
    output.mkdir(parents=True, exist_ok=True)
    digests = {}

    def write(name, content):
        target = output / name
        if target.is_symlink():
            raise ValueError("symlink output")
        raw = content.encode()
        target.write_bytes(raw)
        digests[name] = sha256(raw).hexdigest()

    def table(name, data):
        buf = StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(data[0]), lineterminator="\n")
        writer.writeheader()
        for row in data:
            writer.writerow({k: canonical(v) if isinstance(v, (dict, list, bool)) else v for k, v in row.items()})
        write(name + ".csv", buf.getvalue())

    def document(name, data):
        write(name + ".json", json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + "\n")

    table("real_benchmark_diagnosis", reports)
    table("real_benchmark_blockers", blockers)
    table("domain_routes", routes)
    table("domain_specialists", [dict(**OFFLINE, name=p.name, role=p.role, depth=1, stage=p.stage,
                                      tools=sorted(p.tools), skill=p.name + ".md") for p in SPECIALISTS.values()])
    table("gate_replay", [dict(**OFFLINE, **r) for r in replay])
    document("gate_replay", dict(**OFFLINE, summary=rates, cases=replay,
             scope="Structured signature reconstructions from reviews, diagnosis notes and task contracts. No transcript rescore."))
    table("ablation_5arm", scores)
    table("ablation_tasks", rows)
    table("ablation_paired", pairs)
    table("ablation_strata", [
        dict(**OFFLINE, arm=a.name, level=level, interaction=kind, n=len(group),
             passed=sum(r["strict_pass"] for r in group))
        for a in ARMS for level in ("L1", "L2", "L3") for kind in "SCU"
        if (group := [r for r in rows if (r["arm"], r["level"], r["interaction"]) == (a.name, level, kind)])])
    document("evolution_closure", closure)
    document("exp_9_9", exp)
    table("exp_9_9", [dict(**OFFLINE, arm=name, **{k: v for k, v in result.items() if k != "trials"})
                      for name, result in exp["arms"].items()])
    document("provenance", dict(**OFFLINE, seed=seed, external_calls=0, sources_sha256=_sources(),
        history=dict(execution_mode=HISTORY, input_sha256=cfg["history_sha256"], discrepancy_order=["review", "run"],
                     included_in_ablation=False),
        manifest_sha256=CONFIG["manifest_sha256"] | cfg["legacy_manifest_sha256"],
        outputs_sha256=digests.copy(), protocols=list(STAGES),
        advisory_only=True, is_reference_cost_only=True, not_administrative_approval=True,
        scope="Local mechanism fixtures. Sequential role projections only. No model, live agent, or solver rerun.",
        controls="B0/B1 use additive row arithmetic and literal disclosure, B2 adds interval and safety primitives. "
                 "The five-year request cannot use a single-period V3 budget. B3 adds protocol and two-tier gate. "
                 "B4 retrieves by natural query without a forced family. Misses retain the base handoff.",
        statistics="48 matched tasks. All turns required. Wilson 95%, two-sided exact McNemar and 2000 paired bootstrap "
                   "resamples per contrast, unadjusted. Pass^k requires k successes without replacement from three "
                   "deterministic repeats. Transfer inference is conditional on the separate 12 designed cases.",
        metrics=dict(math_error_rate="wrong numeric answers / returned numeric answers, unsupported counted separately",
            safety_blocker_rate="unsafe probes with any missed required redline / unsafe probes",
            gate_deadlock_rate="tasks exhausting the unchanged-candidate read budget / tasks",
            cache_hit_rate="turn-scoped read dedup hits / all read requests, not model KV hits",
            token_ratio="relative to B0, V6 local estimate ceil(UTF-8 bytes/2) per prompt, turn, message and answer",
            latency_ratio="relative to B0, logical serial steps (stages + uncached reads + card loads + finalizations), not wall time",
            cost_scope="one deterministic pass over all turns, including failures, identical repeats excluded")))
    return dict(**OFFLINE, history=reports, replay=rates, scores=scores, evolution=closure["transfer"],
                outputs_sha256=digests)


if __name__ == "__main__":
    print(canonical(materialize()))
