"""Causal, operational, and cache contracts for Plan 1. All project state lives in tmp_path."""
from concurrent.futures import CancelledError
from hashlib import sha256
import json

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.core.forecast_primitives import BASE
from pavement_knowledge.prediction_v3_1.panel_adapter import feature_columns
from pavement_knowledge.prediction_v3_1.three_state_tail_model import ZeroInflatedThreeStateModel
from pavement_knowledge.prediction_v3_3 import model_selector as v33
from pavement_knowledge.prediction_v3_3.annual_model_v3_3 import AsymmetricRiskCQR
from pavement_knowledge.prediction_v3_4 import CFG, CONFIG, CONFIG_SHA256, META
from pavement_knowledge.prediction_v3_4 import universal_selector as policy
from pavement_knowledge.prediction_v3_4.adaptive_long_term import (
    compute_year1_coupling_gap, fit_and_predict_long_term,
)
from pavement_knowledge.prediction_v3_4.adaptive_short_term import (
    fit_and_predict_short_term, zero_shot_transfer_predict,
)
from pavement_knowledge.prediction_v3_4.dynamic_features import build_causal_regional_panel
from pavement_knowledge.prediction_v3_4.model_cache import cache_key, load_cached_forecast, save_cached_forecast

ORIGIN = 2025


def network(years=3, n=36, *, age=True, full=True):
    rows = []
    for t in range(years):
        for j in range(n):
            a = 2 + j % 12 + t
            loss = 0 if j % 7 == 0 else .7 + .1*(j % 5)
            x = 100. if j == 0 else 99 - .65*(a-t) - t*loss
            row = dict(segment_id=f"s{j}", route_id="R", direction_code="up", lane_code="1",
                       start_m=j*1000, end_m=j*1000+100, as_of_year=ORIGIN-years+1+t,
                       pci_standard_t=x, pavement_type="asphalt", highway_grade="expressway")
            if age:
                row["service_age_years"] = a
            if full and j % 6 != 5:
                row.update(rqi_t=98-.25*a, rdi_t=97-.3*a, pbi_t=99.5-.02*a, sri_t=96-.52*a)
            rows.append(row)
    return pd.DataFrame(rows)


def forecast(source, h=1, metric="PCI", **options):
    return policy.run_universal_forecast(source, metric=metric, origin=ORIGIN, horizon_years=h, **options)


def build(source):
    return build_causal_regional_panel(source, origin=ORIGIN)


def test_config_and_frozen_policy():
    assert sha256(CONFIG.read_bytes()).hexdigest() == CONFIG_SHA256
    assert CFG["catboost"]["iterations"] == 90 and CFG["copula"]["primary"] == "gaussian"
    assert set(v33.ROUTES) < set(policy.UNIVERSAL_ROUTES)
    seed = policy.assess_project_maturity(seed_snapshot=True)
    for h in range(1, 6):
        for opts in ({}, {"traffic_growth": "low"}, {"traffic_growth": "medium"},
                     {"traffic_growth": "high"}, {"stress_test": True}, {"ipcw": True}):
            picked = policy.select_universal_model(h, maturity=seed, **opts)
            assert picked["selected_model"] == v33.select_model(h, **opts)["selected_model"]
            assert picked["data_maturity_tier"] == "L0_seed_frozen"
    assert policy.select_universal_model(1, maturity=seed, diagnostic="latent_noise")["selected_model"] == "prediction_v3_2"


@pytest.mark.parametrize("h,options,model", [(1, {}, v33.ANNUAL), (2, {}, v33.AGE), (3, {"ipcw": True}, v33.MECHANISTIC)])
def test_frozen_operational_delegation(h, options, model):
    receipt, paths = forecast(None, h, seed_snapshot=True, **options)
    assert receipt["forecast_release_version"] == "v3_4"
    assert receipt["selected_model"] == model and receipt["data_maturity_tier"] == "L0_seed_frozen"
    filename = v33.ANNUAL_FILE if h == 1 else v33.MULTI_FILE
    assert receipt["forecast_snapshot_sha256"] == sha256((v33.DATA / filename).read_bytes()).hexdigest()
    assert paths and all(len(p) == h and p[-1]["year"] == ORIGIN+h for p in paths.values())


def test_tiers_masking_and_exclusions():
    raw = network(age=False)
    assert build(raw)[2].feature_tier == "tier_1_base"
    eng = raw.assign(service_age_years=raw.as_of_year-2016, traffic_year=raw.as_of_year,
                     heavy_vehicle_veh_per_day=raw.start_m+10, surface_thickness_cm=15+raw.start_m/10000,
                     structure_category="road", has_thickness_conflict=raw.segment_id.eq("s1"))
    _, current, profile = build(eng)
    assert profile.feature_tier == "tier_2_engineering"
    assert profile.has_traffic and profile.has_structure and profile.has_age
    assert current.loc[current.segment_id.eq("s1"), "surface_thickness_cm"].isna().all()
    rich = eng.assign(maintenance_history_count=raw.start_m % 3, observation_year=raw.as_of_year,
                      annual_rainfall_mm=1000+raw.start_m, distress_detail_count=raw.start_m % 9,
                      quality_blocked=raw.segment_id.eq("s2"), available_year=raw.as_of_year)
    rich.loc[rich.segment_id.eq("s3"), "pavement_type"] = "cement"
    rich.loc[rich.segment_id.eq("s4"), "available_year"] += 1
    pairs, current, p = build(rich.assign(target_pci_standard_t1=0, eval_score=33, after_eval_year=2999))
    assert p.feature_tier == "tier_3_rich_knowledge" and p.has_distress and p.has_maintenance and p.has_environment
    assert p.excluded_cement_rows == p.excluded_quality_blocked_rows == 3
    assert not set(current.segment_id).intersection({"s2", "s3", "s4"})
    assert set(p.active_families) >= {"BASE", "K1"}
    assert list(p.feature_columns) == feature_columns(p.feature_columns)
    assert all(pairs[c].nunique() > 1 for c in p.feature_columns)
    assert pairs.after_eval_year.eq(pairs.as_of_year+1).all() and pairs.after_eval_year.max() <= ORIGIN
    assert pairs.target_pci_standard_t1.gt(0).all() and not any(c.startswith("target_") for c in current)


