"""Score two independent XLSX returns only after explicit coordinator confirmation."""
import argparse
import json
from pathlib import Path

from pavement_knowledge.knowledge_v4_2.blind_review_v4_2 import score_blind_review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    parser.add_argument("--pack", type=Path, help="Registered kit (defaults to the active publication)")
    parser.add_argument("--sealed-key-sha256", help="Additional coordinator pin checked against the registration")
    parser.add_argument("--confirmed", action="store_true", required=True,
                        help="Confirm independent completion and authorization to open the coordinator key")
    args = parser.parse_args()
    results = score_blind_review(args.first, args.second, pack=args.pack, confirmed=args.confirmed,
                                 sealed_key_sha256=args.sealed_key_sha256)
    print(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
