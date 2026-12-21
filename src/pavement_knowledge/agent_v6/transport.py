"""Native chat messages. Only the explicitly selected intranet transport opens a socket."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from html import unescape
from http.client import HTTPException
import json
from pathlib import Path
from time import monotonic
from typing import Protocol
from unicodedata import normalize

from ..agent_v5.orchestration_v5_4.privacy import PRIVATE_KEYS, _CREDENTIAL, _PATH, _PII, _RAW, private_payload
from ..agent_v5.orchestration_v5_5 import private_qwen as qwen
from ..agent_v5.orchestration_v5_5.private_qwen import Endpoint, InferenceError, MODEL, PrivateQwen, database
from .guardrails import continue_forecast, horizon_in, requested, view_only
from .schemas import FieldSlice, ToolReceipt, real_request, split_handoff


def wire_bytes(value) -> bytes:
    """Use the same serialization for requests, the prefix digest and saved messages."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


class ModelTransport(Protocol):
    def check_egress(self, messages: list[dict]) -> None: ...

    def complete(self, messages: list[dict], tools: list[dict]) -> dict: ...


_LOCAL = {"source_record_id", "source_locator", "source_file", "source_id", "source_sheet", "source_row",
          "file", "file_path", "storage_path", "relative_path", "sheet", "sheet_name", "cell", "column",
          "header", "headers", "raw_value", "raw_values_json", "raw_text", "raw_clause", "verbatim_text",
          "excerpt", "row_json", "fact_ids", "fact_id", "row_key", "detail_id", "derived_chunk"}
_LOCAL |= {key + "s" for key in _LOCAL}
_PRIVATE_FIELDS = PRIVATE_KEYS | _LOCAL
_AGGREGATES = {"route", "section", "direction", "lane", "year", "segment_id", "state", "metric",
               "score_version", "total", "count", "mean", "min", "max", "observed", "missing",
               "missing_count", "state_counts", "quality_blocked_excluded", "raw_observed_count"}

_ROAD_KEYS = {"route", "route_id", "section", "year", "evaluation_year", "as_of_year", "segment_id",
              "direction", "lane", "start_m", "end_m", "路线", "路线编码", "路段", "检测年", "年份", "车道"}
_SCORES = {"pqi", "pci", "pci_standard", "标准pci", "rqi", "rdi", "sri", "pbi", "pwi", "pssi", "mqi"}


def _measurement_keys(fields):
    keys = {normalize("NFKC", k).casefold().removesuffix("_t") for k in fields}
    scores = keys & _SCORES
    return len(scores) > 1 or bool(keys & _ROAD_KEYS and (scores or {"metric", "value"} <= keys))


def _measurement_table(value):
    if isinstance(value, dict):
        if _measurement_keys(value):
            return True
        # A list of indicator names alone is a valid request or verification set.
        if any(value.get(k) for k in ("data", "rows", "values", "records")):
            for k in ("columns", "headers", "fields"):
                names = value.get(k)
                if isinstance(names, list) and all(isinstance(v, str) for v in names) and _measurement_keys(names):
                    return True
        return any(_measurement_table(v) for v in value.values())
    if isinstance(value, list):
        if (len(value) > 1 and isinstance(value[0], list) and isinstance(value[1], list)
                and all(isinstance(v, str) for v in value[0]) and _measurement_keys(value[0])):
            return True
        return any(_measurement_table(v) for v in value)
    return False


def _pasted_table(text):
    # Decode actual JSON, including fenced blocks or a table following a question.
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        if text[i] in "[{":
            try:
                value, i = decoder.raw_decode(text, i)
            except json.JSONDecodeError:
                pass
            else:
                if _measurement_table(value):
                    return True
                continue
        i += 1
    return False


def _derived(value):
    if isinstance(value, dict):
        return {k: _derived(v) for k, v in value.items() if k.casefold() not in _LOCAL}
    if isinstance(value, list):
        return [_derived(v) for v in value]
    return value


