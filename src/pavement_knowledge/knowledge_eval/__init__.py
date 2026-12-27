"""Offline, additive evaluation of the public corpus and isolated project evidence."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/knowledge_eval"
DB = ROOT / "databases/pavement_knowledge.duckdb"
RESEARCH = ROOT / "results/research"
