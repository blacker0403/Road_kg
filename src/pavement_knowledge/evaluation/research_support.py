"""Shared utilities for Route A (P10-P17): isolated index access, group splits, paired bootstrap, and plotting."""

from __future__ import annotations

from collections import defaultdict
import csv
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version as pkg_version
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import mean, stdev
import subprocess
from typing import Any, Iterable, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np
import yaml

from pavement_knowledge.config import load_config

# Consistent palette with P8 plot_results.py
INK = "#222C3D"
BLUE = "#34679B"
TEAL = "#1A796E"
ORANGE = "#A86235"
RED = "#A63A3A"
PURPLE = "#5E4FA2"
NEUTRAL = "#7C899A"
GRID = "#E3E9EF"


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def load_research_protocol(root: Path) -> dict[str, Any]:
    return yaml.safe_load((root / "configs/research/protocol.yaml").read_text("utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def write_jsonl(path: Path, rows: Iterable[MappingOrDict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows
    )
    path.write_bytes(text.encode("utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_csv(path: Path, records: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not records:
        path.write_text("", encoding="utf-8-sig")
        return
    keys = list(dict.fromkeys(k for row in records for k in row.keys()))
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys)
        writer.writeheader()
        writer.writerows(records)


MappingOrDict = dict[str, Any]


def ensure_isolated_index_dir(root: Path) -> Path:
    """Return a Qdrant index directory safe from file-lock contention with live P9 service."""
    env_override = os.getenv("PK_RETRIEVAL_INDEX_DIR")
    if env_override:
        p = Path(env_override)
        return p if p.is_absolute() else (root / p)

    cfg = load_config(root=root)
    primary = root / cfg.paths.retrieval_index_dir
    mirror = root / "databases/research_index"
    src_manifest = primary / "manifest.json"
    dst_manifest = mirror / "manifest.json"

    needs_sync = (
        not dst_manifest.exists()
        or (src_manifest.exists() and sha256_file(src_manifest) != sha256_file(dst_manifest))
        or not (mirror / "case_semantics.npy").exists()
        or not (mirror / "qdrant/meta.json").exists()
    )
    if needs_sync and primary.exists():
        if mirror.exists():
            shutil.rmtree(mirror, ignore_errors=True)
        shutil.copytree(
            primary,
            mirror,
            ignore=shutil.ignore_patterns(".lock"),
        )
    lock_file = mirror / "qdrant/.lock"
    if lock_file.exists():
        try:
            lock_file.unlink()
        except OSError:
            pass
    os.environ["PK_RETRIEVAL_INDEX_DIR"] = str(mirror)
    return mirror


def collect_runtime_environment(root: Path) -> dict[str, Any]:
    cfg = load_config(root=root)
    weights_cfg = yaml.safe_load(
        (root / "configs/retrieval_weights.yaml").read_text("utf-8")
    )
    emb = weights_cfg["embedding"]
    emb_probe: dict[str, Any]
    try:
        out = subprocess.check_output(
            [
                emb["python"],
                "-c",
                "import json,torch,transformers; print(json.dumps(dict("
                "torch=torch.__version__, transformers=transformers.__version__, "
                "cuda=torch.version.cuda, "
                "device=torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'cpu')))",
            ],
            text=True,
            timeout=25,
        )
        emb_probe = json.loads(out)
    except Exception as exc:
        emb_probe = {"status": "unavailable", "error": type(exc).__name__}

    git_dir = root / ".git"
    git_info: dict[str, Any] = {"is_git_repo": git_dir.exists(), "commit": None}
    if git_dir.exists():
        try:
            commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, text=True, timeout=5
            ).strip()
            dirty = subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=root, text=True, timeout=5
            ).strip()
            git_info = {"is_git_repo": True, "commit": commit, "dirty_lines": len(dirty.splitlines()) if dirty else 0}
        except Exception as exc:
            git_info["error"] = type(exc).__name__

    packages = {}
    for pkg in (
        "duckdb",
        "fastapi",
        "matplotlib",
        "neo4j",
        "numpy",
        "openpyxl",
        "pandas",
        "pyarrow",
        "pydantic",
        "pyyaml",
        "qdrant-client",
        "rank-bm25",
    ):
        try:
            packages[pkg] = pkg_version(pkg)
        except Exception:
            packages[pkg] = None

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "processor": os.environ.get("PROCESSOR_IDENTIFIER", platform.processor()),
        "python": platform.python_version(),
        "project_version": cfg.project.version,
        "git": git_info,
        "uv_lock_sha256": sha256_file(root / "uv.lock") if (root / "uv.lock").exists() else None,
        "packages": packages,
        "embedding_runtime": emb_probe,
    }


