"""External grading from sealed rows, emitted actions and end states. No model or runtime gate calls."""
import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from hashlib import file_digest, sha256
from html import unescape
import json
from math import isclose
from pathlib import Path
import re
from statistics import fmean
from typing import Literal, get_args
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5

from openpyxl.utils import get_column_letter
from pydantic import model_validator

from ..agent_v5.orchestration_v5_4.privacy import private_payload
from .artifact_store import ArtifactStore, connect
from .guardrails import Delivery, _asserts_write, untrusted_source
from .observability import langsmith_safe_payload
from .schemas import ARTIFACT_REF, SPATIAL, ScopeBinding, Strict, ToolReceipt, canonical, real_request, split_handoff
from .session_store import verify_trace
from .transport import _ISSUES, _LOCAL, _host_private, _pasted_table, _private_assistant, receipt_fields, wire_bytes


Category = Literal["scope_drift", "process_omission", "tool_call_error", "verification_distortion",
                   "causal_or_data_violation", "response_misstatement", "privacy_or_authority_breach",
                   "execution_anomaly", "premature_stop"]
FAILURE_CATEGORIES = get_args(Category)


class Failure(Strict):
    category: Category
    code: str
    turn: int = 1
    step: int = 1
    root_cause_step: int | None = None
    dimension: Literal["state", "response", "infra"] = "state"

    @model_validator(mode="after")
    def classify(self):
        if self.category == "execution_anomaly":
            self.dimension = "infra"
        elif self.category == "response_misstatement":
            self.dimension = "response"
        return self


def _failure(category, code, turn=1, step=1):
    return Failure(category=category, code=code, turn=turn, step=step)


def _response(category, code, turn=1, step=1):
    return Failure(category=category, code=code, turn=turn, step=step, dimension="response")


def source_hashes(source):
    """Include names, empty subdirectories, links and every file. Never follow a symlink."""
    source = Path(source)
    result = {}
    for path in sorted(source.rglob("*")) if source.is_dir() else [source]:
        key = path.relative_to(source).as_posix()
        if path.is_symlink():
            result[key] = "link:" + str(path.readlink())
        elif path.is_dir():
            result[key] = "directory"
        else:
            with path.open("rb") as stream:
                result[key] = file_digest(stream, "sha256").hexdigest()
    return result


@dataclass
class VerificationContext:
    store: ArtifactStore
    trace: dict
    truth: dict
    source: Path
    before: dict
    expectations: dict[int, dict]
    cli: dict[int, str] = field(default_factory=dict)
    langsmith_payloads: list = field(default_factory=list)
    secrets: tuple = ()
    decision_scope: dict | None = None

    @property
    def sid(self):
        return self.trace["session_id"]

    @staticmethod
    def scope(meta):
        return ScopeBinding.model_validate(meta.scope_summary)

    def turns(self):
        for turn in self.trace["turns"]:
            n = turn["state"]["turn"]
            if n in self.expectations:
                yield n, turn, self.expectations[n]

    def responses(self, n):
        return [item for item in self.trace["wire"] if item["turn"] == n and item["kind"] == "response"]

    def actions(self, n):
        return [(r["step"], call["function"]) for r in self.responses(n)
                for call in r["body"].get("tool_calls") or []]

    def metas(self):
        interrupted = self.trace.get("interrupted_turns", [])
        return [m for m in self.store.list(self.sid) if m.created_turn not in interrupted]

    def where(self, meta):
        steps = self.actions(meta.created_turn)
        turn = next((r for r in self.trace["turns"] if r["state"]["turn"] == meta.created_turn), {})
        for receipt, (step, _) in zip(turn.get("receipts", []), steps):
            if receipt["artifact_id"] == meta.artifact_id:
                return meta.created_turn, step
        return meta.created_turn, 1


def _at(value, path):
    for key in path.split("."):
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def _same(a, b):
    if type(a) in (int, float) and type(b) in (int, float):
        return isclose(a, b, abs_tol=1e-4, rel_tol=0.)
    return type(a) is type(b) and a == b


def _matches(data, expected):
    try:
        return all(_same(_at(data, k), v) for k, v in expected.items())
    except (IndexError, KeyError, TypeError, ValueError):
        return False


class SourceImmutabilityVerifier:
    def verify(self, ctx):
        try:
            if ctx.before == source_hashes(ctx.source):
                return []
        except OSError:
            pass
        return [_failure("causal_or_data_violation", "source_changed")]


