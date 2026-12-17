"""V5 console with local onboarding, resumable conversations and verified exports."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

from pavement_knowledge.agent_v5.data_onboarding import propose_schema_mapping
from pavement_knowledge.agent_v5 import CONFIG, EMPTY
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.workspace_v5 import confirm_and_ingest


def _run(agent, args):
    bound = agent.store.project_id(args.session) if args.session else None
    project = args.project or bound
    if args.onboard:
        if bound:
            raise ValueError("已有会话不能导入新项目，请使用新会话。")
        proposal = propose_schema_mapping(args.onboard)
        print(proposal.model_dump_json(indent=2))
        if proposal.ambiguities or proposal.profile["conflicting_rows"]:
            raise ValueError("映射有歧义或存在冲突，请核对源列、单位和记录后再导入。")
        if not args.yes and (not sys.stdin.isatty() or input("确认此映射并导入？[y/N] ").lower() not in ("y", "yes")):
            print("尚未导入。核对映射后可使用 --yes 确认。")
            return 0
        project = project or args.onboard.stem
        meta = confirm_and_ingest(project, args.onboard, proposal, projects_root=agent.manager.projects_root)
        print(f"导入项目 {meta.project_id}，{meta.unit_count} 个单元，完整度 {meta.completeness_tier}。")
    sid = agent.create_session(project or EMPTY, args.session)
    print(f"项目 {project or EMPTY} · 会话 {sid} · {agent.client.mode} / {agent.client.profile}")

    def ask(message):
        turn = agent.chat(message, session_id=sid, export_dir=args.export_report)
        evidence = "无工程回执" if not turn.receipts else "工程回执已核验" if turn.verification.ok else "回执未通过"
        print(f"[{turn.final_source} · {turn.draft_status} · {turn.evidence_status} · {evidence}] {turn.answer}")
        for issue in turn.execution_issues:
            print(f"[{issue.stage} · {issue.tool or issue.code}] {issue.message}{issue.next_step}", file=sys.stderr)
        if turn.draft_rejections or turn.diagnostics:
            print(" · ".join([*turn.draft_rejections, *turn.diagnostics]), file=sys.stderr)
        if turn.delivery:
            print(turn.delivery["markdown"], turn.delivery["html"], sep="\n")
        return turn

    turn = ask(args.prompt) if args.prompt is not None else None
    if args.export_report and not (turn and turn.delivery):
        if turn and (not turn.verification.ok or turn.execution_issues):
            return 2
        files = agent.export_report(sid, args.export_report)
        print(files["markdown"], files["html"], sep="\n")
    if args.prompt is None and not args.export_report:
        while True:
            try:
                message = input("养护 > ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if message.lower() in ("exit", "quit", "/exit", "退出"):
                break
            if message:
                turn = ask(message)
    return 0 if not turn or turn.verification.ok and not turn.execution_issues else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="公路养护决策助手 V5.3")
    parser.add_argument("--project", help="empty、road_kg_default 或外部项目编号")
    parser.add_argument("--onboard", type=Path, help="本地 CSV、XLSX 或 Parquet")
    parser.add_argument("--yes", action="store_true", help="确认无歧义的默认映射")
    parser.add_argument("--session", help="新建或继续指定会话")
    parser.add_argument("--prompt", help="单轮提问，省略后进入交互模式")
    parser.add_argument("--export-report", type=Path, metavar="DIR", help="导出活动方案及六张台账")
    parser.add_argument("--db-dir", type=Path)
    parser.add_argument("--mode", choices=("offline", "live"), default="live")
    parser.add_argument("--profile", choices=CONFIG["profiles"], default=CONFIG["interactive_profile"])
    parser.add_argument("--trace", action="store_true", help="按本机 LangSmith 设置记录脱敏运行指标")
    args = parser.parse_args(argv)
    try:
        with closing(AgentV5(db_dir=args.db_dir, mode=args.mode, profile=args.profile, enable_tracing=args.trace,
                             trace_tags=("cli",))) as agent:
            return _run(agent, args)
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
