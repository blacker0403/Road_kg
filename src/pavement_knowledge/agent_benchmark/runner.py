"""CLI orchestration with explicit evidence boundaries and a read-only summary path."""
import argparse
import json
from pathlib import Path

from .exposure import load_exposure, read_json, scan_exposure, verify_pilot_exposure
from .registry import ROOT, get_adapter
from .statistics import PAIRED_SUITES
from .reporting import blind_pack, build_report, output_directory, verify_blind_pack, write_report
from .schemas import BenchmarkRunReport, TelemetryRecord, TrialRecord, VerificationScores


def _summary(source):
    path = Path(source)
    if path.is_dir():
        report_path, checkpoints = path/"benchmark_report.json", path/"checkpoints.jsonl"
        if not report_path.exists():
            return _summary(checkpoints)
        seed, rows, metadata = _summary(report_path)
        if not checkpoints.is_file():
            return seed, rows, metadata
        new_seed, fresh, detail = _summary(checkpoints)
        suite, = detail
        previous = [r for r in rows if r.suite == suite]
        old_config = metadata.get(suite, {}).get("config")
        if previous and old_config and old_config != detail[suite]["config"]:
            raise ValueError("checkpoint configuration differs from report")
        def completed(records):
            return sum(r.telemetry.unevaluated_reason != "missing_checkpoint" for r in records)
        newer = checkpoints.stat().st_mtime_ns >= report_path.stat().st_mtime_ns
        if completed(fresh) > completed(previous) or (newer and completed(fresh) == completed(previous)):
            metadata[suite] = metadata.get(suite, {}) | detail[suite]
            return new_seed, [r for r in rows if r.suite != suite] + fresh, metadata
        return seed, rows, metadata
    if path.suffix != ".jsonl":
        report = BenchmarkRunReport.model_validate_json(path.read_bytes())
        return report.seed, report.records, report.metadata
    config = read_json(path.with_name("pilot_config.json"))
    with path.open("rb") as stream:
        records = [TrialRecord.model_validate_json(line) for line in stream if line.endswith(b"\n")]
    # A read-only summary of a partial run must count all assigned slots.
    suite = config.get("suite", "tier1_paired_pilot")
    if suite not in PAIRED_SUITES:
        raise ValueError("invalid checkpoint suite")
    adapter = get_adapter(suite)
    tasks = {t.task_id: t for t in adapter.list_tasks()}
    mode = adapter.live_mode if config["mode"] == "qwen" else "offline_smoke_harness_check"
    planned = {(key, run, arm) for key in config["tasks"] for run in range(1, config["runs"]+1)
               for arm in ("legacy", "research_v4")}
    done = {(r.task_id, r.run, r.arm_id) for r in records}
    if len(done) != len(records) or not done <= planned or any(
            r.execution_mode != mode or r.suite != suite or r.suite_version != config.get("suite_version") for r in records):
        raise ValueError("invalid checkpoint identity")
    for key, run, arm in sorted(planned - done):
        records.append(adapter.record(tasks[key], arm, mode, run=run,
            suite_version=config.get("suite_version"), exposure_status=config.get("exposure_status"),
            telemetry=TelemetryRecord(evaluated=False, unevaluated_reason="missing_checkpoint"),
            scores=VerificationScores(strict_pass=False)))
    metadata = {"config": config, "planned_n": len(planned)}
    if suite == "tier1_road_dev_regression":
        metadata.update(suite_version=config["suite_version"], exposure_status=config["exposure_status"],
                        caveats=adapter.spec.caveats)
    elif config.get("suite_version") == "v2":
        metadata.update(verify_pilot_exposure([tasks[k] for k in config["tasks"]], load_exposure()))
    return config["seed"], records, {adapter.suite: metadata}


def run(command, output_dir, *, seed=42, input_dir=None, new_blind_pack=None, **options):
    out = output_directory(output_dir)
    records, metadata = [], {}
    edition = None
    if new_blind_pack is not None:
        edition = Path(new_blind_pack).resolve()
        if edition.exists() or edition.is_relative_to(out/"blind_review_pack") or edition.is_relative_to(out/"coordinator_keys"):
            raise FileExistsError("choose a new versioned directory for the blind edition")
        if edition.is_relative_to(ROOT):
            raise ValueError("blind edition must be external to the repository")
    elif command != "audit-exposure":
        status = verify_blind_pack(out)
        if status == "absent" and command != "summarize" and not options.get("resume"):
            edition = out
    if command == "summarize":
        seed, records, metadata = _summary(input_dir or out)
    elif command == "audit-exposure":
        exposure = scan_exposure()
        tasks = get_adapter("tier1_paired_pilot").list_tasks()
        reuse = verify_pilot_exposure(tasks, exposure)
        metadata["exposure"] = dict(summary=exposure["summary"], missing_files=exposure["missing_files"],
                                    **reuse, matches_materialized=exposure == load_exposure())
        (out/"exposure_registry.json").write_text(json.dumps(exposure, indent=2, ensure_ascii=False, sort_keys=True)+"\n")
        if not metadata["exposure"]["matches_materialized"]:
            raise ValueError("exposure registry drift, see the newly scanned output")
    elif command in ("offline-precheck", "paired-pilot", "dev-regression"):
        if command == "offline-precheck":
            options["mode"] = "offline_smoke"
            for name in ("tier1_road_history", "tier2_v6_native", "tier3_v6_4_mech"):
                adapter = get_adapter(name)
                records.extend(adapter.run(seed=seed))
                metadata[name] = adapter.metadata
        pilot = get_adapter("tier1_road_dev_regression" if command == "dev-regression" else "tier1_paired_pilot")
        records.extend(pilot.run(output_dir=out, seed=seed, **options))
        metadata[pilot.suite] = pilot.metadata
    else:
        raise ValueError("unknown benchmark command")
    report = build_report(command, seed, records, metadata)
    write_report(report, out)
    if edition is not None:
        blind_pack(edition, records)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("audit-exposure", "offline-precheck", "paired-pilot", "dev-regression", "summarize"):
        cmd = sub.add_parser(command)
        cmd.add_argument("--output-dir", required=True, type=Path)
        if command != "audit-exposure":
            cmd.add_argument("--new-blind-pack", type=Path, metavar="DIR",
                             help="fresh edition root for blind_review_pack/ and coordinator_keys/")
        if command == "summarize":
            cmd.add_argument("--input-dir", "--input", type=Path)
        if command in ("paired-pilot", "dev-regression", "offline-precheck"):
            cmd.add_argument("--limit", type=int)
            cmd.add_argument("--seed", type=int, default=42)
            cmd.add_argument("--tracks", nargs="+")
            cmd.add_argument("--runs", type=int, default=1)
            cmd.add_argument("--resume", action="store_true")
        if command in ("paired-pilot", "dev-regression"):
            cmd.add_argument("--mode", choices=("offline_smoke", "qwen"), default="offline_smoke")
            cmd.add_argument("--max-calls-per-arm", type=int, default=120)
            cmd.add_argument("--surge", action="store_true")
    args = vars(parser.parse_args(argv))
    if args.get("tracks"):
        args["tracks"] = [v for group in args["tracks"] for v in group.split(",")]
    report = run(**args)
    print(json.dumps(report.metadata.get("exposure", {"trials": len(report.records), "overview": report.overview}),
                     ensure_ascii=False, indent=2))
    return 0
