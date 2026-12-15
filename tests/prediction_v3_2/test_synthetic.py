import numpy as np

from pavement_knowledge.prediction_v3_2.synthetic import _cohort, synthetic_validation


def test_synthetic_truth_and_project_clustering():
    _, reg, x, _, d, r = _cohort(np.random.default_rng(12), 2019, 100)
    np.testing.assert_allclose(x[1:], x[:-1]-d+r)
    assert np.all((d == 0) | ((d >= 1) & (d <= 4)))
    assert reg.event_id.nunique() == 10 and reg.groupby("event_id").size().eq(5).all()
    assert np.count_nonzero(r) == np.count_nonzero(r[2]) == 50


def test_held_out_recovery_and_coverage_are_measured():
    scores = synthetic_validation().set_index("parameter")
    np.testing.assert_allclose(scores.absolute_error, (scores.truth-scores.estimate).abs())
    err, est = scores.absolute_error, scores.estimate
    assert err.sigma_obs < .1 and err.mean_D < .2 and err.rho < .05 and err.mean_R < .5
    assert est.x_rmse < est.raw_y_rmse and err.x_bias < .1
    assert 0 < est.p_loss < 1 and est.positive_D > 0
    for state in ("x", "y"):
        assert 0 < est[state+"_coverage80"] <= est[state+"_coverage90"] <= 1
