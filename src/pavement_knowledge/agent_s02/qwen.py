"""One native tool proposal per S02 turn, charged to the existing interactive quota."""

from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from ..agent_v5.orchestration_v5_4.preflight import isolated
from ..agent_v5.orchestration_v5_4.privacy import private_payload
from ..agent_v5.orchestration_v5_5.private_qwen import Endpoint, InferenceError, MODEL, PrivateQwen, _unique


_SYSTEM = """你是沥青路面养护只读工作台的工具选择器。只调用一个适合当前委托的函数，不输出正文。
项目、方向、区间、车道和年份在本机已绑定。只判断本次索要的内容，不能更改范围或写入。
同时询问 PCI 数值、原表和操作记录时选 query_pci，两个 include 参数均为 true。
只查数值时两个参数均为 false。只追查已有数值的出处才选 trace_source。
只看刚才的检测值或工作步骤选 open_verified，对应 kind 分别是 fact 或 steps。"""

# Only public business terms survive. No raw spans, asset labels, identifiers, or
# rows can be carried into the on-premise prompt by an unrecognized phrase.
READ_CONCEPT = re.compile(r"破损|损坏|评分|分值|检测值|观测值|读数|数值|分数|凭据|证据|工作记录")
_TERMS = re.compile(
    READ_CONCEPT.pattern + r"|PCI|路面|状况|指数|检测|观测|成绩|"
    r"原表|原始|出处|依据|来源|哪一行|步骤|操作|过程|工作|记录|做过|做了|"
    r"结果|成果|上次|刚才|之前|已有|历史|上轮|上一轮|评估|预测|为什么|"
    r"去年|前年|今年|本段|这段|那段|所有|全部|当前|查看|查|打开|回看|"
    r"多少|什么|哪些|在哪|哪里|哪来|是什么|怎么|给个数|抄出来|看|从|的|是|和|呢|请|[?,。？、]"
)
_SCOPE = "v55-local-workbench"
_LEDGER = "v55-workbench-qwen.sqlite3"


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _catalog(allowed, has_fact, has_history):
    def optional(tool):
        return {"type": "boolean"} if tool in allowed else {"type": "boolean", "enum": [False]}

    tools = {}

    def add(name, description, **fields):
        schema = dict(type="object", additionalProperties=False, properties=fields, required=list(fields))
        tools[name] = dict(
            type="function", function=dict(name=name, description=description, parameters=schema, strict=True)
        )

    if "B1" in allowed:
        add(
            "query_pci",
            "查询检测 PCI 原值或总体均值。附带要原表时 include_source=true，要操作步骤时 include_steps=true。",
            include_source=optional("B4"),
            include_steps=optional("F1"),
        )
    if "B4" in allowed and has_fact:
        add("trace_source", "只打开上一份已核验实测成果的原表依据。")
    if "F1" in allowed and has_history:
        add(
            "open_verified",
            "打开已有实测成果、评估、预测或工作步骤，不进行新计算。",
            kind=dict(type="string", enum=["fact", "assessment", "forecast", "steps"]),
        )
    return tools


def _parse(message, tools, required):
    """Native JSON Schema is a hint to the server. Enforce it again on receipt."""
    calls = message.get("tool_calls")
    if (
        message.get("role") != "assistant"
        or str(message.get("content") or "").strip()
        or not isinstance(calls, list)
        or len(calls) != 1
    ):
        raise InferenceError("invalid")
    (item,) = calls
    fn = item["function"]
    name = fn["name"]
    if item["type"] != "function" or name not in tools:
        raise InferenceError("invalid")
    args = json.loads(fn["arguments"], object_pairs_hook=_unique)
    fields = tools[name]["function"]["parameters"]["properties"]
    if not isinstance(args, dict) or args.keys() != fields.keys():
        raise InferenceError("invalid")
    for key, spec in fields.items():
        expected = bool if spec["type"] == "boolean" else str
        if type(args[key]) is not expected or ("enum" in spec and args[key] not in spec["enum"]):
            raise InferenceError("invalid")
    if name == "query_pci":
        actions = (
            ("B1",) + (("B4",) if args["include_source"] else ()) + (("F1",) if args["include_steps"] else ())
        )
    else:
        actions = ("B4",) if name == "trace_source" else ("F1",)
    proposed = (actions, args.get("kind", "fact"))
    if required and proposed != required:
        raise InferenceError("invalid")
    return proposed


class _ReadPlanner(PrivateQwen):
    def choose(self, text, context, allowed, required, trace):
        tags = "".join(_TERMS.findall(text))
        if not tags or len(tags) > 512 or private_payload(tags):
            raise InferenceError("privacy")
        tools = _catalog(allowed, context["has_fact"], context["has_history"])
        if not tools:
            raise InferenceError("unavailable")
        wire = dict(
            model=MODEL,
            stream=False,
            temperature=0,
            max_tokens=1536,
            reasoning_effort="medium",
            thinking={"type": "enabled"},
            chat_template_kwargs={"preserve_reasoning": False},
            tools=list(tools.values()),
            tool_choice="required",
            parallel_tool_calls=False,
            messages=[
                dict(role="system", content=_SYSTEM),
                dict(role="user", content=_json({"本轮委托要点": tags})),
            ],
        )
        sid = sha256(str(context.get("session_id", "")).encode()).hexdigest()
        turn = context.get("turn_idx", 1)
        return self._send(
            _json(wire).encode(), sid, turn, "tool_calls", lambda msg: _parse(msg, tools, required), trace
        )


def make_model(ledger: Path, *, endpoint: Endpoint | None = None):
    """Attach to an established trial; never provision a fresh quota or a research ledger."""
    path = isolated(ledger)
    if path.name != _LEDGER or not path.is_file():
        raise ValueError("请指定已有的 V5.5 工作台试用账本。")
    for suffix in ("-wal", "-shm", "-journal"):
        isolated(path.with_name(path.name + suffix))
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            budget = db.execute("SELECT scope,cap FROM budget WHERE id=1").fetchone()
            db.execute("SELECT seq,outcome FROM calls LIMIT 0")
    except sqlite3.Error:
        raise ValueError("无法核对原试用账本。") from None
    if budget != (_SCOPE, 500):
        raise ValueError("账本用途或限额与已有试用不符。")
    return _ReadPlanner(path, endpoint or Endpoint.load(surge=True), max_calls=500, scope=_SCOPE)