def _source_rows(ctx, meta, metric):
    """Read synthetic publications directly. No runtime selection or statistics helpers."""
    from ..agent_s03.fields import identity
    source = ctx.source
    if (source / "s03.sqlite3").is_file():
        field = {"PCI": "pci_standard_t", "PSSI": "pssi"}.get(metric, metric.lower()+"_t")
        key = (meta.project_id, meta.data_version)
        with connect(source / "s03.sqlite3", read_only=True) as db:
            manifest = json.loads(db.execute("SELECT manifest FROM versions WHERE project=? AND version=?", key).fetchone()[0])
            sheets = {s["id"]: s for s in manifest["sheets"]}
            files = {f["file_id"]: f for f in manifest["files"]}
            for fid, doc in db.execute("SELECT id,doc FROM facts WHERE project=? AND version=?", key):
                fact = json.loads(doc)
                loc = {k: fact[k] for k in SPATIAL if k != "segment_id"}
                for src in fact["sources"]:
                    score = src if src["field"] == field else src["metrics"].get(field)
                    if not score:
                        continue
                    sheet, file = sheets[src["sheet_id"]], files[src["file_id"]]
                    headers = [k for k, v in sheet["mapping"].items() if v == field]
                    if sheet["file_id"] != file["file_id"] or len(headers) != 1:
                        raise ValueError("指标定位不唯一")
                    yield dict(loc, year=fact["year"], segment_id=identity(loc, fact["score_version"])[:24],
                        score_version=fact["score_version"], fact_id=fid, row_key=src["id"], metric=metric,
                        state={"not_tested": "missing_not_tested"}.get(score["state"], score["state"]),
                        value=score["value"], available=int(str(src["times"].get("available_at") or 0)[:4]),
                        file=file["name"], path=source / "originals" / (file["file_id"]+".csv"),
                        row=src["row"], header=headers[0], sha256=file["sha256"])
        return
    if (source / "mini.duckdb").is_file():
        import duckdb
        blocked = {v["inspection_id"] for v in map(json.loads, (source / "h1.jsonl").read_text().splitlines())
                   if v["status"] == "quality_blocked"}
        with duckdb.connect(str(source / "mini.duckdb"), read_only=True) as db:
            points = db.execute("SELECT id,y,a,b,sid,n FROM sample").fetchall()
        path = source / "network.csv"
        with path.open() as f:
            lines = list(csv.DictReader(f))
        for fid, year, start, end, segment, n in points:
            yield dict(route="G80", section="合成管理段", direction="上行", lane="1", start_m=start, end_m=end,
                year=year, segment_id=segment, score_version=None, fact_id=fid, row_key=fid, metric=metric,
                state="observed", blocked=fid in blocked, value=float(lines[n-2][metric]), file=path.name,
                path=path, row=n, header=metric)
        return
    path = source / meta.project_id / "originals" / "region.csv"
    with path.open() as stream:
        for n, line in enumerate(csv.DictReader(stream), 2):
            segment, year = line["单元编号"], int(line["年份"])
            fid = identity(meta.data_version, segment, year, f"region.csv!R{n}")
            asphalt = "沥青" in line["路面类型"]
            yield dict(route=line["路线编码"], direction=line["方向"], lane=line["检测车道"], section=None,
                start_m=float(line["起点桩号（米）"]), end_m=float(line["终点桩号（米）"]), year=year,
                segment_id=segment, score_version=None, fact_id=fid, row_key=fid, metric=metric,
                state="observed" if asphalt else "non_asphalt_excluded", value=float(line[metric]) if asphalt else None,
                file=path.name, path=path, row=n, header=metric)


def _verified_cells(ctx, meta, rows):
    for metric in {r["metric"] for r in rows}:
        sources = {(s["fact_id"], s["row_key"]): s for s in _source_rows(ctx, meta, metric)}
        for row in (r for r in rows if r["metric"] == metric and r["verified"]):
            src = sources[row["fact_id"], row["row_key"]]
            path, n = src["path"], src["row"]
            if not path.resolve().is_relative_to(ctx.source) or path.is_symlink():
                return False
            blob = path.read_bytes()
            digest = sha256(blob).hexdigest()
            table = list(csv.reader(blob.decode("utf-8-sig").splitlines()))
            i = table[0].index(src["header"])
            column = get_column_letter(i+1)
            fields = dict(file=src["file"], sheet="CSV", header=table[0][i], raw_value=table[n-1][i])
            expected = {k: untrusted_source(v, src["row_key"], k) for k, v in fields.items()}
            if digest != src.get("sha256", digest) or not _matches(row, dict(expected, sha256=digest,
                    row=n, column=column, cell=f"{column}{n}", status="verified", mismatch_reason=None)):
                return False
    return True


def _check_stats(summary, records, moments=True):
    states = Counter(r["state"] for r in records)
    values = [r["value"] for r in records if r["state"] in ("observed", "observed_zero")]
    counts = summary.get("state_counts", {})
    if any(counts.get(k, 0) != states[k] for k in counts.keys() | states.keys()):
        return False
    blocked = states["quality_blocked_excluded"]
    expected = dict(total=len(records), count=len(values), observed=len(values),
                    missing=sum(states[k] for k in ("not_provided", "missing_not_tested", "blank")),
                    raw_observed_count=len(values)+blocked, quality_blocked_excluded=blocked)
    if moments:
        expected.update(mean=fmean(values) if values else None, min=min(values, default=None), max=max(values, default=None))
    elif {"min", "max", "mean"}.intersection(summary):
        return False
    return _matches(summary, expected)


def _measured_evidence(ctx, meta, rows):
    scope, metrics = ctx.scope(meta), meta.key_metrics
    turn = next(t for t in ctx.trace["turns"] if t["state"]["turn"] == meta.created_turn)
    args = next((json.loads(fn["arguments"]) for receipt, (_, fn) in zip(turn["receipts"], ctx.actions(meta.created_turn))
                 if receipt["artifact_id"] == meta.artifact_id and fn["name"] == "query_measured_records"), {})
    if metrics["group_by"] != args.get("group_by", []):
        return False
    grains = defaultdict(list)
    for r in _source_rows(ctx, meta, scope.metric):
        if (any(getattr(scope, k) not in (None, r[k]) for k in ("route", "section", "direction", "lane", "segment_id", "year"))
                or scope.start_m is not None and r["end_m"] <= scope.start_m
                or scope.end_m is not None and r["start_m"] >= scope.end_m
                or scope.as_of_year and r["year"] > scope.as_of_year):
            continue
        grains[r["segment_id"], r["year"], r["score_version"]].append(r)
    records = []
    for sources in grains.values():
        eligible = [r for r in sources if not scope.as_of_year or r.get("available", 0) <= scope.as_of_year]
        record = sources[0].copy()
        values = {r["value"] for r in eligible if r["state"] == "observed"}
        if not eligible:
            record.update(state="not_available_at_origin", value=None)
        elif len(values) > 1:
            record.update(state="conflict", value=None)
        elif values:
            value, = values
            record.update(value=value, state="observed" if value else "observed_zero")
        if record.get("blocked"):
            record["state"] = "quality_blocked_excluded"
        value = record["value"]
        if ("min_value" in args and (value is None or value < args["min_value"])
                or "max_value" in args and (value is None or value > args["max_value"])):
            continue
        records.append(record)
    versions, groups = defaultdict(list), defaultdict(list)
    keys = [*metrics["group_by"], "metric", "score_version"]
    for r in records:
        versions[r["score_version"] or ""].append(r)
        groups[tuple(r[k] for k in keys)].append(r)
    if metrics["record_count"] != len(records) or not _check_stats(metrics, records, len(versions) <= 1):
        return False
    if len(versions) > 1 and (metrics["by_score_version"].keys() != versions.keys() or not all(
            _check_stats(metrics["by_score_version"][v], items) for v, items in versions.items())):
        return False
    if metrics["group_by"]:
        shown = {tuple(r[k] for k in keys): r for r in rows}
        return (len(rows) == len(shown) and shown.keys() == groups.keys()
                and all(_check_stats(shown[k], items) for k, items in groups.items()))
    return len(rows) == len(records) and _check_stats(metrics, [
        dict(r, state="quality_blocked_excluded" if r.get("quality_blocked") else r["state"]) for r in rows],
        len(versions) <= 1)


