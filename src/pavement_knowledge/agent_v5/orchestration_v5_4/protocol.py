"""Basalt native tool adapter. The only non-offline transport accepted here is MockTransport."""
from contextlib import closing
from dataclasses import dataclass
import json
from math import isfinite
import re
import sqlite3
from time import perf_counter
from uuid import uuid4

import httpx
from pydantic import BaseModel, ValidationError

from ..llm_client_v5 import LLMUsageLedgerV5
from .context_builder import ContextBuilder, core_prefix, encode
from .preflight import isolated, load_config
from .privacy import PRIVATE_KEYS, private_history, private_payload, screen
from .schemas import LegacyAction, ToolErrorDetail
from .tracing import Recorder, STAGES, digest, safe_path

REPAIRABLE = {"json_decode", "schema_validation", "binding"}
DENIED_ARGUMENTS = {"action", "project_id", "projects_root", "output_dir", "cache_path", "sql", "write_back",
                    "approve", "dispatch", "sign_off", "submit", "mutate_db"}
STAGE_MAP = {"json_decode": "protocol_decode", "schema_validation": "schema_validate",
             "binding": "param_bind", "permission": "permission_gate", "dependency": "permission_gate",
             "privacy": "privacy", "version_conflict": "permission_gate", "transport": "transport",
             "synthesis":"synthesis", "step_limit":"permission_gate", "duplicate_call":"permission_gate"}


class ProtocolError(ValueError):
    def __init__(self, detail):
        self.detail = detail
        super().__init__(f"{detail.stage} {safe_path(detail.field_path)}")


def failure(stage, path="$", hint="请按当前封闭对象格式返回一个完整动作"):
    return ProtocolError(ToolErrorDetail(stage=stage, field_path=safe_path(path),
                                        expected_hint=hint, retryable=stage in REPAIRABLE))


def validation_detail(exc, stage="schema_validation"):
    issue = exc.errors(include_url=False, include_context=False)[0]
    path = safe_path(".".join(map(str, issue["loc"])))
    hints = {"missing": "补齐必填字段", "extra_forbidden": "移除未声明字段", "int_type": "使用整数",
             "string_type": "使用字符串", "bool_type": "使用布尔值", "list_type": "使用数组",
             "literal_error": "仅使用本字段声明的枚举值", "greater_than": "使用大于下限的数",
             "string_too_short": "填写非空文本", "string_pattern_mismatch": "使用声明的格式或绑定的编号"}
    received = "未提供" if issue["type"]=="missing" else type(issue.get("input")).__name__
    return ToolErrorDetail(stage=stage, field_path=path, received=received,
                           expected_hint=hints.get(issue["type"], "按字段类型和范围重新填写"),
                           retryable=True, code=issue["type"])


def closed_schema(model):
    schema = model.model_json_schema()
    def clean(node):
        if isinstance(node, list):
            return [clean(n) for n in node]
        if not isinstance(node, dict):
            return node
        if node.keys() & {"oneOf", "$defs", "$ref", "unevaluatedProperties", "allOf"}:
            raise ValueError("不支持联合响应，须使用独立的小型封闭对象")
        if node.get("type") == "object" and (node is not schema or node.get("additionalProperties") is not False):
            raise ValueError("响应须为单层封闭对象")
        return {k: clean(v) for k,v in node.items() if k not in {"title", "default"}}
    if schema.get("type") != "object" or len(schema.get("properties", {})) > 8:
        raise ValueError("响应根类型或字段数不支持")
    return clean(schema)


@dataclass(frozen=True)
class NativeCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Reply:
    payload: BaseModel | None
    calls: tuple[NativeCall, ...] = ()


