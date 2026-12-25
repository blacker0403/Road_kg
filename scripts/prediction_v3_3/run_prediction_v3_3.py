"""Build the isolated annual, natural-decay and model-selection publications."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import LOCK, mainline_lock
from pavement_knowledge.prediction_v3_1 import INDICES, PCI, SUBINDICES, require_history
from pavement_knowledge.prediction_v3_1.integrity import hashes, write_json
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import risk_roster
from pavement_knowledge.prediction_v3_1.panel_adapter import feature_columns
from pavement_knowledge.prediction_v3_3 import CFG, CONFIG, META, ROOT
from pavement_knowledge.prediction_v3_3 import annual_model_v3_3 as annual
from pavement_knowledge.prediction_v3_3 import appendix_c_benchmark as appendix
from pavement_knowledge.prediction_v3_3 import mechanistic_decay as mech
from pavement_knowledge.prediction_v3_3 import model_selector as policy
from pavement_knowledge.prediction_v3_3 import regime_copula as joint
from pavement_knowledge.prediction_v3_3.feature_enrichment import load_operational, load_panel

OUT = ROOT/"results/research/prediction_v3_3"
INDEX = ROOT/"docs/prediction_v3_3_architecture_index.md"
CUTOFF = CFG["locked_origin"]
ORIGIN = CFG["operational_origin"]


P1_NAMES = ("ablation.csv loro.csv comparison.csv pred_s3_metrics.csv engineering.json cement.json "
            "operational_2025.parquet backtest.parquet pred_s3_aligned.parquet").split()
MECH_NAMES = ["mechanistic_"+n for n in ("envelope.parquet", "summary.csv", "2030.csv", "shrinkage.csv",
                                         "ipcw.csv", "coefficients.json")]
COPULA_NAMES = ["copula_"+n for n in ("scores.parquet", "summary.csv", "bootstrap.csv", "fit.json")]
STAGE_FILES = {"p1": P1_NAMES, "p2": [*MECH_NAMES, "appendix_summary.csv", "appendix_summary.json", *COPULA_NAMES]}


def _stage_sources(stage):
    """Only the upstream experiment dependencies, independent of P3 routing and presentation."""
    package = ROOT/"src/pavement_knowledge"
    modules = {
        "core": "forecast_primitives panel_builder io hashing rules_eval",
        "knowledge_v4_1": "__init__ network_adapter combinatorial_voi",
        "knowledge_v4_2": "__init__ holistic_view empirical_voi",
        "prediction_v3_1": ("__init__ integrity panel_adapter three_state_tail_model clustered_nex_cqr "
                            "copula_joint_pqi evaluation_v3_1"),
        "prediction_v3_3": "__init__ feature_enrichment engineering_metrics annual_model_v3_3",
        "thesis_evaluation_v3": "ablation_stats",
    }
    configs = [CONFIG, ROOT/"configs/prediction_v3_1/pred_v3_1.yaml", ROOT/"configs/prediction_v3_1/forecast_primitives.yaml",
               ROOT/"configs/knowledge_v4_1/knowledge_v4_1.yaml", ROOT/"configs/knowledge_v4_2/knowledge_v4_2.yaml",
               ROOT/"pyproject.toml", ROOT/"uv.lock"]
    inputs = [ROOT/"databases/pavement_knowledge.duckdb", ROOT/"data/prediction_v2/asphalt_panel_v2.parquet",
              ROOT/"data/prediction_v2/operational_2025_v2.parquet"]
    if stage == "p1":
        inputs.extend([annual.PRED_S3_PATH, ROOT/"archive/legacy_data/prediction/asphalt_panel_v1.parquet",
                       ROOT/"results/research/prediction_v3_1/predictions.parquet"])
    else:
        modules["prediction_v3_3"] += " mechanistic_decay appendix_c_benchmark regime_copula"
        modules["prediction_v3_1"] += " markov_ipcw_sensitivity"
        modules["prediction_v3_2"] = "__init__ evidence"
        modules["agent_v5/portfolio_v2"] = "decay"
        configs.append(ROOT/"configs/prediction_v3_2/stage1.yaml")
        inputs.extend([ROOT/mech.V1["trajectories_path"], ROOT/"data/prediction_v3_2/forward_predictions.parquet"])
    code = [package/folder/(name+".py") for folder, names in modules.items() for name in names.split()]
    return dict(stage=stage, code_sha256=hashes(code), config_sha256=hashes(configs), inputs_sha256=hashes(inputs))


def _recompute(stage, folder):
    """Build once in isolation, using the standalone modules' original serialization."""
    def save(name, value):
        path = folder/name
        if path.suffix == ".json":
            write_json(path, value)
        elif path.suffix == ".parquet":
            value.to_parquet(path, compression="zstd", index=False)
        else:
            value.to_csv(path, index=False)

    if stage == "p1":
        results = annual.run_p1()
        for name in P1_NAMES:
            save(name, results[Path(name).stem])
    else:
        for name, value in zip(MECH_NAMES, mech.run_mechanistic(), strict=True):
            save(name, value)
        appendix.save_benchmark(folder)
        for name, value in zip(COPULA_NAMES, joint.run_copula_benchmark(), strict=True):
            save(name, value)


