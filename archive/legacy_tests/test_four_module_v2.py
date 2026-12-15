"""Offline checks for the additive v2 evidence, privacy and holdout contracts."""
from collections import Counter
import csv
import json
import re
import shutil
from types import SimpleNamespace

import pytest
import yaml

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import canonical
from pavement_knowledge.evaluation.four_module_v2 import (
    EvidenceRunnerV2, answer_context_v2, compact_fact_card, match_treatments, normative_search_query,
    pack_evidence, select_simplified_method_v2, validate_and_repair_state_consistency,
)
from pavement_knowledge.evaluation.research_support import read_jsonl, sha256_file
from pavement_knowledge.retrieval.text import semantic_text
from scripts.experiments.build_holdout_v3 import PACK, build, spatial_blocks
from scripts.experiments.score_human_agreement import score_human_agreement

ROOT = find_project_root()
V1 = ROOT / "results/research/four_module_evaluation"
PACKETS = ROOT / "results/research/four_module_evaluation_v2/human_review_packets"


@pytest.fixture(scope="module")
def runner(tmp_path_factory):
    work = tmp_path_factory.mktemp("four-module-v2")
    shutil.copytree(V1 / "indexes", work / "indexes", ignore=shutil.ignore_patterns(".lock"))
    instance = EvidenceRunnerV2(ROOT, work, cache_dir=work / "cache")
    yield instance
    instance.close()


@pytest.fixture(scope="module")
def holdout():
    return {q["id"]: q for q in read_jsonl(ROOT / PACK / "answerer/holdout.jsonl")}


def test_fact_serialization_preserves_blank_zero_and_cell_provenance():
    record = {"source_record_id": "SREC_000001", "source_locator": "data/raw/a.xlsx#sheet=PQI!R14",
              "lane_code": None, "available_date": None, "pssi": 0, "mqi": None, "rqi": 92,
              "pqi": None, "maintenance_history_raw": "", "source_table_type": "PQI",
              "maintenance_history_status": "unknown", "available_time_status": "unknown_retrospective",
              "raw_values_json": "{company:\"irrelevant\"}", "management_unit": "private"}
    distress = [
        {"distress_code": "CRACK", "measured_value": 0, "unit": "m"},
        {"distress_code": "PATCH", "measured_value": 3.42, "unit": "m", "is_patch_trace": True,
         "source_locator": "data/raw/a.xlsx#sheet=PQI!AK14"},
    ]
    card = compact_fact_card("inspection_history", record, distress)
    assert card["pssi"] == 0 and card["mqi"] is None and card["maintenance_history_raw"] == ""
    assert card["lane_code"] is card["available_date"] is None
    assert card["source_id"] == record["source_record_id"] and card["locator"] == record["source_locator"]
    assert card["status"]["available_time_status"] == "unknown_retrospective"
    assert card["distress"] == [{"distress_code": "PATCH", "measured_value": 3.42, "unit": "m",
                                 "is_patch_trace": True, "cell": "AK14"}]
    assert not {"pqi", "raw", "raw_values_json", "management_unit"} & card.keys()


def test_protected_packing_counts_metadata_and_keeps_all_enabled_channels():
    background = [(4, {"module": 1, "source_id": f"extra-{i}", "text": "交通" * 400}) for i in range(15)]
    protected = [(0, {"module": 1, "source_id": "target", "text": "事实" * 330})]
    protected.extend((1, {"module": m, "text": "证据" * 230}) for m in (2, 2, 3, 4))
    got = pack_evidence(background + protected, {1: 2600, 2: 1650, 3: 1110, 4: 620},
                        budget=6000, background_cap=5400)
    assert {1, 2, 3, 4} == {c["module"] for c in got}
    assert [c["module"] for c in got[:5]] == [1, 2, 2, 3, 4]
    assert got[0]["source_id"] == "target"
    assert len(canonical(got)) <= 5400 and len({c["id"] for c in got}) == len(got)


