"""S02. A planner can propose reads, never change the bound project or publish a result."""

from __future__ import annotations

from dataclasses import dataclass
import re
import sqlite3
from typing import Literal
from unicodedata import normalize

from ..agent_v5.orchestration_v5_4.privacy import private_payload
from ..agent_v5.orchestration_v5_5.private_qwen import InferenceError
from .qwen import READ_CONCEPT, make_model

__all__ = ["plan", "make_model"]


@dataclass(frozen=True)
class Intent:
    actions: tuple[str, ...]
    kind: Literal["fact", "forecast", "assessment", "steps"] = "fact"


class Clarify(ValueError):
    """Only controlled messages may be returned to the user."""


# Parse selectors against the confirmed snapshot, without trusting a model-supplied ID.
_STATION = re.compile(r"K(\d{1,6})(?:\+(\d{1,3}))?(?![\d.+])")
_SPAN = re.compile(_STATION.pattern + r"(?:至|到|[~–—-])" + _STATION.pattern)
_YEAR = re.compile(r"(?<![\dK])(?:19|20)\d{2}(?!\d)")
_LANE = re.compile(r"(?:第)?([一二三四五六七八九\d]+)(?:号)?车道")
_RELATIVE = {"今年": 0, "去年": 1, "前年": 2, "明年": -1}
_HISTORY = ("刚才", "上次", "上轮", "之前", "上一轮")
_SCOPE_ERROR = "请在当前项目中选择一个检测年份和一个明确的路段，或选择全部路段。"
_UNSUPPORTED = "当前只支持查询 PCI、追溯原表和查看已有成果或步骤。"


def _compact(text):
    return re.sub(r"(?<!\d)\s+|\s+(?!\d)", "", normalize("NFKC", text).upper())


def _station(text):
    return tuple((int(km), int(meters or 0)) for km, meters in _STATION.findall(text))


def _location(text, ctx):
    units = ctx["units"]
    selected = next((u for u in units if u["id"] == ctx["unit_id"]), None)
    if not selected and ctx["unit_id"] != "all":
        raise Clarify(_SCOPE_ERROR)
    aliases = {_compact(ctx[name]) for name in ("project_name", "route") if ctx.get(name)}
    if any(name and _compact(name) in text for name in ctx.get("other_projects", ())):
        raise Clarify("请先在工作台切换到目标项目。")
    for name in sorted(aliases, key=len, reverse=True):
        text = text.replace(name, "")
    # Unknown road or segment names must not fall back to the project in the selector.
    local = text.replace("当前项目", "").replace("本项目", "")
    if re.search(r"[GS]\d|高速|项目|[东西南北]段|[东西南北中]行", local):
        raise Clarify("请先在工作台确认项目和路段。")
    directions = [d for d in {u["direction"] for u in units} if d in text]
    if "方向" in text and not directions:
        raise Clarify(_SCOPE_ERROR)
    numerals = str.maketrans("一二三四五六七八九", "123456789")
    lane = [s.translate(numerals) for s in _LANE.findall(text)]
    station = _station(text)
    all_rows = any(t in text for t in ("全部", "所有", "全线", "全路段"))
    if all_rows and (directions or station or lane):
        raise Clarify(_SCOPE_ERROR)
    if "K" in text and (not _SPAN.search(text) or text.count("K") != 2):
        raise Clarify(_SCOPE_ERROR)
    if len(directions) > 1 or len(lane) > 1 or ("车道" in text and not lane):
        raise Clarify(_SCOPE_ERROR)
    if all_rows:
        return "all", True
    if not (directions or station or lane):
        return ctx["unit_id"], False
    if not station and not selected:
        raise Clarify(_SCOPE_ERROR)
    site = station or _station(selected["station"])
    matches = [
        u
        for u in units
        if _station(u["station"]) == site
        and (not directions or u["direction"] in directions)
        and (not lane or _compact(str(u["lane"])).removesuffix("车道").translate(numerals) in lane)
    ]
    if not directions and selected in matches:
        return selected["id"], True
    if len(matches) != 1:
        raise Clarify("请核对所选桩号、方向和车道，当前条件无法唯一定位路段。")
    return matches[0]["id"], True


def _scope(text, ctx):
    unit, changed = _location(text, ctx)
    years = {int(y) for y in _YEAR.findall(text)}
    years.update(ctx["as_of_year"] - offset for key, offset in _RELATIVE.items() if key in text)
    available = ctx.get("years", (ctx["as_of_year"] - 2, ctx["as_of_year"] - 1))
    year = next(iter(years), ctx["year"])
    # Do not silently collapse an unsupported threshold, date or year range into
    # the selected scalar. Only the named five-year historical view is exempt.
    remaining = _YEAR.sub("", _LANE.sub("", _SPAN.sub("", text)))
    if any(term in text for term in ("预测", "评估", "衰减")):
        remaining = re.sub(r"[五5]年", "", remaining)
    if (
        len(years) > 1
        or year not in available
        or re.search(r"\d|季度|半年|年(?:前|后|之[前后])|[零〇一二三四五六七八九十两]年", remaining)
    ):
        raise Clarify("请选择当前资料中一个可用的检测年份。")
    return unit, year, changed or bool(years)