def _evidence():
    """A missing receipt requires a clean replay. Never bless existing files by hashing them alone."""
    files = []
    for stage, names in STAGE_FILES.items():
        folder = OUT/stage
        folder.mkdir(parents=True, exist_ok=True)
        receipt = folder/"provenance.json"
        paths = [folder/name for name in names]
        sources = _stage_sources(stage)
        error = f"{stage} provenance mismatch. Recompute cleanly in an isolated directory"
        if any(p.is_symlink() for p in [receipt, *paths]):
            raise ValueError(error)
        present = [p for p in paths if p.is_file()]
        if present and len(present) != len(paths):
            raise ValueError(f"{error} (incomplete cache)")
        existing = {p.name: sha256(p) for p in present}
        if receipt.exists():
            expected = json.loads(receipt.read_text(encoding="utf-8"))
            if not present or expected != dict(**sources, outputs_sha256=existing):
                raise ValueError(error)
            print(f"{stage} provenance verified, {len(paths)} files", flush=True)
        else:
            print(f"{stage} clean recomputation in isolation", flush=True)
            with TemporaryDirectory(dir=OUT, prefix=".replay-") as tmp:
                fresh = Path(tmp)
                _recompute(stage, fresh)
                outputs = {name: sha256(fresh/name) for name in names}
                if sources != _stage_sources(stage) or (present and outputs != existing):
                    raise ValueError(error)
                if not present:
                    for path in paths:
                        (fresh/path.name).replace(path)
                write_json(fresh/receipt.name, dict(**sources, outputs_sha256=outputs))
                (fresh/receipt.name).replace(receipt)
            print(f"{stage} {len(outputs)} files, matched prior cache={bool(present)}", flush=True)
        files.extend([receipt, *paths])
    return files


def _coherent_joint(frame):
    """Project only the operational union probability onto its calibrated subset bound."""
    full = frame.input_mode.eq("full_5")
    raw, pci = frame.joint_any_exceed_prob_raw, frame.prob_lt_threshold
    if (not pci.between(0, 1).fillna(False).all() or not raw[full].between(0, 1).fillna(False).all()
            or raw[~full].notna().any()):
        raise ValueError("Invalid joint or marginal probability support")
    return np.maximum(raw, pci).where(full)


def _annual(history, query):
    """Use P1's calibrated heads and the P2 global Gaussian rank ordering for the joint event."""
    fit = annual.fit_annual_model(history)
    frame = fit.predict(query)
    previous = pd.read_parquet(OUT/"p1/operational_2025.parquet").set_index("panel_row_id", drop=False)
    pd.testing.assert_frame_equal(frame, previous.loc[frame.index], check_exact=False, atol=1e-10, rtol=1e-10)
    # P1 and P2 estimate the same global correlation on the same complete prob blocks.
    evidence = json.loads((OUT/"p2/copula_fit.json").read_text())
    copula = joint.RegimeCopula()
    if (evidence["cutoff"] != CUTOFF or evidence["matrix_order"] != list(SUBINDICES)
            or evidence["antithetic_draws"] != copula.samples or evidence["seed"] != copula.seed
            or evidence["thresholds"]["joint"] != list(joint.THRESHOLDS["joint"])
            or not np.allclose(evidence["correlations"]["global"]["correlation"], fit.copula.corr)):
        raise ValueError("Annual margins and P2 copula calibration differ")
    copula.corr = {"global": fit.copula.corr}
    order = copula.ranks("global_gaussian", "unknown")
    grid = (np.arange(copula.samples)+.5)/copula.samples
    full = query.loc[query.input_mode.eq("full_5"), feature_columns(query)]
    _, margins = fit.model.predict_marginals(full)
    outside = ~joint._events({i: full[i+"_t"].to_numpy(float) for i in joint.ACTIVE})["window"]
    risk = np.empty((len(full), 2))
    for start in range(0, len(full), 128):
        idx = np.arange(start, min(start+128, len(full)))
        draws = {i: margins[i].draws(idx, grid)[:, order[:, j]]
                 for j, i in enumerate(SUBINDICES) if i in joint.ACTIVE}
        events = joint._events(draws)
        risk[idx] = np.column_stack([events[key].mean(1) for key in ("joint", "window")])
    risk[~outside, 1] = np.nan
    frame = frame.rename(columns={"model": "annual_arm"}).assign(
        model=policy.ANNUAL, horizon=1,
        joint_copula=np.where(query.input_mode.eq("full_5"), "global_gaussian", "unavailable_pci_only"))
    frame.loc[full.index, ["joint_any_exceed_prob_raw", "window_entry_prob"]] = risk
    frame = pd.concat([frame, _coherent_joint(frame).rename("joint_any_exceed_prob")], axis=1)
    return frame.reset_index(drop=True)


