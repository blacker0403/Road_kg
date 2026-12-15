"""CLI script for Phase P6: Build two-level Historical Engineering Case Library."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict

from pavement_knowledge.cases.builder import run_p6_pipeline
from pavement_knowledge.graph.builder import run_p5_pipeline
from pavement_knowledge.config import find_project_root


def main() -> None:
    parser = argparse.ArgumentParser(description="Build cases and refresh graph.")
    parser.add_argument("--sync-neo4j", action="store_true")
    args = parser.parse_args()
    root = find_project_root()
    summary = run_p6_pipeline(root=root)
    graph = run_p5_pipeline(root=root, attempt_neo4j_import=args.sync_neo4j)
    print(
        json.dumps(
            {"cases": asdict(summary), "local_graph": asdict(graph)},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
