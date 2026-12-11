"""Release integrity, causal features, and unified prediction API end to end."""

import json
import pickle
from hashlib import sha256
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.api.service import OPERATIONS, ROAD_OPERATIONS
from pavement_knowledge.llm import query_enhancer
from pavement_knowledge.prediction.api import create_unified_app
from pavement_knowledge.prediction.case_priors import PRIOR_REF_COLUMNS, audit_case_prior_references
from pavement_knowledge.prediction.evaluation import load_panel_split
from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi
from pavement_knowledge.prediction.service import (
    HISTORICAL_SNAPSHOT, PARQUET_FEATURES, RULE_INPUTS, SNAPSHOT, STRICT_MESSAGE, TRAJECTORIES, TRAJECTORY_COLUMNS,
)
from scripts.prediction.package_pred_s4_delivery import (
    ATOL, CONFIG, OUTPUT, ROOT, S1, S2, S3, read_json, read_yaml, sha256_file,
    verify_parity, verify_protection,
)

CONFIGURATION = read_yaml(ROOT / CONFIG)
DELIVERY = ROOT / OUTPUT
DATABASE = "databases/pavement_knowledge.duckdb"
PANEL_MANIFEST = "data/prediction/panel_manifest_v1.json"
PANEL = ROOT / "data/prediction/asphalt_panel_v1.parquet"
FULL = CONFIGURATION["sample_segments"][0]["segment_id"]
OUTER = CONFIGURATION["sample_segments"][2]["segment_id"]
HYBRID = CONFIGURATION["default_model"]
PERSISTENCE = "M0a-Persistence"
FOG_SEAL = "TRT_CAP_FOG_SEAL"
BENCHMARK = S3 / "test_model_comparison.csv"
FIGURE = "fig1_test_dual_mode_performance.png"
INDEX_FIELDS = {"point": "forecast", "p10": "conformal_p10", "p50": "p50", "p90": "conformal_p90"}


@pytest.fixture(scope="module")
def release():
    return read_json(DELIVERY / "manifest.json")


@pytest.fixture(scope="module", autouse=True)
def frozen_inputs(release):
    _, before, _ = verify_protection(ROOT, CONFIGURATION)
    original_db = sha256_file(ROOT / DATABASE)
    assert [entry["members"] for entry in before.values()] == [135, 25, 12, 3, 6, 6, 69]
    assert all(entry["drift"] == [] for entry in before.values())
    assert release["protected_manifest_checks"] == before
    assert original_db == read_json(ROOT / PANEL_MANIFEST)["sha256"][DATABASE]
    yield
    assert sha256_file(ROOT / DATABASE) == original_db
    assert verify_protection(ROOT, CONFIGURATION)[1] == before


@pytest.fixture(scope="module")
def client():
    app = create_unified_app(ROOT)
    assert app.state.prediction.knowledge is app.state.knowledge
    with TestClient(app) as connected:
        yield connected


