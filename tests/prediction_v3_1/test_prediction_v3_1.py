"""Numerical, causal and cross-network contracts of the isolated Phase B release."""
from copy import deepcopy
import json

import numpy as np
import pandas as pd
import pytest
from scipy.stats import genpareto

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.forecast_primitives import SoftConstrainedMarkov, states
from pavement_knowledge.prediction_v3_1 import CFG, DATA_V2, META, PCI, ROOT, SUBINDICES, qname
from pavement_knowledge.prediction_v3_1.clustered_nex_cqr import (
    ClusteredNexCQR, cluster_quantiles, forward_scores,
)
from pavement_knowledge.prediction_v3_1.copula_joint_pqi import (
    CopulaPQI, box_components, empirical_crps, rank_correlation, studentized_scores,
)
from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import bootstrap_pairs, reliability
from pavement_knowledge.prediction_v3_1.forecast import fit_forecaster, synthetic_validation
from pavement_knowledge.prediction_v3_1.integrity import Artifacts, protect
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import (
    METHODS, forecast_envelope, natural_transition, risk_roster,
)
from pavement_knowledge.prediction_v3_1.ood_route_gate import (
    DonorCVGate, RouteModeOOD, donor_priors, energy_distance, run_loro,
)
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter, split_history
from pavement_knowledge.prediction_v3_1.three_state_tail_model import (
    Magnitude, Marginal, ZeroInflatedThreeStateModel, calibrate_log_odds, calibrated, fit_shape,
    gpd_quantile, gpd_survival, mixture_cdf_left, mixture_quantiles,
)


@pytest.fixture(scope="module")
def quick():
    cfg = deepcopy(CFG)
    cfg["catboost"].update(iterations=3, thread_count=1, depth=3)
    cfg["copula"]["samples"] = 40
    return cfg


@pytest.fixture(scope="module")
def adapter():
    return PanelForecastAdapter()


@pytest.fixture(scope="module")
def history(adapter):
    return adapter.adapt(DATA_V2/"asphalt_panel_v2.parquet", cutoff=CFG["locked_origin"])


def panel(n=6):
    return pd.DataFrame(dict(route_id="independent", segment_id=[f"U{i}" for i in range(n)], as_of_year=2032,
        start_stake_m=np.arange(n)*1000, pci_standard_t=np.linspace(85, 100, n), rqi_t=95., rdi_t=87.,
        pbi_t=91., sri_t=80.))


def test_external_schemas_and_thresholds(adapter, tmp_path):
    rows = panel()
    rows["highway_grade"] = ["expressway", "class_1", "class_2", "class_3", "custom", "expressway"]
    rows["pavement_type"] = ["asphalt", "cement", "asphalt", "cement", "asphalt", "asphalt"]
    rows.loc[[1, 2, 3], "rdi_t"] = np.nan
    rows.loc[5, "sri_t"] = np.nan
    path = tmp_path/"new.parquet"
    rows.to_parquet(path, index=False)
    frame = adapter.adapt(path)
    pd.testing.assert_frame_equal(frame, adapter.adapt(rows))
    assert frame.tau_crit.tolist() == [90, 85, 80, 80, 90, 90]
    assert frame.input_mode.tolist() == ["full_5", "profile", "profile", "profile", "pci_fallback", "pci_fallback"]
    assert frame.loc[0, "pqi_t"] == pytest.approx(.35*85+.30*95+.15*87+.1*91+.1*80)
    assert frame.loc[1, "pqi_t"] == pytest.approx(.5*88+.30*95+.1*91+.1*80)
    assert frame.loc[2, "pqi_t"] == pytest.approx(.60*91+.40*95)
    scenario = PanelForecastAdapter(scenario=True).adapt(rows)
    assert scenario.loc[0, "pqi_t"] == pytest.approx(.35*85+.4*95+.15*87+.1*80)
    assert scenario.loc[5, "pqi_t"] == pytest.approx(.35*100+.4*95+.15*87+.1*91)
    assert scenario.loc[5, "input_mode"] == "profile"
    assert np.isnan(frame.loc[4, "pqi_t"])
    custom = deepcopy(CFG)
    custom["pqi_profiles"]["custom"] = {"asphalt": {"pci_standard": .8, "rqi": .2}}
    custom["critical_thresholds"]["custom"] = 76.
    ext = PanelForecastAdapter(custom).adapt(rows)
    assert ext.loc[4, "tau_crit"] == 76
    assert ext.loc[4, "pqi_t"] == pytest.approx(97*.8+95*.2)
    custom["pqi_profiles"]["custom"]["asphalt"]["rqi"] = .3
    with pytest.raises(ValueError):
        PanelForecastAdapter(custom).adapt(rows)


@pytest.mark.parametrize("field,value", [
    ("pci_standard_t", np.nan), ("pci_standard_t", 101), ("rqi_t", -1), ("traffic_year", 2033),
    ("maint_max_source_year_t", 2033), ("lag1_evaluation_year", 2032), ("tau_crit", 0),
    ("segment_id", "duplicate"), ("partition", "unsafe"),
])
def test_invalid_panels(adapter, field, value):
    with pytest.raises(ValueError):
        adapter.adapt(panel().assign(**{field: value}))


