"""Loopback-only V5.5 API. No proxy, production workspace, inference or network on import."""
import csv
import json
from email import policy
from email.parser import BytesParser
from html import escape
from io import StringIO
import re
from typing import Literal
from unicodedata import normalize
from urllib.parse import urlencode

import anyio
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from .. import ROOT
from ..orchestration_v5_4.preflight import isolated, preflight
from . import VERSION
from .import_checks import ProjectIdentityError, TableSizeError
from .import_advice import MAX_COLUMNS
from .private_qwen import Endpoint, InferenceError, MODEL
from .workbench_tools import WorkbenchQwen
from .runtime import Assistant
from .multi_source import StaleVersion
from .sheet_import import SheetImportError
from .sources import MATERIAL_MIB, MIB, PROJECT_MIB

API = "/api/v5_5"
UI = ROOT / "app/agent_v5_5"
PAGE_SIZE = 100
IDENTIFIER = re.compile(r"[0-9a-f]{32}")
HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
}


def build_agent(state_dir, mode="offline"):
    if mode not in ("offline", "qwen"):
        raise ValueError("请选择 offline 或 qwen。")
    root = isolated(state_dir)
    preflight()
    client = None
    if mode == "qwen":
        client = WorkbenchQwen(root/"v55-workbench-qwen.sqlite3", Endpoint.load(surge=True),
                             max_calls=500, scope="v55-local-workbench")
    return Assistant(root, client=client)


def problem(code, detail):
    return JSONResponse({"detail":detail}, status_code=code, headers=HEADERS)


def same_origin(scope, headers):
    server, client = scope.get("server"), scope.get("client")
    if not server or not client or client[0] != "127.0.0.1" or server[0] != "127.0.0.1":
        return False
    host = "127.0.0.1" + (f":{server[1]}" if server[1] not in (None, 80) else "")
    if scope["scheme"] != "http" or headers.getlist("host") != [host]:
        return False
    if any(name == "forwarded" or name.startswith("x-forwarded-") for name in headers):
        return False
    if headers.getlist("origin") not in ([], ["http://" + host]):
        return False
    return headers.getlist("sec-fetch-site") in ([], ["none"], ["same-origin"])