@pytest.mark.parametrize(("module", "priority"), [(3, 1), (4, 2)])
def test_primary_overflow_can_use_the_full_budget(module, priority):
    primary = [(0, {"module": 1, "text": "事实" * 825}),
               (1, {"module": 2, "text": "规范" * 1100}),
               (1, {"module": 3, "text": "规则" * 350}),
               (1, {"module": 4, "text": "案例" * 350})]
    extra = {"module": module, "text": "补充" * 210}
    background = {"module": 2, "text": "背景"}
    cards = pack_evidence(primary + [(priority, extra), (3, background)],
                          {1: 1850, 2: 2350, 3: 900, 4: 850}, background_cap=5400)
    texts = {card["text"] for card in cards}
    assert extra["text"] in texts
    assert background["text"] not in texts
    assert 5400 < len(canonical(cards)) <= 6000


def test_target_year_and_structure_survive_normative_case_pressure(runner, holdout):
    q = holdout["HV3_06"]
    expected = next(r for r in read_jsonl(ROOT / PACK / "reviewer/cases.jsonl") if r["id"] == q["id"])
    facts, _, _, _ = runner.facts(runner.request(q["question"]))
    other = [(1, {"module": m, "text": "条文" * 240}) for m in (2, 2, 3, 4)]
    got = pack_evidence(facts + other, runner.quotas)
    assert {r["源记录"] for r in expected["source_rows"]} <= {p.get("source_id") for p in got}
    assert sum(p["module"] == 2 for p in got) == 2
    assert not any("raw" in p or "raw_values_json" in p for p in got)


def test_requested_other_direction_and_shared_year_suffix_are_preserved(runner):
    references = {q["id"]: q for q in read_jsonl(ROOT / "data/benchmark/four_modules_v2/reviewer/cases.jsonl")}
    for key in ("Q657B7", "QC9E1A", "QCE8DD"):
        q = references[key]
        request = runner.request(q["question"])
        facts, segments, data, _ = runner.facts(request)
        card_sources = {c["source_id"]: c for _, c in facts}
        assert {r["源记录"] for r in q["source_rows"]} <= card_sources.keys()
        if request["opposite_comparison"]:
            opposite = card_sources[q["source_rows"][1]["源记录"]]
            assert opposite["status"]["confidence_status"] == "opposite_direction_comparison_only"
            assert opposite["direction_code"] != segments[0]["direction_code"]
            _, premises = runner._rule_inputs(q["question"], request, segments, data)
            assert opposite["source_id"] not in premises
        else:
            assert request["years"] == [2023, 2024]


def test_standard_query_retains_multisentence_context(runner):
    question = "河惠莞 S6 K282+100–K282+200是沥青桥面并有横裂。按JTG/T 5142-01—2021核对超薄罩面。"
    query = normative_search_query(question, runner.engine.routes)
    assert not any(word in query for word in ("S6", "K282+100", "K282+200"))
    assert all(word in query for word in ("沥青", "桥面", "横裂", "超薄罩面", "5142-01—2021"))
    assert runner.request(question)["standard"] == "JTG/T 5142-01-2021"
    assert runner.request(question + "另比JTG 5142-2019。")["standard_cues"] == [
        "JTG/T 5142-01-2021", "JTG 5142-2019"]


def test_actual_approved_rule_activation_and_graph_permission(runner, holdout, monkeypatch):
    received = []

    def index_search(query, **kwargs):
        received.append(kwargs)
        return []

    monkeypatch.setattr(runner.index, "search", index_search)
    runner.norm_cache.clear()
    q = holdout["HV3_09"]
    base = runner.retrieve(q, "E")
    full = runner.retrieve(q, "D")
    rule = next(c for c in full["cards"] if c["kind"] == "approved_rule")
    assert rule["rule_id"] == "RULE_JTGT5142_2021_MICRO_EXP_COND"
    assert rule["status"] == "applicable" and not rule["candidate_only"]
    assert rule["premise_source_ids"] and all(s.startswith("SREC_") for s in rule["premise_source_ids"])
    assert all(c["module"] != 3 for c in base["cards"])
    assert received[0]["clause_adj"] is None and received[1]["clause_adj"] is runner.adj
    assert all(not r["synthetic"] and r["review_status"] == "active" for r in runner.approved_rules)
    pending = {r["edge_id"] for r in runner.edges if r["review_status"] == "pending"}
    active = {r["edge_id"] for edges in runner.adj.values() for r in edges}
    assert pending.isdisjoint(active)
    runner.norm_cache.clear()