def _natural(history, query):
    """Recalibrate C.2.5-1 on through-2024 observations, never the 2025 outcomes."""
    require_history(history, CUTOFF)
    steps = np.arange(1, 6)
    paths, fitted = appendix._curve_paths(history, risk_roster(history, CUTOFF), query, steps)
    keys = ["panel_row_id", "segment_id", "route_id", "as_of_year", "input_mode"]
    age = query[keys].reset_index(drop=True).merge(pd.DataFrame(dict(horizon=steps)), how="cross")
    age = age.assign(model=policy.AGE, target_year=age.as_of_year+age.horizon,
                     scenario="baseline", trained_through=CUTOFF, **META)
    for i, values in paths[policy.AGE].items():
        age[i] = values.ravel()
    mechanism = pd.read_parquet(OUT/"p2/mechanistic_envelope.parquet")
    for i in INDICES:
        mechanism[i] = mechanism[i+"_"+mech.PRIMARY]
    multi = pd.concat([age, mechanism], ignore_index=True)
    # Validate completeness before publishing. Each domain model retains its own first year.
    if (not multi.trained_through.eq(CUTOFF).all() or not multi.as_of_year.eq(ORIGIN).all()
            or not multi.target_year.eq(ORIGIN+multi.horizon).all()
            or not multi.horizon.between(1, 5).all()
            or multi.duplicated(["segment_id", "model", "scenario", "horizon"]).any()
            or set(mechanism.scenario) != set(mech.GROWTH) or not mechanism.model.eq(policy.MECHANISTIC).all()
            or any(not multi[k].eq(v).fillna(False).all() for k, v in META.items())):
        raise ValueError("Invalid five-year model identities, years or advisory metadata")
    for _, block in multi.groupby(["model", "scenario", "horizon"]):
        base = query.loc[block.panel_row_id, keys].reset_index(drop=True)
        if len(block) != len(query) or not base.equals(block[keys].reset_index(drop=True)):
            raise ValueError("Inconsistent operational identity")
    mask = multi.input_mode.eq("full_5")
    if len(multi) != len(query)*5*(1+len(mech.GROWTH)):
        raise ValueError("Incomplete scenario grid")
    for i in INDICES:
        valid = mask | (i == PCI)
        if not multi.loc[valid, i].between(0, 100).all() or multi.loc[~valid, i].notna().any():
            raise ValueError("Inconsistent five-year score availability")
    order = multi.sort_values("horizon")
    diff = order.groupby(["model", "scenario", "segment_id"])[list(INDICES)].diff()
    first = multi[multi.horizon.eq(1)]
    x = query.loc[first.panel_row_id, [i+"_t" for i in INDICES]].to_numpy(float)
    if (diff > 1e-9).any().any() or (first[list(INDICES)].to_numpy()-x > 1e-9).any():
        raise ValueError("Natural path increased")
    params = {i: {k: f[k] for k in ("n", "min_age", "max_age", "modified_s_age")} for i, f in fitted.items()}
    return multi, dict(trained_through=CUTOFF, model=policy.AGE, parameters=params, **META)