class LocalBoundary:
    """Cap actual bytes before FastAPI, including chunked bodies with no declared size."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)

        async def reject(code, detail):
            await problem(code, detail)(scope, receive, send)

        if not same_origin(scope, headers):
            return await reject(403, "仅允许本机同源访问。")
        if scope["method"] not in ("GET", "POST", "HEAD"):
            return await reject(405, "不支持该请求方法。")
        if len(headers.getlist("content-length")) > 1 or not re.fullmatch("[0-9]{1,12}", headers.get("content-length", "0")):
            return await reject(400, "请求长度无效。")
        if scope["method"] == "POST":
            path = scope["path"]
            project = path in {API + "/projects", API + "/imports"}
            material = path.startswith(API + "/projects/") and path.endswith("/materials")
            content = headers.get("content-type", "").split(";")[0].strip().lower()
            required = "multipart/form-data" if project or material else "application/json"
            if len(headers.getlist("content-type")) != 1 or content != required or "content-encoding" in headers:
                return await reject(415, "请使用正确的文件上传或 JSON 请求格式。")
            file_mib = PROJECT_MIB if project else MATERIAL_MIB if material else 0
            limit = 65536 + file_mib * MIB  # Form fields and multipart framing are separate.
            if path in {API + "/imports/commit", API + "/imports/check", API + "/imports/discard"}:
                limit = 4 * MIB
            too_large = f"文件上限为 {file_mib} MiB，请拆分后重试。" if file_mib else "请求过大，请缩短后重试。"
            if int(headers.get("content-length", "0")) > limit:
                return await reject(413, too_large)

            original = receive
            body = bytearray()
            while True:
                message = await original()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > limit:
                    return await reject(413, too_large)
                body.extend(chunk)
                if not message.get("more_body", False):
                    break
            consumed = False

            async def receive():
                nonlocal consumed
                if consumed:
                    return await original()
                consumed = True
                payload = bytes(body)
                body.clear()
                return {"type":"http.request", "body":payload, "more_body":False}

        started = False

        async def safe_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                safe = Headers(headers=HEADERS)
                message["headers"] = [(k,v) for k,v in message["headers"] if k.decode("latin1") not in safe] + safe.raw
            await send(message)

        try:
            await self.app(scope, receive, safe_send)
        except Exception:
            # Framework debug responses and tracebacks may include the query or imported data.
            if started:
                raise
            await reject(500, "本地处理失败，请核对资料或刷新当前会话。")


def multipart(content_type, body, material, *, staging=False):
    """One bounded binary file and a small set of UTF-8 metadata fields."""
    if len(content_type) > 512 or "\n" in content_type or "\r" in content_type:
        raise ValueError
    header = ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode("ascii")
    parser = BytesParser(policy=policy.default)
    boundary = parser.parsebytes(header).get_boundary()
    if not boundary or len(boundary) > 70 or body.count(b"--" + boundary.encode("ascii")) > 5:
        raise ValueError
    message = parser.parsebytes(header + body)
    if message.defects or not message.is_multipart():
        raise ValueError
    allowed = {"file"} if material or staging else {"file", "display_name", "stake_unit", "sheet_name"}
    values = {}
    for part in message.iter_parts():
        key = part.get_param("name", header="content-disposition")
        if (part.defects or part.is_multipart() or part.get_content_disposition() != "form-data"
                or key not in allowed or key in values or "content-transfer-encoding" in part):
            raise ValueError
        name, data = part.get_filename(), part.get_payload(decode=True)
        if key == "file":
            if not name or not data:
                raise ValueError
            file_mib = MATERIAL_MIB if material else PROJECT_MIB
            if len(data) > file_mib * MIB:
                raise HTTPException(413, f"文件上限为 {file_mib} MiB，请拆分后重试。")
            values[key] = (name,data)
        else:
            if name is not None or len(data) > 1024:
                raise ValueError
            text = data.decode("utf-8").strip()
            if len(text) > 192 or any(ord(c)<32 for c in text):
                raise ValueError
            values[key] = text
    if "file" not in values or not (material or staging) and not {"display_name", "stake_unit"}.issubset(values):
        raise ValueError
    return values


def import_upload(agent, content_type, body, pid=None):
    data = multipart(content_type, body, pid is not None)
    filename, content = data.pop("file")
    if pid is not None:
        return agent.add_material(pid, filename, content)
    return agent.import_project(filename, content, **data)


def stage_upload(agent, content_type, body):
    values = multipart(content_type, body, False, staging=True)
    return agent.imports.stage(*values["file"])


def csv_cell(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        return value
    # Protect both headers and text cells, preserving negative typed numeric values.
    prefix = re.sub(r"^[\s\x00-\x1f\ufeff\u200b]+", "", value)[:1]
    if normalize("NFKC", prefix) in {"=", "+", "-", "@"} or value.startswith(("\t","\r","\n")):
        return "'" + value
    return value


def csv_export(rows, fields, key):
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow([csv_cell(k) for k in fields])
    writer.writerows([csv_cell(row.get(k)) for k in fields] for row in rows)
    return Response(buffer.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition":f'attachment; filename="result-{key}.csv"'})


def html_preview(rows, fields, sid, page):
    pages = max(1, (len(rows)+PAGE_SIZE-1)//PAGE_SIZE)
    if page > pages:
        raise HTTPException(404, "该页不存在。")
    start = (page-1)*PAGE_SIZE
    def link(n, text):
        query = urlencode({"sid":sid, "format":"html", "page":n})
        return f'<a href="?{escape(query)}">{text}</a>' if 1 <= n <= pages else ""
    headings = "".join(f"<th>{escape(str(k))}</th>" for k in fields)
    lines = []
    for row in rows[start:start+PAGE_SIZE]:
        cells = "".join("<td>" + ("—" if row.get(k) is None else escape(str(row[k]))) + "</td>" for k in fields)
        lines.append("<tr>" + cells + "</tr>")
    return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>核算结果 · V5.5</title>
<link rel="stylesheet" href="/v55-static/ui.css"><body class="preview"><section>
<h1>核算结果</h1><p>共 {len(rows)} 行 · 第 {page} / {pages} 页　
{link(page-1,"上一页")}　{link(page+1,"下一页")}　<a href="?sid={sid}&amp;format=csv">下载全部 CSV</a></p>
<div class="scroll"><table><thead><tr>{headings}</tr></thead><tbody>{"".join(lines)}</tbody></table></div>
</section></body></html>""")


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    upload_id: str = Field(pattern="^[0-9a-f]{32}$")
    sheet_name: str | None = Field(None, max_length=192)
    stake_unit: Literal["m", "km"]
    year: int | None = Field(None, ge=1900, le=2099)
    mapping: dict[str,str] = Field(default_factory=dict, max_length=512)


class ImportBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    display_name: str | None = Field(None, min_length=1, max_length=96)
    project_id: str | None = Field(None, min_length=1, max_length=96)
    expected_version: str | None = Field(None, min_length=1, max_length=96)
    sources: list[Selection] = Field(min_length=1)


class SheetReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    upload_id: str = Field(pattern="^[0-9a-f]{32}$")
    sheet_name: str | None = Field(None, max_length=192)


class Advice(SheetReference):
    columns: list[str] = Field(min_length=1, max_length=MAX_COLUMNS)


class Discard(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    upload_ids: list[str] = Field(min_length=1)


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str = Field(min_length=1, max_length=96)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    message: str = Field(min_length=1, max_length=12000)


async def _stream_turn(agent, sid, message):
    """A single POST owns both execution and the response. No polling or second dispatch."""
    send, receive = anyio.create_memory_object_stream(64)

    def progress(step):
        anyio.from_thread.run_sync(send.send_nowait, {"type":"step", "step":step})

    async def compute():
        async with send:
            try:
                result = await run_in_threadpool(agent.chat, message, session_id=sid, progress=progress)
                event = {"type":"result", "result":result}
            except (KeyError, FileNotFoundError):
                event = {"type":"error", "detail":"项目或会话不存在，请刷新后再试。"}
            except ValueError:
                event = {"type":"error", "detail":"请确认资料版本、会话状态和输入内容，刷新后查看历史记录。"}
            except Exception:
                event = {"type":"error", "detail":"本轮处理未完成，请刷新查看历史记录。"}
            try:
                await send.send(event)
            except anyio.BrokenResourceError:
                pass

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(compute)
        async with receive:
            async for event in receive:
                yield json.dumps(event,ensure_ascii=False,allow_nan=False,separators=(",",":")) + "\n"


def create_app(agent):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.add_middleware(LocalBoundary)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        return problem(422, "请求字段无效，请确认项目、问题长度或页码。")

    @app.exception_handler(ProjectIdentityError)
    async def mixed_projects(request, exc):
        return problem(422, "请核对项目标识。各行及同义列须一致且不含公式，涉及多个项目时请拆表导入。")

    @app.exception_handler(StaleVersion)
    async def stale(request, exc):
        return problem(409, str(exc))

    @app.exception_handler(SheetImportError)
    @app.exception_handler(TableSizeError)
    async def table_size(request, exc):
        return problem(422, str(exc))

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        if request.url.path.endswith("/chat"):
            return problem(409, "会话或资料可能已更新，请刷新后继续。问题需为 1 至 12000 字。")
        if request.url.path.startswith((API+"/projects", API+"/imports")):
            return problem(422, "请检查文件格式、大小、工作表、桩号单位和必填列。")
        return problem(422, "请检查项目、会话或结果版本。")

    @app.exception_handler(FileNotFoundError)
    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return problem(404, "找不到当前项目、会话或结果。")

    @app.get("/")
    def home():
        return FileResponse(UI/"index.html")

    @app.get("/v55-static/{name}")
    def static(name: str):
        if name not in ("ui.css","ui.js"):
            raise HTTPException(404, "文件不存在。")
        return FileResponse(UI/name)

    @app.get(API+"/health")
    def health():
        client = agent.client
        return {"version":VERSION, "multi_source":True, "live_steps":True,
                "mode":"qwen" if client else "offline", "model":MODEL if client else None,
                "import_check":True, "import_agent":isinstance(client, WorkbenchQwen),
                "auto_analysis":isinstance(client, WorkbenchQwen), "advice_columns":MAX_COLUMNS,
                "upload_limits_mib":{"project":PROJECT_MIB, "material":MATERIAL_MIB},
                "remaining_calls":max(0,client.limit-client.calls) if client else None}

    @app.get(API+"/projects")
    def projects():
        return {"projects":agent.projects()}

    @app.post(API+"/imports")
    async def stage(request: Request):
        return await run_in_threadpool(stage_upload, agent, request.headers["content-type"], await request.body())

    @app.post(API+"/imports/check")
    def check(batch: ImportBatch):
        return agent.imports.commit(**batch.model_dump(),preview=True)

    def advice_for(data):
        if not isinstance(agent.client, WorkbenchQwen):
            raise HTTPException(409, "离线模式可手动匹配字段并在本机预检。")
        try:
            return agent.imports.advise(**data.model_dump())
        except InferenceError as exc:
            if str(exc) == "quota":
                raise HTTPException(429, "模型调用次数已用完，可继续手动匹配和本机预检。") from None
            if str(exc) == "transport" or str(exc).startswith("http_"):
                raise HTTPException(503, "内网模型当前不可用，请使用本机预检或手动匹配。") from None
            raise HTTPException(502, "未取得可核验的映射建议。未更改字段，请手动匹配或继续本机预检。") from None

    @app.post(API+"/imports/analyze")
    def analyze_sheet(data: SheetReference):
        return advice_for(data)

    @app.post(API+"/imports/advice")
    def advise(data: Advice):
        return advice_for(data)

    @app.post(API+"/imports/commit")
    def commit(batch: ImportBatch):
        return agent.imports.commit(**batch.model_dump())

    @app.post(API+"/imports/discard")
    def discard(data: Discard):
        if not all(IDENTIFIER.fullmatch(key) for key in data.upload_ids):
            raise HTTPException(422, "无效的临时凭据。")
        agent.imports.discard(data.upload_ids)
        return {"ok":True}

    @app.post(API+"/projects")
    async def new_project(request: Request):
        return await run_in_threadpool(import_upload, agent, request.headers["content-type"], await request.body())

    @app.post(API+"/projects/{pid}/materials")
    async def material(pid: str, request: Request):
        if pid == "empty":
            raise HTTPException(422, "请先导入检测表，再为项目补充资料。")
        return await run_in_threadpool(import_upload, agent, request.headers["content-type"], await request.body(), pid)

    @app.get(API+"/sessions")
    def sessions(project_id: str):
        return {"sessions":agent.sessions(project_id)}

    @app.post(API+"/sessions")
    def new_session(data: Project):
        return {"session_id":agent.create_session(data.project_id), "project_id":data.project_id}

    @app.get(API+"/sessions/{sid}")
    def session(sid: str):
        return agent.session(sid)

    @app.post(API+"/sessions/{sid}/chat")
    def chat(sid: str, data: Message):
        return agent.chat(data.message, session_id=sid)

    @app.post(API+"/sessions/{sid}/chat/stream")
    def stream_chat(sid: str, data: Message):
        return StreamingResponse(_stream_turn(agent,sid,data.message), media_type="application/x-ndjson")

    @app.get(API+"/artifacts/{key}")
    def artifact(request: Request, key: str, sid: str, format: Literal["csv","json","html"], page: int = Query(1,ge=1)):
        if any(len(request.query_params.getlist(p)) > 1 for p in request.query_params):
            raise HTTPException(400, "请勿重复指定参数。")
        if not (IDENTIFIER.fullmatch(key) and IDENTIFIER.fullmatch(sid)):
            raise HTTPException(404, "找不到会话或结果。")
        result = agent.artifact(key, sid)
        if format == "json":
            return JSONResponse(result, headers={"Content-Disposition":f'attachment; filename="result-{key}.json"'})
        rows = result["rows"]
        fields = list(dict.fromkeys(k for row in rows for k in row))
        if format == "csv":
            return csv_export(rows, fields, key)
        return html_preview(rows, fields, sid, page)

    return app
