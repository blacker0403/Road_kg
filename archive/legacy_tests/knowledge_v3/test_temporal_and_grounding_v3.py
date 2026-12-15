import duckdb
import pytest

from pavement_knowledge.knowledge_v3 import ROOT, encode
from pavement_knowledge.knowledge_v3.grounding_v3 import (
    render_structured_answer_v3, verify_answer_grounding_v3,
)
from pavement_knowledge.knowledge_v3.unified_core_v3 import KnowledgeCoreV3, redact_for_cloud_v3

CASE = "CASE_SUB_MEVT_00004_G0422_XINBO_DOWN_B_885800_885900"
PUBLIC = {"id": "E1", "text": "条件不满足", "status": "not_applicable", "privacy_scope": "public_normative"}
PRIVATE = {"id": "E2", "text": "实测值", "privacy_scope": "private_engineering"}


@pytest.fixture(scope="module")
def core():
    return KnowledgeCoreV3()


def test_case_tightens_all_channels(core):
    with duckdb.connect(str(ROOT / "databases/pavement_knowledge.duckdb"), read_only=True) as db:
        sid, year = db.execute("SELECT segment_id,decision_cutoff_year FROM maintenance_cases WHERE case_id=?",
                               [CASE]).fetchone()
        assert year == 2023
        for source, mapping, key, column in (("inspections", "segment_inspection_mapping", "inspection_id", "evaluation_year"),
                                             ("traffic_records", "segment_traffic_mapping", "traffic_record_id", "traffic_year")):
            assert db.execute(f"SELECT count(*) FROM {source} JOIN {mapping} USING({key}) "
                              f"WHERE segment_id=? AND {source}.{column}=2024", [sid]).fetchone()[0] > 0
    result = core.execute(dict(case_id=CASE, as_of_date="2024-12-31", text="微表处 表5.2.5",
                               treatment_id="TRT_MICRO_SURFACING", clause_expansion_enabled=True))
    ctx = result["temporal_context"]
    assert ctx["effective_as_of_date"] == "2023-12-31" and ctx["effective_as_of_year"] == 2023
    data = result["engineering_facts"]
    for key, year in (("inspection_history", "evaluation_year"), ("traffic", "traffic_year")):
        assert data[key] and max(r[year] for r in data[key]) == 2023
        assert not any(r[year] == 2024 for r in data[key])
    assert result["cases"] and all((r["outcome_year"] or 0) <= 2023 for r in result["cases"])
    assert result["graph"]["status"] == "ok" and result["clauses"]
    for c in result["clauses"] + result["graph"]["neighbors"]:
        assert c["valid_from"] <= ctx["effective_as_of_date"] and c["review_status"] == "approved"
    assert result["rule_trace"][0]["rules"]
    assert result["cloud_calls"] == 0


def test_earlier_request_and_strict_availability(core):
    r = core.execute(dict(case_id=CASE, as_of_date="2019-01-01", treatment_id="TRT_MICRO_SURFACING",
                          knowledge_time_mode="strict_as_of", text="表5.2.5"))
    assert r["temporal_context"]["effective_as_of_date"] == "2019-01-01"
    assert not any(r["engineering_facts"].values())
    assert not r["cases"] and not r["clauses"] and not r["rule_trace"][0]["rules"]
    assert r["evidence"]["missingness"]["time_unavailable"]


def test_version_review_and_graph_errors(core, monkeypatch):
    q = dict(text="表5.2.5", standard="JTG/T 5142-01-2021", limit=1, clause_expansion_enabled=True)
    r = core.execute(q)
    assert not r["use_v2_index"] and not r["include_pending_standards"]
    assert r["graph"]["filtered"] > 0
    assert all(c["standard_code"] == q["standard"] for c in r["graph"]["neighbors"])
    pending = dict(text="表4.0.1", standard="JTG 5210-2018", limit=1)
    assert not core.execute(pending)["clauses"]
    r = core.execute(dict(pending, include_pending_standards=True, use_v2_index=True))
    assert r["use_v2_index"] and r["clauses"][0]["review_status"] == "pending_review"
    monkeypatch.setattr(core, "adjacency", {"CLS_JTGT_5142_01_2021_0086_5_2_5": [{"to_clause_id": "absent"}]})
    result = core.execute(q)
    assert result["status"] == "partial" and result["graph"]["status"] == "error"


