"""Local multi-turn advisory console. AI (DeepSeek) mode is enabled by default."""
import argparse
from pathlib import Path
import sys

from pavement_knowledge.agent_v4 import EMPTY
from pavement_knowledge.agent_v4.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v4.orchestrator import AgentV4


def main(argv=None, *, db_dir=None, mode="live"):
    parser = argparse.ArgumentParser(description="道路养护 Agent V4（DeepSeek AI 模式）。")
    parser.add_argument("--project", help="empty、road_kg_default 或外部项目编号")
    parser.add_argument("--onboard", type=Path, help="本地 CSV、XLSX 或 Parquet")
    parser.add_argument("--yes", action="store_true", help="确认无歧义的默认映射")
    parser.add_argument("--session", help="新建或继续指定会话")
    parser.add_argument("--prompt", help="单轮提问，省略后进入交互模式")
    parser.add_argument("--export-report", type=Path, metavar="DIR", help="导出活动方案及六张台账")
    args = parser.parse_args(argv)
    agent = AgentV4(db_dir=db_dir, mode=mode)
    try:
        project = args.project or (agent.store.project_id(args.session) if args.session else None)
        if args.onboard:
            proposal = propose_schema_mapping(args.onboard)
            print(proposal.model_dump_json(indent=2))
            if proposal.ambiguities or proposal.profile["conflicting_rows"]:
                print("映射有歧义或存在冲突，请核对源列、单位和记录后再导入。", file=sys.stderr)
                return 2
            if not args.yes and (not sys.stdin.isatty() or input("确认此映射并导入？[y/N] ").lower() not in ("y", "yes")):
                return 0
            project = project or args.onboard.stem
            meta = confirm_and_ingest(project, args.onboard, proposal, projects_root=agent.manager.projects_root)
            print(f"导入项目 {meta.project_id}，{meta.unit_count} 个单元，完整度 {meta.completeness_tier}。")
        sid = agent.create_session(project or EMPTY, args.session)
        label = "AI 模式" if agent.client.mode == "live" else "本地核验"
        print(f"项目 {project or EMPTY} · 会话 {sid} · {label}")

        def ask(message):
            turn = agent.chat(message, session_id=sid, export_dir=args.export_report)
            print(f"[{turn.llm_mode}] {turn.answer}")
            if turn.delivery:
                print(turn.delivery["markdown"], turn.delivery["html"], sep="\n")
            return turn

        turn = ask(args.prompt) if args.prompt is not None else None
        if args.export_report and not (turn and turn.delivery):
            if turn and (not turn.verification.ok or turn.intent in ("portfolio", "delivery")):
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
                    ask(message)
        return 0 if not turn or turn.verification.ok else 1
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        agent.close()


if __name__ == "__main__":
    raise SystemExit(main())
