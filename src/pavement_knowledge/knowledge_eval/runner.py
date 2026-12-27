"""Versioned, fail-fast offline run. The expert key never enters the result objects."""

import argparse
import csv
import ctypes
import json
import os
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest.mock import patch

from ..agent_v5 import MOUNT, mounted_database
from ..core.hashing import sha256
from ..knowledge_v4_1 import CONFIG as PCST_CONFIG
from ..knowledge_v4_1 import RULES
from . import CONFIG, RESEARCH, ROOT
from . import eval_k1_governance as k1
from . import eval_k2_normative as k2
from . import eval_k3_tables as k3
from . import eval_k4_documents as k4
from . import eval_k5_cases as k5
from . import eval_k6_continuity as k6
from .providers import Providers
from .schemas import DatabaseSource, Provenance
from .stats import BOOTSTRAPS, PERMUTATIONS, SEED

DEFAULT_OUTPUT = RESEARCH / "knowledge_eval_v1"
# Continuity consumes the completed retrieval evidence and is independent of case routing.
MODULES = {"k1": k1, "k2": k2, "k3": k3, "k4": k4, "k6": k6, "k5": k5}
METADATA = {
    "seed": SEED,
    "bootstrap_resamples": BOOTSTRAPS,
    "permutations": PERMUTATIONS,
    "exact_nonzero_limit": 20,
    "inference": "two-sided unadjusted paired swaps; question bootstrap percentile 95%; method minus reference",
    "ranking": "binary anchor relevance; truncation at 10; missing corpus anchors score zero",
    "packing": "shared production top-3, 3200 verbatim characters, two directed hops; micro recall = total hits / total required",
    "dense": "cosine only on scored items; negative controls enforce typed corpus scope",
    "documents": "deterministic synthetic files and supplied page OCR; relevance at exact child locator and kind",
    "cases": "descriptive, noncausal; independently filtered cohort, five nearest pre-PCI to median, case ID tie-break",
    "prices": "scenario/reference, no contract or administrative approval",
}


def _timestamp():
    return datetime.now(UTC).isoformat()


def _source_name(path):
    return str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path)


def _hashes(paths):
    return {_source_name(p): sha256(p) for p in sorted(paths)}


def _provenance(mode, providers, start):
    package = Path(__file__).parent
    runtime = package.parent / "agent_v6"
    code = [
        *package.glob("*.py"),
        ROOT / "scripts/knowledge_eval/run_knowledge_eval.py",
        *(
            runtime / (name + ".py")
            for name in (
                "case_prototypes",
                "knowledge_index",
                "evidence_graph",
                "document_pipeline",
                "supplemental_tables",
                "vision_summarizer",
                "unified_knowledge_store",
                "unified_project",
                "feature_flags",
            )
        ),
        package.parent / "agent_v5/config_v5.py",
        package.parent / "agent_v5/domain_search.py",
        package.parent / "knowledge_v4_2/holistic_view.py",
        package.parent / "knowledge_v4_1/__init__.py",
        package.parent / "knowledge_v4_1/pcst_packer.py",
    ]
    database = mounted_database().resolve(strict=True)
    configs = [
        *CONFIG.glob("*.json"),
        CONFIG.parent / "knowledge_v4_2/corpus_completeness_queries.json",
        CONFIG.parent / "agent_v5/agent_v5.yaml",
        PCST_CONFIG,
        ROOT / "ontology/treatment_taxonomy.yaml",
        RULES,
    ]
    inputs = [
        ROOT / "data/processed/clauses.jsonl",
        database,
        MOUNT["h1"],
        MOUNT["matrix"],
        k1.EDGES,
        k1.SIGNOFF,
        k1.PENDING,
        k1.AUDIT,
        RESEARCH / "knowledge_v4_2/manifest.json",
        *(ROOT / f"data/knowledge_{v}/normative_corpus_{v}.jsonl" for v in ("v4_2", "v4_3")),
    ]
    corpus = _hashes(inputs)
    return Provenance(
        mode,
        sha256(Path(__file__)),
        _hashes(code),
        _hashes(configs),
        corpus,
        DatabaseSource(str(database), corpus[_source_name(database)], ["k3", "k5", "k6"]),
        providers.telemetry(),
        start,
        _timestamp(),
    )


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data.encode("utf-8"))
            stream.flush()
            os.fchmod(stream.fileno(), 0o600)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _csv(rows):
    buffer = StringIO(newline="")
    fields = list(dict.fromkeys(k for r in rows for k in r))
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for r in rows:
        writer.writerow({k: _encode(v) if isinstance(v, (dict, list, tuple)) else v for k, v in r.items()})
    return buffer.getvalue()


