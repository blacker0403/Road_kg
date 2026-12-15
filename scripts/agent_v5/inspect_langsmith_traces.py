"""Read LangSmith roots and every descendant. Print operational metrics only."""
import argparse
from collections import Counter
from datetime import UTC, datetime, timedelta
from itertools import islice
import json
import os
from pathlib import Path
import re
import sys
from typing import get_args
from uuid import UUID

from langsmith import Langsmith, agent_address

from pavement_knowledge.config import read_local_env
from pavement_knowledge.agent_v4.capability_gate import CAPABILITIES
from pavement_knowledge.agent_v4.schemas import ExecutionMode
from pavement_knowledge.agent_v5.tracing_v5 import CONFIG, DIFFS, REJECTIONS, ROUTES, STAGES, TOPICS, _CATEGORIES, safe_tag

ROOT = Path(__file__).resolve().parents[2]
SELECTS = ["ID", "TRACE_ID", "IS_ROOT", "PARENT_RUN_IDS", "DOTTED_ORDER", "NAME", "RUN_TYPE", "STATUS",
           "START_TIME", "END_TIME", "LATENCY_SECONDS", "PROMPT_TOKENS", "COMPLETION_TOKENS", "TOTAL_TOKENS",
           "TAGS", "INPUTS", "OUTPUTS", "EXTRA", "METADATA", "ERROR"]
METRICS = ("profile", "route_kind", "stop_reason", "stage_latencies_ms", "llm_calls", "tool_rounds",
           "proposed_route", "direct_answer_outcome", "direct_answer_reason", "capability_topics", "local_fact_topics", "planned_steps",
           "proposal_vs_actual_diff", "evidence_status", "draft_status", "draft_rejections", "repair_attempts",
           "repair_outcome", "final_source", "verified", "intent", "llm_mode", "outcome", "execution_mode",
           "cached", "tool_calls", "receipts", "response_issue", "reasoning_tokens", "needs_followup", "actions")
COUNTS = {"turn", "actions", "diagnostics", "warnings", "receipts", "tool_calls", "llm_calls", "tool_rounds", "planned_steps",
          "input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens",
          "ls_run_depth", "repair_attempts", "reasoning_tokens"}
FLAGS = {"verified", "cached", "forecast_repaired", "needs_followup"}
LABELS = {"intent": ROUTES, "llm_mode": {"offline", "live"}, "execution_mode": get_args(ExecutionMode),
          "response_issue": {"response_envelope", "json_decode", "schema_validation", "reasoning_content"},
          "ls_provider": {"deepseek"}, "ls_model_name": {p["model"] for p in CONFIG["profiles"].values() if p.get("model")}}
NAMES = STAGES | set(CAPABILITIES) | {"AgentV4.chat", "AgentV5.chat", "plan_turn", "verify_and_synthesize",
                                      "synthesize", "repair_claims", "repair_direct", "internal"}
TOKEN_FIELDS = {"prompt_tokens": "input_tokens", "completion_tokens": "output_tokens", "total_tokens": "total_tokens"}
CODE = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,79}")
SECRET = re.compile(r"(?i)(?:sk-|lsv2_|ls__|gh[pousr]_|AKIA|bearer\s|private.key|api[_-]?key|password|secret)")
PATH = re.compile(r"(?i)[/\\]|\.(?:csv|xlsx?|parquet|duckdb|sqlite3?|pkl|docx?|jsonl|env)\b")
ERROR = re.compile(r"exception|verification_failed|tool_failed|http_\d{3}|invalid_response|length|"
                   r"timeout|transport_error|(?:Connect|Read|Write|Pool)Timeout|(?:Connect|Read|Write|RemoteProtocol)Error")


def label(value):
    return (isinstance(value, str) and CODE.fullmatch(value) is not None
            and not SECRET.search(value) and not PATH.search(value))


