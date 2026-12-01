"""CLI entry point for P2 spatial interval matching and temporal alignment."""

from __future__ import annotations

import argparse
import json
import sys

from pavement_knowledge.alignment.pipeline import run_p2_pipeline
from pavement_knowledge.config import find_project_root


def main() -> int:
    parser = argparse.ArgumentParser(description="P2 Spatial Interval Matching and Temporal Alignment")
    parser.add_argument("--config", type=str, default=None, help="Path to configs/project.yaml")
    args = parser.parse_args()

    root = find_project_root()
    res = run_p2_pipeline(config_path=args.config, project_root=root)
    print("=== P2 Spatial & Temporal Alignment Complete ===")
    print(f"Transform version : {res['transform_version']}")
    print("Table & coverage counts:")
    print(json.dumps(res["table_counts"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
