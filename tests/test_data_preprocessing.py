"""Unit and integration tests for P1 data cleaning, parsers, standardization, and DuckDB integrity."""

from __future__ import annotations

import duckdb
import pandas as pd
import pytest

from pavement_knowledge.config import find_project_root
from pavement_knowledge.ingestion.locator import fetch_excel_cell
from pavement_knowledge.preprocessing.parsers import (
    build_treatment_alias_index,
    normalize_stake_interval,
    parse_layer_spec,
    parse_stake_to_meters,
    split_and_parse_maintenance_text,
)


def test_stake_and_interval_parsers_edge_cases() -> None:
    # Standard K+m and numeric formats
    r1 = parse_stake_to_meters("K52+373")
    assert r1.meters == pytest.approx(52373.0)
    assert r1.raw_value == "K52+373"
    assert r1.parse_error is None

    r2 = parse_stake_to_meters("ZK307+683.5")
    assert r2.meters == pytest.approx(307683.5)
    assert r2.prefix == "ZK"

    # Chainage marker preservation
    r3 = parse_stake_to_meters("K10+200（长链50m）")
    assert r3.meters == pytest.approx(10200.0)
    assert r3.has_chainage_flag is True

    # Reversed raw bounds normalization + length mismatch check
    iv_rev = normalize_stake_interval("K53+000", "K52+900", reported_length_m=100.0)
    assert iv_rev.start_m == pytest.approx(52900.0)
    assert iv_rev.end_m == pytest.approx(53000.0)
    assert iv_rev.is_reversed_raw is True
    assert iv_rev.has_length_mismatch is False

    # Zero length detection
    iv_zero = normalize_stake_interval(51000, 51000)
    assert iv_zero.is_zero_length is True
    assert "zero_length_interval" in iv_zero.anomaly_flags


def test_compound_layer_and_maintenance_text_parsers() -> None:
    patterns = [
        {
            "code": "MAT_GRADED_CRUSHED_STONE",
            "match_regex": "(?<!水泥稳定)级配碎石",
            "standard_name": "级配碎石柔性基层",
            "material_family": "unbound_granular",
            "gradation": "GCS",
            "is_modified": False,
        },
        {
            "code": "MAT_CTB",
            "match_regex": "水泥稳定(级配)?碎石",
            "standard_name": "水泥稳定碎石",
            "material_family": "cement_stabilized_base",
            "gradation": "CTB",
            "is_modified": False,
        },
    ]
    # Compound sub-layer cell from Xinbo G0422 inverted base
    sublayers = parse_layer_spec("10cm级配碎石,36cm4~5%水泥稳定级配碎石", patterns)
    assert len(sublayers) == 2
    assert sublayers[0].thickness_cm == pytest.approx(10.0)
    assert sublayers[0].material_code == "MAT_GRADED_CRUSHED_STONE"
    assert sublayers[1].thickness_cm == pytest.approx(36.0)
    assert sublayers[1].material_code == "MAT_CTB"
    assert "水泥剂量" in (sublayers[1].modifier_or_binder_detail or "")

    # Maintenance multi-year split & 4cmGAC-16 non-coercion check
    alias_idx = build_treatment_alias_index(
        [
            {
                "treatment_id": "TRT_SUPER_MICRO_SURFACING",
                "standard_name": "超级微表处",
                "preliminary_category": "surface_treatment",
                "process_type": "fiber_modified_micro_surfacing",
                "review_status": "approved",
                "aliases": [{"raw_alias": "1cm超级微表", "thickness_cm": 1.0}],
            },
            {
                "treatment_id": "TRT_UNVERIFIED_4CM_GAC16",
                "standard_name": "4cmGAC-16面层措施(工艺待核实)",
                "preliminary_category": "pending_verification",
                "process_type": "unknown_mill_or_overlay",
                "gradation_code": "GAC-16",
                "nominal_max_aggregate_mm": 16,
                "review_status": "pending_review",
                "aliases": [{"raw_alias": "4cmGAC-16", "thickness_cm": 4.0}],
            },
        ]
    )
    items = split_and_parse_maintenance_text("2024年1cm超级微表,2017年4cmGAC-16,2025年新未知试验涂层", alias_idx)
    assert len(items) == 3
    assert items[0].reported_year == 2024
    assert items[0].thickness_cm == pytest.approx(1.0)
    assert items[0].review_status == "approved"

    # Must NOT coerce 4cmGAC-16 into milling!
    assert items[1].reported_year == 2017
    assert items[1].treatment_id == "TRT_UNVERIFIED_4CM_GAC16"
    assert items[1].review_status == "pending_review"
    assert items[1].process_type == "unknown_mill_or_overlay"

    # Unknown measure enters pending_review
    assert items[2].review_status == "pending_review"
    assert items[2].treatment_id.startswith("TRT_PENDING_")


