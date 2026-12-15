import json

import duckdb
import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.api import query_assistant
from pavement_knowledge.api.main import create_app
from pavement_knowledge.api.query_assistant import AssistantUnavailable, OpenAIResponses
from pavement_knowledge.api.service import KnowledgeService


def test_responses_api_uses_configured_endpoint_and_validates_selection(monkeypatch):
    calls = []
    selection = ["车辙", "车辙"]

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 1234)

        def request(self, method, path, payload, headers):
            calls.append((method, path, json.loads(payload), headers))

        def getresponse(self):
            return self

        status = 200

        def read(self, limit):
            return json.dumps({"status": "completed", "output": [{
                "type": "message", "content": [{
                    "type": "output_text", "text": json.dumps({"selected": selection}),
                }],
            }]}).encode()

        def close(self):
            pass

    monkeypatch.setattr(query_assistant.http.client, "HTTPConnection", Connection)
    model = OpenAIResponses("http://127.0.0.1:1234/v1", "test-model", "test-key")
    assert model.select("test", "说明", {"terms": []}, {"车辙"}, 4) == ["车辙"]
    method, path, body, headers = calls[0]
    assert (method, path) == ("POST", "/v1/responses")
    assert body["store"] is False and body["text"]["format"]["strict"] is True
    assert headers["Authorization"] == "Bearer test-key"
    selection.append("编造的术语")
    with pytest.raises(AssistantUnavailable, match="invalid_selection"):
        model.select("test", "说明", {}, {"车辙"}, 4)


@pytest.mark.parametrize("provider_fails", [False, True])
def test_opt_in_query_keeps_private_data_and_citations_local(tmp_path, monkeypatch, provider_fails):
    provider_calls = []
    retrieval_calls = []

    class Provider:
        model = "test-model"

        def select(self, task, instructions, payload, allowed, limit):
            provider_calls.append((task, payload))
            if provider_fails:
                raise AssistantUnavailable("timeout")
            return ["车辙"] if task == "roadkg_query_terms" else ["E2"]

    def retrieve(service, request, *, text=None, limit, clause_terms=()):
        retrieval_calls.append((request.text, request.segment_id, request.cutoff, clause_terms))
        return {
            "road_context": {"segments": []},
            "graph": {"status": "ok", "paths": []},
            "parsed": {"indicators": ["RDI"]},
            "inspection_history": [{
                "segment_id": request.segment_id, "evaluation_year": 2023, "rdi": 97.33,
                "source_table_type": "PQI", "source_record_id": "SREC_PRIVATE",
                "source_locator": "private/survey.xlsx#sheet=S!5",
            }],
            "retrieved_clauses": [{"id": "CLS_PRIVATE", "raw_text": "私有规范原文", "standard": "STD"}],
            "retrieved_cases": [], "rule_trace": [], "conflicts": [],
            "evidence_sources": [{"id": "SREC_PRIVATE", "locator": "private/survey.xlsx#sheet=S!5"}],
            "missing_information": ["缺少定案资料"],
        }

    monkeypatch.setattr(OpenAIResponses, "from_env", classmethod(lambda cls, root: Provider()))
    monkeypatch.setattr(KnowledgeService, "taxonomy", [])
    monkeypatch.setattr(KnowledgeService, "concepts", {"distress_types": [], "performance_indicators": []})
    monkeypatch.setattr(KnowledgeService, "_run_retrieval", retrieve)
    request = {
        "text": "内部项目代号 SECRET K885+800 查询2023年 RDI 和路面凹槽规范",
        "segment_id": "PRIVATE_SEGMENT", "as_of_date": "2023-12-31",
    }
    with TestClient(create_app(tmp_path)) as client:
        baseline = client.post("/api/v1/get_knowledge_context", json=request).json()
        assert "llm" not in baseline["data"] and not provider_calls
        response = client.post("/api/v1/get_knowledge_context", json=request | {"llm_assist": True})
        assert response.status_code == 200
        result = response.json()

    sent = json.dumps(provider_calls, ensure_ascii=False)
    for private in ("SECRET", "PRIVATE_SEGMENT", "K885", "2023", "97.33", "SREC_PRIVATE", "CLS_PRIVATE", "私有规范原文", "private/survey.xlsx"):
        assert private not in sent
    assert retrieval_calls[-1][:3] == (request["text"], request["segment_id"], request["as_of_date"])
    assert result["source_ids"] == baseline["source_ids"]
    assistant = result["data"]["llm"]
    assert assistant["answer"]["limitations"] == ["缺少定案资料"]
    if provider_fails:
        assert retrieval_calls[-1][3] == ()
        assert assistant["query_enhancement"]["status"] == "unavailable"
        assert assistant["answer"]["status"] == "local"
        assert assistant["answer"]["model_status"] == "unavailable"
        assert len(provider_calls) == 1
        assert "97.33" in assistant["answer"]["items"][0]["text"]
    else:
        assert retrieval_calls[-1][3] == ("车辙",)
        assert assistant["query_enhancement"]["terms"] == ["车辙"]
        assert assistant["answer"]["items"][0]["sources"][0]["id"] == "CLS_PRIVATE"
        assert assistant["answer"]["status"] == "assisted"
        assert assistant["answer"]["model_status"] == "completed"


