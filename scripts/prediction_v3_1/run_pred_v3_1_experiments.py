"""Phase B replay. Freeze predictions before the separate outcome-facing evaluation."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"src"))

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.staging import parse_replay_args
from pavement_knowledge.core.forecast_primitives import RiskWarningModel
from pavement_knowledge.prediction_v3_1 import CFG, DATA_V2, META, OUT_V3, ROOT, SUBINDICES
from pavement_knowledge.prediction_v3_1.clustered_nex_cqr import ClusteredNexCQR
from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import acceptance, compare_to_release, report
from pavement_knowledge.prediction_v3_1.forecast import fit_forecaster, synthetic_validation
from pavement_knowledge.prediction_v3_1.integrity import Artifacts, code_hashes, protect, write_json
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import METHODS, forecast_envelope, risk_roster
from pavement_knowledge.prediction_v3_1.ood_route_gate import donor_priors, run_loro
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter, split_history

PANEL = DATA_V2/"asphalt_panel_v2.parquet"
OPERATIONAL = DATA_V2/"operational_features_2025.parquet"
OLD_OP = ROOT/"archive/legacy_data/prediction_v3/operational_2025_v3.parquet"
KEYS = ["segment_id", "route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
        "source_record_id", "spatial_block_id", "input_mode", "as_of_year", "pci_standard_t"]
INPUTS = [*KEYS, "panel_row_id", "tau_crit", "highway_grade", "pavement_type"]


def contract(operational):
    """Check the legacy identity contract without consuming old operational predictions."""
    expected = pq.read_schema(OLD_OP).names
    if set(expected)-set(operational):
        raise ValueError(f"Missing v3 contract fields: {set(expected)-set(operational)}")
    original = pd.read_parquet(OLD_OP, columns=KEYS)
    pd.testing.assert_frame_equal(original, operational[KEYS].reset_index(drop=True), check_dtype=False)
    if not operational.segment_id.is_unique or not operational.target_year.eq(operational.as_of_year+1).all():
        raise ValueError("Invalid operational identities or target year")
    fall = operational.input_mode.eq("pci_fallback")
    numeric = operational.filter(regex="^pqi_(q[0-9]+|prob_.*|.*forecast|conformal_(lo|hi))$")
    if numeric[fall].notna().any().any() or numeric[~fall].isna().any().any():
        raise ValueError("Invalid PQI availability")
    return operational[expected+[c for c in operational if c not in expected]]


def prepare(artifacts):
    cutoff, origin = CFG["locked_origin"], CFG["operational_origin"]
    adapter = PanelForecastAdapter()
    history = adapter.adapt(PANEL, cutoff=cutoff)
    query = adapter.adapt(PANEL, origin=cutoff)
    op = adapter.adapt(OPERATIONAL, origin=origin)
    cases = pd.read_parquet(DATA_V2/"p6_registry.parquet", filters=[
        (c, "<=", cutoff) for c in ("after_eval_year", "evidence_year", "max_child_after_eval_year")])
    print("Fitting historical folds through", cutoff, flush=True)
    bundle, partitions, branches, rolling = fit_forecaster(history, cutoff=cutoff)
    control = ClusteredNexCQR().fit(bundle.cqr.history.drop(columns="network_units"), cutoff=cutoff)
    for name, table in [("partitions", partitions), ("branches", branches), ("rolling_validation", rolling),
                        ("aci_history", pd.DataFrame(control.tracking+bundle.cqr.tracking))]:
        artifacts.table(name, table)
    artifacts.table("forward_calibration_scores", bundle.cqr.history, parquet=True)
    fit, prob, _ = split_history(history, cutoff)
    # Retain the four legacy direct classifier fields. Rebuild the snapshot's
    # reference priors so even this auxiliary classifier cannot use locked donors.
    direct = RiskWarningModel().fit(fit, prob)
    op = donor_priors(history, op, cases, cutoff=cutoff)
    ensembles = {}
    for rows, operational in [(query, False), (op, True)]:
        print("Forecasting", len(rows), "units at", int(rows.as_of_year.iloc[0]), flush=True)
        pred, pqis = bundle.predict(rows, compare=not operational, ensembles=None if operational else ensembles)
        risk = direct.predict(rows)
        risk = risk[["prob_pci_standard_lt90", "pci_standard_risk_threshold", "prob_pqi_lt90", "pqi_risk_threshold"]]
        frame = rows[INPUTS].join(pred).join(risk).assign(
            regime_tag="operational_forecast" if operational else "exploratory_post_unsealing")
        if operational:
            frame = contract(frame)
            artifacts.table("operational_2025_v3_1", frame, data=True, parquet=True)
            group = frame.groupby(["route_id", "input_mode"], as_index=False).agg(
                units=("segment_id", "size"), route_mode_hist_support=("route_mode_hist_support", "first"),
                ood_distance=("ood_distance", "first"), energy_distance=("energy_distance", "first"),
                ood_warning_level=("ood_warning_level", "first"), widen=("ood_widen_factor", "first"))
            artifacts.table("operational_ood", group)
        else:
            # Retain the original equal-block controller as a frozen comparator.
            previous = control.predict(rows, pred, widen=pred.ood_widen_factor)
            for side in ("lo", "hi"):
                frame["pci_equal_block_"+side] = previous["pci_standard_conformal_"+side]
            artifacts.table("predictions", frame, parquet=True)
            alternatives = pd.concat([p.assign(panel_row_id=p.index, family=k) for k, p in pqis.items()])
            artifacts.table("pqi_copulas", alternatives, parquet=True)
    print("Propagating censoring treatments", flush=True)
    roster = risk_roster(history, cutoff)
    envelope, summary = forecast_envelope(roster, op, cutoff=cutoff)
    artifacts.table("5yr_ipcw_envelope_v2_1", envelope, data=True, parquet=True)
    artifacts.table("markov_ipcw_sensitivity", summary)
    old = risk_roster(history, cutoff, censor_patches=False)
    _, replay = forecast_envelope(old, op, cutoff=cutoff, natural=False)
    artifacts.table("unconstrained_replay", replay)
    for method in METHODS:
        ordered = envelope.pivot(index=["segment_id", "horizon"], columns="scenario", values="pci_"+method)
        if (np.diff(ordered[["baseline", "medium", "high"]], axis=1) > 1e-9).any():
            raise ArithmeticError("Traffic scenario ordering failed")
    write_json(artifacts.out/"generalizability_external_panel.json", synthetic_validation(frozen=bundle))
    print("Nested leave-one-route-out; no outcome columns in outer queries", flush=True)
    outer, oof, gate = run_loro(history, query, cases, cutoff=cutoff)
    artifacts.table("donor_gate", gate)
    artifacts.table("donor_oof", oof, parquet=True)
    artifacts.table("loro_predictions", outer.assign(panel_row_id=outer.index), parquet=True)
    calibration = [dict(event=label, mode=mode, slope=coef[0], intercept=coef[1], prior=prior,
                        prior_weight=bundle.model.mixing.get((label, mode), 0.))
                   for (label, mode), (coef, prior) in bundle.model.maps.items()]
    lock = dict(fallback_route_priors=bundle.model.fallback_priors, cutoff=cutoff, operational_origin=origin, latest_label=int(history.after_eval_year.max()),
                training_rows=len(history), evaluation_rows=len(query), model="ThreeState-K1-POT",
                config=CFG, probability_maps=calibration, copula=CFG["copula"]["primary"],
                samples=CFG["copula"]["samples"], pit_rows=bundle.copula.n,
                correlation_order=SUBINDICES, copula_correlation=bundle.copula.corr.tolist(),
                ensemble_sha256={k: hashlib.sha256(v).hexdigest() for k, v in ensembles.items()},
                ledoit_wolf_shrinkage=bundle.copula.shrinkage, alpha=bundle.cqr.alpha,
                ood_thresholds=bundle.ood.thresholds.tolist(), bootstrap_resamples=CFG["bootstrap_resamples"],
                code_sha256=code_hashes(), pre_score_sha256=artifacts.outputs(), **META)
    write_json(artifacts.out/"selection_lock.json", lock)
    print("Frozen label-free forecasts", sha256(artifacts.out/"selection_lock.json"), flush=True)
    return ensembles


def evaluate(artifacts, protected, ensembles):
    out = artifacts.out
    lock = json.loads((out/"selection_lock.json").read_text())
    if code_hashes() != lock["code_sha256"] or lock["latest_label"] > lock["cutoff"]:
        raise RuntimeError("Frozen model or code changed")
    if {k: hashlib.sha256(v).hexdigest() for k, v in ensembles.items()} != lock["ensemble_sha256"]:
        raise RuntimeError("Frozen PQI ensemble changed")
    for k, digest in lock["pre_score_sha256"].items():
        if sha256(artifacts.root/k) != digest:
            raise RuntimeError("Pre-score file changed: "+k)
    print("Scoring frozen outputs against the archived evaluation window", flush=True)
    year = lock["cutoff"]
    rows = pd.read_parquet(out/"predictions.parquet").set_index("panel_row_id")
    labels = ["target_"+i+"_t1" for i in (*SUBINDICES, "pqi")]
    truth = pd.read_parquet(PANEL, filters=[("as_of_year", "=", year)],
                            columns=["panel_row_id", "segment_id", "target_source_record_id", *labels]).set_index("panel_row_id")
    np.testing.assert_array_equal(rows.segment_id, truth.loc[rows.index].segment_id)
    if not rows.index.is_unique or len(rows) != len(truth):
        raise ValueError("Unexpected evaluation denominator")
    data = rows.join(truth.drop(columns="segment_id"), validate="1:1")
    model = json.loads((OUT_V3/"selection_lock.json").read_text())["model"]
    v3 = pd.read_parquet(OUT_V3/"predictions.parquet", filters=[("as_of_year", "=", year), ("model", "=", model)])
    old_loro = pd.read_parquet(OUT_V3/"loro_predictions.parquet", filters=[("model", "=", model), ("estimator", "=", "median")])
    loro = pd.read_parquet(out/"loro_predictions.parquet").set_index("panel_row_id").loc[rows.index]
    copulas = pd.read_parquet(out/"pqi_copulas.parquet")
    families = {k: v.set_index("panel_row_id").loc[rows.index] for k, v in copulas.groupby("family")}
    tables = compare_to_release(data, rows, loro, families, v3, old_loro, ensembles)
    for k, v in tables.items():
        artifacts.table(k, v.assign(as_of_year=year, regime_tag="exploratory_post_unsealing"))
    operations = pd.read_parquet(artifacts.data/"operational_2025_v3_1.parquet")
    summary = acceptance(tables, operations)
    write_json(out/"acceptance.json", summary)
    markov = pd.read_csv(out/"markov_ipcw_sensitivity.csv")
    external = json.loads((out/"generalizability_external_panel.json").read_text())
    (out/"pred_v3_1_report.md").write_text(report(tables, operations, summary, markov, external, lock, protected))
    print(json.dumps(summary, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-replay", action="store_true", help="Repeat the full build and byte-compare outputs")
    args = parse_replay_args(parser)
    before = protect()
    dest = Artifacts(args.out)
    with TemporaryDirectory(prefix="pv31-", dir=args.out) as folder:
        # Staging avoids treating a previous evaluation table as a new pre-score input.
        build = Artifacts(folder)
        evaluate(build, before, prepare(build))
        if args.verify_replay:
            second = Artifacts(Path(folder)/"replay")
            evaluate(second, before, prepare(second))
            one, two = build.outputs(), second.outputs()
            drift = [k for k in set(one) | set(two) if one.get(k) != two.get(k)]
            if drift:
                raise RuntimeError(f"Non-reproducible artifacts: {sorted(drift)}")
            if build.manifest(before, reproduced=True) != second.manifest(before, reproduced=True):
                raise RuntimeError("Inconsistent release manifests")
        if before != protect():
            raise RuntimeError("Baseline drift during Phase B")
        manifest = build.manifest(before, reproduced=args.verify_replay)
        for name in manifest["outputs_sha256"]:
            (build.root/name).replace(dest.root/name)
        if dest.outputs() != manifest["outputs_sha256"]:
            raise RuntimeError("Unexpected delivery files or digest mismatch")
        write_json(dest.out/"manifest.json", manifest)
        print("Verified", len(manifest["outputs_sha256"]), "artifacts; no baseline drift", flush=True)


if __name__ == "__main__":
    main()
