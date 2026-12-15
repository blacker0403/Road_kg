"""Local integration, frozen evaluation and replay. Only --live can contact the approved provider."""

import argparse
import os


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["integration", "freeze", "run", "analyze", "verify"])
    parser.add_argument("--live", action="store_true", help="Use the shared authorization ledger for missing slots")
    args = parser.parse_args()
    if args.live and args.operation != "run":
        parser.error("--live is only valid for run")
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
        os.environ[key] = "false"
    from pavement_knowledge.agent_evaluation import OUT
    if args.operation == "integration":
        from pavement_knowledge.agent_evaluation.replay import replay
        replay()
    elif args.operation == "freeze":
        from pavement_knowledge.agent_evaluation.experiment import freeze
        print("frozen cards", len(freeze()["cases"]), OUT)
    elif args.operation == "run":
        if args.live and not (OUT / "runs.jsonl").exists():
            from pavement_knowledge.agent_evaluation.experiment import execute
            execute(True)
        else:
            from pavement_knowledge.agent_evaluation.audit import replay
            replay()
    elif args.operation == "analyze":
        from pavement_knowledge.agent_evaluation.analysis import analyze
        analyze()
    else:
        from pavement_knowledge.agent_evaluation.audit import audit
        audit()


if __name__ == "__main__":
    main()
