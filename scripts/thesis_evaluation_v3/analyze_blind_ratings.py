"""Analyze two independently completed returns after explicit post-rating authorization."""
import argparse
import json
from pathlib import Path

from pavement_knowledge.thesis_evaluation_v3 import protocol
from pavement_knowledge.thesis_evaluation_v3.blind_analysis import analyze


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--track", choices=["track_a", "track_b"], required=True)
    parser.add_argument("--returns", type=Path, nargs=2, metavar=("R1", "R2"), required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--confirm-independent-returns", action="store_true", required=True)
    args = parser.parse_args()
    data = analyze(*args.returns, args.key, args.track, protocol()["blind"],
                   confirmed=args.confirm_independent_returns)
    print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
