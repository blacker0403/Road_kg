"""Two-step local imports. Only an opaque staging token can confirm a file."""
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path
from shutil import copyfile, rmtree
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Literal
from uuid import uuid4
from zipfile import BadZipFile

from pydantic import Field, JsonValue

from pavement_knowledge.decision_v3.lcca_catalog import _validate as validate_rates
from pavement_knowledge.knowledge_v4_1 import load_config

from . import ROOT
from .capability_gate import _number
from .data_onboarding import DOMAINS, confirm_and_ingest, propose_schema_mapping
from .decision_inputs import settings
from .import_fields import field_options, label
from .schemas import Contract, ProjectParameters, SheetMapping
from .tools_knowledge import screening_engine


class StagedFile(Contract):
    staging_token: str = Field(pattern=r"^[0-9a-f]{32}$")


class SheetPreview(StagedFile):
    sheet_name: str


class Confirmation(StagedFile):
    purpose: Literal["assessment", "portfolio"] = "assessment"
    parameters: ProjectParameters | None = None
    mapping: dict[str, str] = {}
    sheets: list[SheetMapping] = []
    metadata_overrides: dict[str, JsonValue] = {}


class NamedImport(Confirmation):
    display_name: str


def multipart_file(content_type, body, *, with_scope=False):
    # The frozen agent environment has no python-multipart. Parse MIME boundaries
    # with the standard library so binary Excel/Parquet bytes remain untouched.
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    message = BytesParser(policy=policy.default).parsebytes(header + body)
    files = [p for p in message.iter_parts() if p.get_filename()]
    if message.defects or len(files) != 1:
        raise ValueError("请一次上传一个文件。")
    if with_scope:
        from .regional_materials import MaterialScope
        part = next((p for p in message.iter_parts() if p.get_param("name", header="content-disposition") == "scope"), None)
        if part is None:
            raise ValueError("请指定地区资料类型和适用范围。")
        try:
            spec = MaterialScope.model_validate_json(part.get_payload(decode=True))
        except ValueError as exc:
            raise ValueError("请核对资料分类、年份和适用范围。") from exc
        return files[0].get_filename(), files[0].get_payload(decode=True), spec
    return files[0].get_filename(), files[0].get_payload(decode=True)


def _staging(manager):
    return manager.project_dir("_staging")


@contextmanager
def _input(path):
    # Wave 1 deliberately refuses all repository database paths, including
    # our own staging area. Give it a short-lived copy with the source basename.
    if path.is_relative_to(ROOT / "databases"):
        with TemporaryDirectory() as tmp:
            yield copyfile(path, Path(tmp) / path.name)
    else:
        yield path


def stage(manager, name, content=None):
    source = Path(name).expanduser()
    filename = source.name
    if source.suffix.lower() not in {".csv", ".xlsx", ".parquet"}:
        raise ValueError("仅支持 .csv、.xlsx 和 .parquet。")
    if content is None:
        source = source.resolve()
        protected = (ROOT / "data", ROOT / "results/research", ROOT / "databases", ROOT / "archive", manager.projects_root)
        if not source.is_file() or any(source.is_relative_to(p) for p in protected):
            raise ValueError("请选择工作区之外的本地数据文件。")
    token = uuid4().hex
    folder = _staging(manager) / token
    folder.mkdir(parents=True, mode=0o700)
    path = folder / filename
    try:
        if content is None:
            copyfile(source, path)
        else:
            path.write_bytes(content)
        with _input(path) as local:
            proposal = propose_schema_mapping(local)
        proposal.file_path = filename
        options = field_options()
        return dict(staging_token=token, proposal=proposal, field_options=options,
                    canonical_fields=sorted(opt["key"] for opt in options))
    except (OSError, BadZipFile, ValueError) as exc:
        rmtree(folder)
        raise ValueError(f"无法读取 {filename}，请核对格式、编码和表头。") from exc


def _check_overrides(project_id, overrides):
    # Check effective, inherited rates before publishing a project. A rejected edit can reuse its token.
    for key in ("unit_hints", "threshold_overrides", "treatment_overrides", "cost_overrides"):
        if key in overrides and not isinstance(overrides[key], dict):
            raise ValueError(f"{key} 应为按字段或工法编号组织的 JSON 对象。")
    for key, value in overrides.get("threshold_overrides", {}).items():
        _number(value, key, zero=key == "skid_lt", upper=100)
    for key in ("highway_grade", "pavement_type"):
        if key in overrides:
            value = str(overrides[key]).strip().lower()
            if DOMAINS.get(value, value) not in load_config()["domains"][key]:
                raise ValueError(f"无法识别「{label(key)}」的项目默认值。")
    if not (overrides.get("treatment_overrides") or overrides.get("cost_overrides")):
        return
    preview = SimpleNamespace(project_id=project_id, overrides=overrides)
    try:
        screening_engine(preview)
        _, catalog = settings(preview)
        for spec in catalog["treatments"].values():
            validate_rates(spec)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("请核对工法编号、对应规则、单价上下限和寿命区间。") from exc


def staged_file(manager, body):
    folder = _staging(manager) / body.staging_token
    if not folder.is_dir() or folder.is_symlink():
        raise KeyError("暂存文件不存在或已导入。")
    files = list(folder.iterdir())
    if len(files) != 1 or files[0].is_symlink() or not files[0].is_file():
        raise ValueError("暂存文件无效。")
    return files[0]


def preview_sheet(manager, body):
    path = staged_file(manager, body)
    with _input(path) as local:
        proposal = propose_schema_mapping(local, body.sheet_name)
    proposal.file_path = path.name
    return proposal


def confirm(manager, project_id, body):
    path = staged_file(manager, body)
    _check_overrides(project_id, body.metadata_overrides)
    for sheet in body.sheets:
        if sheet.highway_grade:
            _check_overrides(project_id, {"highway_grade": sheet.highway_grade})
    with _input(path) as local:
        meta = confirm_and_ingest(project_id, local, body.mapping, body.metadata_overrides, manager.projects_root,
                                  sheets=body.sheets, purpose=body.purpose, parameters=body.parameters,
                                  display_name=body.display_name if isinstance(body, NamedImport) else None)
    rmtree(path.parent)
    return meta