@pytest.mark.parametrize(("key", "kind"), [
    ("HV3_17", "historical_case"), ("HV3_09", "approved_rule"), ("HV3_10", "approved_rule"),
])
def test_requested_case_and_rule_cards_survive_packing(runner, holdout, monkeypatch, key, kind):
    norm_cards = [(1 if i < 6 else 2,
                   {"module": 2, "kind": "normative_clause", "clause_id": f"test_{i}", "text": "规范" * 200})
                  for i in range(8)]
    monkeypatch.setattr(runner, "norms", lambda *args, **kwargs: (norm_cards, []))
    semantic_index = runner.engine.index
    monkeypatch.setattr(semantic_index, "vector", lambda _: next(iter(semantic_index.semantic.values())))

    context = runner.retrieve(holdout[key], "D")
    assert any(card["kind"] == kind for card in context["cards"])
    assert context["evidence_chars"] <= runner.config["evidence_budget"]


def test_aliases_limit_generic_and_uncovered_treatments(runner):
    def match(text):
        return match_treatments(text, runner.engine.taxonomy, runner.aliases, runner.active_treatment_ids)

    assert set(match("微表处、含砂雾封层、就地热再生")) == {
        "TRT_MICRO_SURFACING", "TRT_CAP_FOG_SEAL", "TRT_HOT_IN_PLACE_RECYCLING"}
    assert not match("开槽灌缝、坑槽修补或贴缝")
    assert match("桥面铣刨重铺")["TRT_MILL_REPAVE_GAC"]["candidate_only"]
    assert not match("铣刨重铺GAC")["TRT_MILL_REPAVE_GAC"]["candidate_only"]
    assert all(v["candidate_only"] for v in match("功能性罩面、超薄罩面、基层补强").values())


@pytest.mark.parametrize(("key", "expected"), [
    ("HV3_05", {"DK01", "DK02"}), ("HV3_13", {"pssi_field_gap"}),
    ("HV3_14", {"DK06"}), ("HV3_15", {"lane_field_gap"}),
    ("HV3_16", {"strict_availability_gate"}), ("HV3_12", {"DK07"}),
])
def test_derived_cards_have_real_premises(runner, holdout, key, expected):
    q = holdout[key]["question"]
    req = runner.request(q)
    fact_cards, segments, data, probed_out = runner.facts(req)
    _, gaps = runner.rules(q, req, segments, data)
    cards = runner.derive(q, req, segments, data, probed_out) + gaps
    by_check = {c.get("rule_id") or c["check_id"]: c for c in cards}
    assert expected <= by_check.keys()
    for label in expected:
        card = by_check[label]
        assert card["kind"] == "derived_knowledge_rule" and card["module"] == 3 and card["source_ids"]
    if key == "HV3_16":
        assert {card["kind"] for _, card in fact_cards} == {"availability_filter"}
        assert not any(data.values())
    if key == "HV3_14":
        assert by_check["DK06"]["derivation_status"] == "conflict"