def test_delivery_hashes_tables_figures_and_traces(release):
    outputs = {
        "runtime_models_2023.pkl", "runtime_models_2024.pkl", SNAPSHOT, HISTORICAL_SNAPSHOT, TRAJECTORIES,
        "thesis_figure_manifest.csv", "thesis_prediction_chapter_pack.md", "sample_prediction_traces.json",
        *(f"thesis_table_{name}.{ext}" for name in ("main_dual_mode", "knowledge_ablation", "spatiotemporal_robustness")
          for ext in ("csv", "md")),
    }
    assert release["stage"] == "Pred-S4"
    assert set(release["outputs_sha256"]) == outputs
    assert outputs | {"manifest.json"} == {path.name for path in DELIVERY.iterdir()}
    assert {
        *RULE_INPUTS, CONFIG, str(S3 / "test_predictions.parquet"), str(S1 / "val_predictions.parquet"),
        str(S2 / "val_predictions.parquet"), *CONFIGURATION["protected_manifests"],
    }.issubset(release["inputs_sha256"])
    for mapping, base in ((release["inputs_sha256"], ROOT), (release["outputs_sha256"], DELIVERY)):
        for name, expected in mapping.items():
            assert sha256_file(base / name) == expected, name
    figures = pd.read_csv(DELIVERY / "thesis_figure_manifest.csv")
    assert len(figures) == 15 and figures["path"].is_unique
    for number, group in figures.groupby("figure_id"):
        assert number in {f"fig{i}" for i in range(1, 6)}
        assert set(group["format"]) == {"png", "pdf", "svg"}
        for record in group.itertuples():
            assert record.sha256 == release["inputs_sha256"][record.path]
            assert record.n > 0 and record.caption_cn and record.takeaway_cn
    attribution = pd.read_csv(ROOT / S3 / "test_feature_attribution.csv", usecols=["mode", "n"])
    counts = attribution.drop_duplicates().set_index("mode")["n"].to_dict()
    assert counts == {"full_5": 8925, "pci_fallback": 2780}
    fifth = figures.loc[figures["figure_id"].eq("fig5")]
    assert len(fifth) == 3 and fifth["n"].eq(sum(counts.values())).all()
    assert fifth["panel_sample_sizes_cn"].str.contains("完整五项 8,925，PCI 降级 2,780").all()
    robustness = pd.read_csv(DELIVERY / "thesis_table_spatiotemporal_robustness.csv", usecols=["analysis", "source", "source_file"])
    rolling = robustness.loc[robustness["analysis"].eq("rolling_origin_stability")]
    origin = S3 / "rolling_origin_stability.csv"
    assert set(rolling["source"]) == {"refit", "pred_s1_s2", "locked_test"}
    assert rolling["source"].tolist() == pd.read_csv(ROOT / origin, usecols=["source"])["source"].tolist()
    assert rolling["source_file"].eq(str(origin)).all()
    traces = read_json(DELIVERY / "sample_prediction_traces.json")
    assert traces["strict_as_of_refusal"]["response"]["status"] == "no_data"
    for key, trace in traces.items():
        if key != "strict_as_of_refusal":
            item, = trace["response"]["data"]["items"]
            assert item["knowledge_kind"] == "model_prediction"
    assert traces["proactive_jtg_rule_preview"]["response"]["data"]["items"][0]["rule_preview"]
    dated, = traces["dated_retrospective"]["response"]["data"]["items"]
    assert dated["target_year_observed"] is None
    assert max(row["year"] for row in dated["observed_trajectory"]) == 2024
    unscored, = traces["historical_without_target_observation"]["response"]["data"]["items"]
    assert unscored["target_year_observed"] is None and unscored["panel_row_id"] is None


@pytest.mark.parametrize(("year", "split", "period"), [(2023, "val", "2023→2024"), (2024, "test", "2024→2025")])
def test_deserialized_cpu_models_reproduce_every_sealed_forecast(year, split, period, release):
    assert release["runtime_model_parity_atol"] == ATOL == 1e-5
    assert release["runtime"]["training_device"] == "mps:0"
    assert release["runtime"]["deterministic_algorithms"] and release["runtime"]["seed"] == 42
    assert release["runtime"]["test_rows_loaded_after_all_fitting"]
    info = release["runtime_model_fitting"][str(year)]
    folds = info["folds"]
    assert folds["point_train"]["base_years"] == list(range(2020, year))
    assert folds["quantile_subtrain"]["base_years"] == list(range(2020, year - 1))
    assert folds["calibration"]["base_years"] == [year - 1]
    assert folds["point_train"]["max_outcome_year"] == folds["calibration"]["max_outcome_year"] == year
    hybrid = info["fit_details"][HYBRID]
    weight_blocks = set(hybrid["weight_fit"]["block_ids"])
    calibration_blocks = set(hybrid["conformal_cal"]["block_ids"])
    assert len(weight_blocks) == len(calibration_blocks) == (227 if year == 2023 else 226)
    assert weight_blocks.isdisjoint(calibration_blocks)
    with (DELIVERY / f"runtime_models_{year}.pkl").open("rb") as handle:
        models = pickle.load(handle)
    assert set(models) == set(CONFIGURATION["supported_models"])
    assert all(model.latest_observed_year_ == year for model in models.values())
    neural = models["M3-KG-STMTN"]
    for estimator in (neural.point_model, neural.quantile_model):
        assert estimator.device.type == "cpu"
        assert all(not module.training and all(param.device.type == "cpu" for param in module.parameters())
                   for _, module in estimator.fitted.values())

    sealed = read_json(ROOT / PANEL_MANIFEST)
    features = load_panel_split(PANEL, split, expected_digest=sealed["split_digests"][split],
                                allow_frozen_test=split == "test")
    archives = {
        key: ROOT / (S3 / "test_predictions.parquet" if year == 2024
                     else (S1 if key in (PERSISTENCE, "M1+K1") else S2) / "val_predictions.parquet")
        for key in models
    }
    checked = verify_parity(models, features, archives, frozen=split == "test")
    for key, values in checked.items():
        recorded = release["runtime_model_parity"][str(year)][key]
        assert values["rows"] == recorded["rows"] == 11_706, (period, key)
        assert max(values["max_abs_error"], recorded["max_abs_error"]) <= ATOL
        assert set(values["by_indicator_and_field"]) == set((*SUBINDICES, "pqi"))