def test_snapshot_contains_no_outcomes(adapter):
    q = adapter.adapt(DATA_V2/"asphalt_panel_v2.parquet", origin=CFG["locked_origin"])
    assert not q.filter(regex="^target_|^eval_|^after_eval_year|duplicate_flag$").shape[1]
    assert q.index.is_unique
    with pytest.raises(ValueError):
        ZeroInflatedThreeStateModel(["target_pci_standard_t1"])
    with pytest.raises(ValueError):
        adapter.adapt(panel().assign(start_stake_m=0, partition=["fit", "prob"]*3))


@pytest.mark.parametrize("xi", [0., .05, .25])
def test_pot_matches_scipy_and_monotonic_inverse(xi):
    z = np.array([0., .2, 2., 20., 60.])
    np.testing.assert_allclose(gpd_survival(z, 2., xi), .1*genpareto.sf(z, xi, scale=2.))
    u = np.array([.9, .901, .99, .999, .99999])
    np.testing.assert_allclose(gpd_survival(gpd_quantile(u, 2., xi), 2., xi), 1-u)
    d = np.tile(np.linspace(.1, 4., 9), (5, 1))
    mag = Magnitude(d, .05, xi)
    assert np.allclose(mag.beta, (4.-3.26875)/np.log(2.5))
    q = mag.quantile(np.array([0., .1, .105, .2, .65, .9, .93, .999]))
    assert (np.diff(q) > 0).all() and np.allclose(q[:, 5], 4.)
    np.testing.assert_allclose(mag.survival(q[:, 5]), .1)
    v = np.array([.05, .135, .65, .93, .99])
    z = np.diag(mag.quantile(v))
    np.testing.assert_allclose(mag.cdf(z, strict=True), v, atol=1e-9)


def test_atoms_threshold_and_far_tail():
    d = np.full((4, 9), 1.)
    p = np.tile([.25, .5, .25], (4, 1))
    p[0] = [.25, .75, 0.]
    base = np.array([100., 90., 89., 91.])
    risk = mixture_cdf_left(base, p, d, d)
    np.testing.assert_allclose(risk, [.025*np.exp(-9), .25, .775, .025])
    assert risk[0] > 0
    assert not mixture_cdf_left(base, p, d, d, 0.).any()
    q = mixture_quantiles(base, p, d, d, [1e-6, .05, .2, .5, .7, .95, .99999])
    np.testing.assert_array_equal(q[:, 3], base)
    assert (np.diff(q) >= 0).all() and (q[:, 0] < base-1).all() and (q <= 100).all()


def test_tail_shape_and_regularized_monotone_calibration():
    cfg = CFG["tail"]
    assert fit_shape(np.ones(4), np.ones(4), cfg) == (0., 4)
    shape, nz = fit_shape(np.linspace(1, 100, 80), np.ones(80), cfg)
    assert nz == 80 and .24 < shape <= cfg["xi_max"]
    p = np.linspace(0, 1, 101)
    for y in [p < .5, p >= .99, np.ones(101, bool)]:
        coef = calibrate_log_odds(p, y, 2.)
        q = calibrated(p, coef)
        assert (np.diff(q) >= 0).all() and (q > 0).all() and (q <= 1).all()


def test_eb_shrinkage_on_sparse_variable_magnitudes(quick):
    model = ZeroInflatedThreeStateModel(cfg=quick)
    x = np.linspace(0, 1, 50)[:, None]
    y = np.arange(50, dtype=float)+1
    head = model.regress(x, y, np.array([.1, .5, .9]), magnitude=True)
    assert head[1] == .5
    m, q = model.estimates(head, x)
    np.testing.assert_allclose(m, .5*head[2].predict(x)+.5*y.mean())
    np.testing.assert_allclose(q, .5*np.sort(head[3].predict(x), axis=1)+.5*np.quantile(y, [.1, .5, .9]))


def test_fit_rejects_leaks_and_held_route(history, quick):
    fit, prob, held = split_history(history, 2022)
    m = ZeroInflatedThreeStateModel([PCI+"_t"], quick)
    for wrong in (prob.assign(after_eval_year=2024), held, prob.assign(spatial_block_id=fit.spatial_block_id.iloc[0])):
        with pytest.raises(ValueError):
            m.fit(fit, wrong, [PCI], cutoff=2022)
    with pytest.raises(ValueError):
        m.fit(fit, prob, [PCI], cutoff=2022, excluded=[fit.route_id.iloc[0]])
    m.fit(fit, prob, [PCI], cutoff=2022)
    with pytest.raises(ValueError):
        m.predict(held)
    with pytest.raises(ValueError):
        forward_scores(prob, pd.DataFrame(index=prob.index), m)
    with pytest.raises(ValueError):
        CopulaPQI().fit(prob, {}, cutoff=2021)
    with pytest.raises(ValueError):
        RouteModeOOD().fit(prob, cutoff=2022, excluded=[prob.route_id.iloc[0]])


