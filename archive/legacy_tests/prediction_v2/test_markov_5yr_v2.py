import hashlib
import json

import numpy as np
import pandas as pd
import pytest
from PIL import Image

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.prediction.models.markov_chain import (
    FIT_MAINTENANCE_FLAG, CovariateGBDTMarkov, cutoff_maintenance_flag,
)
from pavement_knowledge.prediction_v2 import DATA, ROOT, POST
from pavement_knowledge.prediction_v2.markov_v2 import (
    InflatedOrdinalAnchor, JointEvolution, SoftConstrainedMarkov, OUTPUT, PCI, V1,
    forecast_history, gaussian_anchor, states, structural_bounds,
)


@pytest.fixture(scope="module")
def training():
    d = pd.read_parquet(DATA/"asphalt_panel_v2.parquet")
    return d[d.eval_only_has_t_or_t1_maint.eq(False)]


def test_anchor_exact_mixture_and_tvd(training):
    chain = SoftConstrainedMarkov().fit(training)
    d = pd.read_parquet(DATA/"operational_2025_v2.parquet")
    p, scores = InflatedOrdinalAnchor(chain).project(d, d)
    np.testing.assert_allclose(p.sum(axis=1), 1, atol=1e-12)
    np.testing.assert_array_equal(p[:, 0], d.prob_full_score)
    np.testing.assert_allclose((p*scores).sum(axis=1), d.pci_standard_forecast, atol=1e-7, rtol=0)
    for i in range(7):
        assert (states(scores[p[:, i] > 0, i]) == i).all()
    assert .01 < np.abs(p-gaussian_anchor(d)).sum(axis=1).mean()/2 <= 1
    d = pd.read_csv(OUTPUT/"anchor_diagnostics.csv")
    for _, g in d.groupby(["window", "input_mode"]):
        assert {"GaussianAnchor", "InflatedOrdinalAnchor", "Persistence"} <= set(g.model)
        r = g.set_index("model").loc["InflatedOrdinalAnchor"]
        assert 0 < r.tvd_vs_gaussian <= 1 and r.year1_mae < r.gaussian_mae
    assert set(d.window) == {"A1", "A2", "A3", "B", "B_spatial", "2024"}
    assert d.regime_tag.eq(POST).all()


def test_held_block_calibration_and_joint_shocks(training):
    model = SoftConstrainedMarkov().fit(training)
    cal = training[training.partition == "prob"]
    step = model.step(cal, 0)
    np.testing.assert_allclose(step.sum(axis=2), 1)
    assert (step > 0).all()
    origin = states(cal.pci_standard_t)
    assert step[np.arange(len(cal)), origin, 4:].sum(axis=1).mean() == pytest.approx(model.calibration_rate)
    assert not np.allclose(model.step(cal, 4, .05), model.step(cal, 4, 0))
    shocks = JointEvolution(training).shocks
    assert np.abs(np.corrcoef(shocks.T)-np.eye(4)).max() > .01


def test_paired_windows_and_warning_calibration():
    tables = [pd.read_csv(OUTPUT/f"exp_{letter}_comparison.csv") for letter in ("a", "b", "b_retrospective")]
    for d in tables:
        for (_, _, _, agg), group in d.groupby(["window", "horizon", "indicator", "aggregation"]):
            assert "Persistence" in set(group.model) and group.n.nunique() == 1
            assert group[["mae", "rps", "warning_rate", "observed_warning_rate"]].notna().all().all()
            if agg == "macro_6":
                assert group.routes.eq(6).all()
        assert set(d.aggregation) == {"micro", "route_macro", "macro_6"}
    assert tables[0].groupby("window").horizon.max().to_dict() == {"A1":4, "A2":3, "A3":2}
    b = tables[1].query("indicator == 'pci_standard' and aggregation == 'micro'")
    assert set(b.horizon) == set(range(1, 6))
    five = b[b.horizon == 5].set_index("model")
    assert five.n.eq(4420).all()
    assert five.at["Persistence", "rps"] == pytest.approx(.07009804)
    obs = five.observed_warning_rate.iloc[0]
    assert set(five.index) == {"Persistence"}
    assert set(b[b.window == "B"].horizon) == {1, 2, 3, 4}
    assert tables[1].evaluation_design.eq("causal_origin_cutoff").all()
    learned = tables[1][tables[1].model != "Persistence"]
    assert learned.origin_year.eq(2021).all()
    assert learned.training_max_outcome_year.le(learned.origin_year).all()
    assert tables[1].query("origin_year == 2020").training_max_outcome_year.isna().all()
    assert tables[2].evaluation_design.eq("non_causal_retrospective_spatial_only").all()
    five = tables[2].query("indicator == 'pci_standard' and aggregation == 'micro' and horizon == 5").set_index("model")
    assert five.observed_warning_rate.eq(obs).all()
    old = five.at["MC-3-CalibratedGBDT", "warning_rate"]
    new = five.at["SoftConstrainedMarkov", "warning_rate"]
    assert old > 3*obs and 0 < new < 3*obs and abs(new-obs) < abs(old-obs)


