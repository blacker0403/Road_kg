"""One supervised worker per submitted revision, independent of browser connections."""

import asyncio
import json
from contextlib import asynccontextmanager

import portalocker
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.store.sqlite.aio import AsyncSqliteStore
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from .model import Pause, available
from .session_store import SessionStore
from .session_turn import Execution
from .task_state import STYLES, Problem, RunState, digest
from .tool_catalog import Catalog


def config(execution_id):
    return {"configurable": {"thread_id": execution_id}}


def wait_for_selection(state):
    # This node can be re-entered after a process restart. No external side effects here.
    return {"selected": interrupt({"question_id": state["question_id"]})}


@asynccontextmanager
async def open_runtime(ws, model, directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with portalocker.Lock(str(directory / "sessions.lock"), timeout=0):
        store = SessionStore(ws, directory)
        async with (
            AsyncSqliteSaver.from_conn_string(str(directory / "checkpoints.sqlite3")) as saver,
            AsyncSqliteStore.from_conn_string(str(directory / "preferences.sqlite3")) as preferences,
        ):
            await saver.setup()
            await preferences.setup()
            runtime = Runtime(store, model, saver, preferences)
            with tracing_context(enabled=False):
                await runtime.recover()
            try:
                yield runtime
            finally:
                for worker in runtime.workers.values():
                    worker.cancel()
                await asyncio.gather(*list(runtime.workers.values()), return_exceptions=True)
                # This pinned LangGraph store stops its batch reader only during GC.
                # Drain it before closing SQLite, including repeated offline restarts.
                reader = getattr(preferences, "_task", None)
                if reader is not None:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)


