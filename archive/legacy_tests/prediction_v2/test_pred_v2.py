"""Regression tests against regenerated local, post-unsealing artifacts."""
import json
import pickle
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import auc, precision_recall_curve

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.prediction_v2 import CFG, DATA, ROOT, OUT, POST, META
from pavement_knowledge.prediction_v2.models_v2 import (
    ALIGNED, MAIN, PCI, PERSIST, STAGES, SUBINDICES, Features, forecast_bundle, no_current_maintenance_evidence,
)
from pavement_knowledge.prediction_v2.neural import tensors, parity_probe, check_parity
from pavement_knowledge.prediction_v2.panel_v2 import GY, add_priors, latest_child_pci_year
from scripts.prediction_v2 import build_panel_v2


@pytest.fixture(scope="module")
def panel():
    return pd.read_parquet(DATA/"asphalt_panel_v2.parquet")


@pytest.fixture(scope="module")
def op():
    return pd.read_parquet(DATA/"operational_2025_v2.parquet")


@pytest.fixture(scope="module")
def predictions():
    return pd.read_parquet(OUT/"predictions.parquet", filters=[("model", "=", MAIN), ("as_of_year", "=", 2024)])


def test_exact_row_universe_and_audit_flags(panel, op):
    keys = ["segment_id", "route_id", "evaluation_year", "as_of_year", "after_eval_year", "source_record_id",
            "target_source_record_id", "input_mode", "eval_target_full_5", *[f"{i}_t" for i in SUBINDICES],
            *[f"target_{i}_t1" for i in (*SUBINDICES, "pqi")]]
    original = pd.read_parquet(ROOT/CFG["reference_panel"], columns=keys)
    first = original[original.as_of_year.eq(2020)].set_index("segment_id").pci_standard_t
    last = original[original.as_of_year.eq(2024)]
    pci_2020 = last.segment_id.map(first)
    equal = last[pci_2020.lt(100) & pci_2020.eq(last.target_pci_standard_t1)]
    dropped = equal[equal.route_id.eq(GY)]
    segments, sources = set(dropped.segment_id), set(dropped.target_source_record_id)
    audit = json.loads((DATA/"panel_manifest_v2.json").read_text())["audit"]
    assert audit["dropped_guangyun_equal_non100_2025_rows"] == audit["dropped_guangyun_segment_count"] == 654
    assert len(segments) == len(sources) == 654
    assert set(audit["dropped_guangyun_segment_ids"]) == segments
    assert set(audit["dropped_guangyun_source_record_ids"]) == sources
    assert audit["annual_rows"] == 67616 and audit["guangyun_flagged"] == 0
    assert len(panel) == audit["transitions"] == 52836
    retained = original.drop(index=dropped.index).reset_index(drop=True)
    pd.testing.assert_frame_equal(panel[keys], retained, check_dtype=False, check_exact=True)
    np.testing.assert_array_equal(panel.panel_row_id, np.arange(len(panel)))
    endpoint = panel[panel.as_of_year.eq(2024)]
    assert len(endpoint) == 11052 and segments.isdisjoint(endpoint.segment_id)
    assert panel[panel.segment_id.isin(segments)].groupby("as_of_year").size().to_dict() == dict.fromkeys(range(2020, 2024), 654)
    assert panel.guangyun_2020_2025_duplicate_flag.sum() == 0
    assert panel.eval_only_equal_non100.sum() == 2
    assert set(endpoint.loc[endpoint.eval_only_equal_non100, "segment_id"]) == set(equal.segment_id) - segments
    for snapshot in (op, pd.read_parquet(DATA/"operational_features_2025.parquet")):
        assert len(snapshot) == audit["operational_rows"] == 14090
        assert segments.isdisjoint(snapshot.segment_id) and sources.isdisjoint(snapshot.source_record_id)
        assert sources.isdisjoint(snapshot.neighbor_source_record_ids_t.explode())
        assert not snapshot.guangyun_2020_2025_duplicate_flag.any()
    assert all(not col.startswith(("eval_only", "target_", "guangyun", "after_eval")) for col in STAGES[MAIN])
    assert panel[panel.as_of_year == 2024].regime_tag.eq(POST).all()


def test_cleaned_sensitivity_slices():
    path = OUT/"guangyun_sensitivity.csv"
    assert path.read_bytes() == (OUT/"pred_v2_guangyun_sensitivity.csv").read_bytes()
    samples = pd.read_csv(path)
    for _, rows in samples[samples["mode"].eq("unified")].groupby("model"):
        assert rows.set_index("sample").n.to_dict() == {
            "all": 11052, "exclude_guangyun": 10294, "exclude_equal_non100": 11050}


