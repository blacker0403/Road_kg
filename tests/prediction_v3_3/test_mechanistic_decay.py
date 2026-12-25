import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_3 import mechanistic_decay as md


@pytest.fixture(scope="module")
def fitted():
    panel = md.load_panel()
    model = md.fit_mechanistic(panel[panel.after_eval_year.le(2024)], cutoff=2024, sensitivity=md.SENSITIVITY)
    return panel, model, md.load_operational()


def test_joint_identification_and_spatial_censoring(fitted):
    _, model, _ = fitted
    coef = model.coefficients()
    assert coef["beta_age"] > 0 and coef["beta_esal"] > 0
    assert set(coef["effects"]) == set(md.ACTIVE)
    for effects in coef["effects"].values():
        offsets = [v for k, v in effects.items() if k.startswith("route_")]
        assert len(offsets) == 7 and sum(offsets) == pytest.approx(0, abs=1e-12)
        assert {"structure_category_bridge", "structure_category_tunnel", "base_category_rigid_base",
                "base_category_composite_base", "surface_thickness_cm", *md.DISTRESS} <= effects.keys()
    assert model.sensitivity.route_rms.is_monotonic_decreasing
    assert model.sensitivity.beta_age.nunique() > 1 and model.sensitivity.beta_esal.nunique() > 1
    d = model.diagnostics.query("indicator == 'pci_standard'").set_index("method")
    assert d.at_risk.eq(37288).all() and d.retained.eq(32226).all()  # includes 36 unmatched starts
    assert d.at["trimmed_ipcw_p95", "max_weight"] < d.at["trimmed_ipcw_p99", "max_weight"]
    assert d.at["trimmed_ipcw_p99", "max_weight"] < d.at[md.PRIMARY, "max_weight"]
    assert d.at["doubly_robust", "signed_negative_n"] > 0


def test_model_rejects_leakage_and_uses_only_origin_covariates(fitted):
    panel, model, query = fitted
    with pytest.raises(ValueError, match="Ineligible"):
        md.fit_mechanistic(panel, cutoff=2024)
    for year in ("esal_traffic_year", "traffic_year"):
        with pytest.raises(ValueError, match="Future traffic"):
            model.predict(query.assign(**{year: 2026}))
    a = query.iloc[:20]
    pd.testing.assert_frame_equal(model.predict(a), model.predict(a.assign(target_pci_standard_t1=-1.)))
    with pytest.raises(ValueError, match="origin"):
        model.predict(panel[panel.as_of_year.eq(2023)])


def test_unmatched_starts_recover_origin_fields_without_future_labels(fitted):
    panel, _, _ = fitted
    roster = md._risk_set(panel[panel.after_eval_year.le(2024)], 2024)
    unmatched = roster[roster._merge.eq("left_only")]
    assert len(unmatched) == 36 and not unmatched.retained.any()
    assert unmatched.target_pci_standard_t1.isna().all()
    assert unmatched.esal_annual_mid.gt(0).all() and unmatched.service_age_years.eq(19).all()
    assert unmatched[md.DISTRESS].eq(0).all().all()
    assert unmatched.surface_thickness_cm.isna().all()  # no asphalt structure for these intervals


def test_growth_is_physical_and_anchor_is_measured(fitted):
    _, model, query = fitted
    # Hold every covariate but age or exposure fixed. The second period advances both.
    row = query[query.input_mode.eq("full_5")].iloc[:1]
    esal = row.esal_annual_mid.item()
    params = model.coefficients()
    y = model.predict(row, horizon=2, growth=.05)
    loss = row.pci_standard_t.item()-y.pci_standard.iloc[0]
    assert loss > 0
    ratio = np.exp(params["beta_age"]+params["beta_esal"]*(np.log1p(esal*1.05)-np.log1p(esal)))
    assert y.pci_standard.iloc[0]-y.pci_standard.iloc[1] == pytest.approx(loss*ratio)
    zero = row.assign(esal_annual_mid=0.)
    np.testing.assert_array_equal(model.predict(zero).pci_standard, model.predict(zero, growth=.05).pci_standard)


def test_all_scenarios_all_estimators_natural_order_and_pqi(fitted):
    _, model, query = fitted
    paths = md.forecast_envelope(model, query)
    assert len(paths) == 14090*5*4 and paths.knowledge_kind.eq("model_prediction").all()
    assert paths.advisory_only.all() and paths.target_year.eq(paths.as_of_year+paths.horizon).all()
    assert not paths.duplicated(["segment_id", "horizon", "scenario"]).any()
    scores, groups = md._summaries(paths, query)
    assert scores.rises.sum() == 0
    fall = paths.input_mode.eq("pci_fallback")
    assert fall.sum() == 5456*5*4
    for i in md.INDICES:
        values = paths[[i+"_"+m for m in md.METHODS]]
        np.testing.assert_allclose(paths[i+"_min"], values.min(axis=1))
        np.testing.assert_allclose(paths[i+"_max"], values.max(axis=1))
        if i != md.PCI:
            assert values.loc[fall].isna().all().all() and values.loc[~fall].notna().all().all()
    for method in md.METHODS:
        expected = sum(paths[f"{i}_{method}"]*w for i, w in md.PROFILE.items())
        np.testing.assert_allclose(paths["pqi_"+method], expected)
    assert groups[groups.indicator.eq("pbi")].baseline_minus_high.eq(0).all()
    for dimension, d in groups[groups.indicator.eq(md.PCI)].groupby("dimension"):
        assert d.baseline_minus_high.gt(0).all() and d.baseline_minus_high.nunique() == len(d)
