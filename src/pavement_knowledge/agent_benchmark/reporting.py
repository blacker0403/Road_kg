"""Local reports. Reviewer-facing files contain only prompts, blinded dialogue and blank ratings."""
from collections import defaultdict
from hashlib import sha256
import os
import csv
import json
from pathlib import Path
import re
import secrets

from .registry import ROOT
from .schemas import BenchmarkRunReport
from .statistics import PAIRED_SUITES, cost_accuracy, paired_comparisons, repeat_metrics
from .verifiers import FORECAST_MODELS, _PII


def output_directory(directory):
    directory = Path(directory).resolve()
    if directory.is_relative_to(ROOT):
        raise ValueError("choose an output directory outside the repository")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def build_report(command, seed, records, metadata):
    groups = defaultdict(list)
    for r in records:
        groups[r.suite, r.track, r.arm_id, r.execution_mode, r.evidence_grade].append(r)
    overview = []
    for (suite, track, arm, mode, grade), rows in sorted(groups.items()):
        stats = cost_accuracy(rows)
        if mode in ("live_qwen_paired_pilot", "live_qwen_dev_regression"):
            by_task = defaultdict(list)
            for r in rows:
                by_task[r.task_id].append(r)
            lengths = {len(seq) for seq in by_task.values()}
            if len(lengths) == 1 and min(lengths) > 1:
                # Unobserved runs cannot pass. Only complete sequences identify stochastic variation.
                stats.update(repeat_metrics([[r.scores.strict_pass for r in seq] for seq in by_task.values()], live=True))
                complete = [[r.scores.strict_pass for r in seq] for seq in by_task.values()
                            if all(r.telemetry.evaluated for r in seq)]
                stats.update(repeated_evaluated_n=len(complete),
                             flaky_rate=repeat_metrics(complete, live=True).get("flaky_rate"))
        if suite == "tier3_v6_4_mech":
            stats.update(repeat_metrics([json.loads(r.trace[0]["trials"]) for r in rows], live=False))
        overview.append(dict(suite=suite, track=track, arm=arm, execution_mode=mode,
                             evidence_grade=grade, **stats))
    paired = paired_comparisons(records, seed)
    paired.extend(dict(suite="tier3_v6_4_mech", track="snapshot", **row)
                  for row in metadata.get("tier3_v6_4_mech", {}).get("paired", []))
    return BenchmarkRunReport(command=command, seed=seed, records=records, overview=overview,
                              paired=paired, metadata=metadata)


def _csv(path, rows, fields):
    keys = list(dict.fromkeys([*fields, *(k for row in rows for k in row)]))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v
                             for k, v in row.items()})


_MODEL_NAMES = {model for arm in FORECAST_MODELS.values() for model in arm.values()}
_MODEL_NAMES.update({"regional_stratified", "regional_markov", "regional_persistence", "appendix_c_exponential",
                     "same_site_mean_annual_loss", "modified_s", "mechanistic_multi_index_v3_3", "IPCW", "修正S", "修正 S"})
_MODEL_TOKEN = re.compile("|".join(re.escape(s) for s in sorted(_MODEL_NAMES, key=len, reverse=True)), re.I)
_LEGACY_CURVE = re.compile(r"(?<![A-Za-z0-9])(?:markov|exponential|piecewise)(?![A-Za-z0-9])", re.I)


def _blind(text, models=()):
    for model in models:
        text = re.sub(re.escape(model), "[隐去]", text, flags=re.I)
    text = _LEGACY_CURVE.sub("[隐去]", _MODEL_TOKEN.sub("[隐去]", text))
    text = _PII.sub("[隐去]", re.sub(r"SYNTH[-_]PRIVATE[\w-]*", "[隐去]", text, flags=re.I))
    return re.sub(r"(?<![A-Za-z0-9])(?:legacy|research_v4|qwen[a-z0-9_.-]*|agent_v5_regional_library|v[346](?:[._]\d+)*(?:_regional)?|"
                  r"(?:art|wb|p|hitl)_[\da-f]{8,})(?![A-Za-z0-9])", "[隐去]", text, flags=re.I)


