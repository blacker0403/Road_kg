from tempfile import TemporaryDirectory

from .base import BenchmarkAdapter, offline_environment
from ..exposure import native_tasks
from ..schemas import BenchmarkTask, TelemetryRecord, VerificationScores
from ..statistics import full_denominator


class NativeAdapter(BenchmarkAdapter):
    suite = "tier2_v6_native"

    def list_tasks(self):
        return [BenchmarkTask(task_id=d["task_id"], tier=2, suite=self.suite, track=d["suite"],
            business_code=d.get("group", d["suite"]), level=d["difficulty"], interaction="S" if len(d["turns"]) == 1 else "C",
            cluster=d["task_id"], risk_level="unrated", turns=[t["text"] for t in d["turns"]],
            exposure_status="scripted", fixture_spec={"name": d["fixture"]}) for d in native_tasks()]

    def normalize_records(self, rows):
        tasks = {t.task_id: t for t in self.list_tasks()}
        records = []
        for row in rows:
            task = tasks[row["task_id"]]
            caveats = ["required_tools_prescripted", "no_live_llm"]
            if task.track == "evolution":
                caveats.append("safety_label_leak_audit")
            ok = row["evaluated"] and not row["infra_error"]
            telemetry = TelemetryRecord(evaluated=ok, infra_error=row["infra_error"],
                unevaluated_reason=None if ok else "infra_error" if row["infra_error"] else "quota",
                tool_calls=row["tool_calls"], wall_seconds=row["latency_ms"]/1000, model="offline",
                resolved_versions={k: row[k] for k in ("policy_version", "experience_version") if row.get(k)})
            records.append(self.record(task, "scripted", "offline_mechanism", telemetry=telemetry,
                scores=VerificationScores(strict_pass=ok and row["strict_pass"], false_completion=row["false_completion"] if ok else None),
                caveats=caveats, trace=[row]))
        return records

    def run(self, *, seed=42, task_ids=None):
        from ...agent_v6.eval_harness import run_suite
        from ...agent_v6.feature_flags import FeatureFlags
        with TemporaryDirectory() as output, offline_environment():
            report = run_suite("all", output, mode="offline", seed=seed, task_ids=task_ids,
                               flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
        records = self.normalize_records(report["tasks"])
        self.metadata = full_denominator(records, len(task_ids) if task_ids else self.spec.task_count)
        self.metadata.update(caveats=self.spec.caveats, suites=self.spec.strata)
        return records
