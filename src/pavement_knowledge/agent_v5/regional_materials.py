"""Private, project-scoped supporting material. Never evaluated as rules or prompts."""
import errno
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Literal
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from lxml.etree import XMLSyntaxError
from pydantic import Field

from pavement_knowledge.core.hashing import digest

from .schemas import Contract

# The user chooses the evidence type. These are inspection questions, not norms,
# risk multipliers or interpretations of the submitted document.
TOPICS = {
    "climate": ("气候分区与冻融", "pci_standard_t", "PCI", "对照冻融分区和排水环境，复查低分段的裂缝、松散及翻浆记录。"),
    "traffic": ("交通与荷载", "rdi_t", "RDI", "结合重车流量与轴载复核车辙，区分交通等级和实测流量。"),
    "maintenance": ("历年养护", "pci_standard_t", "PCI", "先核对施工桩号和完工日期，再对照同一单元的历年检测变化。"),
    "inspection": ("巡查与病害", "pci_standard_t", "PCI", "对照巡查日期、照片和桩号复查低分位置，核对病害范围与深度。"),
    "standard": ("地方规范", "pqi_t", "PQI", "核对文件版本、条款效力和适用路面，未经审核的要求不自动启用。"),
    "planning": ("规划与资金", "pci_standard_t", "PCI", "核对规划范围、资金年度与可用额度，确认预算后再试排。"),
    "other": ("其他地区资料", "pci_standard_t", "PCI", "核对资料的空间范围和时点，再与检测记录交叉检查。"),
}
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".heic"}


class MaterialScope(Contract):
    kind: Literal[*TOPICS]
    route_id: str | None = None
    region: str | None = None
    segment_id: str | None = None
    source_year: int | None = Field(None, ge=1900, le=2100)
    available_year: int | None = Field(None, ge=1900, le=2100)
    note: str = Field("", max_length=4000)


def _pages(path):
    suffix = path.suffix
    if suffix in {".md", ".txt"}:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = path.read_text(encoding="gb18030")
        return [dict(locator=f"第 {i} 行", text=line.strip()) for i, line in enumerate(text.splitlines(), 1)
                if line.strip()]
    if suffix == ".docx":
        chunks = []
        for i, block in enumerate(Document(path).iter_inner_content(), 1):
            if isinstance(block, Table):
                for j, row in enumerate(block.rows, 1):
                    chunks.append(dict(locator=f"第 {i} 块 · 表格第 {j} 行",
                                       text=" | ".join(c.text for c in row.cells)))
            elif block.text.strip():
                chunks.append(dict(locator=f"第 {i} 段", text=block.text.strip()))
        return chunks
    if sys.platform == "darwin" and Path("/usr/bin/swift").exists():
        result = subprocess.run(["/usr/bin/swift", str(Path(__file__).with_name("document_text.swift")), str(path)],
                                capture_output=True, check=True, timeout=180)
        return [dict(locator=f"第 {row['number']} 页" if suffix == ".pdf" else "图片",
                     text=row["text"].strip(), ocr=row["ocr"]) for row in json.loads(result.stdout)
                if row["text"].strip()]
    if suffix == ".pdf" and shutil.which("pdftotext"):
        result = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"],
                                capture_output=True, check=True, timeout=120)
        return [dict(locator=f"第 {i} 页", text=text.strip())
                for i, text in enumerate(result.stdout.decode().split("\f"), 1) if text.strip()]
    return []


def _folder(manager, meta):
    if meta.data_source != "project_parquet":
        raise ValueError("请先选择已导入的地区项目，再补充地区资料。")
    root = manager.project_dir(meta.project_id) / "materials"
    if root.is_symlink():
        raise ValueError("地区资料目录必须位于当前项目内。")
    return root


