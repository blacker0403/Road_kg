from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.api.main import create_app
from pavement_knowledge.api.standard_graph import StandardGraphUnavailable


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client():
    with TestClient(create_app(ROOT)) as test_client:
        yield test_client


def test_standard_graph_demo_routes_validate_requests(client, monkeypatch):
    graph = client.app.state.knowledge.standard_graph
    received = []

    def neighborhood(node_id, include_candidates):
        received.append((node_id, include_candidates))
        return {"anchor_id": node_id, "edges": []}

    monkeypatch.setattr(graph, "neighborhood", neighborhood)
    html = client.get("/").text
    assert html.count('data-view="graph"') == html.count('id="graph-map"') == 1
    assert 'data-view="standard-graph"' not in html
    assert all(f'data-graph-mode="{mode}"' in html for mode in ("standards", "paths"))
    assert client.get("/app/standard_graph.js").status_code == 200
    assert client.get("/app/dashboard.js").status_code == 200
    assert client.get("/app/experiment_results.js").status_code == 200
    assert 'id="integrated-enhance-btn"' in html
    assert 'name="query_enhance"' in html
    url = "/api/v1/retrieve_standard_graph"
    reply = client.post(url, json={"node_id": "CLS_1"})
    assert reply.status_code == 200 and reply.json()["data"]["anchor_id"] == "CLS_1"
    assert client.post(url, json={"node_id": "CLS_1", "include_candidates": True}).status_code == 200
    assert client.post(url, json={"node_id": "CLS_1", "include_candidates": "true"}).status_code == 422
    assert client.post(url, json={"node_id": "无效"}).status_code == 422
    assert client.post(url, json={"node_id": "CLS_1", "as_of_date": "2024-01-01"}).status_code == 422
    assert received == [("CLS_1", False), ("CLS_1", True)]
    assert client.post("/api/v1/search_standard_graph", json={"text": "   "}).status_code == 422


def test_standard_graph_reports_partial_snapshot_and_unavailable_graph(client, monkeypatch):
    graph = client.app.state.knowledge.standard_graph
    monkeypatch.setattr(graph, "catalog", lambda: {
        "vector_status": "unavailable", "vector_message": "向量快照暂不可用", "standards": [],
    })
    reply = client.get("/api/v1/standard_graph_catalog")
    assert reply.status_code == 200
    assert reply.json()["status"] == "partial"

    def unavailable(*args):
        raise StandardGraphUnavailable("规范图谱暂不可用")

    monkeypatch.setattr(graph, "evidence", unavailable)
    reply = client.post("/api/v1/get_standard_graph_evidence", json={"node_id": "CLS_1"})
    assert reply.status_code == 503
    assert reply.json()["message"] == "规范图谱暂不可用"


def test_standard_graph_search_supports_query_enhancement(client, monkeypatch):
    from pavement_knowledge.llm import query_enhancer

    monkeypatch.setattr(query_enhancer, "build_deepseek_chat_model", lambda *a, **kw: None)
    graph = client.app.state.knowledge.standard_graph
    calls = []

    def fake_search(text, standard, limit, *, rewritten_queries=()):
        calls.append((text, standard, limit, list(rewritten_queries)))
        return "normative_test", [{"clause_id": "C1", "standard_code": "JTG 5210-2018", "clause_number": "表4.0.2", "score": 0.9, "text": "RQI"}]

    monkeypatch.setattr(graph, "search", fake_search)
    resp = client.post(
        "/api/v1/search_standard_graph",
        json={"text": "微表处 RQI 指标", "llm_assist": True, "limit": 5},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["query_enhancement"]["status"] == "local"
    assert calls and len(calls[0][3]) >= 1