def test_cleaned_targets_and_ipcw_risk_sets():
    audit = json.loads((DATA/"panel_manifest_v2.json").read_text())["audit"]
    dropped = set(audit["dropped_guangyun_segment_ids"])
    traces = pd.read_parquet(OUTPUT/"validation_predictions.parquet",
                             columns=["segment_id", "target_year", "window"])
    last = traces[traces.target_year.eq(2025)]
    assert set(last.window) == {"A1", "A2", "A3", "2024", "B", "B2020", "B_spatial"}
    assert dropped.isdisjoint(last.segment_id)
    assert traces.loc[traces.target_year.eq(2024), "segment_id"].isin(dropped).any()
    data = pd.read_csv(OUTPUT/"survival_ipcw.csv")
    totals = data.query("stratum == 'all' and scope == 'all'")
    for window, (h, baseline, retained) in {
        "A1": (4, 11742, 9201), "A2": (3, 11742, 9201), "A3": (2, 11742, 9644),
        "2024": (1, 11706, 10089), "B": (4, 11742, 9201),
        "B2020": (5, 6594, 4420), "B_spatial": (5, 6594, 4420),
    }.items():
        rows = totals[totals.window.eq(window) & totals.horizon.eq(h)]
        assert len(rows) and rows.baseline_n.eq(baseline).all() and rows.retained_n.eq(retained).all()
    assert totals.query("window == 'A3' and horizon == 1").baseline_n.eq(11742).all()
    assert totals.query("window == 'B_spatial' and horizon == 4").baseline_n.eq(9632).all()
    fixed = data.query("window == 'B2020' or (window == 'B_spatial' and scope == 'fixed_6')")
    for (_, _, _, stratum), rows in fixed.groupby(["window", "model", "method", "stratum"]):
        rows = rows.sort_values("horizon")
        assert rows.horizon.tolist() == [1, 2, 3, 4, 5]
        assert rows.baseline_n.eq({"all":6594, "pci_lt90":518, "pci_ge90":6076}[stratum]).all()
        assert rows.retained_n.is_monotonic_decreasing and rows.retention_rate.is_monotonic_decreasing
        np.testing.assert_allclose(rows.retention_rate, rows.retained_n/rows.baseline_n)
        if stratum == "all":
            assert rows.retained_n.tolist() == [5347, 5111, 4893, 4709, 4420]
            assert rows.retention_rate.iloc[-1] == pytest.approx(4420/6594)
    d = data.query("window == 'B2020' and horizon == 5 and model == 'Persistence'")
    assert d[d.stratum == "pci_lt90"].retention_rate.iloc[0] == pytest.approx(36/518)
    warning = d[d.stratum == "all"].set_index("method").observed_warning_rate
    np.testing.assert_allclose(warning.loc[["unweighted", "ipcw", "ipcw_p99"]], [.022172, .100740, .076440], atol=.000001)


def test_mc3_cleaned_training_provenance():
    panel = pd.read_parquet(DATA/"asphalt_panel_v2.parquet")
    audit = json.loads((DATA/"panel_manifest_v2.json").read_text())["audit"]
    excluded = set(audit["dropped_guangyun_source_record_ids"])
    fits = pd.read_csv(OUTPUT/"mc3_fit_support.csv", keep_default_na=False)
    assert fits.model.eq(CovariateGBDTMarkov.name).all() and fits.fitted_events.gt(0).all()
    folds = {(f"A{year-2020}", "", year) for year in (2021, 2022, 2023)}
    folds.update(("B_spatial", route, year) for route, year in panel.groupby("route_id").as_of_year.min().items())
    assert set(zip(fits.window, fits.held_out_route, fits.origin_year)) == folds
    assert len(fits) == 30
    for (window, held, year), group in fits.groupby(["window", "held_out_route", "origin_year"]):
        cutoff = 2025 if held else year
        history = panel[panel.after_eval_year.le(cutoff) & panel.route_id.ne(held)]
        flags = cutoff_maintenance_flag(history, ROOT/V1["database_path"], cutoff)
        assert excluded.isdisjoint(history.target_source_record_id)
        assert set(group.indicator) == {"pci_standard", "pqi", "sri"}
        assert group.training_rows.eq(len(history)).all() and group.training_max_outcome_year.eq(cutoff).all()
        for r in group.itertuples():
            col = "eval_only_pqi_t" if r.indicator == "pqi" else r.indicator+"_t"
            usable = ~flags & history[col].notna() & history[f"target_{r.indicator}_t1"].notna()
            sources = sorted(history.loc[usable, "target_source_record_id"])
            assert len(sources) == r.usable_rows
            assert hashlib.sha256("\n".join(sources).encode()).hexdigest() == r.target_source_ids_sha256