def test_2025_operational_features_are_causal_and_have_valid_case_references(release):
    snapshot = pd.read_parquet(DELIVERY / SNAPSHOT)
    history = pd.read_parquet(DELIVERY / TRAJECTORIES)
    audit = release["operational_feature_audit"]
    assert len(snapshot) == audit["rows"] == 14_744
    assert snapshot["segment_id"].is_unique
    assert snapshot["as_of_year"].eq(2025).all()
    assert snapshot["is_canonical_non_overlapping_grid"].all()
    assert snapshot["inspection_coverage_ratio"].ge(.8).all()
    assert snapshot["input_mode"].value_counts().to_dict() == audit["input_modes"]
    assert not set(snapshot.columns) & {"after_eval_year", "eval_target_full_5"}
    assert not any(name.startswith(("target_", "eval_only_")) for name in snapshot)
    for name in ("traffic_year", "maint_max_source_year_t", "maint_max_conflict_year_t"):
        assert snapshot[name].dropna().le(2025).all(), name
    assert tuple(history.columns) == TRAJECTORY_COLUMNS
    assert len(history) == audit["trajectory_rows"] == 68_270
    assert not history.duplicated(["segment_id", "evaluation_year"]).any()
    assert set(history["evaluation_year"]) == set(range(2020, 2026))
    source_years = history.set_index("source_record_id")["evaluation_year"]
    for field, end in (("history_source_record_ids_le_t", 2025), ("neighbor_source_record_ids_t", 2025)):
        observed = snapshot[field].explode().dropna().map(source_years)
        assert (observed.eq(end) if field.startswith("neighbor") else observed.le(end)).all()
    for lag in (1, 2):
        observed = snapshot[f"lag{lag}_source_record_id"].dropna().map(source_years)
        assert observed.eq(2025 - lag).all()
    current = history.loc[history["evaluation_year"].eq(2025)].set_index("segment_id")
    for row in snapshot[["segment_id", "source_record_id"]].itertuples(index=False):
        assert current.at[row.segment_id, "source_record_id"] == row.source_record_id

    pool = pd.read_parquet(PANEL, columns=["panel_row_id", "as_of_year", "after_eval_year", "route_id", "spatial_block_id"])
    recalculated = audit_case_prior_references(snapshot, pool)
    assert all(audit["checks"][key] == 0 for key in audit["checks"])
    assert audit["case_prior_audit"]["violations"] == 0
    for mode, key in PRIOR_REF_COLUMNS.items():
        assert recalculated[mode] == audit["case_prior_audit"][mode]
        assert snapshot[key].map(len).max() <= release["case_prior_top_k"]
        assert recalculated[mode]["max_outcome_year"] == 2025
    assert audit["warm_trajectory_lookup_ms"]["p95"] < 5