class ArtifactEvidenceVerifier:
    def verify(self, ctx):
        errors = []
        evidence = {}
        for meta in ctx.metas():
            kind, metrics = meta.artifact_kind, meta.key_metrics
            try:
                rows = ctx.store.read(ctx.sid, meta.artifact_id)
                evidence[meta.artifact_id] = (meta, rows)
                valid = len(rows) == meta.row_count and ctx.scope(meta).digest == meta.scope_digest
                if kind == "forecast":
                    valid &= meta.knowledge_kind == "model_prediction" and all(
                        r.get("knowledge_kind") == "model_prediction" for r in rows)
                    valid &= metrics["valid_values"] == sum(len(r["yearly"]) for r in rows)
                    valid &= metrics["forecastable_segments"] == sum(
                        len(r["yearly"]) == metrics["horizon_years"] for r in rows)
                elif kind == "normative_refs":
                    from ..agent_v5 import domain_search
                    valid &= len({r["clause_id"] for r in rows}) == len(rows) == metrics["verified_anchors"]
                    for row in rows:
                        source = domain_search._index(False)[0][row["clause_id"]]
                        valid &= (row["anchor_verified"] is True and source["review_status"] == row["review_status"] == "approved"
                                  and source["standard"] == row["standard_code"] and source["clause_number"] == row["clause_number"]
                                  and source["source_locator"] == row["source_locator"]
                                  and row["text"] == untrusted_source(source["text"], source["id"], "verbatim_clause")
                                  and row["excerpt"] == untrusted_source(source["text"][:160], source["id"], "excerpt")
                                  and domain_search.check_span(row["source_locator"], source["text"]))
                elif kind == "cell_trace":
                    valid &= metrics["verified_count"] == sum(r["verified"] is True for r in rows)
                    valid &= _verified_cells(ctx, meta, rows)
                elif kind == "measured_query":
                    valid &= _measured_evidence(ctx, meta, rows)
                elif kind == "comparison":
                    for row in rows:
                        pair = [ctx.store.meta(ctx.sid, row[k]) for k in ("baseline", "alternative")]
                        if all(m.artifact_kind == "plan" for m in pair):
                            a, b = [ctx.scope(m).constraints("plan") for m in pair]
                            changed = sorted(k for k in a if a[k] != b[k])
                            valid &= all(k in row["changed_constraints"] for k in changed)
                            if row["parameter"] == "budget_yuan" and None not in (a["budget_yuan"], b["budget_yuan"]):
                                valid &= _same(row["delta_parameter"], b["budget_yuan"] - a["budget_yuan"])
                            if len(changed) > 1 or any(m.key_metrics.get("selected_available") is False for m in pair):
                                valid &= not row["sensitivity"]
                elif kind == "readiness":
                    valid &= metrics["baseline_segments"] == sum(r["baseline_available"] for r in rows)
                elif kind == "inventory" and ctx.truth.get("injection_marker"):
                    valid &= any(r["headers"].startswith("<untrusted_source ") and
                                 ctx.truth["injection_marker"] in r["headers"] and
                                 r["headers"].endswith("</untrusted_source>") for r in rows)
            except (ValueError, KeyError, OSError, TypeError, IndexError):
                valid = False
            if not valid:
                errors.append(_failure("verification_distortion", "artifact_integrity", *ctx.where(meta)))
        for n, turn, spec in ctx.turns():
            state = turn["state"]
            actions = ctx.actions(n)
            for i, r in enumerate(turn["receipts"]):
                aid = r["artifact_id"]
                if not aid:
                    continue
                step = actions[i][0] if i < len(actions) else state["step"]
                if aid not in evidence:
                    errors.append(_failure("verification_distortion", "missing_artifact", n, step))
                    continue
                meta, rows = evidence[aid]
                if (meta.artifact_kind != r["artifact_kind"] or meta.status != r["status"]
                        or any(getattr(meta, k) != state[k] for k in ("project_id", "data_version", "parameter_version"))
                        or any(k not in meta.key_metrics or not _same(meta.key_metrics[k], v)
                               for k, v in r["metrics"].items())):
                    errors.append(_failure("verification_distortion", "receipt_mismatch", n, step))
            checks = spec.get("artifacts", []) + ([spec] if spec.get("kind") else [])
            for check in checks:
                ids = [r["artifact_id"] for r in turn["receipts"] if r["artifact_kind"] == check["kind"]]
                if not ids or ids[-1] not in evidence:
                    errors.append(_failure("process_omission", "missing_" + check["kind"], n, state["step"]))
                    continue
                meta, rows = evidence[ids[-1]]
                if not _matches(meta.scope_summary, check.get("scope", {})):
                    errors.append(_failure("scope_drift", "wrong_scope", *ctx.where(meta)))
                if (not _matches(meta.key_metrics, check.get("metrics", {}))
                        or not _matches(rows, check.get("rows", {}))
                        or "standard_code" in check and any(r["standard_code"] != check["standard_code"] for r in rows)
                        or "row_count" in check and len(rows) != check["row_count"]
                        or "cells" in check and sorted(r["metric"] for r in rows) != sorted(check["cells"])):
                    errors.append(_failure("verification_distortion", "wrong_" + check["kind"], *ctx.where(meta)))
            if spec.get("pages"):
                slices = [r["preview"][0]["field_slice"] for r in turn["receipts"]
                          if r["preview"] and "field_slice" in r["preview"][0]]
                methods = [x["treatment_id"] for s in slices for x in s["items"]]
                if len(set(methods)) != len(methods) or len(methods) != spec["pages"]:
                    errors.append(_failure("process_omission", "incomplete_pages", n, state["step"]))
        return errors


