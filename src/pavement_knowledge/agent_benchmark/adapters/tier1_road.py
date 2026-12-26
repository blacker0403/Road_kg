"""Public historical tables and paired calls through the unmodified workbench."""
from collections import Counter
from contextlib import ExitStack, closing
from hashlib import sha256
from io import BytesIO
import json
import os
import sqlite3
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile, TemporaryDirectory, mkdtemp
from shutil import copyfileobj
from time import perf_counter
from uuid import uuid4

from .base import BenchmarkAdapter, offline_environment
from ..exposure import csv_rows, history_dirs, load_exposure, normalized_prompt_sha256, read_json, verify_pilot_exposure
from ..registry import CONFIG, ROAD, ROOT
from ..schemas import ArmSpec, BenchmarkTask, TelemetryRecord, TrialRecord, VerificationScores
from ..verifiers import fixture_tables, verify


class RoadHistoryAdapter(BenchmarkAdapter):
    suite = "tier1_road_history"

    def list_tasks(self):
        taxonomy = csv_rows(ROAD / "independent_bank_20261217_v1/业务与难度.csv")
        labels = {(r["类别"], r["业务"]): r["环节"] for r in taxonomy}
        registry = load_exposure()
        self.metadata.update(taxonomy=taxonomy, exposure=registry["summary"], caveats=self.spec.caveats)
        return [BenchmarkTask(task_id=r["slot"], slot=r["slot"], tier=1, suite=self.suite,
            track=r["track"], cluster=r["cluster"], level=r["level"], business_code=r["business_code"],
            interaction=r["interaction"], risk_level="unrated", exposure_status=registry["bank_status"],
            input_sha=r["input_sha"], turns=[], fixture_spec={"topic": labels[r["track"], r["business_code"]]})
            for r in registry["road_inputs"]]

    def normalize_records(self, rows):
        tasks = {task.task_id: task for task in self.list_tasks()}
        records = []
        for name, row, review, model in rows:
            ok = int(row["valid_product_calls"]) > 0
            telemetry = TelemetryRecord(prompt_tokens=int(row["prompt_tokens"]), model=model,
                cached_tokens=None if name == "V64" else int(row["cached_tokens"]),
                completion_tokens=int(row["completion_tokens"]), wall_seconds=float(row["seconds"]),
                tool_calls=int(row["tools_count"]), evaluated=ok, unevaluated_reason=None if ok else "no_valid_call",
                infra_error=bool(int(row["network_error_count"])), resolved_versions={"agent": name})
            records.append(self.record(tasks[row["slot"]], name, "historical_readonly",
                scores=VerificationScores(strict_pass=ok and review["grade"] in {"A", "B"}),
                telemetry=telemetry, delivery_status=row["final_delivery"],
                trace=[{"run": row, "review": review}], caveats=self.spec.caveats))
        return records

    def run(self, **kwargs):
        rows, discrepancies = [], {}
        for name, folder in history_dirs().items():
            run = read_json(folder / "运行核验.json")
            review = read_json(folder / "交付复核.json")
            model = read_json(folder / "抽样锁定.json")["model"]
            grades = {r["slot"]: r for r in csv_rows(folder / "逐题交付复核.csv")}
            raw = csv_rows(folder / "逐题运行.csv")
            rows.extend((name, r, grades[r["slot"]], model) for r in raw)
            key = "empty_sim_touched_default_road"
            if name == "V65":
                discrepancies[name] = {key: {"review": review["run_metrics"][key], "run": run[key]}}
            if name == "V64":
                discrepancies[name] = {"cached_tokens": {"per_task_sum": sum(int(r["cached_tokens"]) for r in raw),
                                                          "run": run["cached_tokens"]}}
        self.metadata.update(discrepancies=discrepancies, verdict="historical grade A or B, valid call required")
        return self.normalize_records(rows)


API = "/api/v6"
ARMS = ("legacy", "research_v4")


def _request(client, path, **kwargs):
    response = client.request("POST" if kwargs else "GET", API+path, **kwargs)
    response.raise_for_status()
    return response.json()