def add_material(manager, meta, filename, content, spec):
    root = _folder(manager, meta)
    suffix = Path(filename).suffix.lower()
    if not content or any(c in filename for c in "/\\\x00\r\n") or suffix not in {".docx", ".pdf", ".md", ".txt", *IMAGES}:
        raise ValueError("请上传非空 PDF、DOCX、TXT、Markdown 或图片文件。")
    if spec.route_id and spec.route_id not in meta.route_ids:
        raise ValueError("所选路线不属于当前项目。")
    if spec.region or spec.segment_id:
        if spec.region and "region_name" not in meta.columns:
            raise ValueError("该项目没有政区列。")
        fields = ["route_id", "segment_id"] + (["region_name"] if spec.region else [])
        units = manager.units(meta.project_id, history=True, columns=fields)
        if spec.route_id:
            units = units[units.route_id.eq(spec.route_id)]
        if spec.segment_id:
            units = units[units.segment_id.eq(spec.segment_id)]
        if units.empty or spec.region and not units.region_name.eq(spec.region).any():
            raise ValueError("所选政区、路线或单元与项目不匹配。")
    if spec.available_year and spec.source_year and spec.available_year < spec.source_year:
        raise ValueError("资料可用年份不得早于成文年份。")
    file_hash = sha256(content).hexdigest()
    key = digest(file_hash + spec.model_dump_json())
    folder = root / key
    root.mkdir(mode=0o700, exist_ok=True)
    if folder.exists():
        raise ValueError("相同资料和适用范围已登记，请在资料列表中查看。")
    with TemporaryDirectory(dir=root) as temporary:
        out = Path(temporary)
        source = out / ("source" + suffix)
        source.write_bytes(content)
        try:
            pages = _pages(source)
        except (ValueError, OSError, KeyError, BadZipFile, PackageNotFoundError, XMLSyntaxError,
                subprocess.SubprocessError) as exc:
            if not spec.note.strip():
                raise ValueError("无法读取正文，请检查文件是否损坏或加密，也可填写资料说明后保留原件。") from exc
            pages = []
        if not pages and not spec.note.strip():
            raise ValueError("未识别到可读文字。请在资料说明中填写图片内容、位置或需核对的要点。")
        chunks = ([dict(locator="用户说明", text=spec.note.strip())] if spec.note.strip() else []) + pages
        item = dict(id=key, filename=filename, sha256=file_hash, blocks=len(pages),
                    ocr=any(p.get("ocr") for p in pages), **spec.model_dump(exclude={"note"}))
        (out / "item.json").write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        (out / "text.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
        try:
            out.rename(folder)
        except OSError as exc:
            if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY}:
                raise
            raise ValueError("相同资料和适用范围已登记。") from exc
    return item


def _entry(folder):
    if folder.is_symlink() or not folder.is_dir() or (folder / "item.json").is_symlink():
        raise KeyError("找不到当前项目的这份资料。")
    item = json.loads((folder / "item.json").read_text(encoding="utf-8"))
    if item["id"] != folder.name:
        raise ValueError("资料与项目索引不一致。")
    return item


def material_file(manager, meta, key):
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise KeyError("无效的资料编号。")
    folder = _folder(manager, meta) / key
    item = _entry(folder)
    source = folder / ("source" + Path(item["filename"]).suffix.lower())
    if source.is_symlink() or not source.is_file():
        raise KeyError("找不到资料原件。")
    return item, source


def materials(manager, meta, query="", *, passages=None):
    root = _folder(manager, meta)
    if not root.is_dir():
        return []
    items = []
    needle = query.strip().casefold()
    for folder in sorted(root.iterdir(), key=lambda p: p.lstat().st_mtime, reverse=True):
        if len(folder.name) != 64 or folder.is_symlink():
            continue
        item = _entry(folder)
        text = folder / "text.json"
        if text.is_symlink():
            raise ValueError("资料正文必须位于项目内。")
        chunks = json.loads(text.read_text(encoding="utf-8"))
        hits = []
        terms = (passages or {}).get(item["kind"], ())
        if terms:
            chunks.sort(key=lambda c: sum(t in c["text"] for t in terms), reverse=True)
        for chunk in chunks:
            pos = chunk["text"].casefold().find(needle)
            if pos < 0:
                continue
            if terms:
                pos = min((chunk["text"].find(t) for t in terms if t in chunk["text"]), default=0)
            start = max(0, pos - 55)
            hits.append(dict(locator=chunk["locator"], excerpt=chunk["text"][start:start+200], ocr=chunk.get("ocr", False)))
            if len(hits) == 3:
                break
        if hits or needle in item["filename"].casefold():
            items.append(item | dict(hits=hits, active=not (folder / "withdrawn").exists()))
    return items