def test_physical_lane_and_per_side_gates(panel, op):
    multi = op.route_id.map(CFG["lanes_per_direction"]).gt(1)
    observed = op.duplicated(["route_id", "direction_code", "start_stake_m", "end_stake_m"], keep=False)
    assert op.adjacent_lane_count_t.gt(0).eq(observed).all()
    assert (multi & ~observed).sum() == 346 and op.loc[multi & ~observed, "route_id"].eq(GY).all()
    assert op.loc[op.lane_code.eq("C") & op.route_id.eq("G2518_YUNLUO"), "adjacent_lane_count_t"].eq(2).all()
    assert op.loc[op.lane_code.eq("E"), "adjacent_lane_count_t"].eq(1).all()
    assert panel.loc[~panel.lateral_same_struct_t, "pci_standard_adjacent_lane_mean_t"].isna().all()
    assert (panel.lateral_same_struct_t & panel.pci_standard_adjacent_lane_mean_t.notna()).any()
    assert panel.gated_neighbor_count_t.eq(panel.left_same_struct_t.astype(int)+panel.right_same_struct_t).all()
    boundary = panel[panel.is_structure_boundary_t & (panel.left_same_struct_t ^ panel.right_same_struct_t)]
    assert len(boundary) and boundary.pci_standard_gated_neighbor_mean_t.notna().all()
    assert boundary.left_same_struct_t.any() and boundary.right_same_struct_t.any()
    assert panel.loc[panel.gated_neighbor_count_t == 0, "pci_standard_gated_neighbor_mean_t"].isna().all()


def test_spatial_sources_are_partition_isolated_at_every_origin(panel, op):
    for origin in CFG["origins"]:
        history = panel[panel.after_eval_year <= origin]
        for part in ("fit", "prob", "interval"):
            targets = set(history.loc[history.partition.ne(part), "target_source_record_id"])
            donors = panel.loc[panel.partition.eq(part) & panel.as_of_year.le(origin),
                               "neighbor_source_record_ids_t"].explode().dropna()
            assert targets and len(donors) and targets.isdisjoint(donors)
    for part, rows in op.groupby("partition"):
        targets = set(panel.loc[panel.partition.ne(part), "target_source_record_id"])
        assert targets.isdisjoint(rows.neighbor_source_record_ids_t.explode())


def test_mixed_structure_donors_excluded_on_both_axes(panel):
    at = panel[panel.as_of_year.eq(2024)].set_index("segment_id")
    mixed = at.loc["G0422_XINBO_DOWN_B_853500_853600"]
    pure = at.loc["G0422_XINBO_DOWN_B_853400_853500"]
    left = at.loc["G0422_XINBO_DOWN_B_853300_853400"]
    assert mixed.dominant_structure_coverage_t == pytest.approx(.72)
    assert mixed.structure_id == pure.structure_id == left.structure_id
    assert pure.left_same_struct_t and not pure.right_same_struct_t
    assert pure.pci_standard_gated_neighbor_mean_t == left.pci_standard_t
    assert list(pure.neighbor_source_record_ids_t) == [left.source_record_id]
    impure = panel[panel.dominant_structure_coverage_t.lt(1)]
    assert impure.adjacent_lane_count_t.gt(0).any() and not impure.lateral_gated_count_t.any()
    assert set(impure.source_record_id).isdisjoint(panel.neighbor_source_record_ids_t.explode())


def test_traffic_history_and_conflict_semantics(panel):
    for year in ["traffic_year", "maint_max_source_year_t", "maint_max_conflict_year_t"]:
        assert not panel[year].gt(panel.as_of_year).any()
    assert panel.partition.groupby(panel.spatial_block_id).nunique().eq(1).all()
    bad = panel.traffic_outlier_mask
    assert bad.any() and panel.loc[bad, list(CFG["traffic_caps"])].isna().all().all()
    assert panel.loc[bad, "natural_traffic_veh_per_day_raw"].notna().all()
    assert panel.years_since_last_surface_maint.isna().any()
    assert panel.years_since_last_surface_maint.dropna().gt(0).all()
    assert panel.structure_effective_time_unknown.all()
    assert panel.traffic_lag_years.dropna().ge(0).all()