def _decode(text, path="$"):
    def unique(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("duplicate key")
        return obj
    def invalid(_):
        raise ValueError("non-finite")
    def finite(value):
        number = float(value)
        return number if isfinite(number) else invalid(value)
    try:
        if not isinstance(text, str):
            raise TypeError
        return json.loads(text, object_pairs_hook=unique, parse_constant=invalid, parse_float=finite)
    except (TypeError, ValueError, RecursionError):
        raise failure("json_decode",path,"需要一个完整且键名唯一的 JSON 对象") from None


def check_calls(raw, *, allowed, dependencies=None, completed=(), cap=1):
    """Validate the entire step before exposing any call for execution."""
    if not isinstance(raw, list) or len(raw) != 1 or cap != 1:
        raise failure("step_limit", "tool_calls", "每步仅允许一个动作")
    item = raw[0]
    if not isinstance(item, dict) or item.get("type") != "function" or not isinstance(item.get("function"), dict):
        raise failure("schema_validation", "tool_calls.0.function")
    key, fn = item.get("id"), item["function"]
    name = fn.get("name")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
        raise failure("schema_validation", "tool_calls.0.id", "使用唯一的非空调用编号")
    if not screen(key).allowed or private_payload(fn.get("arguments")):
        raise failure("privacy","tool_calls","调用标识或参数含受保护内容")
    if not isinstance(name, str) or name not in allowed:
        raise failure("permission", "tool_calls.0.function.name", "动作未授权")
    if set((dependencies or {}).get(name, ())) - set(completed):
        raise failure("dependency", "tool_calls.0.function.name", "先取得当前任务的前置回执")
    args = _decode(fn.get("arguments"), "tool_calls.0.function.arguments")
    if not isinstance(args, dict):
        raise failure("binding", "arguments", "参数须为 JSON 对象")
    if args.keys() & DENIED_ARGUMENTS:
        raise failure("permission", "arguments", "项目和权限由执行器绑定")
    return (NativeCall(key, name, args),)


def _check_contracts(catalog):
    def visit(node):
        if isinstance(node,list):
            for value in node:
                visit(value)
        if isinstance(node,dict):
            if node.keys() & {"oneOf","allOf","$defs","$ref","unevaluatedProperties"}:
                raise ValueError("工具不得使用未支持的联合结构或引用")
            if node.get("type")=="object" and node.get("additionalProperties") is not False:
                raise ValueError("原生工具参数必须封闭")
            for value in node.values():
                visit(value)
    for tool in catalog:
        contract = tool["function"]["parameters"]
        if tool.get("type")!="function" or contract.get("type")!="object":
            raise ValueError("工具须使用函数和根对象参数")
        visit(contract)


def _check_fields(call, catalog):
    contract = next(t["function"]["parameters"] for t in catalog if t["function"]["name"] == call.name)
    extra = set(call.arguments) - contract.get("properties", {}).keys()
    missing = set(contract.get("required", [])) - set(call.arguments)
    if extra and contract.get("additionalProperties") is False:
        raise failure("binding", sorted(extra)[0], "移除本动作未声明的字段")
    if missing:
        raise failure("binding", sorted(missing)[0], "请填写当前动作的必需字段")
    # Check the wire type even for direct protocol clients without a business binder.
    types = {"boolean": (bool,), "integer": (int,), "number": (int, float), "string": (str,),
             "object": (dict,), "array": (list,), "null": (type(None),)}
    for key, value in call.arguments.items():
        prop = contract["properties"][key]
        wire_type = prop.get("type")
        if isinstance(wire_type, str) and wire_type in types and type(value) not in types[wire_type]:
            raise failure("binding", key, f"请使用 {wire_type} 类型")
        if "enum" in prop and value not in prop["enum"]:
            raise failure("binding", key, "使用当前动作列出的枚举值")


def _repair_call(message, allowed, used):
    """Only replay a recognized, single call. Never replay private or invalid arguments."""
    raw = message.get("tool_calls") if isinstance(message, dict) else None
    if not isinstance(raw, list) or len(raw) != 1 or not isinstance(raw[0], dict):
        return None
    call = raw[0]
    key, fn = call.get("id"), call.get("function")
    if (message.get("role", "assistant") != "assistant" or call.get("type") != "function"
            or not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}",key)
            or key in used or not screen(key).allowed or not isinstance(fn,dict)
            or not isinstance(fn.get("name"), str) or fn["name"] not in allowed
            or message.get("reasoning_content") is not None and not isinstance(message["reasoning_content"], str)
            or private_payload(message.get("reasoning_content"))):
        return None
    # A rejected call is represented only by its name and ID. No guessed JSON is executed.
    return {"content":None,"reasoning_content":message.get("reasoning_content"),
            "tool_calls":[{"id":key,"type":"function","function":{"name":fn["name"],"arguments":"{}"}}]}