def build_operational(stage):
    panel = load_panel()
    history = panel.loc[panel.after_eval_year.le(CUTOFF)]
    query = load_operational()
    if (query.input_mode.value_counts().to_dict() != {"full_5": 8634, "pci_fallback": 5456}
            or not query.segment_id.is_unique or not query.as_of_year.eq(ORIGIN).all()):
        raise ValueError("Unexpected operational population")
    print("Annual fit and joint risk", flush=True)
    one = _annual(history, query)
    full = one[one.input_mode.eq("full_5")]
    correction = full.joint_any_exceed_prob - full.joint_any_exceed_prob_raw
    violations = int((full.joint_any_exceed_prob < full.prob_lt_threshold - 1e-12).sum())
    if violations or not full.joint_any_exceed_prob.between(0, 1).all():
        raise ValueError("Incoherent operational joint risk")
    print("Age-anchored curves and IPCW paths", flush=True)
    multi, params = _natural(history, query)
    audit = policy.year1_coupling_audit(one, multi)
    audit.to_csv(stage/"year1_coupling_audit.csv", index=False)
    write_json(stage/"operational_age_fit.json", params)
    for frame, filename in [(one, policy.ANNUAL_FILE), (multi, policy.MULTI_FILE)]:
        frame.to_parquet(stage/filename, index=False, compression="zstd")
    return dict(annual_rows=len(one), joint_n=int(one.joint_any_exceed_prob.count()),
                joint_adjusted_n=int(correction.gt(0).sum()), joint_max_adjustment=float(correction.max()),
                joint_subset_violations=violations,
                full_5=int(one.input_mode.eq("full_5").sum()), pci_fallback=int(one.input_mode.eq("pci_fallback").sum()),
                multi_index_rows=len(multi), year1_audit_rows=len(audit), horizon_years=[1, 2, 3, 4, 5])


def _tables(stage, counts, matrix):
    """Technical tables only. Preserve the cohort and estimand of each column."""
    ladder = pd.read_csv(OUT/"p1/ablation.csv")
    loro = pd.read_csv(OUT/"p1/loro.csv").groupby("model")[["q50_mae", "mean_rmse"]].mean()
    ladder = ladder.merge(loro.add_prefix("loro_macro_"), left_on="model", right_index=True, validate="1:1")
    ladder.to_csv(stage/"annual_ablation_and_loro.csv", index=False)
    scores = pd.read_csv(OUT/"p2/appendix_summary.csv")
    grouped = scores.groupby(["model", "scenario", "indicator", "horizon"], as_index=False)
    horizons = grouped.agg(windows=("as_of_year", "size"), endpoints=("n", "sum"),
                           mae=("mae", "mean"), rmse=("rmse", "mean"), bias=("bias", "mean"),
                           rises=("monotonic_violations", "sum"))
    horizons.to_csv(stage/"horizon_backtest.csv", index=False)
    copula = pd.read_csv(OUT/"p2/copula_summary.csv")
    engineering = json.loads((OUT/"p1/engineering.json").read_text())
    capture = pd.DataFrame([dict(head=head, fraction=float(f), **stat)
                            for head in ("deterioration", "deterioration_expected_drop")
                            for f, stat in engineering[head].items()])
    capture.to_csv(stage/"engineering_capture.csv", index=False)
    selected = pd.DataFrame(matrix["rules"]).drop_duplicates("selected_model")
    report = []

    def table(data):
        def fmt(v):
            return f"{v:.6f}" if isinstance(v, float) else str(v)
        report.extend(["| " + " | ".join(data.columns) + " |", "|" + "---|"*len(data.columns)])
        report.extend("| " + " | ".join(map(fmt, row)) + " |" for row in data.itertuples(index=False, name=None))
        report.append("")

    table(pd.DataFrame([dict(version="v3_3", as_of_year=ORIGIN, trained_through=CUTOFF,
                             **{k: v for k, v in counts.items() if k != "horizon_years"}, **META)]))
    table(selected[["selected_model", "normative_basis", "research_reference_basis",
                    "normative_review_status"]].fillna("—"))
    table(ladder)
    table(pd.read_csv(OUT/"p1/comparison.csv")[["version", "stratum", "n", "coverage", "width", "winkler",
                                               "zero_probability_misses", "brier", "log_loss", "ece"]])
    table(pd.read_csv(OUT/"p1/pred_s3_metrics.csv")[["model", "n", "q50_mae", "mean_kind", "mean_rmse"]])
    table(pd.read_csv(OUT/"p2/mechanistic_shrinkage.csv").query("trained_through == @CUTOFF"))
    table(pd.read_csv(OUT/"p2/mechanistic_summary.csv").query("horizon == 5")[
        ["scenario", "indicator", "n", "target_year", "rises", "stabilized_ipcw", "mean_band_min", "mean_band_max"]])
    table(scores[scores.indicator.isin([PCI, "pqi"])].groupby(["model", "scenario", "indicator"], as_index=False)
          .agg(windows=("mae", "size"), macro_mae=("mae", "mean"), macro_rmse=("rmse", "mean"),
               macro_bias=("bias", "mean"), rises=("monotonic_violations", "sum")))
    table(copula[["family", "stratum", "n", "pqi_crps", "pqi_coverage", "pqi_width", "pqi_winkler",
                  "joint_brier", "joint_log_loss", "joint_ece", "window_n", "window_brier"]])
    table(capture)
    table(pd.DataFrame([dict(qwk=engineering["grades"]["quadratic_weighted_kappa"],
                             **{k: engineering["window_entry"][k] for k in ("threshold_source", "n", "f1", "recall")})]))
    table(pd.read_csv(stage/"year1_coupling_audit.csv")[["model", "indicator", "stratum", "n", "annual_mean",
          "natural_mean", "mean_gap", "mean_absolute_gap", "rms_gap", "within_annual_cqr"]])
    (stage/"prediction_v3_3_report.md").write_text("\n".join(report), encoding="utf-8")


