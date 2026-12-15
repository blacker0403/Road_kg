"""Disposable A→D portable release. No operational panels, donor observations or mocked services."""
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import yaml

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v3 import load_config as decision_config
from pavement_knowledge.decision_v3.engineering_ledger_exporter import export_ledgers, verify_standards
from pavement_knowledge.decision_v3.experiments import OPT, budget_grid
from pavement_knowledge.decision_v3.lcca_catalog import eligible, price_options
from pavement_knowledge.decision_v3.network_decision_adapter import DecisionNetworkAdapter
from pavement_knowledge.decision_v3.smaa_full_archive import run_smaa
from pavement_knowledge.knowledge_v4_1 import load_config
from pavement_knowledge.knowledge_v4_1.combinatorial_voi import PackagePlanner
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter
from pavement_knowledge.prediction_v3_1 import SUBINDICES
from pavement_knowledge.prediction_v3_1.forecast import fit_forecaster
from pavement_knowledge.prediction_v3_1.integrity import hashes, write_json
from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import forecast_envelope
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from pavement_knowledge.research_v3_ui.api import create_research_v3_app
from scripts.knowledge_v4_1.run_knowledge_v4_1_pipeline import matrix_row
from . import CONFIG, ROOT, relative

BASE = "/api/v3_research/"


def check(valid, message):
    if not valid:
        raise ValueError(message)


