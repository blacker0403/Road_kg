"""Small, deterministic checks for the Guangdong planning forecast comparison."""
import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_1 import SUBINDICES
from pavement_knowledge.prediction_v3_1.panel_adapter import WEIGHTS
from pavement_knowledge.prediction_v3_4 import planning_v1 as v1
from pavement_knowledge.prediction_v3_4.adaptive_short_term import _ensemble
from pavement_knowledge.prediction_v3_4.universal_selector import _profile_points, _format_curves


def test_separate_sources_release_time_and_conflicts():
    frame = pd.DataFrame(dict(
        as_of_year=[2021]*6+[2022], traffic_year=[None, 2020, 2021, 2020, 2022, None, None],
        traffic_available_year=[None, 2022, 2021, 2020, None, None, None],
        natural_traffic_veh_per_day=[999]*7, heavy_vehicle_veh_per_day=[8]*7,
        supplemental_traffic_year=[2020, 2021, 2022, 2018, 2019, 2020, 2020],
        supplemental_natural_traffic_veh_per_day=[10, 20, 30, 40, 50, 60, 70],
        supplemental_traffic_available_year=[None, None, None, None, 2022, 2020, 2020],
        structure_effective_year=[None, 2020, 2021, 2020, 2020, 2020, 2021],
        structure_available_year=[None, None, None, 2022, None, 2020, None],
        surface_thickness_cm=[4.5]*7, structure_thickness_conflict=[False]*4+[True, False, False],
        maintenance_reported_year=[2021, 2020, None, None, None, None, 2022],
        maintenance_available_year=[None, 2020, None, None, None, None, None],
        maintenance_count=[2]*7))
    source = frame.copy(deep=True)
    d, report = v1.prepare_evidence(frame, 2021)
    pd.testing.assert_frame_equal(frame, source)
    assert d.natural_traffic_veh_per_day.fillna(-1).tolist() == [10, -1, 999, 999, -1, 60]
    assert d.heavy_vehicle_veh_per_day.fillna(-1).tolist() == [-1, -1, 8, 8, -1, -1]
    assert d.traffic_year.fillna(-1).tolist() == [2020, -1, 2021, 2020, -1, 2020]
    assert d.surface_thickness_cm.notna().tolist() == [False, True, False, False, False, True]
    assert d.maintenance_count.notna().tolist() == [False, True, False, False, False, False]
    assert report["traffic_supplemental"] == 2 and report["traffic_primary"] == 2
    assert report["traffic_disagreements"] == 1
    assert report["as_of_year"] == 2021
    assert not any(c.startswith("supplemental_traffic") for c in d)


def test_no_value_or_future_in_alias_or_conflict_features():
    data = [dict(as_of_year=2023, traffic_year=2024, natural_traffic_veh_per_day=9, traffic_source_granularity="route",
                 supplemental_traffic_year=2021, supplemental_natural_traffic_veh_per_day=5,
                 original_asphalt_thickness_mm=600, base_category="unknown", structure_effective_year=2026,
                 maintenance_records="2020年微表", maintenance_history_count=1, years_since_maintenance=3)]
    d, _ = v1.prepare_evidence(pd.DataFrame(data), 2023)
    assert d.iloc[0].natural_traffic_veh_per_day == 5
    for col in ("original_asphalt_thickness_mm", "base_category", "maintenance_records", "traffic_source_granularity",
                "maintenance_history_count", "years_since_maintenance"):
        assert col not in d or pd.isna(d[col].iloc[0])


def test_known_parts_retained_in_bounds_only_both_horizons():
    scores = dict(pci_standard=99., rqi=95., rdi=94., sri=np.nan, pbi=98.)
    weights = dict(pci_standard=.35, rqi=.30, rdi=.15, sri=.1, pbi=.1)
    current = pd.DataFrame([dict(panel_row_id=0, **{i+"_t": v for i, v in scores.items()},
                                 **{w: weights[i] for w, i in zip(WEIGHTS, SUBINDICES)})])
    for annual in (False, True):
        frame = pd.DataFrame([dict(panel_row_id=0, input_mode="pci_fallback", horizon=1,
                                   **{i+("_mean_forecast" if annual else ""): 98. if i=="pci_standard" else np.nan
                                      for i in scores})])
        out = _profile_points(frame, current, annual=annual)
        assert np.isnan(out.pqi_point.iloc[0])
        expected = 98*.35 + 94.55*.3 + 93.45*.15 + 98*.1
        assert out.pqi_bound_lo.iloc[0] == pytest.approx(expected)
        assert out.pqi_bound_hi.iloc[0] == pytest.approx(expected+10)
        assert out.rqi_mean_forecast.isna().all() if annual else out.rqi.isna().all()


