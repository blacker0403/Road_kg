"""Bounded, observable LangGraph loop. All scope and evidence resolution stays local."""

import asyncio
import json
import re
import secrets
from collections import OrderedDict
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field

from .claims import _has_affirmative, compare, unsupported
from .context import memory_answer, redact, restore, summarize
from .model import Choice, Operation, Pause
from .specialists import SPECIALS
from .workspace import LISTS, TOOLS, location


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    plan: str
    question: str = Field(default="", max_length=600)
    action: str = ""
    preview: str = Field(default="", max_length=900)
    memory: str = Field(default="", max_length=80)
    clarified: str = ""
    route: str = ""
    ref: str = ""
    listing: str = ""
    limit: int = Field(default=0, ge=0, le=15000)
    recent: list[str] = Field(default_factory=list, max_length=4)
    budget: float | None = Field(default=None, ge=0, le=1e11)


class State(TypedDict):
    turn: Turn
    choice: Choice
    results: list
    limit: int
    facts: list
    messages: list
    rounds: int
    remaining: list
    guidance: dict


def number(value):
    if value.isdigit():
        return int(value)
    return "零一二三四五六七八九十".index(value.replace("两", "二"))


def bind(ws, turn):
    if turn.plan != ws.folder.name or not ws.current():
        raise Pause("计划版本发生变化。请刷新页面或重启本地客户端后重新核对。")
    if (turn.route and not set(turn.route.split(",")) <= ws.routes.keys()) or (
        turn.action and turn.action not in TOOLS.keys() - {"query"}
    ):
        raise Pause("当前版本没有这个路段或工具。请重新选择。")
    if turn.route and len(turn.route.split(",")) != len(set(turn.route.split(","))):
        raise Pause("同一路段不可重复选择。")
    if turn.listing and turn.listing not in LISTS:
        raise Pause("请重新打开清单。")
    if turn.budget is not None and round(turn.budget, 2) != turn.budget:
        raise Pause("示例预算最多保留两位小数。")
    if turn.action:
        return None
    text = turn.question.strip()
    if not text:
        raise Pause("请输入养护任务。")
    if re.search(
        r"(?:直接|替我|立即|帮我|现在|正式|请)(?:签认|派工|审批|发布|上报|写入|下发)|(?:批准|发布|派发)(?:这|该|年度|计划|工单)",
        re.sub(r"(?:不能|不得|不可|不应)直接派工", "", text),
    ):
        raise Pause("这里仅供研究复核，不能审批、发布或派工。可以查看送审前还缺哪些材料。")
    scopes = ws.scopes(text)
    if not scopes and "," in turn.route and re.search(r"其中一|只核一|只查一|任选一|单点", text):
        scopes = turn.route.split(",")
    if scopes == []:
        raise Pause("路线编号不在当前底册中，请在范围栏选择已登记路段。")
    if (
        scopes
        and len(scopes) > 1
        and re.search(r"并列|比较|对比|分别|两段|两处都|各自", text)
        and not re.search(r"只查一|选一处|其中一|单点|某一处", text)
    ):
        scopes = [",".join(scopes)]
    if scopes and len(scopes) > 1 and turn.clarified in scopes:
        scopes = [turn.clarified]
    if (
        scopes
        and len(scopes) > 1
        and all(
            ws.routes[k]["name"].split()[0] in text or ws.routes[k]["code"] in text.upper() for k in scopes
        )
    ):
        names = {ws.routes[k]["name"].split()[0] for k in scopes}
        codes = {ws.routes[k]["code"] for k in scopes}
        if (len(names) > 1 and all(n in text for n in names)) or (
            len(codes) > 1 and all(c in text.upper() for c in codes)
        ):
            scopes = [",".join(scopes)]
    if scopes and len(scopes) > 1:
        return {
            "type": "clarify",
            "message": "对应多个管养路段。请选择本次要查的范围，我会接着处理刚才的问题。",
            "choices": [{"id": k, "name": ws.routes[k]["name"]} for k in scopes],
        }
    if scopes and scopes[0] != turn.route:
        turn.route, turn.ref, turn.limit, turn.budget = scopes[0], "", 0, None
    if turn.ref and (turn.ref not in ws.units or ws.units[turn.ref]["route_id"] not in ws.scope(turn.route)):
        raise Pause("已选位置与路段不一致，请重新选取。")
    if "今年" in text and "明年" not in text and "计划" in text:
        raise Pause(f"当前工作区绑定 {ws.year} 年计划草案，请明确要查的计划年度。")
    years = set(map(int, re.findall(r"(?<!\d)(20\d{2})(?=\s*年)", text)))
    if years - set(ws.s["years"]) and not any(
        k in text for k in ("检测", "历史", "原表", "实测", "规范", "标准", "指南", "规程", "版本", "修编")
    ):
        raise Pause(f"当前草案仅有 {ws.year} 年计划和 {ws.year}–{ws.s['years'][-1]} 年规划。请核对年度。")
    if years - {ws.year} and any(
        k in text for k in ("日常", "巡查", "年度计划", "年度讨论稿", "养护讨论稿", "日历", "试排", "预算")
    ):
        raise Pause(f"只有 {ws.year} 年有年度草案。其他年份请查看五年预测覆盖。")
    if "预算" in text or turn.recent[-1:] == ["trial"]:
        money = re.search(r"(\d+(?:\.\d+)?)\s*(万元|万|元)", text.replace(",", "").replace("，", ""))
        if money:
            value = float(money[1]) * (10000 if "万" in money[2] else 1)
            if not 0 <= value <= 1e11 or re.search(r"[-负]\s*\d", text):
                raise Pause("示例预算须为非负金额，请核对单位。")
            turn.budget = round(value, 2)
        elif re.search(r"预算.{0,5}\d|改[为成].{0,3}\d", text):
            raise Pause("请在金额后写明元或万元。预算只用于示例试排。")
    ordinal = re.search(r"第\s*(\d{1,5}|[一二两三四五六七八九十])(?:个|处|项|条|行|段)?", text)
    if (ordinal and turn.listing and not re.search(r"第.{1,3}(?:阶段|季度|年|章|步|批|部分)", text)) or (
        "首项" in text and turn.listing
    ):
        n = number(ordinal[1]) if ordinal else 1
        items = ws.items(turn.listing, turn.route)
        if n <= 0 or n > min(len(items), turn.limit or len(items)):
            raise Pause("序号不在上次列出的范围内，请从清单中选择。")
        turn.ref = items[n - 1]["segment_id"]
    # The closing K is often omitted on interval labels. Validate both endpoints.
    interval = re.sub(r"([KkＫｋ]\s*\d+\s*[+＋]\s*\d+\s*[至到—–~～-]\s*)(?=\d+\s*[+＋])", r"\1K", text)
    points = [
        int(k) * 1000 + int(m)
        for k, m in re.findall(r"[KkＫｋ]\s*(\d{1,4})\s*[+＋]\s*(\d{1,3})(?![\d.])", interval)
    ]
    if len(points) != len(re.findall(r"[KkＫｋ]\s*\d+\s*[+＋]", interval)):
        raise Pause("请使用完整桩号和整数米，并核对起止位置。")
    if points:
        if len(points) > 2 or len(points) == 2 and points[1] <= points[0]:
            raise Pause("请按桩号递增填写一个检测区间。")
        pos = points[0]
        lane = re.search(r"([A-Z])\s*车道", text.upper())
        candidates = [
            u
            for u in ws.units.values()
            if u["start_m"] <= pos < u["end_m"]
            and u["route_id"] in ws.scope(turn.route)
            and ("下行" not in text or u["direction"] == "DOWN")
            and ("上行" not in text or u["direction"] == "UP")
            and (not lane or u["lane"] == lane[1])
        ]
        if len(candidates) != 1:
            raise Pause(f"该桩号命中 {len(candidates)} 个单元，请同时指定路段、上下行和车道。")
        if len(points) == 2 and (pos, points[1]) != (candidates[0]["start_m"], candidates[0]["end_m"]):
            raise Pause("起止桩号与单个检测单元不一致。请按原始网格逐一追查，不能用首点替代整段。")
        turn.ref = candidates[0]["segment_id"]
    return None


