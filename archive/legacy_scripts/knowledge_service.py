"""Start, inspect, query, or refresh the local knowledge service."""

import argparse
import json
import logging
import os
from pathlib import Path
import shlex
import subprocess
import sys

from pavement_knowledge.api.service import KnowledgeService, OPERATIONS
from pavement_knowledge.config import find_project_root, read_local_env

STAGES = dict(
    enumerate(
        (
            "build/audit_data",
            "build/standardize_data",
            "build/align_spatiotemporal",
            "build/validate_ontology",
            "build/extract_knowledge",
            "build/build_graph",
            "build/build_cases",
            "build/build_retrieval_index",
            "experiments/evaluate_knowledge_base",
        )
    )
)


def load_env(root):
    """Use local defaults with explicit process variables taking precedence."""
    for key, value in read_local_env(root).items():
        os.environ.setdefault(key, value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    sub.add_parser("doctor")
    query = sub.add_parser("query")
    query.add_argument("operation", choices=OPERATIONS)
    query.add_argument("--request", type=Path, required=True)
    pipeline = sub.add_parser("pipeline")
    pipeline.add_argument("--from-stage", type=int, choices=STAGES, default=0)
    pipeline.add_argument("--to-stage", type=int, choices=STAGES, default=7)
    pipeline.add_argument("--offline-graph", action="store_true")
    pipeline.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    root = find_project_root()
    load_env(root)
    logging.basicConfig(level=os.getenv("PK_LOG_LEVEL", "INFO").upper())
    if args.command == "serve":
        import uvicorn

        try:
            from pavement_knowledge.prediction_v2.decision_api import create_decision_app
        except ModuleNotFoundError as exc:
            if exc.name not in {"sklearn", "scipy", "catboost", "torch", "lightgbm"}:
                raise
            logging.warning("Prediction extras unavailable. Serving legacy routes only, without decision tools.")
            from pavement_knowledge.prediction.api import create_unified_app as create_decision_app

        uvicorn.run(create_decision_app(root), host=args.host, port=args.port, workers=1)
        return 0
    if args.command == "pipeline":
        if args.from_stage > args.to_stage:
            parser.error("--from-stage must precede or equal --to-stage")
        for num in range(args.from_stage, args.to_stage + 1):
            child = [sys.executable, str(root / "scripts" / (STAGES[num] + ".py"))]
            if num == 5 and (args.offline_graph or args.to_stage >= 6):
                child.append("--skip-neo4j")
            elif num == 6 and not args.offline_graph:
                child.append("--sync-neo4j")
            elif num == 7:
                child.append("--build")
            elif num == 8:
                child.extend(("--output", "results/evaluation_replay"))
            print(shlex.join(child), flush=True)
            if not args.plan:
                if (
                    num == 8
                    and not (root / "data/benchmark/split_manifest.json").exists()
                ):
                    subprocess.run(
                        [*child[:2], "--freeze-benchmark"], cwd=root, check=True
                    )
                subprocess.run(child, cwd=root, check=True)
        return 0
    service = KnowledgeService(root)
    try:
        operation = "health" if args.command == "doctor" else args.operation
        request = (
            {}
            if args.command == "doctor"
            else json.loads(args.request.read_text("utf-8-sig"))
        )
        result = service.invoke(operation, request)
        print(result.model_dump_json(indent=2))
        return (
            0
            if result.status == "ok"
            or args.command == "query"
            and result.status in ("no_data", "partial")
            else 2
        )
    finally:
        service.close()


if __name__ == "__main__":
    raise SystemExit(main())