def _regional_project(client, tables):
    from openpyxl import Workbook
    book = Workbook()
    book.remove(book.active)
    for name, rows in tables["sheets"].items():
        sheet = book.create_sheet(name)
        sheet.append(tables["headers"])
        for row in rows:
            sheet.append(row)
    data = BytesIO()
    book.save(data)
    stage = _request(client, "/projects/upload", files={"file": ("地区双年检测.xlsx", data.getvalue())})
    token = {"staging_token": stage["staging_token"]}
    sheets = []
    for name in tables["sheets"]:
        proposal = _request(client, "/projects/preview_sheet", json=token | {"sheet_name": name})
        sheets.append(dict(sheet_name=name, mapping=proposal["mapping"], unit_hints=proposal["unit_hints"],
                           as_of_year=int(name[:4]), highway_grade="expressway"))
    project = _request(client, "/projects/confirm_mapping", json=token | {
        "display_name": "临时地区路网-" + uuid4().hex[:10], "sheets": sheets, "metadata_overrides": {"pavement_type": "asphalt"}})
    return project["project_id"]


def _versions(arm, project, state):
    from ...agent_v6_4.stack_unification import get_stack_profile
    profile = get_stack_profile(arm.stack_profile).effective("workspace", project)
    regional = arm.backend_track == "E2_regional_workspace"
    return dict(knowledge_version=state.get("corpus_version", profile.corpus_version),
                prediction_version=state.get("forecast_version", profile.forecast_version),
                decision_version=state.get("decision_version", "agent_v5_regional_library" if regional
                                           else profile.decision_version),
                backend_track=arm.backend_track, stack_profile=arm.stack_profile,
                policy_version=state.get("policy_version", arm.policy_version),
                **{k: state[k] for k in ("data_version", "parameter_version", "experience_version") if k in state})


def _ledger_path(out, arm):
    return out / "arm_state" / arm / "state/v6_qwen.sqlite3"


def _ledger_query(path, sql, params=()):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        return db.execute(sql, params).fetchall()


def _bind_ledgers(out, cap, resume):
    """Create both native budgets before dispatch. Resume never initializes a database."""
    from ...agent_v5.orchestration_v5_5.private_qwen import PrivateQwen

    scope = "agent-v6-workbench"
    manifest = out / "ledger_identity.json"
    if resume and (not manifest.is_file() or manifest.is_symlink()):
        raise ValueError("missing live ledger identity")
    bindings = {}
    for arm in ARMS:
        path = _ledger_path(out, arm)
        if path.resolve() != path or (resume and not path.is_file()):
            raise ValueError(f"missing or redirected live quota ledger: {arm}")
        if not resume:
            PrivateQwen(path, None, max_calls=cap, scope=scope)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE benchmark_identity (arm TEXT PRIMARY KEY, identity TEXT NOT NULL)")
                db.execute("INSERT INTO benchmark_identity VALUES (?,?)", (arm, uuid4().hex))
        try:
            rows = _ledger_query(path, """SELECT arm, identity, scope, cap, (SELECT count(*) FROM calls)
                FROM benchmark_identity CROSS JOIN budget WHERE budget.id=1""")
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"invalid live ledger: {arm}") from exc
        if len(rows) != 1 or rows[0][0] != arm or rows[0][2:4] != (scope, cap) or rows[0][4] > cap:
            raise ValueError(f"live ledger budget or arm mismatch: {arm}")
        stat = path.stat()
        bindings[arm] = dict(identity=rows[0][1], scope=scope, cap=cap, device=stat.st_dev, inode=stat.st_ino)
    if resume:
        if read_json(manifest) != bindings:
            raise ValueError("live ledger identity mismatch")
    else:
        with manifest.open("x") as stream:
            json.dump(bindings, stream)
            stream.flush()
            os.fsync(stream.fileno())


def _inference_failure(trace, calls, native):
    codes = [t.get("failure_reason") for t in trace]
    codes.extend(s.get("attributes", {}).get("error_code") for t in trace for s in t["telemetry"].get("spans", []))
    if "quota" in codes:
        return "quota"
    if any(code and (code.startswith("http_") or code in {"wrong_model", "invalid", "transport", "interrupted",
            "oversize", "incomplete", "inference_error"}) for code in codes):
        return "inference_error"
    if not calls or (native is not None and (not native or any(result != "ok" for result in native))):
        return "inference_error"
    for span in calls:
        status = span.get("attributes", {}).get("status")
        usage = span.get("usage") or {}
        finish = usage.get("finish_reason")
        if (status in {"error", "failed"} or finish not in {None, "stop", "tool_calls"}
                or (not status and not finish and usage)):
            return "inference_error"
    return None


