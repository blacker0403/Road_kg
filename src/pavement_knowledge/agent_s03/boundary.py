"""Local-only transport. Raw originals have a separate byte budget from JSON."""

import json
import re
from secrets import compare_digest

from starlette.datastructures import Headers, MutableHeaders

from ..agent_v5.orchestration_v5_5.private_qwen import _unique
from ..agent_v5.orchestration_v5_5.server import HEADERS, problem, same_origin
from ..agent_v5.orchestration_v5_5.sources import MIB, PROJECT_MIB

API = "/api/s03"
_UPLOAD = re.compile(API + "/drafts/[a-f0-9]{32}/files")


class Boundary:
    def __init__(self, app, token):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path, method = scope["path"], scope["method"]

        async def reject(code, detail):
            await problem(code, detail)(scope, receive, send)

        if not same_origin(scope, headers):
            return await reject(403, "仅允许本机同源访问。")
        if method not in {"GET", "POST", "HEAD"}:
            return await reject(405, "不支持该请求方法。")
        if path.startswith(API) and path != API + "/bootstrap":
            tokens = headers.getlist("x-s03-token")
            if len(tokens) != 1 or not compare_digest(tokens[0].encode(), self.token):
                return await reject(403, "会话已失效，请刷新本页。")
        size = headers.get("content-length")
        if size is not None and (
            len(headers.getlist("content-length")) != 1
            or not re.fullmatch("[0-9]{1,12}", size)
            or "transfer-encoding" in headers
        ):
            return await reject(400, "请求长度无效。")
        if method == "POST":
            upload = _UPLOAD.fullmatch(path)
            required = "application/octet-stream" if upload else "application/json"
            if (
                len(headers.getlist("content-type")) != 1
                or "content-encoding" in headers
                or headers["content-type"].split(";")[0].strip().lower() != required
            ):
                return await reject(415, "请检查上传格式。")
            limit = PROJECT_MIB * MIB if upload else 4 * MIB if path.endswith("/edit") else 65536
            if size and int(size) > limit:
                return await reject(413, "请求过大，请拆分后重试。")
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > limit:
                    return await reject(413, "请求过大，请拆分后重试。")
                body.extend(chunk)
                if not message.get("more_body"):
                    break
            if not body or (size and int(size) != len(body)):
                return await reject(400, "请求长度与实际内容不符。")
            if not upload:
                try:
                    json.loads(body, object_pairs_hook=_unique)
                except (ValueError, RecursionError):
                    return await reject(422, "请检查 JSON 格式和重复字段。")
            original = receive

            async def receive():
                if not body:
                    return await original()
                payload = bytes(body)
                body.clear()
                return {"type": "http.request", "body": payload, "more_body": False}

        started = False

        async def safe_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        try:
            await self.app(scope, receive, safe_send)
        except Exception:
            if started:
                raise
            await reject(500, "本机处理失败，请重读草稿或回执。")
