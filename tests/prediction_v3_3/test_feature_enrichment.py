import duckdb
import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.knowledge_v4_2.empirical_voi import EmpiricalBayesPssiPrior
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view
from pavement_knowledge.prediction_v3_3 import feature_enrichment as fe


@pytest.fixture(scope="module")
def panel():
    return fe.load_panel()


def test_panel_time_bounds_interactions_and_prior(panel):
    test = panel[panel.as_of_year.eq(2024)]
    assert (len(panel), len(test)) == (52836, 11052)
    assert panel.esal_traffic_year.le(panel.as_of_year).all()
    assert panel.esal_knowledge_kind.eq("research_prior_or_scenario").all()
    assert "JTG D50-2017" in panel.attrs["esal"]["eta_source"]
    assert panel.eb_pssi_prior_85.between(0, 1, inclusive="neither").all()
    reference = EmpiricalBayesPssiPrior().fit()
    expected = [reference.predict(u, 85).probability for u in test.itertuples(index=False)]
    np.testing.assert_allclose(test.eb_pssi_prior_85, expected, atol=1e-12, rtol=0)
    base = panel.base_thickness_cm.mask(panel.has_thickness_conflict.fillna(False))
    np.testing.assert_allclose(panel.base_x_alligator, base * panel.has_alligator_crack)
    np.testing.assert_allclose(panel.base_x_load, base * panel.service_load_ratio_mid)
    patch_only = panel.patch_trace_item_count_t.gt(0) & panel.distress_item_count_t.eq(0)
    assert patch_only.any() and panel.loc[patch_only, "has_non_patch_distress"].eq(0).all()


def test_future_evidence_invariance(monkeypatch):
    raw = fe.PanelForecastAdapter().adapt(fe.ROOT / fe._PANEL)
    sample = raw[raw.as_of_year.isin([2022, 2024])]
    before = fe.enrich_features(sample)
    connect = duckdb.connect

    def perturbed(path, *, read_only):
        assert read_only
        db = connect(path, read_only=True)
        # Connection-local views shadow the read-only tables. Modify future source rows
        # even though *both* origins are evaluated in one call.
        for table, key, field, changed in [
            ("inspections", "evaluation_year", "pssi", "100 - pssi"),
            ("traffic_records", "traffic_year", "vehicle_type_1_count", "vehicle_type_1_count + 50000"),
            ("distress_records", "evaluation_year", "measured_value", "0"),
        ]:
            db.execute(f"""CREATE TEMP VIEW {table} AS SELECT * REPLACE
                (CASE WHEN {key}>2022 THEN {changed} ELSE {field} END AS {field})
                FROM pavement_knowledge.main.{table}""")
        return db

    monkeypatch.setattr(duckdb, "connect", perturbed)
    after = fe.enrich_features(sample)
    past = sample.as_of_year.eq(2022)
    cols = list(fe.PHYSICS_FEATURES)
    pd.testing.assert_frame_equal(before.loc[past, cols], after.loc[past, cols], check_exact=True)
    for col in ("esal_cumulative_mid", "eb_pssi_prior_85", "has_non_patch_distress"):
        assert before.loc[~past, col].ne(after.loc[~past, col]).any()


def test_route_holdout_does_not_fit_its_own_pssi(panel):
    origin = panel[panel.as_of_year.eq(2024)]
    route = origin.route_id.iloc[0]
    p = fe.refit_eb_pssi(origin, excluded_routes=(route,))
    assert p.index.equals(origin.index) and p.notna().all()
    assert p[origin.route_id.eq(route)].nunique() == 1
    assert p[origin.route_id.ne(route)].nunique() > 1


def test_operational_parity_with_knowledge_v42():
    snapshot = fe.load_operational()
    assert len(snapshot) == 14090 and snapshot.input_mode.eq("pci_fallback").sum() == 5456
    assert "pci_standard_forecast" not in snapshot and "target_year" not in snapshot
    units = {u.segment_id: u for u in load_holistic_view()}
    for key in fe.PHYSICS_FEATURES[:7]:
        expected = [getattr(units[sid], key) for sid in snapshot.segment_id]
        np.testing.assert_allclose(snapshot[key], expected, atol=1e-10, rtol=1e-14)


def test_cement_audit_uses_one_sheet_per_matched_transition():
    report = fe.audit_cement_pavement()
    assert [(r["cement"], r["asphalt"]) for r in report["annual_counts"]] == [
        (164, 13957), (92, 22237), (92, 22237), (92, 22503), (164, 22431), (164, 30581)]
    matched = [r for r in report["annual_transitions"] if r["from_surface"] == r["to_surface"]]
    assert [r["n"] for r in matched] == [40, 44, 44, 40, 80]
    assert matched[-1]["mean_delta_pci"] == pytest.approx(-15.76325)
    assert "Exclude cement" in report["scope_boundary"]
