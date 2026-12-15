"""Isolated, advisory Agent V4 tools. Importing the package opens no project."""
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = yaml.safe_load((ROOT / "configs/agent_v4/agent_v4.yaml").read_text())
ROAD = "road_kg_default"
EMPTY = "empty"
WORKSPACE = {k: ROOT / v for k, v in CONFIG["workspace"].items()}
CORPUS = {k: ROOT / v for k, v in CONFIG["corpus"].items()}
MOUNT = {k: ROOT / v for k, v in CONFIG[ROAD].items() if k != "read_only"}


def mounted_database():
    return ROOT / (os.getenv("PK_DUCKDB_PATH") or MOUNT["database"])
