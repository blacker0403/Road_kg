"""Bind a submitted turn to its actual table, scope and redacted short-term memory."""

import asyncio
import json
import re

from .claims import binding, brief, describe_row
from .context import redact, summarize
from .conversation import Turn, bind
from .evidence import reorder
from .model import DeepSeek, Operation, Pause, available
from .orchestration import Controller, wants_draft
from .scenarios import build_scenario, parse_changes, render_scenario
from .specialists import SPECIALS
from .specialists.delivery import select_draft, sheet_row
from .specialists.runtime import local_review
from .task_state import (
    STYLES,
    TaskTurn,
    digest,
    from_page,
    make_artifact,
    ordinal,
    style_command,
    uid,
)
from .workspace import TOOLS, report

URGENT_NOTICE = (
    "请立即联系现场责任人和管养单位值班人员，说明位置、方向、车道和现场情况，按现场应急流程处置。"
    "请勿在行车道停留取证。本系统未派工，也没有代为通知。"
)
HISTORY_NOTICE = (
    "当前资料缺少逐条可核的实际入档时间，无法确认当时已知的证据，已停止严格历史还原。"
    "可另做回顾解释，或先预检带入档凭据的材料。"
)


def urgent(text):
    """Do not turn a retrospective record into an active incident."""
    present = r"现在|正在|刚刚|刚发现|刚才|当前|眼下|今天|现正|紧急|现场发现|立即"
    hazard = r"(?:坑槽|塌陷|滑坡|垮塌|大坑|落石|积水|中断|避让|险情|紧急隐患|事故|危及|危险|威胁通行)"
    resolved = r"已(?:经)?(?:消除|修复|处治|解除|排除)"
    for sentence in re.split(r"[。！？\n]|但|不过|然而", text):
        if re.search(r"演练|举例|假设|如果|假如|模拟", sentence):
            continue
        clauses = re.split(r"[，,；;]", sentence)
        for i, clause in enumerate(clauses):
            if re.search(rf"历史|当时|往年|曾经|不是现|{resolved}", clause):
                continue
            if i + 1 < len(clauses) and re.fullmatch(rf"\s*{resolved}\s*", clauses[i + 1]):
                continue
            # Negating the hazard differs from reporting that it has not been fixed.
            clause = re.sub(
                rf"(?:未|没有|并无)(?:发现|出现|发生|看到)?(?:路面)?有?(?:任何|明显|交通)?{hazard}", "", clause
            )
            if re.search(present, clause) and re.search(hazard, clause):
                return True
    return False


def strict_history(text):
    text = re.sub(r"不(?:要|用|需|必)?(?:按|做|进行)?(?:严格历史(?:还原)?|严格回测|还原当时)", "", text)
    return bool(re.search(r"严格历史|严格回测|还原当时|只用当时|当时可见|当时已知|当年已知", text))


def local_query(text):
    """The workspace's intersection example remains runnable without a remote allowance."""
    if (
        re.search(r"安全(?:线索|复核|筛查)", text)
        and re.search(r"预防(?:性?养护)?候选", text)
        and re.search(r"交集|重叠|同时满足", text)
        and not re.search(r"车道|方向|试排|预算|阈值|小于|大于|[<>]", text)
    ):
        return Operation(
            tool="query",
            filters=["safety", "projects"],
            group="route",
            sort="count" if "数量" in text and "占比" not in text else "ratio",
        )


def sort_change(text):
    match = re.fullmatch(
        r"(?:请|把)?(?:将|对)?(?:这张表|当前表|此表|原表|刚才的表)?(?:重新|改为|改成|改|再|换成)?按(数量|占比)(?:从高到低|降序)?(?:重新|再)?(?:排序|排列|排一次|排|重排)?[。！]?",
        text,
    )
    if match:
        return "count" if match[1] == "数量" else "ratio"


