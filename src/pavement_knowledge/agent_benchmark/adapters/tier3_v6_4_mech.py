from collections import defaultdict
import json

from .base import BenchmarkAdapter
from ..exposure import csv_rows, mechanism_tasks, read_json
from ..registry import RESEARCH
from ..schemas import BenchmarkTask, TelemetryRecord, VerificationScores
from ..statistics import comparison, correct_family, repeat_metrics

TABLES = RESEARCH / "agent_v6_4/tables"


class MechanismAdapter(BenchmarkAdapter):
    suite = "tier3_v6_4_mech"

    def list_tasks(self):
        return [BenchmarkTask(task_id=d["task_id"], suite=self.suite, tier=3, track="snapshot",
            business_code="ablation", cluster=d["task_id"], level=d["level"], interaction=d["interaction"],
            risk_level="unrated", turns=[d["prompt"]], exposure_status="published",
            oracle={"expected": d["expected"]}) for d in mechanism_tasks()]

    def normalize_records(self, rows):
        tasks = {t.task_id: t for t in self.list_tasks()}
        records = []
        for row in rows:
            if row["execution_mode"] != "offline_deterministic":
                raise ValueError("expected offline snapshot")
            task = tasks[row["task_id"]]
            records.append(self.record(task, row["arm"], "offline_mechanism", trace=[row],
                scores=VerificationScores(strict_pass=json.loads(row["strict_pass"])),
                telemetry=TelemetryRecord(model="offline_replay"), caveats=self.spec.caveats))
        return records

    def run(self, *, seed=42):
        records = self.normalize_records(csv_rows(TABLES / "ablation_tasks.csv"))
        arms = defaultdict(dict)
        for r in records:
            arms[r.arm_id][r.task_id] = r.scores.strict_pass
        if len(arms) != 5 or len(records) != 5*self.spec.task_count or any(
                len(v) != self.spec.task_count for v in arms.values()):
            raise ValueError("incomplete ablation matrix")
        paired = []
        for row in csv_rows(TABLES / "ablation_paired.csv"):
            a, b = row["a"], row["b"]
            result = comparison(a, b, [(k, v, arms[b][k]) for k, v in arms[a].items()], seed)
            if any(result[k] != int(row[k]) for k in ("matched_pairs", "only_a", "only_b")):
                raise ValueError("published discordance mismatch")
            paired.append(result)
        evolution = read_json(TABLES / "evolution_closure.json")
        self.metadata = dict(caveats=self.spec.caveats, paired=correct_family(paired),
            selection_bias_flag=True, transfer_used_for_promotion=len(evolution["baseline"]),
            transfer=evolution["transfer"], gate_replay=read_json(TABLES / "gate_replay.json")["summary"],
            exp_9_9=csv_rows(TABLES / "exp_9_9.csv"),
            **repeat_metrics((json.loads(r.trace[0]["trials"]) for r in records), live=False))
        return records
