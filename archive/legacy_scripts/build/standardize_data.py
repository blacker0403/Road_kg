"""CLI entry point for P1 multi-source data cleaning and standardization."""

from __future__ import annotations

import argparse
import json
import sys

from pavement_knowledge.config import find_project_root
from pavement_knowledge.preprocessing.pipeline import run_p1_pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description="P1 Multi-Source Data Cleaning and Standardization")
    parser.add_argument("--config", type=str, default=None, help="Path to configs/project.yaml")
    args = parser.parse_args()

    root = find_project_root()
    res = run_p1_pipeline(config_path=args.config, project_root=root)
    print("=== P1 Standardization Complete ===")
    print(f"Transform version : {res['transform_version']}")
    print(f"DuckDB database   : {res['duckdb_path']}")
    print("Table row counts:")
    print(json.dumps(res["table_counts"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
