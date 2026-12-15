"""Shared local research paths and deterministic serialization."""
import csv
import json
from pathlib import Path

import yaml

from .hashing import sha256

ROOT = Path(__file__).resolve().parents[3]
SNAPSHOT = Path("data/operational_inputs/normative_snapshot_v3")


def read_yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def hashes(paths):
    return {str(p.relative_to(ROOT)): sha256(p) for p in sorted(paths)}


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n",
                    encoding="utf-8")


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: encode(v) if isinstance(v, (dict, list)) else v for k, v in row.items()})


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))