def test_calendar_lags_and_same_year_structure_gates():
    raw = network(years=4, n=4).assign(structure_category="road")
    raw.loc[raw.segment_id.eq("s2"), "structure_category"] = "bridge"
    raw["start_m"] = raw.segment_id.map({"s0": 0, "s1": 100, "s2": 200, "s3": 100})
    raw["end_m"] = raw.start_m + 100
    raw.loc[raw.segment_id.eq("s3"), "lane_code"] = "2"
    raw["pci_standard_t"] = np.tile([96., 93., 72., 84.], 4) - (raw.as_of_year-2022)
    raw.loc[raw.as_of_year.eq(2023), "rdi_t"] = np.nan
    changed = raw.copy()
    changed.loc[changed.as_of_year.eq(ORIGIN), "pci_standard_t"] = 0
    _, current, profile = build(raw)
    a = current.set_index("segment_id").loc["s1"]
    assert {"K2A", "K2B"} <= set(profile.active_families)
    assert a.pci_standard_t_minus_1 == 91 and a.pci_standard_t_minus_2 == 92
    assert a.pci_standard_rolling_min_le_t == 91 and a.history_length_years == 3
    assert a.pci_standard_history_length_years == 3 and a.rdi_history_length_years == 2
    assert a.pci_standard_gated_neighbor_mean_t == 93 and a.pci_standard_spatial_residual_t == -3
    assert a.pci_standard_adjacent_lane_mean_t == 81 and a.pci_standard_lateral_difference_t == 9
    assert a.is_structure_boundary_t and a.gated_neighbor_count_t == 1
    cols = [c for c in current if c.startswith("pci_standard_") and ("prev" in c or "rolling" in c)]
    pd.testing.assert_frame_equal(current[cols], build(changed)[1][cols], check_exact=True)
    missing = raw.loc[raw.as_of_year.ne(ORIGIN-1)]
    pairs, current, _ = build(missing)
    assert current.pci_standard_t_minus_1.isna().all() and current.pci_standard_t_minus_2.notna().all()
    assert set(pairs.as_of_year) == {2022}


def test_future_mutations_leave_forecasts_bit_identical():
    raw = network()
    data = raw.assign(traffic_year=raw.as_of_year, structure_effective_year=raw.as_of_year,
                      maintenance_year=raw.as_of_year, environment_year=raw.as_of_year, distress_year=raw.as_of_year,
                      heavy_vehicle_veh_per_day=raw.start_m+20, surface_thickness_cm=10+raw.start_m/2000,
                      maintenance_history_count=raw.start_m % 3, annual_rainfall_mm=500+raw.start_m,
                      distress_item_count_t=raw.start_m % 7)
    date_cols = ["traffic_year", "structure_effective_year", "maintenance_year", "environment_year", "distress_year"]
    data.loc[data.segment_id.eq("s0"), date_cols] += 1
    data = pd.concat([data, data.tail(36).assign(as_of_year=ORIGIN+1)], ignore_index=True)
    dirty = data.copy()
    cols = ["heavy_vehicle_veh_per_day", "surface_thickness_cm", "maintenance_history_count",
            "annual_rainfall_mm", "distress_item_count_t"]
    dirty.loc[dirty.segment_id.eq("s0") | dirty.as_of_year.gt(ORIGIN), cols] = 98765
    dirty.loc[dirty.as_of_year.gt(ORIGIN), ["pci_standard_t", "pbi_t", "rqi_t", "sri_t", "rdi_t"]] = 0.
    dirty["target_pci_standard_t1"] = dirty["pci_standard_rolling_min_le_t"] = 1.
    t, o, f = build(dirty)
    assert o.loc[o.segment_id.eq("s0"), cols].isna().all().all()
    assert t.loc[t.segment_id.eq("s0"), cols].isna().all().all()
    for h in (1, 5):
        assert forecast(data, h)[1] == forecast(dirty, h)[1]