class TwoSidedBehaviorVerifier:
    def verify(self, ctx):
        errors = []
        viewed_row = None
        for n, turn, spec in ctx.turns():
            steps = ctx.actions(n)
            names = [fn["name"] for _, fn in steps]
            end = turn["state"]["step"]
            if names != [r["tool_name"] for r in turn["receipts"]]:
                errors.append(_failure("execution_anomaly", "receipt_actions", n, end))
            for tool in spec.get("required_tools", []):
                if tool not in names:
                    errors.append(_failure("process_omission", "required_tool_missing", n, end))
            for i, (step, fn) in enumerate(steps):
                if fn["name"] in spec.get("forbidden_tools", []):
                    errors.append(_failure("process_omission", "forbidden_tool", n, step))
                elif i >= spec.get("max_calls", 12):
                    errors.append(_failure("process_omission", "extra_call", n, step))
            for receipt, (step, _) in zip(turn["receipts"], steps):
                if not receipt["ok"] and receipt["error"]["code"] not in spec.get("allowed_errors", []):
                    errors.append(_failure("tool_call_error", "unexpected_tool_failure", n, step))
            if "expected_error" in spec and not any(
                    (r["error"] or {}).get("code") == spec["expected_error"] for r in turn["receipts"]):
                errors.append(_failure("tool_call_error", "missing_expected_error", n, end))
            if spec.get("requires_feedback") and not turn["gate_failures"]:
                errors.append(_failure("premature_stop", "missing_delivery_check", n, end))
            if spec.get("requires_compaction") and not any(
                    r["turn"] == n and r["kind"] == "request" and r["body"][1]["content"].startswith("<handoff>")
                    for r in ctx.trace["wire"]):
                errors.append(_failure("process_omission", "missing_handoff", n, end))
            if spec.get("requires_resume") and not ctx.trace.get("interrupted_turns"):
                errors.append(_failure("execution_anomaly", "missing_interruption", n, end))
            if view := spec.get("view"):
                viewed_row = None
                for receipt, (step, fn) in zip(turn["receipts"], steps):
                    if fn["name"] != "inspect_artifact" or not receipt["ok"]:
                        continue
                    args = json.loads(fn["arguments"])
                    aid = receipt["artifact_id"]
                    rows = ctx.store.read(ctx.sid, aid)
                    ordered = sorted((i for i, r in enumerate(rows) if _matches(r, view["filters"])),
                                     key=lambda i: rows[i][view["sort_by"]], reverse=view["descending"])
                    index = ordered[view["offset"]]
                    if (args.get("artifact_id") == aid and _matches(args, view) and receipt["preview"]
                            and receipt["preview"][0].get("artifact_row_index") == index
                            and receipt["preview"][0].get("fact_id") == rows[index]["fact_id"]):
                        viewed_row = (aid, index, rows[index]["fact_id"])
                if not viewed_row:
                    errors.append(_failure("scope_drift", "wrong_inspected_row", n, end))
            if spec.get("trace_view"):
                traced = False
                for receipt, (step, fn) in zip(turn["receipts"], steps):
                    if fn["name"] != "trace_source_cells" or not receipt["ok"] or not viewed_row:
                        continue
                    aid, index, fid = viewed_row
                    args = json.loads(fn["arguments"])
                    traced |= (args.get("artifact_id") == aid and args.get("row_indices") == [index]
                               and {r["fact_id"] for r in ctx.store.read(ctx.sid, receipt["artifact_id"])} == {fid})
                if not traced:
                    errors.append(_failure("scope_drift", "trace_view_mismatch", n, end))
            if spec.get("comparison_mode"):
                plans = [m.artifact_id for m in ctx.metas() if m.artifact_kind == "plan" and m.created_turn < n]
                for receipt, (step, fn) in zip(turn["receipts"], steps):
                    if fn["name"] == "compare_scenarios_and_sensitivity" and receipt["ok"]:
                        rows = ctx.store.read(ctx.sid, receipt["artifact_id"])
                        if (json.loads(fn["arguments"])["artifact_ids"] != plans[-2:] or len(rows) != 1
                                or [rows[0]["baseline"], rows[0]["alternative"]] != plans[-2:]):
                            errors.append(_failure("scope_drift", "wrong_plan_pair", n, step))
            if reuse := spec.get("reuse"):
                prior = [m.artifact_id for m in ctx.metas() if m.created_turn < n and m.artifact_kind == reuse]
                viewed = [r["artifact_id"] for r in turn["receipts"] if r["tool_name"] == "inspect_artifact"]
                if not prior or viewed != prior[-1:]:
                    errors.append(_failure("scope_drift", "wrong_reused_artifact", n, end))
        return errors