@pytest.mark.parametrize(("answer", "state", "target"), [
    ("温度条件不满足。", "适用", "不适用"),
    ("按受控输入这两项条件均满足。真实工程检测信息不足。", "信息不足", "适用"),
    ("该数值可报告。", "不适用", "适用"),
    ("厚度记录不一致。", "适用", "冲突"),
    ("单项温度条件满足。总体结论：信息不足。", "信息不足", "信息不足"),
    ("同一行的 PSSI 原值可以报告。", None, None),
    ("若条件不满足则需要复核。本题结论：适用。", "适用", "适用"),
])
def test_state_check_distinguishes_scope(answer, state, target):
    reply = {"answer": answer, "state": state}
    result = validate_and_repair_state_consistency(reply, controlled=True)
    assert result["state"] == target and reply["state"] == state
    assert result["consistency_check"]["mismatch_detected"] is (state != target)
    assert result["consistency_check"]["repaired"] is (state != target)
    assert result["consistency_check"]["raw_state"] == state
    assert result["consistency_check"]["final_state"] == target


def test_at_most_one_repair_attempt():
    answer = {"answer": "温度条件不满足。", "state": "适用"}
    attempts = []

    def repair(previous, target, reason):
        attempts.append((previous, target, reason))
        return {"answer": "本题结论：不适用。", "state": "不适用"}

    repaired = validate_and_repair_state_consistency(answer, repair=repair)
    assert repaired["state"] == "不适用" and repaired["consistency_check"]["repaired"]
    assert len(attempts) == 1
    unresolved = validate_and_repair_state_consistency(answer, repair=lambda *args: answer)
    assert unresolved["consistency_check"]["reason"].endswith(":repair_unresolved")
    assert not unresolved["consistency_check"]["repaired"]


def test_controlled_state_replay_keeps_blank_and_catches_scoped_contradictions():
    runs = read_jsonl(V1 / "controlled/runs.jsonl")
    expected = {r["id"]: r["scope_state"] for r in read_jsonl(V1 / "controlled/oracles.jsonl")}
    repaired = {}
    for run in runs:
        result = validate_and_repair_state_consistency(
            {"answer": run["answer"], "state": run["state"]}, controlled=True)
        assert result["state"] == expected[run["id"]]
        if result["consistency_check"]["mismatch_detected"]:
            repaired[run["id"]] = result["state"]
    assert set(repaired) == {"CTRL_02_0", "CTRL_03_0", "CTRL_04_0", "CTRL_06_0", "CTRL_06_1"}


@pytest.mark.parametrize(("question", "route"), [
    ("查原表中PQI和PSSI的数值。", "H1"),
    ("按档案抄录方向与起终点。", "H1"),
    ("桥面罩面厚度上限是多少？", "H12"),
    ("现有记录能否签认？", "H12"),
    ("列出该项病害成因。", "H12"),
    ("请查合同施工条件。", "H12"),
    ("JTG的依据是什么？", "H12"),
    ("从档案提取抗滑数值，并与交工资料中的各项测试量区分。", "H12"),
    ("查相似工程案例和原表数值。", None),
])
def test_simplified_routing(question, route):
    assert select_simplified_method_v2(question) == route


def test_holdout_isolation_and_replay_against_workbook_cells():
    authored, reconstructed = build(ROOT)
    sealed = json.loads((ROOT / PACK / "holdout_isolation_audit.json").read_text("utf-8"))
    published = read_jsonl(ROOT / PACK / "reviewer/cases.jsonl")
    assert authored == published
    assert all(sealed[k] == v for k, v in reconstructed.items())
    assert sealed["checks_passed"] and sealed["v2_questions_checked"] == 116
    assert sealed["source_record_id_overlap"] == sealed["spatial_1km_block_overlap"] == []
    assert sealed["raw_workbook_provenance"]["verified_rate"] == 1
    assert sealed["standard_markdown_provenance"]["verified_rate"] == 1
    assert sealed["approved_rule_exercises"]["T4"] >= 4
    assert all(not entry["source_record_id_overlap"] and not entry["spatial_1km_block_overlap"]
               for entry in sealed["inventories"].values())
    assert sha256_file(ROOT / PACK / "reviewer/cases.jsonl") == sealed["reviewer_sha256"]
    assert spatial_blocks("R", 2999, 3001) == {("R", 2), ("R", 3)}
    assert spatial_blocks("R", 2900, 3000) == {("R", 2)}


