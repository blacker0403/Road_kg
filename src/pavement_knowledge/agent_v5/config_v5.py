"""V5 configuration and boundaries for local mutable state."""
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal

import yaml

ROOT = Path(__file__).resolve().parents[3]
ROAD = "road_kg_default"
EMPTY = "empty"

CONFIG = yaml.safe_load((ROOT/"configs/agent_v5/agent_v5.yaml").read_text())
WORKSPACE = {k: ROOT/v for k, v in CONFIG["workspace"].items()}
CORPUS = {k: ROOT/v for k, v in CONFIG["corpus"].items()}
MOUNT = {k: ROOT/v for k, v in CONFIG[ROAD].items() if k != "read_only"}
DB_ROOT = ROOT/"databases/agent_v5"
Profile = Literal["pro", "standard", "offline"]


def mounted_database():
    return ROOT / (os.getenv("PK_DUCKDB_PATH") or MOUNT["database"])


def local_db_path_v5(path):
    """Allow external test roots, never another repository workspace or a linked database."""
    declared = Path(os.path.abspath(Path(path).expanduser()))
    resolved = declared.resolve()
    for p in (declared, resolved):
        parts = [part.casefold() for part in p.parts]
        if any(pair == ("databases", "agent_v4") for pair in zip(parts, parts[1:])):
            raise ValueError("Agent V4 state is read-only")
        if p.is_relative_to(ROOT) and not p.is_relative_to(DB_ROOT):
            raise ValueError("Repository state must stay in databases/agent_v5")
    if declared.is_relative_to(ROOT) and resolved != declared:
        raise ValueError("Linked repository state is not allowed")
    if resolved.is_file() and resolved.stat().st_nlink > 1:
        raise ValueError("A linked file cannot be a V5 database")
    return resolved


@dataclass(frozen=True)
class RuntimeCapabilities:
    profile: Profile = CONFIG["interactive_profile"]

    def __post_init__(self):
        if self.profile not in self.profiles:
            raise ValueError("Unknown Agent V5 profile")

    @property
    def profiles(self):
        return CONFIG["profiles"]

    @property
    def mode(self):
        return self.profiles[self.profile].get("mode", "live")

    def public(self):
        return dict(profile=self.profile, mode=self.mode, profiles={
            name: {key: spec[key] for key in ("model", "mode", "reasoning_effort", "description") if key in spec}
            for name, spec in self.profiles.items()
        })

    def describe(self):
        descriptions = []
        for name, spec in self.profiles.items():
            if spec.get("mode") == "offline":
                descriptions.append(f"{name} 为本地离线运行，不调用外部对话模型")
            else:
                effort = spec.get("reasoning_effort")
                thinking = f"思考强度为 {effort}" if effort else "未设置推理强度"
                descriptions.append(f"{spec['description']}使用 {spec['model']}，{thinking}")
        return f"当前配置为 {self.profile}。" + "。".join(descriptions) + "。"