def test_k2c_diversity_and_history(panel, op):
    route, km = panel.route_id.to_numpy(), panel.spatial_block_id.to_numpy()
    year, fit = panel.after_eval_year.to_numpy(), panel.partition.eq("fit").to_numpy()
    for rows in (panel, op):
        assert rows.k2c_route_entropy.gt(0).any()
        memo = set()
        for r, b, t, ids, n in rows[["route_id", "spatial_block_id", "as_of_year", "k2c_ref_row_ids",
                                     "k2c_distinct_blocks"]].itertuples(index=False, name=None):
            key = (r, t, tuple(ids))
            if key in memo:
                continue
            memo.add(key)
            assert (year[ids] <= t).all() and fit[ids].all()
            assert r not in route[ids] and b not in km[ids]
            assert max(Counter(km[ids]).values(), default=0) <= 3
            assert max(Counter(route[ids]).values(), default=0) <= 8
            assert len(set(km[ids])) == n


def test_p6_actual_evidence_and_shrinkage(panel, op):
    registry = pd.read_parquet(DATA/"p6_registry.parquet").set_index("case_id")
    source = {c["case_id"]: c for c in map(json.loads, (ROOT/CFG["cases"]).read_text().splitlines())}
    for key, rec in registry.iterrows():
        c = source[key]
        post = c["historical_action_and_post_observations"]
        assert c["case_level"] == "parent_corridor_case" and c["case_quality_grade"] in ("A", "B")
        assert post["after_eval_year"] == rec.after_eval_year and post["observed_pci_delta"] == rec.delta
        assert post["event_status"] == "reported" and "GROUTING" not in post["treatment_id"]
    assert not panel[panel.as_of_year < 2024].k2d_support_count.any()
    assert panel.k2d_support_count.gt(0).any()
    for rows in (panel, op):
        seen = set()
        for r, t, b, ids, pool, n, val in rows[["route_id", "as_of_year", "spatial_block_id", "k2d_ref_case_ids",
                                                "k2d_global_case_ids", "k2d_support_count",
                                                "k2d_pci_delta"]].itertuples(index=False, name=None):
            assert n == len(ids)
            key = (r, t, tuple(ids), tuple(pool))
            if key in seen or not len(pool):
                continue
            seen.add(key)
            refs = registry.loc[pool]
            assert set(ids) <= set(pool)
            assert refs.route_id.ne(r).all() and all(b not in blocks for blocks in refs.blocks)
            assert refs.after_eval_year.le(t).all() and refs.evidence_year.le(t).all() and refs.fit_blocks.all()
            assert refs.max_child_after_eval_year.le(t).all()
            assert val == pytest.approx((registry.loc[ids].delta.sum()+8*refs.delta.mean())/(n+8))


def test_staggered_child_year_blocks_local_and_global_p6_priors(panel, op):
    children = pd.DataFrame({"parent_case_id": ["staggered", "staggered", "undated", "undated"],
                             "after_eval_year": [2023, 2025, 2024, None]})
    years = latest_child_pci_year(children)
    assert years == {"staggered": 2025}
    query = panel.loc[panel.as_of_year.eq(2024) & panel.route_id.eq("G0422_XINBO")].iloc[[0]]
    later = op[op.segment_id.eq(query.segment_id.item())]
    cases = pd.DataFrame([dict(case_id="staggered", route_id=GY, fit_blocks=True, after_eval_year=2023,
                               evidence_year=2023, max_child_after_eval_year=years["staggered"], delta=4.,
                               structure=later.structure_category.item(), pci=later.pci_standard_t.item())])
    early = add_priors(query, panel, cases).iloc[0]
    assert not early.k2d_global_case_ids and not early.k2d_ref_case_ids and np.isnan(early.k2d_pci_delta)
    ready = add_priors(later, panel, cases).iloc[0]
    assert ready.k2d_global_case_ids == ready.k2d_ref_case_ids == ["staggered"]
    assert ready.k2d_pci_delta == 4


def test_loro_donors_and_summary(panel):
    cases = pd.read_parquet(DATA/"p6_registry.parquet")
    rows = panel[(panel.as_of_year == 2024) & (panel.route_id != GY)].iloc[::97]
    refs = add_priors(rows, panel, cases, held_route=GY)
    assert panel.iloc[np.concatenate(refs.k2c_ref_row_ids.tolist())].route_id.ne(GY).all()
    assert cases[cases.case_id.isin(np.concatenate(refs.k2d_global_case_ids.tolist()))].route_id.ne(GY).all()
    stats = pd.read_csv(OUT/"pred_v2_loro_comparison.csv")
    assert stats.regime_tag.eq(POST).all() and set(stats.model) == {PERSIST, ALIGNED, MAIN}
    for _, part in stats.groupby("model"):
        route = part[~part.route_id.isin(["micro", "macro"])]
        assert len(route) == 7 and route.n.sum() == 11052
        assert part.loc[part.route_id == "micro", "mae"].item() == pytest.approx(np.average(route.mae, weights=route.n))
        assert part.loc[part.route_id == "macro", "mae"].item() == pytest.approx(route.mae.mean())