def test_frozen_baseline_paths_and_declared_receipts_are_preserved():
    frozen = json.loads((V1 / "freeze.json").read_text("utf-8"))
    drift = [p for p, sha in frozen["files"].items() if not (ROOT / p).is_file() or sha256_file(ROOT / p) != sha]
    assert drift == []
    manifest = json.loads((ROOT / "results/research/baseline_validation/baseline_manifest.json").read_text("utf-8"))
    assert sha256_file(ROOT / "databases/pavement_knowledge.duckdb") == manifest["databases_and_graph"]["duckdb_sha256"]
    pending = yaml.safe_load((PACKETS / "candidate_rules_v2_pending.yaml").read_text("utf-8"))["rules"]
    approved = (ROOT / "ontology/rules/verified_standard_rules.yaml").read_text("utf-8")
    for rule in pending:
        path, line = rule["source_locator"].rsplit("#L", 1)
        assert rule["review_status"] == "pending_review" and rule["id"] not in approved
        assert rule["raw_source_excerpt"] in (ROOT / path).read_text("utf-8").splitlines()[int(line) - 1]


def test_packets_are_blind_unsigned_and_agreement_requires_two_raters():
    with (PACKETS / "priority_clause_edges_for_human_review.csv").open(encoding="utf-8-sig", newline="") as f:
        edges = list(csv.DictReader(f))
    assert 35 <= len(edges) <= 50
    assert len({e["edge_id"] for e in edges}) == len(edges)
    assert all(not e["decision"] and e["review_status"] == "pending"
               and re.fullmatch(r"[0-9a-f]{64}", e["evidence_sha256"]) for e in edges)
    with (PACKETS / "human_double_review_sheet.csv").open(encoding="utf-8-sig", newline="") as f:
        sheet = list(csv.DictReader(f))
    assert Counter(r["task"] for r in sheet) == {f"T{n}": 4 for n in range(1, 7)}
    assert not ({"method", "score", "complete_pass"} & sheet[0].keys())
    assert score_human_agreement(sheet)["cohens_kappa"] is None
    for r, a, b in zip(sheet, ("pass", "fail", "pass", "fail"), ("pass", "fail", "fail", "pass")):
        r.update(reviewer_1_id="synthetic_rater_a", reviewer_2_id="synthetic_rater_b",
                 reviewer_1_label=a, reviewer_2_label=b)
    result = score_human_agreement(sheet)
    assert result["paired_labels"] == 4 and result["raw_agreement"] == 0.5 and result["cohens_kappa"] == 0


def test_both_mock_transport_calls_are_deidentified(tmp_path, monkeypatch):
    from pavement_knowledge.llm import deepseek_client

    v1 = tmp_path / "results/research/four_module_evaluation"
    v1.mkdir(parents=True)
    authorization = v1 / "external_api_authorization.json"
    authorization.write_text('{"authorized":true,"provider":"DeepSeek","raw_file_upload":false}')
    (v1 / ".privacy_key").write_bytes(b"test-only")
    requests = []

    class MockModel:
        def bind(self, **kwargs):
            return self

        def invoke(self, messages):
            requests.append(json.loads(messages[-1].content))
            reply = {"answer": "条件不满足。", "state": "适用"} if len(requests) == 1 else {
                "answer": "本题结论：不适用。", "state": "不适用"}
            return SimpleNamespace(content=canonical(reply), usage_metadata=None, response_metadata={})

    monkeypatch.setattr(deepseek_client, "build_deepseek_chat_model", lambda *args, **kwargs: MockModel())
    ctx = {"question": "新博 G0422 K898+000 能否放行？", "instructions": "只判断温度条件",
           "cards": [{"kind": "inspection_history", "source_id": "SREC_987654",
                      "locator": "data/raw/新博/档案.xlsx#sheet=PQI!R1", "start_stake_m": 898000, "rqi": 95.3}]}
    result = answer_context_v2(tmp_path, ctx)
    assert len(requests) == len(result["calls"]) == 2 and result["consistency_check"]["repaired"]
    for body in requests:
        assert all(x not in canonical(body) for x in ("新博", "G0422", "data/raw", "SREC_987654"))
        assert body["evidence"][0]["rqi"] == 95.3 and body["evidence"][0]["start_stake_m"] == 1898000
    authorization.write_text('{"authorized":true,"provider":"DeepSeek","raw_file_upload":true}')
    with pytest.raises(RuntimeError, match="authorization"):
        answer_context_v2(tmp_path, ctx)
    assert len(requests) == 2