def _md_table(title, rows):
    if not rows:
        return []
    keys = list(rows[0])

    def cell(v):
        text = _encode(v) if isinstance(v, (list, dict)) else str(v)
        return text.replace("|", "\\|").replace("\n", " ")

    return [
        "",
        "## " + title,
        "",
        "| " + " | ".join(keys) + " |",
        "|" + "---|" * len(keys),
        *["| " + " | ".join(cell(r.get(k, "")) for k in keys) + " |" for r in rows],
    ]


def _publish(out, requested, results, provenance):
    gates = [asdict(g) for result in results.values() for g in result.gates]
    failed = [g for g in gates if not g["passed"]]
    kpis = {m: r.kpis for m, r in results.items()}
    summary = {
        "status": "FAIL" if failed else "PASS",
        "requested": requested,
        "executed": list(results),
        "not_run": [m for m in requested if m not in results],
        "stopped_at": failed[0]["module"] if failed else None,
        "provenance": asdict(provenance),
        "metadata": METADATA,
        "kpis": kpis,
        "hard_gates": gates,
        "passed": len(gates) - len(failed),
        "failed": len(failed),
    }
    report = ["# Knowledge evaluation"]
    report += _md_table(
        "Run",
        [
            {
                "mode": provenance.mode,
                "status": summary["status"],
                "passed": summary["passed"],
                "failed": len(failed),
                "not_run": summary["not_run"],
            }
        ],
    )
    report += _md_table("Hard gates", [{k: v for k, v in g.items() if k != "detail"} for g in gates])
    payload = {"summary": summary, "tables": {}}
    for m, result in results.items():
        folder = out / m
        folder.mkdir(mode=0o700, exist_ok=True)
        _write(folder / "details.json", _encode(asdict(result)))
        payload["tables"][m] = result.tables
        report += _md_table(
            m.upper(), [{"metric": k, "value": v} for k, v in result.kpis.items() if not isinstance(v, list)]
        )
        for name, rows in result.tables.items():
            if rows:
                _write(folder / (name + ".csv"), _csv(rows))
            if name in {
                "ablation",
                "contrasts",
                "packing_summary",
                "conflicts",
                "strata",
                "security",
                "projection",
                "frontier",
            }:
                report += _md_table(m.upper() + " / " + name, rows)
    if failed:
        _write(out / "failure_evidence.json", _encode(failed))
        report += _md_table("Failed probes", failed)
    else:
        (out / "failure_evidence.json").unlink(missing_ok=True)
    _write(out / "knowledge_eval_report.md", "\n".join(report) + "\n")
    _write(out / "dashboard_payload.json", _encode(payload))
    _write(out / "summary.json", _encode(summary))
    return summary


def _selection(modules):
    names = list(MODULES) if modules == "all" else modules.split(",")
    if not set(names) <= MODULES.keys() or len(names) != len(set(names)):
        raise ValueError("Expected all or unique comma-separated k1,...,k6")
    return [m for m in MODULES if m in names]


def _validate_previous_run(out):
    """Allow only known outputs with an unscored review. Never open the private key."""
    files = {
        out / name
        for name in (
            "summary.json",
            "dashboard_payload.json",
            "knowledge_eval_report.md",
            "failure_evidence.json",
        )
    }
    dirs = {out / m for m in MODULES}
    for folder in dirs:
        detail = folder / "details.json"
        if folder.is_symlink() or detail.is_symlink():
            raise FileExistsError("Unrecognized evaluation output")
        if detail.is_file():
            files.add(detail)
            files.update(folder / f"{name}.csv" for name in json.loads(detail.read_bytes())["tables"])
    blind = out / "blind_pack_v4_3"
    worksheet = blind / "reviewer/worksheet.csv"
    dirs.update((blind, worksheet.parent))
    files.update((worksheet, blind / "mapping.json"))
    existing = set(out.rglob("*"))
    if (
        not (out / "summary.json").is_file()
        or existing - files - dirs
        or any(p.is_symlink() or p.is_dir() != (p in dirs) for p in existing)
    ):
        raise FileExistsError("Unrecognized evaluation output")
    if blind.exists() and not worksheet.is_file():
        raise FileExistsError("Incomplete expert review")
    if worksheet.exists():
        with worksheet.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            fields = ("score_A", "score_B", "preference", "comments")
            header = reader.fieldnames or []
            known = {*fields, "pair_id", "question", "evidence_A", "evidence_B"}
            if len(set(header)) != len(header) or not set(fields) <= set(header) <= known:
                raise FileExistsError("Unrecognized expert review")
            if any(None in row or any(row[k] != "" for k in fields) for row in reader):
                raise FileExistsError("Preserving nonblank expert review")