def test_correlated_risk_is_for_weighted_pqi_including_equality():
    class Copula:
        grid = [.1, .5, .9]
        def uniforms(self, kind):
            return np.zeros((4, len(SUBINDICES)))
    class Margin:
        def draws(self, idx, uniforms):
            return np.tile([90., 89., 91., 100.], (len(idx), 1))
    rows = pd.DataFrame([dict(input_mode=mode, pqi_t=95., **dict(zip(WEIGHTS, [1.,0.,0.,0.,0.])))
                         for mode in ("full_5", "pci_fallback")])
    out = _ensemble(rows, dict.fromkeys(SUBINDICES, Margin()), Copula(), joint=True)
    assert out.pqi_prob_le90_raw.iloc[0] == .5 and np.isnan(out.pqi_prob_le90_raw.iloc[1])
    assert out.joint_any_exceed_prob_raw.iloc[0] != out.pqi_prob_le90_raw.iloc[0]
    out = out.assign(pqi_point=[92., np.nan], horizon=1, input_mode=rows.input_mode,
                     identity=[("one",), ("two",)], target_year=2025)
    assert _format_curves(out, "PQI", 1, annual=True, by_identity=True, stratified=False)[("one",)][0]["pqi_prob_le90_raw"] == .5


def _observations():
    return pd.DataFrame([dict(as_of_year=year, segment_id=f"{r}-{x}", route_id=r, start_m=x, end_m=x+100,
                              direction_code="up", lane_code="1", highway_grade="expressway", pavement_type="asphalt",
                              **{k+"_t": value for k in SUBINDICES})
                         for r in ("a", "b") for x in (0,100) for year, value in [(2020,100), (2021,96), (2022,95)]])


def test_holdout_has_its_own_roster_and_only_training_labels():
    frame = _observations()
    future = frame.as_of_year.gt(2021)
    frame.loc[future, "pci_standard_t"] = -500
    fit = v1.fit_pair(frame, 2021, exclude_route="b", horizon=2)
    assert fit.audit["training_routes"] == ["a"] and fit.audit["trained_through"] == 2021
    assert fit.audit["training_pairs"] == 2 and fit.audit["prediction_units"] == 2
    assert set(fit.long.route_id) == {"b"} and set(fit.long.target_year) == {2022,2023}
    assert fit.long.knowledge_kind.eq("model_prediction").all()
    assert fit.short.empty and fit.audit["short_model"] is None
    assert fit.long.pqi_point.between(0,96).all()


def test_first_knot_and_all_later_losses_are_coherent():
    s = np.array([[90.,88.,84.], [99.,99.,98.], [96.,95.,91.]])
    a = np.array([88.,98.,np.nan])
    np.testing.assert_allclose(v1.couple(s,a,weight=.5), [[89,87,83],[98.5,98.5,97.5],[96,95,91]])
    np.testing.assert_allclose(v1.couple(s,a,weight=0), s)
    out = v1.couple(s, a, weight=1, loss_adjustments=[-5., 100.])
    np.testing.assert_allclose(out, [[88,88,0],[98,98,0],[96,96,0]])
    for w in (-.1,1.1,np.nan):
        with pytest.raises(ValueError):
            v1.couple(s, a, weight=w)


def test_calibration_and_selection_exclude_future_and_held_route():
    rows = pd.DataFrame(dict(target_year=[2020,2020,2021,2021,2022,2021], route_id=["a"]*5+["b"],
                             block=["x","y","x","y","z","h"], length_m=[100]*6, observed=[95,94,88,89,95,96],
                             raw=[0., 0., .8, .7, .7, .7], annual=[95,94,88,89,50,50], long=[90,90,90,90,95,96]))
    policy = v1.calibrate(rows, 2021, exclude_route="b")
    assert policy["observations"] == 4 and policy["last_label"] == 2021 and policy["blocks"] == 2
    assert 0 < policy["candidate_weight"] <= 1
    assert v1.calibrate(rows, 2019)["candidate_weight"] == 0
    p = v1.calibrated_probability([0.,.2,.7,.8,1.,np.nan], policy)
    assert np.all(np.diff(p[:-1]) >= 0) and np.isnan(p[-1])
    assert p[0] < p[-2]
    with pytest.raises(ValueError):
        v1.calibrated_probability([1.1], policy)
    modified = rows.assign(observed=rows.observed.mask(rows.route_id.eq("b") | rows.target_year.gt(2021), 0.))
    assert v1.calibrate(modified,2021,exclude_route="b") == policy