def test_lengths_keep_same_name_routes_separate_and_cited(tmp_path, monkeypatch):
    routes = [
        {"route_id": "R1", "display_name": "同名 R1", "route_length_km": 12.3,
         "source_record_id": "S1", "source_locator": "book.xlsx!A1"},
        {"route_id": "R2", "display_name": "同名 R2", "route_length_km": 45.6,
         "source_record_id": "S2", "source_locator": "book.xlsx!A2"},
    ]

    def retrieve(service, request, *, limit, clause_terms=()):
        return {
            "road_context": {"routes": routes, "segments": []}, "parsed": {},
            "graph": {"status": "not_routed", "paths": []}, "inspection_history": [],
            "retrieved_clauses": [], "retrieved_cases": [], "rule_trace": [],
            "missing_information": ["路线名称有歧义，请指定管养区段"],
            "evidence_sources": [{"id": row["source_record_id"]} for row in routes],
        }

    class Provider:
        model = "test-model"

        def select(self, task, instructions, payload, allowed, limit):
            assert task == "roadkg_answer_evidence"
            return ["E1"]

    monkeypatch.setattr(OpenAIResponses, "from_env", classmethod(lambda cls, root: Provider()))
    monkeypatch.setattr(KnowledgeService, "taxonomy", [])
    monkeypatch.setattr(KnowledgeService, "concepts", {"distress_types": [], "performance_indicators": []})
    monkeypatch.setattr(KnowledgeService, "_run_retrieval", retrieve)
    with TestClient(create_app(tmp_path)) as client:
        query = {"text": "同名路段长度是多少？"}
        for assist in (False, True):
            result = client.post("/api/v1/get_knowledge_context", json=query | {"llm_assist": assist}).json()
            assert result["status"] == "ok"
            assert result["data"]["route_lengths"] == routes
            if assist:
                cards = result["data"]["llm"]["answer"]["items"]
                assert [card["sources"][0]["id"] for card in cards] == ["S1", "S2"]
        strict = client.post("/api/v1/get_knowledge_context", json=query | {
            "knowledge_time_mode": "strict_as_of", "as_of_date": "2023-12-31",
        }).json()
        assert "route_lengths" not in strict["data"]