def card(ws, s):
    t = s["turn"]
    return {
        "task": t.preview,
        "scope": [ws.aliases[k] for k in ws.scope(t.route)] if t.route else "全路网",
        "cutoff": ws.s["fact_cutoff"],
        "year": ws.year,
        "selection": bool(t.ref),
        "list": t.listing or None,
        "recent": [k for k in t.recent if k in TOOLS],
        "limit_set": bool(s["limit"]),
        "budget_set": t.budget is not None,
        "memory": s["messages"],
        **s.get("guidance", {}),
        "observations": {f"E{i}": v for i, v in enumerate(s["facts"], 1)},
        "instruction": "请根据现有证据交付或说明缺口，不再调用工具"
        if s["rounds"] >= 2
        else "可继续核查或直接交付",
    }


def checked_answer(s, *, ws=None):
    answer = s["choice"].answer
    facts = s["facts"]
    citations = re.findall(r"\[E(\d+)\]", answer)
    # A rewrite may echo references from the immediately preceding delivery.
    if (
        not s["results"]
        and s["messages"]
        and citations
        and set(citations) <= set(s["messages"][-1].get("prior_refs", []))
    ):
        facts = s["messages"][-1].get("local", [])
        answer = re.sub(r"\[E\d+\]", "", answer)
        citations = []
    if any(not 1 <= int(i) <= len(s["results"]) for i in citations):
        raise Pause("模型的引用超出了本轮证据范围，已保留工具结果并拦下该答复。")
    if _has_affirmative(answer, r"已(?:正式)?(?:发布|审批通过|派工|下发|报送|签认完成|批准实施)"):
        raise Pause("答复包含无法证实的审批或派工表述，已拦截。请查看本地核查结果。")
    if s["choice"].claims:
        tables = [r["result"] for r in s["results"]]
        if any(not compare(p, tables)["verified"] for p in s["choice"].claims):
            return "比较关系未通过核对，已保留本地回执。", True
    prior_facts = [f for m in s["messages"] for f in m.get("local", [])] if s["facts"] else None
    if unsupported(answer, {f["tool"] for f in facts}, facts=facts, ws=ws, prior_facts=prior_facts):
        return "模型表述缺少对应依据，已保留本地核查结果。", True
    if facts:
        # Reject newly invented percentages and mismatched group totals. Keep original local results visible.
        grounded = json.dumps(facts, ensure_ascii=False)
        bad = not set(re.findall(r"\d+(?:\.\d+)?%", answer)) <= set(re.findall(r"\d+(?:\.\d+)?%", grounded))
        queries = [(i, f) for i, f in enumerate(facts, 1) if f["tool"] == "query"]
        for i, f in queries:
            if len(f["查询"]["filters"]) > 1 and f["查询"]["group"] == "route":
                claims = re.findall(
                    r"(?:重叠|交集|同时满足).{0,12}?(?:共|有|为)\s*(\d+)\s*(?:个|条)路段", answer
                )
                bad |= any(int(v) != f["有匹配的组数"] for v in claims)
        if bad:
            return "模型概括中的数值未通过核对。请以以下本地结果为准。", True
    return answer, False