def test_l3_local_heads_subset_coherence_and_matched_gap():
    t, o, f = build(network())
    result = fit_and_predict_short_term(t, o, f, origin=ORIGIN)
    assert result.selected_model == policy.FULL
    assert result.metrics["calibration_mode"] == "clustered_asymmetric_cqr"
    pred = result.predictions
    assert pred.prob_lt_threshold.between(0, 1).all()
    assert pred.pci_standard_conformal_lo.between(0, pred.pci_standard_q50).all()
    assert pred.pci_standard_conformal_hi.between(pred.pci_standard_q50, 100).all()
    full = pred[pred.input_mode.eq("full_5")]
    assert len(full) == 30
    np.testing.assert_array_equal(full.joint_any_exceed_prob,
                                  np.maximum(full.joint_any_exceed_prob_raw, full.prob_lt_threshold))
    assert full.joint_any_exceed_prob.between(0, 1).all()
    pci = pred[pred.input_mode.eq("pci_fallback")]
    assert pci[["joint_any_exceed_prob", "pqi_mean_forecast", "pqi_q50", "pqi_conformal_hi"]].isna().all().all()
    long = fit_and_predict_long_term(t, o, origin=ORIGIN, horizon_years=5)
    assert long.selected_model == v33.AGE and long.metrics["monotonic_violations"] == 0
    assert long.forecasts.loc[long.forecasts.input_mode.eq("pci_fallback"),
                              ["pqi", "rdi", "rqi", "pbi", "sri"]].isna().all().all()
    gap = compute_year1_coupling_gap(pred, long.forecasts, metric="PCI")
    y = long.forecasts.query("horizon == 1").sort_values("segment_id").pci_standard.to_numpy()
    forecast1 = pred.sort_values("segment_id")
    assert gap["n"] == len(o) and gap["mean_gap"] == gap["natural_mean"]-gap["annual_mean"]
    assert gap["mean_abs_gap"] == pytest.approx(np.abs(y-forecast1.pci_standard_mean_forecast).mean())
    assert gap["within_annual_cqr"] == ((y >= forecast1.pci_standard_conformal_lo) &
                                        (y <= forecast1.pci_standard_conformal_hi)).mean()
    assert compute_year1_coupling_gap(pred, long.forecasts, metric="PQI")["n"] == len(full)
    with pytest.raises(ValueError, match="cohort"):
        compute_year1_coupling_gap(pred.iloc[1:], long.forecasts, metric="PCI")


def test_temporal_only_constant_single_block():
    raw = network(n=15, age=False, full=False).drop(columns=["start_m", "end_m"]).assign(pci_standard_t=100.)
    selection, curves = forecast(raw)
    assert selection["selected_model"] == policy.FULL
    assert selection["calibration_mode"] == "temporal_only_asymmetric_cqr"
    assert selection["spatial_holdout"] is False and selection["calibration_scope"]
    assert len(curves) == 15
    for (p,) in curves.values():
        assert 0 <= p["pci_min"] <= p["pci_q50"] <= p["pci_max"] <= 100
        assert "joint_any_exceed_prob" not in p


def test_l2_single_cycle_and_local_fallbacks():
    raw = network(years=2, n=30)
    choice, curves = forecast(raw)
    assert choice["selected_model"] == policy.LITE and len(curves) == 30
    assert choice["calibration_mode"] == "single_cycle_spatial_cqr"
    assert choice["data_maturity_tier"] == "L2_two_year_local" and choice["training_pairs"] == 30
    for frame, model in [(network(2, 29), v33.AGE), (network(2, 12, age=False), "regional_markov"),
                         (raw.drop(columns=["start_m", "end_m"]), v33.AGE)]:
        t, c, f = build(frame)
        assert fit_and_predict_short_term(t, c, f, origin=ORIGIN) is None
        assert forecast(frame, allow_zero_shot_transfer=True)[0]["selected_model"] == model
    exp, _ = forecast(network(2, 10, age=False), 3, prefer_exponential=True)
    assert exp["selected_model"] == "appendix_c_exponential"


def test_long_horizons_stratification_and_perfect_start():
    data = network()
    selected, paths = forecast(data, 5)
    assert selected["selected_model"] == v33.AGE
    assert paths["s0"][0]["pci"] < 100
    assert all(np.all(np.diff([p["pci"] for p in path]) <= 0) and len(path) == 5 for path in paths.values())
    data.loc[data.segment_id.isin(["s1", "s2", "s3"]), "service_age_years"] = np.nan
    choice, mixed = forecast(data, 3)
    assert choice["selected_model"] == "regional_stratified"
    assert choice["model_coverage_counts"] == {v33.AGE: 33, "regional_markov": 3}
    assert mixed["s1"][0]["selected_model"] == "regional_markov"
    assert mixed["s0"][0]["selected_model"] == v33.AGE
    assert choice["age_coverage_ratio"] == 33/36


def test_ipw_and_calendar_gaps():
    # PCI losses of 2 and 4. Retained counts 1,2 with rosters 2,2 imply masses 2,2.
    rows = [dict(route_id="R", segment_id=s, as_of_year=y, pci_standard_t=x)
            for s, scores in {"A": [99, 97, 93], "B": [99, None, None], "C": [None, 98, 94]}.items()
            for y, x in enumerate(scores, 2023) if x is not None]
    result, paths = forecast(rows, 2)
    assert result["retention_by_year"] == {"2023": .5, "2024": 1.}
    assert paths["A"][0]["pci"] == 90
    gap = network(years=3, n=8).query("as_of_year != 2024")
    result, _ = forecast(gap, allow_zero_shot_transfer=True)
    assert result["selected_model"] == "regional_persistence" and result["transition_cycles"] == 0


