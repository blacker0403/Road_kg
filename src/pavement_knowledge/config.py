"""Project root and local LLM environment settings for the thesis mainline."""

from __future__ import annotations

import os
from pathlib import Path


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


def load_llm_settings(root: Path) -> dict[str, str | None]:
    root = root.resolve()
    defaults = read_local_env(root)
    base_url = (
        os.getenv("PK_LLM_BASE_URL")
        or defaults.get("PK_LLM_BASE_URL")
        or os.getenv("LLM_BASE_URL")
        or defaults.get("LLM_BASE_URL")
    )
    api_key = (
        os.getenv("PK_LLM_API_KEY")
        or defaults.get("PK_LLM_API_KEY")
        or os.getenv("LLM_API_KEY")
        or defaults.get("LLM_API_KEY")
    )
    model = (
        os.getenv("PK_LLM_MODEL")
        or defaults.get("PK_LLM_MODEL")
        or os.getenv("LLM_MODEL_ID")
        or defaults.get("LLM_MODEL_ID")
    )
    return {
        "base_url": base_url.strip() if base_url else None,
        "api_key": api_key.strip() if api_key else None,
        "model": model.strip() if model else None,
    }