def _yaml(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")


def _hashes(folder):
    return hashes((p for p in folder.rglob("*") if p.is_file()), folder)


def _snapshot(spec):
    rng = np.random.default_rng(spec["seed"])
    rows = []
    for i, r in enumerate(spec["routes"]):
        for direction, lanes in spec["lanes"].items():
            for lane in lanes:
                start = 1240.5 + i * 3700
                for j, length in enumerate(spec["lengths_m"]):
                    sid = f"{r['id']}/{direction}/{lane}/{j}"
                    gap, safety = j in spec["gap_positions"], j in spec["safety_positions"]
                    values = {} if j in spec["fallback_positions"] else dict(
                        rqi=rng.uniform(91, 96), rdi=rng.uniform(91, 96), pbi=rng.uniform(96, 99),
                        sri=rng.uniform(80, 87) if safety else rng.uniform(88, 94))
                    rows.append(dict(segment_id=sid, route_id=r["id"], direction_code=direction, lane_code=lane,
                        start_m=start, end_m=start+length, highway_grade=r["grade"], pavement_type=spec["pavement"],
                        structure_category=spec["structures"].get(j, "subgrade"), width_m=3.25, safety_recheck=safety,
                        source_record_id="obs/"+sid, detail_id="detail/"+sid, as_of_year=spec["origin"],
                        service_age_years=3+i, natural_traffic_veh_per_day=3100+900*i, heavy_vehicle_veh_per_day=510+70*i,
                        pci=96. if gap else rng.uniform(86, 89.5), **values))
                    start += length
    return pd.DataFrame(rows)


def _knowledge(root, a, raw, spec):
    k = load_config()
    for key in ("operational_benchmark", "synthetic_validation", "pcst"):
        k.pop(key, None)
    k["treatment_catalog"] = {t: dict(name=s["name"], rule_treatment=s["rule_treatment"],
                                     pavement_type=spec["pavement"]) for t, s in spec["treatments"].items()}
    k["test_packages"] = spec["packages"]
    _yaml(root/"configs/knowledge_v4_1/knowledge_v4_1.yaml", k)
    engine = Screening(k)
    units = NetworkAdapter.from_dataframe(raw, config=k)
    groups = [engine.screen_unit(u) for u in units]
    matrix = pd.DataFrame([matrix_row(u, d) for u, group in zip(units, groups, strict=True) for d in group])
    matrix.to_parquet(a/"evidential_unit_matrix_v4_1.parquet", index=False)
    frontier, preview = PackagePlanner(units, groups, k).frontier(spec["test_budgets_yuan"])
    orders = pd.DataFrame(preview)
    check(len(matrix) == len(raw)*len(k["treatment_catalog"]) and
          set(matrix.treatment_id) == set(spec["treatments"]) and
          set(orders.package_id) == set(spec["packages"]), "Incomplete portable screening or VoI")
    orders["fields"] = orders.fields.map(json.dumps)
    orders.to_csv(a/"voi_workorder_preview.csv", index=False)
    pd.DataFrame(frontier).to_csv(a/"combinatorial_voi_frontier.csv", index=False)
    # A new network has no historical retrieval benchmark or legacy programme.
    (a/"pcst_graph_ablation_v4_1.csv").write_text("split,version\n")
    counts = matrix.drop_duplicates("segment_id").groupby("highway_grade").candidate.agg(["size", "sum"])
    return matrix, orders, dict(pairs=len(matrix), candidates_by_grade=counts.to_dict("index"),
        regions=matrix.region.value_counts().to_dict(), packages=sorted(orders.package_id.unique()),
        workorder_rows=len(orders), frontier=frontier)


def _history(spec, adapter):
    rng = np.random.default_rng(spec["seed"]+1)
    records, origin = [], spec["origin"]
    grades = sorted({r["grade"] for r in spec["routes"]})
    for j in range(spec["reference_routes"]):
        donor = f"ref-{j}"
        n = spec["donor_units"]
        base = rng.normal([91, 92, 91, 97, 89], [6, 3, 3, 1, 4], (n, len(SUBINDICES))).clip(0, 100)
        for t in range(origin-spec["history_years"], origin):
            after = (base+rng.normal(-.3, 1.45, base.shape)).clip(0, 100)
            unchanged = rng.random(n) < .33
            after[unchanged, 0] = base[unchanged, 0]
            for i in range(n):
                row = dict(route_id=donor, segment_id=f"{donor}/{i}", start_stake_m=500*i,
                    as_of_year=t, after_eval_year=t+1, highway_grade=grades[j % len(grades)],
                    pavement_type=spec["pavement"], service_age_years=8+t-origin,
                    heavy_vehicle_veh_per_day=410+60*j, direction_code="ref", lane_code="main")
                for k, field in enumerate(SUBINDICES):
                    if k == 0 or i % 6:
                        row[field+"_t"], row[f"target_{field}_t1"] = base[i, k], after[i, k]
                records.append(row)
            base = after
    roster = adapter.adapt(pd.DataFrame(records), cutoff=origin)
    roster["retained"] = rng.random(len(roster)) > np.where(roster.pci_standard_t < 90, .17, .07)
    roster.loc[~roster.retained, roster.columns.str.startswith("target_")] = np.nan
    return roster


def _prediction(b, data, raw, spec):
    origin = spec["origin"]
    adapter = PanelForecastAdapter()
    roster = _history(spec, adapter)
    train = roster.loc[roster.retained].drop(columns="retained")
    source = raw.rename(columns={"pci": "pci_standard_t", "start_m": "start_stake_m", "end_m": "end_stake_m",
                                 **{k: k+"_t" for k in SUBINDICES[1:]}})
    source["segment_length_m"] = source.end_stake_m-source.start_stake_m
    query = adapter.adapt(source, origin=origin)
    check(not set(query.route_id) & set(roster.route_id) and not query.columns.str.startswith("target_").any()
          and train.after_eval_year.max() <= origin and set(train.partition) == {"fit", "prob", "interval"}
          and train.groupby("spatial_block_id").partition.nunique().eq(1).all(),
          "Donors must be separate in route, spatial fold and time")
    bundle, _, _, rolling = fit_forecaster(train, cutoff=origin)
    pred, _ = bundle.predict(query)
    f = query.join(pred).reset_index(drop=True)
    fallback = f.input_mode.eq("pci_fallback")
    check(0 < fallback.sum() < len(f) and f.pqi_mean_forecast.notna().equals(~fallback)
          and f.route_mode_hist_support.eq(0).all() and f.ood_warning_level.eq("HIGH_UNSEEN_ROUTE_MODE").all()
          and f.ood_widen_factor.ge(1).all() and f.pci_standard_conformal_lo.between(0, 100).all()
          and f.pci_standard_conformal_hi.between(f.pci_standard_conformal_lo, 100).all()
          and f.knowledge_kind.eq("model_prediction").all() and f.advisory_only.all(),
          "Missing or contaminated external forecast")
    envelope, _ = forecast_envelope(roster, query, cutoff=origin)
    f.to_parquet(data/f"operational_{origin}_v3_1.parquet", index=False)
    envelope.to_parquet(data/"5yr_ipcw_envelope_v2_1.parquet", index=False)
    rolling.rename(columns={"mode": "stratum"}).assign(indicator="pci_standard", model="donor_forward_only").to_csv(
        b/"known_stratum_coverage.csv", index=False)
    return f, envelope, dict(training_rows=len(train), censored_rows=int((~roster.retained).sum()),
        latest_label=int(train.after_eval_year.max()), donor_routes=train.route_id.nunique(), target_training_rows=0,
        partition_blocks=train.groupby("partition").spatial_block_id.nunique().to_dict(), rolling_folds=len(rolling),
        modes=f.input_mode.value_counts().to_dict(), unseen_modes=int(f.route_mode_hist_support.eq(0).sum()),
        tau_by_grade=f.groupby("highway_grade").tau_crit.first().to_dict(), pci_intervals=len(f),
        pqi_forecasts=int((~fallback).sum()), min_widen_factor=f.ood_widen_factor.min(),
        forecast_origin=origin, annual_target=origin+1, horizons=int(envelope.horizon.max()),
        trajectory_rows=len(envelope), target_outcomes_available=False)


def _decision(root, c, raw, e, f, env, orders, spec):
    cfg = decision_config()
    cfg["local"] = {"standards": cfg["local"]["standards"]}
    cfg.update(test_packages=spec["packages"], mandatory_test_packages={},
               budget_grid_yuan=spec["budgets_yuan"], ledger_budget_yuan=spec["ledger_budget_yuan"],
               voi_budget_yuan=max(spec["test_budgets_yuan"]), smaa_samples=spec["smaa_samples"],
               top_k=spec["top_k"], epsilon_fractions=[0., 1.], seed=spec["seed"])
    _yaml(root/"configs/decision_v3/decision_v3.yaml", cfg)
    write_json(c/"standard_anchors.json", verify_standards(cfg))
    catalog = dict(price_basis="synthetic", ancillary_per_m2={"markings": 1.5}, pretreatments_per_m2={},
        treatments={key: dict(s, source_ref="synthetic", restores_skid=True, quality_scope="合成路网接口验证")
                    for key, s in spec["treatments"].items()})
    adapter = DecisionNetworkAdapter(raw[["segment_id", "route_id"]], e, f, env, config=cfg)
    pool = adapter.select()
    candidates = pool.candidates
    columns = ["segment_id", "route_id", "direction", "lane", "start_m", "end_m", "highway_grade", "structure",
               "special_kind", "physical_pocket", "predecessor_id", "successor_id", "candidate", "safety_recheck"]
    candidates[columns].to_csv(c/"network_candidates.csv", index=False)
    ranks = run_smaa(candidates, cfg)
    ranks.rankings.to_csv(c/"smaa_unit_rankings.csv", index=False)
    ranks.pairs.to_csv(c/"smaa_contested_pairs.csv", index=False)
    for regime, mat in ranks.matrices.items():
        suffix = "" if regime == cfg["primary_regime"] else "_"+regime
        mat.to_parquet(c/f"smaa_rank_acceptability_matrix{suffix}.parquet")
    detail, duel, eps, policies, equal = [], [], [], [], []
    for mode in cfg["gap_modes"]:
        current = adapter.select(gap_mode=mode)
        options, _ = price_options(current, ranks.primary(cfg), cfg, catalog)
        permitted = eligible(options, cfg)
        rows, cells, safety, choices, snapshot, strict = budget_grid(permitted, cfg, mode)
        detail.append(choices)
        duel.extend(rows)
        eps.extend(cells)
        policies.extend(safety)
        equal.extend(strict)
        if mode == cfg["ledger_gap_mode"]:
            delivery = current, permitted, snapshot
            options.to_parquet(c/"unit_treatment_lcca.parquet", index=False)
    duel, equal = pd.DataFrame(duel), pd.DataFrame(equal)
    frontier = duel[duel.strategy.eq(OPT)].merge(
        equal[["gap_mode", "budget_yuan", "greedy_spend_yuan", "gain_at_greedy_spend_pct"]],
        on=["gap_mode", "budget_yuan"], validate="1:1")
    choices = pd.concat(detail, ignore_index=True)
    choices.to_parquet(c/"frontier_selected_options.parquet", index=False)
    for name, table in {"pareto_budget_frontier": frontier, "epsilon_pareto_grid": eps,
            "matched_baseline_duel": duel, "matched_spend_audit": equal, "safety_policy_sensitivity": policies}.items():
        pd.DataFrame(table).to_csv(c/(name+".csv"), index=False)
    (c/"scenario_sensitivity.csv").write_text("group,setting,gap_mode,budget_yuan\n")
    (c/"frozen_v2_replay.csv").write_text("strategy,budget_yuan,selected_keys\n")
    ledger = export_ledgers(c, *delivery, frontier, raw.route_id.unique(), cfg, catalog, voi=orders)
    assets = set(candidates.loc[candidates.is_special, "segment_id"])
    check(assets and not assets.intersection(choices.segment_id) and choices.length_exempt.any()
          and set(candidates.loc[candidates.is_special, "structure"]) ==
          set(spec["structures"].values())
          and frontier.non_exempt_short_sections.eq(0).all() and frontier.n_sections.gt(0).all()
          and choices.length_m.eq(choices.end_m-choices.start_m).all() and min(ledger["rows"].values()) > 0
          and set(delivery[1].treatment_id) == set(catalog["treatments"]), "Invalid portable decision or ledger")
    return dict(candidates=len(candidates), regimes=sorted(ranks.matrices), draws=cfg["smaa_samples"],
        budget_tiers=spec["budgets_yuan"], frontier_nodes=len(frontier), special_assets=len(assets),
        pocket_units=int(candidates.physical_pocket.sum()), pocket_sections=int(frontier.n_exempt_sections.sum()),
        transition_units_across_plans=int(frontier.n_transitions.sum()), ordinary_works_on_structures=0,
        non_exempt_short_sections=0, ledger=ledger, points=frontier[["gap_mode", "budget_yuan", "total_cost_yuan",
            "n_sections", "n_candidates", "n_transitions", "n_exempt_sections"]].to_dict("records"))


def _api(root, c, raw, matrix, f, spec, forbidden):
    overlay = root/"overlay.yaml"
    _yaml(overlay, dict(data_root=str(root), display_budget_yuan=spec["ledger_budget_yuan"]))
    before, calls = _hashes(root), Counter()
    routes, grades = set(raw.route_id), set(raw.highway_grade)
    methods, packages = set(spec["treatments"]), set(spec["packages"])
    by_id = f.set_index("segment_id")
    expected_evidence = matrix.set_index(["segment_id", "treatment_id"]).sort_index()
    source = raw.set_index("segment_id")
    covered, seen_routes, seen_methods = set(), set(), set()

    def request(path, *, body=None, **params):
        response = api.get(BASE+path, params=params) if body is None else api.post(BASE+path, json=body)
        check(response.status_code == 200, f"Failed /{path}: {response.text[:160]}" if not response.is_success else path)
        check(not any(route in response.text for route in forbidden), "Road record leaked into portable API")
        calls[path.split("/")[0]] += 1
        return response.json()

    with TestClient(create_research_v3_app(config_path=overlay)) as api:
        health, meta = request("health"), request("network_meta")
        check(health["status"] == "ok" and health["read_only"] and health["unit_count"] == len(raw)
              and {r["route_id"] for r in meta["routes"]} == routes and set(meta["highway_grades"]) == grades
              and {t["treatment_id"] for t in meta["treatment_catalog"]} == methods
              and {p["package_id"] for p in meta["test_packages"]} == packages
              and meta["budget_grid_yuan"] == sorted(spec["budgets_yuan"])
              and meta["default_budget_yuan"] == spec["ledger_budget_yuan"], "Unexpected release metadata")
        for (route, direction, lane), group in raw.groupby(["route_id", "direction_code", "lane_code"]):
            strip = request("strip_map", route_id=route, direction=direction, lane=lane)
            check([u["segment_id"] for u in strip["units"]] == list(group.segment_id), "Strip order changed")
            for row in strip["units"]:
                sid = row["segment_id"]
                obs = by_id.loc[sid]
                check((row["start_m"], row["end_m"], row["highway_grade"], row["structure"]) ==
                      (obs.start_stake_m, obs.end_stake_m, obs.highway_grade, obs.structure_category)
                      and row["treatment_id"] in methods | {None} and row["legacy_treatment_id"] is None,
                      "Relocated or foreign unit")
                covered.add(sid)
                info = request("unit/"+quote(sid, safe=""))
                facts = info["provenance"]
                check(set(facts["source_record_ids"]) == {source.at[sid, "source_record_id"], source.at[sid, "detail_id"]}
                      and facts["observed_facts"]["highway_grade"] == obs.highway_grade
                      and {t["treatment_id"] for t in info["treatments"]} == methods
                      and {t["treatment_id"] for t in info["lcca"]} <= methods
                      and {w["package_id"] for w in info["voi_workorders"]} <= packages,
                      "Foreign provenance, method or survey package in unit detail")
                for item in info["treatments"]:
                    expected = expected_evidence.loc[(sid, item["treatment_id"])]
                    check(item["region"] == expected.region and item["Bel_hard"] == expected.Bel_hard
                          and item["l2_verified"] == expected.l2_verified, "Deontic evidence changed in transit")
                pred = info["prediction"]
                check(info["route_id"] == route and pred["route_mode_hist_support"] == 0 and
                      pred["pci_standard"]["lo"] == by_id.at[sid, "pci_standard_conformal_lo"] and
                      pred["pci_standard"]["hi"] == by_id.at[sid, "pci_standard_conformal_hi"] and
                      pred["tau_crit"] == by_id.at[sid, "tau_crit"] and
                      (pred["pqi"] is None) == (obs.input_mode == "pci_fallback") and
                      len(pred["trajectory"]) == 5, "Displayed predictions differ from synthetic computation")
            sid = next(u["segment_id"] for u in strip["units"] if u["candidate"])
            results = []
            for passed in (False, True):
                result = request("counterfactual_voi", body=dict(segment_id=sid, selected_packages=sorted(packages),
                                                                  assume_pass=passed))
                expected = sum(p["unit_cost_yuan"]+p["mobilisation_cost_yuan"] for p in spec["packages"].values())
                check(result["single_unit_cost_yuan"] == expected and result["knowledge_kind"] == "counterfactual"
                      and result["segment_id"] == sid and {t["treatment_id"] for t in result["treatments"]} == methods,
                      "Custom counterfactual did not preserve catalog, price or identity")
                results.append(result)
            check(results[0]["treatments"] != results[1]["treatments"], "Counterfactual ignored outcomes")
        check(covered == set(raw.segment_id), "Incomplete strip coverage")
        for regime in meta["weight_regimes"]:
            ranks = request("smaa_matrix", weight_regime=regime)
            check({r["route_id"] for r in ranks["rows"]} == routes and
                  np.allclose(np.sum(ranks["matrix"], axis=0), 1), "Foreign or incomplete ranks")
        for node in meta["plan_nodes"]:
            plan = request("pareto_frontier", **node)
            check(0 < plan["selected"]["total_cost_yuan"] <= node["budget_yuan"]
                  and set(plan["treatment_shares"]) <= methods, "Plan not tied to custom tiers")
        ledgers = request("ledgers")
        check(len(ledgers) == 6, "Incomplete ledger set")
        for item in ledgers:
            path = "ledgers/"+item["ledger_id"]
            for sheet, size in item["sheets"].items():
                check(size > 0, "Empty engineering ledger")
                for offset in range(0, size, 200):
                    page = request(path, sheet=sheet, offset=offset, limit=200)
                    check(page["total"] == size and len(page["rows"]) == min(size-offset, 200), "Truncated ledger")
                    for row in page["rows"]:
                        for field in ("route_id", "路线"):
                            if field in row and row[field] != "合计":
                                seen_routes.add(row[field])
                        for field in ("primary_treatment_id", "treatment_id", "backup_l1_treatment_id"):
                            if row.get(field):
                                seen_methods.add(row[field])
            r = api.get(item["download_url"])
            check(r.status_code == 200 and r.content == (c/"ledgers"/item["filename"]).read_bytes(),
                  "Downloaded ledger differs from generated workbook or CSV")
            calls["ledger_download"] += 1
    check(seen_routes == routes and seen_methods == methods and before == _hashes(root),
          "Foreign data, unexercised catalog or mutated temporary release")
    return dict(prefix=BASE, transport="in-process FastAPI TestClient with YAML overlay", status=health["status"],
        calls=dict(calls), strip_units=len(covered), evidence_pairs_checked=len(expected_evidence),
        ledger_routes=sorted(seen_routes), ledger_treatments=sorted(seen_methods),
        ledger_rows={d["ledger_id"]: d["row_count"] for d in ledgers}, portable_files_checked=len(before),
        read_only=True, before_after_drift=[], foreign_route_matches=0, foreign_treatment_matches=0)


def audit(spec):
    # Read the exclusion list once, outside the portable pipeline.
    local = set(pd.read_parquet(ROOT/"data/processed/routes.parquet", columns=["route_id"]).route_id)
    with TemporaryDirectory(prefix="road_e_portable_", dir="/private/tmp") as temp:
        root = Path(temp)
        raw = _snapshot(spec)
        check(not local.intersection(raw.route_id), "The transfer network must be unseen")
        a, b, c = [root/"results/research"/k for k in ("knowledge_v4_1", "prediction_v3_1", "decision_v3")]
        data = root/"data/prediction_v3_1"
        for folder in (a, b, c, data):
            folder.mkdir(parents=True)
        e, orders, ka = _knowledge(root, a, raw, spec)
        f, env, pb = _prediction(b, data, raw, spec)
        dc = _decision(root, c, raw, e, f, env, orders, spec)
        for phase, folder in zip("ABC", (a, b, c), strict=True):
            files = _hashes(folder)
            if phase == "B":
                files.update(hashes(data.iterdir(), root))
            write_json(folder/"manifest.json", dict(phase=phase, status="ok", drift=[], outputs_sha256=files))
        ui = _api(root, c, raw, e, f, spec, local)
    check(not root.exists(), "Temporary network retained")
    return dict(passed=True, scope="synthetic interface and numerical transfer, no external accuracy validation",
        independent_engineering_validation=False, external_calls=0, seed=spec["seed"], source_artifact=relative(CONFIG),
        units=len(raw), routes=sorted(raw.route_id.unique()), grades=sorted(raw.highway_grade.unique()),
        lengths_m=sorted(set(spec["lengths_m"])), lanes=spec["lanes"], treatments=sorted(spec["treatments"]),
        structures=raw.structure_category.value_counts().to_dict(), temporary_release_removed=True,
        absent_benchmarks=["historical PCST", "frozen v2 plan", "target-network outcomes"],
        phase_a=ka, phase_b=pb, phase_c=dc, phase_d=ui)