def test_p1_duckdb_and_parquet_integrity_and_cell_spot_check() -> None:
    root = find_project_root()
    db_path = root / "databases" / "pavement_knowledge.duckdb"
    assert db_path.exists(), "DuckDB database must exist after P1"

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # 1. Verify all 136,370 raw rows are accounted for in source_records with unique PK
        srec_cnt = con.execute("SELECT COUNT(*), COUNT(DISTINCT source_record_id) FROM source_records").fetchone()
        assert srec_cnt == (136370, 136370)

        # 2. Verify 7 distinct routes (S14 split into East and West) & rehab_year_status='unknown'
        routes = con.execute("SELECT route_id, route_code, rehab_year_status FROM routes ORDER BY route_id").fetchall()
        assert len(routes) == 7
        route_ids = {r[0] for r in routes}
        assert "S14_XINYANG_EAST" in route_ids
        assert "S14_XINYANG_WEST" in route_ids
        assert all(r[2] == "unknown" for r in routes)

        # 3. Verify inspections count = 60346 + 68270 + 372 + 5726 = 134714, and blank maintenance = 'unknown'
        insp_cnt = con.execute("SELECT COUNT(*) FROM inspections").fetchone()[0]
        assert insp_cnt == 134714
        maint_statuses = {
            r[0] for r in con.execute("SELECT DISTINCT maintenance_history_status FROM inspections").fetchall()
        }
        assert maint_statuses == {"reported", "unknown"}

        # 4. Verify zero vs positive distress & patch trace isolation
        dist_states = dict(
            con.execute("SELECT value_state, COUNT(*) FROM distress_records GROUP BY value_state").fetchall()
        )
        assert dist_states.get("measured_positive") == 33525
        assert dist_states.get("measured_zero") == 7

        # 5. Verify 52 corridor-year-measure groups & conflict events preserved
        grp_cnt = con.execute(
            "SELECT COUNT(DISTINCT route_id || '|' || CAST(reported_year AS VARCHAR) || '|' || raw_measure_name) FROM maintenance_observations"
        ).fetchone()[0]
        assert grp_cnt == 52

        conf_ev_cnt = con.execute(
            "SELECT COUNT(*) FROM maintenance_events WHERE event_status = 'conflict'"
        ).fetchone()[0]
        assert conf_ev_cnt > 0  # Xinbo 2024/2025 UHPP + Xinyang East 2022/2023 Novachip

        # 6. Verify all 214 Hehuiguan bridge thickness conflicts recorded
        hhg_conf = con.execute(
            "SELECT COUNT(*) FROM pavement_structures WHERE route_id = 'S6_HEHUIGUAN' AND has_thickness_conflict = TRUE"
        ).fetchone()[0]
        assert hhg_conf == 214

        # 7. Spot-check standardized inspection row back to actual raw Excel cell
        sample_insp = con.execute(
            """
            SELECT route_id, tci, quality_flags, source_locator
            FROM inspections
            WHERE tci < 0
            """
        ).fetchone()
        assert sample_insp is not None
        assert sample_insp[0] == "S51_YUNLUO"
        assert sample_insp[1] == pytest.approx(-7.14)
        assert "out_of_range:TCI=-7.14" in sample_insp[2]
        raw_cell = fetch_excel_cell(
            root,
            sample_insp[3].replace("!R38", "!AA38"),
        )
        assert float(raw_cell.value) == pytest.approx(-7.14)
    finally:
        con.close()
