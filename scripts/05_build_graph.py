"""CLI script for Phase P5: Build & Validate Temporal Pavement Maintenance Knowledge Graph."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict

from pavement_knowledge.config import find_project_root
from pavement_knowledge.graph.builder import run_p5_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and verify P5 Temporal Knowledge Graph.")
    parser.add_argument(
        "--skip-neo4j",
        action="store_true",
        help="Skip live Neo4j Bolt import probe and only build/validate local graph & import artifacts.",
    )
    args = parser.parse_args()
    root = find_project_root()
    summary = run_p5_pipeline(root=root, attempt_neo4j_import=not args.skip_neo4j)
    print(json.dumps(asdict(summary), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