class UsageLedger(LLMUsageLedgerV5):
    """Retain the V5 reserve-before-request contract, pin purpose and quota on first open."""
    def __init__(self, path, limit, scope):
        path = isolated(path)
        if not re.fullmatch(r"(?:[A-Za-z0-9_-]+_)?usage_v5_4\.sqlite3", path.name):
            raise ValueError("V5.4 用量必须使用独立账本")
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if names and "v54_scope" not in names:
                raise ValueError("禁止复用外部账本")
            db.execute("CREATE TABLE IF NOT EXISTS v54_scope(id INTEGER PRIMARY KEY, scope TEXT, quota INTEGER)")
            db.execute("INSERT OR IGNORE INTO v54_scope VALUES(1,?,?)", (scope,limit))
            if db.execute("SELECT scope,quota FROM v54_scope WHERE id=1").fetchone() != (scope,limit):
                raise ValueError("账本用途或额度发生变化")
        super().__init__(path, max_calls=limit)
        with closing(sqlite3.connect(path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cols = {r[1] for r in db.execute("PRAGMA table_info(calls)")}
            for field, kind in (("cached_prompt_tokens","INTEGER"), ("cache_hit_ratio","REAL"), ("retry_chain_id","TEXT")):
                if field not in cols:
                    db.execute(f"ALTER TABLE calls ADD COLUMN {field} {kind}")

    def settle(self, seq, event):
        super().complete(seq, outcome=event["outcome"], latency_ms=event["e2e_ms"], usage=event)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("UPDATE calls SET cached_prompt_tokens=?,cache_hit_ratio=?,retry_chain_id=? WHERE seq=?",
                       (event["cached_prompt_tokens"],event["cache_hit_ratio"],event["retry_chain_id"],seq))


def _usage(raw):
    usage = raw if isinstance(raw, dict) else {}
    details = usage.get("prompt_tokens_details") or {}
    cache = usage.get("cached_prompt_tokens", usage.get("prompt_cache_hit_tokens",
                        details.get("cached_tokens") if isinstance(details, dict) else None))
    values = dict(prompt_tokens=usage.get("prompt_tokens"),completion_tokens=usage.get("completion_tokens"),
                  total_tokens=usage.get("total_tokens"),cached_prompt_tokens=cache)
    return {k:v if type(v) is int and 0<=v<2**62 else None for k,v in values.items()}


def select_mode(config, mode=None, profile=None):
    key = profile or ("qwen4_native" if mode=="native_tools" else mode) or config["default_profile"]
    selected = config["profiles"].get(key,{}).get("mode")
    if selected not in {"offline","native_tools","legacy_json"} or mode is not None and selected != mode:
        raise ValueError("模式或兼容配置不匹配")
    return selected


class ProtocolClientV5_4:
    def __init__(self, *, mode=None, profile=None, ledger_path=None, transport=None, recorder=None,
                 max_calls=None, scope="interactive", config=None, core_tools=(), skill_index=()):
        cfg = config or load_config()
        mode = select_mode(cfg,mode,profile)
        if mode != "offline" and (not isinstance(transport, httpx.MockTransport) or ledger_path is None):
            raise ValueError("仅允许隔离的 MockTransport 和专用账本")
        self.mode, self.transport = mode, transport
        _check_contracts(core_tools)
        if private_payload(core_tools) or private_payload(skill_index):
            raise failure("privacy","tools","工具目录不能包含受保护内容")
        self.prefix = core_prefix(core_tools, skill_index)
        self.profile = cfg["profiles"]["qwen4_native" if mode == "native_tools" else mode]
        self.repair_limit = min(1, cfg["max_repair_attempts"])
        self.cap = min(1, cfg["max_tool_calls_per_step"])
        self.recorder = recorder or Recorder()
        self.events = self.recorder.events
        quota = cfg["max_calls"] if max_calls is None else max_calls
        if type(quota) is not int or not 0 < quota <= cfg["max_calls"] <= 500:
            raise ValueError("调用额度超出 V5.4 配置")
        self.ledger = None if mode == "offline" else UsageLedger(ledger_path, quota, scope+"-"+mode)

    def _body(self, ctx, model, catalog, choice):
        messages = ctx.messages(prefix=self.prefix)
        contract = closed_schema(model)
        body = dict(model=self.profile["model"], messages=messages, max_tokens=self.profile["max_tokens"],
                    stream=False, temperature=0)
        if self.mode == "native_tools":
            body["response_format"] = {"type":"json_schema","json_schema":{
                "name": model.__name__, "strict": True, "schema": contract}}
            if catalog:
                body.update(tools=catalog, tool_choice=choice, parallel_tool_calls=False)
            if any(m["role"] == "assistant" for m in messages) and any(m["role"] == "user" for m in messages):
                body["chat_template_kwargs"] = {"preserve_reasoning": False}
        else:
            body["response_format"] = {"type":"json_object"}
            messages[0]["content"] += "\n<json_contract>"+encode(contract)+"</json_contract>"
            if catalog:
                messages[0]["content"] += "\n<actions>"+encode(catalog)+"</actions>"
            for msg in messages:
                msg.pop("reasoning_content", None)
        return body

    def request(self, ctx: ContextBuilder, model, *, tools=(), tool_choice="auto", bind=None,
                dependencies=None, completed=(), purpose="intent", offline=None, session_id="", turn_idx=0,
                validate_payload=None):
        if purpose not in STAGES:
            raise ValueError("未登记协议用途")
        if self.mode == "offline":
            if offline is None:
                raise ValueError("离线模式需要确定性决策")
            payload = model.model_validate(offline() if callable(offline) else offline)
            if validate_payload:
                validate_payload(payload)
            ctx.assistant({"content": payload.model_dump_json()})
            return Reply(payload)
        catalog = json.loads(encode(sorted(tools, key=lambda t:t["function"]["name"])))
        _check_contracts(catalog)
        if private_payload(catalog):
            raise failure("privacy","tools","工具目录不能包含受保护内容")
        allowed = {t["function"]["name"] for t in catalog}
        if len(allowed) != len(catalog):
            raise ValueError("重复工具名")
        if isinstance(tool_choice, dict):
            allowed &= {tool_choice["function"]["name"]}
        if tool_choice == "none":
            allowed = set()
        chain = uuid4().hex
        for attempt in range(self.repair_limit+1):
            if private_history(ctx):
                raise failure("privacy","history","当前上下文含受保护内容，请仅使用本地只读操作")
            if ctx.last_prompt_tokens:
                ctx.compact(ctx.last_prompt_tokens)
            body = self._body(ctx, model, catalog, tool_choice)
            seq = self.ledger.reserve(purpose, self.profile["model"], digest(session_id), turn_idx)
            start, usage, error, message = perf_counter(), {}, None, {}
            ttft_ms = None
            try:
                with httpx.Client(transport=self.transport, trust_env=False, follow_redirects=False) as conn:
                    resp = conn.post("https://mock.invalid/v1/chat/completions", json=body)
                    resp.raise_for_status()
                data = resp.json()
                # A non-streamed response has no observable client-side first-token boundary.
                # Only report explicitly instrumented timing. Never substitute round-trip time.
                if isinstance(data.get("timings"),dict):
                    ttft_ms = data["timings"].get("ttft_ms")
                usage = _usage(data.get("usage"))
                choice = data["choices"][0]
                if choice.get("finish_reason") == "length":
                    raise failure("finish_length", hint="请缩小问题或输出范围，不能拼补截断内容")
                if choice.get("finish_reason") not in ("stop","tool_calls"):
                    raise failure("finish_reason")
                message = choice["message"]
                if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
                    raise failure("schema_validation","message")
                for field in ("content","reasoning_content"):
                    value = message.get(field)
                    if private_payload(value):
                        raise failure("privacy",field,"敏感内容不得进入历史或修复请求")
                    if value is not None and not isinstance(value,str):
                        raise failure("schema_validation",field,"仅传字符串或空值")
                raw = message.get("tool_calls")
                if raw is not None and not isinstance(raw,list):
                    raise failure("schema_validation","tool_calls","需要工具调用数组")
                if raw:
                    if self.mode != "native_tools":
                        raise failure("permission")
                    calls = check_calls(raw, allowed=allowed, dependencies=dependencies, completed=completed, cap=self.cap)
                    if private_payload(calls[0].arguments) or private_payload(calls[0].id):
                        raise failure("privacy","arguments","敏感内容不得进入工具轨迹")
                    if calls[0].id in ctx.used_ids:
                        raise failure("duplicate_call", "tool_calls.0.id")
                    if bind:
                        bind(calls[0])
                    _check_fields(calls[0], catalog)
                    result = Reply(None, calls)
                else:
                    if (self.mode == "native_tools" and (tool_choice == "required" or isinstance(tool_choice, dict))
                            or choice.get("finish_reason") == "tool_calls"):
                        raise failure("schema_validation", "tool_calls", "需要一个已授权函数")
                    parsed = _decode(message.get("content"))
                    result = Reply(model.model_validate(parsed))
                    if validate_payload:
                        validate_payload(result.payload)
                    if model is LegacyAction:
                        legacy = result.payload
                        raw = [dict(id=uuid4().hex, type="function",
                                    function=dict(name=legacy.tool, arguments=legacy.arguments_json))]
                        calls = check_calls(raw, allowed=allowed, dependencies=dependencies, completed=completed)
                        if private_payload(calls[0].arguments):
                            raise failure("privacy","arguments")
                        if bind:
                            bind(calls[0])
                        _check_fields(calls[0], catalog)
                        message = dict(content=None, tool_calls=raw)
                        result = Reply(None, calls)
                ctx.assistant(message)
                return result
            except ValidationError as exc:
                error = ProtocolError(validation_detail(exc, "binding" if message.get("tool_calls") else "schema_validation"))
            except ProtocolError as exc:
                error = exc
            except (KeyError, IndexError, TypeError, ValueError, AttributeError, RuntimeError, OSError, httpx.HTTPError):
                error = failure("transport", hint="响应外壳或传输异常")
            except Exception:
                # Settle failed charges even when a test or an unexpected caller exception propagates.
                error = failure("transport")
                raise
            finally:
                stage = STAGE_MAP.get(error.detail.stage, "protocol_decode") if error else None
                event = self.recorder.record(purpose, outcome="failed" if error else "ok",
                        failure_substage=stage, failing_field_paths=[error.detail.field_path] if error else [],
                        prompt_snapshot_sha256=digest(body), tool_catalog_sha256=digest(catalog),
                        e2e_ms=(perf_counter()-start)*1000, retry_chain_id=chain,
                        stream=body["stream"], ttft_source="server_reported", ttft_ms=ttft_ms, **usage)
                self.ledger.settle(seq, event)
                ctx.last_prompt_tokens = event["prompt_tokens"] or 0
            d = error.detail
            if attempt >= self.repair_limit or d.stage not in REPAIRABLE or not d.retryable:
                raise error
            hint = d.expected_hint if screen(d.expected_hint).allowed and len(d.expected_hint) <= 100 else "请按字段契约更正"
            repair = dict(stage=d.stage, field_path=safe_path(d.field_path), expected_hint=hint)
            # Only report type names, never echo the rejected value or a raw exception.
            if d.received in {"未提供", "str", "int", "float", "dict", "list", "bool", "NoneType"}:
                repair["received"] = d.received
            if d.code and safe_path(d.code) != "$":
                repair["code"] = d.code
            if d.available_columns:
                repair["available_columns"] = sorted({c for c in d.available_columns
                                                      if safe_path(c) == c and c.casefold() not in PRIVATE_KEYS})
            if len(d.next_step) <= 100 and not private_payload(d.next_step):
                repair["next_step"] = d.next_step
            rejected = _repair_call(message, allowed, ctx.used_ids)
            if rejected:
                ctx.assistant(rejected)
                ctx.tool(rejected["tool_calls"][0]["id"], {"ok":False, "arguments_withheld":True, "repair":repair})
            else:
                ctx.carrier(repair=repair)