@pytest.mark.parametrize(("year", "unscored_count"), [(2023, 36), (2024, 0)])
def test_historical_eligibility_covers_all_canonical_bases(client, year, unscored_count, release):
    historical = pd.read_parquet(DELIVERY / HISTORICAL_SNAPSHOT, filters=[("as_of_year", "==", year)])
    trajectories = pd.read_parquet(DELIVERY / TRAJECTORIES)
    actual = trajectories.loc[trajectories["evaluation_year"].eq(year)].set_index("segment_id")
    sealed = pd.read_parquet(PANEL, columns=PARQUET_FEATURES, filters=[("as_of_year", "==", year)]).set_index(
        "segment_id", drop=False,
    )
    assert len(sealed) == 11_706
    assert set(historical["segment_id"]) == set(actual.index) - set(sealed.index)
    assert not set(historical["segment_id"]) & set(trajectories.loc[trajectories["evaluation_year"].eq(year + 1), "segment_id"])
    assert historical["segment_id"].is_unique and historical["panel_row_id"].isna().all()
    assert historical["is_canonical_non_overlapping_grid"].all()
    assert historical["inspection_coverage_ratio"].ge(.8).all()
    assert not any(name.startswith(("target_", "eval_only_")) for name in historical)
    for name in ("traffic_year", "maint_max_source_year_t", "maint_max_conflict_year_t"):
        assert historical[name].dropna().le(year).all(), name
    source_years = trajectories.set_index("source_record_id")["evaluation_year"]
    assert historical["neighbor_source_record_ids_t"].explode().dropna().map(source_years).eq(year).all()
    assert historical["history_source_record_ids_le_t"].explode().dropna().map(source_years).le(year).all()
    for lag in (1, 2):
        observed = historical[f"lag{lag}_source_record_id"].dropna().map(source_years)
        assert observed.eq(year - lag).all()
    recorded = release["historical_base_feature_audit"]
    assert recorded["artifact"] == HISTORICAL_SNAPSHOT
    assert recorded["rows"] == sum(item["rows"] for item in recorded["by_year"].values())
    audit = recorded["by_year"][str(year)]
    assert len(historical) == audit["rows"] == unscored_count
    assert not any(audit["checks"].values()) and audit["case_prior_audit"]["violations"] == 0
    pool = pd.read_parquet(PANEL, columns=["panel_row_id", "as_of_year", "after_eval_year", "route_id", "spatial_block_id"],
                           filters=[("after_eval_year", "<=", year)])
    calculated = audit_case_prior_references(historical, pool)
    assert all(calculated[mode] == audit["case_prior_audit"][mode] for mode in PRIOR_REF_COLUMNS)

    served = client.app.state.prediction._year_features(year)
    assert set(served.index) == set(actual.index)
    pd.testing.assert_frame_equal(served.loc[sealed.index, sealed.columns], sealed, check_dtype=False)


def test_historical_base_without_next_year_is_forecastable(client):
    segment = "G80_GUANGYUN_DOWN_B_52373_52500"
    by_id = predict_one(client, text=segment, as_of_year=2023)
    by_stake = predict_one(client, text="广云 G80 下行 B车道 K52+400", as_of_year=2023)
    assert by_id == by_stake
    assert by_id["segment_id"] == segment and by_id["prediction_mode"] == "full_5"
    assert by_id["target_year"] == 2024 and by_id["target_year_observed"] is None
    assert by_id["provenance"]["panel_row_id"] is None and by_id["provenance"]["case_prior_count"] > 0
    assert by_id["provenance"]["temporal_truncation"]["model_latest_observed_outcome_year"] == 2023
    assert max(row["year"] for row in by_id["observed_trajectory"]) == 2023


def test_unified_preserves_all_existing_operations_and_static_endpoints(client, monkeypatch):
    # Exercise the HTTP handlers while isolating the separate graph service and cloud provider.
    graph_reader = SimpleNamespace(
        neighborhood=lambda *args: None, search=lambda *args, **kwargs: ("local-test", []), evidence=lambda *args: None,
    )
    monkeypatch.setattr(client.app.state.knowledge, "standard_graph", graph_reader)
    monkeypatch.setattr(query_enhancer, "build_deepseek_chat_model", lambda *args, **kwargs: None)
    micro = "TRT_MICRO_SURFACING"
    missing_case = {"case_id": "CASE_MISSING_IN_LOCAL_FIXTURE"}
    requests = {operation: {"segment_id": FULL} for operation in ROAD_OPERATIONS}
    requests.update({
        "get_treatment_info": {"treatment_id": micro},
        "get_cost_reference": {"treatment_id": micro},
        "retrieve_standard": {"text": "高速公路微表处", "query_enhance": False},
        "retrieve_similar_cases": missing_case,
        "retrieve_knowledge_graph": {"segment_id": "NOT_A_SEGMENT"},
        "retrieve_standard_graph": {"node_id": "CLAUSE_TEST"},
        "search_standard_graph": {"text": "微表处"},
        "get_standard_graph_evidence": {"node_id": "CLAUSE_TEST"},
        "check_applicability": missing_case | {"treatment_id": micro},
        "get_knowledge_context": missing_case,
        "rag_query": missing_case,
        "enhance_query": {"text": "高速公路微表处"},
        "get_source_evidence": {"source_id": "SREC_029587"},
    })
    assert requests.keys() == set(OPERATIONS)
    schema = client.get("/openapi.json").json()["paths"]
    for operation, payload in requests.items():
        url = f"/api/v1/{operation}"
        assert "post" in schema[url]
        response = client.post(url, json=payload)
        assert response.status_code == 200, (operation, response.text)
    for url in ("/api/v1/catalog", "/", "/app/prediction_view.js", "/prediction/figures/fig1_test_dual_mode_performance.png"):
        assert client.get(url).status_code == 200, url
    assert client.app.state.knowledge.db.execute("SELECT current_setting('access_mode')").fetchone() == ("read_only",)