def sanitize_receipt_for_egress(receipt: ToolReceipt) -> ToolReceipt:
    """Idempotent projection. Full evidence and solver workorders stay in the artifact store."""
    data = _derived(receipt.model_dump(mode="json"))
    data["provenance"] = []
    kind = receipt.artifact_kind
    allowed = None
    if kind == "measured_query":
        allowed = _AGGREGATES if receipt.metrics.get("group_by") else set()
    elif kind == "normative_refs":
        allowed = {"standard_code", "clause_id", "clause_number", "clause_title", "review_status",
                   "anchor_verified", "tags", "valid_from", "kind"}
    elif kind == "inventory":
        allowed = {"rows", "selected", "years", "routes", "state_counts", "record_count", "total_segments"}
    elif kind == "cell_trace":
        allowed = {"index", "verified", "status", "mismatch_reason", "count"}
        offset = receipt.pagination.offset if receipt.pagination else 0
        for index, row in enumerate(data["preview"], offset):
            row.setdefault("index", index)
    if allowed is not None:
        allowed = allowed | {"artifact_row_index"}
        data["preview"] = [{k: v for k, v in row.items() if k in allowed} for row in data["preview"]]
    for row in data["preview"]:
        if "field_slice" in row:
            part = FieldSlice.model_validate(row["field_slice"])
            if (part.field != {"screening": "treatments", "plan": "options", "forecast": "yearly"}.get(kind)
                    or kind != "forecast" and _measurement_table(part.items)):
                raise ValueError("明细分片与成果类型不匹配")
    data["preview"] = [row for row in data["preview"] if row]
    return ToolReceipt.model_validate(data)


def _private_assistant(value, secret):
    """Model summaries may use tables and citations. Secrets and source fields stay local."""
    if isinstance(value, dict):
        return any(not isinstance(k, str) or normalize("NFKC", k).casefold() in _PRIVATE_FIELDS
                   or _private_assistant(k, secret) or _private_assistant(v, secret) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_private_assistant(item, secret) for item in value)
    if type(value) is int:
        return bool(_PII.search(str(value)))
    if not isinstance(value, str):
        return False
    text = normalize("NFKC", value)
    if (secret and secret in value) or any(p.search(text) for p in (_CREDENTIAL, _PII, _PATH, _RAW)):
        return True
    if value.lstrip().startswith(("{", "[")):
        try:
            # Decode escaped fields and preserve duplicates, including native tool arguments.
            decoded = json.loads(value, object_pairs_hook=lambda pairs: [{k: v} for k, v in pairs])
        except ValueError:
            return False
        return _private_assistant(decoded, secret)
    return False


def _check_egress(messages, secret=None):
    """Apply the same projection at the wire boundary, including restored conversations."""
    if secret and secret.encode() in wire_bytes(messages):
        raise InferenceError("privacy")
    for msg in messages:
        content = msg.get("content") or ""
        if msg["role"] == "user":
            try:
                card, request = split_handoff(content)
                body, _, status = request.partition("</user_request>")
                value = [unescape(body.removeprefix("<user_request>")), unescape(status)]
                decisions = card.pop("decisions", [])
                if _pasted_table(value[0]) or _private_assistant(decisions, secret) or private_payload(card):
                    raise InferenceError("privacy")
            except (ValueError, RecursionError):
                raise InferenceError("privacy") from None
            if secret and any(secret in text for text in value):
                raise InferenceError("privacy")
        elif msg["role"] == "tool":
            try:
                value, end = json.JSONDecoder(object_pairs_hook=qwen._unique).raw_decode(content)
                if not isinstance(value, dict) or private_payload(content[end:]):
                    raise InferenceError("privacy")
                if "artifact_kind" in value:
                    receipt = ToolReceipt.model_validate(value)
                    if sanitize_receipt_for_egress(receipt) != receipt:
                        raise InferenceError("privacy")
            except (ValueError, RecursionError):
                raise InferenceError("privacy") from None
        elif msg["role"] == "assistant":
            try:
                if _private_assistant(msg, secret):
                    raise InferenceError("privacy")
            except RecursionError:
                raise InferenceError("privacy") from None
            continue
        else:
            continue
        if private_payload(value) or secret and secret.encode() in wire_bytes(value):
            raise InferenceError("privacy")


def _assistant(choice):
    message, finish = choice["message"], choice["finish_reason"]
    calls = message.get("tool_calls") or []
    if finish != ("tool_calls" if calls else "stop"):
        raise InferenceError("incomplete")
    if (message.get("role") != "assistant" or not isinstance(calls, list)
            or any(message.get(k) is not None and not isinstance(message[k], str)
                   for k in ("content", "reasoning_content"))
            or not (calls or (message.get("content") or "").strip())):
        raise InferenceError("invalid")
    ids = set()
    for call in calls:
        fn = call["function"]
        if (call["type"] != "function" or not isinstance(call["id"], str) or not call["id"]
                or call["id"] in ids or not isinstance(fn["name"], str)
                or not isinstance(fn["arguments"], str)):
            raise InferenceError("invalid")
        ids.add(call["id"])
    return {k: v for k, v in message.items() if k in ("role", "content", "reasoning_content", "tool_calls")}


