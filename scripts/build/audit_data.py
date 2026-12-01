"""CLI entry point for P0 raw data audit and source indexing."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pavement_knowledge.config import find_project_root
from pavement_knowledge.ingestion.audit_runner import run_p0_audit


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="P0 Raw Data Audit: scan raw engineering files, infer schemas, verify counts & SHA-256, and log data issues."
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to project configuration YAML (defaults to configs/project.yaml).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = find_project_root()
    summary = run_p0_audit(config_path=args.config, project_root=root)

    print("=== P0 Raw Data Audit Complete ===")
    print(f"Scanned files total     : {summary['scanned_files_total']}")
    print(f"Raw SHA-256 unchanged   : {summary['hash_unchanged']}")
    print(f"Registered data issues  : {summary['issues_count']}")
    print(f"Unrecognized fields     : {summary['unrecognized_fields']}")
    print("Artifacts written:")
    print(f"  - {summary['manifest_path']}")
    print(f"  - {summary['schema_path']}")
    print(f"  - {summary['issues_path']}")
    print(f"  - {summary['report_path']}")
    print("Reconciliation summary:")
    print(json.dumps(summary["reconciliation"], ensure_ascii=False, indent=2))
    return 0 if summary["hash_unchanged"] else 1


if __name__ == "__main__":
    sys.exit(main())