def test_normalized_rows_identity_and_ambiguity(tmp_path):
    keys = ("segment_id", "route", "section", "direction", "lane", "start_m", "end_m", "score_version")
    rows = [dict(segment_id="repeat", route=r, section="east", direction="up", lane="1", start_m=0,
                 end_m=100, score_version=None, year=y, metric="PCI", value=score-(y-2024))
            for r, score in (("R", 90), ("S", 80)) for y in (2024, 2025)]
    with pytest.raises(ValueError, match="by_identity"):
        forecast(rows)
    cache = dict(project_dir=tmp_path, project_id="proj", data_version="1", by_identity=True)
    choice, paths = forecast(rows, 2, **cache)
    assert choice["unknown_available_year_rows"] == 4
    assert set(paths) == {tuple(row[k] for k in keys) for row in rows}
    assert forecast(rows, 2, **cache)[1] == paths
    assert sorted(p[0]["pci"] for p in paths.values()) == [78, 88]


def test_l1_explicit_transfer_only(tmp_path, monkeypatch):
    data = network(1, n=6)
    opt = dict(project_dir=tmp_path, data_version="cold", project_id="p")
    baseline, persistence = forecast(data, **opt)
    assert baseline["selected_model"] == "regional_persistence" and baseline["data_status"] == "insufficient_local_pairs"
    assert baseline["uncertainty"] == "HIGH_UNSEEN_ROUTE_MODE"
    assert persistence["s0"] == [dict(year=2026, pci=100.)]
    before_widening = []
    cqr_predict = AsymmetricRiskCQR.predict

    def capture(self, rows, point):
        bounds = cqr_predict(self, rows, point)
        before_widening.append(bounds.copy())
        return bounds

    monkeypatch.setattr(AsymmetricRiskCQR, "predict", capture)
    prior, paths = forecast(data, **opt, allow_zero_shot_transfer=True)
    assert prior["selected_model"] == policy.TRANSFER and prior["data_maturity_tier"] == "L1_cold_start"
    assert prior["ood_warning_level"] == "HIGH_UNSEEN_ROUTE_MODE" and prior["ood_widen_factor"] == 1.25
    assert prior["engineering_role"] == "coarse_screening_and_inspection_trigger"
    assert prior["transfer_warning"] == "cross_network_prior_only_uncalibrated_locally"
    assert prior["trained_through"] == 2024 and prior["training_pairs"] == 0 < prior["donor_training_pairs"]
    assert set(prior["bundle_summary"]["feature_columns"]) == {*BASE, "highway_grade", "pavement_type"}
    assert len(paths) == len(data) and "joint_any_exceed_prob" not in paths["s5"][0]
    renamed = zero_shot_transfer_predict(build(data.assign(route_id="other"))[1], origin=ORIGIN)
    assert renamed.predictions.ood_widen_factor.eq(1.25).all()
    assert renamed.predictions.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").all()
    median = renamed.predictions.pci_standard_q50
    for side in ("lo", "hi"):
        key = "pci_standard_conformal_" + side
        expected = (median + 1.25*(before_widening[-1][key]-median)).clip(0, 100)
        np.testing.assert_array_equal(renamed.predictions[key], expected)
    assert all(paths[r.segment_id][0]["pci"] == r.pci_standard_mean_forecast
               for r in renamed.predictions.itertuples())
    assert forecast(data, **opt)[1] == persistence
    assert forecast(data, 3, **opt, allow_zero_shot_transfer=True)[0]["selected_model"] == "regional_persistence"
    with pytest.raises(ValueError):
        zero_shot_transfer_predict(build(network(2))[1], origin=ORIGIN)