def run():
    for path in (OUT, policy.DATA, OUT/"p1", OUT/"p2", OUT/"figures"):
        if path.resolve() != path:
            raise ValueError("Prediction outputs must stay in their versioned directories")
    OUT.mkdir(parents=True, exist_ok=True)
    policy.DATA.mkdir(parents=True, exist_ok=True)
    mainline_lock(ROOT)
    if len(INDEX.read_text(encoding="utf-8").splitlines()) > 120:
        raise ValueError("Architecture index exceeds 120 lines")
    inputs = [ROOT/LOCK, ROOT/"databases/pavement_knowledge.duckdb",
              ROOT/"data/prediction_v2/asphalt_panel_v2.parquet", ROOT/"data/prediction_v2/operational_2025_v2.parquet",
              ROOT/"data/prediction_v3_2/forward_predictions.parquet", ROOT/"results/research/prediction_v3_1/predictions.parquet",
              annual.PRED_S3_PATH, annual.PRED_S3_PATH.with_name("loro_route_generalization.csv"),
              ROOT/"archive/legacy_data/prediction/asphalt_panel_v1.parquet", *_evidence()]
    package = ROOT/"src/pavement_knowledge"
    code = [CONFIG, Path(__file__).resolve(), INDEX, *(package/"prediction_v3_3").glob("*.py"),
            *(package/"agent_v6"/f"{module}.py" for module in ("domain_adapter", "transport", "schemas", "verifiers")),
            *(ROOT/"tests/prediction_v3_3").glob("*.py")]
    before, code_sha = hashes(inputs), hashes(code)
    matrix = policy.model_selection_matrix(OUT)
    with TemporaryDirectory(dir=OUT, prefix=".build-") as tmp:
        stage = Path(tmp)
        for name in ("p1", "p2"):
            (stage/name).symlink_to(OUT/name, target_is_directory=True)
        write_json(stage/"model_selection_matrix.json", matrix)
        counts = build_operational(stage)
        _tables(stage, counts, matrix)
        print("Rendering and validating four figure pairs", flush=True)
        os.environ.setdefault("MPLCONFIGDIR", str(stage/".mpl"))
        from pavement_knowledge.prediction_v3_3.figures_v3_3 import build_figures
        figures = build_figures(stage)
        write_json(stage/"figure_validation.json", figures)
        if before != hashes(inputs) or code_sha != hashes(code):
            raise RuntimeError("Input or code changed during calculation")
        outputs = []
        for file in [*stage.glob("*.*"), *(stage/"figures").glob("*.*")]:
            if file.is_file():
                target = (policy.DATA if file.suffix == ".parquet" else OUT) / file.relative_to(stage)
                target.parent.mkdir(parents=True, exist_ok=True)
                file.replace(target)
                outputs.append(target)
        manifest = dict(version="prediction_v3_3", stage="P3", seed=CFG["seed"], **META, **counts,
                        trained_through=CUTOFF, as_of_year=ORIGIN, evaluation=CFG["regime"],
                        inputs_sha256=before, code_sha256=code_sha, outputs_sha256=hashes(outputs),
                        mainline_lock=LOCK, registered_mainline_release=LOCK.endswith("mainline_prediction_v3_3_sha256.json"),
                        figures=figures, external_calls=0, before_after_sha256_match=True,
                        availability="annual_cutoff_only_actual_release_time_unknown",
                        growth_kind="research_prior_or_scenario", joint_thresholds=joint.THRESHOLDS["joint"],
                        joint_adjustment=policy.JOINT_ADJUSTMENT,
                        joint_indicator_order=joint.ACTIVE, service_age_support="operational_age_fit.json")
        write_json(stage/"manifest.json", manifest)
        (stage/"manifest.json").replace(OUT/"manifest.json")
    return manifest


if __name__ == "__main__":
    publication = run()
    print(f"P3 complete, {len(publication['outputs_sha256'])} files + manifest, "
          f"registered_mainline_release={publication['registered_mainline_release']}")