def test_forecast_artifact_only_accepts_pqi_risk_for_pqi():
    from pavement_knowledge.agent_v6.schemas import AnnualProjectionV33
    assert AnnualProjectionV33(year=2025,pqi=97.,pqi_prob_le90_raw=.1).pqi_prob_le90_raw == .1
    with pytest.raises(ValueError):
        AnnualProjectionV33(year=2025,pci=97.,pqi_prob_le90_raw=.1)
    with pytest.raises(ValueError):
        AnnualProjectionV33(year=2025,pqi=97.,pqi_prob_le90_raw=1.1)


def test_fold_metrics_strict_cutoff_bounds_and_gate():
    rows = pd.DataFrame(dict(length_m=[90,10,20], observed=[90.,90.0001,80.], base=[92,89,81],
                             raw=[.9,.4,1.], lo=[90,90,0], hi=[91,90,90], block=["a","a","b"],
                             route_id=["A","A","B"]))
    result = v1.measure(rows, [90.01,90.,80.], probability=rows.raw)
    assert result["false_good_m"] == 90 and result["false_low_m"] == 10
    assert result["observed_good_m"] == 10 and result["cross_m"] == 100
    assert result["interval_coverage"] == pytest.approx(110/120)
    assert result["brier"] == pytest.approx((90*.1**2+10*.4**2)/120)
    assert v1.deployment_gate([], exposure_known=False)["strategy"] == "long"
    better = dict(result, mae=result["mae"]*.9, false_good_m=80)
    trials = [dict(arm="annual", scope=scope, long=result, candidate=better, funding_regret_yuan=0.)
              for scope in ("temporal","route_holdout")]
    assert v1.deployment_gate(trials,exposure_known=False)["strategy"] == "long"
    assert v1.deployment_gate(trials,exposure_known=True)["strategy"] == "annual"
    trials[0]["candidate"] = dict(better, false_low_m=11)
    assert v1.deployment_gate(trials,exposure_known=True)["strategy"] == "long"


def test_coupled_scenarios_preserve_group_shock_and_strict_rate():
    block = pd.DataFrame(dict(route_id=["a","a","a"], block=["x","x","y"], length_m=[50,38,12]))
    residuals = pd.DataFrame(dict(route_id=["a"]*4, block=["x","x","y","y"], origin=[2020,2021]*2,
                                  residual=[0.,-1.,0.,-1.], length_m=[88,88,12,12]))
    scores = np.array([[91.,91.],[91.,91.],[89.,89.]])
    outcome = v1.shock_scenarios(block, scores, residuals, draws=128, seed=1)
    assert outcome == v1.shock_scenarios(block, scores, residuals, draws=128, seed=1)
    assert outcome["joint_pass_frequency"] == 0
    assert outcome["years"][0]["p10"] == 0 and outcome["years"][0]["p90"] == 88.
    assert outcome["years"][0]["pass_frequency"] == 0


def test_plan_keeps_long_primary_and_scopes_the_review_to_the_selected_lane():
    from types import SimpleNamespace
    from pavement_knowledge.agent_v6.decision_template import planning_inputs, regional_paths
    from pavement_knowledge.decision_v4_1.assessment_v1 import review_paths

    panel = _observations()
    args = dict(library_years=1, target_good_rate=88, rate_cutoff=90,
                assessment_rule="gt_gt", funding_basis="minimum", policy_mode="target_inversion")
    _, req = planning_inputs(args, {}, 2021, 1, None)
    host = SimpleNamespace(forecast_version="v3_4", exclude_route_id=None, exclude_spatial_block_id=None,
                           data_version="test", project_id="here", parameter_version="one")
    paths, model = regional_paths(host,panel,req)
    assert paths and req.forecast_evidence["long_model"] == model
    assert req.forecast_evidence["strategy"] == "long"
    assert req.forecast_evidence["short_model"] is None
    assert all(len(s["pci_standard"]) == 1 for s in paths.values())
    first = req.forecast_evidence["input_digest"]
    changed = panel.assign(traffic_year=2020,natural_traffic_veh_per_day=2)
    regional_paths(host,changed,req)
    assert req.forecast_evidence["input_digest"] != first
    req.forecast_comparison = {"a-0": (90.,.4), "other": (80.,1.)}
    rows = [dict(segment_id="a-0", length_m=100, yearly=[dict(natural_pqi=91.,assessment_good_m=100.)]),
            dict(segment_id="b-0", length_m=200, yearly=[dict(natural_pqi=None,assessment_good_m=None)])]
    info = review_paths(rows,req,lambda x:x>90)
    assert info["matched_m"] == info["disagreement_m"] == 100
    assert info["short_good_m"] == 0 and info["primary_good_m"] == 100
    assert rows[0]["first_year_review"]["crossing_disagreement"] is True and "first_year_review" not in rows[1]


