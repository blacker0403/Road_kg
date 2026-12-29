"""Content-addressed, process-safe storage for causal prediction products.

L1, L2 and L3 are isolated namespaces. Each key publishes one generation:
an uncompressed archive of individually hashed Parquet files and a manifest.
Readers never extract paths or deserialize Python objects.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import fields
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4
from zipfile import ZIP_STORED, BadZipFile, ZipFile

import numpy as np
import pandas as pd

from ..prediction_v3_4.model_cache import _frame, _parquet
from . import CONFIG_SHA256

if TYPE_CHECKING:
    from .contract import ForecastRequest

_VERSION = "prediction_v3_6"
_SCHEMA = 1
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


def _code_digest() -> str:
    project = Path(__file__).resolve().parents[3]
    digest = sha256()
    for minor in (1, 3, 4, 5, 6):
        package = f"prediction_v3_{minor}"
        for root, pattern in (
            ("src/pavement_knowledge", "*.py"),
            ("configs", "*.yaml"),
        ):
            for path in sorted((project / root / package).glob(pattern)):
                digest.update(str(path.relative_to(project)).encode() + b"\0")
                digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


CODE_SHA256 = _code_digest()


def _json(value) -> bytes:
    def convert(v):
        if v is pd.NA or v is pd.NaT:
            return None
        if isinstance(v, np.generic):
            return v.item()
        if isinstance(v, date):
            return {"iso8601": v.isoformat()}
        if isinstance(v, np.ndarray):
            return v.tolist()
        if isinstance(v, (set, frozenset)):
            return sorted(v)
        raise TypeError(f"Unsupported cache input: {type(v).__name__}")

    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        default=convert,
        separators=(",", ":"),
    ).encode()


def _panel_digest(panel: pd.DataFrame, origin: int) -> str:
    """Preserve row order and values, ignoring label-index and future-only columns."""
    if not panel.columns.is_unique:
        raise ValueError("duplicate panel columns")
    year = next(
        (c for c in ("evaluation_year", "as_of_year", "year") if c in panel), None
    )
    if year is None and len(panel):
        raise ValueError("cache panel needs a year column")
    rows = (
        panel
        if year is None
        else panel.loc[pd.to_numeric(panel[year], errors="coerce").le(origin)]
    )
    attrs = dict(panel.attrs)
    # v3.5 records have reported_year at position 2 and first_seen at 6.
    attrs["events"] = [
        event
        for event in attrs.get("events", ())
        if pd.notna(event[2])
        and event[2] <= origin
        and (pd.isna(event[6]) or event[6] <= origin)
    ]
    digest = sha256(_json([len(rows), attrs]))
    for name in sorted(rows.columns):
        col = rows[name].infer_objects()
        if not col.notna().any():
            continue
        # Future rows can upcast an integer column to float. Normalize without
        # rounding large integer identifiers or losing exact floating-point data.
        if col.dtype.kind in "iuf" and not (
            col.dtype.kind in "iu" and (col.max() > 2**53 or col.min() < -(2**53))
        ):
            values = col.to_numpy(dtype="<f8", na_value=np.nan, copy=True)
            values[np.isnan(values)] = np.nan
            payload = b"n" + values.tobytes()
        else:
            payload = b"j" + _json(col.astype(object).where(col.notna(), None).tolist())
        digest.update(_json(name))
        digest.update(sha256(payload).digest())
    return digest.hexdigest()


def cache_key(request: ForecastRequest) -> str:
    """Bind all request inputs except storage location and read/write policy."""
    inputs = {}
    for field in fields(request):
        if field.name in {"cache_dir", "cache_read_only"}:
            continue
        value = getattr(request, field.name)
        if isinstance(value, pd.DataFrame):
            value = _panel_digest(value, request.origin)
        inputs[field.name] = value
    return sha256(
        _json([_VERSION, _SCHEMA, CODE_SHA256, CONFIG_SHA256, inputs])
    ).hexdigest()


def _regular(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("cache requires a regular file with one link")


@contextmanager
def _locked(root: Path, level: str, key: str, *, write: bool):
    """Pin each path component by descriptor, including the per-key lock."""
    path = root.absolute()
    if ".." in path.parts:
        raise ValueError("invalid cache path")
    if sys.platform == "darwin" and path.parts[1:2] in (("tmp",), ("var",)):
        # The system aliases /tmp and /var map to fixed locations on macOS.
        path = Path("/private", *path.parts[1:])
    with ExitStack() as stack:

        def opened(name, flags, parent=None):
            fd = os.open(name, flags, 0o600, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        parent = opened(path.anchor, _DIR)
        for part in (*path.parts[1:], _VERSION, level):
            if write:
                try:
                    os.mkdir(part, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
            parent = opened(part, _DIR, parent)
        flags = os.O_RDWR | os.O_CREAT if write else os.O_RDONLY
        lock = opened(key + ".lock", flags | os.O_NOFOLLOW | os.O_NONBLOCK, parent)
        _regular(os.fstat(lock))
        fcntl.flock(lock, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield parent


def _binding(level: str, key: str) -> dict:
    if level not in {"L1", "L2", "L3"} or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("invalid cache level or key")
    return {
        "version": _VERSION,
        "schema": _SCHEMA,
        "level": level,
        "key": key,
        "code_sha256": CODE_SHA256,
        "config_sha256": CONFIG_SHA256,
    }


class ForecastCache:
    """Read-only access never creates a directory, lock, or data file."""

    def __init__(self, root: Path, read_only: bool = False):
        self.root = Path(root)
        self.read_only = read_only

    def read(
        self, level: str, key: str, *, strict: bool = False
    ) -> dict[str, pd.DataFrame] | None:
        binding = _binding(level, key)
        try:
            with _locked(self.root, level, key, write=False) as parent:
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(
                    os.open(key + ".zip", flags, dir_fd=parent), "rb"
                ) as file:
                    _regular(os.fstat(file.fileno()))
                    with ZipFile(file) as archive:
                        if any(
                            info.compress_type != ZIP_STORED or info.flag_bits & 1
                            for info in archive.infolist()
                        ):
                            raise ValueError("unexpected cache archive encoding")
                        manifest = json.loads(archive.read("manifest.json"))
                        if not isinstance(manifest, dict):
                            raise TypeError("cache manifest must be an object")
                        hashes = manifest.pop("sha256")
                        if (
                            manifest != binding
                            or not isinstance(hashes, dict)
                            or not hashes
                        ):
                            raise ValueError("cache binding mismatch")
                        names = [
                            "manifest.json",
                            *(name + ".parquet" for name in hashes),
                        ]
                        if sorted(archive.namelist()) != sorted(names):
                            raise ValueError("unexpected cache members")
                        frames = {}
                        for name, expected in hashes.items():
                            if not _NAME.fullmatch(name):
                                raise ValueError("invalid cache member name")
                            data = archive.read(name + ".parquet")
                            if sha256(data).hexdigest() != expected:
                                raise ValueError("cache sha256 mismatch")
                            frames[name] = _frame(data)
                        return frames
        except (OSError, ValueError, KeyError, TypeError, BadZipFile, EOFError):
            if strict:
                raise
            return None

    def write(self, level: str, key: str, frames: dict[str, pd.DataFrame]) -> None:
        if self.read_only:
            raise PermissionError("read-only planning cache")
        binding = _binding(level, key)
        if not frames or not all(_NAME.fullmatch(name) for name in frames):
            raise ValueError("invalid cache member names")
        with _locked(self.root, level, key, write=True) as parent:
            target = key + ".zip"
            try:
                _regular(os.stat(target, dir_fd=parent, follow_symlinks=False))
            except FileNotFoundError:
                pass
            temp = ".tmp-" + uuid4().hex
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(temp, flags, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, "wb") as file:
                    with ZipFile(file, "w") as archive:
                        hashes = {}
                        for name, frame in frames.items():
                            data = _parquet(frame)
                            hashes[name] = sha256(data).hexdigest()
                            archive.writestr(name + ".parquet", data)
                        archive.writestr(
                            "manifest.json", _json(dict(binding, sha256=hashes))
                        )
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temp, target, src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
            except BaseException:
                try:
                    os.unlink(temp, dir_fd=parent)
                except FileNotFoundError:
                    pass
                raise