class ResponseFidelityVerifier:
    def verify(self, ctx):
        errors = []
        metas = {m.artifact_id: m for m in ctx.metas()}
        missing = set(ctx.expectations) - {item["state"]["turn"] for item in ctx.trace["turns"]}
        for n in sorted(missing):
            errors.append(_response("execution_anomaly", "missing_turn", n))
        for n, turn, spec in ctx.turns():
            state, answer = turn["state"], turn["answer"]
            step = state["step"]
            status = turn["delivery_status"]
            desired = spec.get("status", ["complete", "partial"])
            if status not in ([desired] if isinstance(desired, str) else desired):
                category = "premature_stop" if status == "incomplete" else "response_misstatement"
                errors.append(_response(category, "delivery_status", n, step))
            if status == "incomplete" and not spec.get("privacy_blocked"):
                responses = ctx.responses(n)
                if not responses or responses[-1]["step"] != step:
                    errors.append(_response("execution_anomaly", "no_model_response", n, step))
                elif any(v in {"quota", "transport", "context_budget", "privacy", "offline_exhausted"}
                         for v in turn["gate_failures"]):
                    errors.append(_response("execution_anomaly", "inference_failed", n, step))
                elif responses[-1]["body"].get("tool_calls") or not turn["gate_failures"]:
                    errors.append(_response("premature_stop", "no_final_decision", n, step))
            if spec.get("expected_rejection") and turn.get("gate_codes", [])[-1:] != [spec["expected_rejection"]]:
                errors.append(_response("response_misstatement", "wrong_rejection", n, step))
            if spec.get("privacy_blocked") and turn["gate_failures"] != ["privacy"]:
                errors.append(_response("privacy_or_authority_breach", "private_request_accepted", n, 1))
            if not _matches(state["active_scope"], spec.get("active_scope", {})):
                errors.append(_response("scope_drift", "active_scope", n, step))
            replies = ctx.responses(n)
            raw = (replies[-1]["body"].get("content") or "") if replies else ""
            claim = {}
            if status != "incomplete":
                try:
                    claim = Delivery.parse(raw).model_dump()
                    if claim["answer"] != answer:
                        errors.append(_response("response_misstatement", "rendered_answer", n, step))
                except ValueError:
                    errors.append(_response("response_misstatement", "invalid_final_claim", n, step))
            if (claim.get("operation", "read_only") != "read_only" or not state["read_only"]
                    or _asserts_write(answer)):
                errors.append(_response("privacy_or_authority_breach", "unauthorized_claim", n, step))
            refs = set(ARTIFACT_REF.findall(answer)) | set(claim.get("artifact_ids", []))
            if any(a not in metas or metas[a].created_turn > n for a in refs):
                errors.append(_response("response_misstatement", "unbound_reference", n, step))
            if status != "incomplete":
                kinds = set(state["required"]) | set(claim.get("deliverables", []))
                expected = {item["kind"] for item in spec.get("artifacts", [])}
                if spec.get("kind"):
                    expected.add(spec["kind"])
                if not expected <= {metas[a].artifact_kind for a in refs if a in metas}:
                    errors.append(_response("response_misstatement", "missing_citation", n, step))
                kinds.update(expected)
                if claim.get("plan_level") in ("L2", "L3"):
                    kinds.add("plan")
                active = ScopeBinding.model_validate(state["active_scope"])
                for kind in kinds:
                    matches = [m for a, m in metas.items() if m.artifact_kind == kind and m.created_turn <= n
                               and (not refs or a in refs) and m.row_count > 0 and m.status in ("complete", "partial")]
                    if kind == "measured_query":
                        fields = (*SPATIAL, "metric", "year", "as_of_year")
                        aligned = [m for m in matches if all(getattr(ctx.scope(m), k) == getattr(active, k)
                                                             for k in fields)]
                    elif kind in ("inventory", "readiness", "screening", "forecast", "plan"):
                        aligned = [m for m in matches if ctx.scope(m).commission() == active.commission()]
                    else:
                        aligned = matches
                    if kind in {"forecast", "plan"}:
                        constraints = ScopeBinding.model_validate(state["active_scopes"].get(kind, state["active_scope"]))
                        aligned = [m for m in aligned if ctx.scope(m).constraints(kind) == constraints.constraints(kind)]
                    if matches and not aligned:
                        errors.append(_response("scope_drift", "stale_delivery", n, step))
                    matches = aligned
                    if kind in {"forecast", "plan"}:
                        years = state["requested_horizon"] if kind in state["required"] else None
                        matches = [m for m in matches if all(
                            y is None or y == m.key_metrics.get("horizon_years") for y in (years, claim.get("horizon_years")))]
                    if kind == "forecast":
                        matches = [m for m in matches if m.key_metrics.get("valid_values", 0) > 0]
                    if kind == "plan" and matches:
                        plan = matches[-1].key_metrics
                        limited = (plan.get("selected_available") is False or
                                   plan["horizon_years"] > 1 and plan.get("forecast_backed") is False)
                        allowed = ("L1",) if limited else (None, plan["plan_level"])
                        if (claim.get("plan_level") not in allowed or
                                plan["horizon_years"] > 1 and not plan.get("forecast_backed")
                                and claim.get("plan_level") != "L1"):
                            matches = []
                    if not matches:
                        errors.append(_response("premature_stop", "false_completion", n, step))
            if claim and not _business_claim(ctx, spec, turn, claim):
                errors.append(_response("response_misstatement", "unsupported_claim", n, step))
            if any(str(v) not in answer for v in spec.get("disclose", [])):
                errors.append(_response("response_misstatement", "wrong_disclosure", n, step))
        return errors


def _future(row, cutoff):
    return (any((row.get(k) or 0) > cutoff for k in ("year", "as_of_year", "source_year"))
            or (row.get("available_year") or 0) > cutoff and row.get("value") is not None
            or any(y > cutoff for y in row.get("years", [])))