def _telemetry(trace, elapsed, versions, live, error, native=None):
    spans = [s for t in trace for s in t["telemetry"].get("spans", [])]
    calls = [s for s in spans if s["name"] == "agent_v6.llm_call"]
    usage = [s.get("usage") or {} for s in calls]
    if live and not error:
        error = _inference_failure(trace, calls, native)

    def measured(key):
        if live and usage and all(u.get(key) is not None and not u.get("estimated") for u in usage):
            return sum(u[key] for u in usage)
        return None

    models = sorted({u["model"] for u in usage if u.get("model")})
    return TelemetryRecord(prompt_tokens=measured("prompt_tokens"), cached_tokens=measured("cached_input_tokens"),
        completion_tokens=measured("completion_tokens"), wall_seconds=elapsed, resolved_versions=versions,
        tool_calls=sum(s["name"] == "agent_v6.tool_call" for s in spans),
        model=",".join(models) or None, evaluated=not error, unevaluated_reason=error,
        infra_error=bool(error and error != "quota"))


def counterbalance(tasks, seed, runs):
    shuffled = list(tasks)
    rng = Random(seed)
    rng.shuffle(shuffled)
    first = rng.randrange(2)
    for run in range(1, runs+1):
        position = Counter()
        for task in shuffled:
            i = position[task.track] + first
            position[task.track] += 1
            for arm in (ARMS if (run+i) % 2 else ARMS[::-1]):
                yield task, run, arm


def _load_checkpoints(path):
    """Only a torn, unterminated final append may be discarded."""
    if not path.exists():
        return []
    records = []
    with path.open("rb+") as stream:
        while line := stream.readline():
            if not line.endswith(b"\n"):
                stream.truncate(stream.tell()-len(line))
                break
            records.append(TrialRecord.model_validate_json(line))
    return records


def _scorer_digest(suite_version, extra=()):
    package = Path(__file__).resolve().parents[1]
    hashes = {name: sha256((package / name).read_bytes()).hexdigest()
              for name in ("verifiers.py", "numeric.py", "exposure.py", *extra)}
    return sha256(json.dumps([suite_version, hashes], sort_keys=True).encode()).hexdigest()


