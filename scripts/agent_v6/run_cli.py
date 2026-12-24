"""V6 interactive chat and offline replay.

Example: --backend s03 --source-dir /path/to/S03 --project-id ID --state-dir /tmp/v6
--replay-file accepts a JSON array of strings or {text, scope?, required?, responses?}
items, a newline-delimited text file, or an exported trace (read-only playback).
"""
import argparse
from html import unescape
import json
import os
from pathlib import Path

from pavement_knowledge.agent_v6.artifact_store import state_path
from pavement_knowledge.agent_v6.async_jobs import AsyncJobManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.hitl_queue import HitlQueue
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.project_memory import ProjectMemoryStore
from pavement_knowledge.agent_v6.session_store import verify_trace
from pavement_knowledge.agent_v6.transport import IntranetQwenTransport, OfflineMockTransport
from pavement_knowledge.agent_v6.subagents import SubagentManager


def _inputs(path):
    text = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
    except ValueError:
        data = [json.loads(v) if v.startswith(("{", '"')) else v for line in text.splitlines()
                if (v := line.strip())]
    if isinstance(data, dict) and {"turns", "wire", "turns_sha256", "turn_wire_sha256"}.intersection(data):
        return data
    return {"turns": data if isinstance(data, list) else [data]}


def _show(result, *, artifacts=None):
    print(f"[{result['delivery_status']}] {result['answer']}")
    for receipt in result["receipts"]:
        if receipt.get("artifact_id"):
            print(f"  {receipt['artifact_id']}  {receipt['summary']}")
        # Live display can open the sealed L2 row locally. Standalone trace
        # playback needs no source directory and uses the saved bounded view.
        kind = receipt.get("artifact_kind")
        if kind in {"historical_cases", "project_memory", "project_documents", "background_job", "hitl_request"}:
            print("    " + json.dumps(receipt["metrics"], ensure_ascii=False))
        preview = receipt.get("preview", [])[:15]
        if artifacts and preview and kind in {"normative_refs", "historical_cases", "project_documents", "project_memory"}:
            saved = artifacts.read(result["state"]["session_id"], receipt["artifact_id"])
            first = (receipt.get("pagination") or {}).get("offset", 0)
            preview = [saved[r.get("artifact_row_index", first + i)] for i, r in enumerate(preview)]
        for row in preview:
            if kind in {"background_job", "hitl_request"}:
                print("    " + json.dumps(row, ensure_ascii=False))
            elif kind == "measured_query":
                print("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":"))[:2500])
            elif kind == "cell_trace" and "verified" in row:
                status = "原格核验通过" if row["verified"] else "原格待核"
                print(f"    {status}  {_local(row.get('file'))}  {_local(row.get('sheet'))} "
                      f"{_local(row.get('cell'))}  {_local(row.get('raw_value'))}")
            elif kind == "normative_refs" and row.get("anchor_verified"):
                excerpt = _local(row.get("text") or row.get("excerpt") or row.get("clause_title"))
                print(f"    {_local(row.get('standard_code'))}  {_local(row.get('clause_number'))}  "
                      f"{_local(row.get('source_locator'))}  {excerpt}")
                for i, note in enumerate(row.get("table_footnotes", [])):
                    locators = row.get("footnote_locators", [])
                    print("    " + (_local(locators[i]) + "  " if i < len(locators) else "") + _local(note))
                for neighbor in row.get("neighbors", []):
                    print(f"    {_local(neighbor.get('source_locator'))}  {_local(neighbor.get('text'))}")
            elif kind == "project_documents":
                print(f"    {_local(row.get('filename'))}  {_local(row.get('local_locator') or row.get('locator'))}"
                      f"  {_local(row.get('text'))}")
            elif kind == "historical_cases":
                print("    " + json.dumps(row, ensure_ascii=False))
            elif kind == "project_memory":
                print(f"    {_local(row.get('event_id'))}  {_local(row.get('status'))}  {_local(row.get('text'))}")
            elif receipt.get("tool_name") == "inspect_artifact":
                print("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":"))[:2500])


def _local(value):
    text = "" if value is None else str(value)
    if text.startswith("<untrusted_source "):
        text = unescape(text.partition(">")[2].removesuffix("</untrusted_source>"))
    return "".join(c if c.isprintable() else " " for c in text)


def _interactive():
    while True:
        try:
            text = input("道路养护 > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text in {"/quit", "/exit"}:
            break
        if text:
            yield text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", choices=("s03", "workspace", "closed_scenario"), required=True)
    parser.add_argument("--project-id")
    parser.add_argument("--data-version")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--source-dir", type=Path, help="S03 原目录或 V5 projects_root，缺省沿用各工具默认目录")
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--mode", choices=("offline", "qwen"), default="offline")
    parser.add_argument("--allow-intranet-document-excerpts", action="store_true",
                        help="仅对内网 Qwen 开放已脱敏的项目资料短摘录")
    parser.add_argument("--flags-json", help="会话特性 JSON 对象或文件路径")
    parser.add_argument("--langsmith", action="store_true", help="仅在线模式按环境配置发送脱敏追踪")
    parser.add_argument("--surge", action="store_true", help="明确允许本地 Surge 固定解析")
    parser.add_argument("--max-calls", type=int, default=12, help="独立内网账本总额度")
    parser.add_argument("--replay-file", type=Path)
    parser.add_argument("--trace-file", "--export-trace", type=Path, help="在仓库外新建本地 JSON 记录")
    governance = parser.add_mutually_exclusive_group()
    governance.add_argument("--memory-list", action="store_true", help="列出本项目各提案及当前状态")
    governance.add_argument("--memory-confirm", metavar="EVENT_ID")
    governance.add_argument("--memory-reject", metavar="EVENT_ID")
    governance.add_argument("--memory-supersede", nargs=2, metavar=("OLD_ID", "NEW_ID"))
    governance.add_argument("--memory-rollback", metavar="VERSION")
    governance.add_argument("--memory-consolidate", action="store_true")
    governance.add_argument("--memory-export-md", type=Path, metavar="PATH")
    governance.add_argument("--hitl-list", action="store_true")
    for option in ("approve", "reject", "input"):
        governance.add_argument("--hitl-" + option, metavar="REQUEST_ID")
    governance.add_argument("--jobs-list", action="store_true")
    governance.add_argument("--job-cancel", metavar="JOB_ID")
    governance.add_argument("--subagents-list", action="store_true")
    governance.add_argument("--subagent-cancel", metavar="SUBAGENT_ID")
    parser.add_argument("--option", help="所选项或补充输入")
    parser.add_argument("--idempotency-key", help="重复提交相同决定时复用")
    parser.add_argument("--reviewer", default="local_host")
    parser.add_argument("--reason", default="")
    args = parser.parse_args(argv)
    if args.allow_intranet_document_excerpts and args.mode != "qwen":
        parser.error("--allow-intranet-document-excerpts 仅适用于 --mode qwen")
    if args.backend == "closed_scenario":
        args.project_id = args.project_id or "closed_scenario"
    elif not args.project_id:
        parser.error("s03 和 workspace 需要 --project-id")
    manage = any(v for k, v in vars(args).items() if k.startswith(("memory_", "hitl_", "job_", "jobs_", "subagent_", "subagents_")))
    if manage and (args.replay_file or args.trace_file):
        parser.error("宿主管理不能同时进行轨迹回放或导出")
    if args.replay_file and args.mode != "offline":
        parser.error("文件回放仅支持离线模式")
    batch = _inputs(args.replay_file) if args.replay_file else None
    if batch is not None and ({"wire", "turns_sha256", "turn_wire_sha256", "session_id"}.intersection(batch)
                              or any(isinstance(t, dict) and "state" in t for t in batch["turns"])):
        try:
            verify_trace(batch)
        except ValueError as exc:
            parser.error(str(exc))
        if batch.get("backend") != args.backend:
            parser.error("回放数据源不符")
        if args.session_id is not None and args.session_id != batch["session_id"]:
            parser.error("回放会话不符")
        for item in batch["turns"]:
            if (item["state"]["project_id"] != args.project_id
                    or args.data_version and item["state"]["data_version"] != args.data_version):
                parser.error("回放项目或版本不符")
        for item in batch["turns"]:
            _show(item)
        return
    session_id = "cli" if args.session_id is None else args.session_id
    source = args.source_dir
    if args.backend == "s03" and source is None:
        source = Path.home() / "Library/Application Support/RoadAgent/S03"
    adapter = (DomainAdapter.closed_scenario(args.project_id, args.data_version)
               if args.backend == "closed_scenario" else DomainAdapter(args.backend, source, args.project_id, args.data_version))
    adapter.check_output(args.state_dir)
    if args.jobs_list or args.job_cancel:
        with AsyncJobManager(args.state_dir, adapter, session_id=session_id) as jobs:
            rows = jobs.list() if args.jobs_list else jobs.cancel(args.job_cancel)
            print(json.dumps(rows, ensure_ascii=False))
        return
    if args.subagents_list or args.subagent_cancel:
        manager = SubagentManager(args.state_dir, backend=adapter.backend, project_id=adapter.project_id,
                                  session_id=session_id)
        rows = manager.list() if args.subagents_list else manager.cancel(args.subagent_cancel)
        print(json.dumps(rows, ensure_ascii=False))
        return
    if manage:
        memory = ProjectMemoryStore(args.state_dir, backend=adapter.backend, project_id=adapter.project_id,
                                    data_version=adapter.data_version, parameter_version=adapter.parameter_version)
        queue = HitlQueue(args.state_dir, backend=adapter.backend, project_id=adapter.project_id,
            data_version=adapter.data_version, parameter_version=adapter.parameter_version,
            session_id=session_id, memory=memory, current_versions=adapter.current_versions)
        if args.hitl_list:
            print(json.dumps(queue.list(), ensure_ascii=False))
            return
        request_id = args.hitl_approve or args.hitl_reject or args.hitl_input
        target = args.memory_confirm or args.memory_reject
        if target:
            decision = queue.govern_memory(target, action="approve" if args.memory_confirm else "reject",
                reviewer=args.reviewer, reason=args.reason, option=args.option, idempotency_key=args.idempotency_key)
            print(json.dumps(decision, ensure_ascii=False) if decision else memory.state().knowledge_version)
            return
        if request_id:
            action = "input" if args.hitl_input else "reject" if args.hitl_reject or args.memory_reject else "approve"
            decision = queue.decide(request_id, action=action, reviewer=args.reviewer, option=args.option,
                reason=args.reason, idempotency_key=args.idempotency_key or f"{action}-{request_id}")
            print(json.dumps(decision, ensure_ascii=False))
            return
        if args.memory_supersede:
            memory.supersede_memory(*args.memory_supersede)
        elif args.memory_rollback:
            memory.rollback_memory_version(args.memory_rollback)
        elif args.memory_consolidate:
            memory.consolidate_memory()
        elif args.memory_export_md:
            adapter.check_output(args.memory_export_md)
            if args.memory_export_md.exists():
                parser.error("导出路径已存在，请选择新文件")
            memory.state().export_markdown(args.memory_export_md)
        snapshot = memory.state()
        print(snapshot.knowledge_version)
        if args.memory_list:
            for event in snapshot.records:
                print(event.model_dump_json())
        return
    if args.trace_file:
        adapter.check_output(args.trace_file)
        path = state_path(args.trace_file.parent, args.trace_file.name)
        if path.exists():
            parser.error("导出文件已存在，请选择新文件")
    flags = FeatureFlags.parse(args.flags_json, langsmith=args.langsmith)
    transport = (OfflineMockTransport(flags=flags) if args.mode == "offline" else
                 IntranetQwenTransport(args.state_dir, session_id=session_id, max_calls=args.max_calls,
                                       surge=args.surge, flags=flags,
                                       allow_intranet_document_excerpts=args.allow_intranet_document_excerpts))
    runtime = AgentV6Runtime(adapter, args.state_dir, transport, session_id=session_id, flags=flags)
    try:
        for entry in batch["turns"] if batch is not None else _interactive():
            item = {"text": entry} if isinstance(entry, str) else entry
            if batch is not None:
                runtime.transport = OfflineMockTransport(item.get("responses"))
            result = runtime.run_turn(item["text"], scope=item.get("scope"), required=item.get("required"),
                                      requested_horizon=item.get("requested_horizon"),
                                      interrupt=item.get("interrupt", False), independent_read=item.get("independent_read", False))
            _show(result.model_dump(mode="json"), artifacts=runtime.artifacts)
        if args.trace_file:
            with path.open("x", encoding="utf-8") as stream:
                json.dump(runtime.sessions.trace(), stream,
                          ensure_ascii=False, allow_nan=False, indent=2)
    finally:
        runtime.close()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(f"无法执行，请核对项目绑定、输入和独立状态目录。{type(error).__name__}") from None
