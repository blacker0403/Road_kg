"""Per-project forecast cache. Validate the same bytes that are decoded as Parquet."""

import ctypes
import fcntl
import json
import os
import stat
import sys
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path, PosixPath
from typing import NamedTuple
from uuid import uuid4

import pandas as pd

from ..prediction_v3_4.model_cache import _frame, _json, _parquet, _read
from . import C2_TREATMENTS, CFG, CONFIG_SHA256

_FILES = ("hybrid_f0.parquet", "b3_linear.parquet", "b4_lgbm.parquet", "long_term.parquet")
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class CachedForecast(NamedTuple):
    hybrid_f0: pd.DataFrame
    b3_linear: pd.DataFrame
    b4_lgbm: pd.DataFrame
    long_term: pd.DataFrame
    metadata: dict
    model_cache_sha256: str


class SavedForecast(PosixPath):
    """Keep the directory API and identify the generation published by this writer."""

    model_cache_sha256: str


def _binding(
    project_id,
    data_version,
    origin,
    scenario_treatment=None,
    schema_version=CFG["cache_schema_version"],
    config_sha256=CONFIG_SHA256,
):
    if type(origin) is not int or scenario_treatment not in (None, *C2_TREATMENTS):
        raise ValueError("Invalid forecast cache binding")
    return {
        "project_id": project_id,
        "data_version": data_version,
        "origin": origin,
        "cache_schema_version": schema_version,
        "config_sha256": config_sha256,
        "scenario_treatment": scenario_treatment,
    }


def cache_key(project_id, data_version, origin, scenario_treatment=None, **versions):
    return sha256(
        _json(_binding(project_id, data_version, origin, scenario_treatment, **versions))
    ).hexdigest()


def _root(project_dir):
    path = Path(project_dir)
    return path if path.name == ".v3_5_seed_cache" else path / "models" / "prediction_v3_5"


@contextmanager
def _locked(project_dir, *, write):
    """Pin each component, including the lock itself, without following links."""
    with ExitStack() as stack:

        def opened(name, flags, parent):
            fd = os.open(name, flags, 0o600, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        path = _root(project_dir).absolute()
        parent = opened(path.anchor, _DIR, None)
        for name in path.parts[1:]:
            if write:
                try:
                    os.mkdir(name, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
            parent = opened(name, _DIR, parent)
        lock = opened(".lock", os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if write else 0), parent)
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            raise ValueError("Invalid forecast lock")
        fcntl.flock(lock, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield parent


def load_cached_forecast(
    project_dir, *, project_id=None, data_version, origin, scenario_treatment=None, strict=False
) -> CachedForecast | None:
    binding = _binding(project_id, data_version, origin, scenario_treatment)
    key = sha256(_json(binding)).hexdigest()
    try:
        with _locked(project_dir, write=False) as parent:
            directory = os.open(key, _DIR, dir_fd=parent)
            try:
                raw = _read(directory, "manifest.json")
                manifest = json.loads(raw)
                if any(manifest[k] != v for k, v in binding.items()) or manifest["cache_key"] != key:
                    raise ValueError("cache_binding_mismatch")
                if not isinstance(manifest["metadata"], dict) or set(manifest["sha256"]) != set(_FILES):
                    raise ValueError("cache_manifest_invalid")
                payloads = [_read(directory, name) for name in _FILES]
                if any(
                    sha256(data).hexdigest() != manifest["sha256"][name]
                    for name, data in zip(_FILES, payloads)
                ):
                    raise ValueError("cache_sha256_mismatch")
                return CachedForecast(*map(_frame, payloads), manifest["metadata"], sha256(raw).hexdigest())
            finally:
                os.close(directory)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if strict:
            if isinstance(exc, ValueError):
                raise
            raise ValueError("cache_missing_or_invalid") from exc
        return None


def _publish(parent, temp, key):
    try:
        existing = os.open(key, _DIR, dir_fd=parent)
    except FileNotFoundError:
        os.rename(temp, key, src_dir_fd=parent, dst_dir_fd=parent)
        return
    try:
        if set(os.listdir(existing)) - {*_FILES, "manifest.json"}:
            raise ValueError("Unexpected files in forecast cache")
    finally:
        os.close(existing)
    # POSIX rename cannot replace a nonempty directory. Exchange both names in
    # one syscall so a crash during refresh cannot remove the last generation.
    libc = ctypes.CDLL(None, use_errno=True)
    swap = libc.renameatx_np if sys.platform == "darwin" else libc.renameat2
    if swap(parent, temp.encode(), parent, key.encode(), 2):  # RENAME_SWAP / RENAME_EXCHANGE
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def save_cached_forecast(
    project_dir,
    *,
    project_id=None,
    data_version,
    origin,
    hybrid_f0,
    b3_linear,
    b4_lgbm,
    long_term,
    metadata: dict,
    scenario_treatment=None,
) -> SavedForecast:
    binding = _binding(project_id, data_version, origin, scenario_treatment)
    key = sha256(_json(binding)).hexdigest()
    files = dict(zip(_FILES, map(_parquet, (hybrid_f0, b3_linear, b4_lgbm, long_term))))
    files["manifest.json"] = _json(
        dict(
            **binding,
            cache_key=key,
            metadata=metadata,
            sha256={k: sha256(v).hexdigest() for k, v in files.items()},
        )
    )
    with _locked(project_dir, write=True) as parent:
        temp = ".tmp-" + uuid4().hex
        os.mkdir(temp, 0o700, dir_fd=parent)
        directory = os.open(temp, _DIR, dir_fd=parent)
        try:
            for name, data in files.items():
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                with os.fdopen(os.open(name, flags, 0o600, dir_fd=directory), "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
            _publish(parent, temp, key)
        finally:
            os.close(directory)
            # Only the named cache products may ever be removed. Never follow a link.
            try:
                old = os.open(temp, _DIR, dir_fd=parent)
            except FileNotFoundError:
                pass
            else:
                try:
                    for name in os.listdir(old):
                        if name in files:
                            os.unlink(name, dir_fd=old)
                finally:
                    os.close(old)
                os.rmdir(temp, dir_fd=parent)
    published = SavedForecast(_root(project_dir), key)
    published.model_cache_sha256 = sha256(files["manifest.json"]).hexdigest()
    return published