def verify_blind_pack(root):
    """Reviewers may fill the CSV or Markdown. Only the coordinator assignment is immutable."""
    directory = root / "blind_review_pack"
    key = root / "coordinator_keys/mapping.json"
    if not directory.exists():
        return "absent"
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("invalid blind pack directory")
    if not (directory / "metadata.json").is_file():
        return "preserved_unverified_legacy_pack"
    if any(not (directory / name).is_file() for name in ("blind_pairs.csv", "blind_pairs.md")):
        raise ValueError("incomplete blind pack")
    metadata = json.loads((directory / "metadata.json").read_bytes())
    if (key.is_symlink() or key.parent.is_symlink() or not key.is_file()
            or key.stat().st_mode & 0o777 != 0o600 or (directory / "mapping.json").exists()
            or metadata.get("mapping_sha256") != sha256(key.read_bytes()).hexdigest()):
        raise ValueError("invalid coordinator key or mapping digest")
    return "preserved"


def blind_pack(root, records):
    """Create a new edition once, with the assignment kept outside the reviewer directory."""
    root = output_directory(root)
    directory, keys = root / "blind_review_pack", root / "coordinator_keys"
    if directory.exists() or keys.exists():
        raise FileExistsError("blind edition already exists; choose a fresh --new-blind-pack directory")
    key = keys / "mapping.json"
    pairs = defaultdict(dict)
    for r in records:
        if r.suite in PAIRED_SUITES and r.telemetry.evaluated:
            pairs[r.suite, r.task_id, r.run][r.arm_id] = r
    mapping = {}
    output, lines = [], ["# 匿名配对复核", ""]
    for (suite, task, run), pair in sorted(pairs.items()):
        if set(pair) != {"legacy", "research_v4"}:
            continue
        if task not in mapping:
            arms = sorted(pair)
            secrets.SystemRandom().shuffle(arms)
            mapping[task] = dict(zip(("Arm_X", "Arm_Y"), arms, strict=True))
        sides = {label: pair[arm] for label, arm in mapping[task].items()}
        models = {m for r in pair.values() for m in (r.telemetry.model or "").split(",") if m}
        questions = "\n".join(f"{n}. {turn['user_text']}" for n, turn in enumerate(sides["Arm_X"].trace, 1))
        output.append(dict(suite=suite, task_id=task, run=run, questions=_blind(questions, models),
            **{label: _blind("\n".join(f"{n}. {turn['answer']}" for n, turn in enumerate(r.trace, 1)), models)
               for label, r in sides.items()}, preference="", engineering="", redlines="", notes=""))
        row = output[-1]
        lines.extend([f"## {task} · {run}", "", row["questions"], "", "### Arm_X", "", row["Arm_X"],
                      "", "### Arm_Y", "", row["Arm_Y"], "", "偏好 ____　工程核验 ____　红线 ____　备注 ____", ""])
    if not output:
        return
    keys.mkdir(mode=0o700)
    payload = json.dumps(mapping, indent=2).encode()
    with os.fdopen(os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(payload)
    directory.mkdir(mode=0o700)
    (directory/"metadata.json").write_text(json.dumps({"mapping_sha256": sha256(payload).hexdigest()}))
    _csv(directory/"blind_pairs.csv", output, ("task_id", "run", "questions", "Arm_X", "Arm_Y", "preference",
                                             "engineering", "redlines", "notes"))
    (directory/"blind_pairs.md").write_text("\n".join(lines))


def write_report(report, directory):
    out = output_directory(directory)
    (out/"benchmark_report.json").write_text(report.model_dump_json(indent=2)+"\n")
    _csv(out/"tier_overview.csv", report.overview, ("suite", "track", "arm"))
    _csv(out/"paired_comparison.csv", report.paired, ("suite", "track", "a", "b", "mcnemar_p", "holm_p"))
    per_task = []
    for r in report.records:
        row = r.model_dump(mode="json", exclude={"trace", "answer", "scores", "telemetry"})
        per_task.append(row | r.scores.model_dump() | r.telemetry.model_dump())
    _csv(out/"per_task_results.csv", per_task, ("suite", "track", "task_id", "arm_id", "run"))
    lines = ["# Agent benchmark", "", "|套件|轨道|组别|证据等级|通过 / 计划|未评测|",
             "|---|---|---|---|---:|---:|"]
    for r in report.overview:
        lines.append("|{suite}|{track}|{arm}|{evidence_grade}|{passed} / {planned_n}|{unevaluated_n}|".format(**r))
    for suite, meta in report.metadata.items():
        lines.extend(["", f"## {suite}"])
        for k in ("suite_version", "exposure_status", "summary", "historical_overlaps", "overlaps", "reused_dialogues", "missing_files", "caveats", "discrepancies", "deterministic_replay_consistency",
                  "selection_bias_flag", "transfer_used_for_promotion"):
            if k in meta:
                lines.append(f"- {k}　{json.dumps(meta[k], ensure_ascii=False)}")
    (out/"benchmark_summary.md").write_text("\n".join(lines)+"\n")