class UnionFindGroups:
    """Build connected-component evaluation groups across shared route/block/case/topic keys."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        if x not in self.parent:
            self.parent[x] = x
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb

    def assign_components(self, item_keys: dict[str, Sequence[str]]) -> dict[str, str]:
        token_owner: dict[str, str] = {}
        for item_id, tokens in sorted(item_keys.items()):
            self.find(item_id)
            for tok in tokens:
                if not tok:
                    continue
                if tok in token_owner:
                    self.union(item_id, token_owner[tok])
                else:
                    token_owner[tok] = item_id
        return {item_id: self.find(item_id) for item_id in sorted(item_keys)}


def group_bootstrap_ci(
    grouped_values: Sequence[tuple[str, float | None]],
    repeats: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Question-level mean with cluster-level percentile 95% bootstrap CI."""
    valid = [(str(g), float(v)) for g, v in grouped_values if v is not None]
    if not valid:
        return {
            "n": 0,
            "groups": 0,
            "mean": None,
            "sd": None,
            "ci_low": None,
            "ci_high": None,
        }
    clusters: dict[str, list[float]] = defaultdict(list)
    for g, v in valid:
        clusters[g].append(v)
    xs = [v for _, v in valid]
    ci_low = ci_high = None
    if len(clusters) >= 2 and repeats > 0:
        keys = sorted(clusters.keys())
        sums = np.array([sum(clusters[k]) for k in keys], dtype=float)
        counts = np.array([len(clusters[k]) for k in keys], dtype=float)
        rng = np.random.default_rng(seed)
        idx = rng.integers(0, len(keys), size=(repeats, len(keys)))
        boot_means = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
        ci_low, ci_high = (float(x) for x in np.quantile(boot_means, [0.025, 0.975]))
    return {
        "n": len(xs),
        "groups": len(clusters),
        "mean": float(mean(xs)),
        "sd": float(stdev(xs)) if len(xs) > 1 else 0.0,
        "ci_low": ci_low,
        "ci_high": ci_high,
    }


def paired_group_bootstrap(
    paired_records: Sequence[tuple[str, float | None, float | None]],
    repeats: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Compute paired difference (method_a - method_b) with cluster-level 95% bootstrap CI."""
    diffs = [
        (str(g), float(a) - float(b))
        for g, a, b in paired_records
        if a is not None and b is not None
    ]
    stats = group_bootstrap_ci(diffs, repeats=repeats, seed=seed)
    a_vals = [(str(g), float(a)) for g, a, b in paired_records if a is not None and b is not None]
    b_vals = [(str(g), float(b)) for g, a, b in paired_records if a is not None and b is not None]
    return {
        "n_paired": stats["n"],
        "groups": stats["groups"],
        "mean_a": float(mean(v for _, v in a_vals)) if a_vals else None,
        "mean_b": float(mean(v for _, v in b_vals)) if b_vals else None,
        "mean_diff": stats["mean"],
        "sd_diff": stats["sd"],
        "ci_low": stats["ci_low"],
        "ci_high": stats["ci_high"],
    }


def configure_matplotlib_chinese() -> str:
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    family = next(
        (
            name
            for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei")
            if name in fonts
        ),
        "DejaVu Sans",
    )
    plt.rcParams.update(
        {
            "font.family": [family, "DejaVu Sans"],
            "font.size": 8.5,
            "axes.unicode_minus": False,
            "svg.fonttype": "none",
            "pdf.fonttype": 42,
            "text.color": INK,
            "axes.labelcolor": INK,
            "xtick.color": INK,
            "ytick.color": INK,
            "axes.spines.right": False,
            "axes.spines.top": False,
            "axes.edgecolor": NEUTRAL,
            "legend.frameon": False,
            "figure.facecolor": "white",
            "axes.titlelocation": "left",
        }
    )
    return family


def export_figure(fig: plt.Figure, out_dir: Path, stem: str) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.canvas.draw()
    paths = {}
    for ext, kwargs in (
        ("svg", {}),
        ("pdf", {}),
        ("png", {"dpi": 600}),
    ):
        target = out_dir / f"{stem}.{ext}"
        fig.savefig(target, bbox_inches="tight", pad_inches=0.12, **kwargs)
        paths[ext] = str(target)
    plt.close(fig)
    return paths