def formatted(text, style):
    ref = re.search(r"(?:\[E\d+\])+$", text)
    if ref:
        return formatted(text[: ref.start()], style) + ref[0]
    sentences = [v.strip() for v in text.split("。") if v.strip()]
    if style == "checklist":
        return "\n".join("• " + s + "。" for s in sentences)
    if style == "two_sentences" and len(sentences) > 2:
        return sentences[0] + "。" + "，".join(sentences[1:]) + "。"
    return text


class Execution:
    def __init__(self, runtime, row):
        self.runtime, self.store, self.ws = runtime, runtime.store, runtime.store.ws
        self.key, self.rev = row["task_id"], row["revision"]
        self.cmd = TaskTurn.model_validate_json(row["command"])
        self.reply = json.loads(row["response"] or "{}")
        self.context, self.history = json.loads(row["context"]), json.loads(row["memory"])
        self.receipts, self.calls = [], 0
        self.tables = []
        self.style = None

    def emit(self, event, state="running", artifact=None):
        self.store.emit(
            self.key,
            self.rev,
            event,
            state=state,
            context=self.context,
            memory=self.history,
            artifact=artifact,
        )

    def clarify(self, kind, message, choices):
        self.emit(
            {"type": "clarify", "kind": kind, "question_id": uid(), "message": message, "choices": choices},
            "waiting_input",
        )

    async def choose(self, card):
        """Called by the existing agent loop. Ordering here prevents replaying an uncertain call."""
        model = self.runtime.model
        self.calls += 1
        args = self.key, self.rev, self.calls
        if isinstance(model, DeepSeek):
            status = model.status()
            if not available(status):
                raise Pause("当前模型不可用。可继续查本地清单、切换排序、按行追问或管理汇报偏好。")
        self.store.model_call(*args, "reserved", card=card)
        try:
            if isinstance(model, DeepSeek):
                choice = await model.choose(
                    card, on_reserved=lambda seq: self.store.model_call(*args, "billed", receipt=str(seq))
                )
            else:
                choice = await model.choose(card)
        except Pause:
            self.store.model_call(*args, "failed")
            raise
        except ValueError:
            self.store.model_call(*args, "invalid_proposal")
            raise
        self.store.model_call(*args, "received")
        return choice

    def publish(self, result, operation, parent=None):
        artifact = make_artifact(self.ws, result, self.context, operation, self.rev, parent)
        self.receipts.append(artifact["artifact_id"])
        self.tables.append(artifact)
        if artifact["row_count"]:
            self.context["view_id"] = artifact["view_id"]
        self.emit({"type": "result", "number": len(self.receipts)}, artifact=artifact)

    def resolve(self, number, relative):
        selected, text = self.cmd.selection, self.cmd.text
        views = self.store.views(self.key, self.context["route"])
        if not views:
            raise Pause("这个范围还没有可定位的表，请先打开一张清单或统计表。")
        if relative and not selected:
            raise Pause("请先打开要查的那一页，再问本页的行号。")
        view_id = selected.view_id if selected else self.context.get("view_id", views[0])
        if self.reply.get("kind") == "view":
            view_id = self.reply["choice"]
        elif "上一张" in text or "上张表" in text:
            if len(views) < 2:
                raise Pause("还没有上一张表，请在成果中选择。")
            view_id = views[1]
        elif re.search(r"当前表|刚才|最新|这一张|这张表", text):
            view_id = selected.view_id if selected else views[0]
        elif not selected and "原表" not in text and len(views) > 1:
            options = []
            seen = set()
            for key in views:
                table = self.store.artifact(key=self.key, view_id=key)
                if not number or 1 <= number <= table["row_count"]:
                    row_key = table["rows"][number - 1]["row_key"] if number else table["root_view_id"]
                    if row_key not in seen:
                        seen.add(row_key)
                        order = (
                            (" · 按占比" if table["operation"]["sort"] == "ratio" else " · 按数量")
                            if table["tool"] == "query"
                            else ""
                        )
                        options.append(
                            {"id": key, "name": f"第 {table['revision']} 轮 · {table['title']}{order}"}
                        )
            if len(options) > 1:
                self.clarify("view", "有多张表可能对应这次追问。请选择原来看到的那张表。", options)
                return None
            if options:
                view_id = options[0]["id"]
        if view_id not in views:
            raise Pause("所选表已失效或不属于当前范围，请重新选择。")
        table = self.store.artifact(key=self.key, view_id=view_id)
        if "原表" in text and self.reply.get("kind") != "view":
            table = self.store.artifact(key=self.key, view_id=table["root_view_id"])
        if table["scope"] != self.context["route"]:
            raise Pause("这张表的范围与本次任务不同，请重新选择。")
        return table

    def finish(self, answer="", citation=None, *, sources=None):
        self.emit(
            {
                "type": "done",
                "answer": formatted(answer, self.style),
                "citation": citation,
                "bindings": [binding(t) for t in (sources or self.tables) if t.get("claim")],
                "local": True,
                "style": self.style,
                "composed": bool(answer and self.tables),
            },
            "completed",
        )

    async def table_turn(self, turn, number, order, query):
        page = self.cmd.selection.page if self.cmd.selection else 1
        relative = bool(re.search(r"本页|这一页|当前页", self.cmd.text))
        parent = None
        if not query:
            parent = self.resolve(number, relative)
            if not parent:
                return
        if order:
            if parent["tool"] != "query":
                raise Pause("请选择含数量和占比的分组统计表。")
            if not parent.get("population"):
                raise Pause("这份旧表没有保留可核对的统计集合，请重新查询。")
            change = {"measure": order} if order in ("lane_km", "direction_km", "units") else {"sort": order}
            query = Operation.model_validate({**parent["operation"], **change})
        if query:
            self.emit(
                {
                    "type": "step",
                    "text": f"按{('占比' if query.sort == 'ratio' else '数量')}核对分组 · {self.ws.label(turn.route)}",
                    "local": True,
                }
            )
            if parent and order in ("count", "ratio"):
                result = reorder(parent, order)
                self.emit({"type": "step", "text": "复用同一批单元和分母，只调整显示顺序"})
            else:
                result = await asyncio.to_thread(self.ws.query, query, turn.route)
            self.context.update(ref="", recent=(turn.recent + ["query"])[-4:])
            self.history = (
                self.history
                + [
                    {
                        "task": TOOLS["query"],
                        "local": [summarize(self.ws, query, turn, result)],
                        "answer": "",
                        "prior_refs": [],
                    }
                ]
            )[-3:]
            self.publish(result, query.model_dump(), parent)
            if "两句" in self.cmd.text or self.style == "two_sentences":
                self.style = "two_sentences"
                self.finish(brief(self.tables[-1]) + "[E1]")
            else:
                self.finish()
            return
        if (
            self.cmd.selection
            and self.cmd.selection.annual_filter
            and parent["view_id"] == self.cmd.selection.view_id
            and not re.search(r"原稿总览|原稿总表|路段总表", self.cmd.text)
        ):
            fields, cite = sheet_row(
                parent, self.cmd.selection.annual_filter.model_dump(), number, page, relative
            )
            values = "，".join(
                f"{label} {value}" for label, value in fields.items() if not label.endswith(("键", "摘要"))
            )
            self.context.update(ref="", citation=cite)
            self.emit(
                {
                    "type": "step",
                    "text": f"已重绑第 {parent['revision']} 轮的{cite['title']}，按原筛选和页码追溯。",
                    "local": True,
                }
            )
            self.finish(
                f"《{cite['title']}》第 {cite['display_ordinal']} 行。{values}。{parent['note']}",
                cite,
                sources=[parent],
            )
            return
        if self.cmd.selection and self.cmd.selection.annual_filter:
            page = 1
        row, cite = from_page(parent, page, number, relative)
        self.context["citation"] = cite
        self.emit(
            {
                "type": "step",
                "text": f"按第 {parent['revision']} 轮原始行序定位 · 第 {cite['display_ordinal']} 行",
                "local": True,
            }
        )
        if self.cmd.action == "samples":
            if parent["tool"] != "query" or not row.get("examples"):
                raise Pause("这行没有可展开的分组样本。")
            result = report(
                "samples",
                parent["title"] + " · " + row["cells"][0],
                f"共 {row.get('metrics', {}).get('matched_units', row['cells'][1])} 个符合条件的单元。这里展示其中 {len(row['examples'])} 个供追溯。",
                ["路段", "方向与桩号", "历史线索"],
                row["examples"],
                note="仅展示原表保存的样本，按底册顺序排列。",
            )
            self.context["ref"] = ""
            self.publish(result, {"tool": "samples", "group_key": row["row_key"]}, parent)
            self.finish()
            return
        self.context["ref"] = row.get("ref") or (
            parent["ref"]
            if parent["tool"] in ("methods", "detail") or SPECIALS.get(parent["tool"], (None, None, False))[2]
            else ""
        )
        if self.cmd.action in ("detail", "methods") or SPECIALS.get(self.cmd.action, (None, None, False))[2]:
            if not row.get("ref"):
                raise Pause("该行不是单元，请先展开分组并选取具体位置。")
            turn.ref = row["ref"]
            await self.assistant(turn)
            return
        if parent["tool"] == "query":
            answer = describe_row(parent, row, cite["display_ordinal"])
            if row.get("claim_id"):
                cite.update(claim_id=row["claim_id"], evidence_id=row["metrics"]["evidence_id"])
        else:
            values = "，".join(f"{label} {value}" for label, value in zip(parent["columns"], row["cells"]))
            answer = f"《{parent['title']}》第 {cite['display_ordinal']} 行。{values}。"
            if parent["note"]:
                answer += parent["note"]
        self.finish(answer, cite, sources=[parent])

    async def assistant(self, turn):
        await Controller(self, turn).run()

    async def local_material(self):
        cmd = self.cmd
        route = self.context["route"]
        self.context = {"route": route, "ref": "", "recent": [], "budget": None}
        self.history = []
        parent = None
        if cmd.register_edit:
            parent = self.store.artifact(key=self.key, artifact_id=cmd.register_edit.parent)
        prior = {
            e["result"]["batch"]["sha256"]
            for e in self.store.snapshot(self.key)["events"]
            if e["type"] == "result" and e["result"].get("batch")
        }
        self.emit(
            {"type": "step", "text": "核对本机权限、来源和原始版本。仅保存预检或变更副本。", "local": True}
        )
        result = await asyncio.to_thread(
            local_review, self.ws, self.runtime.catalog, cmd, route, self.key, self.rev, parent, prior
        )
        self.publish(
            result,
            {"tool": cmd.action, "input_hash": digest((cmd.intake or cmd.register_edit).model_dump())},
            parent,
        )
        self.finish(result["answer"] + "[E1]")

    async def scenario_turn(self, edit):
        ctx = self.context
        if edit == "baseline":
            route = "" if re.search(r"全网|全路网", self.cmd.text) else ctx["route"]
            self.context = {"route": route, "ref": "", "recent": ["overview"], "budget": None}
            self.history = []
            self.emit({"type": "step", "text": "回到登记研究稿，重新核对底册，移除示例金额和虚拟回执。"})
            result = await asyncio.to_thread(self.ws.run, "overview", route, "", 0, None)
            self.publish(result, {"tool": "overview"})
            self.style = "two_sentences" if "两句" in self.cmd.text else self.style
            self.finish(brief(self.tables[0]) + "[E1]")
            return
        previous = (
            self.store.artifact(key=self.key, artifact_id=edit.parent_scenario_ref)
            if edit.parent_scenario_ref
            else None
        )
        self.emit({"type": "step", "text": "核对父版、两处候选和资金池，保留原稿。"})
        if (
            not previous
            and edit.changes[0].kind == "shift"
            and ("比较" in self.cmd.text or "先换期" in self.cmd.text)
        ):
            from .task_state import ScenarioEdit

            base = ScenarioEdit(changes=[{"kind": "shift" if len(edit.changes) > 1 else "conflict"}])
            first = await asyncio.to_thread(build_scenario, self.ws, base, ctx["route"], self.rev)
            ctx.update(ref="", budget=None, scenario_id=first["id"])
            self.publish(render_scenario(first), {"tool": "scenario", "input_hash": first["input_hash"]})
            previous = self.tables[0]
            edit = edit.model_copy(update={"parent_scenario_ref": first["id"]})
        scenario = await asyncio.to_thread(build_scenario, self.ws, edit, ctx["route"], self.rev, previous)
        self.context = {
            "route": ctx["route"],
            "ref": "",
            "recent": [],
            "budget": None,
            "scenario_id": scenario["id"],
        }
        self.history = []
        result = render_scenario(scenario)
        check = scenario["impact"]
        self.emit(
            {
                "type": "step",
                "text": "已重核比较组、占用窗口和加强日常。"
                + ("受影响范围和完整复算一致。" if check["verified"] else "使用 H4 完整试排结果。"),
            }
        )
        self.publish(result, {"tool": "scenario", "input_hash": scenario["input_hash"]}, previous)
        self.finish(
            "假设试排，未发布。"
            + "\n".join(table["answer"] + f"[E{i}]" for i, table in enumerate(self.tables, 1))
        )

    async def run(self):
        cmd, ctx = self.cmd, self.context
        if urgent(cmd.text):
            self.emit(
                {
                    "type": "step",
                    "event": "urgent_notice",
                    "text": "现时风险告知优先处理。请立即联系现场责任人。",
                    "local": True,
                }
            )
            self.finish(URGENT_NOTICE)
            return
        if strict_history(cmd.text):
            self.finish(HISTORY_NOTICE)
            return
        if cmd.intake or cmd.register_edit:
            await self.local_material()
            return
        if ctx.pop("amended_from", None):
            self.emit(
                {
                    "type": "step",
                    "event": "plan_changed",
                    "text": "收到补充要求，按新的范围重查。旧成果保留在原轮次。",
                }
            )
        self.emit({"type": "step", "text": "核对任务版本和本机工作区"})
        style = style_command(cmd.text)
        if style:
            await self.runtime.preference(style)
            self.finish(
                "已清除汇报偏好。" if style == "delete" else f"已记住{STYLES[style]}，下次对话也会采用。"
            )
            return
        self.style = await self.runtime.preference()
        if self.style:
            self.emit({"type": "step", "text": "沿用汇报偏好 · " + STYLES[self.style]})
        edit = cmd.scenario or ("baseline" if cmd.action == "baseline" else None)
        if not cmd.action and not wants_draft(cmd.text):
            edit = parse_changes(cmd.text, ctx.get("scenario_id"))
            if edit and edit != "baseline":
                scopes = self.ws.scopes(cmd.text)
                if scopes is not None and (len(scopes) != 1 or scopes[0] != ctx["route"]):
                    if not scopes or len(scopes) != 1 or edit.parent_scenario_ref:
                        raise Pause("请先确认示例路段和父版本。切换范围请回到原稿。")
                    ctx["route"] = scopes[0]
        if edit:
            await self.scenario_turn(edit)
            return
        if (
            ctx.get("scenario_id")
            and not cmd.action
            and (not cmd.selection or cmd.selection.artifact_id == ctx["scenario_id"])
            and re.search(r"两句|改写|汇报|简报", cmd.text)
            and not re.search(r"年度|全网|日常|登记稿", cmd.text)
        ):
            selected = self.store.artifact(key=self.key, artifact_id=ctx["scenario_id"])
            if "两句" in cmd.text:
                self.style = "two_sentences"
            self.finish("假设试排，未发布。" + selected["answer"] + "[E1]", sources=[selected])
            return
        if ctx.pop("scenario_id", None):
            ctx.pop("view_id", None)
            self.emit({"type": "step", "text": "以下查询使用登记研究稿。可从历史试排结果继续分支。"})
        turn = Turn(
            plan=cmd.plan,
            question=cmd.text,
            preview=cmd.preview,
            route=ctx["route"],
            action=cmd.action,
            limit=cmd.limit,
            recent=ctx["recent"],
            ref=ctx["ref"],
            budget=cmd.budget if cmd.action else ctx["budget"],
        )
        if self.reply.get("kind") == "route":
            turn.clarified = self.reply["choice"]
        if not cmd.action:
            question = bind(self.ws, turn)
            if question:
                self.clarify("route", question["message"], question["choices"])
                return
            if turn.route != ctx["route"]:
                self.context = ctx = {
                    "route": turn.route,
                    "ref": turn.ref,
                    "recent": [],
                    "budget": turn.budget,
                }
                self.history, turn.recent = [], []
            ctx.update(ref=turn.ref, budget=turn.budget)
            if cmd.preview and cmd.preview != redact(self.ws, cmd.text):
                raise Pause("脱敏预览已变化。请核对后再发送。")
        if not ctx.get("goal"):
            ctx["goal"] = TOOLS.get(cmd.action) or redact(self.ws, cmd.text)
        number = ordinal(cmd.text)
        if cmd.selection and cmd.selection.display_ordinal:
            if number is not None and number != cmd.selection.display_ordinal:
                raise Pause("所选行与文字中的行号不同，请重新确认。")
            number = cmd.selection.display_ordinal
        order = sort_change(cmd.text)
        if not cmd.action and not number and not order and self.store.views(self.key, turn.route):
            if re.fullmatch(
                r"(?:请|再)?(?:改成|换成|按|改按|用|切换到)?(?:按)?(车道公里|方向公里|单元数)(?:呢|算|统计|再算|比较|排序|再算一次)?[？?。]?",
                cmd.text,
            ):
                order = "lane_km" if "车道" in cmd.text else "direction_km" if "方向" in cmd.text else "units"
            elif (
                re.search(
                    r"两句|简报|改写|例会|为什么数量|为什么.*占比|比较数量|哪个更多|哪.*占比高|哪个.*多|谁.*多",
                    cmd.text,
                )
                and not local_query(cmd.text)
                and not re.search(
                    r"年度|日常|核查|新查|生成.*计划|筛出|新增|规范|标准|指南|规程|条款|条文|索引|争议|"
                    r"版本|修编|条号|分歧|解释|介绍|原理|区别|异同|含义|通常|何谓|是什么|什么是|适用|"
                    r"反证|工法|病因|追溯|补件|核价|项目库|上年执行|案例|补测|阈值|预测|互斥|"
                    r"另作|另查|再查|补查|加查|调取|检索|补充|另列",
                    cmd.text,
                )
            ):
                views = self.store.views(self.key, turn.route)
                if "第一份" in cmd.text or "第一张" in cmd.text:
                    table = self.store.artifact(key=self.key, view_id=views[-1])
                else:
                    table = self.resolve(None, False)
                if not table:
                    return
                if not table.get("claim"):
                    raise Pause("旧结果缺少已核引用，请重新查询后再改稿。")
                self.emit(
                    {
                        "type": "step",
                        "text": f"重新核对第 {table['revision']} 轮原表、口径和范围",
                        "local": True,
                    }
                )
                if "两句" in cmd.text:
                    self.style = "two_sentences"
                answer = brief(table)
                if (
                    cmd.selection
                    and cmd.selection.annual_filter
                    and cmd.selection.view_id == table["view_id"]
                    and "全网" not in cmd.text
                    and "原稿" not in cmd.text
                ):
                    _, summary, _ = select_draft(table, cmd.selection.annual_filter.route)
                    answer = "".join(summary["paragraphs"])
                self.finish(answer + "[E1]", sources=[table])
                return
        query = cmd.query
        if not cmd.action and not self.runtime.available():
            query = local_query(cmd.text)
        if number is not None or order or query:
            await self.table_turn(turn, number, order, query)
            return
        await self.assistant(turn)
