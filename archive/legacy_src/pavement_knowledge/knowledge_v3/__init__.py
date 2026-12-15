"""Isolated, offline knowledge layer v3."""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
OUTPUT = Path("results/research/knowledge_v3")
SNAPSHOT = OUTPUT / "normative_snapshot_v3"
CONFIG = Path("configs/knowledge_v3/knowledge_v3.yaml")


def read_yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
