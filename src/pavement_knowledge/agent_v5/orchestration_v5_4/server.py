"""Local, separately launched V5.4 endpoints alongside the isolated, offline V5.3 workbench."""
from html import escape
import json
from urllib.parse import urlencode
from tempfile import mkdtemp
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from .. import server_uploads
from ..server_v5 import NewSession, create_agent_v5_app
from .preflight import isolated, preflight, state_root
from .runtime import AgentV5_4
from .schemas import Closed, ResumeRequest
from .sql_artifact import TableQuery, ingest_attached
from .task_ledger import VersionConflict, classify_edit

API = "/api/v5_4"
SESSION = API+"/sessions/{sid}"


class Chat(Closed):
    message: str = Field(min_length=1)
    expected_version: str | None = None
    table_query: TableQuery | None = None


def create_v5_4_app(*, db_dir=None, projects_root=None, mode=None, profile=None, transport=None, synthesize=None):
    root = state_root(db_dir or mkdtemp(prefix="roadkg-v54-server-"))
    projects = isolated(projects_root or root/"projects")
    preflight()
    app = create_agent_v5_app(db_dir=root,projects_root=projects,mode="offline",default_profile="offline",
                               enable_tracing=False,ledger_path=isolated(root/"legacy_interactive.sqlite3"))
    agent = AgentV5_4(db_dir=root,projects_root=projects,mode=mode,profile=profile,transport=transport,
                      session_store=app.state.agent.store,synthesize=synthesize)
    app.state.agent_v5_4 = agent
    app.title = "道路养护研究工作台 V5.4"

    @app.middleware("http")
    async def offline_legacy(request, call_next):
        path = request.url.path.rstrip("/")
        if request.method == "POST" and path.startswith("/api/v5/sessions/") and path.endswith(("/chat","/hitl/resume")):
            try:
                body = await request.json()
            except ValueError:
                return JSONResponse({"detail":"需要 JSON 请求"},status_code=422)
            if (not isinstance(body,dict) or body.get("mode") not in (None,"offline")
                    or body.get("profile") not in (None,"offline")):
                return JSONResponse({"detail":"独立工作台只启用离线旧接口"},status_code=403)
        return await call_next(request)

    @app.exception_handler(VersionConflict)
    async def conflict(_,exc):
        return JSONResponse({"detail":str(exc)},status_code=409)

    @app.get(API+"/health")
    def health():
        return dict(**agent.health,agent_version="5.4",mode=agent.client.mode,external_calls=0,
                    metrics=agent.recorder.summary(),status="ok")

    @app.post(API+"/sessions")
    def new_session(body:NewSession):
        return dict(session_id=agent.create_session(body.project_id),project_id=body.project_id)

    @app.post(API+"/projects/confirm_mapping")
    def confirm(body:server_uploads.NamedImport):
        path = server_uploads.staged_file(agent.manager,body)
        server_uploads._check_overrides("v54-import",body.metadata_overrides)
        for sheet in body.sheets:
            if sheet.highway_grade:
                server_uploads._check_overrides("v54-import",{"highway_grade":sheet.highway_grade})
        return ingest_attached(agent.manager,agent.artifacts,"v54-"+uuid4().hex,path,body.mapping,
                    overrides=body.metadata_overrides,sheets=body.sheets,purpose=body.purpose,
                    parameters=body.parameters,display_name=body.display_name)

    @app.post(SESSION+"/chat")
    async def chat(sid:str, body:Chat, request:Request):
        if await request.is_disconnected():
            raise HTTPException(499,"请求已取消")
        return await run_in_threadpool(agent.chat,body.message,session_id=sid,expected_version=body.expected_version,
                                       table_query=body.table_query)

    @app.post(SESSION+"/hitl/resume")
    async def resume(sid:str, body:ResumeRequest, request:Request):
        if await request.is_disconnected():
            raise HTTPException(499,"请求已取消")
        return await run_in_threadpool(agent.resume_hitl,sid,body)

    @app.get(SESSION+"/ledger")
    def ledger(sid:str):
        return agent.ledger(sid)

    @app.get(SESSION+"/candidates/{candidate_id}")
    def candidate(sid:str,candidate_id:str):
        return agent.candidate_preview(sid,candidate_id)

    @app.get(API+"/table.css")
    def table_css():
        return Response(TABLE_CSS,media_type="text/css")

    @app.get(API+"/artifacts/{artifact_id}")
    def artifact(artifact_id:str,format:Literal["json","csv","html"]="json",sid:str | None=None,download:bool=False,
                 page:int | None=Query(None,ge=1),page_size:int=Query(50,ge=1,le=200),
                 sort:str | None=None,order:Literal["asc","desc"]="asc"):
        try:
            h = agent.artifacts.handle(artifact_id)
            if not sid or h.session_id != sid:
                raise HTTPException(404,"找不到本会话产物")
            meta = agent._meta(sid)
            if (meta.project_id,meta.data_version) != (h.project_id,h.data_version):
                raise HTTPException(409,"产物绑定已过期")
            data = agent.artifacts.download(artifact_id,"csv" if format=="csv" else "json")
        except ValueError:
            raise HTTPException(409,"产物登记或 SHA-256 核验失败") from None
        checksum = h.csv_sha256 if format=="csv" else h.sha256
        if page is not None or sort is not None or format=="html":
            if format=="csv" or download:
                raise HTTPException(422,"下载保留原始已核验全表，分页仅用于预览")
            stored = json.loads(data)
            rows = stored["rows"]
            if sort:
                if not rows or sort not in rows[0] or any(isinstance(r[sort],(list,dict)) for r in rows):
                    raise HTTPException(422,"只能按结果表中的标量列排序")
                ranked = sorted((r for r in rows if r[sort] is not None),key=lambda r:r[sort],reverse=order=="desc")
                rows = ranked + [r for r in rows if r[sort] is None]
            first = ((page or 1)-1)*page_size
            if format=="html":
                return _preview(h,stored["metadata"],rows,first,page_size,sort,order)
            return dict(artifact_id=artifact_id,source_sha256=checksum,total_rows=len(rows),
                        classifier=classify_edit({"page","page_size","sort","order"}),rows=rows[first:first+page_size])
        headers = {"ETag":f'"{checksum}"',"X-Content-SHA256":checksum}
        if format=="csv" or download:
            headers["Content-Disposition"] = f'attachment; filename="v54-{artifact_id}.{format}"'
        return Response(data,media_type="application/json" if format=="json" else "text/csv",headers=headers)

    return app


