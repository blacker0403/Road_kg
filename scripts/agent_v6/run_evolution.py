"""宿主离线进化控制面。默认仅分析或评估，发布须指定提案和审核人。"""
import argparse
import json
import os
from pathlib import Path
import sqlite3

from pavement_knowledge.agent_v6 import evolution_loop as evo
from pavement_knowledge.agent_v6.artifact_store import state_path
from pavement_knowledge.agent_v6.experience_bank import ExperienceBank
from pavement_knowledge.agent_v6.transport import InferenceError


def _run(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--analyze", nargs="+", type=Path, metavar="REPORT")
    action.add_argument("--propose", action="store_true")
    action.add_argument("--evaluate", metavar="PROPOSAL_ID")
    action.add_argument("--sleep-cycle", action="store_true")
    action.add_argument("--exp-9-9", dest="experiment", action="store_true")
    action.add_argument("--evolution-list", action="store_true")
    action.add_argument("--evolution-approve", metavar="PROPOSAL_ID")
    action.add_argument("--evolution-reject", metavar="PROPOSAL_ID")
    action.add_argument("--evolution-rollback", metavar="POLICY_VERSION")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--evolution-db", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--signals", type=Path)
    parser.add_argument("--cluster-index", type=int)
    parser.add_argument("--reports", type=Path, nargs="+")
    parser.add_argument("--min-cluster-size", type=int, default=2)
    parser.add_argument("--target")
    parser.add_argument("--reviewer")
    parser.add_argument("--reason")
    parser.add_argument("--mode", choices=["offline", "qwen"], default="offline")
    parser.add_argument("--proposer", choices=["offline", "qwen"], default="offline")
    parser.add_argument("--batch-id", default="default")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--surge", action="store_true")
    parser.add_argument("--max-calls", type=int, default=60)
    args = parser.parse_args(argv)
    if args.propose and not args.signals or args.evolution_approve and not args.reviewer or args.evolution_reject and not args.reason:
        parser.error("提议须提供 --signals，审批须提供 --reviewer，拒绝须提供 --reason")
    if args.min_cluster_size < 1 or (args.cluster_index or 0) < 0 or not 1 <= args.max_calls <= 500:
        parser.error("请核对失败簇阈值、索引和调用额度")
    state = args.state_dir or (args.evolution_db.parent if args.evolution_db else None) or args.output_dir
    if state is None:
        parser.error("请选择独立的 --state-dir、--evolution-db 或 --output-dir")
    out = state_path(args.output_dir or state / "evolution-results", "signals.json").parent
    connection = dict(surge=args.surge, max_calls=args.max_calls, batch_id=args.batch_id)
    run = dict(mode=args.mode, seed=args.seed, **connection)
    if args.experiment:
        return evo.run_exp_9_9(out, **run)
    bank = ExperienceBank(state, evolution_db=args.evolution_db)
    if args.analyze:
        signals = evo.extract_evolution_signals(args.analyze, bank=bank)
        drafts = evo.build_regression_candidates(signals, out / "drafts", min_cluster_size=args.min_cluster_size)
        evo._write(out, "signals.json", signals)
        return signals | dict(draft_count=len(drafts))
    if args.propose:
        signals = evo._read(args.signals)
        clusters = signals["clusters"]
        index = args.cluster_index
        if index is None:
            index = max((i for i, row in enumerate(clusters) if row["root_cause"] in
                         {"knowledge_gap", "skill_or_prompt_patch"}), key=lambda i: clusters[i]["count"], default=None)
        if index is None or index >= len(clusters):
            parser.error("没有对应的可用失败簇")
        return evo.propose_candidate(bank, clusters[index],
                                     passing_traces=signals["passing_traces"], proposer=args.proposer,
                                     target=args.target, **connection)
    if args.evaluate:
        result = evo.EvolutionReleaseGate(bank, **run).evaluate(args.evaluate)
        evo._write(out, "verdict.json", result)
        return result
    if args.sleep_cycle:
        result = evo.run_sleep_cycle(bank, args.reports or (), state_dir=state, proposer=args.proposer,
                                     min_cluster_size=args.min_cluster_size, **run)
        evo._write(out, "sleep_cycle.json", result)
        return result
    if args.evolution_list:
        return dict(policy_version=bank.policy().policy_version, proposals=evo.list_proposals(bank))
    if args.evolution_reject:
        return evo.reject_proposal(bank, args.evolution_reject, reason=args.reason, reviewer=args.reviewer)
    snap = (evo.approve_proposal(bank, args.evolution_approve, reviewer=args.reviewer) if args.evolution_approve
            else evo.rollback_policy(bank, args.evolution_rollback))
    return dict(policy_version=snap.policy_version, experience_version=snap.experience_version,
                active_ids=[entry.entry_id for entry in snap.entries], sha256=snap.digest)


def main(argv=None):
    previous = os.umask(0o077)
    try:
        print(json.dumps(_run(argv), ensure_ascii=False, allow_nan=False))
    finally:
        os.umask(previous)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, sqlite3.Error, InferenceError) as exc:
        # Never include a provider error, path, rejected value, or validation payload in console logs.
        raise SystemExit(f"进化操作未执行（{type(exc).__name__}）") from None
