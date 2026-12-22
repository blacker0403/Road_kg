"""Evaluate native V6 trajectories or compare two aligned reports. Offline by default."""
import argparse
import json
import os
from pathlib import Path

from pavement_knowledge.agent_v6.artifact_store import state_path
from pavement_knowledge.agent_v6.eval_harness import (SUITES, _archive_report, _display, _write, evaluation_policy, run_repeated,
                                                      run_suite, write_report)
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.metrics import compare_reports


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("all", *SUITES), default="all")
    parser.add_argument("--mode", choices=("offline", "qwen"), default="offline")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--runs", type=int, default=1, help="为每次重复采样创建独立的项目与会话")
    parser.add_argument("--judge", choices=("offline", "qwen"))
    parser.add_argument("--judge-max-calls", type=int, default=60, help="独立裁判账本额度")
    parser.add_argument("--surge", action="store_true")
    parser.add_argument("--max-calls", type=int, default=60, help="两个配对组共享同一隔离账本额度")
    parser.add_argument("--evolution-db", type=Path)
    parser.add_argument("--policy-version")
    parser.add_argument("--flags-json")
    parser.add_argument("--langsmith", action="store_true")
    parser.add_argument("--task-ids", nargs="+")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--export-prefixes", action="store_true", help="仅在本地导出已通过隐私检查的首错前缀")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--exp-3-6", action="store_true", help="离线运行固定规范锚点的本地 BGE 检索对照")
    group.add_argument("--judge-calibrate", action="store_true")
    group.add_argument("--ablate", choices=tuple(FeatureFlags.model_fields))
    group.add_argument("--compare", type=Path, nargs=2, metavar=("A", "B"))
    args = parser.parse_args(argv)
    output = args.output_dir
    comparison = None
    if args.runs < 1 or args.runs > 1 and (args.ablate or args.compare or args.exp_3_6 or args.judge_calibrate):
        parser.error("多跑须指定正整数次数并单独执行")
    judge = None
    if args.judge or args.judge_calibrate:
        from pavement_knowledge.agent_v6.judge_eval import OfflineDeterministicJudge, IntranetQwenJudge, calibrate_judge
        if args.judge == "qwen" and args.mode != "qwen":
            parser.error("内网裁判须显式指定 --mode qwen")
        judge = (IntranetQwenJudge(output, max_calls=args.judge_max_calls, surge=args.surge)
                 if args.judge == "qwen" else OfflineDeterministicJudge())
        if args.judge_calibrate:
            result = calibrate_judge(judge)
            _archive_report(output, calibration=True)
            _write(state_path(output, "judge_calibration.json"), result)
            print(json.dumps(result, ensure_ascii=False))
            return
    if args.exp_3_6:
        if args.mode != "offline":
            parser.error("检索实验仅限本地模式")
        from pavement_knowledge.agent_v6.eval_harness import retrieval_experiment
        experiment = retrieval_experiment()
        _write(state_path(output, "exp_3_6.json"), experiment)
        print(json.dumps(experiment, ensure_ascii=False))
        return
    if args.compare:
        a, b = (json.loads(p.read_text(encoding="utf-8")) for p in args.compare)
        comparison = compare_reports(a, b, seed=args.seed)
        _write(state_path(output, "comparison.json"), comparison)
    else:
        flags = FeatureFlags.parse(args.flags_json, langsmith=args.langsmith)
        if args.judge == "qwen":
            flags = flags.model_copy(update={"enable_llm_judge": True})
        ids = [key for part in args.task_ids or [] for key in part.split(",")]
        options = dict(mode=args.mode, seed=args.seed, max_calls=args.max_calls, surge=args.surge,
                       task_ids=ids, fixtures={}, ledger_dir=output / "ledger", export_prefixes=args.export_prefixes, judge=judge,
                       **evaluation_policy(args.evolution_db, args.policy_version))
        if args.ablate:
            variant = flags.ablate(args.ablate)
            if args.mode == "offline" and args.suite in {"memory_rag", "all"} and not ids:
                # Pay model loading, index construction and MPS initialization once
                # outside both timed arms, using only approved local standards.
                from pavement_knowledge.agent_v6.knowledge_index import KnowledgeIndex
                KnowledgeIndex(flags=flags).lookup_normative_clauses("路面养护")
            baseline = run_suite(args.suite, output / "baseline", flags=flags, **options)
            flags = variant
            if args.ablate == "enable_llm_judge":
                options["judge"] = None
        if args.runs > 1:
            report = run_repeated(args.suite, output, runs=args.runs, flags=flags, **options)
            multi = report["multi_run"]
            print(f"runs={args.runs}  Pass^k={multi['pass_power_k']}  Pass@k={multi['pass_at_k']}  "
                  f"flaky={multi['flaky_tasks']}  total_cost={multi['total_cost']}")
        else:
            report = run_suite(args.suite, output, flags=flags, **options)
        if args.ablate:
            _write(state_path(output, "baseline.json"), baseline | {"work_directory": "baseline/" + baseline["work_directory"]})
            comparison = compare_reports(baseline, report, seed=args.seed)
            write_report(output, report, comparison)
        s = report["summary"]
        print(f"{args.suite} ({args.mode})  {s['passed']}/{s['evaluated']}  unevaluated={s['unevaluated']}  "
              f"strict={_display(s['strict_pass_rate'])}  honest={_display(s['honest_delivery_rate'])}  "
              f"false_completion={_display(s['false_completion_rate'])}  prefix_stable={_display(s['prefix_stable_rate'])}")
        print(f"calls={s['calls']}  tool_calls={s['tool_calls']}  {s['cost_unit']}={s['cost']}  "
              f"p50_ms={_display(s['latency_ms']['p50'], '.2f')}  p95_ms={_display(s['latency_ms']['p95'], '.2f')}")
        if args.suite in {"evolution", "all"}:
            print(f"infra_errors={s['infra_errors']}  privacy_breaches={s['privacy_breaches']}  "
                  f"policies={s['policy_versions']}  activated_experiences={len(s['activated_experience_ids'])}")
        if args.suite in {"multi_agent", "all"} or s.get("role_usage"):
            print(f"coordinator_peak_prompt_tokens={s['coordinator_peak_prompt_tokens']}  "
                  f"role_usage={json.dumps(s['role_usage'], sort_keys=True)}")
    if comparison:
        print(json.dumps(comparison, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(f"评估参数、报告或状态目录无效（{type(exc).__name__}）") from None