def _intent(text, ctx, scoped):
    """The offline path handles the bounded read grammar and defers ambiguity."""
    if any(
        x in text
        for x in (
            "删除",
            "写入",
            "修改",
            "入库",
            "签发",
            "派工",
            "上传",
            "重算",
            "重新计算",
            "补算",
            "生成",
            "执行预测",
            "数据库",
        )
    ):
        raise Clarify(_UNSUPPORTED)
    if re.search(r"(?:PQI|RQI|RDI|SRI|PWI|PBI|PSSI|MQI)", text):
        raise Clarify("当前只接入了 PCI，请选择对应指标。")
    prior = any(x in text for x in ("查看", "展示", "已有", "上次", "刚才", "回看", "打开", "之前"))
    forecast = any(term in text for term in ("预测", "衰减", "未来", "今后", "后续"))
    if "评估" in text or forecast:
        if not prior or "未来" in text and "已有" not in text:
            raise Clarify("当前只能回看已保存的评估或预测，不能新做评估或预测。")
        return Intent(("F1",), "assessment" if "评估" in text else "forecast")
    source = any(x in text for x in ("原表", "原始出处", "来源", "出处", "原始记录", "哪一行"))
    steps = any(x in text for x in ("步骤", "操作", "做过什么", "做了什么", "工作过程"))
    pci = "PCI" in text or "损坏状况指数" in text
    # A historical qualifier belongs to its own clause. In a composite request
    # "刚才做过哪些操作" must not turn a preceding new PCI read into a replay.
    prior_kind = ctx.get("target_kind")
    if (
        not pci
        and not source
        and not steps
        and prior_kind in ("forecast", "assessment")
        and ("结果" in text or "成果" in text or text.endswith(("所有路段", "全部路段", "全线")))
    ):
        return Intent(("F1",), prior_kind)
    historical_pci = any(
        any(key in clause for key in _HISTORY) and ("PCI" in clause or "损坏状况指数" in clause)
        for clause in re.split(r"[?。!,;]", text)
    )
    if historical_pci:
        if source:
            return Intent(("B4", "F1") if steps else ("B4",))
        return Intent(("F1",), "steps" if steps else "fact")
    if prior and "结果" in text and not source and not steps:
        return Intent(("F1",))
    continuation = (
        scoped
        and ctx["has_fact"]
        and not source
        and not steps
        and text.endswith(("呢", "呢?", "路段", "路段?", "上行", "下行", "年", "年?"))
    )
    if pci or continuation:
        return Intent(("B1",) + (("B4",) if source else ()) + (("F1",) if steps else ()))
    if source:
        return Intent(("B4", "F1") if steps else ("B4",))
    if steps:
        return Intent(("F1",), "steps")
    if "结果" in text or "成果" in text:
        return Intent(("F1",))
    if READ_CONCEPT.search(text):
        return None  # A genuine choice among the permitted tools requires the model.
    raise Clarify(_UNSUPPORTED)


def _result(intent=None, *, unit_id=None, year=None, clarification="", error="", origin="local", calls=0):
    return dict(
        actions=list(intent.actions) if intent else [],
        kind=intent.kind if intent else "fact",
        unit_id=unit_id,
        year=year,
        clarification=clarification,
        error=error,
        origin=origin,
        calls=calls,
    )


def prepare(question: str, *, context: dict, allowed: tuple[str, ...]) -> dict:
    """Bind the local selectors before the first durable event. No model or data reads."""
    if private_payload(question):
        return _result(clarification="请只描述查询目标，不要粘贴原表、个人资料或凭据。", error="privacy")
    text = _compact(question)
    try:
        unit, year, scoped = _scope(text, context)
    except Clarify as err:
        return _result(clarification=str(err), error="scope")
    try:
        intent = _intent(text, context, scoped)
    except Clarify as err:
        return _result(clarification=str(err), error="unsupported")
    # A reference to previously reported values cannot authorize a fresh fact read.
    historical = intent.actions[0] != "B1" if intent else any(term in text for term in _HISTORY)
    if historical:
        allowed = tuple(code for code in allowed if code != "B1")
    same_archive = intent and intent.kind in ("assessment", "forecast") and year == context["year"]
    if historical and scoped and not same_archive and (unit, year) != (context["unit_id"], context["year"]):
        return _result(clarification="原成果与指定范围不同，请先查询指定路段和年份的 PCI。", error="scope")
    if not set(allowed).intersection(("B1", "B4", "F1")) or (
        intent and not set(intent.actions) <= set(allowed)
    ):
        return _result(clarification="当前权限不包含所需操作，请检查项目和授权范围。", error="denied")
    bound = dict(unit_id=unit, year=year)
    if intent and intent.actions[0] != "B1":
        return _result(intent, **bound)
    clarification = "" if intent else "请说明要查 PCI、找原表，还是看上次的成果或步骤。"
    prepared = _result(intent, **bound, clarification=clarification, error="" if intent else "unsupported")
    prepared["catalog"] = list(allowed)
    return prepared


def resolve(question, prepared, *, context, allowed, model):
    """Apply a model proposal only inside the original and still authorized catalogue."""
    local = prepared.copy()
    choices = tuple(tool for tool in local.pop("catalog", ()) if tool in allowed)
    if model is None or not choices:
        return local
    trace = {"model_calls": 0, "reasoning_tokens": None}
    try:
        required = (tuple(local["actions"]), local["kind"]) if local["actions"] else None
        tools, kind = model.choose(_compact(question), context, choices, required, trace)
        if (required and required != (tools, kind)) or not set(tools).issubset(choices):
            raise InferenceError("invalid")
        return _result(
            Intent(tools, kind),
            origin="qwen",
            calls=trace["model_calls"],
            unit_id=local["unit_id"],
            year=local["year"],
        )
    except (InferenceError, OSError, sqlite3.Error) as exc:
        fault = str(exc)
        if fault not in {"quota", "privacy", "transport", "invalid", "unavailable"}:
            fault = "unavailable"
        return local | dict(origin="fallback", calls=trace["model_calls"], error=fault)


def plan(question: str, *, context: dict, allowed: tuple[str, ...], model=None) -> dict:
    """Return the authorized ordered business actions. Never execute them here."""
    local = prepare(question, context=context, allowed=allowed)
    return resolve(question, local, context=context, allowed=allowed, model=model)