# Served from the same origin. The inherited workbench CSP forbids inline styles and scripts.
TABLE_CSS = """
:root{font:16px/1.65 "PingFang SC","Microsoft YaHei",sans-serif;color:#183748;background:#fff}
body{margin:0;border-top:6px solid #006353}main{max-width:1440px;margin:auto;padding:clamp(16px,4vw,56px)}
header,nav{display:flex;align-items:center;justify-content:space-between;gap:18px;flex-wrap:wrap}
h1{font-size:clamp(23px,3vw,34px);line-height:1.3;margin:0}p{margin:12px 0 22px}
a{font-weight:600;color:#006353;text-underline-offset:4px}a:focus-visible,summary:focus-visible,
section:focus-visible{outline:3px solid #b97800;outline-offset:3px}
section{overflow:auto;max-height:62vh;border-bottom:2px solid #006353}table{border-spacing:0;min-width:100%}
th,td{text-align:right;padding:12px 16px;white-space:nowrap;font-variant-numeric:tabular-nums}
th{position:sticky;top:0;z-index:1;background:#16495a;color:white;font-size:.9rem}
td{border-bottom:1px solid #c1d2d6;background:white}tr:nth-child(even) td{background:#edf4f4}
th:first-child,td:first-child{position:sticky;left:0;text-align:left}th:first-child{z-index:2}
td.missing{color:#804500}details{max-width:44rem}summary{cursor:pointer;color:#006353}
nav{margin:14px 0}li,footer{font-size:.9rem}footer{margin-top:26px;color:#446170;overflow-wrap:anywhere}
@media print{section{overflow:visible;max-height:none}main{padding:0}nav{display:none}td,th{padding:4px}}
"""