def test_two_stage_and_replay(predictions, panel):
    p = predictions.prob_full_score
    assert p.between(0, 1).all() and p.nunique() > 1
    np.testing.assert_allclose(predictions.pci_standard_forecast, p*100+(1-p)*predictions.pci_standard_conditional_below_100)
    np.testing.assert_allclose(predictions.p_degrade+predictions.p_recover+predictions.p_stable, 1)
    bundle = pickle.loads((OUT/"runtime_v2_bundle_2024.pkl").read_bytes())
    assert bundle["trained_through"] == 2024 and next(bundle["neural"].parameters()).device.type == "cpu"
    rows = panel[panel.as_of_year == 2024].iloc[::51]
    out = forecast_bundle(bundle, rows)
    np.testing.assert_allclose(out.prob_full_score, predictions.set_index("panel_row_id").loc[rows.panel_row_id].prob_full_score)
    with pytest.raises(ValueError, match="cutoff"):
        forecast_bundle(bundle, panel.iloc[:2])


def test_diagnostic_cohort_does_not_use_future_annotations(panel):
    flags = panel[["has_same_year_t_maint", "has_same_year_t_direction_candidate_maint",
                   "has_maint_conflict_le_t"]]
    eligible = no_current_maintenance_evidence(flags)
    assert (eligible & panel.eval_only_has_t1_maint).any()
    assert not (eligible & flags.any(axis=1)).any()


def test_risk_recall_and_pr_auc(predictions):
    sub = predictions[predictions.prediction_mode.eq("pci_fallback")]
    assert sub.prob_pci_standard_lt90.between(0, 1).all()
    truth = sub.target_pci_standard_t1 < 90
    hit = truth & (sub.prob_pci_standard_lt90 >= sub.pci_standard_risk_threshold)
    assert truth.sum() == 274 and hit.sum() > 20
    precision, recall, _ = precision_recall_curve(truth, sub.prob_pci_standard_lt90)
    stats = pd.read_csv(OUT/"pred_v2_risk_warning_metrics.csv")
    fallback = stats[(stats["mode"] == "pci_fallback") & (stats.as_of_year == 2024)]
    row = fallback[fallback.indicator == PCI].iloc[0]
    assert row.threshold_recall == pytest.approx(hit.sum()/truth.sum())
    assert row.pr_auc == pytest.approx(auc(recall, precision)) and row.pr_auc > truth.mean()
    assert fallback[fallback.indicator == "pqi"].status.item() == "unavailable_pci_only"


def test_pci_only_never_publishes_pqi_alerts(op):
    columns = ["prediction_mode", "pqi_risk_status", "prob_pqi_lt90", "pqi_risk_threshold", "model"]
    forecast = pd.read_parquet(OUT/"predictions.parquet", columns=columns)
    for rows in (forecast, op):
        fallback = rows[rows.prediction_mode.eq("pci_fallback")]
        assert len(fallback) and fallback.pqi_risk_status.eq("unavailable_pci_only").all()
        assert fallback[["prob_pqi_lt90", "pqi_risk_threshold"]].isna().all().all()
        assert not (fallback.prob_pqi_lt90 >= fallback.pqi_risk_threshold).any()
        full = rows[rows.prediction_mode.eq("full_5") & rows.model.eq(MAIN)]
        assert len(full) and full.pqi_risk_status.eq("available").all()
        assert full.prob_pqi_lt90.between(0, 1).all() and full.pqi_risk_threshold.between(0, 1).all()


