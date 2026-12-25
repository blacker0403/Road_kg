from collections import Counter

import duckdb
import pytest

from pavement_knowledge.knowledge_v4_1 import load_config as load_v41
from pavement_knowledge.knowledge_v4_2 import KNOWLEDGE_KIND, ROOT, load_config
from pavement_knowledge.knowledge_v4_2.holistic_view import VEHICLES, load_holistic_view, traffic_load_class


@pytest.fixture(scope="module")
def units():
    return load_holistic_view()


def test_operational_population_and_dominant_structure(units):
    assert len(units) == len({u.segment_id for u in units}) == 14_090
    assert sum(u.candidate for u in units) == 388
    assert sum(u.maintenance_triage == "rehab_review_queue" for u in units) == 86
    assert Counter(u.structure_category for u in units) == dict(subgrade=10042, bridge=3432, tunnel=616)
    assert sum(u.has_bridge_overlap for u in units) == 4358
    assert sum(u.has_tunnel_overlap for u in units) == 665
    assert sum(u.has_bridge_overlap and u.has_tunnel_overlap for u in units) == 9
    assert sum(u.candidate and u.has_bridge_overlap for u in units) == 72
    assert sum(u.candidate and u.has_tunnel_overlap for u in units) == 6
    assert sum(u.multi_structure for u in units) == 1961
    assert sum(u.coverage_tie for u in units) == 50
    assert sum(u.has_thickness_conflict for u in units) == 1974
    for u in units:
        assert u.facts["structure_category"] == u.structure_category in u.structure_categories
        assert u.facts["has_bridge_overlap"] == u.has_bridge_overlap == ("bridge" in u.structure_categories)
        assert u.facts["has_tunnel_overlap"] == u.has_tunnel_overlap == ("tunnel" in u.structure_categories)
        assert 0 < u.coverage_ratio <= 1 and u.structure_source_record_ids
        assert u.multi_structure == (len(u.structure_source_record_ids) > 1)
    assert any(u.structure_layer_ids and u.base_thickness_cm and u.surface_thickness_cm for u in units)


def test_paired_distress_preserves_units_zeros_and_pci_basis(units):
    assert sum(u.has_alligator_crack for u in units) == 48
    assert sum(u.has_non_patch_distress for u in units) == 1086
    assert sum(u.candidate and u.has_non_patch_distress for u in units) == 176
    assert sum(u.candidate and u.requires_dual_point_coring for u in units) == 15
    totals = {k: sum(u.distress[k].count for u in units) for k in units[0].distress}
    assert totals == dict(alligator_crack=48, transverse_crack=763, longitudinal_crack=300,
                          block_crack=4, pothole=66, raveling=34, strip_patch=6242, block_patch=141)
    assert sum(u.distress["pothole"].measured_zero_count for u in units) == 1
    assert max(u.patch_gap for u in units) > 0
    for u in units:
        assert u.facts["has_alligator_crack"] == u.has_alligator_crack
        assert u.facts["has_non_patch_distress"] == u.has_non_patch_distress == any(
            d.count > 0 for k, d in u.distress.items() if k not in ("strip_patch", "block_patch"))
        assert u.patch_gap == u.pci_repaired - u.pci_standard
        assert u.pci_standard == u.facts["pci"]
        if u.has_alligator_crack:
            crack = u.distress["alligator_crack"]
            assert crack.area_m2 > 0 and crack.severities and crack.record_ids
            assert u.requires_dual_point_coring
            assert {"基层结构破坏", "沥青面层结构破坏"} <= set(u.candidate_cause_types)
        strip = u.distress["strip_patch"]
        assert strip.area_m2 is None and (strip.length_m > 0) == bool(strip.count)
        assert strip.equivalent_area_m2 == strip.length_m * 0.2


def test_history_is_exact_lane_pre_2025_and_never_supplies_current_pssi(units):
    with duckdb.connect(str(ROOT / load_v41()["operational_benchmark"]["database"]), read_only=True) as db:
        pqi = dict(db.execute("""
            SELECT source_record_id, (evaluation_year, pssi, route_id, direction_code, lane_code,
                                      start_stake_m, end_stake_m)
            FROM inspections WHERE source_table_type='PQI' AND pavement_type='asphalt' AND evaluation_year <= 2024
        """).fetchall())
    assert sum(u.hist_pssi_year is not None for u in units) == 6280
    for u in units:
        assert "pssi" not in u.facts
        if u.hist_pssi_year is not None:
            assert u.hist_pssi_year <= 2024 and u.hist_pssi_lag_years == 2025 - u.hist_pssi_year
            assert u.stale_per_jtg5421_4_3_1
            assert pqi[u.hist_pssi_source_record_id] == (
                u.hist_pssi_year, u.hist_pssi_value, u.route_id, u.direction_code, u.lane_code, u.start_m, u.end_m)
        else:
            assert u.hist_pssi_value is u.hist_pssi_source_record_id is u.hist_pssi_lag_years is None


def test_directional_esal_and_load_boundaries(units):
    cfg = load_config()["esal"]
    bounds = cfg["load_class_boundaries"]
    for i, (name, lo) in enumerate(bounds.items()):
        assert traffic_load_class(lo, bounds) == name
        if i:
            assert traffic_load_class(lo - 1, bounds) == list(bounds)[i - 1]
    # One single-section direction, with no extra 0.5 factor or second heavy-vehicle term.
    u = next(u for u in units if 2025 not in u.traffic_imputed_years
             and len(u.traffic_source_record_ids) == len(u.traffic_years))
    with duckdb.connect(str(ROOT / load_v41()["operational_benchmark"]["database"]), read_only=True) as db:
        (counts, heavy), = db.execute(f"""
            SELECT ({', '.join(VEHICLES)}), heavy_vehicle_veh_per_day FROM traffic_records
            WHERE traffic_year=2025 AND source_record_id IN (SELECT unnest(?))
        """, [list(u.traffic_source_record_ids)]).fetchall()
    assert sum(counts[2:]) == heavy
    daily = sum(n * cfg["factors"]["baseline"][k] for n, k in zip(counts, VEHICLES, strict=True))
    assert u.esal_annual_mid == pytest.approx(365 * cfg["eta"][u.lane_count] * daily)


def test_service_scenarios_keep_partial_coverage_and_outliers_visible(units):
    assert sum(u.traffic_scope == "route_direction_proxy" for u in units) == 57
    assert any(u.traffic_partial_coverage_years for u in units)
    assert any(u.route_id == "G2518_YUNLUO" and 2022 in u.traffic_outlier_years for u in units)
    for u in units:
        assert u.knowledge_kind == KNOWLEDGE_KIND == "research_prior_or_scenario"
        assert max(u.traffic_years) <= 2025 and u.traffic_source_record_ids
        assert set(u.traffic_outlier_years) <= set(u.traffic_imputed_years)
        assert u.esal_annual_lo <= u.esal_annual_mid <= u.esal_annual_hi
        assert u.esal_cumulative_lo <= u.esal_cumulative_mid <= u.esal_cumulative_hi
        assert u.service_load_ratio_lo <= u.service_load_ratio_mid <= u.service_load_ratio_hi
        assert u.service_load_ratio_mid == u.esal_cumulative_mid / u.design_cumulative_axle_loads
        assert not {"traffic_load_class_interval", "service_load_ratio_hi", "rut_depth_mm",
                    "structural_strength_adequate", "base_intact", "bridge_load_check_passed"} & u.facts.keys()