def test_catalog_exposes_samples_and_all_figure_formats(client):
    response = client.get("/api/v1/prediction_catalog")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["default_model"] == HYBRID and data["default_base_year"] == 2024
    assert data["supported_models"] == CONFIGURATION["supported_models"]
    assert data["supported_base_years"] == [2023, 2024, 2025]
    assert len(data["routes"]) == 7
    assert {s["mode"] for s in data["sample_segments"]} == {"full_5", "pci_fallback"}
    assert all(s["label"] and s["modes_by_year"]["2024"] == s["mode"] for s in data["sample_segments"])
    assert data["normative_formula"]["weights"]["pci_standard"] == .35
    assert data["locked_test_highlights"] and data["preventive_thresholds"]
    assert {fig["id"] for fig in data["figures"]} == {f"fig{i}" for i in range(1, 6)}
    assert all(set(fig["formats"]) == {"png", "pdf", "svg"} for fig in data["figures"])


def post(client, **payload):
    response = client.post("/api/v1/predict_performance", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def predict_one(client, **payload):
    envelope = post(client, **payload)
    assert envelope["status"] == "ok", envelope
    item, = envelope["data"]["items"]
    return item


@pytest.mark.parametrize(("segment", "mode"), [(FULL, "full_5"), (OUTER, "pci_fallback")])
def test_locked_forecast_matches_archive_and_previews_audited_rules(client, segment, mode):
    item = predict_one(client, segment_id=segment, as_of_year=2024, candidate_treatment_ids=[FOG_SEAL])
    archived, = pd.read_parquet(ROOT / S3 / "test_predictions.parquet", filters=[
        ("model", "==", HYBRID), ("segment_id", "==", segment),
    ]).to_dict("records")
    assert item["prediction_mode"] == mode
    assert item["knowledge_kind"] == "model_prediction" and item["not_measured_fact"]
    assert not item["is_overridden"] and item["target_year"] == 2025
    fields = item["subindex_forecasts"]
    forecasts = dict(fields)
    if mode == "full_5":
        assert set(fields) == set(SUBINDICES)
        forecasts["pqi"] = item["pqi_forecast"]
        assert forecasts["pqi"]["point"] == pytest.approx(synthesize_pqi(*(fields[key]["point"] for key in SUBINDICES)), abs=1e-8, rel=0)
    else:
        assert list(fields) == ["pci_standard"] and item["pqi_forecast"] is None
        assert item["unavailable_subindices"] == ["rqi", "rdi", "pbi", "sri"]
    for name, forecast in forecasts.items():
        for part, suffix in INDEX_FIELDS.items():
            assert forecast[part] == pytest.approx(archived[f"{name}_{suffix}"], abs=ATOL, rel=0)
    assert item["base_year_observed"]["source_record_id"] == archived["source_record_id"]
    assert item["target_year_observed"]["source_record_id"] == archived["target_source_record_id"]
    assert item["target_year_observed"]["knowledge_kind"] == "engineering_fact"
    assert [obs["year"] for obs in item["observed_trajectory"]] == list(range(2020, 2026))
    assert item["observed_trajectory"][-1]["is_post_base_year_ground_truth"]
    assert item["source_record_ids"] == item["provenance"]["source_record_ids"] and item["source_record_ids"]
    assert item["provenance"]["case_prior_count"] == len(item["provenance"]["case_prior_ref_ids"]) > 0
    card, = item["rule_preview"]
    assert card["knowledge_kind"] == "model_prediction" and card["advisory_only"]
    assert card["input_basis"] == "predicted_next_year_point_forecast" and card["treatment_id"] == FOG_SEAL
    assert card["status"] in {"applicable", "not_applicable", "insufficient_information", "conflict"}
    if mode == "pci_fallback":
        assert card["status"] == "insufficient_information" and {"rqi", "rdi", "sri"} <= set(card["missing_fields"])
    assert any(rule["conflict_note"] for rule in card["matched_rules"])
    for rule in card["matched_rules"]:
        assert all(rule[key] for key in ("rule_id", "standard", "clause_id", "locator", "source_id", "excerpt"))
        for condition in rule["checks"]:
            if condition["field"] == "pci":
                assert condition["actual"] == fields["pci_standard"]["point"]
    source = item["base_year_observed"]["source_record_id"]
    evidence = client.post("/api/v1/get_source_evidence", json={"source_id": source}).json()
    assert evidence["status"] == "ok" and evidence["data"]["raw_values"]
    locator = card["matched_rules"][0]["locator"]
    norm = client.post("/api/v1/get_source_evidence", json={"locator": locator}).json()
    assert norm["status"] == "ok"


def test_scenario_recomputes_features_and_can_change_mode_in_both_directions(client):
    normal = predict_one(client, segment_id=FULL, include_rule_preview=False)
    assert not normal["rule_preview"]
    forced = predict_one(client, segment_id=FULL, force_mode="pci_fallback", include_rule_preview=False)
    assert forced["is_overridden"] and forced["target_year_observed"] is None
    assert forced["prediction_mode"] == "pci_fallback" and forced["pqi_forecast"] is None
    assert forced["unavailable_subindices"] == list(SUBINDICES[1:])
    assert forced["base_year_observed"] == normal["base_year_observed"]
    assert all(forced["base_year_inputs"][key] is None for key in SUBINDICES[1:])
    altered = predict_one(client, segment_id=FULL, model=PERSISTENCE, overrides={"pci_standard": 78.25, "rdi": None})
    assert altered["prediction_mode"] == "pci_fallback" and altered["subindex_forecasts"]["pci_standard"]["point"] == 78.25
    assert altered["is_overridden"] and altered["target_year_observed"] is None
    assert altered["unavailable_subindices"] == ["rdi"] and altered["any_preventive_warning"]
    supplemented = predict_one(client, segment_id=OUTER, overrides={"rqi": 92, "rdi": 90, "pbi": 100, "sri": 85})
    assert supplemented["prediction_mode"] == "full_5" and supplemented["pqi_forecast"]
    assert supplemented["is_overridden"] and supplemented["target_year_observed"] is None
    assert not supplemented["unavailable_subindices"]
    reloaded = predict_one(client, segment_id=FULL, include_rule_preview=False)
    assert normal == reloaded


@pytest.mark.parametrize("year", [2023, 2024, 2025])
def test_model_cutoff_and_ground_truth_visibility(client, year):
    item = predict_one(client, segment_id=FULL, as_of_year=year)
    time = item["provenance"]["temporal_truncation"]
    assert item["target_year"] == year + 1
    assert time["as_of_year"] == year and time["model_latest_observed_outcome_year"] == min(year, 2024)
    assert time["traffic_year"] is None or time["traffic_year"] <= year
    assert not time["availability_date_verified"]
    assert all(row["is_post_base_year_ground_truth"] == (row["year"] > year) for row in item["observed_trajectory"])
    if year == 2025:
        assert item["target_year_observed"] is None
        assert item["provenance"]["panel_row_id"] is None
        assert max(row["year"] for row in item["observed_trajectory"]) == 2025
    else:
        assert item["target_year_observed"]["year"] == year + 1
        assert max(row["year"] for row in item["observed_trajectory"]) == year + 1


def test_retrospective_date_before_base_year_returns_422(client):
    response = client.post("/api/v1/predict_performance", json={
        "segment_id": FULL, "as_of_year": 2024, "as_of_date": "2023-12-31",
    })
    assert response.status_code == 422 and response.json()["status"] == "invalid_request"
    assert "as_of_date" in response.json()["message"]


@pytest.mark.parametrize(("year", "cutoff"), [(2023, "2023-03-01"), (2024, "2024-12-31"), (2024, "2025-12-31")])
def test_explicit_date_excludes_target_observations_even_after_target_year(client, year, cutoff):
    options = {"segment_id": FULL, "as_of_year": year, "candidate_treatment_ids": [FOG_SEAL]}
    undated = predict_one(client, **options)
    dated = predict_one(client, **options, as_of_date=cutoff)
    assert undated["target_year_observed"]["year"] == year + 1
    assert undated["observed_trajectory"][-1]["is_post_base_year_ground_truth"]
    assert dated["target_year_observed"] is None
    assert all(not row["is_post_base_year_ground_truth"] for row in dated["observed_trajectory"])
    assert max(row["year"] for row in dated["observed_trajectory"]) == year
    assert dated["base_year_observed"] == undated["base_year_observed"]
    assert dated["subindex_forecasts"] == undated["subindex_forecasts"]
    assert dated["rule_preview"][0]["rule_cutoff"] == min(cutoff, f"{year}-12-31")


def test_segment_shaped_text_never_broadens_to_the_route(client):
    options = {"as_of_year": 2024, "include_rule_preview": False, "model": PERSISTENCE}
    assert predict_one(client, text=FULL.lower(), **options)["segment_id"] == FULL
    route = "G0422_XINBO"
    unknown = f"{route}_UP_A_000000_000100"
    for query in ({"text": unknown.lower()}, {"text": unknown, "route_id": route}, {"segment_id": unknown}):
        result = post(client, **options, **query)
        assert result["status"] == "no_data"
        assert result["data"]["items"] == [] and result["page"]["total"] == 0
    assert post(client, **options, text=route, limit=1)["page"]["total"] > 1


def test_pagination_resolution_and_strict_as_of(client):
    selection = {"text": "云罗 S51 上行 A车道 K36+400～K37+000", "limit": 2, "model": PERSISTENCE}
    first = post(client, **selection)
    next_page = post(client, page=2, **selection)
    assert first["page"]["total"] == next_page["page"]["total"] == 6
    assert first["page"]["has_next"]
    assert {r["segment_id"] for r in first["data"]["items"]}.isdisjoint(r["segment_id"] for r in next_page["data"]["items"])
    assert first["data"]["items"][0]["segment_id"] == "S51_YUNLUO_UP_A_36400_36500"
    batch = post(client, route_id="S51_YUNLUO", limit=6, model=PERSISTENCE)
    assert len(batch["data"]["items"]) == 6
    assert all(r["rule_preview"] for r in batch["data"]["items"][:5]) and not batch["data"]["items"][5]["rule_preview"]
    strict = {"segment_id": FULL, "knowledge_time_mode": "strict_as_of"}
    assert client.post("/api/v1/predict_performance", json=strict).status_code == 422
    result = post(client, **strict, as_of_date="2024-12-31")
    assert result["status"] == "no_data" and result["message"] == STRICT_MESSAGE
    assert not result["data"]["items"] and not result["source_ids"]


@pytest.mark.parametrize("invalid", [
    {"limit": 51}, {"as_of_year": 2022}, {"model": "unknown"}, {"overrides": {"pci_standard": None}},
    {"overrides": {"rqi": 101}}, {"overrides": {"rdi": True}}, {"candidate_treatment_ids": ["TRT_UNKNOWN"]},
])
def test_invalid_values_return_422(client, invalid):
    response = client.post("/api/v1/predict_performance", json={"segment_id": FULL} | invalid)
    assert response.status_code == 422 and response.json()["status"] == "invalid_request"


def test_unavailable_artifacts_return_503_without_breaking_knowledge_routes(tmp_path):
    app = create_unified_app(ROOT)
    app.state.prediction._artifact_dir = tmp_path
    with TestClient(app) as local:
        replies = (local.get("/api/v1/prediction_catalog"),
                   local.post("/api/v1/predict_performance", json={"segment_id": FULL}))
        assert all(reply.status_code == 503 and reply.json()["status"] == "unavailable" for reply in replies)
        assert local.get("/api/v1/catalog").status_code == 200


@pytest.mark.parametrize("manifest", [
    {"stage": "Pred-S4"}, [], {"stage": "Pred-S4", "inputs_sha256": [], "outputs_sha256": {}, "case_prior_top_k": 25},
    {"stage": "Pred-S4", "inputs_sha256": {}, "outputs_sha256": [], "case_prior_top_k": 25},
    {"stage": "Pred-S4", "inputs_sha256": {}, "outputs_sha256": {}, "case_prior_top_k": True},
    {"stage": "Pred-S4", "inputs_sha256": {}, "outputs_sha256": {}, "case_prior_top_k": 25},
])
def test_malformed_or_incomplete_release_returns_503(tmp_path, manifest):
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = create_unified_app(ROOT)
    app.state.prediction._artifact_dir = tmp_path
    with TestClient(app) as local:
        for reply in (local.get("/api/v1/prediction_catalog"),
                      local.post("/api/v1/predict_performance", json={"segment_id": FULL})):
            assert reply.status_code == 503 and reply.json()["status"] == "unavailable"


@pytest.fixture
def isolated_release(tmp_path, monkeypatch):
    monkeypatch.delenv("PK_PROJECT_CONFIG", raising=False)
    monkeypatch.delenv("PK_DUCKDB_PATH", raising=False)
    assets = (
        CONFIG, "configs/project.yaml", "configs/prediction/dataset_v1.yaml", str(PANEL.relative_to(ROOT)),
        *RULE_INPUTS, OUTPUT, BENCHMARK, S3 / "figures" / FIGURE,
    )
    for name in assets:
        link = tmp_path / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(ROOT / name)
    return tmp_path


def test_rule_preview_rejects_effective_unverified_database(isolated_release, monkeypatch):
    other_database = isolated_release / "other.duckdb"
    other_database.write_bytes(b"unverified duckdb data")
    monkeypatch.setenv("PK_DUCKDB_PATH", str(other_database))
    with TestClient(create_unified_app(isolated_release)) as local:
        assert predict_one(local, segment_id=FULL, include_rule_preview=False)
        assert post(local, text="G0422_XINBO_UP_A_000000_000100")["status"] == "no_data"
        reply = local.post("/api/v1/predict_performance", json={"segment_id": FULL})
    assert reply.status_code == 503 and reply.json()["status"] == "unavailable"
    assert DATABASE in reply.json()["message"]


@pytest.mark.parametrize("name", [name for name in RULE_INPUTS if name != DATABASE])
def test_rule_preview_detects_changed_inputs_after_a_warm_request(isolated_release, name):
    path = isolated_release / name
    original = path.read_bytes()
    with TestClient(create_unified_app(isolated_release)) as local:
        assert predict_one(local, segment_id=FULL)["rule_preview"]
        path.unlink()  # Replace the isolated symlink, not the protected file.
        path.write_bytes(original + b"\n")
        reply = local.post("/api/v1/predict_performance", json={"segment_id": FULL})
    assert reply.status_code == 503 and reply.json()["status"] == "unavailable"
    assert name in reply.json()["message"]


def test_catalog_rechecks_archived_benchmark_hash(isolated_release):
    path = isolated_release / BENCHMARK
    original = path.read_bytes()
    with TestClient(create_unified_app(isolated_release)) as local:
        assert local.get("/api/v1/prediction_catalog").json()["data"]["locked_test_highlights"]
        path.unlink()
        path.write_bytes(original + b"\n")
        reply = local.get("/api/v1/prediction_catalog")
    assert reply.status_code == 503 and reply.json()["status"] == "unavailable"
    assert BENCHMARK.name in reply.json()["message"]


def test_only_hash_verified_registered_figures_are_served(isolated_release, release):
    relative = S3 / "figures" / FIGURE
    path = isolated_release / relative
    url = "/prediction/figures/" + FIGURE
    with TestClient(create_unified_app(isolated_release)) as local:
        reply = local.get(url)
        assert reply.status_code == 200 and reply.headers["content-type"] == "image/png"
        assert sha256(reply.content).hexdigest() == release["inputs_sha256"][str(relative)]
        path.with_name("extra.png").write_bytes(reply.content)
        assert local.get("/prediction/figures/extra.png").status_code == 404
        path.unlink()
        missing = local.get(url)
        path.write_bytes(reply.content + b"corrupt")
        corrupted = local.get(url)
        assert all(r.status_code == 503 and r.json()["status"] == "unavailable" for r in (missing, corrupted))
