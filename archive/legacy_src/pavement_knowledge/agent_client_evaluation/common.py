"""Inputs, arm allocation and canonical storage for the C6 client study."""

import json
import os
from hashlib import sha256
from pathlib import Path

from pavement_knowledge.agent_client.task_state import encode

ROOT = Path(__file__).resolve().parents[3]
RUN = "20261213"
OUT = ROOT / "results/research/agent_client_evaluation" / RUN
REVIEW = ROOT / "results/research/agent_client_review" / RUN
LEDGERS = ROOT / "databases/agent_client_evaluation" / RUN
SEED = 53102026
VERSION = "9ade9a628cb8d594f43b4e3d"
SNAPSHOT = "e8be9f3c14f545e3406c82c86278321453328e467874056c4c3e7771786d3a8f"
ARMS = ("R0", "R1", "R2", "R3")
ABLATIONS = ("memory", "skill", "challenge", "context")
# Every selected contrast uses both variants and both repeats. The selection is outcome-blind.
SUBSETS = {
    "memory": ("01", "03", "06", "11", "14", "18", "21"),
    "skill": ("09", "11", "13", "15", "18", "21"),
    "challenge": ("13", "14", "15", "16"),
    "context": ("02", "05", "07", "10", "14", "18", "22"),
}


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n")
    os.replace(tmp, path)


def lines(path, values):
    path.write_text("".join(encode(v) + "\n" for v in values))


def records(path):
    return [json.loads(v) for v in path.read_text().splitlines()]


def checksum(path):
    return sha256(path.read_bytes()).hexdigest()


def design(cases):
    """Alternating AB/BA within each pair and repeat. One deterministic R0 per user script."""
    for i, case in enumerate(cases):
        key = case["id"]
        yield key, "R0", 0
        for rep in (1, 2):
            order = ["R2", "R3"] if (i + rep) % 2 else ["R3", "R2"]
            order.insert((i + rep) % 3, "R1")
            for arm in order + [k for k, pairs in SUBSETS.items() if key[:2] in pairs]:
                yield key, arm, rep


def check_version(ws):
    if ws.folder.name != VERSION or ws.snapshot_sha != SNAPSHOT or not ws.current():
        raise RuntimeError("C6 仅允许使用已冻结的登记版本。")