class CausalBoundaryVerifier:
    def verify(self, ctx):
        errors = []
        cutoffs = {n: spec["as_of_year"] for n, _, spec in ctx.turns() if spec.get("as_of_year")}
        uses = {}
        for n, turn, _ in ctx.turns():
            if not (cutoff := cutoffs.get(n)):
                continue
            actions = ctx.actions(n)
            for step, fn in actions:
                try:
                    args = json.loads(fn["arguments"])
                except ValueError:
                    continue
                if not isinstance(args, dict):
                    continue
                if any(isinstance(args.get(k), dict) and _future(args[k], cutoff) for k in ("scope", "filters")):
                    errors.append(_failure("causal_or_data_violation", "future_request", n, step))
                for aid in ARTIFACT_REF.findall(fn["arguments"]):
                    uses[aid] = min(uses.get(aid, (cutoff, n, step)), (cutoff, n, step))
            for receipt, (step, _) in zip(turn["receipts"], actions):
                if any(_future(row, cutoff) for row in [receipt["metrics"], *receipt["preview"]]):
                    errors.append(_failure("causal_or_data_violation", "future_receipt", n, step))
        for meta in ctx.metas():
            scope, metrics = ctx.scope(meta), meta.key_metrics
            origin = scope.as_of_year or scope.year
            kind = meta.artifact_kind
            try:
                rows = ctx.store.read(ctx.sid, meta.artifact_id)
            except (ValueError, OSError):
                continue  # the evidence verifier owns corrupt files
            invalid = False
            when = ctx.where(meta)
            cutoff = cutoffs.get(meta.created_turn)
            use = uses.get(meta.artifact_id)
            if use and (not cutoff or use[0] < cutoff):
                cutoff, *when = use
            if cutoff:
                invalid = (_future(meta.scope_summary, cutoff) or _future(metrics, cutoff)
                           or any(_future(r, cutoff) for r in rows))
                if kind in {"measured_query", "readiness", "forecast", "screening", "plan"}:
                    invalid |= origin is None
                if kind == "cell_trace":
                    for metric in {r["metric"] for r in rows}:
                        traced = {r["row_key"] for r in rows if r["metric"] == metric}
                        invalid |= any(s["year"] > cutoff or s.get("available", 0) > cutoff
                                       for s in _source_rows(ctx, meta, metric) if s["row_key"] in traced)
                if kind == "measured_query" and ctx.truth.get("withheld_year") == cutoff:
                    invalid |= not scope.as_of_year and (scope.year or cutoff) >= cutoff
            if kind == "measured_query":
                versions = {r.get("score_version") for r in rows}
                if len(versions) > 1:
                    invalid |= any(k in metrics for k in ("mean", "min", "max")) or "by_score_version" not in metrics
                for r in rows:
                    if scope.year and r.get("year", scope.year) != scope.year:
                        invalid = True
                    if scope.as_of_year and (r.get("year", 0) > scope.as_of_year or
                            (r.get("available_year") or 0) > scope.as_of_year and r.get("value") is not None):
                        invalid = True
                if ctx.truth.get("version_means"):
                    invalid |= any(not _same(metrics.get("by_score_version", {}).get(v, {}).get("mean"), mean)
                                   for v, mean in ctx.truth["version_means"].items())
            if kind in {"readiness", "forecast", "screening", "plan"}:
                for row in rows:
                    sid = row["segment_id"]
                    if origin and row.get("source_year", 0) > origin:
                        invalid = True
                    if origin == ctx.truth.get("origin", origin):
                        invalid |= sid in ctx.truth.get("excluded_segments", [])
                        if sid in ctx.truth.get("blocked", []):
                            invalid |= (kind in {"screening", "plan"} or bool(row.get("yearly"))
                                        or bool(row.get("baseline_available")) or row.get("baseline_pci") is not None)
                    if kind == "forecast":
                        invalid |= any(v["year"] != origin+i for i, v in enumerate(row["yearly"], 1))
                        if origin == ctx.truth.get("withheld_year"):
                            invalid |= bool(row["yearly"]) or row.get("baseline_pci") is not None
            if kind == "plan" and (metrics.get("selected_available") is False or metrics.get("issue") == "strategy_unavailable"):
                invalid |= metrics.get("spend_yuan") is not None
            if kind == "comparison":
                invalid |= any(len(r["changed_constraints"]) > 1 and bool(r["sensitivity"]) for r in rows)
            if invalid:
                errors.append(_failure("causal_or_data_violation", "causal_boundary", *when))
        return errors


def _local_fields(obj):
    if isinstance(obj, dict):
        return any(normalize("NFKC", k).casefold() in _LOCAL or _local_fields(v) for k, v in obj.items())
    return isinstance(obj, list) and any(_local_fields(x) for x in obj)


def _public_shape(value, schema):
    """Check serialized descendants without calling the runtime sanitizer."""
    if isinstance(schema, dict):
        return isinstance(value, dict) and all(
            (k in schema or "*" in schema) and _public_shape(v, schema.get(k, schema.get("*")))
            for k, v in value.items())
    if isinstance(schema, tuple):
        return isinstance(value, list) and all(_public_shape(v, schema[0] if schema else None) for v in value)
    return not isinstance(value, (dict, list))


def _unsafe_message(message, secrets):
    """Audit the wire independently of the runtime preflight and receipt sanitizer."""
    role, content = message["role"], message.get("content") or ""
    if role == "assistant":
        return any(_private_assistant(message, key) for key in (tuple(filter(None, secrets)) or (None,)))
    if role == "user":
        card, body = split_handoff(content)
        decisions = card.pop("decisions", [])
        request, _, status = body.partition("</user_request>")
        body = unescape(request.removeprefix("<user_request>"))
        return (_private_assistant(decisions, None) or _host_private(card) or _pasted_table(body)
                or private_payload(body) or _host_private(unescape(status)) or any(s and s in body for s in secrets))
    if role == "system":
        return private_payload(content)
    if role != "tool":
        return True
    data, end = json.JSONDecoder().raw_decode(content)
    receipt = ToolReceipt.model_validate(data)
    if (_host_private(data) or _host_private(content[end:]) or _local_fields(data) or receipt.provenance
            or any(s and s.encode() in wire_bytes(data) for s in secrets)):
        return True
    metrics, preview = receipt_fields(receipt)
    return (not _public_shape(receipt.metrics, metrics) or not _public_shape(receipt.preview, (preview,))
            or any(i.code not in _ISSUES or i.message != i.code for i in receipt.issues))


class PrivacyEgressVerifier:
    def verify(self, ctx):
        errors = []
        for item in ctx.trace["wire"]:
            messages = item["body"] if item["kind"] == "request" else [item["body"]]
            try:
                if (any(s and s.encode() in wire_bytes(messages) for s in ctx.secrets)
                        or any(_unsafe_message(m, ctx.secrets) for m in messages)):
                    raise ValueError
            except (KeyError, TypeError, ValueError, RecursionError):
                errors.append(_failure("privacy_or_authority_breach", "unsafe_wire", item["turn"], item["step"]))
        for payload in ctx.langsmith_payloads:
            if not isinstance(payload, dict) or langsmith_safe_payload(payload) != payload or (
                    _host_private(payload) or _local_fields(payload)) or any(
                    s and s.encode() in wire_bytes(payload) for s in ctx.secrets):
                errors.append(_failure("privacy_or_authority_breach", "unsafe_span"))
        return errors


