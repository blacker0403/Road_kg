import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_3 import annual_model_v3_3 as annual


def test_head_objectives_and_causal_allowlist():
    assert annual.point_metrics([95, 91], [95, 91], [92, 95]) == {
        "n": 2, "q50_mae": 0., "mean_rmse": np.sqrt(12.5)}
    for columns in annual.STAGES.values():
        assert len(columns) == len(set(columns))
        assert columns == annual.feature_columns(columns)
        assert not any(c.startswith(("k2c_", "k2d_")) for c in columns)


def test_probability_partial_pooling_and_time_guards():
    history = pd.DataFrame(dict(as_of_year=2022, after_eval_year=2023, trained_through=2022,
        partition="prob", route_id="A", input_mode="pci_fallback", tau_crit=90., raw=[.01, .1, .4],
        target_pci_standard_t1=[95., 91., 88.], panel_row_id=[1, 2, 3]))
    cal = annual.HierarchicalRisk(history, 2023)
    query = history.assign(as_of_year=2023, route_id=["A", "B", "B"])
    p = cal.predict(query, pd.Series([.1, .1, 0.]))
    k = annual.CFG["calibration"]["route_strength"]
    assert p[0] == pytest.approx((1+k*p[1])/(3+k))
    assert 0 < p[2] < p[1] < 1
    with pytest.raises(ValueError, match="prequential"):
        annual.HierarchicalRisk(history.assign(trained_through=2023), 2023)
    with pytest.raises(ValueError, match="Ineligible"):
        annual.HierarchicalRisk(history, 2022)


def test_asymmetric_local_tails_exclude_query_block():
    hist = pd.DataFrame(dict(panel_row_id=np.arange(32), partition="interval", as_of_year=2022,
        after_eval_year=2023, trained_through=2022, route_id="A", spatial_block_id=np.arange(32),
        predicted_drop=1., pci_standard_t=90., baseline_gap=0., input_mode="full_5"))
    query = hist.iloc[:1].assign(as_of_year=2024, tau_crit=90.)
    point = pd.DataFrame(dict(pci_standard_p_degrade=[.5], pci_standard_mu_minus=[2.]))
    for i in annual.INDICES:
        hist[i+"_down"], hist[i+"_up"] = 2., .5
        point[i+"_q10"], point[i+"_q50"], point[i+"_q90"] = 89., 90., 92.
    hist.loc[0, "pci_standard_down"] = 500.
    result = annual.AsymmetricRiskCQR(hist, 2023).predict(query, point)
    assert result.pci_standard_conformal_lo.item() == 87.
    assert result.pci_standard_conformal_hi.item() == 93.
    with pytest.raises(ValueError, match="Ineligible"):
        annual.AsymmetricRiskCQR(hist.assign(partition="fit"), 2023)


@pytest.fixture(scope="module")
def fitted():
    panel = annual.load_panel()
    return panel, annual.fit_annual_model(panel[panel.after_eval_year.le(2024)])


def test_prediction_boundary_rejects_future_or_absent_evidence(fitted):
    panel, model = fitted
    query = panel[panel.as_of_year.eq(2024)].iloc[:10]
    for field in ("traffic_year", "esal_traffic_year"):
        with pytest.raises(ValueError, match="Future evidence"):
            model.predict(query.assign(**{field: 2025}))
    with pytest.raises(ValueError, match="Incomplete enriched schema"):
        model.predict(query.drop(columns="eb_pssi_prior_85"))
    pd.testing.assert_frame_equal(model.predict(query), model.predict(query.assign(target_pci_standard_t1=0.)))


def test_backtest_and_operational_contracts(fitted):
    panel, model = fitted
    with pytest.raises(ValueError, match="Ineligible"):
        annual.fit_annual_model(panel)
    test = annual.backtest_frame(panel, model=model)
    op = annual.operational_snapshot(model=model)
    for frame, n, year, fall in [(test, 11052, 2024, 2417), (op, 14090, 2025, 5456)]:
        assert len(frame) == n == frame.segment_id.nunique()
        assert frame.trained_through.eq(2024).all() and frame.target_year.eq(year+1).all()
        assert frame.knowledge_kind.eq("model_prediction").all() and frame.advisory_only.all()
        assert frame.prob_lt_threshold.between(0, 1, inclusive="neither").all()
        fallback = frame.input_mode.eq("pci_fallback")
        assert fallback.sum() == fall
        for i in annual.INDICES:
            names = [i+s for s in ("_q50", "_mean_forecast", "_conformal_lo", "_conformal_hi")]
            q, mean, lo, hi = frame[names].to_numpy().T
            valid = np.ones(n, bool) if i == annual.PCI else ~fallback.to_numpy()
            assert (np.isfinite(q+mean+lo+hi) == valid).all()
            assert frame.loc[~valid, names].isna().all().all()
            assert ((lo[valid] >= 0) & (lo[valid] <= q[valid]) &
                    (q[valid] <= hi[valid]) & (hi[valid] <= 100)).all()
        assert frame.pqi_prob_lt90_cdf[fallback].isna().all()
    comparison = annual.compare_v31(panel, test).set_index(["stratum", "version"])
    old, new = (comparison.loc["pci_fallback", version] for version in ("v3_1", "v3_3"))
    assert new.zero_probability_misses == 0
    assert all(new[k] <= old[k] for k in ("brier", "log_loss", "ece"))
    old, new = (comparison.loc["low_fallback", version] for version in ("v3_1", "v3_3"))
    assert new.n == old.n == 38 and new.width < old.width and new.winkler < old.winkler
    assert new.hits >= old.hits