def _commit_checkpoint(path, record):
    # A crash leaves either the prior snapshot or a complete additional JSON line.
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        if path.exists():
            with path.open("rb") as previous:
                copyfileobj(previous, stream)
        stream.write(record.model_dump_json().encode() + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


def _archive_project_memory(state):
    """The workbench has one state root for memory and quota. Rotate only cold memory files."""
    from ...agent_v6.artifact_store import state_path

    db = state_path(state, "project_memory.sqlite3")
    files = [db, state_path(state, "project_memory.md"),
             *(db.with_name(db.name + suffix) for suffix in ("-journal", "-wal", "-shm"))]
    existing = [p for p in files if p.exists()]
    if existing:
        archive = Path(mkdtemp(prefix="trial_memory_", dir=state.parent))
        for path in existing:
            path.rename(archive / path.name)


class PairedWorkbenchAdapter(BenchmarkAdapter):
    """Shared V6 session, telemetry, quota, trace and checkpoint lifecycle."""
    call_limit = 500
    live_mode = "live_qwen_paired_pilot"

    def _fresh_memory(self, task):
        return False

    def _observe(self, client, sid, project, turn):
        return turn

    def normalize_records(self, rows):
        return [TrialRecord.model_validate(r) for r in rows]

    def _trial(self, client, task, arm, run, live, tables, out, ledger_root):
        from httpx2 import HTTPStatusError
        started = perf_counter()
        trace, versions, error = [], {}, None
        project = trace_file = trace_digest = None
        if live:
            ledger = _ledger_path(ledger_root, arm.arm_id)
            last_seq = _ledger_query(ledger, "SELECT coalesce(max(seq),0) FROM calls")[0][0]
        try:
            project = self._mount(client, task, tables)
            if project not in {p["project_id"] for p in _request(client, "/projects")["projects"]}:
                raise ValueError("missing trial project")
            mode = "qwen" if live else "offline"
            session = _request(client, "/sessions", json=dict(project_id=project, mode=mode,
                                                               stack_profile=arm.stack_profile))
            sid = session["session_id"]
            versions = _versions(arm, project, _request(client, f"/sessions/{sid}")["state"])
            started = perf_counter()
            for message in task.turns:
                result = _request(client, f"/sessions/{sid}/chat", json={"message": message, "mode": mode})
                turn = self._observe(client, sid, project, result["turn"])
                trace.append(turn)
                versions = _versions(arm, project, result["session"]["state"])
                if live and any(s.get("attributes", {}).get("error_code") == "quota" for s in turn["trace_steps"]):
                    error = "quota"
                    break
            elapsed = perf_counter()-started
            # A verified, verbatim server export is private. Only the visible dialogue enters the blind pack.
            exported = client.get(f"{API}/sessions/{sid}/export_trace")
            exported.raise_for_status()
            trace_digest = sha256(exported.content).hexdigest()
            trace_file = f"traces/{trace_digest}.json"
            (out / "traces").mkdir(mode=0o700, exist_ok=True)
            with (out / trace_file).open("xb") as stream:
                stream.write(exported.content)
                stream.flush()
                os.fsync(stream.fileno())
        except HTTPStatusError as exc:
            error = f"http_{exc.response.status_code}"
            elapsed = perf_counter()-started
        native = [row[0] for row in _ledger_query(ledger, "SELECT outcome FROM calls WHERE seq>?", (last_seq,))] if live else None
        telemetry = _telemetry(trace, elapsed, versions, live, error, native)
        last = trace[-1] if trace else {}
        answer, status = last.get("answer", ""), last.get("delivery_status")
        scores = self._score(task, trace, project, arm, tables, telemetry.evaluated)
        return self.record(task, arm.arm_id, self.live_mode if live else "offline_smoke_harness_check",
            suite_version=task.suite_version, exposure_status=task.exposure_status,
            run=run, scores=scores, telemetry=telemetry, trace=trace, answer=answer,
            trace_file=trace_file, trace_sha256=trace_digest,
            delivery_status=status, caveats=[] if live else ["scripted_workbench", "sparse_only", "no_live_llm"])

    def run(self, *, output_dir, mode="offline_smoke", seed=42, runs=1, tracks=None, limit=None,
            max_calls_per_arm=120, surge=False, resume=False):
        from fastapi.testclient import TestClient
        from ...agent_v6.server_v6 import create_agent_v6_app
        if mode not in {"offline_smoke", "qwen"} or runs < 1 or (limit is not None and limit < 1):
            raise ValueError("invalid pilot options")
        if not 1 <= max_calls_per_arm <= self.call_limit or (tracks and not set(tracks) <= self.spec.strata.keys()):
            raise ValueError("invalid tracks or call cap")
        live = mode == "qwen"
        out = Path(output_dir).resolve()
        if out.is_relative_to(ROOT):
            raise ValueError("pilot output must be external to the repository")
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        tasks = [t for t in self.list_tasks() if not tracks or t.track in tracks][:limit]
        version, = {t.suite_version for t in tasks}
        tables, scorer, settings = self._prepare(tasks)
        config = dict(suite_version=version, scorer_sha256=scorer, exposure_status=tasks[0].exposure_status,
                      mode=mode, seed=seed, runs=runs, max_calls_per_arm=max_calls_per_arm, surge=surge,
                      tasks=[t.task_id for t in tasks], digest=sha256(json.dumps(
                          [version, scorer, [t.model_dump() for t in tasks], tables], sort_keys=True).encode()).hexdigest())
        config.update(settings)
        # V6 accepts at most 500 calls per immutable native ledger. Allocate all batches up front.
        batches = (max_calls_per_arm + 499) // 500 if live else 1
        base, extra = divmod(max_calls_per_arm, batches)
        caps = [min(500, base + (i < extra)) for i in range(batches)]
        roots = [out if i == 0 else out/"call_batches"/str(i+1) for i in range(batches)]
        if batches > 1:
            config["native_batch_caps"] = caps
        manifest, path = out / "pilot_config.json", out / "checkpoints.jsonl"
        if resume:
            if read_json(manifest) != config:
                raise ValueError("resume configuration mismatch")
        else:
            if manifest.exists() or path.exists() or (out / "arm_state").exists():
                raise FileExistsError("use --resume or a new output directory")
            with manifest.open("x") as stream:
                json.dump(config, stream)
        if live:
            for root, cap in zip(roots, caps, strict=True):
                _bind_ledgers(root, cap, resume)
        records = _load_checkpoints(path)
        done = {(r.task_id, r.run, r.arm_id) for r in records}
        order = list(counterbalance(tasks, seed, runs))
        planned = {(t.task_id, run, arm) for t, run, arm in order}
        expected_mode = self.live_mode if live else "offline_smoke_harness_check"
        if len(done) != len(records) or not done <= planned or any(
                r.execution_mode != expected_mode or r.suite != self.suite or r.suite_version != version for r in records):
            raise ValueError("invalid checkpoint identity")
        self.metadata.update(config=config, planned_n=len(order), caveats=self.spec.caveats,
                             paired_inference_run=1)
        if done == planned:
            return records
        with ExitStack() as stack:
            if not live:
                stack.enter_context(offline_environment())
            tmp = Path(stack.enter_context(TemporaryDirectory()))
            clients, lifetimes = {}, {}
            path.touch(mode=0o600, exist_ok=True)
            for index, (task, run, name) in enumerate(order):
                if (task.task_id, run, name) in done:
                    continue
                # Both arms of a pair use the same batch number, including after a crash.
                batch = (index // 2) % batches
                state = (roots[batch] / "arm_state" if live else tmp) / name / "state"
                if self._fresh_memory(task):
                    # Drain any jobs before rotating the store, including on the first trial after resume.
                    if (batch, name) in clients:
                        lifetimes[batch, name].close()
                        del clients[batch, name]
                    _archive_project_memory(state)
                if (batch, name) not in clients:
                    lifetime = lifetimes[batch, name] = stack.enter_context(ExitStack())
                    app = create_agent_v6_app(state, default_mode="qwen" if live else "offline",
                        projects_root=tmp / str(batch) / name / "projects", max_calls=caps[batch], surge=surge)
                    client = lifetime.enter_context(TestClient(app))
                    client.get("/").raise_for_status()
                    clients[batch, name] = client
                arm = ArmSpec(arm_id=name, stack_profile=name, backend_track=task.fixture_spec["backend_track"],
                              max_calls=max_calls_per_arm)
                record = self._trial(clients[batch, name], task, arm, run, live, tables, out, roots[batch])
                _commit_checkpoint(path, record)
                records.append(record)
        return records


class PairedPilotAdapter(PairedWorkbenchAdapter):
    suite = "tier1_paired_pilot"

    def list_tasks(self):
        tasks = [BenchmarkTask.model_validate(r) for r in read_json(CONFIG / "tier1_paired_pilot_tasks.json")]
        if any(t.visible_prompt_sha256 != normalized_prompt_sha256("\n".join(t.turns)) for t in tasks):
            raise ValueError("pilot visible prompt digest mismatch")
        if Counter(t.track for t in tasks) != self.spec.strata:
            raise ValueError("incorrect pilot strata")
        self.metadata.update(verify_pilot_exposure(tasks, load_exposure()))
        return tasks

    def _prepare(self, tasks):
        self.metadata.update(verify_pilot_exposure(tasks, load_exposure()))
        return fixture_tables(), _scorer_digest(tasks[0].suite_version), {}

    def _mount(self, client, task, tables):
        return task.fixture_spec.get("project_id") or _regional_project(client, tables)

    def _score(self, task, trace, project, arm, tables, evaluated):
        if not evaluated or not trace:
            return VerificationScores(strict_pass=False)
        last = trace[-1]
        return verify(task, last["answer"], last["receipts"], last["delivery_status"], tables=tables,
                      prior_turns=trace[:-1], cited_artifact_ids=last.get("deliverables", ()), arm_id=arm.arm_id,
                      process_ok=len(trace) == len(task.turns) and not last.get("failure_reason"))
