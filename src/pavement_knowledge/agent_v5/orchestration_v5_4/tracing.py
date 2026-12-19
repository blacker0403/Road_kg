"""Local metrics only. No prompts, workbooks, private reasoning or model replies are logged."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import Lock
from time import perf_counter, time_ns
from uuid import uuid4

from .context_builder import encode
from .privacy import screen

STAGES = {"turn", "privacy", "scope_extract", "protocol_decode", "schema_validate", "param_bind",
          "permission_gate", "tool_exec", "artifact_verify", "synthesis", "delivery_check", "transport",
          "decide_v5_3_step", "intent", "lookup", "workflow", "repair", "direct", "clarify", "delta", "probe"}
NUMBERS = {"prompt_tokens", "completion_tokens", "cached_prompt_tokens", "total_tokens", "ttft_ms",
           "e2e_ms", "effective_params_diff_count", "cost_per_success_task"}
DIGESTS = {"prompt_snapshot_sha256", "tool_catalog_sha256", "retry_chain_id", "operation_sha256"}


def digest(value):
    return sha256(value if isinstance(value, bytes) else encode(value).encode()).hexdigest()


def safe_path(path):
    return path if isinstance(path, str) and screen(path).allowed and re.fullmatch(
        r"\$|[A-Za-z_][A-Za-z0-9_]{0,63}(?:(?:\.(?:[A-Za-z_][A-Za-z0-9_]{0,63}|\d+))|\[\d+]){0,8}", path) else "$"


def trace_turn(method):
    """One trace per invocation, isolated across concurrent sessions. No dialogue or identifiers."""
    @wraps(method)
    def observed(self, *args, **kwargs):
        recorder = self.recorder
        marker = recorder.current.set((uuid4().hex, uuid4().hex))
        try:
            with recorder.span("turn") as fields:
                result = method(self, *args, **kwargs)
                fields["outcome"] = {"delivered": "ok", "failed": "failed"}.get(result.delivery_status, "partial")
                return result
        finally:
            recorder.current.reset(marker)
    return observed


class Recorder:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.events = []
        self.lock = Lock()
        self.current = ContextVar("v54_trace", default=None)

    def record(self, stage, **data):
        if stage not in STAGES:
            raise ValueError("未注册的跟踪阶段")
        event = {"stage": stage, "failure_substage": data.get("failure_substage")
                 if data.get("failure_substage") in STAGES else None,
                 "failing_field_paths": [safe_path(p) for p in data.get("failing_field_paths", [])][:12],
                 "outcome": data.get("outcome") if data.get("outcome") in ("failed", "ok", "blocked", "partial") else None,
                 "success_task": data.get("success_task") is True}
        for key in NUMBERS:
            value = data.get(key)
            event[key] = value if type(value) in (float, int) and 0 <= value < float("inf") else None
        for key in DIGESTS:
            val = data.get(key)
            event[key] = val if isinstance(val, str) and re.fullmatch(r"[a-f0-9]{32}(?:[a-f0-9]{32})?", val) else None
        trace, parent = self.current.get() or (uuid4().hex, None)
        end = time_ns()
        elapsed = event["e2e_ms"] or 0
        event.update(trace_id=trace, span_id=parent if stage == "turn" and parent else uuid4().hex,
                     parent_span_id=None if stage == "turn" else parent,
                     start_ns=end - int(elapsed * 1_000_000), end_ns=end)
        event["ttft_source"] = ("server_reported" if event["ttft_ms"] is not None
                                and data.get("ttft_source") == "server_reported" else None)
        event["stream"] = data.get("stream") if type(data.get("stream")) is bool else None
        prompt, cached = event["prompt_tokens"], event["cached_prompt_tokens"]
        event["cache_hit_ratio"] = cached/prompt if prompt and cached is not None and cached <= prompt else None
        with self.lock:
            self.events.append(event)
            if self.path:
                self.path.parent.mkdir(exist_ok=True, parents=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(encode(event)+"\n")
        return event

    @contextmanager
    def span(self, stage):
        fields = {}
        start = perf_counter()
        try:
            yield fields
        except Exception:
            fields.update(outcome="failed", failure_substage=stage)
            raise
        finally:
            fields["e2e_ms"] = 1000 * (perf_counter() - start)
            self.record(stage, **fields)

    def summary(self):
        with self.lock:
            events = self.events[:]
        def total(key):
            return sum(e[key] or 0 for e in events)
        n = total("success_task")
        tokens = total("prompt_tokens")
        reported = [e for e in events if e["cache_hit_ratio"] is not None]
        measured = sum(e["prompt_tokens"] for e in reported)
        hits = sum(e["cached_prompt_tokens"] for e in reported)
        timings = sorted(e["e2e_ms"] for e in events if e["e2e_ms"] is not None and e["prompt_snapshot_sha256"])
        def percentile(q):
            return timings[round(q*(len(timings)-1))] if timings else None
        requests = [e for e in events if e["prompt_snapshot_sha256"]]
        complete = all(e["prompt_tokens"] is not None and e["completion_tokens"] is not None for e in requests)
        return dict(success_tasks=n, cache_hit_ratio=hits/measured if measured else None,
                    cached_prompt_tokens=hits if measured else None, cache_reported_prompt_tokens=measured,
                    cache_coverage=measured/tokens if tokens else None, prompt_tokens=tokens,
                    completion_tokens=total("completion_tokens"), usage_complete=complete,
                    cost_per_success_task=(tokens+total("completion_tokens"))/n if n and complete else None,
                    cost_unit="tokens", events=len(events), request_p50_ms=percentile(.5),
                    request_p90_ms=percentile(.9), request_p95_ms=percentile(.95), request_p99_ms=percentile(.99),
                    server_ttft_count=sum(e["ttft_source"] == "server_reported" for e in requests))


def propagation_probe(value, *, diagnostic=False, transform=None, ledger_path=None):
    """Hash values at eight boundaries. Never invoke a real model or expose the probe string."""
    if not diagnostic:
        raise ValueError("传递探针仅能在诊断模式使用")
    import httpx
    from .context_builder import ContextBuilder
    from .preflight import load_config
    from .protocol import ProtocolClientV5_4, ProtocolError, check_calls
    from .schemas import Closed

    class Probe(Closed, str_strip_whitespace=False):
        value: str

    history = ContextBuilder()
    history.user("回传合成标记")
    op = {"id":"probe-source","type":"function","function":{"name":"echo","arguments":"{}"}}
    history.assistant({"content":None,"tool_calls":[op]})
    raw = value.encode()
    returned = dict(value=raw.decode())
    history.tool("probe-source",returned)
    serialized = history.history[-1]["body"]
    stages = dict(original_bytes=raw.decode(),tool_return=returned["value"],serialization=json.loads(serialized)["value"],
                  model_context=None,model_output=None,decoded_string=None,parameter_parse=None,tool_match=None)
    def echo(content):
        stages["model_context"] = json.loads(content)["value"]
        answer = encode({"value": stages["model_context"]})
        if transform:
            answer = transform(answer)
        try:
            stages["model_output"] = json.loads(answer)["value"]
        except (ValueError,TypeError,KeyError):
            pass
        return dict(id="probe-result",type="function",function=dict(name="echo",arguments=answer))

    count = 0
    try:
        if ledger_path is not None:
            def peer(request):
                nonlocal count
                count += 1
                msg = json.loads(request.content)["messages"][-1]
                if msg.get("role")!="tool" or msg.get("tool_call_id")!="probe-source":
                    raise ValueError("探针未收到配对工具回执")
                reply = dict(role="assistant",content=None,tool_calls=[echo(msg["content"])])
                return httpx.Response(200,json={"choices":[dict(finish_reason="tool_calls",message=reply)]})
            # The first mismatch is the measurement. A repair would destroy that observation.
            client = ProtocolClientV5_4(profile="qwen4_native",ledger_path=ledger_path,scope="propagation",
                       transport=httpx.MockTransport(peer),config=load_config() | {"max_repair_attempts":0})
            tool = dict(type="function",function=dict(name="echo",strict=True,parameters=Probe.model_json_schema()))
            call = client.request(history,Probe,tools=[tool],tool_choice="required",purpose="probe").calls[0]
        else:
            call = check_calls([echo(history.messages()[-1]["content"])],allowed={"echo"})[0]
        stages["decoded_string"] = call.arguments["value"]
        bound = Probe.model_validate(call.arguments)
        stages["parameter_parse"] = bound.value
        stages["tool_match"] = {value:value}.get(bound.value)
        history.tool(call.id,{"matched":stages["tool_match"] is not None})
    except (ProtocolError,ValueError,KeyError,TypeError):
        pass  # The first unset or changed boundary is the diagnostic result.
    first = next((k for k,v in stages.items() if v!=value),None)
    return dict(passed=first is None,stages={k:digest(v.encode()) if isinstance(v, str) else None for k,v in stages.items()},
                first_mismatch=first,mock_calls=count,external_calls=0)

