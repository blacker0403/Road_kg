"""Mutable project names and recoverable deletion, independent of immutable import bindings."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import category, normalize
from uuid import uuid4

from . import EMPTY, ROAD
from .schemas import Contract


class Identity(Contract):
    project_id: str
    data_version: str
    display_name: str
    management_version: str
    deleted_at: str | None = None


class Change(Contract):
    expected_version: str


class Rename(Change):
    display_name: str


class ProjectConflict(ValueError):
    pass


def apply_identity(root, meta):
    path = root / "management.json"
    if path.is_symlink():
        raise ValueError("项目管理文件必须位于本项目目录。")
    if not path.exists():
        return meta.model_copy(update=dict(display_name=meta.display_name or meta.project_id,
                                           management_version=meta.data_version))
    saved = Identity.model_validate_json(path.read_text())
    if (saved.project_id, saved.data_version) != (meta.project_id, meta.data_version):
        raise ValueError("项目名称与数据版本不匹配。")
    return meta.model_copy(update=saved.model_dump())


def imported(manager):
    for path in sorted(manager.projects_root.glob("*/metadata.json")):
        if (path.parent.name.casefold() not in (ROAD, EMPTY, "_staging") and not path.parent.is_symlink()
                and not path.is_symlink() and path.is_file()):
            yield manager.imported_metadata(path.parent.name)


def available_name(manager, name, *, exclude=None):
    name = name.strip()
    if not name or len(name) > 96 or any(category(c) in ("Cc", "Cf", "Cs") for c in name):
        raise ValueError("请填写 1 至 96 个可见字符作为项目名称。")
    key = normalize("NFKC", name).lower()
    projects = manager.project_identities() if hasattr(manager, "project_identities") else imported(manager)
    if key in ("默认路网", "空项目", ROAD, EMPTY, "_staging") or any(
            normalize("NFKC", p.display_name).lower() == key for p in projects
            if not p.deleted_at and p.project_id != exclude):
        raise ProjectConflict("项目名称已使用或已保留，请换一个名称。")
    return name


def change(manager, project_id, operation, body):
    meta = manager.imported_metadata(project_id)
    if meta.management_version != body.expected_version or bool(meta.deleted_at) != (operation == "restore"):
        raise ProjectConflict("项目状态已变化，请重新打开「管理项目」核对。")
    name = meta.display_name if operation == "delete" else available_name(manager, body.display_name, exclude=project_id)
    identity = Identity(project_id=project_id, data_version=meta.data_version, display_name=name,
                        management_version=uuid4().hex,
                        deleted_at=datetime.now(timezone.utc).isoformat() if operation == "delete" else None)
    root = manager.project_dir(project_id)
    with TemporaryDirectory(dir=root) as tmp:
        pending = Path(tmp) / "management.json"
        pending.write_text(identity.model_dump_json(indent=2))
        pending.replace(root / pending.name)
    return identity