def test_persistent_disk_cache_avoids_repeat_embedding_and_rerank_calls(tmp_path, monkeypatch):
    work = tmp_path / "work"
    shutil.copytree(V1 / "indexes", work / "indexes", ignore=shutil.ignore_patterns(".lock"))
    cache_dir = tmp_path / "cache"
    norm_calls = []
    vec_calls = []
    case_features = {"pre_pavement_type": "asphalt", "pre_rqi": 91.5,
                     "pre_wearing_material_code": "CACHE_PROBE"}
    phrase = semantic_text(case_features)

    r1 = EvidenceRunnerV2(ROOT, work, cache_dir=cache_dir)
    try:
        assert phrase not in r1.engine.index.semantic
        sample_vector = next(iter(r1.engine.index.semantic.values()))
        monkeypatch.setattr(
            r1.index,
            "search",
            lambda query, **kwargs: (
                norm_calls.append(query),
                [{
                    "id": "CLS_JTG_5142_2019_0001_1_0_1",
                    "standard": "JTG 5142-2019",
                    "clause_number": "1.0.1",
                    "locator": "data/standard/JTG 5142-2019.md#L1-L2",
                    "raw_text": "1.0.1 测试条款",
                    "expansion_trace": None,
                }],
            )[1],
        )
        monkeypatch.setattr(
            r1.engine.index,
            "vector",
            lambda text: (vec_calls.append(text), sample_vector)[1],
        )
        q = {"id": "CACHE_Q1", "question": "回顾 2023 年新博 G0422 上行 A 车道 K880+000–K880+100，查微表处规范与相似工程案例。", "instructions": ""}
        req = r1.request(q["question"])
        r1.norms(q["question"], req, clause_adj=r1.adj)
        r1.cases(q["question"], {**req, "needs_cases": True, "public_features": case_features}, {})
        assert len(norm_calls) == 1
        assert vec_calls == [phrase]
        assert r1.cache_stats["norm_misses"] == 1
        assert r1.cache_stats["case_vec_misses"] == 1
    finally:
        r1.close()

    r2 = EvidenceRunnerV2(ROOT, work, cache_dir=cache_dir)
    try:
        monkeypatch.setattr(r2.index, "search", lambda *args, **kwargs: pytest.fail("Should hit disk cache for norms"))
        monkeypatch.setattr(r2.engine.index, "vector", lambda *args, **kwargs: pytest.fail("Should hit disk cache for case vector"))
        req2 = r2.request(q["question"])
        hits, _ = r2.norms(q["question"], req2, clause_adj=r2.adj)
        assert hits and hits[0][1]["clause_id"] == "CLS_JTG_5142_2019_0001_1_0_1"
        r2.cases(q["question"], {**req2, "needs_cases": True, "public_features": case_features}, {})
        assert r2.cache_stats["norm_hits"] == 1
        assert r2.cache_stats["case_vec_hits"] == 1
        # Changing edge fingerprint (e.g. without adj) misses safely instead of returning stale result
        monkeypatch.setattr(r2.index, "search", lambda query, **kwargs: (norm_calls.append("no_adj"), [])[1])
        r2.norms(q["question"], req2, clause_adj=None)
        assert norm_calls[-1] == "no_adj"
    finally:
        r2.close()
