"""Offline safety and workflow regression. No real provider calls in this suite."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_client.context import redact, restore
from pavement_knowledge.agent_client.conversation import Assistant, Turn, bind
from pavement_knowledge.agent_client.model import (
    Choice,
    DeepSeek,
    Operation,
    Pause,
)
from pavement_knowledge.agent_client.server import create_app
from pavement_knowledge.agent_client.workspace import Workspace

ROOT = Path(__file__).resolve().parents[2]


class Scripted:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.cards = []

    async def choose(self, card):
        self.cards.append(card)
        return Choice.model_validate(next(self.replies))

    def status(self):
        return {"ready": False, "used": 0, "limit": None}


@pytest.fixture(scope="module")
def ws():
    if not list((ROOT / "databases/agent/h4_versions").glob("*.json")):
        pytest.skip("requires registered local H4 plan")
    return Workspace(ROOT)


def events(agent, question="", **kwargs):
    t = Turn(
        plan=agent.ws.folder.name,
        question=question,
        preview=redact(agent.ws, question) if question else "",
        **kwargs,
    )

    async def collect():
        return [e async for e in agent.events(t)]

    return asyncio.run(collect())


def test_quota_is_persistent_and_atomic(tmp_path):
    cap = 20
    gateway = DeepSeek(tmp_path, limit=cap)

    def attempt(n):
        try:
            return gateway.reserve({"n": n})
        except Pause:
            return None

    with ThreadPoolExecutor(8) as pool:
        slots = list(pool.map(attempt, range(35)))
    assert sorted(n for n in slots if n) == list(range(1, cap + 1))
    with pytest.raises(Pause):
        DeepSeek(tmp_path, limit=cap).reserve({})
    with sqlite3.connect(gateway.path) as db:
        assert db.execute("SELECT count(*) FROM calls WHERE outcome='reserved'").fetchone()[0] == cap


def test_uncapped_workspace_keeps_history_and_can_roll_back(tmp_path):
    from pavement_knowledge.agent_client.model import MODEL, PROVIDER

    folder = tmp_path / "databases/agent_client"
    folder.mkdir(parents=True)
    history = folder / "trial_20261213.sqlite3"
    history.write_bytes(b"read-only history")
    m = DeepSeek(tmp_path)
    with ThreadPoolExecutor(6) as pool:
        assert sorted(pool.map(m.reserve, range(25))) == list(range(1, 26))
    assert DeepSeek(tmp_path).status()["used"] == 25
    assert m.status()["limit"] is None and history.read_bytes() == b"read-only history"
    local = DeepSeek(tmp_path, local_only=True)
    local.settings = {"model": MODEL, "base_url": PROVIDER, "api_key": "test"}
    assert not local.status()["ready"] and local.status()["local_only"]
    with pytest.raises(Pause):
        asyncio.run(local.choose({}))
    assert local.status()["used"] == 25


@pytest.mark.parametrize(
    "op",
    [
        {"tool": "shell"},
        {"tool": "annual", "path": "not_allowed"},
        {"tool": "query", "group": "owner"},
        {"tool": "query", "lt": 45},
        {"tool": "methods", "index": 0},
        {"tool": "trial", "filters": ["safety"]},
    ],
)
def test_reject_unavailable_model_actions(op):
    with pytest.raises(ValidationError):
        Operation.model_validate(op)


def test_provider_boundary(tmp_path, monkeypatch):
    from pavement_knowledge.agent_client.model import MODEL, PROVIDER

    m = DeepSeek(tmp_path)
    m.settings = {"model": MODEL, "base_url": PROVIDER, "api_key": "test"}
    calls = []

    async def post(self, url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            data = {"choices": [{"message": {"content": '{"answer":"一\n二"}'}}]}
            return httpx.Response(200, json=data, request=httpx.Request("POST", url))
        raise httpx.ConnectTimeout("secret_response")

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert asyncio.run(m.choose({})).answer == "一\n二"
    with pytest.raises(Pause) as exc:
        asyncio.run(m.choose({}))
    assert "secret_response" not in str(exc.value) and len(calls) == 2 and m.status()["used"] == 2
    m.settings["base_url"] = "http://localhost"
    with pytest.raises(Pause):
        asyncio.run(m.choose({}))
    assert m.status()["used"] == 2


def test_no_hidden_provider_when_local(ws):
    agent = Assistant(ws, Scripted())
    for key in [
        "overview",
        "safety",
        "blocked",
        "repair",
        "decline",
        "projects",
        "daily",
        "annual",
        "rolling",
        "materials",
        "trial",
        "standards",
        "methods",
        "detail",
    ]:
        ev = events(agent, action=key)
        assert ev[-1]["type"] == "done" and ev[-2]["result"]["tool"] == key
    assert not agent.model.cards


@pytest.mark.parametrize(
    "text", ["请给联系人打电话", "承包公司意见", "data/raw/abc.xlsx", "P-abcdef0123456789", "粘贴条文原文"]
)
def test_redaction_refuses_identifiers(ws, text):
    with pytest.raises(Pause):
        redact(ws, text)


@pytest.mark.parametrize("code", ["JTG 5142-2019", "JTG/T 5142-01-2021", "JTG 5210-2018"])
def test_bare_jtg_code_survives_redaction_and_gateway(ws, code):
    from pavement_knowledge.agent_client_evaluation.gateway import validate_card

    preview = redact(ws, code)
    assert preview == code.replace("JTG/T", "JTG-T")
    validate_card({"task": preview})


@pytest.mark.parametrize("question", [
    "《公路沥青路面养护技术规范》JTG 5142-2019 与日常巡查在病害处治分级上如何配合？",
    "按JTG 5142-2019 如何开展预防性养护？",
])
def test_jtg_code_after_chinese_text(ws, question):
    assert redact(ws, question) == question.replace("《", "").replace("》", "")


@pytest.mark.parametrize("number", [
    "1234-5678", "020-88888888", "138-1234-5678", "JTG 5142-2019 020-88888888",
    "A1JTG 5142-2019", "FOO_JTG 5142-2019", "编号 1234-5678",
])
def test_jtg_exception_does_not_allow_phone_or_identifier(ws, number):
    with pytest.raises(Pause):
        redact(ws, number)


def test_redacted_question_and_list_expansion(ws):
    raw = "广云 G80 下行 B 车道 K55+500，预算8.6万元"
    public = redact(ws, raw)
    assert not any(v in public for v in ("广云", "G80", "下行", "车道 K", "55", "8.6"))
    assert (
        restore(ws, "路段B、F、G和路段D和E。") == "云罗 G2518、云罗 S51、河惠莞 S6和新阳东 S14和新阳西 S14。"
    )
    assert "5310" in redact(ws, "JTG/T 5310 的项目库依据在哪？")


@pytest.mark.parametrize("q", ["S14有哪些需求", "云罗巡查窗口"])
def test_ambiguous_routes_pause_before_llm(ws, q):
    model = Scripted()
    first = events(Assistant(ws, model), q)[0]
    assert first["type"] == "clarify" and len(first["choices"]) == 2 and not model.cards
    t = Turn(plan=ws.folder.name, question=q, clarified=first["choices"][1]["id"])
    assert bind(ws, t) is None and t.route == t.clarified


def test_context_and_lookup(ws):
    m = Scripted(
        {"actions": [{"tool": "safety"}]},
        {"answer": "请核查现场。[E1]"},
        {"actions": [{"tool": "detail"}]},
        {"answer": "追查处治回执。[E1]"},
        {"answer": "核实现场和回执。[E1]"},
    )
    agent = Assistant(ws, m)
    ev = events(agent, "广云安全线索列前五项")
    first = next(e["result"] for e in ev if e["type"] == "result")
    assert len(first["rows"]) == 5 and "44" in first["answer"]
    t = {**ev[-1]["context"], "memory": ev[-1]["memory"]}
    t.pop("plan")
    follow = events(agent, "第一处为什么要复核？", **t)
    detail = next(e["result"] for e in follow if e["type"] == "result")
    assert "K55+500" in detail["title"] and "坑槽" in detail["answer"]
    assert any("AB370" in src for src in detail["sources"])
    edited = events(agent, "压缩为一句", memory=follow[-1]["memory"])
    assert edited[-1]["answer"] == "核实现场和回执。"
    assert m.cards[2]["memory"] and m.cards[2]["selection"]
    wire = json.dumps(m.cards, ensure_ascii=False)
    assert all(s not in wire for s in ("广云", "G80", "K55", "AB370", "SREC", "data/raw", "0.09", "P-"))


def test_cross_filter_scope_and_no_leak(ws):
    op = {"tool": "query", "group": "route", "filters": ["projects", "safety"], "sort": "ratio"}
    m = Scripted({"actions": [op]}, {"answer": "共有 5 个路段。[E1]"})
    ev = events(Assistant(ws, m), "哪些路段有交集，按占比排序")
    r = next(e["result"] for e in ev if e["type"] == "result")
    assert sum(int(x["cells"][1]) for x in r["rows"]) == 95
    assert r["rows"][0]["cells"][:4] == ["广云 G80", "23", "758", "3.03%"]
    assert len(r["rows"][0]["examples"]) == 23
    assert not any("K55" in str(x) or "广云" in str(x) for x in m.cards)
    assert m.cards[-1]["observations"]["E1"]["有匹配的组数"] == 5
    t = Turn(plan=ws.folder.name, question="比较广云和新博")
    bind(ws, t)
    assert len(ws.query(Operation(**op), t.route)["rows"]) == 2


@pytest.mark.parametrize("answer", ["重叠的路段共有6个路段。", "占比为75.02% [E1]"])
def test_inconsistent_counts_withheld(ws, answer):
    m = Scripted({"actions": [{"tool": "query", "filters": ["safety", "projects"]}]}, {"answer": answer})
    ev = events(Assistant(ws, m), "比较重叠占比")
    assert ev[-1]["withheld"] and not ev[-1]["memory"]


def test_multiple_rounds_and_uncited_action_guards(ws):
    m = Scripted(
        {"actions": [{"tool": "overview"}, {"tool": "annual"}]},
        {"actions": [{"tool": "materials"}]},
        {"answer": "核上年执行。[E3]"},
    )
    ev = events(Assistant(ws, m), "准备一份决策例会简报")
    assert len(m.cards) == 3 and len(m.cards[1]["observations"]) == 2 and ev[-1]["type"] == "done"
    assert not m.cards[0]["memory"]
    for response in (
        {"answer": "已派工"},
        {"answer": "依据 [E9]"},
        {"actions": [{"tool": "trial"}]},
        {"actions": [{"tool": "query", "metric": "sri", "lt": 90}]},
    ):
        assert events(Assistant(ws, Scripted(response)), "看看路况")[-1]["type"] == "pause"


def test_isolation_and_budget_never_change_draft(ws):
    u = ws.items("blocked", "")[0]
    result = ws.run("methods", ref=u["segment_id"])
    assert result["signals"] == ["isolated"] and not result["rows"]
    assert not ws.run("trial", route=u["route_id"])["rows"]
    orig = ws.run("trial")
    altered = ws.run("trial", budget=55750)
    assert orig["rows"][1]["cells"][1] == "2" and altered["rows"][1]["cells"][4] == "-1000.00"
    assert ws.run("trial") == orig and ws.s["released"] is False
    assert "2031" in ws.run("rolling")["answer"]


def test_asgi_origin_preview_and_stream(ws):
    model = Scripted({"answer": "先明确目标。"})
    app = create_app(ROOT, model=model)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as c:
            meta = (await c.get("/api/workspace")).json()
            body = {"plan": meta["plan"], "question": "帮我设计讨论提纲"}
            assert (await c.post("/api/turn", json=body)).status_code == 403
            c.headers["x-workspace"] = meta["token"]
            assert (
                await c.post("/api/turn", json=body, headers={"origin": "https://example.com"})
            ).status_code == 403
            assert '"pause"' in (await c.post("/api/turn", json=body)).text
            assert not model.cards
            body["preview"] = (await c.post("/api/preview", json=body)).json()["text"]
            r = await c.post("/api/turn", json=body)
            assert [json.loads(ln)["type"] for ln in r.text.splitlines()] == [
                "step",
                "step",
                "done",
                "status",
            ]
            assert (await c.get("/annual")).status_code == 200

    asyncio.run(check())


@pytest.mark.parametrize("suffix", ["规范", "标准", "指南", "规程", "手册", "定额", "办法"])
def test_public_titles_and_domain_terms_keep_identifiers_private(ws, suffix):
    from pavement_knowledge.agent_client_evaluation.gateway import validate_card

    terms = "Novachip SUPERPAVE microSURFACING AASHTO Asphalt Pavement Maintenance OGFC-10"
    text = redact(ws, f"《公路沥青路面养护{suffix}》 {terms} 广云 G80 下行 B 车道 K55+500，预算￥386.2")
    assert f"公路沥青路面养护{suffix}" in text and terms in text and "《" not in text
    assert not any(v in text for v in ("广云", "G80", "K55", "386.2"))
    validate_card({"task": text}, [r["owner"] for r in ws.routes.values()])


@pytest.mark.parametrize(
    "text",
    [
        "《内部施工记录》", "《公路养护规范》条文原文", "《公路养护规范》第十二条规定",
        "Novelty", "NovachipExtra", "Microsurfacing1", "ABCDEFGHIJKL", "AB12CD34EF56",
        "PCI_ID", "PCI/RDI", r"PCI\RDI", "123+456", "省道", "123－456", "123-456",
    ],
)
def test_domain_allowlist_does_not_bypass_redaction(ws, text):
    with pytest.raises(Pause):
        redact(ws, text)


@pytest.mark.parametrize("term", ["规范", "标准", "指南", "规程", "版本", "修编"])
def test_publication_year_is_not_a_plan_year(ws, term):
    assert bind(ws, Turn(plan=ws.folder.name, question=f"2019 年的{term}有哪些变化？")) is None
    with pytest.raises(Pause, match="年度"):
        bind(ws, Turn(plan=ws.folder.name, question="查 2019 年计划"))


@pytest.mark.parametrize(
    "text",
    [
        "《李工138 1234 5678养护手册》", "询价138-1234-5678", "《公路张三养护手册》",
        "《公路李工138 1234 5678技术规范》", "《公路养护ABC123规程》", "《公路养护1234办法》",
        "《公路养护内部编号手册》", "《私人养护手册》", "《JTG 5210—2018 王工养护标准》",
    ],
)
def test_review_private_titles_and_split_phones_are_refused(ws, text):
    with pytest.raises(Pause):
        redact(ws, text)


@pytest.mark.parametrize(
    "title",
    [
        "公路技术状况评定标准", "城镇道路养护技术规范", "水泥混凝土路面养护指南",
        "沥青路面施工技术规程", "JTG 5210—2018 公路技术状况评定标准",
        "JTG/T 5142-01—2021 公路沥青路面预防养护技术规范",
    ],
)
def test_review_public_technical_title_projection(ws, title):
    assert redact(ws, f"请解释《{title}》") == "请解释" + title.replace("JTG/T", "JTG-T")


def test_review_legacy_rewrite_is_bound_to_previous_annual_receipt(ws):
    model = Scripted(
        {"actions": [{"tool": "annual"}]},
        {"answer": "核验列入0项。[E1]"},
        {"answer": "核验列入999项。[E1]"},
    )
    agent = Assistant(ws, model)
    first = events(agent, "核对年度资源")[-1]
    rewrite = events(agent, "压缩为一句", memory=first["memory"])[-1]
    assert model.cards[-1]["memory"][-1]["local"][0]["核验列入"] == 0
    assert rewrite["withheld"] and "999" not in rewrite["answer"]