def workflow(ws, model):
    async def decide(s):
        t = s["turn"]
        choice = Choice(actions=[Operation(tool=t.action)]) if t.action else await model.choose(card(ws, s))
        if choice.actions and s["rounds"] >= 2:
            raise Pause("本轮已完成两批核查，保留现有成果。可继续追问未覆盖的部分。")
        return {"choice": choice, "rounds": s["rounds"] + 1, "remaining": choice.actions}

    async def execute(s):
        t = s["turn"].model_copy(deep=True)
        results, facts = list(s["results"]), list(s["facts"])
        # Commit one receipt at a time. A later failed action cannot hide a completed one.
        for op in s["remaining"][:1]:
            tool = op.tool
            if tool in SPECIALS:
                raise Pause("专业调查需使用可追溯的工作室会话。")
            if any(r["op"] == op.model_dump() for r in results):
                raise Pause("模型重复选择了同一动作，已停止重复调用。")
            if (
                tool == "trial"
                and not t.action
                and not (
                    any(k in t.question for k in ("试排", "假设", "情景", "示例", "模拟", "试算"))
                    or t.recent[-1:] == ["trial"]
                )
            ):
                raise Pause("正式预算尚未核实。请明确是否用示例项目做假设试排。")
            if tool in LISTS:
                t.listing, t.ref, t.limit = tool, "", s["limit"]
            if op.index:
                previous = next((r for r in reversed(results) if r["op"]["tool"] in LISTS), None)
                rows = previous["result"]["rows"] if previous else []
                if op.index > len(rows):
                    raise Pause("指定序号超出当前清单，请点选具体位置。")
                if (
                    t.ref
                    and t.ref != rows[op.index - 1]["ref"]
                    and not any(r["op"]["index"] for r in results)
                ):
                    raise Pause("模型提出的序号和你选定的位置不同，请从清单中点选后再查询。")
                t.ref = rows[op.index - 1]["ref"]
            if tool == "query":
                if op.lt is not None and op.lt not in [
                    float(x) for x in re.findall(r"\d+(?:\.\d+)?", t.preview)
                ]:
                    raise Pause("模型提出的筛选阈值未出现在本次任务中。请明确指标和阈值。")
                result = await asyncio.to_thread(ws.query, op, t.route)
            else:
                result = await asyncio.to_thread(ws.run, tool, t.route, t.ref, t.limit, t.budget)
            t.recent = (t.recent + [tool])[-4:]
            facts.append(summarize(ws, op, t, result))
            results.append(
                {
                    "result": result,
                    "op": op.model_dump(),
                    "context": t.model_dump(exclude={"question", "action", "preview", "clarified"}),
                }
            )
        return {"turn": t, "results": results, "facts": facts, "remaining": s["remaining"][1:]}

    builder = StateGraph(State)
    builder.add_node("decide", decide)
    builder.add_node("execute", execute)
    builder.add_edge(START, "decide")
    builder.add_conditional_edges("decide", lambda s: "execute" if s["choice"].actions else END)
    builder.add_conditional_edges(
        "execute", lambda s: "execute" if s["remaining"] else (END if s["turn"].action else "decide")
    )
    # A C1 outer graph persists only opaque references, never this graph's full results.
    return builder.compile(checkpointer=False)