def test_intervals_distinct_and_joint(predictions, panel):
    scores = pd.read_parquet(OUT/"forward_calibration_scores.parquet")
    assert scores.as_of_year.max() == 2023
    assert panel.iloc[scores.panel_row_id].partition.eq("interval").all()
    full = predictions[predictions.panel_row_id.isin(panel[panel.eval_target_full_5].panel_row_id)]
    assert len(full) == 8634
    hit = np.ones(len(full), bool)
    for i in SUBINDICES:
        assert (full[i+"_raw_p10"] <= full[i+"_raw_p90"]).all()
        for a, b in [("_raw_p10", "_conformal_lo"), ("_raw_p90", "_conformal_hi")]:
            assert not np.allclose(full[i+a], full[i+b])
        y = panel.iloc[full.panel_row_id][f"target_{i}_t1"].to_numpy()
        hit &= (full[i+"_joint_lo"].to_numpy() <= y) & (y <= full[i+"_joint_hi"].to_numpy())
    assert hit.mean() > .4222
    stats = pd.read_csv(OUT/"pred_v2_conformal_tail_joint.csv")
    assert stats.loc[(stats.indicator == "joint_5") & (stats.as_of_year == 2024) &
                     (stats.baseline_score_tier == "all"), "coverage"].item() == pytest.approx(hit.mean())


def test_k4_keeps_observed_auxiliary(panel):
    rows = panel[(panel.input_mode == "pci_fallback") & panel.rqi_t.notna()].iloc[:100]
    assert len(rows) == 100
    for k4 in (True, False):
        hist = tensors(rows, Features(STAGES[MAIN]), k4, fit=True)[1]
        assert hist[:, 26].eq(int(k4)).all()


def test_parity_probe_covers_both_adapters_and_rejects_nonfinite(panel, op):
    train = panel[(panel.partition == "fit") & (panel.after_eval_year <= 2022)]
    for score in (panel[panel.as_of_year.eq(2022)], op):
        probe = parity_probe(train, score)
        assert probe.source_record_id.equals(parity_probe(train, score).source_record_id)
        assert set(zip(probe.input_mode, probe.history_length_years.eq(1))) == {
            (mode, short) for mode in ("full_5", "pci_fallback") for short in (False, True)}
        cold = probe[probe.input_mode.eq("pci_fallback") & probe.cold_start_no_prev_pci]
        assert len(cold) and cold.pci_standard_t_minus_1.isna().all()
        if score is op:
            assert cold.route_id.eq("S6_HEHUIGUAN").all()
    good = np.zeros((4, 5))
    assert check_parity(good, good.copy()) == 0
    for bad in (np.nan, np.inf):
        with pytest.raises(ValueError, match="Non-finite"):
            check_parity(good+bad, good)
        with pytest.raises(ValueError, match="Non-finite"):
            check_parity(good, good+bad)
    with pytest.raises(ValueError, match="mismatch"):
        check_parity(good, good+.01)


def test_operational_snapshot(op, predictions):
    assert len(op) == op.segment_id.nunique() == 14090
    cold = op[op.cold_start_no_prev_pci]
    assert len(cold) == 3038 and cold.route_id.eq("S6_HEHUIGUAN").all()
    assert set(cold.lane_code) == {"C", "D"} and cold.pci_standard_t_minus_1.isna().all()
    assert op.pci_standard_forecast.between(0, 100).all() and op.prob_full_score.between(0, 1).all()
    fallback = op[op.input_mode.eq("pci_fallback")]
    assert fallback[[f"{i}_forecast" for i in (*SUBINDICES[1:], "pqi")]].isna().all().all()
    assert fallback.pqi_risk_threshold.isna().all() and fallback.prob_pqi_lt90.isna().all()
    for frame in (op, predictions):
        assert all(frame[k].eq(v).all() for k, v in META.items())
    assert predictions.regime_tag.eq(POST).all()


def test_build_preserves_existing_operational_predictions(monkeypatch):
    with TemporaryDirectory(dir=DATA) as folder:
        dest = Path(folder)
        previous = dest/"operational_2025_v2.parquet"
        pd.DataFrame({"pci_standard_forecast": [97.5]}).to_parquet(previous)
        digest = sha256(previous)
        sample = pd.DataFrame({"segment_id": ["sample"]})
        monkeypatch.setattr(build_panel_v2, "DATA", dest)
        monkeypatch.setattr(build_panel_v2, "build", lambda: (sample, sample, sample, {}))
        build_panel_v2.main()
        assert sha256(previous) == digest
        pd.testing.assert_frame_equal(pd.read_parquet(dest/"operational_features_2025.parquet"), sample)


def test_manifest_integrity():
    state = verify_all_protected_manifests(ROOT)
    assert state["all_intact"] and len(state["manifests"]) == 9
    assert all(rec["drift"] == [] for rec in state["manifests"].values())
    manifest = json.loads((OUT/"manifest.json").read_text())
    assert manifest["verify_all_protected_manifests"] == state
    for folder, section in [(ROOT, "inputs_sha256"), (OUT, "outputs_sha256")]:
        assert all(sha256(folder/path) == digest for path, digest in manifest[section].items())