def test_antithetic_copula_psd_and_crps():
    rng = np.random.default_rng(5)
    pit = rng.random((300, 5))
    pit[:, 2] = pit[:, 1]
    pit[:, 3] = .5
    corr, shrink = rank_correlation(pit)
    assert np.min(np.linalg.eigvalsh(corr)) > 0 and 0 <= shrink <= 1
    np.testing.assert_allclose(np.diag(corr), 1.)
    cop = CopulaPQI()
    cop.corr = corr
    assert CFG["copula"]["primary"] == "gaussian"
    independent = cop.uniforms("independent")
    assert abs(np.corrcoef(independent.T)[1, 2]) < .1
    for family in ("independent", "gaussian", "student_t", "comonotonic"):
        u = cop.uniforms(family)
        assert u.shape == (2000, 5)
        np.testing.assert_allclose(u[:1000]+u[1000:], 1.)
        np.testing.assert_array_equal(u, cop.uniforms(family))
    draws = np.array([[0., 1., 3., 9.], [2., 2., 2., 2.]])
    y = np.array([4., 5.])
    direct = abs(draws-y[:, None]).mean(axis=1)-.5*abs(draws[:, :, None]-draws[:, None, :]).mean(axis=(1, 2))
    np.testing.assert_allclose(empirical_crps(draws, y), direct)


def test_drawwise_pqi_and_missing_index_mask(adapter, quick):
    source = panel()
    source.loc[1, "rdi_t"] = np.nan
    source.loc[2, "rdi_t"] = np.nan
    source["highway_grade"] = ["expressway", "class_2", "expressway", "expressway", "expressway", "expressway"]
    q = adapter.adapt(source)
    grid = np.asarray(quick["quantile_grid"])
    margins = {}
    for i in SUBINDICES:
        base = q[i+"_t"].to_numpy()
        margins[i] = Marginal(base, grid, base, np.tile(base[:, None], (1, len(grid))))
    cop = CopulaPQI(quick)
    cop.cutoff, cop.corr = 2032, np.eye(5)
    pred, draws = cop.synthesize(q, margins, return_draws=True)
    np.testing.assert_allclose(pred.pqi_mean_forecast, q.pqi_t)
    assert np.isnan(draws[2]).all() and pred.pqi_prob_lt90_cdf.isna().sum() == 1
    assert pred.pqi_risk_status.iloc[2] == "unavailable_pci_only"
    with pytest.raises(ValueError):
        cop.synthesize(q.assign(as_of_year=2031), margins)


def test_signed_studentized_maximum_and_scale_bounds(adapter):
    rows = adapter.adapt(panel(2))
    point = {}
    for col in (*SUBINDICES, "pqi"):
        rows["target_"+col+"_t1"] = [96., 90.]
        for t, z in [(.1, 80.), (.2, 85.), (.5, 90.), (.9, 95.)]:
            point[qname(col, t)] = z
    point = pd.DataFrame(point, index=rows.index)
    point["pci_standard_p_recover"] = 0.
    lo, hi, s, t, edge = box_components(rows, point)
    assert edge[1, 0] and lo[1, 0] == 85 and hi[1, 0] == 100
    assert s[0, 0] == CFG["cqr"]["scale_max"][PCI]
    actual = studentized_scores(rows, point)
    truth = rows[["target_"+i+"_t1" for i in SUBINDICES]].to_numpy()
    expected = np.maximum((lo[:, :5]-truth)/s[:, :5], (truth-hi[:, :5])/t[:, :5])
    np.testing.assert_allclose(actual.joint_5, expected.max(axis=1))
    rows.loc[0, "target_pbi_t1"] = np.nan
    assert np.isnan(studentized_scores(rows, point).joint_5.iloc[0])