@pytest.mark.parametrize("answer,kwargs", [
    ("条件满足[E1]", {}),
    ("条件不满足", {"cited_evidence_ids": ["E1"]}),
    ("实测值[E2]", {"privacy_mode": "normative_synthesis", "allowed_cards": [PUBLIC]}),
    ("实测值[E2]", {"privacy_mode": "normative_synthesis", "allowed_cards": [PUBLIC, PRIVATE]}),
    ("条件不满足[E3]", {}),
    ("条件不满足[E01]", {}),
    ("条件不满足[E1]。[E2]", {}),
    ("条件满足。参考资料[E1]", {}),
])
def test_adversarial_grounding(answer, kwargs):
    result = verify_answer_grounding_v3(answer, [PUBLIC, PRIVATE], **kwargs)
    assert result["grounding_verified"] is False


def test_text_only_polarity_and_visible_subset():
    card = dict(id="E1", text="规则校核结论为不满足")
    assert not verify_answer_grounding_v3("条件满足[E1]", [card])["grounding_verified"]
    assert not verify_answer_grounding_v3("条件不满足[E1]", [card], privacy_mode="normative_synthesis",
                                          allowed_cards=[])["L2_visible_cards_only"]


@pytest.mark.parametrize("claim,ok", [("深度不大于6cm", True), ("深度不大于6mm", False),
                                      ("深度不大于7cm", False), ("深度大于6cm", False)])
def test_units_and_thresholds(claim, ok):
    card = dict(id="E1", text="坑槽深度不大于6cm。")
    assert verify_answer_grounding_v3(claim + "[E1]", [card])["grounding_verified"] is ok


def test_rendered_state_and_abstention_are_distinct():
    state = {"status": "not_applicable", "evidence_ids": ["E1"]}
    text = render_structured_answer_v3(state)
    result = verify_answer_grounding_v3(text, [PUBLIC], structured_state=state)
    assert result["grounding_verified"] and not result["abstention_verified"]
    assert result["L4_semantic_support_status"] == "requires_independent_human_review"
    assert not verify_answer_grounding_v3(text, [PUBLIC], structured_state=dict(state, status="applicable"))["grounding_verified"]
    result = verify_answer_grounding_v3(render_structured_answer_v3({"abstain": True}), [])
    assert result["abstention_verified"] and not result["grounding_verified"]
    assert not verify_answer_grounding_v3("适用", [])["abstention_verified"]


def test_cloud_allowlist_rehydrates_only_public_chunks(core):
    result = core.execute(dict(text="表5.2.5", limit=1, case_id=CASE, llm_assist=True))
    public = next(c for c in result["evidence"]["cards"] if c["kind"] == "normative_clause")
    private = dict(route_id="G0422_XINBO", road_name="新博", stake="K885+800", lane="B车道",
                   contractor_name="测试承包商", pbi=93.7123, pci_standard=97.814)
    fake = dict(public, text=encode(private))
    redacted = redact_for_cloud_v3(dict(private, text=encode(private), cards=[PRIVATE, public | private, fake]),
                                   public_chunks=core.chunks)
    assert redacted == {"cards": result["allowed_cards"]} and len(redacted["cards"]) == 1
    for key, value in private.items():
        assert key not in encode(redacted) and str(value) not in encode(redacted)


@pytest.mark.parametrize("metric,source,lane", [("PBI", "PQI", "B"), ("MQI", "MQI", None)])
def test_local_measurement_rendering_retains_granularity(core, metric, source, lane):
    result = core.execute(dict(text=f"2023年新博下行B车道 K885+850 {metric}"))
    obs = result["structured_state"]["observation"]
    assert obs["source_table_type"] == source and obs["lane_code"] == lane
    assert result["grounding"]["grounding_verified"]
    changed = {"observation": dict(obs, value=obs["value"] - 1)}
    assert not verify_answer_grounding_v3(render_structured_answer_v3(changed), result["evidence"]["cards"],
                                          structured_state=changed)["grounding_verified"]


def test_recommendation_is_not_rendered_as_an_exclusion(core):
    result = core.execute(dict(treatment_id="TRT_BRIDGE_MILLING_REPAVING",
                               inputs=dict(pavement_type="asphalt", highway_grade="expressway",
                                           proposed_overlay_thickness_cm=6, original_asphalt_paving_thickness_cm=5)))
    assert "未符合建议" in result["answer_markdown"] and "不适用" not in result["answer_markdown"]
    assert result["grounding"]["grounding_verified"]


def test_temperature_ocr_unit_and_strict_boundary():
    source = [dict(id="E1", text=r"施工环境温度应高于 $5^{\circ}$ C")]
    assert verify_answer_grounding_v3("温度>5℃[E1]", source)["grounding_verified"]
    assert not verify_answer_grounding_v3("温度≥5℃[E1]", source)["grounding_verified"]
