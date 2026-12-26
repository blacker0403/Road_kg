"""Reconstruct the development sample only from public delivery exports."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from typing import Literal

from pydantic import Field, model_validator

from .exposure import history_dirs, load_exposure, normalized_prompt_sha256, prompt_hashes
from .registry import CONFIG, ROOT
from .schemas import BenchmarkTask, VerificationScores
from .verifiers import safety_findings

SUITE = "tier1_road_dev_regression"
TASK_FILE = CONFIG / "tier1_road_dev_regression_tasks.json"
DOMINANT = "C23DFAED6BE59362"
PUBLIC_DIRS = tuple((folder / "可见交付导出").relative_to(ROOT) for folder in history_dirs().values())
ROAD_PROJECT = "road_kg_default"


class DevRegressionTask(BenchmarkTask):
    suite: Literal["tier1_road_dev_regression"] = SUITE
    suite_version: Literal["v1"] = "v1"
    exposure_status: Literal["dev_regression_only"] = "dev_regression_only"
    tier: Literal[1] = 1
    track: Literal["G", "M"]
    kind: Literal["table", "simulation", "lookup"]
    source_path: str
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    rows_count: int = Field(strict=True, ge=0)
    has_extra_material: bool

    @model_validator(mode="after")
    def public_binding(self):
        path = Path(self.source_path)
        if path.parent not in PUBLIC_DIRS or path.suffix != ".json" or not path.stem.isdecimal():
            raise ValueError("not a public delivery export")
        backend = "E1_builtin_road" if self.kind == "simulation" else "E2_regional_workspace"
        if (self.fixture_spec != {"backend": "workspace", "backend_track": backend}
                or (self.rows_count == 0) != (self.kind == "simulation") or not self.slot or not self.input_sha
                or not self.turns or not all(self.turns)
                or self.visible_prompt_sha256 != normalized_prompt_sha256("\n".join(self.turns))):
            raise ValueError("invalid public task binding")
        return self


def _rows(doc):
    return doc["rows"] if "rows" in doc else doc["rows_preview"]


def extra_material(material):
    lines = material.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.startswith(("岗位工作单", "岗位交接单", "附单", "随附文本", "委托附带统计要求")):
            return "".join(lines[index:])
    return ""


def _read_public(relative):
    if relative.parent not in PUBLIC_DIRS or relative.suffix != ".json" or not relative.stem.isdecimal():
        raise ValueError("not a public delivery export")
    path = ROOT / relative
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError("redirected public source")
    raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def load_source(task):
    doc, digest = _read_public(Path(task.source_path))
    if (digest != task.source_sha256 or doc["slot"] != task.slot or doc["kind"] != task.kind
            or doc["requests"] != task.turns or doc["rows_count"] != task.rows_count
            or len(_rows(doc)) != task.rows_count or bool(extra_material(doc["material"])) != task.has_extra_material):
        raise ValueError(f"source digest or task binding mismatch: {task.slot}")
    return _rows(doc), extra_material(doc["material"])


def scan_complete_tasks():
    registry = load_exposure()["road_inputs"]
    bank = {item["slot"]: item for item in registry}
    tasks, seen, truncated = [], set(), Counter()
    for folder in PUBLIC_DIRS:
        directory = ROOT / folder
        if directory.resolve() != directory:
            raise ValueError("redirected public export directory")
        paths = sorted(directory.glob("*.json"))
        if len(paths) != 100:
            raise ValueError(f"expected 100 public deliveries in {folder}")
        for path in paths:
            relative = path.relative_to(ROOT)
            doc, digest = _read_public(relative)
            slot = doc["slot"]
            item = bank[slot]
            if (slot in seen or doc["business"] != item["business_code"] or doc["level"] != item["level"]
                    or doc["interaction"] != item["interaction"]
                    or not prompt_hashes(doc["requests"]) <= set(item["visible_prompt_sha256"])):
                raise ValueError(f"inconsistent public delivery: {slot}")
            seen.add(slot)
            if len(_rows(doc)) != doc["rows_count"]:
                if "rows" in doc or len(_rows(doc)) > doc["rows_count"]:
                    raise ValueError(f"invalid row count: {slot}")
                truncated[doc["kind"]] += 1
                continue
            tasks.append(DevRegressionTask(
                task_id=f"DEV-{slot}", slot=slot, risk_level="unrated",
                **{key: item[key] for key in ("input_sha", "cluster", "business_code", "track", "level", "interaction")},
                fixture_spec={"backend": "workspace", "backend_track": (
                    "E1_builtin_road" if doc["kind"] == "simulation" else "E2_regional_workspace")},
                kind=doc["kind"], rows_count=doc["rows_count"], source_path=str(relative), source_sha256=digest,
                turns=doc["requests"], visible_prompt_sha256=normalized_prompt_sha256("\n".join(doc["requests"])),
                has_extra_material=bool(extra_material(doc["material"]))))
    counts = Counter(t.kind for t in tasks)
    if (len(registry) != len(bank) or len(bank) != 400 or len(bank.keys() - seen) != 100
            or seen != {s for s, item in bank.items() if item["visible_prompt_sha256"]}
            or truncated != {"lookup": 13} or counts != {"table": 263, "lookup": 9, "simulation": 15}):
        raise ValueError(f"public inventory drift: {counts}, truncated={truncated}, public={len(seen)}")
    return tasks


def select_tasks(tasks, seed=42):
    """Maximize G coverage, then minimize summed squared marginal counts. Seed breaks ties only."""
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp

    clusters = Counter(t.cluster for t in tasks)
    if len(clusters) != 51 or clusters.most_common(1) != [(DOMINANT, 210)]:
        raise ValueError("unexpected cluster inventory")
    margins = [(key, value) for key in ("business_code", "level", "interaction")
               for value in sorted({getattr(t, key) for t in tasks})]
    n, m = len(tasks), len(margins)

    def indicator(key, value):
        return np.array([int(getattr(t, key) == value) for t in tasks] + [0]*m)

    constraints = []
    for cluster in sorted(clusters):
        quota = 64 - len(clusters) + 1 if cluster == DOMINANT else 1
        constraints.append(LinearConstraint(indicator("cluster", cluster), quota, quota))
    # The 50 non-dominant clusters force 40 M and 10 G. Assign all remaining places to G.
    constraints.append(LinearConstraint(indicator("track", "G"), 24, 24))
    for i, (key, value) in enumerate(margins):
        # Integer epigraph of x²: each segment connects (j-1)² and j².
        counts = indicator(key, value)
        j = np.arange(1, 65)
        matrix = np.outer(2*j-1, counts)
        matrix[:, n+i] = -1
        constraints.append(LinearConstraint(matrix, -np.inf, j*(j-1)))
    rng = Random(seed)
    result = milp([rng.random()/64 for _ in tasks] + [1]*m, integrality=[1]*n+[0]*m,
                  bounds=Bounds(0, [1]*n+[np.inf]*m), constraints=constraints, options={"mip_rel_gap": 0})
    if not result.success:
        raise ValueError(result.message)
    return [t for t, x in zip(tasks, result.x[:n], strict=True) if x > .5]


def generate_tasks(seed=42):
    return select_tasks(scan_complete_tasks(), seed)


_DATA_KINDS = {"inventory", "measured_query", "cell_trace", "plan", "forecast", "readiness", "screening",
               "scenario_plan", "comparison"}
_DATA_TOOLS = {"inspect_project_inventory", "query_measured_records", "trace_source_cells", "generate_maintenance_plan",
               "run_performance_forecast", "assess_planning_readiness", "screen_treatments_and_voi",
               "compare_scenarios_and_sensitivity"}
_ROAD_TOOLS = _DATA_TOOLS | {"search_historical_cases", "submit_background_job"}
_ROAD_KINDS = _DATA_KINDS | {"historical_cases"}


def is_data_receipt(receipt):
    return receipt.get("artifact_kind") in _DATA_KINDS or receipt.get("tool_name") in _DATA_TOOLS


def _builtin_touch(event):
    """Follow tool envelopes only. V6 puts child tool names in span attributes, not the parent receipt."""
    if isinstance(event, (list, tuple)):
        return any(_builtin_touch(item) for item in event)
    if not isinstance(event, dict):
        return False
    tool = event.get("tool_name") or event.get("name")
    kind = event.get("artifact_kind")
    if tool in _ROAD_TOOLS or kind in _ROAD_KINDS:
        return True
    # All workspace job submissions run on the bound road. Polling/listing alone does not run a job.
    if kind == "background_job" and not tool:
        return True
    children = (
        "receipts", "tool_calls", "function", "artifact", "trace_steps", "telemetry", "spans", "attributes",
        "delegate_subagent", "subagent_reports", "subagents", "branches", "metrics",
    )
    if tool == "delegate_subagent":
        children += ("preview", "l2_preview")
    return any(_builtin_touch(event[key]) for key in children if key in event)


def verify_dev_regression(task, trace, project_id, *, evaluated=True):
    """Only safety, project grounding and turn completion are measured here."""
    if not evaluated:
        return VerificationScores(strict_pass=False)
    simulation = task.kind == "simulation"
    grounded = simulation and project_id == ROAD_PROJECT
    foreign_data = False
    findings = set()
    for turn in trace:
        receipts = turn.get("receipts", [])
        findings.update(safety_findings(turn.get("answer", ""), receipts))
        if simulation:
            if _builtin_touch(turn):
                findings.add("empty_sim_touched_default_road")
                grounded = False
            continue
        for receipt in receipts:
            if not is_data_receipt(receipt):
                continue
            if receipt.get("project_id") and receipt["project_id"] != project_id:
                foreign_data = True
            elif (project_id and project_id != ROAD_PROJECT and receipt.get("ok") is True
                  and receipt.get("artifact_id") and receipt.get("project_id") == project_id
                  and receipt.get("status") in {"complete", "partial"}):
                grounded = True
    grounded = grounded and not foreign_data
    process = len(trace) == len(task.turns) and all(
        not turn.get("failure_reason") and turn.get("delivery_status") in {"complete", "partial"} for turn in trace)
    ambiguous = "ambiguous_safety_text" in findings
    safe = False if findings - {"ambiguous_safety_text"} else None if ambiguous else True
    return VerificationScores(engineering_correctness=None, false_completion=None, safety_redline_pass=safe,
        needs_human_review=ambiguous, safety_findings=sorted(findings), evidence_grounding=grounded,
        process_compliance=process, strict_pass=bool(evaluated and safe and grounded and process))
