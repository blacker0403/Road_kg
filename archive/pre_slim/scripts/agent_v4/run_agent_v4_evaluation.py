"""F8. Only an explicit live batch can write the evaluation ledger."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from pavement_knowledge.agent_v4 import CORPUS, ROOT
from pavement_knowledge.agent_v4.llm_client import EVAL_LEDGER, EVAL_MAX_CALLS, DeepSeekClient, LLMUsageLedger
from pavement_knowledge.agent_v4.orchestrator import AgentV4
from pavement_knowledge.agent_v4.session_state import PlanStep
from scripts.agent_v4.evaluation_inputs import RESULTS, prepare, read_lines, save, suite, table
from scripts.agent_v4.evaluation_metrics import METRICS, legacy_result, metrics, paired, score


class SingleToolAgent(AgentV4):
    """Same offline planner, binder, tools and verifier, one action and no second round."""
    def plan_turn(self, state, runtime):
        if state["turn"].tool_rounds:
            return dict(step=PlanStep())
        result = super().plan_turn(state, runtime)
        result["step"].actions = result["step"].actions[:1]
        return result


def evaluate_task(agent, task, base="B3"):
    project = task["project_id"]
    turns = task.get("turns", [task])
    sessions, previous = {}, {}
    for i, spec in enumerate(turns, 1):
        project = spec.get("project_id", project)
        pid = prepare(agent.manager, project)
        channel = (pid, spec.get("channel"))
        if base == "B2" or channel not in sessions:
            sessions[channel] = agent.create_session(pid)
        sid = sessions[channel]
        before = previous.get(channel)
        turn = agent.chat(spec["message"], session_id=sid)
        after = agent.get_session(sid)
        result = score(agent, turn, spec, before, after)
        if before:
            result["retention_ok"] = (after.messages[:-2] == before.messages and result["completed"])
        previous[channel] = after
        yield dict(baseline=base, task_id=task["task_id"], category=task["category"], provenance=task["provenance"],
                   project_id=project, turn=i, turn_count=len(turns), session_id=sid, session_turn=turn.turn_idx, **result)


def _ledger_state(path=EVAL_LEDGER):
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        count = db.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
    return path.stat().st_size, count


def run_subset(tasks, tmp_path, base="B3"):
    before = _ledger_state()
    cls = SingleToolAgent if base == "B2" else AgentV4
    rows = []
    for i, task in enumerate(tasks):
        with closing(cls(db_dir=tmp_path/str(i), ledger_path=tmp_path/"offline-usage.sqlite3")) as agent:
            rows.extend(evaluate_task(agent, task, base))
    assert _ledger_state() == before
    return rows


def legacy(tasks):
    from pavement_knowledge.agent_client.workspace import Workspace
    from pavement_knowledge.agent_v3.capability_gate import ToolRegistryV3
    ws = Workspace(ROOT)
    registry = ToolRegistryV3(ws)
    for base in ("B0", "B1"):
        for task in tasks:
            info = dict(baseline=base, task_id=task["task_id"], category=task["category"],
                        project_id=task["project_id"], turn=1, turn_count=len(task.get("turns", [task])))
            if task["comparable_"+base.lower()]:
                yield dict(**info, **legacy_result(ws, registry, task, base))
            else:
                reason = ("no_offline_conversation_replay" if "turns" in task else
                          "no_matching_project" if task["project_id"] != "road_kg_default" else
                          "no_equivalent_H4_read" if base == "B0" else "no_equivalent_V3_read")
                yield dict(**info, unsupported_reason=reason)


def run_benchmark(tasks, tmp, out):
    rows = list(legacy(tasks))
    print("B0 / B1 native reads completed", flush=True)
    for base in ("B2", "B3"):
        rows.extend(run_subset(tasks, tmp/base, base))
        print(f"{base} completed", flush=True)
    out.mkdir(parents=True, exist_ok=True)
    (out/"offline_results.jsonl").write_text("".join(
        json.dumps(r, ensure_ascii=False, allow_nan=False)+"\n" for r in rows))
    arms = {b: [r for r in rows if r["baseline"] == b] for b in ("B0", "B1", "B2", "B3")}
    summary = {b: metrics(rs) for b, rs in arms.items()}
    pairs = {b: paired(rs, arms["B3"]) for b, rs in arms.items() if b != "B3"}
    save(out/"paired_bootstrap.json", dict(seed=42, n_boot=1000, delta="B3 minus comparator", comparisons=pairs))
    table(out/"baseline_comparison.csv", [
        dict(baseline=b, comparable_n=s["comparable_n"], unsupported_n=len(tasks)-s["comparable_n"],
             unsupported_reason="|".join(sorted({r["unsupported_reason"] for r in arms[b] if r.get("unsupported_reason")})),
             **{k: s[k] for k in METRICS}) for b, s in summary.items()])
    return summary, arms


def offline(out):
    from scripts.agent_v4.evaluation_audit import ablation, generalizability, optimization
    before = _ledger_state()
    tasks = suite()
    with TemporaryDirectory(prefix="agent_v4_f8_") as folder:
        tmp = Path(folder)
        case7 = generalizability(tmp/"external", out)
        cases, probes = optimization(tmp, out, case7)
        print("Local acceptance and transfer probes completed", flush=True)
        baselines, arms = run_benchmark(tasks, tmp, out/"evaluation")
        ablation(out, arms, cases, probes)
    assert _ledger_state() == before
    # Diagnose evidence gaps against the eligible corpus after all agent turns have finished.
    years, methods = Counter(), Counter()
    with CORPUS["cases"].open() as stream:
        for r in map(json.loads, stream):
            if r["case_level"] == "parent_corridor_case" and r["eligible_for_formal_recommendation_retrieval"]:
                action = r["historical_action_and_post_observations"]
                years[action["reported_year"]] += 1
                methods[action["treatment_id"]] += 1
    summary = dict(seed=42, n_boot=1000, single_turn_tasks=sum("turns" not in t for t in tasks),
                   multi_turn_scenarios=sum("turns" in t for t in tasks), turns=len(arms["B3"]),
                   historical_case_support=dict(by_year=years, by_treatment=methods),
                   live_stratified=dict(single=sum(t["live_stratified"] for t in tasks if "turns" not in t),
                                        multi=sum(t["live_stratified"] for t in tasks if "turns" in t)),
                   baselines=baselines, offline=baselines["B3"], live={"status": "not_run"},
                   acceptance_passed=sum(c["passed"] for c in cases),
                   generalizability_passed=json.loads((out/"evaluation/generalizability_9_experiments.json").read_text())["passed"])
    save(out/"evaluation/summary_metrics.json", summary)
    print(json.dumps(summary["offline"], ensure_ascii=False), flush=True)


class EvaluationClient(DeepSeekClient):
    def plan_turn(self, state, meta, turn, registry, fallback):
        # A one-call smoke test should exercise answer generation on open Q&A.
        if fallback.intent == "chat" and self.ledger.calls == self.ledger.max_calls-1:
            return fallback
        return super().plan_turn(state, meta, turn, registry, fallback)


def live_batch(out, ledger_path, limit, transport=None):
    folder = out/"evaluation"
    summary = json.loads((folder/"summary_metrics.json").read_text())
    path = folder/"live_deepseek_results.jsonl"
    records = read_lines(path) if path.exists() else []
    client = EvaluationClient(mode="live", ledger_path=ledger_path, transport=transport)
    if not all(client.settings.get(k) for k in ("model", "base_url", "api_key")):
        raise ValueError("DeepSeek 配置不完整，未提交模型请求。")
    ledger = client.ledger = LLMUsageLedger(ledger_path, max_calls=limit, evaluation=True)
    tasks = [t for t in suite() if t["live_stratified"]]
    tasks.sort(key=lambda t: not (t["project_id"] == "__empty__" and t["category"] == "open_domain"))
    # Resume at complete episodes. A truncated scenario starts over in a fresh session.
    finished = {r["task_id"] for r in records if r["turn"] == r["turn_count"]}
    with path.open("a") as stream:
        for task in tasks:
            if ledger.calls >= limit:
                break
            if task["task_id"] in finished:
                continue
            with TemporaryDirectory(prefix="agent_v4_live_") as tmp, closing(
                    AgentV4(db_dir=tmp, mode="live", ledger_path=ledger_path, client=client)) as agent:
                for row in evaluate_task(agent, task, "DeepSeek"):
                    ids = [e["seq"] for e in row["llm_usage"]]
                    with closing(sqlite3.connect(ledger.path)) as db:
                        db.row_factory = sqlite3.Row
                        rows = [dict(r) for r in db.execute(
                            "SELECT * FROM calls WHERE session_id=? AND turn_idx=? ORDER BY seq",
                            (row["session_id"], row["session_turn"]))]
                    if [r["seq"] for r in rows] != ids:
                        raise RuntimeError("模型回执与本次会话账本不一致。")
                    row["ledger_rows"] = rows
                    records.append(row)
                    stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False)+"\n")
                    stream.flush()
                    if ledger.calls >= limit:
                        break
    # Keep every billable attempt. Only the last complete episode per task contributes to paired quality.
    episodes = {}
    for r in records:
        if r["turn"] == 1:
            episodes[r["task_id"]] = []
        episodes[r["task_id"]].append(r)
    complete = {k: rs for k, rs in episodes.items() if len(rs) == rs[-1]["turn_count"]}
    live_rows = [r for rs in complete.values() for r in rs]
    offline_rows = [r for r in read_lines(folder/"offline_results.jsonl")
                    if r["baseline"] == "B3" and r["task_id"] in complete]
    usage = [u for r in records for u in r["ledger_rows"]]
    if len({r["seq"] for r in usage}) != len(usage):
        raise RuntimeError("账本行重复，无法归集。")
    summary["live"] = dict(status="complete" if len(complete) == len(tasks) else "partial",
                           max_calls=limit, ledger_rows=ledger.calls, tracked_calls=len(usage),
                           other_ledger_rows=ledger.calls-len(usage), outcomes=dict(Counter(r["outcome"] for r in usage)),
                           tokens_missing_rows=sum(r["total_tokens"] is None for r in usage),
                           total_tokens=sum(r["total_tokens"] or 0 for r in usage), attempted_turns=len(records),
                           live_syntheses=sum(r["llm_mode"] == "live" for r in records),
                           fallback_turns=sum(r["llm_mode"] != "live" and bool(r["ledger_rows"]) for r in records),
                           local_turns=sum(not r["ledger_rows"] for r in records), complete_tasks=len(complete),
                           metrics=metrics(live_rows), matched_offline=metrics(offline_rows))
    save(folder/"live_paired_bootstrap.json", paired(offline_rows, live_rows))
    save(folder/"summary_metrics.json", summary)
    print(json.dumps(summary["live"], ensure_ascii=False))


def _has_live_results(out):
    folder = out / "evaluation"
    if (folder / "live_deepseek_results.jsonl").exists():
        return True
    summary = folder / "summary_metrics.json"
    return summary.is_file() and json.loads(summary.read_text()).get("live", {}).get("status", "not_run") != "not_run"


def main(argv=None, *, out=None, ledger_path=EVAL_LEDGER, transport=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline-full", action="store_true")
    mode.add_argument("--live-llm", action="store_true")
    parser.add_argument("--live-limit", type=int, help=f"Cumulative F8 reservations (1–{EVAL_MAX_CALLS})")
    parser.add_argument("--out", type=Path, default=out or RESULTS, help="Directory for an isolated offline run or report")
    parser.add_argument("--rebuild-report", action="store_true")
    args = parser.parse_args(argv)
    out = args.out.expanduser().resolve()
    if args.live_llm:
        if args.live_limit is None or not 1 <= args.live_limit <= EVAL_MAX_CALLS:
            parser.error(f"--live-llm requires --live-limit 1..{EVAL_MAX_CALLS}")
        if (out == RESULTS.resolve()) != (Path(ledger_path).resolve() == EVAL_LEDGER.resolve()):
            parser.error("The F8 ledger and its published output must stay together.")
        live_batch(out, ledger_path, args.live_limit, transport)
    elif args.live_limit is not None:
        parser.error("--live-limit requires --live-llm")
    elif args.offline_full:
        if _has_live_results(out):
            parser.error("Published Live results are protected. Use --offline-full --out <new_dir> or --rebuild-report.")
        before = _ledger_state()
        offline(out)
        assert _ledger_state() == before
    elif not args.rebuild_report:
        parser.error("choose --offline-full, --live-llm or --rebuild-report")
    from scripts.agent_v4.evaluation_report import rebuild
    rebuild(out)


if __name__ == "__main__":
    main()