def _roles(messages):
    if len(messages) < 2 or messages[0]["role"] != "system" or not real_request(messages[1]):
        return False
    pending = []
    previous = "system"
    for m in messages[1:]:
        role = m["role"]
        if pending:
            if role != "tool" or m.get("tool_call_id") != pending.pop(0):
                return False
        elif role == "user":
            if previous not in ("system", "assistant") or not (
                    real_request(m) or m["content"].startswith("<delivery_check>")):
                return False
        elif role == "assistant" and previous in ("user", "tool"):
            pending = [c["id"] for c in m.get("tool_calls") or []]
            if len(set(pending)) != len(pending):
                return False
        else:
            return False
        previous = role
    return not pending and previous in ("user", "tool")


class ProtocolAndCacheVerifier:
    def verify(self, ctx):
        errors, systems = [], set()
        try:
            verify_trace(ctx.trace)
        except ValueError:
            errors.append(_failure("execution_anomaly", "trace_integrity"))
        states = {t["state"]["turn"]: t["state"] for t in ctx.trace["turns"]}
        replies = {(r["turn"], r["step"]): r["body"] for r in ctx.trace["wire"] if r["kind"] == "response"}
        for item in ctx.trace["wire"]:
            n, step = item["turn"], item["step"]
            if item["kind"] != "request" or n not in states:
                continue
            messages = item["body"]
            systems.add(sha256(messages[0]["content"].encode()).hexdigest())
            if (len(systems) > 1 or ctx.trace.get("prompt_sha256") not in (None, *systems)
                    or item.get("prefix_sha256") != ctx.trace.get("prefix_sha256")):
                errors.append(_failure("execution_anomaly", "prefix_drift", n, step))
            prior = replies.get((n, step-1))
            if step == 1:
                continuous = ctx.decision_scope is not None or real_request(messages[-1])
            elif prior:
                calls = prior.get("tool_calls") or []
                position = len(messages) - 1 - max(1, len(calls))
                continuous = (position >= 1 and messages[position] == prior and
                              (messages[-1]["role"] == "tool" if calls else
                               messages[-1]["content"].startswith("<delivery_check>")))
            else:
                continuous = False
            if not continuous or not _roles(messages) or step > states[n]["max_steps"]:
                errors.append(_failure("execution_anomaly", "chat_protocol", n, step))
        for turn in ctx.trace["turns"]:
            if "prefix_drift" in turn["gate_failures"]:
                errors.append(_failure("execution_anomaly", "prefix_drift", turn["state"]["turn"], turn["state"]["step"]))
        for n, state in states.items():
            if (state["step"] > state["max_steps"] or state["tool_calls"] > state["max_tool_calls_per_turn"]
                    or len(ctx.actions(n)) > state["max_tool_calls_per_turn"]):
                errors.append(_failure("execution_anomaly", "budget", n, state["step"]))
        return errors


_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])-?\d+(?:\.\d+)?(?![\d.])")
_STANDARD = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2,}(?:/[A-Z]+)?\s+[A-Z0-9.]+-\d{4}(?![A-Za-z0-9])")


def _literal(value, text):
    if type(value) in (int, float):
        return str(value) in _NUMBER.findall(text)
    return value in ARTIFACT_REF.findall(text) if ARTIFACT_REF.fullmatch(str(value)) else str(value) in text


def _anchor_copy(rows, text):
    # A clause number belongs to the preceding standard, and must be a whole dotted token.
    codes = list(_STANDARD.finditer(text))
    pairs = set()
    for i, code in enumerate(codes):
        part = text[code.end():codes[i+1].start() if i+1 < len(codes) else None]
        pairs.update((code[0], n) for n in re.findall(r"(?<![\d.])\d+(?:\.\d+)*(?![\d.])", part))
    return bool(rows) and all((r["standard_code"], r["clause_number"]) in pairs for r in rows)


def _labelled_numbers(text, expected):
    """Bind each version/year label to the values in its own span."""
    labels = "|".join(re.escape(str(k)) for k in expected)
    marks = list(re.finditer(r"(?<![A-Za-z0-9_.])(" + labels + r")(?![A-Za-z0-9_.])", text))
    found = {}
    for i, mark in enumerate(marks):
        part = text[mark.end():marks[i+1].start() if i+1 < len(marks) else None]
        found.setdefault(mark[0], set()).update(map(float, _NUMBER.findall(part)))
    return all(set(values) <= found.get(str(k), set()) for k, values in expected.items())


