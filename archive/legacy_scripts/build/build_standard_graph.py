"""Build, publish or query the independent normative snapshot."""

import argparse
import json
from pathlib import Path

from pavement_knowledge.config import find_project_root
from pavement_knowledge.knowledge_extraction.standard_graph_store import (
    build_snapshot,
    publish_snapshot,
    search_snapshot,
)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="Extract and encode the normative corpus")
    commands.add_parser("publish", help="Import a snapshot into the dedicated Neo4j database").add_argument(
        "snapshot", type=Path
    )
    search = commands.add_parser("search", help="Search the local Qdrant snapshot")
    search.add_argument("snapshot", type=Path)
    search.add_argument("text")
    search.add_argument("--standard")
    args = parser.parse_args()
    root = find_project_root()
    if args.command == "build":
        print(build_snapshot(root))
    elif args.command == "publish":
        print(json.dumps(publish_snapshot(root, args.snapshot), ensure_ascii=False))
    else:
        print(json.dumps(search_snapshot(root, args.snapshot, args.text, args.standard), ensure_ascii=False, indent=2))