def _output(path, *, replace=False):
    out = Path(path).expanduser().resolve()
    protected = [
        ROOT / d
        for d in (
            "data",
            "databases",
            "ontology",
            "archive",
            "configs",
            "docs",
            "src",
            "scripts",
            "tests",
            ".venv",
            ".git",
            "results/research/knowledge_v4_2",
            "results/research/knowledge_v4_3",
            "results/research/road_benchmark",
            "results/research/thesis_evaluation_v3",
        )
    ]
    if any(out.is_relative_to(p) or p.is_relative_to(out) for p in protected):
        raise ValueError("Choose a separate evaluation output directory")
    if out.exists() and any(out.iterdir()):
        if not replace or out != DEFAULT_OUTPUT:
            raise FileExistsError("Output must be empty to preserve prior runs and sealed worksheets")
        _validate_previous_run(out)
    return out


def _exchange(stage, out):
    """Atomically exchange two nonempty sibling directories or leave both untouched."""
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(stage), os.fsencode(out)
    if sys.platform == "darwin":
        rc = libc.renamex_np(src, dst, 2)  # RENAME_SWAP
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        rc = libc.renameat2(-100, src, -100, dst, 2)  # AT_FDCWD, RENAME_EXCHANGE
    else:
        raise OSError("Atomic directory exchange unavailable. Choose a fresh output path.")
    if rc:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(out))


def _preflight(requested, skip_blind_pack):
    if "k2" in requested or ("k6" in requested and not skip_blind_pack):
        k2.load_suite()
    for module, name in (("k3", "table_conflict"), ("k4", "doc_retrieval"), ("k5", "case_retrieval")):
        if module in requested:
            json.loads((CONFIG / f"{name}_suite.json").read_bytes())


def run(modules="all", mode="fast-no-mps", output_dir=DEFAULT_OUTPUT, skip_blind_pack=False):
    requested = _selection(modules)
    replace = modules == "all" and mode == "full-mps" and not skip_blind_pack
    out = _output(output_dir, replace=replace)
    start = _timestamp()
    results = {}
    with (
        TemporaryDirectory() as temp,
        patch.dict(os.environ, PK_V6_EMBED_CACHE_DIR=str(Path(temp).resolve())),
    ):
        providers = Providers(mode)
        _preflight(requested, skip_blind_pack)
        provenance = _provenance(mode, providers, start)
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=out.name + ".staging-", dir=out.parent) as staging:
            stage = Path(staging)
            for m in requested:
                print(f"{m.upper()} {mode}", flush=True)
                if m == "k6":
                    result = k6.run(providers, stage, skip_blind_pack, results.get("k2"))
                else:
                    result = MODULES[m].run(providers)
                results[m] = result
                provenance.telemetry = providers.telemetry()
                if any(not g.passed for g in result.gates):
                    break
            provenance.database.modules = [m for m in provenance.database.modules if m in results]
            if (
                mounted_database().resolve() != Path(provenance.database.path)
                or sha256(mounted_database()) != provenance.database.sha256
            ):
                raise RuntimeError("Mounted database changed during evaluation")
            provenance.finished_utc = _timestamp()
            summary = _publish(stage, requested, results, provenance)
            # Reviewers may have entered scores while models were running.
            _output(out, replace=replace)
            if not out.exists() or not any(out.iterdir()):
                stage.replace(out)
            elif summary["status"] == "PASS":
                _exchange(stage, out)
            else:
                failed = out.with_name(stage.name.replace(".staging-", ".failed-"))
                stage.rename(failed)
                print(f"Failed evaluation saved in {failed}", file=sys.stderr)
            return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--modules", default="all", help="all or k1,k2,...")
    parser.add_argument("--mode", choices=("full-mps", "fast-no-mps"), default="fast-no-mps")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--skip-blind-pack", action="store_true")
    args = parser.parse_args()
    summary = run(**vars(args))
    print(_encode({k: summary[k] for k in ("status", "executed", "not_run", "passed", "failed")}))
    return int(summary["status"] != "PASS")
