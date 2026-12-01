"""Freeze the P8 benchmark, run experiments, or aggregate saved observations."""

import argparse
from pathlib import Path

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.benchmark_builder import freeze


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze-benchmark", action="store_true")
    parser.add_argument(
        "--output", type=Path, help="Write a separate evaluation run or recompute it"
    )
    parser.add_argument(
        "--recompute",
        action="store_true",
        help="Rebuild statistics from saved observations",
    )
    args = parser.parse_args()
    root = find_project_root()
    if args.freeze_benchmark:
        manifest = freeze(root)
        print({split: len(ids) for split, ids in manifest["items"].items()}, flush=True)
        print(manifest["benchmark_sha256"], flush=True)
    else:
        from pavement_knowledge.evaluation.pipeline import run

        run(root, recompute=args.recompute, output=args.output)