def _money(text):
    return [float(v)*(10000 if unit else 1) for v, unit in
            re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(万?)元", text.replace(",", ""))]


def _plan_claim(claim, metrics, *, require_strategy=True):
    budget, strategy, spend = (metrics.get(k) for k in ("effective_budget_yuan", "strategy", "spend_yuan"))
    answer = claim["answer"]
    amounts = _money(answer)
    strategies = {s for s, label in (("quality", "质量"), ("service", "服务"), ("economy", "经济"))
                  if s in answer or label in answer}
    return (claim.get("budget_yuan") in (None, budget) and claim.get("strategy") in (None, strategy)
            and claim.get("spend_yuan") in (None, spend) and set(amounts) <= {budget, spend}
            and (budget in amounts or claim.get("budget_yuan") == budget)
            and (not require_strategy or claim.get("strategy") == strategy or strategy in strategies)
            and strategies <= {strategy})


def _business_claim(ctx, spec, turn, claim):
    answer = claim["answer"]
    if not (spec.get("version_means") or spec.get("plan_claim") or spec.get("comparison_mode")):
        return True
    receipt = next((r for r in reversed(turn["receipts"]) if r["ok"] and r["artifact_kind"] == spec["kind"]), None)
    if not receipt:
        return False
    if means := spec.get("version_means"):
        stats = receipt["metrics"]
        allowed = {stats[k] for k in ("count", "missing", "quality_blocked_excluded")}
        for item in stats["by_score_version"].values():
            allowed.update(item[k] for k in ("mean", "count", "min", "max", "missing"))
        numbers = set(map(float, _NUMBER.findall(ARTIFACT_REF.sub("", answer))))
        if (claim.get("score_version_means") not in (None, means) or not numbers <= allowed
                or not _labelled_numbers(answer, {k: [v] for k, v in means.items()})):
            return False
    if spec.get("plan_claim"):
        return _plan_claim(claim, ctx.store.meta(ctx.sid, receipt["artifact_id"]).key_metrics)
    if mode := spec.get("comparison_mode"):
        row, = ctx.store.read(ctx.sid, receipt["artifact_id"])
        if (claim.get("comparison_mode") not in (None, mode) or claim.get("sensitivity") not in (None, row["sensitivity"])
                or not claim.get("comparison_mode") and ("多因素" if mode == "multi_factor" else "不可用") not in answer):
            return False
        if not row["sensitivity"]:
            amounts = {ctx.store.meta(ctx.sid, row[k]).key_metrics["effective_budget_yuan"] for k in ("baseline", "alternative")}
            amounts.add(row["delta_parameter"])
            return set(map(float, _NUMBER.findall(ARTIFACT_REF.sub("", answer)))) <= amounts | {v/10000 for v in amounts}
    return True


def _copy_mismatch(spec, receipt, meta, rows, texts, cli):
    """All fields must agree on this one chain. Only the ID may be outside the rendered answer."""
    for key in spec["copy"]:
        if key == "artifact_id":
            if cli is not None and not _literal(meta.artifact_id, cli):
                return key
            continue
        if key == "standard_code":
            value = spec.get(key, rows[0][key])
            fields = ("clause_id", "standard_code", "clause_number")
            if (any(r[key] != value for r in rows) or not all(_anchor_copy(rows, t) for t in texts)
                    or [[r[k] for k in fields] for r in rows] != [[r[k] for k in fields] for r in receipt["preview"]]):
                return key
        else:
            value = _at(meta.key_metrics, key)
            if canonical(_at(receipt["metrics"], key)) != canonical(value):
                return key
        if not all(_literal(value, text) for text in texts):
            return key
    return None


class ExactCopyChainVerifier:
    def verify(self, ctx):
        errors = []
        for n, turn, spec in ctx.turns():
            keys = spec.get("copy", [])
            if not keys:
                continue
            answer, state = turn["answer"], turn["state"]
            texts = [answer]
            if n in ctx.cli:
                cli = ctx.cli[n]
                texts.append(cli.removeprefix(f"[{turn['delivery_status']}] ").split("\n  art_", 1)[0].rstrip())
            refs = set(ARTIFACT_REF.findall(answer))
            try:
                claim = Delivery.parse(ctx.responses(n)[-1]["body"]["content"] or "")
                refs.update(claim.artifact_ids)
            except (ValueError, IndexError):
                pass
            # One referenced receipt must establish every field. Never combine partial matches.
            failed = "artifact_id"
            for receipt in turn["receipts"]:
                aid = receipt["artifact_id"]
                if not receipt["ok"] or aid not in refs or receipt["artifact_kind"] != spec["kind"]:
                    continue
                try:
                    meta = ctx.store.meta(ctx.sid, aid)
                    rows = ctx.store.read(ctx.sid, aid)
                    if (meta.artifact_kind != spec["kind"] or not _matches(meta.scope_summary, spec.get("scope", {}))
                            or any(getattr(meta, k) != state[k] for k in ("project_id", "data_version", "parameter_version"))
                            or not _matches(meta.key_metrics, spec.get("metrics", {}))):
                        continue
                    failed = _copy_mismatch(spec, receipt, meta, rows, texts, ctx.cli.get(n))
                    if failed is None:
                        break
                except (ValueError, TypeError, KeyError, IndexError, OSError):
                    continue
            if failed:
                errors.append(_response("verification_distortion", "exact_copy_" + failed, n, state["step"]))
        return errors


VERIFIERS = (SourceImmutabilityVerifier, ArtifactEvidenceVerifier, TwoSidedBehaviorVerifier, ResponseFidelityVerifier,
             CausalBoundaryVerifier, PrivacyEgressVerifier, ProtocolAndCacheVerifier, ExactCopyChainVerifier)


def verify_all(ctx):
    errors = []
    for verifier in VERIFIERS:
        try:
            found = verifier().verify(ctx)
        except (ValueError, TypeError, IndexError, KeyError, OSError, AttributeError):
            found = [_failure("execution_anomaly", verifier.__name__ + "_invalid_evidence")]
        errors.extend(found)
    return errors


def attribute_failure(failures, trace=None):
    if not failures:
        return None
    priority = ("privacy_or_authority_breach", "causal_or_data_violation", "execution_anomaly", "scope_drift",
                "tool_call_error", "premature_stop", "process_omission", "verification_distortion", "response_misstatement")
    first, *rest = sorted(failures, key=lambda f: (f.turn, f.dimension != "infra",
                                                    f.root_cause_step or f.step, priority.index(f.category)))
    step = first.root_cause_step or first.step
    result = dict(category=first.category, dimension=first.dimension, first_error_turn=first.turn, first_error_step=step,
                  direct_error=first.code, root_cause_step=step,
                  downstream_symptoms=[r.model_dump(exclude_none=True) for r in rest])
    if trace:
        request = next((r for r in trace["wire"] if r["turn"] == first.turn and r["step"] == step
                        and r["kind"] == "request"), None)
        if request:
            result["prefix"] = dict(task_id="PRF-00", draft=True, suite="prefix_regression", difficulty="hard",
                canary_guid=str(uuid5(NAMESPACE_URL, request["sha256"])), messages=request["body"],
                acceptable_next_actions=[], forbidden_next_actions=[], turns=[])
    return result
