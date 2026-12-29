"""Per-project forecast cache. Validate the same bytes that are decoded as Parquet."""
from contextlib import ExitStack, contextmanager
import ctypes
import fcntl
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PosixPath
import stat
import sys
from typing import NamedTuple
from uuid import uuid4

import pandas as pd

from . import CFG, CONFIG_SHA256

_FILES = ("short_term.parquet", "long_term.parquet")
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class CachedForecast(NamedTuple):
    short_term: pd.DataFrame
    long_term: pd.DataFrame
    metadata: dict
    model_cache_sha256: str


class SavedForecast(PosixPath):
    """Keep the directory API and identify the generation published by this writer."""
    model_cache_sha256: str


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"), default=lambda x: x.item()).encode()


def _binding(project_id, data_version, origin, allow_zero_shot_transfer=False,
             schema_version=CFG["cache_schema_version"], config_sha256=CONFIG_SHA256):
    if type(allow_zero_shot_transfer) is not bool or type(origin) is not int:
        raise ValueError("Invalid forecast cache binding")
    return dict(project_id=project_id, data_version=data_version, origin=origin, point_revision="profile_mean_ordered_v2",
                cache_schema_version=schema_version, config_sha256=config_sha256,
                allow_zero_shot_transfer=allow_zero_shot_transfer)


def cache_key(project_id, data_version, origin, allow_zero_shot_transfer=False, **versions):
    return sha256(_json(_binding(project_id, data_version, origin, allow_zero_shot_transfer, **versions))).hexdigest()


@contextmanager
def _locked(project_dir, *, write):
    """Pin each component, including the lock itself, without following links."""
    with ExitStack() as stack:
        def opened(name, flags, parent):
            fd = os.open(name, flags, 0o600, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        path = Path(project_dir).absolute()
        parent = opened(path.anchor, _DIR, None)
        for name in (*path.parts[1:], "models", "prediction_v3_4"):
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


def _read(directory, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("Invalid cache entry")
        return f.read()


def _parquet(frame):
    # A location combines text, nulls and metre offsets. Arrow lists require one element type.
    if "identity" in frame:
        frame = frame.assign(identity=frame.identity.map(lambda key: _json(key).decode()))
    return frame.to_parquet(index=False)


def _frame(payload):
    frame = pd.read_parquet(BytesIO(payload))
    if "identity" in frame:
        frame["identity"] = frame.identity.map(lambda key: tuple(json.loads(key)))
    return frame


def load_cached_forecast(project_dir, *, project_id=None, data_version, origin,
                         allow_zero_shot_transfer=False, strict=False) -> CachedForecast | None:
    binding = _binding(project_id, data_version, origin, allow_zero_shot_transfer)
    key = sha256(_json(binding)).hexdigest()
    try:
        with _locked(project_dir, write=False) as parent:
            directory = os.open(key, _DIR, dir_fd=parent)
            try:
                raw = _read(directory, "manifest.json")
                manifest = json.loads(raw)
                if any(manifest[k] != v for k, v in binding.items()) or manifest["cache_key"] != key:
                    raise ValueError("cache_binding_mismatch")
                payloads = [_read(directory, name) for name in _FILES]
                if any(sha256(data).hexdigest() != manifest["sha256"][name]
                       for name, data in zip(_FILES, payloads)):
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


def save_cached_forecast(project_dir, *, project_id=None, data_version, origin,
                         short_term: pd.DataFrame, long_term: pd.DataFrame, metadata: dict,
                         allow_zero_shot_transfer=False) -> SavedForecast:
    binding = _binding(project_id, data_version, origin, allow_zero_shot_transfer)
    key = sha256(_json(binding)).hexdigest()
    files = dict(zip(_FILES, map(_parquet, (short_term, long_term))))
    files["manifest.json"] = _json(dict(**binding, cache_key=key, metadata=metadata,
                                        sha256={k: sha256(v).hexdigest() for k, v in files.items()}))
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
    published = SavedForecast(project_dir, "models", "prediction_v3_4", key)
    published.model_cache_sha256 = sha256(files["manifest.json"]).hexdigest()
    return published