def allowed(key, value):
    """Only typed counters, categories and anonymous IDs may pass the trace boundary."""
    if key in _CATEGORIES:
        return isinstance(value, str) and (value == "other" or value in _CATEGORIES[key])
    if key == "proposal_vs_actual_diff":
        return isinstance(value, list) and all(isinstance(v, str) and v in DIFFS for v in value)
    if key in {"capability_topics", "local_fact_topics"}:
        return isinstance(value, list) and all(isinstance(v, str) and v in TOPICS for v in value)
    if key == "stage_latencies_ms":
        return isinstance(value, dict) and all(k in STAGES and allowed("latency_ms", v) for k, v in value.items())
    if key in COUNTS:
        return type(value) is int and value >= 0
    if key in FLAGS:
        return type(value) is bool
    if key in LABELS:
        return isinstance(value, str) and value in LABELS[key]
    if key == "outcome":
        return isinstance(value, str) and (value == "ok" or ERROR.fullmatch(value) is not None)
    if key == "latency_ms":
        return type(value) in (float, int) and 0 <= value < float("inf")
    if key == "draft_rejections":
        return isinstance(value, list) and all(isinstance(v, str) and v in REJECTIONS for v in value)
    if key == "thread_id":
        return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))
    return False


def privacy_issues(run, secrets=()):
    """Return categories only. Never include a key, value or exception from the remote payload."""
    issues = set()
    if getattr(run, "name", None) is not None and run.name not in NAMES:
        issues.add("name.unapproved")
    if any(not safe_tag(t) for t in getattr(run, "tags", None) or []):
        issues.add("tags.unapproved")

    def inspect(field, value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ("metadata", "usage_metadata") and isinstance(item, dict):
                    inspect(field, item)
                elif not allowed(key, item):
                    issues.add(field + ".unapproved_field_or_value")
        elif field == "error" and isinstance(value, str) and ERROR.fullmatch(value):
            return
        elif value is not None:
            issues.add(field + ".unexpected_payload")

    for field in ("inputs", "outputs", "error", "extra", "metadata"):
        value = getattr(run, field, None)
        if value is None or value == "" or value == {}:
            continue
        if field == "inputs":
            issues.add("inputs.nonempty")
        inspect(field, value)
        serialized = json.dumps(value, ensure_ascii=False, default=str)
        if SECRET.search(serialized) or any(token in serialized for token in secrets):
            issues.add(field + ".secret")
        if PATH.search(serialized):
            issues.add(field + ".path")
    return sorted(issues)


def summarize(run, secrets=()):
    def safe(value):
        return value if label(value) and not any(s in value for s in secrets) else "[redacted]"

    out = run.outputs if isinstance(run.outputs, dict) else {}
    extra = run.extra if isinstance(run.extra, dict) else {}
    meta = extra.get("metadata", {})
    values = (meta if isinstance(meta, dict) else {}) | (run.metadata if isinstance(run.metadata, dict) else {}) | out
    metrics = {}
    for key in METRICS:
        val = values.get(key)
        if not allowed(key, val):
            val = None
        if isinstance(val, list):
            val = [safe(item) for item in val]
        metrics[key] = safe(val) if isinstance(val, str) else val
    elapsed = run.latency_seconds
    if elapsed is None and run.start_time and run.end_time:
        elapsed = (run.end_time - run.start_time).total_seconds()
    latency = elapsed * 1000 if elapsed is not None else out.get("latency_ms")
    usage = out.get("usage_metadata")
    for key, field in TOKEN_FIELDS.items():
        value = getattr(run, key, None)
        if value is None and isinstance(usage, dict):
            value = usage.get(field)
        metrics[key] = value if allowed(key, value) else None
    parents = run.parent_run_ids or []
    return dict(name=safe(run.name) if run.name in NAMES else "[redacted]",
                run_id=str(UUID(run.id)) if run.id else None, depth=len(parents),
                parent_run_id=str(UUID(parents[-1])) if parents else None,
                run_type=run.run_type.lower() if (run.run_type or "").lower() in {"chain", "llm", "tool"} else "other",
                status=run.status if (run.status or "").upper() in
                {"SUCCESS", "ERROR", "PENDING", "INTERRUPTED", "CANCELLED"} else "other",
                tags=list(dict.fromkeys(safe(t) for t in run.tags or [] if safe_tag(t))),
                latency_ms=round(latency, 2) if allowed("latency_ms", latency) else None,
                **metrics)


def inspect_traces(client, project_id, *, limit, tags=(), trace_id=None, check_privacy=False, secrets=()):
    # Filters apply to roots only. Children often carry no tags, including nested chain nodes.
    options = dict(is_root=True, page_size=min(limit, 1000))
    if tags:
        filters = [f"has(tags, {json.dumps(t)})" for t in tags]
        options["filter"] = filters[0] if len(filters) == 1 else "and(" + ", ".join(filters) + ")"
    if trace_id:
        options["trace_id"] = str(trace_id)
    common = dict(selects=SELECTS, min_start_time=datetime.now(UTC) - timedelta(days=29))
    roots = client.runs.query(project_ids=[project_id], **common, **options)
    traces, issues, scanned = [], Counter(), 0
    for root in islice(roots, limit):
        tid = str(UUID(str(root.trace_id or root.id)))
        children = client.runs.query(project_ids=[project_id], trace_id=tid, is_root=False, **common)
        spans = []
        for run in [root, *sorted(children, key=lambda r: r.dotted_order or "")]:
            scanned += 1
            if check_privacy:
                issues.update(privacy_issues(run, secrets))
            if run is not root:
                spans.append(summarize(run, secrets))
        summary = summarize(root, secrets)
        for key in TOKEN_FIELDS:
            usage = [s[key] for s in spans if s["run_type"] == "llm"]
            if summary[key] is None and len(usage) == summary["llm_calls"] and None not in usage:
                summary[key] = sum(usage)
        traces.append(dict(trace_id=tid, root=summary, spans=spans))
    report = dict(root_count=len(traces), runs_scanned=scanned, traces=traces)
    if check_privacy:
        report["privacy"] = dict(ok=bool(scanned) and not issues, issues=dict(issues))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--project", help="Exact project name (default roadkg-local)")
    target.add_argument("--agent-id")
    parser.add_argument("--env", help="Agent environment, e.g. local")
    parser.add_argument("--limit", type=int, default=10, help="Maximum number of roots, including all descendants")
    parser.add_argument("--tags", action="extend", nargs="+", default=[], help="Require all tags, comma or space separated")
    parser.add_argument("--trace-id", type=UUID)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--check-privacy", action="store_true")
    args = parser.parse_args(argv)
    if args.limit < 1 or bool(args.agent_id) != bool(args.env):
        parser.error("Use a positive --limit and supply --agent-id and --env together.")
    settings = read_local_env(ROOT) | os.environ
    key = settings.get("LANGSMITH_API_KEY")
    if not key:
        print("LANGSMITH_API_KEY is unset. No traces checked.", file=sys.stderr)
        return 2
    endpoint = (settings.get("LANGSMITH_ENDPOINT") or "https://api.smith.langchain.com").rstrip("/")
    secrets = [v for k, v in settings.items() if k.endswith(("_API_KEY", "_TOKEN", "_SECRET")) and len(v) >= 8]
    tags = [t.strip() for field in args.tags for t in field.split(",") if t.strip()]
    try:
        with Langsmith(api_key=key, base_url=endpoint.removesuffix("/api/v1").removesuffix("/api"),
                       tenant_id=settings.get("LANGSMITH_WORKSPACE_ID"), timeout=10, max_retries=1) as client:
            if args.agent_id:
                project_id = client.sessions.resolve(**agent_address(args.agent_id, args.env)).session_id
            else:
                name = args.project or "roadkg-local"
                project_id = next(p.id for p in client.sessions.list_v2(name=name) if p.name == name)
            report = inspect_traces(client, project_id, limit=args.limit, tags=tags, trace_id=args.trace_id,
                                    check_privacy=args.check_privacy, secrets=secrets)
    except StopIteration:
        print("LangSmith project not found. No traces checked.", file=sys.stderr)
        return 2
    except Exception as exc:
        # SDK exception bodies can contain raw queries or server responses.
        print(f"LangSmith query failed ({type(exc).__name__}, HTTP {getattr(exc, 'status_code', None)}). "
              "Privacy not verified.", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"{report['root_count']} roots, {report['runs_scanned']} runs")
        for trace in report["traces"]:
            print(trace["trace_id"])
            for row in [trace["root"], *trace["spans"]]:
                print("  " * (1 + row["depth"]) + " ".join(
                    f"{k}={v}" for k, v in row.items() if v is not None and k not in {"depth", "run_id", "parent_run_id"}))
        if args.check_privacy:
            print("privacy", report["privacy"])
    return 1 if args.check_privacy and not report["privacy"]["ok"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
