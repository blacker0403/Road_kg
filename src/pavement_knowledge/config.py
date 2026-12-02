"""Configuration loader for Pavement Maintenance Knowledge Layer."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class PathsConfig(BaseModel):
    raw_dir: str = "data/raw"
    standards_dirs: list[str] = Field(
        default_factory=lambda: ["data/standard", "data/standards"]
    )
    literature_dir: str = "data/literature"
    intermediate_dir: str = "data/intermediate"
    processed_dir: str = "data/processed"
    benchmark_dir: str = "data/benchmark"
    audit_output_dir: str = "results/audit"
    preprocessing_output_dir: str = "results/preprocessing"
    alignment_output_dir: str = "results/alignment"
    duckdb_path: str = "databases/pavement_knowledge.duckdb"
    retrieval_index_dir: str = "databases/p7_index"
    field_mapping_config: str = "configs/field_mapping.yaml"
    standardization_config: str = "configs/standardization.yaml"


class AuditConfig(BaseModel):
    exclude_globs: list[str] = Field(
        default_factory=lambda: [
            "~$*",
            "*.tmp",
            "*.bak",
            "*.swp",
            ".DS_Store",
            "Thumbs.db",
        ]
    )
    summary_markdown: str = "data/raw/历年路段养护与检测数据汇总.md"
    cost_reference_docx: str = "data/raw/养护措施费用.docx"
    summary_reference_counts: dict[str, float | int] = Field(default_factory=dict)


class ProjectMeta(BaseModel):
    name: str = "pavement-knowledge"
    version: str = "0.1.0"
    phase: str = "P0"


class AppConfig(BaseModel):
    project: ProjectMeta = Field(default_factory=ProjectMeta)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)

    def resolve_path(self, root: Path, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (root / p)


def find_project_root(start: Path | None = None) -> Path:
    current = (start or Path.cwd()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "pyproject.toml").exists() or (
            candidate / "AGENTS.md"
        ).exists():
            return candidate
    return current


def read_local_env(root: Path) -> dict[str, str]:
    file = root / ".env"
    values = {}
    if file.is_file():
        for line in file.read_text("utf-8-sig").splitlines():
            if not line or line.lstrip().startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values.setdefault(key.strip(), value)
    return values


def load_config(
    config_path: Path | str | None = None, root: Path | None = None
) -> AppConfig:
    project_root = root or find_project_root()
    defaults = read_local_env(project_root)
    env_cfg = os.getenv("PK_PROJECT_CONFIG", defaults.get("PK_PROJECT_CONFIG"))
    target = Path(config_path or env_cfg or "configs/project.yaml")
    if not target.is_absolute():
        target = project_root / target
    raw: dict[str, Any] = (
        yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        if target.exists()
        else {}
    )
    config = AppConfig.model_validate(raw)
    if db_path := os.getenv("PK_DUCKDB_PATH", defaults.get("PK_DUCKDB_PATH")):
        config.paths.duckdb_path = db_path
    if index_dir := os.getenv(
        "PK_RETRIEVAL_INDEX_DIR", defaults.get("PK_RETRIEVAL_INDEX_DIR")
    ):
        config.paths.retrieval_index_dir = index_dir
    return config


def load_retrieval_settings(root: Path) -> dict[str, Any]:
    root = root.resolve()
    settings = yaml.safe_load((root / "configs/retrieval_weights.yaml").read_text("utf8"))
    embedding = settings["embedding"]
    defaults = read_local_env(root)
    for key, variable in (
        ("python", "PK_EMBEDDING_PYTHON"),
        ("model", "PK_EMBEDDING_PATH"),
    ):
        value = os.getenv(variable, defaults.get(variable)) or embedding[key]
        path = Path(value).expanduser()
        if key == "python" and path.name == value:
            # Bare command names are resolved by PATH. Keep venv symlinks intact.
            embedding[key] = value
        else:
            embedding[key] = str(root / path)
    return settings
