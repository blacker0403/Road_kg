import json
from hashlib import sha256

import duckdb
from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.audits.manifest_guard import verify_all_protected_manifests
from pavement_knowledge.knowledge_v3 import ROOT, SNAPSHOT, encode, read_jsonl, read_yaml
from pavement_knowledge.knowledge_v3.api_v3 import app
from pavement_knowledge.knowledge_v3.clause_relations_v3 import STATIC_RELATIONS, derive_clause_conflicts
from pavement_knowledge.knowledge_v3.evaluator_v3 import OfflineEvaluatorV3
from pavement_knowledge.knowledge_v3.evidence_packer_v3 import MISSING_STATES, pack_evidence_v3
from pavement_knowledge.knowledge_v3.normative_snapshot_v3 import assert_content_parity, verify_snapshot_v3
from pavement_knowledge.knowledge_v3.rule_registry_v3 import evaluate_rules_v3, load_registry_v3
from pavement_knowledge.knowledge_v3.unified_core_v3 import KnowledgeCoreV3
from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.structured import rows

DIRECTORY = ROOT / SNAPSHOT
WP1_SCOPE = dict(pavement_type="asphalt", highway_grade="expressway")


def test_shared_content_and_formula_guard():
    manifest = verify_snapshot_v3(DIRECTORY)
    clauses, chunks, nodes = (
        read_jsonl(DIRECTORY / f"{kind}_v3.jsonl") for kind in ("clauses", "chunks", "graph_nodes"))
    expected = {c["id"]: sha256(c["raw_text"].encode()).hexdigest() for c in clauses}
    assert expected and len(expected) == len(clauses) == len(nodes)
    assert expected == {c["id"]: sha256(c["raw_text"].encode()).hexdigest() for c in nodes}
    assert expected.keys() == {c["parent_clause_id"] for c in chunks}
    for chunk in chunks:
        assert sha256(chunk["parent_text"].encode()).hexdigest() == expected[chunk["parent_clause_id"]]
    assert manifest["content_parity"] == dict(shared_ids=len(clauses), parity=1.0, mismatches=[])
    assert manifest["guard_formula_boundaries"]
    assert sum(c["standard_code"] == "JTG 5220-2020" for c in clauses) == 908
    assert "CLS_JTG_5220_2020_0560_560" in expected
    assert all(manifest[k]["version"] for k in ("embedding", "reranker", "dictionary"))
    assert all(c["relative_path"].startswith("data/standard/") for c in clauses)
    target = next(c for c in chunks if c["clause_id"] == "CLS_JTGT_5142_01_2021_0086_5_2_5")
    assert "车辙填充" in target["text"] and target["additional_note_locators"]
    target["parent_text"] += "drift"
    with pytest.raises(ValueError):
        assert_content_parity(clauses, chunks, nodes)


def test_registry_lifecycle():
    reg = load_registry_v3()
    assert reg["counts"] == {"legacy": 21, "supplemental": 5, "active": 26}
    assert len({r["id"] for r in reg["rules"]}) == 26
    for r in reg["rules"]:
        assert all(r[key] is True for key in ("approved", "compiled", "active", "boundary_tested"))
        assert not r["synthetic"] and r["review_status"] == "active"
        if r["id"].startswith("WP1_DRAFT_"):
            assert reg["aliases"][r["method"]] == r["treatment_id"]


@pytest.fixture(scope="module")
def legacy():
    with duckdb.connect(str(ROOT / "databases/pavement_knowledge.duckdb"), read_only=True) as db:
        rules = rows(db, "SELECT * FROM applicability_rules WHERE NOT synthetic AND review_status='active' ORDER BY rule_id")
    standards = {s["id"]: s for s in read_jsonl(ROOT / "data/processed/standards.jsonl")}
    for r in rules:
        r["conditions_ast"] = json.loads(r["conditions_ast_json"])
        r["available_date"] = standards[r["standard_id"]]["publish_date"]
        r["superseded_year"] = standards[r["standard_id"]].get("superseded_year")
    fields = read_yaml(ROOT / "ontology/rules/rule_dsl_schema.yaml")["fields"]
    qualification = read_yaml(ROOT / "configs/retrieval_weights.yaml")["rule_qualification"]
    return rules, fields, qualification, load_registry_v3()


