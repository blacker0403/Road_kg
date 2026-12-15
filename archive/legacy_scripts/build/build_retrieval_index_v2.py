"""Build and smoke-test the normative v2 retrieval index (databases/p7_index_v2)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from time import perf_counter

from pavement_knowledge.config import find_project_root
from pavement_knowledge.retrieval.model_client import close_all_model_clients
from pavement_knowledge.retrieval.normative_index_v2 import NormativeIndexV2


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", default="水泥混凝土路面行驶质量指数 RQI 等级划分", help="Smoke test query")
    parser.add_argument("--standard", default=None, help="Optional standard filter")
    args = parser.parse_args()

    root = find_project_root()
    t0 = perf_counter()
    index = NormativeIndexV2(root, build=True)
    build_ms = (perf_counter() - t0) * 1000
    try:
        t1 = perf_counter()
        hits = index.search(args.query, standard=args.standard, limit=5, use_reranker=True)
        search_ms = (perf_counter() - t1) * 1000
        summary = {
            "index_dir": str(index.directory),
            "standards": len(index.standards),
            "clauses": len(index.clauses),
            "chunks": len(index.chunks),
            "build_ms": round(build_ms, 1),
            "warm_search_ms": round(search_ms, 1),
            "top_hits": [
                {
                    "id": h["id"],
                    "standard": h["standard"],
                    "clause_number": h["clause_number"],
                    "rerank_score": h["rerank_score"],
                    "rrf": h["rrf"],
                    "locator": h["locator"],
                }
                for h in hits
            ],
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        index.close()
        close_all_model_clients()


if __name__ == "__main__":
    main()
