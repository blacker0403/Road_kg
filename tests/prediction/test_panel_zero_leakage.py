import json
from hashlib import file_digest
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest
import yaml

from pavement_knowledge.prediction.case_priors import add_case_priors, prior_columns
from pavement_knowledge.prediction.normative import SUBINDICES
from pavement_knowledge.prediction.panel_builder import (
    FEATURE_GROUPS, INDEX_COLUMNS, MAINT_REGIME_FLAGS, _add_history, _select_annual_inspections,
    add_spatial_features, feature_columns, pqi_parity, validate_panel,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = yaml.safe_load((ROOT / "configs/prediction/dataset_v1.yaml").read_text("utf-8"))
DATABASE = ROOT / CONFIG["database"]


@pytest.fixture(scope="module")
def built_panel():
    pytest.importorskip("sklearn")
    from pavement_knowledge.prediction.evaluation import load_panel_split

    manifest = json.loads((ROOT / CONFIG["manifest"]).read_text("utf-8"))
    return pd.concat([
        load_panel_split(ROOT / CONFIG["panel"], split, allow_frozen_test=False,
                         expected_digest=manifest["split_digests"][split])
        for split in ("train", "val")
    ], ignore_index=True)


def test_sealed_panel_counts_and_integrity(built_panel):
    from pavement_knowledge.prediction.evaluation import panel_row_groups, read_panel_footer

    panel = built_panel
    manifest = json.loads((ROOT / CONFIG["manifest"]).read_text("utf-8"))
    metadata = read_panel_footer(ROOT / CONFIG["panel"])
    row_counts = {split: sum(groups.values()) for split, groups in panel_row_groups(metadata).items()}
    assert metadata.num_rows == 53_490
    assert row_counts == {"train": 30_078, "val": 11_706, "test": 11_706}
    assert panel.groupby("split").size().to_dict() == {"train": 30_078, "val": 11_706}
    assert panel["eval_target_full_5"].sum() == 30_645
    assert panel["input_mode"].eq("pci_fallback").sum() == 10_143
    assert (panel["input_mode"].eq("full_5") & ~panel["eval_target_full_5"]).sum() == 996
    assert (panel.loc[panel["as_of_year"].eq(2020), "has_hist_prior_t"] == 0).all()
    assert panel.loc[panel["as_of_year"].eq(2020), "hist_prior_similarity_weight_t"].isna().all()
    checks = validate_panel(panel, CONFIG["base_years"], CONFIG["case_prior_top_k"], CONFIG["min_inspection_coverage_ratio"])
    assert checks["duplicate_source_transition_pairs"] == 0
    assert all(count == 0 for count in checks.values())
    assert not panel.duplicated(["source_record_id", "target_source_record_id"]).any()
    assert panel["is_canonical_non_overlapping_grid"].all()
    assert panel[["inspection_coverage_ratio", "target_inspection_coverage_ratio"]].ge(0.8).all().all()
    assert manifest["checks"]["duplicate_source_transition_pairs"] == 0
    assert sum(manifest["inspection_selection"]["dropped_transitions_by_base_year"].values()) == 16
    expected_blocks = [
        f"{route}_KM{int(stake // 1000):04d}"
        for route, stake in zip(panel["route_id"], panel["start_stake_m"])
    ]
    assert panel["spatial_block_id"].tolist() == expected_blocks


def test_every_traffic_feature_uses_latest_eligible_year(built_panel):
    panel = built_panel
    with duckdb.connect(str(DATABASE), read_only=True) as connection:
        connection.register("base_rows", panel[["panel_row_id", "segment_id", "as_of_year", "traffic_source_record_id"]])
        expected = connection.execute("""
            SELECT b.panel_row_id, max(t.traffic_year) AS allowed_latest_year
            FROM base_rows b
            LEFT JOIN segment_traffic_mapping m ON m.segment_id = b.segment_id AND m.traffic_year <= b.as_of_year
            LEFT JOIN traffic_records t ON t.traffic_record_id = m.traffic_record_id AND t.traffic_year <= b.as_of_year
            GROUP BY b.panel_row_id ORDER BY b.panel_row_id
        """).df()
        quality = connection.execute("""
            SELECT b.panel_row_id, t.has_quality_flag, t.quality_flags, m.confidence_status
            FROM base_rows b LEFT JOIN traffic_records t ON t.source_record_id = b.traffic_source_record_id
            LEFT JOIN segment_traffic_mapping m ON m.traffic_record_id = t.traffic_record_id AND m.segment_id = b.segment_id
            ORDER BY b.panel_row_id
        """).df()
    np.testing.assert_allclose(panel["traffic_year"], expected["allowed_latest_year"])
    assert (panel["traffic_year"].isna() | panel["traffic_year"].le(panel["as_of_year"])).all()
    pd.testing.assert_series_equal(panel["traffic_has_quality_flag"], quality["has_quality_flag"], check_names=False)
    pd.testing.assert_series_equal(panel["traffic_confidence_status"], quality["confidence_status"], check_names=False)
    suspect = quality["quality_flags"].str.contains("suspected_outlier_extreme_volume", na=False)
    assert suspect.any()
    assert panel["traffic_is_suspected_outlier"].fillna(False).eq(suspect).all()


def test_maintenance_uses_separate_evidence_and_strict_natural_regime(built_panel):
    panel = built_panel
    with duckdb.connect(str(DATABASE), read_only=True) as connection:
        connection.register("base_rows", panel[["panel_row_id", "segment_id", "as_of_year"]])
        expected = connection.execute("""
            WITH linked AS (
                SELECT b.panel_row_id, b.as_of_year, e.event_id, e.reported_year, e.lane_code,
                       e.event_status = 'conflict' AS is_conflict, e.lane_code = s.lane_code AS lane_match
                FROM base_rows b JOIN segment_master s USING (segment_id)
                LEFT JOIN segment_maintenance_mapping m USING (segment_id)
                LEFT JOIN maintenance_events e USING (event_id)
            )
            SELECT panel_row_id,
                   count(DISTINCT event_id) FILTER (WHERE lane_match AND NOT is_conflict AND reported_year < as_of_year)
                       AS possible_prior_lane,
                   count(*) FILTER (WHERE lane_match AND NOT is_conflict AND reported_year = as_of_year) > 0
                       AS possible_same_year_lane,
                   count(*) FILTER (WHERE lane_match AND NOT is_conflict AND reported_year BETWEEN as_of_year AND as_of_year + 1) > 0
                       AS lane,
                   count(*) FILTER (WHERE lane_code IS NULL AND NOT is_conflict AND reported_year BETWEEN as_of_year AND as_of_year + 1) > 0
                       AS direction_candidate,
                   count(*) FILTER (WHERE is_conflict AND reported_year BETWEEN as_of_year AND as_of_year + 1) > 0
                       AS conflict
            FROM linked GROUP BY panel_row_id ORDER BY panel_row_id
        """).df()
    assert panel["prior_maint_count_lt_t"].le(expected["possible_prior_lane"]).all()
    assert (~panel["has_same_year_t_maint"] | expected["possible_same_year_lane"]).all()
    for kind, flag in MAINT_REGIME_FLAGS.items():
        assert expected[kind].any()
        assert panel[flag].eq(expected[kind]).all()
    assert panel["eval_only_is_natural_regime"].eq(~expected[list(MAINT_REGIME_FLAGS)].any(axis=1)).all()
    assert (panel["prior_direction_candidate_maint_count_lt_t"].gt(0) & panel["prior_maint_count_lt_t"].eq(0)).any()
    conflicts = panel[panel["has_maint_conflict_le_t"]]
    assert len(conflicts) > 0
    assert conflicts["maint_max_conflict_year_t"].le(conflicts["as_of_year"]).all()
    assert conflicts["maint_max_conflict_year_t"].ge(2023).all()


def test_competing_source_keeps_highest_coverage_canonical_segment():
    matches = pd.DataFrame({
        "segment_id": ["high", "lower", "variant", "shifted"],
        "evaluation_year": [2020] * 4,
        "inspection_id": ["I1", "I1", "I1", "I2"],
        "source_record_id": ["SRC1", "SRC1", "SRC1", "SRC2"],
        "seg_insp_map_id": ["1", "2", "3", "4"],
        "source_table_type": ["PQI"] * 4,
        "inspection_match_method": ["cross_year_shifted_lane_overlap"] * 4,
        "source_coverage_ratio": [0.92, 0.82, 1.0, 0.17],
        "inspection_coverage_ratio": [0.92, 0.82, 1.0, 0.17],
        "is_canonical_non_overlapping_grid": [True, True, False, True],
    })
    annual, winners, audit = _select_annual_inspections(matches, 0.8)
    assert annual["segment_id"].tolist() == ["high"]
    assert winners["seg_insp_map_id"].tolist() == ["1"]
    assert audit["dropped_competing_source_mapping_rows"] == 1
    assert audit["dropped_low_coverage_canonical_mapping_rows"] == 1
    assert audit["dropped_noncanonical_segment_ids"] == ["variant"]


def test_feature_allowlists_exclude_future_labels_and_non_pci_fallback():
    for mode in ("full_5", "pci_fallback"):
        cols = feature_columns(mode, tuple(FEATURE_GROUPS))
        assert all(not column.startswith(("eval_", "target_", "delta_")) for column in cols)
        assert "pci_repaired_t" not in cols
        assert "patch_gap_t" in FEATURE_GROUPS["k1"][mode] and "patch_gap_t" not in feature_columns(mode)
    fallback = feature_columns("pci_fallback", tuple(FEATURE_GROUPS))
    assert "pci_standard_t" in fallback
    assert not any(f"{name}_" in feature for name in SUBINDICES[1:] for feature in fallback)
    assert all("hist_prior_" not in name for name in fallback)


def test_pci_source_and_pqi_formula_on_real_data(built_panel):
    panel = built_panel
    source_map = panel[["panel_row_id", "source_record_id", "pci_standard_t", "pci_repaired_t"]]
    with duckdb.connect(str(DATABASE), read_only=True) as connection:
        connection.register("pci_rows", source_map)
        original = connection.execute("""
            SELECT p.panel_row_id, i.pci_standard
            FROM pci_rows p JOIN inspections i USING (source_record_id)
            ORDER BY p.panel_row_id
        """).df()
    np.testing.assert_allclose(panel["pci_standard_t"], original["pci_standard"])
    subset = panel[panel["patch_gap_t"].gt(0)]
    assert len(subset) > 0
    np.testing.assert_allclose(subset["pci_standard_t"] + subset["patch_gap_t"], subset["pci_repaired_t"])
    parity = pqi_parity(DATABASE)
    assert set(parity) == set(panel["route_id"])
    assert all(item["n"] > 0 and item["mae"] < 0.005 for item in parity.values())


def test_pqi_parity_accepts_a_pci_only_route(tmp_path):
    database = tmp_path / "test_pci_only.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("""
            CREATE TABLE inspections AS
            SELECT 'R' AS route_id, 'asphalt' AS pavement_type, 'asphalt_PCI' AS source_table_type,
                   2023 AS evaluation_year, 90.0 AS pci_standard,
                   NULL::DOUBLE AS pqi, NULL::DOUBLE AS rqi, NULL::DOUBLE AS rdi,
                   NULL::DOUBLE AS pbi, NULL::DOUBLE AS sri
        """)
    assert pqi_parity(database) == {"R": {"n": 0, "mae": None, "status": "not_applicable_pci_only"}}


def test_asphalt_features_use_asphalt_structure_sources(built_panel):
    with duckdb.connect(str(DATABASE), read_only=True) as connection:
        asphalt = set(connection.execute("""
            SELECT source_record_id FROM pavement_structures WHERE pavement_type = 'asphalt'
        """).fetchnumpy()["source_record_id"])
    sources = built_panel["structure_source_record_ids"].explode().dropna()
    assert len(sources) > 0
    assert set(sources).issubset(asphalt)


def test_history_uses_exact_calendar_lags_and_past_only_rollups():
    annual = pd.DataFrame({
        "segment_id": ["x"] * 3 + ["y"],
        "evaluation_year": [2024, 2020, 2022, 2023],
        "source_record_id": ["future", "first", "second", "other"],
        **{col: [100.0, 70.0, 80.0, 5.0] for col in INDEX_COLUMNS},
    })
    history = _add_history(annual).set_index(["segment_id", "evaluation_year"])
    row = history.loc[("x", 2022)]
    assert pd.isna(row["pci_standard_t_minus_1"])
    assert row["pci_standard_t_minus_2"] == 70.0
    assert row["pci_standard_slope_prev_2y"] == 5
    assert row["history_years_count_le_t"] == 2
    assert row["pci_standard_rolling_min_le_t"] == 70
    assert row["pci_standard_rolling_std_le_t"] == pytest.approx(5)
    assert row["history_source_record_ids_le_t"] == ["first", "second"]
    assert history.loc[("x", 2024), "history_source_record_ids_le_t"] == ["first", "second", "future"]


def test_structure_boundary_excludes_neighbor_with_other_category_or_id():
    def row(segment, start, score, structure, category="subgrade", lane="A", year=2023, direction="UP"):
        return dict(
            segment_id=segment, route_id="R", direction_code=direction, lane_code=lane, evaluation_year=year,
            start_stake_m=start, end_stake_m=start + 100, is_standard_100m=True,
            inspection_coverage_ratio=1.0, is_canonical_non_overlapping_grid=True,
            source_record_id=f"src_{segment}", structure_id=structure, structure_category=category,
            **{name: score for name in INDEX_COLUMNS},
        )

    annual = pd.DataFrame([
        row("same", 0, 80, "S"), row("focal", 100, 95, "S"),
        row("bridge", 200, 10, "B1", "bridge"), row("second_bridge", 300, 20, "B2", "bridge"),
        row("adjacent", 100, 50, "S", lane="B"), row("nonadjacent", 100, 40, "S", lane="C"),
        row("future", 200, 0, "S", year=2024), row("opposite", 100, 5, "S", lane="B", direction="DOWN"),
    ])
    graph = add_spatial_features(annual).set_index("segment_id")
    focal = graph.loc["focal"]
    assert focal["is_structure_boundary_t"]
    assert focal["gated_neighbor_count_t"] == 1
    assert focal["pci_standard_gated_neighbor_mean_t"] == 80
    assert focal["pci_standard_spatial_residual_t"] == 15
    assert focal["pci_standard_adjacent_lane_mean_t"] == 50
    assert focal["pci_standard_lateral_difference_t"] == 45
    assert focal["neighbor_source_record_ids_t"] == ["src_same", "src_adjacent"]
    assert graph.loc["bridge", "is_structure_boundary_t"]
    assert np.isnan(graph.loc["bridge", "pci_standard_gated_neighbor_mean_t"])


def test_case_priors_exclude_focal_route_block_and_unobserved_outcomes():
    panel = pd.DataFrame({
        "panel_row_id": range(5), "as_of_year": [2020, 2020, 2020, 2021, 2021],
        "after_eval_year": [2021, 2021, 2021, 2022, 2022],
        "route_id": ["B", "A", "C", "B", "A"], "spatial_block_id": ["other", "same_route", "focal", "x", "focal"],
        "distress_alligator_flag_t": False, "structure_category": "subgrade", "base_category": "rigid",
        "heavy_vehicle_veh_per_day": 2_000, "traffic_is_suspected_outlier": False, "service_age_years": 10,
        **{name: 90.0 for name in INDEX_COLUMNS},
        **{f"target_delta_{name}": [-2.0, 50.0, 60.0, 99.0, 88.0] for name in SUBINDICES},
    })
    priors = add_case_priors(panel, top_k=3)
    for prefix in ("hist_prior", "hist_pci_prior"):
        assert priors.loc[0, f"{prefix}_ref_row_ids_t"] == []
        assert not priors.loc[0, f"has_{prefix}_t"]
        assert np.isnan(priors.loc[0, f"{prefix}_pci_standard_delta_p50_t"])
        assert priors.loc[4, f"{prefix}_ref_row_ids_t"] == [0]
        assert priors.loc[4, f"{prefix}_pci_standard_delta_p50_t"] == -2
        assert priors.loc[4, f"{prefix}_pci_standard_delta_iqr_t"] == 0
        assert priors.loc[4, f"{prefix}_similarity_weight_t"] == 1
    perturbed = panel.assign(rdi_t=np.arange(5) * 23.0, sri_t=np.nan)
    perturbed["target_delta_sri"] = -100
    columns = [*prior_columns("pci_fallback"), "hist_pci_prior_ref_row_ids_t"]
    pd.testing.assert_frame_equal(priors[columns], add_case_priors(perturbed, top_k=3)[columns])
    panel.loc[0, ["heavy_vehicle_veh_per_day", "traffic_is_suspected_outlier"]] = [30_000, True]
    filtered = add_case_priors(panel, top_k=3)
    assert filtered.loc[4, "hist_prior_similarity_weight_t"] == pytest.approx(7 / 8)


@pytest.mark.parametrize(("manifest_name", "count"), [
    ("four_module_evaluation/freeze.json", 135),
    ("four_module_evaluation_v2/stage2_manifest.json", 25),
    ("four_module_evaluation_v2/assessment_code_manifest.json", 12),
])
def test_protected_manifests_have_zero_sha256_drift(manifest_name, count):
    research = ROOT / "results/research"
    manifest = research / manifest_name
    if not manifest.is_file() and manifest.name == "assessment_code_manifest.json":
        # The archive producer stores this manifest with four_module_evaluation.
        manifest = research / "four_module_evaluation" / manifest.name
    content = json.loads(manifest.read_text("utf-8"))
    files = content.get("files", content)
    assert len(files) == count
    diffs = []
    for name, expected in files.items():
        path = ROOT / name
        if not path.is_file():
            diffs.append(name)
            continue
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != expected:
                diffs.append(name)
    assert diffs == []