@pytest.mark.parametrize("rule_id", [r["id"] for r in read_yaml(ROOT / "ontology/rules/verified_standard_rules.yaml")["rules"]])
def test_legacy_interpreter_parity(legacy, rule_id):
    rules, fields, qualification, registry = legacy
    rule, = [r for r in rules if r["id"] == rule_id]
    treatment = rule["treatment_id"]
    scope = dict(pair.split("=") for pair in rule["applicable_scope"].split(";"))
    variants = [{}, scope]
    for cond in rule["conditions_ast"]["conditions"]:
        key, value = cond["field"], cond["value"]
        if fields[key]["type"] == "numeric":
            unit = qualification["fields"].get(key, fields[key])["unit"]
            variants.extend(scope | {key: {"value": value + d, "unit": unit}} for d in (-0.1, 0, 0.1))
            variants.append(scope | {key: {"value": value, "unit": "wrong"}})
        elif type(value) is bool:
            variants.extend(scope | {key: flag} for flag in [False, True])
        else:
            variants.append(scope | {key: value[0] if isinstance(value, list) else value})
    variants.append(scope | {k: {"value": 96, "unit": "index_0_100"} for k in ("pci", "rqi", "rdi", "sri")})
    seen = set()
    for inputs in variants:
        for cutoff, strict in ((None, False), ("2018-01-01", False), ("2023-12-31", True)):
            expected = infer(treatment, inputs, rules, fields, cutoff, strict=strict, qualification=qualification)
            actual = evaluate_rules_v3(treatment, inputs, registry, cutoff=cutoff, strict=strict)
            if "scoped_verdicts" in actual:
                # The unscoped legacy aggregation is the defect. Compare each
                # stage's full verdict, checks and exclusions independently.
                assert inputs.get("maintenance_stage") is None
                assert {r["rule_id"] for r in actual["rules"]} == {r["rule_id"] for r in expected["rules"]}
                for stage, branch in actual["scoped_verdicts"].items():
                    assert branch == infer(treatment, inputs | {"maintenance_stage": stage}, rules, fields,
                                           cutoff, strict=strict, qualification=qualification)
            else:
                assert actual == expected
            seen.update(t["rule_id"] for t in actual["rules"])
    assert rule_id in seen


@pytest.mark.parametrize("method", ["贴缝", "开槽灌缝"])
def test_wp1_temperature(method):
    for temperature, dry, status in [(5, True, "not_applicable"), (5.01, True, "applicable"),
                                     (6, False, "not_applicable"), (6, None, "insufficient_information")]:
        result = evaluate_rules_v3(method, WP1_SCOPE | dict(ambient_temperature_c=temperature, surface_dry=dry))
        assert result["status"] == status
        assert result["rules"][0]["modality"] == "required_condition"
    assert not evaluate_rules_v3(method, {}, cutoff="2019-08-31")["rules"]


def test_wp1_hot_patch_and_load():
    for depth, equipment, status in [(6, True, "applicable"), (6.01, True, "not_applicable"),
                                     (6, False, "not_applicable"), (None, True, "insufficient_information")]:
        result = evaluate_rules_v3("坑槽就地热修补", WP1_SCOPE | dict(pothole_maximum_depth_cm=depth,
                                                   dedicated_hot_patch_equipment=equipment))
        assert result["status"] == status
    for flag, status in ((True, "applicable"), (False, "not_applicable"), (None, "insufficient_information")):
        assert evaluate_rules_v3("桥梁沥青铺装功能性罩面或封层", WP1_SCOPE | {"bridge_load_check_passed": flag})["status"] == status


def test_wp1_recommendation_and_thickness_conflict():
    def check(raw):
        return evaluate_rules_v3("桥梁沥青铺装铣刨重铺", WP1_SCOPE | dict(proposed_overlay_thickness_cm=5,
                                                   original_asphalt_paving_thickness_cm=raw))
    assert check(5)["recommendation_status"] == "met"
    assert check(4.99)["recommendation_status"] == "not_met"
    assert check(4.99)["status"] != "not_applicable"
    assert check(None)["recommendation_status"] == "unknown"
    assert check({"value": 5, "unit": "mm"})["recommendation_status"] == "unknown"
    result = check([4, 6])
    assert result["status"] == "conflict" and result["conflicts"][0]["values"] == [4, 6]
    assert result["rules"][0]["matched"] is None


def test_approved_relations_and_scoped_conflict():
    edges = read_jsonl(DIRECTORY / "graph_edges_v3.jsonl")
    approved = [e for e in edges if e["review_status"] == "approved"]
    assert len(approved) == 42
    assert {e["relation_type"] for e in edges} <= STATIC_RELATIONS
    pair = [e for e in approved if {e["from_clause_number"], e["to_clause_number"]} == {"表5.2.5", "表8.4.1"}]
    assert len(pair) == 2 and all(e["relation_type"] == "HAS_DIFFERENT_THRESHOLD" for e in pair)
    assert {e["from_scope"]["maintenance_stage"] for e in pair} == {"preventive", "general_maintenance"}
    scope = dict(highway_grade="expressway", pavement_type="asphalt", indicator_caliber="pci_standard",
                 maintenance_stage="preventive")
    a = dict(scope, clause_id="A", valid_from="2019-01-01", requirement=dict(operator=">=", value=90))
    b = dict(a, clause_id="B", requirement=dict(operator="<", value=90))
    query = dict(scope, as_of_date="2023-12-31")
    assert derive_clause_conflicts([a, b], query)[0]["relation_type"] == "CONFLICTS_WITH"
    for change in (dict(maintenance_stage="general_maintenance"), dict(highway_grade="class_1"),
                   dict(pavement_type="cement"), dict(indicator_caliber="pci_repaired"),
                   dict(valid_to="2022-01-01"), dict(valid_from="2024-01-01"), dict(review_status="pending"),
                   dict(requirement=dict(operator=">=", value=85))):
        assert not derive_clause_conflicts([a, b | change], query)