def test_verified_dual_cache_versions_and_tamper(tmp_path, monkeypatch):
    data = network()
    opts = dict(project_dir=tmp_path, project_id="local", data_version="v1")
    calls = []
    original = policy.fit_and_predict_short_term

    def fit(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(policy, "fit_and_predict_short_term", fit)
    choice, paths = forecast(data, **opts)
    assert not choice["cache_hit"] and choice["year1_coupling_gap"]["n"] == 36
    assert all(choice[k] == v for k, v in META.items())
    assert "joint_any_exceed_prob" not in paths["s5"][0]
    hit, previous = forecast(data, **opts)
    assert hit["cache_hit"] and hit["cached_ready"] and previous == paths
    for metric in ("RQI", "RDI", "SRI", "PBI", "PQI"):
        picked, regional = forecast(data, 5, metric, **opts)
        assert picked["cache_hit"] and picked["selected_model"] == v33.AGE
        assert picked["year1_coupling_gap"]["n"] == 30 and len(regional) == 30
        assert "s5" not in regional and metric.lower() in regional["s0"][4]
        assert len(forecast(data, 1, metric, **opts)[1]) == 30
    assert len(calls) == 1
    forecast(data, **(opts | dict(data_version="v2")))
    assert len(calls) == 2
    directory = tmp_path / "models/prediction_v3_4" / cache_key("local", "v1", ORIGIN)
    assert {p.name for p in directory.iterdir()} == {"short_term.parquet", "long_term.parquet", "manifest.json"}
    with (directory/"long_term.parquet").open("ab") as file:
        file.write(b"tampered")
    with pytest.raises(ValueError, match="^cache_sha256_mismatch$"):
        load_cached_forecast(**opts, origin=ORIGIN, strict=True)
    assert load_cached_forecast(**opts, origin=ORIGIN) is None
    assert forecast(data, **opts)[1] == paths and len(calls) == 3
    manifest = directory/"manifest.json"
    manifest.write_text(json.dumps(json.loads(manifest.read_bytes()) | {"origin": 2030}))
    assert load_cached_forecast(**opts, origin=ORIGIN) is None


def test_cache_symlink_and_atomic_refresh(tmp_path):
    opts = dict(project_dir=tmp_path, project_id="project", origin=ORIGIN, data_version="v")
    df = pd.DataFrame([{"segment_id": "s1"}])
    folder = save_cached_forecast(**opts, short_term=df, long_term=df, metadata={})
    path = folder/"short_term.parquet"
    victim = tmp_path/"outside"
    path.rename(victim)
    original = victim.read_bytes()
    path.symlink_to(victim)
    assert load_cached_forecast(**opts) is None
    save_cached_forecast(**opts, short_term=df, long_term=df, metadata={})
    assert victim.read_bytes() == original and not path.is_symlink()
    blocked = tmp_path/"isolated"
    blocked.mkdir()
    (blocked/"models").symlink_to(tmp_path/"models", target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        save_cached_forecast(**(opts | dict(project_dir=blocked)), short_term=df, long_term=df, metadata={})


def test_progress_and_cancel(tmp_path):
    data = network(n=16, full=False)
    calls = []
    forecast(data, progress=lambda d, n: calls.append((d, n)))
    assert calls[0][0] == 0 and calls[-1][0] == calls[-1][1] and len(calls) >= 5
    assert [d/n for d, n in calls] == sorted(d/n for d, n in calls)

    def cancel(done, total):
        if done > 0:
            raise CancelledError

    with pytest.raises(CancelledError):
        fit_and_predict_short_term(*build(data), origin=ORIGIN, progress=cancel)
    with pytest.raises(CancelledError):
        forecast(data, progress=cancel, project_dir=tmp_path, project_id="foo", data_version=1)
    assert not list(tmp_path.rglob("manifest.json"))


@pytest.mark.parametrize("bad", [dict(horizon_years=True), dict(horizon_years=6),
                                 dict(allow_zero_shot_transfer="false"), dict(traffic_growth="invalid")])
def test_typed_boundary(bad):
    with pytest.raises(ValueError):
        policy.run_universal_forecast(None, **(dict(metric="PCI", origin=ORIGIN, horizon_years=1) | bad))


def test_same_version_never_reuses_another_scope(tmp_path):
    options = dict(project_dir=tmp_path, project_id="regional", data_version=1)
    data = network(years=2, n=4)
    a, b = data[data.segment_id.eq("s0")], data[data.segment_id.eq("s1")]
    first, paths = forecast(a, **options)
    assert set(paths) == {"s0"}
    cached, _ = forecast(a, **options)
    assert cached["cache_hit"] and cached["feature_profile"] == first["feature_profile"]
    changed, paths = forecast(b, **options)
    assert not changed["cache_hit"] and set(paths) == {"s1"}


def test_single_measured_indicator_and_preserved_identity():
    key = ("s", "R", "east", "up", "L1", 0, 100, "standard")
    rows = [dict(identity=key, year=y, metric="RQI", value=x, pavement_type="asphalt")
            for y, x in [(2023, 94), (2024, 92), (2025, 90)]]
    result, curves = forecast(rows, 2, "RQI", by_identity=True)
    assert result["selected_model"] == "regional_markov"
    assert curves[key] == [dict(year=2026, rqi=88.), dict(year=2027, rqi=86.)]
    assert forecast(rows, 1, "PCI")[1] == {}
    assert forecast(rows, 1, "PQI")[1] == {}
    combined = [dict(row, metric=metric) for row in rows for metric in ("PCI", "RQI", "RDI", "PBI", "SRI")]
    t, o, _ = build(combined)
    assert len(t) == 2 and o.input_mode.tolist() == ["full_5"]
    assert o.pqi_t.iloc[0] == pytest.approx(90.)


def test_pre_donor_origin_and_nonconsecutive_observation():
    result, curves = policy.run_universal_forecast(
        network(1, 1).assign(as_of_year=2020), origin=2020, horizon_years=1, metric="PCI",
        allow_zero_shot_transfer=True)
    assert result["selected_model"] == "regional_persistence" and curves["s0"][0]["year"] == 2021
    assert result["transfer_unavailable"] == "no_pre_origin_transfer_pairs"
    frame = network(2)
    frame = pd.concat([frame.iloc[:1].assign(as_of_year=2019), frame], ignore_index=True)
    choice, _ = forecast(frame)
    assert choice["years_available"] == 3 and choice["transition_cycles"] == 1
    assert choice["selected_model"] == v33.AGE


def test_pbi_on_verified_full_five_snapshot():
    for h, opts in ((1, {}), (2, {}), (3, {"traffic_growth": "high"})):
        selection, curves = forecast(None, h, "PBI", seed_snapshot=True, **opts)
        assert selection["forecast_release_version"] == "v3_4"
        assert curves and all(len(p) == h and 0 <= p[0]["pbi"] <= 100 for p in curves.values())
        if h != 2:
            assert all(0 <= p[0]["pbi_min"] <= p[0]["pbi_max"] <= 100 for p in curves.values())


def test_interrupted_cache_publication_preserves_previous(tmp_path, monkeypatch):
    from pavement_knowledge.prediction_v3_4 import model_cache

    args = dict(project_dir=tmp_path, origin=ORIGIN, data_version="v")
    original = pd.DataFrame([{"segment_id": "first"}])
    directory = save_cached_forecast(**args, short_term=original, long_term=original, metadata={})

    def interrupt(*_):
        raise CancelledError

    monkeypatch.setattr(model_cache, "_publish", interrupt)
    with pytest.raises(CancelledError):
        save_cached_forecast(**args, short_term=pd.DataFrame(), long_term=pd.DataFrame(), metadata={})
    assert load_cached_forecast(**args, strict=True).short_term.equals(original)
    assert not list(directory.parent.glob(".tmp-*"))


def test_v65_seven_slot_import_and_adapter_identity(tmp_path):
    from pavement_knowledge.agent_v5 import data_onboarding
    from pavement_knowledge.agent_v6 import supplemental_tables
    from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter, _SERIES_KEY
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager

    manager = UnifiedProjectManager(tmp_path/"projects")
    unit = dict(route_id="S14", direction_code="上行", start_m=587000, end_m=587100)
    location = unit | dict(lane_code="1")
    survey = "路线编码,单元编号,路线方向,车道,起点桩号,终点桩号,评定年份,PCI,技术等级,路面类型,构造物\n"
    base = tmp_path/"base.csv"
    base.write_text(survey + "S14,A0,上行,1,587000,587100,2024,95,高速公路,沥青,路基\n")
    data_onboarding.confirm_and_ingest("example", base, data_onboarding.propose_schema_mapping(base),
                                       projects_root=manager.projects_root)
    extra = tmp_path/"2025.csv"
    extra.write_text(survey + "S14,A0,上行,1,587000,587100,2025,93,高速公路,沥青,路基\n")
    slots = dict(inspection_append=None,
                 section=unit | dict(opening_year=2018, lane_count=4),
                 traffic=unit | dict(traffic_year=2024, natural_traffic_veh_per_day=4200, heavy_vehicle_veh_per_day=400),
                 structure=unit | dict(surface_thickness_cm=12, base_thickness_cm=30, cushion_thickness_cm=8,
                                       total_thickness_cm=50, pavement_type="沥青", structure_category="路基"),
                 distress_detail=location | dict(evaluation_year=2025, distress_name_cn="坑槽", measured_value=.8, unit="m²"),
                 environment=unit | dict(observation_year=2024, annual_rainfall_mm=1800),
                 maintenance_history=location | dict(reported_year=2024, raw_measure_name="普通微表处"))
    for role, row in slots.items():
        path = tmp_path / (role+".csv") if row else extra
        if row:
            pd.DataFrame([row]).to_csv(path, index=False)
        result = supplemental_tables.commit_table(manager, manager.get_project("example"), path, role=role)
        assert result["matched_rows"] > 0
    source = manager.units("example", history=True)
    pairs, current, p = build(source)
    assert len(pairs) == len(current) == 1
    assert p.has_distress and p.has_maintenance and p.has_environment
    assert p.has_age and p.has_traffic and p.has_structure
    rows, _ = DomainAdapter("workspace", manager, "example")._analysis_rows({}, ORIGIN, forecast_metric="PCI")
    identity = tuple(rows[-1][k] for k in _SERIES_KEY)
    for data in (source, rows):
        choice, curves = forecast(data, 5, by_identity=True)
        assert choice["selected_model"] == v33.AGE and len(curves[identity]) == 5


@pytest.mark.parametrize("temporal", [True, False])
def test_rolling_cutoffs_and_partial_profile(temporal, monkeypatch):
    raw = network(4, n=30, full=False).assign(highway_grade="class_2")
    raw["rqi_t"] = raw.pci_standard_t * .95
    if temporal:
        raw = raw.drop(columns=["start_m", "end_m"])
    trained = []
    fit = ZeroInflatedThreeStateModel.fit

    def check(self, train, prob, *, cutoff):
        assert train.after_eval_year.le(cutoff).all() and prob.after_eval_year.le(cutoff).all()
        assert set(train.spatial_block_id).isdisjoint(prob.spatial_block_id)
        assert set(self.columns).isdisjoint({"after_eval_year", "target_pci_standard_t1", "target_rqi_t1"})
        trained.append(cutoff)
        return fit(self, train, prob, cutoff=cutoff)

    monkeypatch.setattr(ZeroInflatedThreeStateModel, "fit", check)
    t, o, f = build(raw)
    assert o.input_mode.eq("profile").all()
    result = fit_and_predict_short_term(t, o, f, origin=ORIGIN)
    assert trained == [2023, 2024, 2025]
    assert result.predictions.pqi_mean_forecast.between(0, 100).all()
    assert result.predictions.joint_any_exceed_prob.isna().all()
    assert result.predictions.pbi_mean_forecast.isna().all()
    with pytest.raises(ValueError, match="Ineligible"):
        fit_and_predict_short_term(t.assign(after_eval_year=2026), o, f, origin=ORIGIN)


@pytest.mark.parametrize("temporal", [False, True])
def test_parallel_causal_folds_preserve_serial_predictions_and_calibration(temporal, monkeypatch):
    from pavement_knowledge.prediction_v3_4 import adaptive_short_term as short

    raw = network(5, n=40, full=False)
    raw.loc[raw.as_of_year.eq(2023) & (raw.index % 3 == 0), "pci_standard_t"] += 3
    if temporal:
        raw = raw.drop(columns=["start_m", "end_m"])
    t, o, profile = build(raw)
    monkeypatch.setattr(short, "cpu_count", lambda: 4)
    common = CFG | {"catboost": CFG["catboost"] | {"iterations": 8}}
    def predict(workers):
        progress = []
        cfg = common | {"rolling_fit": dict(min_pairs=1, max_workers=workers)}
        result = fit_and_predict_short_term(t, o, profile, origin=ORIGIN, cfg=cfg,
                                            progress=lambda k, n: progress.append((k, n)))
        assert progress == [(k, 6) for k in range(7)]
        return result

    serial, parallel = predict(1), predict(3)
    pd.testing.assert_frame_equal(serial.predictions, parallel.predictions, check_exact=True)
    assert serial.bundle_summary == parallel.bundle_summary and serial.metrics == parallel.metrics


def _jump_network():
    """85% recoveries below 60. Keep a second low-PCI cohort at the forecast origin."""
    rows = []
    for j in range(400):
        low, k = j < 200, j % 200
        base = (44 if low else 88) + k % 5
        gain = (20 if k % 20 < 17 else -(5 + k % 3)) if low else (
            .5 if k % 20 == 0 else 0 if k % 2 == 0 else -1 - .1 * (k % 3))
        for year, value in ((2024, base), (2025, base + gain)):
            rows.append(dict(segment_id=f"pair-{j}", route_id="R", start_m=1000*j, end_m=1000*j+100,
                             as_of_year=year, pci_standard_t=value, heavy_vehicle_veh_per_day=800+20*j,
                             annual_rainfall_mm=950+j, surface_thickness_cm=13+j%4, has_alligator_crack=low,
                             rqi_t=94+gain*.1*(year-2024), rdi_t=95+gain*.1*(year-2024),
                             pbi_t=96+gain*.05*(year-2024), sri_t=90+gain*.2*(year-2024)))
    return pd.DataFrame(rows)


def test_plan_b_propensity_excludes_the_units_entire_spatial_block():
    from pavement_knowledge.prediction_v3_4.natural_loss import _cross_fitted_jump

    groups = np.repeat(np.arange(12), 6)
    x = np.column_stack([groups, np.arange(len(groups)) % 6])
    base = np.full(len(x), 75.)
    delta = np.tile([-2., 0., 3.], len(x)//3)
    params = dict(random_seed=42, iterations=6, depth=3, thread_count=1, verbose=False, allow_writing_files=False)
    known = _cross_fitted_jump(x, base, delta, groups, params)
    assert np.isfinite(known).all() and np.all((0 <= known) & (known <= 1))
    for block in (0, 5, 11):
        changed = delta.copy()
        changed[groups == block] = 12.
        withheld = _cross_fitted_jump(x, base, changed, groups, params)
        np.testing.assert_array_equal(withheld[groups == block], known[groups == block])


def test_plan_b_large_copula_draws_match_pchip_pot_and_zero_atom_at_both_boundaries():
    from pavement_knowledge.prediction_v3_1.three_state_tail_model import Marginal
    from pavement_knowledge.prediction_v3_4.natural_loss import NaturalMarginal

    grid = np.asarray(CFG["quantile_grid"])
    down = np.array([0., .15, .8, 1.])
    base = np.array([80., 1., 64., 100.])
    p = np.column_stack([down, 1-down, np.zeros_like(down)])
    q = np.tile([.01, .3, .3, .4, 1., 1.5, 2., 3., 5.], (len(base), 1))
    m = NaturalMarginal(base, grid, base, None, p, q, q, (.2, 0.), .5)
    u = np.r_[0., 1e-12, np.linspace(.005, .995, 199), 1.]
    samples = m.draws(slice(None), u)
    np.testing.assert_allclose(samples, Marginal.draws(m, slice(None), u), rtol=0, atol=1e-12)
    assert (samples[0] == base[0]).all()
    assert (samples >= 0).all() and (samples <= base[:, None]).all()
    assert (np.diff(samples, axis=1) >= -1e-12).all()


def test_plan_b_ipcw_natural_forecast_and_four_jump_diagnostics(tmp_path):
    from pavement_knowledge.prediction_v3_1 import INDICES, PCI, qname

    source = _jump_network()
    t, o, f = build(source)
    assert (t.target_pci_standard_t1 > t.pci_standard_t)[t.pci_standard_t < 60].mean() == .85
    assert CFG["cache_schema_version"] == 2
    assert cache_key("x", 1, ORIGIN) != cache_key("x", 1, ORIGIN, schema_version=1)
    result = fit_and_predict_short_term(t, o, f, origin=ORIGIN)
    pred = result.predictions
    low = o.pci_standard_t < 60
    assert pred.loc[low, "pci_standard_observed_habit_mean"].mean() > o.loc[low, "pci_standard_t"].mean() + 5
    assert pred.loc[low, "pci_standard_jump_propensity"].mean() > .5
    assert pred.loc[low, "pci_standard_mean_forecast"].mean() < o.loc[low, "pci_standard_t"].mean() - 1
    assert result.metrics["monotonic_violations"] == 0
    for i in INDICES:
        base = o[i+"_t"]
        quantiles = pred[[qname(i, q) for q in CFG["quantile_grid"]]]
        assert quantiles.ge(0).all().all() and quantiles.le(base, axis=0).all().all()
        assert (np.diff(quantiles, axis=1) >= -1e-10).all()
        assert pred[i+"_mean_forecast"].between(0, base).all()
        assert pred[i+"_conformal_lo"].between(0, pred[i+"_q50"]).all()
        assert pred[i+"_conformal_hi"].between(pred[i+"_q50"], base).all()
        assert pred[i+"_jump_propensity"].between(0, 1).all()
        assert result.metrics["jump_diagnostics"][i]["monotonic_violations"] == 0
    diag = result.metrics["jump_diagnostics"][PCI]
    assert diag["natural_decay_primary"] is True
    assert diag["untreated_retention_rate"] == pytest.approx(.55)
    assert 0 < diag["ipcw_ess"] < diag["ipcw_fit_n"]
    assert 1 < diag["ipcw_max_weight"] <= CFG["ipcw"]["weight_cap"]
    assert diag["ipcw_loss_shift"] > 0
    assert diag["historical_jump_rate"] == pytest.approx(.45)
    assert diag["implicit_recovery_rate"] == pytest.approx(.425)
    assert diag["implicit_recovery_mean_gain"] == pytest.approx(20)
    assert diag["small_positive_noise_rate"] == pytest.approx(.025)
    assert diag["measurement_noise_std"] == pytest.approx(.5*np.sqrt(np.pi/2))
    assert diag["predicted_jump_propensity_mean"] == pytest.approx(pred.pci_standard_jump_propensity.mean())
    assert diag["observed_habit_mean"] == pytest.approx(pred.pci_standard_observed_habit_mean.mean())
    assert diag["natural_decay_mean"] == pytest.approx(pred.pci_standard_mean_forecast.mean())
    assert diag["habit_natural_gap"] == pytest.approx(diag["natural_decay_mean"] - diag["observed_habit_mean"])
    opts = dict(project_dir=tmp_path, project_id="test", data_version="1")
    for metric in ("PCI", "RQI", "PQI"):
        selected, _ = forecast(source, metric=metric, **opts)
        assert selected["monotonic_violations"] == 0
        assert selected["jump_diagnostics"] == result.metrics["jump_diagnostics"][policy.METRICS[metric]]
        assert set(selected["year1_coupling_gap"]) == {
            "metric", "n", "annual_mean", "natural_mean", "mean_gap", "mean_abs_gap", "within_annual_cqr"}


def test_plan_b_local_pqi_uses_reported_ceiling_without_overwriting_component_profile():
    src = network(2, 48)
    src["pqi_t"] = np.where(src.as_of_year == ORIGIN, 83., 84.)
    t, o, profile = build(src)
    eligible = o.pqi_t.notna()
    assert (o.loc[eligible, "pqi_t"] > 83).all()
    assert "pqi_ceiling_t" not in profile.feature_columns
    assert o.loc[eligible, "pqi_ceiling_t"].eq(83).all()
    result = fit_and_predict_short_term(t, o, profile, origin=ORIGIN)
    pred = result.predictions.loc[eligible]
    assert pred.pqi_mean_forecast.between(0, 83).all()
    assert pred.pqi_q50.between(pred.pqi_conformal_lo, pred.pqi_conformal_hi).all()
    assert pred.pqi_conformal_hi.le(83).all()
    assert result.metrics["monotonic_violations"] == 0
    long = fit_and_predict_long_term(t, o, origin=ORIGIN, horizon_years=5)
    levels = long.forecasts.pqi.to_numpy().reshape(len(o), 5)[eligible]
    assert (levels <= 83.).all() and (np.diff(levels, axis=1) <= 0).all()
    assert long.metrics["monotonic_violations"] == 0


def test_plan_b_long_term_censors_large_gains_and_preserves_small_noise():
    t, o, _ = build(_jump_network())
    result = fit_and_predict_long_term(t, o, origin=ORIGIN, horizon_years=5)
    diag = result.metrics["jump_diagnostics"]["pci_standard"]
    assert diag["censored_pairs"] == 170 and diag["ipcw_fit_n"] == 230
    assert diag["non_jump_retention_rate"] == pytest.approx(230/400)
    assert diag["ipcw_max_weight"] == pytest.approx((230/400)/.15)
    assert diag["ipcw_loss_shift"] > 0
    assert result.metrics["monotonic_violations"] == 0
    low = result.forecasts.query("horizon == 1 and pci_standard < 60")
    before = o.set_index("segment_id").loc[low.segment_id, "pci_standard_t"]
    np.testing.assert_allclose(before.to_numpy() - low.pci_standard.to_numpy(), 6)
    # An entirely censored indicator has no evidence for a fitted loss.
    only_jumps = t[t.target_pci_standard_t1 - t.pci_standard_t >= 2]
    result = fit_and_predict_long_term(only_jumps, o, origin=ORIGIN, horizon_years=2)
    assert result.selected_model == "regional_persistence"
    np.testing.assert_array_equal(result.forecasts.pci_standard, np.repeat(o.pci_standard_t, 2))


def test_plan_b_all_jumps_and_no_decreases_are_safe():
    for gain in (0, 5):
        source = network(3, 36, age=False, full=False)
        source["pci_standard_t"] = 40 + (source.as_of_year - 2023) * gain
        choice, curves = forecast(source)
        d = choice["jump_diagnostics"]
        assert d["monotonic_violations"] == d["measurement_noise_std"] == 0
        assert d["implicit_recovery_mean_gain"] == (gain or None)
        assert all(p["pci_min"] <= p["pci_q50"] == p["pci_max"] == p["pci"] == 40 + 2*gain
                   for path in curves.values() for p in path)