def test_block_validation_uses_disjoint_panel_and_a_full_kilometre_gap():
    from scripts.planning_v1.spatial import split_blocks
    source = _observations()
    merged = pd.concat([source.assign(start_m=source.start_m+i*1000,end_m=source.end_m+i*1000,
                        segment_id=source.segment_id+"-"+str(i)) for i in range(5)],ignore_index=True)
    crossing = merged.loc[merged.start_m.eq(0)].copy().assign(start_m=950,end_m=1050,segment_id="cross")
    merged = pd.concat([merged,crossing],ignore_index=True)
    train, test, stats = split_blocks(merged, 0)
    assert stats["cross_block_rows"] == len(crossing)
    assert set(train.start_m//1000) == {2,3}
    assert set(test.start_m//1000) == {0}
    assert set(train.segment_id).isdisjoint(test.segment_id)
    result = v1.fit_pair(merged, 2021, horizon=1, validation_split=lambda d:split_blocks(d,0))
    assert result.audit["training_pairs"]==8 and result.audit["prediction_units"]==4
    assert result.audit["spatial_partition"]["buffer_m"]==1000
    with pytest.raises(ValueError, match="重叠"):
        v1.fit_pair(merged, 2021, validation_split=lambda d:(d,d,{}))



@pytest.mark.filterwarnings("error:.*inplace.*")
def test_invalid_availability_cannot_be_reclassified_as_an_unpublished_lag():
    entries = [
        dict(traffic_year=2021, traffic_available_year="2026（待核）", natural_traffic_veh_per_day=9999),
        dict(traffic_year=2021, traffic_available_year="2026（待核）", natural_traffic_veh_per_day=9999,
             supplemental_traffic_year=2020, supplemental_natural_traffic_veh_per_day=40),
        dict(supplemental_traffic_year=2020, supplemental_traffic_available_year="未核",
             supplemental_natural_traffic_veh_per_day=100, structure_effective_year=2020,
             structure_available_year="冲突", surface_thickness_cm=5),
        dict(traffic_year=2021, natural_traffic_veh_per_day=300),
        dict(traffic_year=2021, traffic_available_year="2022", natural_traffic_veh_per_day=500),
        dict(maintenance_reported_year="2025年待核", maintenance_year=2020, maintenance_count=6,
             maintenance_available_year=2021, last_major_rehab_year=2023, rehab_available_year=2023),
        dict(last_major_rehab_year=2023, rehab_available_year=2023, rehab_before_inspection=True),
    ]
    source = pd.DataFrame(entries).assign(as_of_year=2023)
    for availability in ("lagged", "same_year", "confirmed"):
        out, audit = v1.prepare_evidence(source, 2023, availability=availability)
        expect = [-1, -1, -1, -1, 500, -1, -1] if availability == "confirmed" else [-1, 40, -1, 300, 500, -1, -1]
        assert out.natural_traffic_veh_per_day.fillna(-1).tolist() == expect
        assert out.surface_thickness_cm.isna().all() and out.maintenance_count.isna().all()
        assert out.last_major_rehab_year.dropna().to_dict() == {6: 2023}
        assert audit["lag_release_unknown"] == (0 if availability == "confirmed" else 2)
        assert audit["invalid_release_rows"] == 3


def test_availability_policy_is_a_narrow_successor_of_the_annual_export_release():
    import json
    from pathlib import Path
    from pavement_knowledge.core import manifests
    root = Path(__file__).resolve().parents[2]
    prior = "configs/agent_v6/releases/workbench_annual_classes_20261229_sha256.json"
    pin = "5328c6257b57730a676830718aebe3f625ff7ec2e041f8f3994098c0455ba099"
    name = "configs/agent_v6/releases/workbench_planning_availability_20261229_sha256.json"
    assert manifests.sha256(root / prior) == pin
    before = json.loads((root / prior).read_text())
    after = json.loads((root / name).read_text())
    assert after["previous_lock"] == prior and after["previous_lock_sha256"] == pin
    assert after["active"][prior] == pin and before["active"].keys() <= after["active"].keys()
    assert all(before[k] == after[k] for k in ("directories", "artifacts"))
    changed = {k for k,v in after["active"].items() if before["active"].get(k) != v} - {prior}
    assert changed == {"src/pavement_knowledge/prediction_v3_4/planning_v1.py", "tests/planning_v1/test_forecast.py"}
    assert after["availability_paths"] == sorted(changed)
    latest = manifests.mainline_lock(root)
    if manifests.LOCK == name:
        assert latest == after
    else:
        assert latest["active"][name] == manifests.sha256(root / name)
    assert manifests.verify_mainline(root)["drift"] == []