class IntranetQwenTransport(PrivateQwen):
    """One atomic reservation per physical request, including timeouts and invalid replies."""

    def __init__(self, state_dir, *, session_id="cli", max_calls=12, surge=False, thinking=True, endpoint=None):
        super().__init__(Path(state_dir) / "v6_qwen.sqlite3", endpoint or Endpoint.load(surge=surge),
                         max_calls=max_calls, scope="agent-v6-stage1")
        self.session_hash = sha256(session_id.encode()).hexdigest()
        self.thinking = thinking
        self.turn_index = None

    def check_egress(self, messages):
        _check_egress(messages, self.endpoint.secret)

    def complete(self, messages, tools):
        self.check_egress(messages)
        body = wire_bytes(dict(model=MODEL, stream=False, temperature=0, max_tokens=4096,
                               thinking={"type": "enabled" if self.thinking else "disabled"},
                               reasoning_effort="medium" if self.thinking else "none",
                               chat_template_kwargs={"preserve_reasoning": True},
                               tools=tools, tool_choice="auto", parallel_tool_calls=True, messages=messages))
        if self.endpoint.secret.encode() in body:
            raise InferenceError("privacy")
        turn = self.turn_index or sum(m["role"] == "user" and not (m.get("content") or "").startswith("<delivery_check>")
                                     for m in messages)
        # V5's _send expects a single fixed finish reason. Native ReAct permits either
        # stop or tool_calls, so select it from the validated assistant message.
        seq = self._reserve(self.session_hash, turn, body)
        started = monotonic()
        outcome, usage = "interrupted", {}
        code = digest = returned = finish = None
        try:
            code, data = qwen._exchange(self.endpoint, body)
            if code != 200:
                raise InferenceError(f"http_{code}")
            if len(data) > 2_000_000:
                raise InferenceError("oversize")
            digest = sha256(data).hexdigest()
            response = json.loads(data, object_pairs_hook=qwen._unique)
            if response["model"] != MODEL:
                raise InferenceError("wrong_model")
            returned = MODEL
            if isinstance(response.get("usage"), dict):
                usage = response["usage"]
            choice, = response["choices"]
            message = _assistant(choice)
            if self.endpoint.secret.encode() in wire_bytes(message):
                raise InferenceError("invalid")
            finish, outcome = choice["finish_reason"], "ok"
            return message
        except InferenceError as exc:
            outcome = str(exc)
            raise
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            outcome = "transport" if isinstance(exc, (OSError, HTTPException)) else "invalid"
            raise InferenceError(outcome) from None
        finally:
            counts = [v if type(v := usage.get(k)) is int and 0 <= v <= 10_000_000 else None
                      for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
            with database(self.path) as db:
                db.execute("""UPDATE calls SET outcome=?,code=?,returned=?,finish=?,prompt_tokens=?,
                           completion_tokens=?,total_tokens=?,latency_ms=?,response_hash=?
                           WHERE seq=? AND outcome='reserved'""",
                           (outcome, code, returned, finish, *counts, (monotonic() - started) * 1000, digest, seq))


class DeepSeekTransport:
    """Optional, host-supplied native chat client. No default endpoint or credentials."""

    def __init__(self, client=None, *, secret=None):
        self.client = client
        self._secret = secret or getattr(client, "secret", None) or getattr(client, "api_key", None)
        if hasattr(self._secret, "get_secret_value"):
            self._secret = self._secret.get_secret_value()

    def check_egress(self, messages):
        _check_egress(messages, self._secret)

    def complete(self, messages, tools):
        if self.client is None:
            raise InferenceError("deepseek_unconfigured")
        self.check_egress(messages)
        return self.client(messages, tools)


class OfflineMockTransport:
    """Replay scripted assistant messages or run a deterministic local S01 demonstration."""

    def __init__(self, script=None):
        self.script = _demo if script is None else script if callable(script) else iter(script)
        self.requests: list[dict] = []

    def check_egress(self, messages):
        pass

    def complete(self, messages, tools):
        self.requests.append(deepcopy(dict(messages=messages, tools=tools)))
        try:
            reply = self.script(messages, tools) if callable(self.script) else next(self.script)
        except StopIteration:
            raise InferenceError("offline_exhausted") from None
        return {"role": "assistant", **deepcopy(reply)}


def _demo(messages, tools):
    start = max(i for i, msg in enumerate(messages) if real_request(msg))
    request = split_handoff(messages[start]["content"])[1].partition("</user_request>")[0]
    receipts, current = [], []
    for index, msg in enumerate(messages):
        if msg["role"] != "tool":
            continue
        try:
            item, _ = json.JSONDecoder().raw_decode(msg["content"])
        except ValueError:
            continue
        if isinstance(item, dict) and "tool_name" in item:
            receipts.append(item)
            if index > start:
                current.append(item)

    def call(*specs):
        turn_id = sha256(wire_bytes(messages[start])).hexdigest()[:10]
        return dict(content=None, tool_calls=[
            dict(id=f"offline_{turn_id}_{len(current)}_{n}", type="function",
                 function=dict(name=name, arguments=wire_bytes(args).decode()))
            for n, (name, args) in enumerate(specs)
        ])

    forecast = next((r for r in reversed(receipts) if r.get("artifact_kind") == "forecast"
                     and r.get("artifact_id") and r.get("ok")), None)
    needs = requested(request)
    years = horizon_in(request)
    if not current:
        if "盘点" in request and not needs:
            return call(("inspect_project_inventory", {}))
        if forecast and view_only(request):
            return call(("inspect_artifact", {"artifact_id": forecast["artifact_id"]}))
        if "plan" in needs:
            plan = ("generate_maintenance_plan", {"library_years": years} if years else {})
            if "forecast" in needs:
                return call(("run_performance_forecast", {"horizon_years": years or 5}), plan)
            return call(plan)
        if forecast and continue_forecast(request) and any(t in request for t in ("全路段", "全部路段", "所有路段", "全线")):
            years = years or forecast["metrics"]["horizon_years"]
            return call(("run_performance_forecast", {"scope": {"all_segments": True}, "horizon_years": years}))
        if forecast and any(t in request for t in ("核验", "原格", "完成", "原表", "溯源", "到底")):
            aid = forecast["artifact_id"]
            return call(("inspect_artifact", {"artifact_id": aid}),
                        ("trace_source_cells", {"artifact_id": aid, "row_indices": [0]}))
        if forecast and any(t in request for t in ("查", "看", "成果", "打开")):
            return call(("inspect_artifact", {"artifact_id": forecast["artifact_id"]}))
        if "forecast" in needs:
            return call(("assess_planning_readiness", {}))
        if "就绪" in request or "适用性" in request:
            return call(("assess_planning_readiness", {}))
        if "实测" in request:
            return call(("query_measured_records", {}))
        return call(("inspect_project_inventory", {}))
    if current[-1]["tool_name"] == "assess_planning_readiness" and "forecast" in needs:
        return call(("run_performance_forecast", {"horizon_years": years or 5}))

    lines, plan_level = [], None
    for entry in current:
        if not entry.get("ok"):
            lines.append(f"{entry['tool_name']} 未取得结果。")
            continue
        metrics, kind = entry.get("metrics", {}), entry.get("artifact_kind")
        if kind == "inventory" and "state_counts" in metrics:
            counts = metrics["state_counts"]
            years = "、".join(map(str, metrics.get("years", [])))
            lines.append(f"检测年份 {years or '待核'}，覆盖 {metrics['total_segments']} 段。"
                         f"实测零 {counts['observed_zero']} 条，未检测 {counts['missing_not_tested']} 条，"
                         f"未提供 {counts['not_provided']} 条，冲突 {counts['conflict']} 条，"
                         f"排除非沥青 {counts['non_asphalt_excluded']} 条。")
        elif kind == "readiness" and "adjacent_pairs" in metrics:
            lines.append(f"同址相邻年配对 {metrics['adjacent_pairs']} 组。")
            if any(r.get("artifact_kind") == "forecast" for r in current):
                continue
            lines.append("仅核对了前置条件，本轮未生成预测。")
        elif kind == "forecast" and "forecastable_segments" in metrics:
            lines.append(f"预测覆盖 {metrics['forecastable_segments']}/{metrics['total_segments']} 段，"
                         f"共 {metrics['valid_values']} 个预测值，缺基期 {metrics['missing_baseline_segments']} 段。")
        elif entry["tool_name"] == "generate_maintenance_plan" and metrics.get("plan_level"):
            plan_level = metrics["plan_level"]
            lines.append("仅提供 L1 需求初筛清单。" if plan_level == "L1" else f"{plan_level} 方案可查。")
            lines.extend(issue["message"] for issue in entry["issues"])
        elif kind == "cell_trace" and entry.get("preview"):
            cell = entry["preview"][0]
            lines.append(f"原格 {cell.get('cell') or '位置待核'} "
                         + ("核验通过。" if cell.get("verified") else "尚未核实。"))
        else:
            lines.append(entry.get("summary") or entry["tool_name"])
        if entry.get("artifact_id"):
            lines.append(entry["artifact_id"])
    answer = " ".join(lines)
    if plan_level:
        answer = wire_bytes(dict(answer=answer, plan_level=plan_level, deliverables=needs)).decode()
    return {"content": answer}