@pytest.mark.parametrize("window,held,year,horizon", [("A1", None, 2021, 4), ("B_spatial", "G0422_XINBO", 2020, 5)])
def test_mc3_predictions_match_independent_clean_refit(window, held, year, horizon):
    panel = pd.read_parquet(DATA/"asphalt_panel_v2.parquet")
    cutoff = 2025 if held else year
    history = panel[panel.after_eval_year.le(cutoff)]
    if held:
        history = history[history.route_id.ne(held)]
    flags = cutoff_maintenance_flag(history, ROOT/V1["database_path"], cutoff)
    model = CovariateGBDTMarkov(covariates=V1["covariates"], random_seed=V1["random_seed"])
    model.fit(history.assign(**{FIT_MAINTENANCE_FLAG:flags}), "pci_standard", PCI)
    filters = [("model", "=", model.name), ("window", "=", window), ("indicator", "=", "pci_standard"),
               ("horizon", "=", horizon)]
    if held:
        filters.append(("route_id", "=", held))
    saved = pd.read_parquet(OUTPUT/"validation_predictions.parquet", filters=filters)
    assert len(saved) and saved.as_of_year.eq(year).all() and saved.training_max_outcome_year.eq(cutoff).all()
    base = panel.loc[saved.panel_row_id]
    assert np.array_equal(base.segment_id, saved.segment_id)
    mass = model.propagate(base, [horizon])[horizon]
    np.testing.assert_allclose(saved[[f"state_{i}_prob" for i in range(PCI.n_states)]], mass, atol=1e-12)
    np.testing.assert_allclose(saved.expected, mass @ model.state_means_, atol=1e-12)


def test_envelope_and_jtg_paths():
    summary = pd.read_csv(OUTPUT/"planning_envelope.csv")
    assert set(summary.scenario) == {"baseline", "low", "medium", "high"}
    assert sorted(summary.traffic_growth.unique()) == V1["traffic_growth_scenarios"]
    assert summary.units.eq(14090).all() and summary.cold_start_unit.eq(3038).all()
    audit = json.loads((DATA/"panel_manifest_v2.json").read_text())["audit"]
    units = pd.read_parquet(OUTPUT/"planning_units.parquet", columns=["segment_id", "scenario", "model", "target_year"])
    assert len(units) == 14090*4*4*5 == 1127200 and not units.duplicated().any()
    assert set(audit["dropped_guangyun_segment_ids"]).isdisjoint(units.segment_id)
    assert set(units.segment_id) == set(pd.read_parquet(DATA/"operational_2025_v2.parquet", columns=["segment_id"]).segment_id)
    assert units.groupby(["model", "scenario", "target_year"]).size().eq(14090).all()
    for _, g in summary.groupby(["scenario", "target_year"]):
        assert {"Persistence", "SoftConstrainedMarkov", "InflatedOrdinalAnchor"} <= set(g.model)
    d = pd.read_parquet(OUTPUT/"planning_units.parquet", filters=[("scenario", "=", "medium"),
                        ("model", "=", "InflatedOrdinalAnchor")])
    assert len(d) == 14090*5 and not d.duplicated(["segment_id", "target_year"]).any()
    assert d.advisory_only.all() and d.knowledge_kind.eq("model_prediction").all()
    assert d.age_extrapolation.any() and d.traffic_extrapolation.any()
    assert d.cold_start_unit.eq(d.segment_id.str.match("S6_HEHUIGUAN_(UP_C|DOWN_D)_")).all()
    f = d[d.input_mode == "full_5"]
    np.testing.assert_allclose(f.pqi, .35*f.pci_standard+.30*f.rqi+.15*f.rdi+.10*f.pbi+.10*f.sri)
    a = d[d.input_mode == "pci_fallback"]
    assert a[["rqi", "rdi", "pbi", "sri", "pqi", "prob_pqi_lt90"]].isna().all().all()
    assert a.pqi_risk_status.eq("unavailable_pci_only").all()
    assert (a.pqi_lt90_lower_bound <= a.pqi_lt90_upper_bound).all()
    lo, hi = structural_bounds(np.array([[100., 70.]]), np.array([[.7, .3]]))
    assert lo[0] == .3 and hi[0] == 1