def test_kernel_borrows_low_baseline_and_respects_blocks():
    n = 32
    h = pd.DataFrame(dict(spatial_block_id=[f"b{k}" for k in range(n)], as_of_year=2016,
                          baseline_gap=np.repeat([-2., 9.], n//2), predicted_drop=.2,
                          input_mode=np.repeat(["full_5", "pci_fallback"], n//2),
                          pci_standard=np.repeat([4., 0.], n//2)))
    query = h.iloc[[0, -1]].assign(input_mode="pci_fallback", spatial_block_id="new", as_of_year=2017)
    q = cluster_quantiles(h, query, PCI, .2, CFG["cqr"])
    assert q[0, 0] == 4 and q[1, 0] == 0
    assert q[0, 1] < 80 and q[0, 2] > 0
    # Duplicating every lane in a block-year leaves its total empirical weight invariant.
    twice = pd.concat([h]+[h.iloc[:1]]*9, ignore_index=True)
    np.testing.assert_allclose(cluster_quantiles(twice, query, PCI, .2, CFG["cqr"]), q)
    with pytest.raises(ValueError):
        ClusteredNexCQR(dict(CFG, cqr=dict(CFG["cqr"], rho_mode=0.)))


def test_aci_future_rejection_and_annual_update():
    records = []
    for year, score in [(2016, 0.), (2017, 2.), (2018, -1.)]:
        for j in range(20):
            records.append(dict(spatial_block_id=f"block{j}", route_id="A", as_of_year=year,
                panel_row_id=len(records), partition="interval", trained_through=year, after_eval_year=year+1,
                input_mode="full_5", predicted_drop=.5, baseline_gap=2.,
                **{i: score for i in (*SUBINDICES, "pqi", "joint_5")}))
    x = pd.DataFrame(records)
    cal = ClusteredNexCQR().fit(x, cutoff=2019)
    track = [v for v in cal.tracking if v["indicator"] == PCI]
    assert [v["observed_through"] for v in track] == [2018, 2019]
    assert track[0]["miscoverage"] == 1 and track[0]["alpha_next"] < .2
    assert track[1]["alpha_next"] > track[0]["alpha_next"]
    with pytest.raises(ValueError):
        ClusteredNexCQR().fit(x, cutoff=2018)
    with pytest.raises(ValueError):
        ClusteredNexCQR().fit(x.assign(trained_through=2019), cutoff=2019)
    with pytest.raises(ValueError):
        ClusteredNexCQR().fit(pd.concat([x, x]), cutoff=2019)


def test_energy_and_ood_support_are_data_driven(history, adapter):
    x = np.array([[1., 2.], [2., 4.]])
    assert energy_distance(x, x) == pytest.approx(0.)
    assert energy_distance(x, x+1) > 0
    year = CFG["locked_origin"]
    cal = history[history.partition.ne("fit")]
    model = RouteModeOOD().fit(cal, cutoff=year)
    op = adapter.adapt(DATA_V2/"operational_features_2025.parquet", origin=CFG["operational_origin"])
    out = model.predict(op)
    expected = op.route_id.eq("S6_HEHUIGUAN") & op.input_mode.eq("pci_fallback")
    assert expected.sum() == 3038
    assert out.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").equals(expected)
    assert out.route_mode_hist_support[expected].eq(0).all()
    assert out.ood_widen_factor[expected].gt(1).all()
    assert np.isfinite(out[["ood_distance", "energy_distance"]]).all().all()
    other = model.predict(op.iloc[:50].assign(route_id="not_in_training"))
    assert other.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").all()
    shifted = model.predict(op.iloc[:50].assign(heavy_vehicle_veh_per_day=1e8))
    assert shifted.ood_warning_level.eq("COVARIATE_SHIFT").all()


def test_loro_prior_filter_by_route_partition_and_evidence_year(history):
    held = history.route_id.iloc[0]
    donors = history[history.route_id.ne(held) & history.after_eval_year.le(2023)]
    q = history[history.route_id.eq(held) & history.as_of_year.eq(2023)].head(25)
    cases = pd.read_parquet(DATA_V2/"p6_registry.parquet")
    rebuilt = donor_priors(donors, q, cases, cutoff=2023, excluded=[held])
    refs = rebuilt.k2c_ref_row_ids.explode().dropna().astype(int)
    assert len(refs) and donors.iloc[refs].partition.eq("fit").all()
    assert not donors.iloc[refs].route_id.eq(held).any()
    assert donors.iloc[refs].after_eval_year.le(2023).all()
    for col in ["k2d_ref_case_ids", "k2d_global_case_ids"]:
        keys = rebuilt[col].explode().dropna().unique()
        source = cases[cases.case_id.isin(keys)]
        assert not source.route_id.eq(held).any() and source.fit_blocks.all()
        assert source[["after_eval_year", "evidence_year", "max_child_after_eval_year"]].le(2023).all().all()
    with pytest.raises(ValueError):
        donor_priors(history, q, cases, cutoff=2024, excluded=[held])


def test_gate_leakage_shrinkage_and_convex_weights():
    n = 100
    donor = pd.DataFrame(dict(route_id="donor", pci_standard_t=95., target_pci_standard_t1=97.,
        as_of_year=2010, trained_through=2010, after_eval_year=2011, pci_standard_delta_prev_1y=-1.,
        pci_standard_spatial_residual_t=-1., k1_median_forecast=97., k2_median_forecast=98.,
        spatial_block_id=[f"B{i}" for i in range(n)]))
    with pytest.raises(ValueError):
        DonorCVGate().fit(donor, cutoff=2011, held_route="donor")
    with pytest.raises(ValueError):
        DonorCVGate().fit(donor, cutoff=2010, held_route="new")
    gate = DonorCVGate().fit(donor, cutoff=2011, held_route="new")
    q = donor.iloc[:2].assign(route_id="new", as_of_year=2011, ood_shift_ratio=[.1, 10])
    p = gate.predict(q)
    assert 95 < p.prediction.iloc[1] < p.prediction.iloc[0] < 98
    np.testing.assert_allclose(p.filter(like="weight_").sum(axis=1), 1)
    np.testing.assert_array_equal(p.prediction, gate.predict(q.assign(target_pci_standard_t1=0)).prediction)


def test_pci_only_external_routes_and_held_labels_ignored(adapter, quick):
    rng = np.random.default_rng(412)
    records = []
    for yr in range(2002, 2006):
        for route in "ABC":
            for k in range(15):
                val = rng.uniform(75, 97)
                records.append(dict(route_id=route, segment_id=f"sect{k}", start_stake_m=1000*k,
                    pci_standard_t=val, as_of_year=yr, after_eval_year=yr+1, highway_grade="county",
                    tau_crit=81., partition=("fit", "prob", "interval")[k % 3],
                    target_pci_standard_t1=val+rng.uniform(-2, 1)))
    source = pd.DataFrame(records)
    history = adapter.adapt(source, cutoff=2005)
    target = adapter.adapt(source, origin=2005)
    forecast, *_ = fit_forecaster(history, cutoff=2005, cfg=quick)
    pred, _ = forecast.predict(target)
    assert pred.pqi_forecast.isna().all() and pred.pci_standard_conformal_lo.notna().all()
    assert pred.prob_lt_threshold.between(0, 1).all()
    q = target[target.route_id.eq("A")]
    a, oof, audit = run_loro(history, q, cutoff=2005, cfg=quick)
    assert not oof.route_id.eq("A").any() and oof.after_eval_year.le(2005).all()
    assert audit.latest.le(2005).all() and "target_pci_standard_t1" not in a
    altered = history.copy()
    altered.loc[altered.route_id.eq("A"), "target_pci_standard_t1"] = 0.
    b, _, _ = run_loro(altered, q.assign(target_pci_standard_t1=99), cutoff=2005, cfg=quick)
    pd.testing.assert_frame_equal(a, b)
    single, _, _ = run_loro(history[history.route_id.eq("A")], q, cutoff=2005, cfg=quick)
    assert single.gate_status.eq("no_training_donors").all()
    assert single.prediction.equals(single.pci_standard_t)


def test_unseen_multi_grade_validation(quick):
    result = synthetic_validation(quick)
    assert result["synthetic"] and result["routes"] > 1 and result["single_route_rows"] > 0
    assert result["pci_forecasts"] == result["rows"] > result["pqi_forecasts"] > 0
    assert result["scenario_profile_rows"] > 0


def test_markov_ipcw_parity_weight_sensitivity_and_censoring(history, adapter, quick):
    cutoff = CFG["locked_origin"]
    roster = risk_roster(history, cutoff)
    assert len(roster) > len(history) > roster.retained.sum()
    keys = ["route_id", "segment_id", "as_of_year"]
    aligned = history[keys+["input_mode"]].merge(roster[keys+["input_mode"]], on=keys, validate="1:1")
    assert len(aligned) == len(history) and aligned.input_mode_x.equals(aligned.input_mode_y)
    assert roster.loc[~roster.retained, "target_pci_standard_t1"].isna().all()
    op = adapter.adapt(DATA_V2/"operational_features_2025.parquet", origin=CFG["operational_origin"]).iloc[::100]
    config = dict(quick, markov=dict(quick["markov"], growth={"medium": .03}))
    envelope, table = forecast_envelope(roster, op, cutoff=cutoff, cfg=config)
    assert set(table.method) == set(METHODS)
    assert len(envelope) == len(op)*5 and table.trained_through.eq(cutoff).all()
    assert table.warning_rate.between(0, 1).all() and table.pci_mean.between(0, 100).all()
    assert table.groupby("method").max_weight.first()["trimmed_ipcw_p95"] <= table.groupby(
        "method").max_weight.first()["trimmed_ipcw_p99"]
    assert (envelope.risk_min <= envelope.risk_stabilized_ipcw).all()
    assert (envelope.risk_max >= envelope.risk_doubly_robust).all()
    assert not (roster.retained & (roster.suspected_routine_patch | roster.maintenance_flag)).any()
    assert roster.suspected_routine_patch.sum() == 1858
    assert (table[["beta_age", "beta_heavy"]] >= 0).all().all() and table.rises.eq(0).all()
    for method in METHODS:
        paths = envelope["pci_"+method].to_numpy().reshape(5, -1)
        assert np.all(np.diff(np.vstack([op.pci_standard_t.to_numpy(), paths]), axis=0) <= 1e-9)
    old = risk_roster(history, cutoff, censor_patches=False)
    assert old.retained.sum() - roster.retained.sum() == 1574
    envelope, _ = forecast_envelope(old, op, cutoff=cutoff, cfg=config, natural=False)
    chain = SoftConstrainedMarkov().fit(old[old.retained])
    p = np.eye(chain.matrix.shape[0])[states(op.pci_standard_t)]
    for h in range(1, 6):
        p = np.einsum("ni,nij->nj", p, chain.step(op, h-1, .03))
        frame = envelope[envelope.horizon.eq(h)]
        np.testing.assert_allclose(frame.pci_naive_unweighted, p @ chain.means, rtol=0, atol=1e-9)
        np.testing.assert_allclose(frame.risk_naive_unweighted, p[:, 4:].sum(axis=1), rtol=0, atol=1e-9)
    with pytest.raises(ValueError):
        forecast_envelope(roster, op, cutoff=cutoff-1, cfg=config)


def test_bootstrap_is_paired_reproducible_and_counts_whole_blocks():
    keys = np.repeat(["a", "b", "c"], [1, 3, 9])
    x = np.arange(len(keys), dtype=float)
    a = bootstrap_pairs(keys, {"error": (x, x+2), "null": (x, x)})
    assert a == bootstrap_pairs(keys, {"error": (x, x+2), "null": (x, x)})
    assert a[0]["resamples"] == 2000 and a[0]["blocks"] == 3
    assert a[0]["ci_low"] == a[0]["ci_high"] == 2
    assert a[0]["paired_p_value"] == 1/2001 and a[1]["paired_p_value"] == 1
    assert reliability(np.array([0., 1.]), np.array([0., 1.])) == 0


def test_protected_manifests_and_frontend():
    result = protect()
    assert result["core"]["all_intact"] and len(result["core"]["manifests"]) == 9
    assert len(result["frontend"]) == 5 and result["drift"] == []


def test_conditional_track_excludes_outcome_selection():
    from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import tracks

    rows = pd.DataFrame(dict(input_mode=["pci_fallback"]*4, tau_crit=85., spatial_block_id=["r1", "r1", "r2", "r3"],
                             pci_standard_t=[83., 85., 88., 90.]))
    point = pd.DataFrame(index=rows.index)
    for i in (*SUBINDICES, "pqi"):
        rows["target_"+i+"_t1"] = [88., 83., 84., 88.]
        point[i+"_median_forecast"] = 87.
        for suffix in ("conformal", "joint"):
            point[i+"_"+suffix+"_lo"] = 85.
            point[i+"_"+suffix+"_hi"] = 91.
    known, posthoc = tracks(rows, {"model": point})
    low = known[known.stratum.eq("pci_fallback & PCI_t < tau")].iloc[0]
    assert low.n == low.hits == 1
    observed = posthoc[posthoc.stratum.eq("pci_fallback & PCI_t1 < tau")].iloc[0]
    assert observed.n == 2 and observed.hits == 0


def test_sparse_one_block_prediction_preserves_zero_and_pci_only(adapter, quick):
    x = panel(18)[["route_id", "segment_id", "as_of_year", "pci_standard_t"]]
    x = x.assign(target_pci_standard_t1=x.pci_standard_t, after_eval_year=2033, partition="fit")
    training = adapter.adapt(x)
    m = ZeroInflatedThreeStateModel(cfg=quick).fit(training, training.iloc[:0], cutoff=2033)
    q = adapter.adapt(x.assign(as_of_year=2033), origin=2033)
    p = m.predict(q)
    np.testing.assert_allclose(p.pci_standard_p_degrade+p.pci_standard_p_recover+p.pci_standard_p_zero, 1.)
    np.testing.assert_array_equal(p.pci_standard_median_forecast, q.pci_standard_t)
    assert p.pci_standard_p_recover.iloc[-1] == 0.


def test_markov_external_arbitrary_grade_and_thin_groups(adapter, quick):
    rows = panel(40).assign(tau_crit=83., partition="fit", input_mode="pci_fallback")
    rows["target_pci_standard_t1"] = np.linspace(80, 98, len(rows))
    rows.loc[::5, "target_pci_standard_t1"] = np.nan
    roster = adapter.adapt(rows).assign(retained=rows.target_pci_standard_t1.notna())
    op = adapter.adapt(rows.assign(as_of_year=2034), origin=2034)
    result, summary = forecast_envelope(roster, op, cutoff=2033, cfg=quick)
    assert result.tau_crit.eq(83).all()
    assert set(summary.method) == set(METHODS)
    assert summary.warning_rate.between(0, 1).all()
    assert result.knowledge_kind.eq(META["knowledge_kind"]).all()


def test_forecast_cannot_recalibrate_from_future_prob(history, quick):
    fit, prob, _ = split_history(history, 2022)
    model = ZeroInflatedThreeStateModel([PCI+"_t"], quick).fit(fit, prob, [PCI], cutoff=2022)
    with pytest.raises(ValueError):
        model.fit_reliability(prob.assign(as_of_year=2022, after_eval_year=2023, trained_through=2022))
    with pytest.raises(ValueError):
        model.fit_reliability(prob.assign(trained_through=2024))


def test_undated_external_annual_pair_and_block_scope(adapter, tmp_path):
    x = panel(4).drop(columns="start_stake_m")
    x = x.assign(route_id=["R", "Q", "R", "Q"], spatial_block_id=[1, 1, 2, 2],
                 as_of_year=[2000, 2000, 2001, 2001], target_pci_standard_t1=[81., 89., 94., 95.])
    path = tmp_path/"panel.parquet"
    x.to_parquet(path, index=False)
    historical = adapter.adapt(path, cutoff=2001)
    assert historical.after_eval_year.eq(2001).all() and len(historical) == 2
    assert historical.spatial_block_id.nunique() == 2
    pd.testing.assert_frame_equal(historical, adapter.adapt(x, cutoff=2001))
    assert "target_pci_standard_t1" not in adapter.adapt(x, origin=2001)
    with pytest.raises(ValueError):
        adapter.adapt(x.drop(columns="target_pci_standard_t1"), cutoff=2001)
    with pytest.raises(ValueError):
        adapter.adapt(x.assign(spatial_block_id=np.nan))


def test_single_cluster_uses_only_previous_years_without_spatial_claim(adapter, quick):
    x = panel(12)[["route_id", "segment_id", "as_of_year", "pci_standard_t"]]
    data = pd.concat([x.assign(as_of_year=y, target_pci_standard_t1=x.pci_standard_t-1)
                      for y in range(2011, 2016)], ignore_index=True)
    history = adapter.adapt(data, cutoff=2015)
    bundle, *_ = fit_forecaster(history, cutoff=2015, cfg=quick)
    assert bundle.temporal_only and bundle.copula.n == 0
    assert bundle.cqr.history.after_eval_year.max() == 2015
    assert bundle.cqr.history.trained_through.le(bundle.cqr.history.as_of_year).all()
    forecast, _ = bundle.predict(adapter.adapt(data, origin=2015))
    assert forecast.calibration.eq("temporal_only_nex_cqr").all()
    assert forecast.pci_standard_conformal_lo.notna().all()
    assert forecast.pqi_mean_forecast.isna().all()


def test_aci_weights_issued_intervals_by_historical_network_population():
    # Four blocks per year. Route B has one block in the interval fold but
    # represents three quarters of the original network. Only its interval misses.
    rows = []
    for year in [2012, 2013]:
        for j in range(4):
            d = dict(as_of_year=year, after_eval_year=year+1, trained_through=year, partition="interval",
                     spatial_block_id=f"b{j}", panel_row_id=len(rows), input_mode="pci_fallback",
                     route_id="B" if j == 3 else "A", network_units=90 if j == 3 else 30,
                     predicted_drop=1., baseline_gap=1.)
            d.update({i: np.nan for i in (*SUBINDICES, "pqi", "joint_5")})
            d.update(pci_standard=0., pci_standard_issued_miss=float(j == 3) if year == 2013 else np.nan)
            rows.append(d)
    x = pd.DataFrame(rows)
    cal = ClusteredNexCQR().fit(x, cutoff=2014)
    assert cal.tracking[0]["miscoverage"] == pytest.approx(.75)
    assert cal.alpha[PCI] == pytest.approx(.2 + CFG["cqr"]["eta_aci"]*(.2-.75))
    assert cal.tracking[0]["observed_through"] == 2014
    x.loc[4, "network_units"] = 3
    with pytest.raises(ValueError):
        ClusteredNexCQR().fit(x, cutoff=2014)


def test_exact_ensemble_crps_is_separate_from_grid_score():
    from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import pqi_comparison
    rows = pd.DataFrame({"target_pqi_t1": [90., 95., np.nan], "input_mode": ["full_5", "full_5", "pci_fallback"]})
    point = pd.DataFrame({qname("pqi", tau): [91., 94., np.nan] for tau in CFG["quantile_grid"]})
    point = point.assign(pqi_mean_forecast=[91., 94., np.nan], pqi_prob_lt90_cdf=[0., 0., np.nan])
    draws = np.repeat(point.pqi_q50.to_numpy()[:, None], CFG["copula"]["samples"], axis=1)
    table = pqi_comparison(rows, {"v3_comonotonic": point, "gaussian": point}, {"gaussian": draws})
    np.testing.assert_allclose(table.crps, 1.)
    np.testing.assert_allclose(table.crps_grid, 1.)
    assert table.n.eq(2).all() and table.samples.eq(2000).all()


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from scripts.prediction_v3_1 import run_pred_v3_1_experiments
    return run_pred_v3_1_experiments


def test_freeze_rejects_changed_draws_or_pre_score_file(tmp_path, runner):
    from pavement_knowledge.prediction_v3_1.integrity import code_hashes
    stage = Artifacts(tmp_path)
    frame = pd.DataFrame({"forecast": [88.]})
    stage.table("test", frame, parquet=True)
    path = stage.out/"test.parquet"
    digest = sha256(path)
    assert stage.outputs()[str(path.relative_to(tmp_path))] == digest
    lock = dict(code_sha256=code_hashes(), cutoff=2001, latest_label=2001,
                ensemble_sha256={}, pre_score_sha256=stage.outputs())
    (stage.out/"selection_lock.json").write_text(json.dumps(lock))
    with pytest.raises(RuntimeError, match="ensemble"):
        runner.evaluate(stage, {}, {"gaussian": np.ones((2, 2))})
    stage.table("test", frame.assign(forecast=1.), parquet=True)
    with pytest.raises(RuntimeError, match="Pre-score file"):
        runner.evaluate(stage, {}, {})
    with pytest.raises(ValueError):
        stage.table("test", frame.assign(knowledge_kind="observed", advisory_only=False))


def test_contract_preserves_all_legacy_identifiers_and_requires_forecast_fields(runner):
    contract = runner.contract
    old = pd.read_parquet(ROOT/"archive/legacy_data/prediction_v3/operational_2025_v3.parquet")
    result = contract(old.assign(extra_flag=True))
    assert list(result.columns) == [*old.columns, "extra_flag"]
    with pytest.raises(ValueError):
        contract(old.drop(columns="pci_standard_q08"))
    with pytest.raises(AssertionError):
        contract(old.assign(route_id="other"))
    with pytest.raises(ValueError):
        contract(old.assign(pqi_median_forecast=90.))


def test_low_fallback_ablation_holds_the_inference_population_fixed():
    from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import guard_ablation
    rows = pd.DataFrame(dict(input_mode=["pci_fallback", "pci_fallback", "full_5", "pci_fallback"],
                             pci_standard_t=[84., 84., 84., 86.], tau_crit=85., spatial_block_id=list("abcd"),
                             target_pci_standard_t1=[80., 95., 80., 84.]))
    old = pd.DataFrame(dict(pci_standard_conformal_lo=85., pci_standard_conformal_hi=90.), index=rows.index)
    new = old.assign(pci_kernel_lo=90., pci_kernel_hi=98., pci_persistence_radius=5., ood_widen_factor=1.,
                     pci_standard_conformal_lo=79., pci_standard_conformal_hi=98.)
    table = guard_ablation(rows, {"v3": old, "v3_1": new}).set_index("model")
    assert table.n.eq(2).all() and table.blocks.eq(2).all()
    assert table.hits.to_dict() == {"v3": 0, "kernel": 1, "persistence": 1, "envelope": 2}
    assert table.loc["envelope", "width"] == 19


def test_continuous_pit_interpolation_ties_and_physical_atoms():
    grid = np.array(CFG["quantile_grid"])
    q = np.tile(80+grid*10, (5, 1))
    q[1, -2:] = 89.
    q[2] = 100.
    q[3] = 0.
    q[4, 3:7] = 85.
    m = Marginal(q[:, 5], grid, q[:, 5], q)
    z = np.array([89.5, 89., 100., 0., 85.])
    np.testing.assert_allclose(m.cdf(z, mid=True), [.95, .95, .5, .5, (.20+.75)/2])
    np.testing.assert_allclose(m.cdf(z), [.95, .90, 0., 0., .20])


def test_mixed_grade_monotone_risk_at_equal_and_nested_thresholds(adapter, quick):
    x = pd.DataFrame(dict(route_id="unregistered", segment_id=np.arange(60), as_of_year=2021, pci_standard_t=91.,
                     target_pci_standard_t1=89., tau_crit=np.resize([80., 90., 98.], 60),
                     partition=np.repeat(["fit", "prob"], 30), start_stake_m=np.arange(60)*1000))
    rows = adapter.adapt(x)
    model = ZeroInflatedThreeStateModel([PCI+"_t"], quick).fit(rows.iloc[:30], rows.iloc[30:], [PCI], cutoff=2022)
    query = adapter.adapt(x.assign(as_of_year=2022), origin=2022)
    pred = model.predict(query)
    diff = pred.prob_lt_threshold-pred.pci_standard_prob_lt90_cdf
    assert diff[query.tau_crit.eq(90)].eq(0).all()
    assert diff[query.tau_crit.lt(90)].le(0).all() and diff[query.tau_crit.gt(90)].ge(0).all()

def test_natural_transition_folds_improvements_and_orders_rows():
    p = np.array([[.6, .25, .15], [.3, .5, .2], [.2, .3, .5]])
    result = natural_transition(p)
    np.testing.assert_allclose(result, [[.6, .25, .15], [0., .8, .2], [0., 0., 1.]])
    assert not np.tril(result, -1).any()
    np.testing.assert_allclose(result.sum(axis=1), 1.)


def test_route_fallback_prevalence_uses_prob_only(history, quick):
    fit, prob, _ = split_history(history, 2024)
    model = ZeroInflatedThreeStateModel([PCI+"_t"], quick).fit(fit, prob, [PCI], cutoff=2024)
    for route, group in prob[prob.input_mode.eq("pci_fallback")].groupby("route_id"):
        expected = dict(size=len(group), sum=int(group.target_pci_standard_t1.lt(90).sum()))
        assert model.fallback_priors["lt90"][route] == expected
    with pytest.raises(ValueError):
        model.fit(fit, prob.assign(after_eval_year=2025), [PCI], cutoff=2024)


def test_released_comparisons_roles_and_traffic_order():
    from pavement_knowledge.prediction_v3_1 import OUT, DATA
    assert set(pd.read_csv(OUT/"pqi_copula_comparison.csv").model) == {
        "independent", "gaussian", "student_t", "comonotonic", "v3_comonotonic"}
    for path in (OUT/"predictions.parquet", DATA/"operational_2025_v3_1.parquet"):
        data = pd.read_parquet(path)
        coarse = data.input_mode.eq("pci_fallback") | data.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE")
        assert data.engineering_role[coarse].eq("coarse_screening_and_inspection_trigger").all()
        assert data.engineering_role[~coarse].eq("full_5_decision_grade").all()
        assert data.pqi_copula[data.input_mode.eq("full_5")].eq("gaussian").all()
    old = pd.read_csv(OUT/"unconstrained_replay.csv")
    assert old.chain.eq("unconstrained_replay").all() and old.rises.sum() > 0
    envelope = pd.read_parquet(DATA/"5yr_ipcw_envelope_v2_1.parquet")
    for key in METHODS:
        wide = envelope.pivot(index=["segment_id", "horizon"], columns="scenario", values="pci_"+key)
        assert np.all(np.diff(wide[["baseline", "medium", "high"]], axis=1) <= 1e-9)
        assert not wide.groupby(level=0).diff().gt(1e-9).any().any()
    results = json.loads((OUT/"acceptance.json").read_text())
    assert results["passed"] and results["p_zero_misses"] == 0
    low = pd.read_csv(OUT/"probability_scores.csv").query(
        "model=='v3_1' and variant=='cdf' and mode=='pci_fallback'").iloc[0]
    assert low.mean_risk > .0373032 and low.zero_probability_misses == 0