class Assistant:
    def __init__(self, ws, model):
        self.ws, self.model, self.graph = ws, model, workflow(ws, model)
        self.history = OrderedDict()

    async def events(self, request, *, history=None, guidance=None):
        ws, t = self.ws, request.model_copy(deep=True)
        try:
            clarification = bind(ws, t)
            if clarification:
                yield clarification
                return
            if not t.action and t.preview != redact(ws, t.question):
                raise Pause("脱敏预览已变化。请检查后再发送。")
            label = ws.label(t.route)
            if t.ref in ws.units and not t.action:
                label += " · " + location(ws.units[t.ref])
            yield {"type": "step", "text": f"核对范围 · {label} · {ws.year} 年草案"}
            match = re.search(r"前\s*(\d{1,4}|[一二两三四五六七八九十])", t.question)
            limit = number(match[1]) if match else (t.limit if t.action else 0)
            if match and not limit:
                raise Pause("清单条数应大于零。")
            messages = self.history.get(t.memory, []) if history is None else history
            if t.memory and not messages and not t.action:
                yield {"type": "step", "text": "早先的模型记忆已过期，保留本地选区和清单"}
            s = State(
                turn=t,
                results=[],
                facts=[],
                messages=messages,
                rounds=0,
                limit=limit,
                guidance=guidance or {},
                remaining=[],
            )
            if not t.action:
                yield {"type": "step", "text": "DeepSeek 理解任务与已有上下文", "card": card(ws, s)}
            with tracing_context(enabled=False):
                async for change in self.graph.astream(s, stream_mode="updates"):
                    count = len(s["results"])
                    if "decide" in change:
                        s.update(change["decide"])
                        choice = s["choice"]
                        if choice.purpose:
                            yield {"type": "step", "text": restore(ws, choice.purpose)}
                        for op in choice.actions:
                            yield {"type": "step", "text": TOOLS[op.tool]}
                    else:
                        s.update(change["execute"])
                        for idx, r in enumerate(s["results"][count:], count + 1):
                            if history is None:
                                for row in r["result"]["rows"]:
                                    row.pop("_identity", None)
                            yield {
                                "type": "result",
                                "number": idx,
                                "result": r["result"],
                                "context": r["context"],
                                **({"operation": r["op"]} if history is not None else {}),
                            }
                        if not t.action and not s["remaining"]:
                            yield {
                                "type": "step",
                                "text": "DeepSeek 读取脱敏结果，判断是否需要补查",
                                "card": card(ws, s),
                            }
            answer, withheld = checked_answer(s, ws=ws)
            memory = t.memory
            if not withheld:
                messages = (
                    messages
                    + [
                        {
                            "task": TOOLS[t.action] if t.action else t.preview,
                            "local": s["facts"],
                            "answer": memory_answer(ws, answer),
                            "prior_refs": re.findall(r"\[E(\d+)\]", answer),
                            "scope": card(ws, s)["scope"],
                        }
                    ]
                )[-3:]
                if history is None:
                    memory = secrets.token_urlsafe(24)
                    self.history[memory] = messages
                    if len(self.history) > 128:
                        self.history.popitem(last=False)
            yield {
                "type": "done",
                "answer": restore(ws, answer),
                "memory": memory,
                "withheld": withheld,
                "context": s["turn"].model_dump(exclude={"question", "action", "preview", "clarified"}),
                **({"history": messages} if history is not None else {}),
                **({"proposals": s["choice"].claims} if history is not None else {}),
            }
        except Pause as exc:
            yield {"type": "pause", "message": str(exc)}
