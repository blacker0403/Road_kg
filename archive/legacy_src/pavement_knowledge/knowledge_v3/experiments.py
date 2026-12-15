"""Local I/O and frozen input checks for the 3A experiments."""
import csv
import json

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests

from . import OUTPUT, ROOT, encode, read_jsonl

BENCH = ROOT / "data/benchmark"
NEW = BENCH / "knowledge_v3_unexposed"
OUT = ROOT / OUTPUT
DB = ROOT / "databases/pavement_knowledge.duckdb"
CASES = ROOT / "data/processed/maintenance_cases.jsonl"
P14 = BENCH / "route_a/p14_normative_benchmark.jsonl"
AUDIT = ROOT / "results/research/standard_retrieval/resumed/question_provenance_audit.csv"
COHORTS = (("regression", "four_modules_v2", "formal"), ("holdout", "four_modules_v3_holdout", "holdout"))


def guard():
    check = verify_all_protected_manifests(ROOT)
    if not check["all_intact"] or len(check["manifests"]) != 9:
        raise RuntimeError(check)
    return check


def hashes(paths):
    return {str(p.relative_to(ROOT)): sha256(p) for p in sorted(paths)}


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n",
                    encoding="utf-8")


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: encode(v) if isinstance(v, (dict, list)) else v for k, v in row.items()})


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load_new():
    manifest = json.loads((NEW / "manifest.json").read_text())
    for name, digest in (manifest["inputs_sha256"] | manifest["outputs_sha256"]).items():
        if sha256(ROOT / name) != digest:
            raise ValueError(f"Benchmark input or packet changed: {name}")
    return read_jsonl(NEW / "questions.jsonl")