def test_manifest_and_figures():
    manifest = json.loads((OUTPUT/"manifest.json").read_text())
    assert "data/prediction_v2/asphalt_panel_v2.parquet" in manifest["inputs_sha256"]
    assert not any(name.startswith(V1["output_dir"]+"/") for name in manifest["inputs_sha256"])
    for name, digest in manifest["inputs_sha256"].items():
        assert sha256(ROOT/name) == digest
    for name, digest in manifest["outputs_sha256"].items():
        assert sha256(OUTPUT/name) == digest
    for name in ["warning_calibration", "warning_calibration_retrospective", "planning_envelope"]:
        with Image.open(OUTPUT/(name+".png")) as img:
            assert min(img.info["dpi"]) >= 599.9
    guard = verify_all_protected_manifests(ROOT)
    assert len(guard["manifests"]) == 9 and guard["all_intact"]
    assert all(not d["drift"] for d in guard["manifests"].values())
    benchmark = ROOT/"data/benchmark/knowledge_v3_unexposed/manifest.json"
    assert sha256(benchmark) == "f31397628c58f8e3a9b160ad1ab2b909b86f9bf4e3557a2a50cd2c8939970f8b"
    seal = json.loads(benchmark.read_text())
    for name, digest in (seal["inputs_sha256"] | seal["outputs_sha256"]).items():
        assert sha256(ROOT/name) == digest


def test_causal_loro_never_fits_on_future_or_held_route(monkeypatch):
    from scripts.prediction_v2 import run_markov_5yr_v2 as run

    panel = pd.read_parquet(DATA/"asphalt_panel_v2.parquet")
    held = "G0422_XINBO"
    assert forecast_history(panel, 2020, held).empty
    history = forecast_history(panel, 2021, held)
    assert history.after_eval_year.eq(2021).all() and history.route_id.ne(held).all()
    calls = set()

    def record_fit(training, fold, matrices, year, design):
        assert not training.empty and training.after_eval_year.le(year).all()
        assert training.route_id.ne(held).all() and year == 2021 and design == run.CAUSAL
        calls.add("chain_and_joint")
        return None, None

    def record_priors(rows, donors, cases, route):
        assert donors.after_eval_year.le(2021).all() and donors.route_id.ne(held).all()
        assert cases[["after_eval_year", "evidence_year", "max_child_after_eval_year"]].le(2021).all().all()
        assert cases.route_id.ne(held).all() and route == held and rows.route_id.eq(held).any()
        calls.add("priors")
        return pd.DataFrame({"k2c_pci_delta": 123.}, index=rows.index)

    def record_anchors(base, train, archived, route):
        assert train.after_eval_year.le(2021).all() and train.route_id.ne(held).all()
        assert base.k2c_pci_delta.eq(123).all() and train.k2c_pci_delta.eq(123).all()
        calls.add("anchors")

    monkeypatch.setattr(run, "fit_chain", record_fit)
    monkeypatch.setattr(run, "add_priors", record_priors)
    monkeypatch.setattr(run, "anchors", record_anchors)
    monkeypatch.setattr(run, "rollout", lambda *args: ())
    audit = []
    for year, window in [(2020, "B2020"), (2021, "B")]:
        list(run.evaluate_fold(panel, None, year, held, window, [], audit, []))
        if year == 2020:
            assert not calls and audit[0]["learning_status"] == run.NO_HISTORY
    assert calls == {"chain_and_joint", "priors", "anchors"}
    folds = pd.read_csv(OUTPUT/"fold_availability.csv")
    zero = folds[folds.window == "B2020"]
    assert len(zero) == 6 and zero.training_rows.eq(0).all() and zero.learning_status.eq(run.NO_HISTORY).all()
    assert folds[folds.window == "B"].held_out_route.nunique() == 7
    for d in (folds, pd.read_csv(OUTPUT/"transition_support.csv")):
        causal = d[(d.evaluation_design == run.CAUSAL) & d.training_max_outcome_year.notna()]
        assert (causal.training_max_outcome_year <= causal.origin_year).all()