LABELS = {"route_id":"路线","direction_code":"方向","lane_code":"车道","region_name":"片区",
          "record_count":"记录数","record_length_m":"记录长（米）","unique_length_m":"空间去重（米）",
          "lane_km":"车道公里","pci_missing_count":"缺 PCI","lane_missing_count":"缺车道",
          "pci_len_wmean":"长度加权 PCI","source_locators":"原行定位","segment_id":"单元",
          "mixed_pci_basis":"涉及多种 PCI 口径","pavement_type":"路面类型","pci_domain":"PCI 计算域",
          "before_method":"原工法","after_method":"试算工法","before_year":"原年度","after_year":"试算年度"}


def _preview(handle,meta,rows,first,size,sort,order):
    query = meta.get("query",{})
    group = query.get("group_by",[])
    metrics = [m["alias"] for m in query.get("metrics",[])]
    columns = list(dict.fromkeys([*group,*metrics,*(rows[0] if rows else ())]))
    if "segment_id" in columns and not query:
        columns.remove("segment_id")
        columns.insert(0,"segment_id")
    title = "情景调整明细" if "comparison" in meta else "分组统计"
    if query:
        title = f'{query["as_of_year"]} 年' + ("原始随件" if query["source_view"]=="raw_attached_rows" else "标准单元") + title
    def cell(value):
        if value is None:
            return '<td class="missing">未提供</td>'
        if type(value) is bool:
            return "<td>是</td>" if value else "<td>否</td>"
        if isinstance(value,list):
            contents = "<br>".join(escape(str(v)) for v in value)
            return f"<td><details><summary>核对 {len(value)} 行</summary>{contents}</details></td>"
        return "<td>"+escape(str(value))+"</td>"
    headings = "".join(f'<th scope="col">{escape(LABELS.get(k,k))}</th>' for k in columns)
    body = "".join("<tr>"+"".join(cell(row[k]) for k in columns)+"</tr>" for row in rows[first:first+size])
    if not body:
        body = f'<tr><td colspan="{max(1,len(columns))}">当前范围没有可显示的记录。</td></tr>'
    definitions = "".join(f"<li>{escape(v)}</li>" for v in meta.get("metric_definition",{}).values() if isinstance(v,str))
    notes = f"<h2>统计口径</h2><ul>{definitions}</ul>" if definitions else ""
    def link(page,label):
        args = dict(format="html", sid=handle.session_id, page=page, page_size=size, order=order)
        if sort:
            args["sort"] = sort
        return f'<a href="?{escape(urlencode(args))}">{label}</a>'
    session = escape(urlencode({"sid": handle.session_id}))
    page = first//size+1
    previous = link(page-1,"上一页") if first else ""
    following = link(page+1,"下一页") if first+size<len(rows) else ""
    return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><link rel="stylesheet" href="{API}/table.css"></head><body><main>
<header><h1>{escape(title)}</h1><nav><a href="?format=csv&amp;{session}">下载 CSV</a>
<a href="?download=true&amp;{session}">下载 JSON</a></nav></header>
{notes}<p>完整结果共 {len(rows)} 行。下载文件包含全部结果和原始精度。</p>
<section tabindex="0" aria-label="可滚动的结果表"><table><thead><tr>{headings}</tr></thead>
<tbody>{body}</tbody></table></section><nav>{previous}<span>第 {page} 页</span>{following}</nav>
<footer>已核验完整 JSON 文件的 SHA-256<br><code>{handle.sha256}</code></footer>
</main></body></html>""")

