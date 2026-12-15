"""Independent candidate counting, recovery and intervention boundary checks."""
import json

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from pavement_knowledge.prediction_v3_2 import PANEL
from pavement_knowledge.prediction_v3_2.evidence import event_links
from pavement_knowledge.prediction_v3_2.intervention_model import (
    SPARSE, Treatment, build_registry, descriptive_support, estimate, fit_treatments, predict_rho,
)


def test_full_registry_counts_projects_and_distinguishes_mixed_sources():
    reg = build_registry(pd.read_parquet(PANEL), event_links())
    assert not reg.duplicated(["event_id", "segment_id"]).any()
    assert reg.event_id.nunique() == 771
    rows = reg[reg.eligible_at_lock]
    assert (rows.event_id.nunique(), rows.project_cluster_id.nunique(), len(rows)) == (123, 64, 596)
    assert rows.before_eval_year.eq(rows.reported_year-1).all()
    assert rows.after_eval_year.eq(rows.reported_year+1).all() and rows.after_eval_year.max() == 2024
    assert rows.source_granularity.eq("lane_segment").all() and rows.coverage_ratio.eq(1).all()
    assert not rows.project_has_backfill.any() and not rows.event_status.eq("conflict").any()
    assert not rows.duplicated(["segment_id", "reported_year"]).any()
    stats = descriptive_support(reg, 2024).set_index("treatment_id")
    nova = stats.loc["TRT_NOVACHIP"]
    assert (nova.n_projects, nova.mixed_projects, nova.mixed_units) == (0, 13, 51)
    assert (stats.n_units > stats.n_projects).any()
    assert stats.loc["TRT_SUPER_MICRO_SURFACING", "n_projects"] == 40
    assert stats.loc["TRT_SUPER_MICRO_SURFACING", "n_event_records"] == 79


def _synthetic():
    # X loses one point before and one after a known 60% restoration.
    n = 24
    y = np.linspace(75, 99, n)
    tr = pd.DataFrame(dict(
        treatment_id="TRT_HET_P", event_id=np.arange(n)//3, route_id="train", source_granularity="lane_segment",
        coverage_ratio=1., conflict_year=np.nan, first_evidence_year=2023, reported_year=2023,
        complete_window=True, other_year=np.nan, project_backfill_year=np.nan,
        is_standard_100m=True, pci_before=y, pci_after=y-2+.6*(101-y), net_change_2y=-2+.6*(101-y),
        as_of_year=2022, before_eval_year=2022, after_eval_year=2024, traffic_year=2022,
        heavy_vehicle_veh_per_day=800, service_age_years=10))
    co = pd.DataFrame(dict(
        after_eval_year=2024, pci_standard_t=y, target_pci_standard_t1=y-1, suspected_routine_patch=False,
        first_lane_year=np.nan, first_direction_year=np.nan, conflict_year=np.nan, dated_events="",
        history_provided_t=True, history_provided_t1=True))
    return tr, co


def test_known_gap_fraction_and_future_mutation():
    reg, controls = _synthetic()
    model, _ = fit_treatments(reg, controls)
    req = Treatment(treatment_id="TRT_HET_P", segment_id="a", treatment_year=2027, timing="pre_inspection")
    fitted = estimate(model, req, x_pre=88.)
    assert fitted["point_estimate"] == pytest.approx(.60, abs=1e-6)
    assert fitted["rho_lo"] <= fitted["point_estimate"] <= fitted["rho_hi"]
    rho = predict_rho(model, "TRT_HET_P", np.array([[80., 88.], [97., 100.]]))
    np.testing.assert_allclose(rho, .6, atol=1e-6)
    future = reg.assign(after_eval_year=2025, reported_year=2024, pci_after=0., net_change_2y=-99.)
    altered = reg.assign(project_backfill_year=2025, other_year=2025, conflict_year=2025)
    trial, _ = fit_treatments(pd.concat([altered, future]),
                              pd.concat([controls, controls.assign(after_eval_year=2025, target_pci_standard_t1=0.)]))
    assert json.dumps(trial, allow_nan=False) == json.dumps(model, allow_nan=False)
    with pytest.raises(ValueError):
        fit_treatments(reg, controls, cutoff=2025)


def test_sparse_does_not_inherit_peer_effect_or_hide_assumptions():
    model, _ = fit_treatments(*_synthetic())
    args = dict(treatment_id="TRT_NOVACHIP", segment_id="a", treatment_year=2027)
    req = Treatment(**args, timing="pre_inspection")
    sparse = estimate(model, req, x_pre=88.)
    assert sparse["related_methods"]["TRT_HET_P"] == 8 and sparse["evidence_tier"] == SPARSE
    assert sparse["point_estimate"] is sparse["applied_rho"] is None and sparse["evidence_gap"]
    assert predict_rho(model, req.treatment_id, 88.) is None
    alt = Treatment(**args, timing="post_inspection", user_assumption=.4)
    assumed = estimate(model, alt, x_pre=88.)
    assert (req.effective_year, alt.effective_year) == (2027, 2028)
    assert assumed["point_estimate"] is None and assumed["applied_rho"] == .4
    assert assumed["scenario_source"] == "user_assumption"
    for invalid in ({"timing": "unknown"}, {"timing": "pre_inspection", "user_assumption": 1.1}):
        with pytest.raises(ValidationError):
            Treatment(**args, **invalid)