class Runtime:
    def __init__(self, store, model, saver, preferences):
        self.store, self.model, self.saver, self.preferences = store, model, saver, preferences
        self.namespace = ("report", digest([store.owner, store.series]))
        self.catalog = Catalog(store.ws.root)
        self.workers = {}
        self.deleting = set()
        builder = StateGraph(RunState)
        builder.add_node("work", self.work)
        builder.add_node("wait_for_selection", wait_for_selection)
        builder.add_edge(START, "work")
        builder.add_conditional_edges("work", lambda s: "wait_for_selection" if s.get("question_id") else END)
        builder.add_edge("wait_for_selection", END)
        self.graph = builder.compile(checkpointer=saver)

    def available(self):
        return available(self.model.status())

    async def preference(self, style=None):
        self.store._check_owner()
        if style == "delete":
            await self.preferences.adelete(self.namespace, "report")
        elif style in STYLES:
            await self.preferences.aput(self.namespace, "report", {"style": style})
        item = await self.preferences.aget(self.namespace, "report")
        return item.value["style"] if item else None

    def submit(self, key, verb, cmd):
        if key in self.deleting:
            raise Problem()
        receipt, fresh = self.store.submit(key, verb, cmd)
        if fresh:
            key, rev = receipt["task_id"], receipt["revision"]
            previous = self.workers.get(key)
            if verb == "cancel":
                if previous:
                    previous.cancel()
            else:
                if verb == "amend" and previous:
                    previous.cancel()
                worker = asyncio.create_task(self.run(key, rev, previous))
                self.workers[key] = worker

                def discard(task):
                    if self.workers.get(key) is task:
                        self.workers.pop(key)

                worker.add_done_callback(discard)
        return receipt

    async def delete(self, thread_id):
        key = self.store.thread(thread_id)
        self.deleting.add(key)
        try:
            worker = self.workers.get(key)
            if worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            for execution_id in self.store.delete(key):
                await self.saver.adelete_thread(execution_id)
        finally:
            self.deleting.discard(key)

    async def work(self, state):
        key, rev = state["task_id"], state["revision"]
        record = self.store.revision(key, rev)
        if record["state"] == "accepted":
            try:
                await Execution(self, record).run()
            except (Problem, Pause) as exc:
                self.stop(key, rev, str(exc))
            except Exception as exc:  # noqa: BLE001 - do not checkpoint a raw provider or tool exception.
                print("本机工具执行停止", type(exc).__name__, flush=True)
                self.stop(key, rev, "本地核查未完成。已保存的成果仍可查看，请核对范围和版本。")
            record = self.store.revision(key, rev)
        question = json.loads(record["pending"] or "{}")
        receipts = [
            x["receipt"]
            for x in self.store.operations(key, rev)
            if x["action_id"].startswith("tool:") and x["status"] == "ok"
        ]
        return {"receipts": receipts, "question_id": question.get("question_id", "")}

    async def run(self, key, rev, previous):
        try:
            if previous:
                await asyncio.gather(previous, return_exceptions=True)
            row = self.store.revision(key, rev)
            if row["state"] != "accepted":
                return
            with tracing_context(enabled=False):
                if row["response"]:
                    reply = json.loads(row["response"])
                    old = config(reply["execution_id"])
                    state = await self.graph.aget_state(old)
                    if (
                        state.next != ("wait_for_selection",)
                        or state.values.get("question_id") != reply["question_id"]
                    ):
                        raise Pause("原选择的检查点无法核对，请重新提出任务。")
                    done = await self.graph.ainvoke(Command(resume=reply["choice"]), old)
                    if done["selected"] != reply["choice"]:
                        raise Pause("选择与原问题不一致，已停止。")
                await self.graph.ainvoke({"task_id": key, "revision": rev}, config(row["execution_id"]))
        except (Problem, Pause) as exc:
            self.stop(key, rev, str(exc))
        except Exception as exc:  # noqa: BLE001 - raw provider errors stay private.
            print("会话执行停止", type(exc).__name__, flush=True)
            self.stop(key, rev, "本地核查未完成。已保存的成果仍可查看，请核对范围和版本。")

    def stop(self, key, rev, message):
        try:
            operations = self.store.operations(key, rev)
            state = "partial" if any(x["action_id"].startswith("tool:") for x in operations) else "failed"
            if any(x["status"] == "reserved" for x in operations):
                state = "reconciliation_required"
                message = "模型请求结果未确认。已保留原预留记录，未自动重发，请核对调用记录后再决定。"
            self.store.emit(key, rev, {"type": "pause", "message": message}, state=state, recovery=True)
        except Problem:
            pass  # Cancelled, removed or superseded while the executor was returning.

    async def recover(self):
        for row in self.store.recovery():
            key, rev, cfg = row["task_id"], row["revision"], config(row["execution_id"])
            if row["state"] == "waiting_input":
                saved = await self.graph.aget_state(cfg)
                if (
                    saved.next == ("wait_for_selection",)
                    and saved.values.get("question_id") == json.loads(row["pending"])["question_id"]
                ):
                    continue
            else:
                ops = self.store.operations(key, rev)
                tables = [
                    x["receipt"] for x in ops if x["action_id"].startswith("tool:") and x["status"] == "ok"
                ]
                action = json.loads(row["command"])["action"]
                try:
                    if action and len(tables) == 1 and not any(x["status"] == "reserved" for x in ops):
                        original = self.store.artifact(key=key, artifact_id=tables[0])
                        expected = "check_register" if action == "register_edit" else action
                        if original["revision"] != rev or original["tool"] != expected:
                            raise Problem()
                        self.store.emit(
                            key,
                            rev,
                            {
                                "type": "done",
                                "local": True,
                                "answer": "已找回上次保存的本地结果，未重复运行。",
                            },
                            state="partial"
                            if "partial_investigation" in original["signals"]
                            else "completed",
                        )
                    else:
                        self.stop(key, rev, "服务曾中断，已保留可核对的成果。请确认后继续，未自动重做。")
                except Problem:
                    self.stop(key, rev, "上次的结果或版本无法核对，未重新执行。")
            # Rebuild just the reference checkpoint. work() cannot execute a non-accepted revision.
            await self.graph.ainvoke({"task_id": key, "revision": rev}, cfg)
