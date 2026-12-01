"""CLI script for Phase P4: Standards, Distresses, Treatments, Cost/Life References, and Rules."""

from __future__ import annotations

import json
from dataclasses import asdict

from pavement_knowledge.config import find_project_root
from pavement_knowledge.knowledge_extraction.pipeline import run_p4_pipeline


def main() -> None:
    root = find_project_root()
    summary = run_p4_pipeline(root=root)
    print(json.dumps(asdict(summary), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
