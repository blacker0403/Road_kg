"""Tests for DeepSeek + LangGraph RAG orchestration, privacy isolation, fallback, and citation verification."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage

from pavement_knowledge.config import find_project_root
from pavement_knowledge.llm.deepseek_client import disable_langsmith_tracing, strip_think_tags
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.langchain_orchestrator import (
    LangChainKnowledgeOrchestrator,
    SynthesizedAnswer,
    verify_and_finalize_answer,
)
from pavement_knowledge.retrieval.normative_index_v2 import NormativeIndexV2


class _FakeLLM:
    def __init__(self, *, fail: bool = False, fabricate_citation: bool = False) -> None:
        self.fail = fail
        self.fabricate_citation = fabricate_citation
        self.calls: list[str] = []
        self.model_name = "fake-deepseek"

    def bind(self, **kwargs):
        return self

    def invoke(self, messages):
        joined = "\n".join(str(m.content) for m in messages)
        self.calls.append(joined)
        if self.fail:
            raise RuntimeError("simulated api outage")
        if "QueryPlan" in joined:
            return AIMessage(
                content=json.dumps(
                    {
                        "intents": ["normative_clause", "applicability_check"],
                        "rewritten_normative_queries": ["微表处 适用条件 路况指标"],
                        "target_standard": None,
                        "target_pavement_type": "asphalt",
                        "needs_engineering_facts": True,
                        "needs_graph": False,
                        "needs_cases": False,
                        "needs_rules": True,
                    },
                    ensure_ascii=False,
                )
            )
        cite = "[E1] [E99]" if self.fabricate_citation else "[E1]"
        return AIMessage(
            content=f"<think>internal reasoning</think>\n"
            + json.dumps(
                {
                    "answer_markdown": f"根据规范与规则核查，结论见 {cite}。",
                    "cited_evidence_ids": ["E1", "E99"] if self.fabricate_citation else ["E1"],
                    "unanswered_aspects": [],
                },
                ensure_ascii=False,
            )
        )


def test_langsmith_suppression_and_think_tag_stripping(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.delenv("PK_ALLOW_LANGSMITH", raising=False)
    disable_langsmith_tracing()
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"
    assert strip_think_tags("<think>abc</think>\n{\"a\": 1}") == '{"a": 1}'


def test_citation_verifier_blocks_fabricated_evidence():
    cards = [
        {"id": "E1", "kind": "规范条款", "privacy_scope": "public_normative", "text": "表8.4.1 微表处适用指标"},
    ]
    ans = SynthesizedAnswer(
        answer_markdown="适用条件见 [E1]，补充阈值见 [E99]。",
        cited_evidence_ids=["E1", "E99"],
        unanswered_aspects=[],
    )
    out = verify_and_finalize_answer(
        ans, cards, privacy_mode="normative_synthesis", missing_information=[], conflicts=[]
    )
    assert out["grounding_verified"] is False
    assert out["invalid_citations_blocked"] == ["E99"]
    assert "[E99]" not in out["answer_markdown"]
    assert "[未核实引用已拦截]" in out["answer_markdown"]
    assert out["cited_evidence_ids"] == ["E1"]


def test_orchestrator_privacy_fallback_and_strict_cutoff():
    root = find_project_root()
    engine = Retrieval(root)
    index_v2 = NormativeIndexV2(root)
    try:
        # 1. Privacy & rule preservation in normative_synthesis mode
        fake_llm = _FakeLLM(fail=False)
        orch = LangChainKnowledgeOrchestrator(engine, index_v2, llm_client=fake_llm)
        res = orch.run(
            {
                "text": "请查询 S51_YUNLUO K36+400 到 K36+500 2023年检测指标并校核普通微表处适用条件",
                "segment_id": "S51_YUNLUO_UP_A_36400_36500",
                "treatment_id": "TRT_MICRO_SURFACING",
                "as_of_date": "2023-12-31",
                "knowledge_time_mode": "retrospective",
                "limit": 5,
                "llm_assist": True,
                "privacy_mode": "normative_synthesis",
                "use_v2_index": True,
                "use_reranker": False,
            }
        )
        sent_to_llm = "\n".join(fake_llm.calls)
        assert "S51_YUNLUO_UP_A_36400_36500" not in sent_to_llm
        assert "K36+400" not in sent_to_llm
        assert "xlsx" not in sent_to_llm
        assert res["rag_synthesis"]["grounding_verified"] is True
        assert res["rule_trace"]

        # 2. Automatic graceful fallback on LLM outage
        broken_orch = LangChainKnowledgeOrchestrator(engine, index_v2, llm_client=_FakeLLM(fail=True))
        res_fb = broken_orch.run(
            {
                "text": "含砂雾封层适用路况阈值",
                "limit": 4,
                "llm_assist": True,
                "privacy_mode": "normative_synthesis",
                "use_v2_index": True,
                "use_reranker": False,
            }
        )
        assert res_fb["query_plan_status"] == "fallback"
        assert res_fb["rag_synthesis"]["status"] == "local_fallback"
        assert res_fb["retrieved_clauses"]

        # 3. strict_as_of 2020-12-31 must NEVER leak 2021+ or 2026 standards
        res_strict = broken_orch.run(
            {
                "text": "养护决策数据要求与预防养护阈值",
                "as_of_date": "2020-12-31",
                "knowledge_time_mode": "strict_as_of",
                "limit": 8,
                "llm_assist": False,
                "include_pending_standards": False,
                "use_v2_index": True,
                "use_reranker": False,
            }
        )
        for cl in res_strict["retrieved_clauses"]:
            assert cl["standard"] not in {"JTG/T 5142-01-2021", "JTG 5110-2023", "JTG/T 5310-2026", "JTG 5211-2024"}
    finally:
        index_v2.close()
        engine.close()


def test_enhance_query_api_masks_private_identifiers_and_falls_back(monkeypatch):
    from fastapi.testclient import TestClient
    from pavement_knowledge.api.main import create_app
    from pavement_knowledge.llm import query_enhancer

    sent_payloads: list[str] = []

    class FakeEnhancerLLM:
        model_name = "fake-deepseek"

        def bind(self, **kwargs):
            return self

        def invoke(self, messages):
            sent_payloads.append("\n".join(str(m.content) for m in messages))
            return AIMessage(
                content=json.dumps(
                    {
                        "rewritten_queries": ["微表处 车辙处治 适用条件"],
                        "expanded_terms": ["普通微表处", "RDI"],
                        "detected_standard": None,
                        "detected_pavement_type": "asphalt",
                        "rationale": "已扩展微表处与车辙相关术语。",
                    },
                    ensure_ascii=False,
                )
            )

    root = find_project_root()
    monkeypatch.setattr(query_enhancer, "build_deepseek_chat_model", lambda *a, **kw: FakeEnhancerLLM())
    with TestClient(create_app(root)) as client:
        resp = client.post(
            "/api/v1/enhance_query",
            json={
                "text": "S51_YUNLUO K36+400 出现车辙能否用微表处",
                "segment_id": "S51_YUNLUO_UP_A_36400_36500",
            },
        )
        assert resp.status_code == 200
        body = resp.json()["data"]
        assert body["status"] == "enhanced"
        assert "微表处 车辙处治 适用条件" in body["rewritten_queries"]
        assert "K36+400" not in "\n".join(sent_payloads)
        assert "S51_YUNLUO_UP_A_36400_36500" not in "\n".join(sent_payloads)

        # Fallback when LLM returns None
        monkeypatch.setattr(query_enhancer, "build_deepseek_chat_model", lambda *a, **kw: None)
        fb = client.post(
            "/api/v1/enhance_query",
            json={"text": "含砂雾封层适用条件"},
        )
        assert fb.status_code == 200
        assert fb.json()["data"]["status"] == "local"
        assert fb.json()["data"]["expanded_terms"]

        # Retrieve standard v2 + query enhancement endpoint
        std_resp = client.post(
            "/api/v1/retrieve_standard",
            json={
                "text": "JTG 5210-2018 水泥混凝土路面 RQI 等级划分",
                "use_v2_index": True,
                "use_reranker": False,
                "include_pending_standards": True,
                "llm_assist": True,
                "limit": 3,
            },
        )
        assert std_resp.status_code == 200
        std_data = std_resp.json()["data"]
        assert std_data["query_enhancement"]["status"] == "local"
        assert any(item["standard"] == "JTG 5210-2018" for item in std_data["items"])
