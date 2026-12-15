"""Run offline DeepSeek schema-constrained normative relation extraction with verbatim grounding."""

from __future__ import annotations

import argparse
import json

from pavement_knowledge.config import find_project_root
from pavement_knowledge.knowledge_extraction.llm_relation_extractor import (
    CORE_FOUR_STANDARDS,
    run_offline_relation_extraction,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--standards",
        nargs="+",
        default=list(CORE_FOUR_STANDARDS),
        help="Standard codes to process, or 'all' for all non-quarantined standards",
    )
    parser.add_argument("--max-clauses", type=int, default=None, help="Optional cap on clauses per run")
    parser.add_argument("--workers", type=int, default=6, help="Concurrent LLM extraction workers")
    parser.add_argument("--no-resume", action="store_true", help="Ignore existing checkpoints")
    args = parser.parse_args()

    root = find_project_root()
    report = run_offline_relation_extraction(
        root,
        target_standards=args.standards,
        max_clauses=args.max_clauses,
        resume=not args.no_resume,
        workers=args.workers,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