def test_target_first_and_budget():
    scope = dict(route_id="R", direction_code="UP", lane_code="B")
    lane = dict(scope, pbi=91.2, source_table_type="PQI", spatial_granularity="lane_segment")
    rows = [dict(lane, evaluation_year=y, inspection_id=f"I{y}") for y in [2021, 2025, 2023]]
    rows.insert(0, dict(lane, lane_code=None, source_table_type="MQI", spatial_granularity="direction_segment",
                        evaluation_year=2023, inspection_id="D"))
    args = dict(data=dict(inspection_history=rows), target=dict(scope, year=2023, metric="pbi"),
                derived_assertions=[dict(rule_id=f"DK0{i}", assertion_id=f"A{i}") for i in range(1, 8)],
                rule_trace=[dict(rule_id="R1", modality="required_condition", status="applicable")],
                conflicts=[dict(conflict_id="C1", state="same_caliber_conflict")],
                missingness=[dict(id="M1", state="source_blank")],
                retrieved_cases=[dict(case_id="case1", similarity=0, score=0.73)],
                background=[dict(id="B1", text="background")])
    result = pack_evidence_v3(**args)
    cards = result["cards"]
    assert [c["priority"] for c in cards] == sorted(c["priority"] for c in cards)
    assert cards[0]["candidate_id"] == "I2023" and cards[0]["pbi"] == 91.2
    assert cards[0]["spatial_granularity"] == "lane_segment" and cards[0]["source_table_type"] == "PQI"
    assert [c["candidate_id"] for c in cards if c["kind"] == "inspection_history"] == ["I2023", "I2025", "I2021", "D"]
    assert {c["rule_id"] for c in cards if c["kind"] == "derived_assertion"} == {f"DK0{i}" for i in range(1, 8)}
    case = next(c for c in cards if c["kind"] == "historical_case")
    assert case["similarity"] == 0 and case["score"] == 0.73 and "similarity=0 score=0.73" in case["text"]
    small = pack_evidence_v3(**args, char_budget=len(cards[0]["text"]))
    assert small["cards"] == cards[:1]
    assert small["dropped_due_to_budget"] == [c["candidate_id"] for c in cards[1:]]
    assert set(small["missingness"]) == set(MISSING_STATES)
    assert small["missingness"]["budget_dropped"] == small["dropped_due_to_budget"]


def test_long_parent_retains_matched_table_row():
    raw = "表1\n|指标|阈值|\n|---|---|\n" + "|背景|80|\n" * 100 + "|PBI|91|"
    assert raw.index("PBI") > 420
    clause = dict(id="T", raw_text=raw, matched_row=["PBI", "91"], table_footnotes=["注：有附加条件。"])
    pack = pack_evidence_v3(clauses=[clause], char_budget=100)
    body = pack["cards"][0]["text"]
    assert all(x in body for x in ("指标", "阈值", "PBI", "91", "注：有附加条件。"))
    assert "背景" not in body


@pytest.mark.parametrize("method,modules", [("D", [1, 2, 3, 4]), ("A", [2]), ("H1", [1]), ("F", [2, 3, 4])])
def test_identical_offline_and_both_api_paths(method, modules):
    request = dict(case_id="CASE_SUB_MEVT_00004_G0422_XINBO_DOWN_B_885800_885900", as_of_date="2024-12-31",
                   text="表5.2.5", clause_expansion_enabled=True, treatment_id="TRT_MICRO_SURFACING",
                   use_v2_index=False, limit=2)
    core = KnowledgeCoreV3()
    offline = OfflineEvaluatorV3(core).execute(request, method=method)
    assert offline["allowed_modules"] == modules
    assert bool(offline["engineering_facts"]) == (1 in modules)
    assert bool(offline["clauses"]) == (2 in modules)
    assert bool(offline["rule_trace"]) == (3 in modules)
    assert bool(offline["cases"]) == (4 in modules)
    if 1 not in modules:
        assert not offline["segments"] and not any(c["kind"] == "inspection_history" for c in offline["evidence"]["cards"])
    if 3 not in modules:
        assert not offline["derived_assertions"] and not offline["graph"]["neighbors"]
    if method != "D":
        request["allowed_modules"] = modules
    assert offline == core.execute(request)
    expected = sha256(encode(offline).encode()).hexdigest()
    with TestClient(app) as client:
        for path in ("query", "rag_query"):
            response = client.post("/api/v2/knowledge/" + path, json=request)
            assert response.status_code == 200
            assert sha256(encode(response.json()).encode()).hexdigest() == expected


def test_all_nine_seals():
    report = verify_all_protected_manifests(ROOT)
    assert report["all_intact"] and len(report["manifests"]) == 9
    assert all(m["drift"] == [] for m in report["manifests"].values())