@pytest.mark.parametrize("model_status", ["completed", "not_configured", "unavailable", "no_selection"])
def test_route_question_returns_cited_answers_and_explains_model_status(tmp_path, monkeypatch, model_status):
    calls = []
    route = {"route_id": "R1", "display_name": "测试路段", "lane_count": 6,
             "source_record_id": "SREC_PRIVATE", "source_locator": "private/route.xlsx!J2"}

    class Provider:
        model = "test-model"

        def select(self, task, instructions, payload, allowed, limit):
            calls.append(task)
            sent = json.dumps(payload, ensure_ascii=False)
            for private in ("测试路段", "SREC_PRIVATE", "private/", "注浆", "薄层罩面"):
                assert private not in sent
            if model_status == "unavailable":
                raise AssistantUnavailable("timeout")
            return ["E1"] if model_status == "completed" else []

    def retrieve(service, request, *, limit, clause_terms=()):
        return {
            "as_of_date": request.cutoff, "road_context": {"routes": [route], "segments": []},
            "parsed": {"route_ids": ["R1"]}, "graph": {"status": "not_routed", "paths": []},
            "inspection_history": [], "retrieved_clauses": [], "retrieved_cases": [],
            "rule_trace": [], "missing_information": [],
            "evidence_sources": [{"id": route["source_record_id"], "locator": route["source_locator"]}],
        }

    provider = None if model_status == "not_configured" else Provider()
    monkeypatch.setattr(OpenAIResponses, "from_env", classmethod(lambda cls, root: provider))
    monkeypatch.setattr(KnowledgeService, "taxonomy", [])
    monkeypatch.setattr(KnowledgeService, "concepts", {"distress_types": [], "performance_indicators": []})
    monkeypatch.setattr(KnowledgeService, "_run_retrieval", retrieve)
    with duckdb.connect() as db:
        db.execute("""CREATE TABLE maintenance_events (
            route_id VARCHAR, reported_year BIGINT, raw_measure_name VARCHAR, event_status VARCHAR,
            sample_source_locator VARCHAR
        )""")
        db.executemany("INSERT INTO maintenance_events VALUES (?, ?, ?, ?, ?)", [
            ("R1", 2020, "过早标注", "reported", "private/events.xlsx!D1"),
            ("R1", 2021, "注浆", "reported", "private/events.xlsx!D2"),
            ("R1", 2024, "薄层罩面", "conflict", "private/events.xlsx!D3"),
            ("R1", 2025, "薄层罩面", "conflict", "private/events.xlsx!D3"),
            ("R1", 2026, "当年标注", "reported", "private/events.xlsx!D4"),
            ("R2", 2025, "其他路线标注", "reported", "private/events.xlsx!D5"),
        ])
        monkeypatch.setattr(KnowledgeService, "db", db)
        with TestClient(create_app(tmp_path)) as client:
            query = {"text": "测试路段是几车道的道路，公路等级如何？最近五年有哪些养护历史？",
                     "llm_assist": True, "as_of_date": "2026-12-02"}
            response = client.post("/api/v1/get_knowledge_context", json=query)
            assert response.status_code == 200
            data = response.json()["data"]
            assert data["route_profiles"][0]["lane_count"] == 6
            assert data["route_profiles"][0]["highway_grade"] is None
            history = data["route_maintenance"]
            assert (history["start_year"], history["end_year"], history["total_groups"]) == (2021, 2025, 3)
            assert [(r["reported_year"], r["event_status"]) for r in history["groups"]] == [
                (2025, "conflict"), (2024, "conflict"), (2021, "reported"),
            ]
            answer = data["llm"]["answer"]
            assert answer["model_status"] == model_status
            assert [card["kind"] for card in answer["items"]] == ["路线档案"] + ["路线养护标注"] * 3
            assert "6 车道" in answer["items"][0]["text"]
            assert answer["items"][1]["sources"][0]["locator"] == "private/events.xlsx!D3"
            assert "当前路线档案缺少可核实的公路技术等级" in answer["limitations"]
            assert calls == ([] if provider is None else ["roadkg_answer_evidence"])

            strict = client.post("/api/v1/get_knowledge_context", json=query | {
                "knowledge_time_mode": "strict_as_of",
            }).json()["data"]
            assert not {"route_profiles", "route_maintenance"} & strict.keys()
            strict_answer = strict["llm"]["answer"]
            assert strict_answer["status"] == "no_evidence"
            assert strict_answer["model_status"] == ("not_configured" if provider is None else "no_evidence")
            assert strict_answer["limitations"]
            assert calls == ([] if provider is None else ["roadkg_answer_evidence"])
