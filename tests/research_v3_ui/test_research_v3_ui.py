"""Phase D contracts, numerical provenance and an entirely separate three-route release."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from shutil import copytree
from urllib.parse import quote

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest
import yaml

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import release_path, verify_archived_manifests
from pavement_knowledge.decision_v3 import load_config as decision_config
from pavement_knowledge.decision_v3.experiments import budget_grid
from pavement_knowledge.decision_v3.lcca_catalog import price_options
from pavement_knowledge.decision_v3.network_decision_adapter import DecisionNetworkAdapter
from pavement_knowledge.decision_v3.smaa_full_archive import run_smaa
from pavement_knowledge.knowledge_v4_1 import load_config
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span
from pavement_knowledge.research_v3_ui import ROOT
from pavement_knowledge.research_v3_ui.api import create_research_v3_app
from pavement_knowledge.research_v3_ui.audit import markup_audit, palette_audit
from pavement_knowledge.research_v3_ui.repository import ResearchRepository

BASE = "/api/v3_research/"
UI = ROOT / "app/research_v2"


@pytest.fixture(scope="module")
def repo():
    return ResearchRepository()


@pytest.fixture(scope="module")
def client(repo):
    with TestClient(create_research_v3_app(repository=repo)) as test:
        yield test


def get(client, path, **params):
    response = client.get(BASE + path, params=params)
    assert response.status_code == 200, response.text[:300]
    return response.json()


def test_static_offline_isolated_and_no_conversation(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/research_v2/"
    assert client.get("/research_v2").status_code == 200
    source = client.get("/research_v2/").text
    for f in sorted(UI.rglob("*")):
        if f.is_file():
            assert client.get("/research_v2/" + str(f.relative_to(UI))).content == f.read_bytes()
            if f.suffix == ".js":
                source += f.read_text()
    assert not re.search(r"chat|llm|agent|对话|聊天|智能体|textarea|contenteditable|https://", source, re.I)
    assert not re.search(r'(?i)<input[^>]+type=["\']?(text|search|email)', source)
    assert all(client.get(path).status_code == 404 for path in ("/api/v2/health", "/docs", "/maintenance/", "/openapi.json"))
    assert client.post(BASE + "network_meta").status_code == 405
    assert client.get(BASE + "counterfactual_voi").status_code == 405


def test_contrast_and_keyboard_contract():
    audit = palette_audit()
    assert audit["passed"] and all(markup_audit().values())
    ratios = {p["background"]: p["ratio"] for p in audit["pairs"] if p["foreground"] == "text-muted"}
    assert ratios["bg-surface"] >= 7 and ratios["bg-canvas"] >= 4.5
    assert all(p["ratio"] >= p["minimum"] for p in audit["pairs"])
    assert audit["prior_muted_on_white"] < 4.5


def test_no_network_literals_in_implementation(repo):
    source = "\n".join(f.read_text() for folder, ext in [(UI / "js", "*.js"),
                                                        (ROOT / "src/pavement_knowledge/research_v3_ui", "*.py")]
                       for f in folder.glob(ext))
    tokens = [*repo.units.route_id.unique(), *repo.matrix.treatment_id.unique(), *repo.evidence.packages]
    assert all(t not in source for t in tokens)
    assert not re.search(r"\b(388|36|95|78|5000000)\b", source)


def test_network_coverage_meta_and_health(repo, client):
    health = get(client, "health")
    assert health["status"] == "ok" and health["read_only"]
    assert len(health["manifests"]) == 3 and all(not m["drift"] for m in health["manifests"].values())
    meta = get(client, "network_meta")
    assert meta["unit_count"] == sum(t["unit_count"] for r in meta["routes"] for t in r["lanes"])
    assert set(meta["weight_regimes"]) == set(repo.archive.rankings.weight_regime)
    assert set(meta["budget_grid_yuan"]) == set(repo.frontier.budget_yuan)
    assert meta["default_budget_yuan"] == 5_000_000
    assert set(meta["route_equity_caps"]) == {1., .4, .5}
    assert {t["treatment_id"] for t in meta["treatment_catalog"]} == set(repo.matrix.treatment_id)
    assert {t["package_id"] for t in meta["test_packages"]} == set(repo.evidence.packages)
    for route in meta["routes"]:
        assert set(route["directions"]) == {lane["direction"] for lane in route["lanes"]}
        assert all(route["start_m"] <= lane["start_m"] < lane["end_m"] <= route["end_m"] for lane in route["lanes"])


def test_every_lane_reconciles_to_archive(repo, client):
    meta = get(client, "network_meta")
    rows, assets = [], set()
    for r in meta["routes"]:
        for lane in r["lanes"]:
            strip = get(client, "strip_map", route_id=r["route_id"], direction=lane["direction"], lane=lane["lane"])
            assert len(strip["units"]) == lane["unit_count"]
            assert all(t["direction"] == lane["direction"] and t["lane"] == lane["lane"] for t in strip["units"])
            assets.update(t["structure"] for t in strip["structures"])
            rows.extend(strip["units"])
    assert {"bridge", "tunnel"} <= assets
    assert len(rows) == len(set(t["segment_id"] for t in rows)) == meta["unit_count"]
    legacy = repo.legacy[repo.legacy.budget_yuan.eq(meta["default_budget_yuan"])].iloc[0]
    assert sum(t["legacy_isolated_100m"] for t in rows) == legacy.isolated_100m
    solution = get(client, "pareto_frontier")["selected"]
    assert len({t["section_id"] for t in rows if t["section_id"]}) == solution["n_sections"]
    assert sum(t["is_transition"] for t in rows) == solution["n_transitions"]
    assert sum(bool(t["treatment_id"]) for t in rows) == solution["n_units"]
    assert any(t["safety_recheck"] for t in rows) and any(t["ood_warning_level"] != "NORMAL" for t in rows)


@pytest.mark.parametrize("mode", ["full_5", "pci_fallback"])
def test_unit_is_observed_and_forecast_separated(repo, client, mode):
    orig = repo.units[repo.units.input_mode.eq(mode)].sort_values("candidate", ascending=False).iloc[0]
    unit = get(client, "unit/" + orig.name)
    provenance, p = unit["provenance"], unit["prediction"]
    assert provenance["source_record_ids"] == [orig.source_record_id, orig.detail_id]
    assert provenance["observed_facts"]["pci_standard"] == orig.pci_standard_t
    assert provenance["source_locator"] and provenance["detail_locator"]
    assert all(check_span(x["source_locator"], x["raw_source_excerpt"]) for x in provenance["triggered_rules"])
    assert provenance["standard_anchors"] and provenance["triggered_rules"]
    assert p["knowledge_kind"] == "model_prediction" and p["advisory_only"]
    assert unit["maintenance_triage"] == orig.maintenance_triage
    assert p["engineering_role"] == orig.engineering_role
    if mode == "pci_fallback":
        assert p["engineering_role"] == "coarse_screening_and_inspection_trigger"
    assert p["as_of_year"] < p["target_year"] and p["tau_crit"] == orig.tau_crit
    for key in ["pci_standard", "pqi"]:
        if key == "pqi" and mode == "pci_fallback":
            assert p[key] is None
            continue
        series = p[key]
        assert series["lo"] == orig[key + "_conformal_lo"] and series["hi"] == orig[key + "_conformal_hi"]
        assert len(series["dots"]) == 20 and np.all(np.diff(series["dots"]) >= 0)
        assert series["dots"][0] == orig[key + "_q05"] and series["dots"][-1] == orig[key + "_q95"]
    assert len(p["trajectory"]) == 5 and all(x["scenario"] == repo.decision["ipcw_scenario"] for x in p["trajectory"])


def test_rule_basis_visible_without_an_exception_event(repo, client):
    sid = next(sid for sid, r in repo.selections[repo.default_mode, 1., repo.meta["default_budget_yuan"]].items()
               if r["is_transition"] and not repo.unit(sid)["provenance"]["triggered_rules"])
    p = get(client, "unit/" + sid)["provenance"]
    assert not p["triggered_rules"]
    assert p["screening_rules"] and all(not r["events"] for r in p["screening_rules"])
    assert all(check_span(r["source_locator"], r["raw_source_excerpt"]) for r in p["screening_rules"])
    assert any(r["missing_fields"] for r in p["screening_rules"])


def test_counterfactual_faithfulness_determinism_and_no_mutation(repo, client, monkeypatch):
    sid = repo.units[repo.units.candidate].index[0]
    actual = get(client, "unit/" + sid)
    body = dict(segment_id=sid, selected_packages=list(repo.evidence.packages), assume_pass=True)
    before = [(f, sha256(f), f.stat().st_mtime_ns) for f in [*repo._hashes, ROOT / "databases/pavement_knowledge.duckdb"]]
    calls = []
    real = Screening.screen

    def screen(engine, method, facts):
        calls.append((method, facts))
        return real(engine, method, facts)

    monkeypatch.setattr(Screening, "screen", screen)

    def simulate(**kw):
        result = client.post(BASE + "counterfactual_voi", json=body | kw)
        assert result.status_code == 200
        return result.json()

    passed = simulate()
    assert calls and passed["knowledge_kind"] == "counterfactual"
    assert passed == simulate(selected_packages=body["selected_packages"][::-1] * 2)
    assert simulate(assume_pass=False)["treatments"] != passed["treatments"]
    assert simulate(selected_packages=[])["delta_U_hard"] == 0
    assert passed["l2_after"] >= passed["l2_before"]
    assert get(client, "unit/" + sid) == actual
    assert all(sha256(f) == digest and f.stat().st_mtime_ns == stamp for f, digest, stamp in before)
    for kw in [dict(assume_pass="true"), dict(selected_packages=["UNKNOWN"]), dict(override={}), dict(selected_packages=True)]:
        assert client.post(BASE + "counterfactual_voi", json=body | kw).status_code == 422
    assert client.post(BASE + "counterfactual_voi", json=body | {"segment_id": "absent"}).status_code == 404


def test_parallel_scenarios_never_overwrite_known_fields_or_access_files(repo, client, monkeypatch):
    packages = list(repo.evidence.packages)
    ids = repo.units.index[repo.units.candidate][:2]
    original = {sid: get(client, "unit/" + sid) for sid in ids}

    def request(case):
        sid, passed = case
        response = client.post(BASE + "counterfactual_voi",
                               json=dict(segment_id=sid, selected_packages=packages, assume_pass=passed))
        assert response.status_code == 200
        result = response.json()
        assert result["segment_id"] == sid and result["assume_pass"] is passed
        inputs = original[sid]["provenance"]["screening_inputs"]
        assert all(inputs.get(key) is None for key in result["assumed_facts"])
        return result

    def no_disk(*args, **kwargs):
        pytest.fail(f"File access during simulation: {args}")

    cases = [(sid, flag) for sid in ids for flag in (True, False)]
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "open", no_disk)
        scoped.setattr("builtins.open", no_disk)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(request, cases * 2))
    assert results[:len(cases)] == results[len(cases):]
    assert all(get(client, "unit/" + sid) == original[sid] for sid in ids)


def test_rank_archives_and_true_block_isolation(repo, client):
    for regime, matrix in repo.archive.matrices.items():
        for scenario in repo.meta["scenarios"]:
            result = get(client, "smaa_matrix", weight_regime=regime, scenario=scenario, top_k=7)
            assert len(result["rows"]) == len(result["matrix"]) == 7
            assert np.allclose(np.sum(result["matrix"], axis=1), 1)
            for row, vector in zip(result["rows"], result["matrix"]):
                assert np.dot(vector, np.arange(1, len(vector)+1)) == pytest.approx(row["expected_rank"])
                if row["central_draws"]:
                    assert sum(row["central_weights"].values()) == pytest.approx(1.)
                if scenario == "Scenario-Full":
                    assert vector == matrix.loc[row["segment_id"]].tolist()
                else:
                    assert result["basis"] == "recomputed_block_clean"
                    assert len(vector) == len(matrix) - len(repo.pending)
                    assert row["segment_id"] not in repo.pending
    route = repo.meta["default_lane"]["route_id"]
    assert all(x["route_id"] == route for x in get(client, "smaa_matrix", route_id=route)["rows"])


def test_verified_nodes_and_matched_constraints(repo, client):
    for node in repo.meta["plan_nodes"]:
        result = get(client, "pareto_frontier", **node)
        selected = result["selected"]
        assert not result["snapped"] and result["budget_yuan"] == node["budget_yuan"]
        assert selected["total_cost_yuan"] <= node["budget_yuan"]
        assert selected["max_route_spend_yuan"] <= node["budget_yuan"] * node["route_cap"]
        assert sum(result["treatment_shares"].values()) == pytest.approx(1.)
        if node["route_cap"] == 1:
            assert len(result["matched_duel"]) == 4 and result["epsilon"]
            assert result["equal_spend"]["total_cost_yuan"] <= result["equal_spend"]["greedy_spend_yuan"]
        else:
            assert not result["matched_duel"] and result["equal_spend"] is None and not result["epsilon"]
            assert len(result["frontier"]) == 1
        strip = get(client, "strip_map", **repo.meta["default_lane"], **node)
        assert strip["budget_yuan"] == node["budget_yuan"]
        choices = repo.selections[node["gap_mode"], node["route_cap"], node["budget_yuan"]]
        assert len(choices) == selected["n_units"]
        assert len({r["section_id"] for r in choices.values()}) == selected["n_sections"]
        assert sum(r["is_transition"] for r in choices.values()) == selected["n_transitions"]
        assert all(not row["is_transition"] for row in strip["units"] if node["gap_mode"] == "pure_candidates")
    grid = repo.meta["budget_grid_yuan"]
    for value in [0, (grid[0]+grid[1])//2, grid[-1]-1, grid[-1]+1]:
        nearest = min(grid, key=lambda v: (abs(v-value), v))
        for path, kwargs in [("pareto_frontier", {}), ("strip_map", repo.meta["default_lane"])]:
            response = get(client, path, budget_yuan=value, **kwargs)
            assert response["budget_yuan"] == nearest and response["snapped"]


def test_ledger_preview_bytes_paging_and_traversal(repo, client):
    items = get(client, "ledgers")
    assert len(items) == 6
    for item in items:
        assert item["row_count"] == sum(item["sheets"].values()) > 0
        for sheet, total in item["sheets"].items():
            page = get(client, "ledgers/" + item["ledger_id"], sheet=sheet, limit=2, offset=1)
            assert page["total"] == total and len(page["rows"]) == min(total-1, 2)
            assert set(page["rows"][0]) == set(page["columns"])
        file = client.get(item["download_url"])
        assert file.headers["content-disposition"].startswith("attachment")
        assert file.content == (repo.c / "ledgers" / item["filename"]).read_bytes()
    for key in ["99", "manifest.json", "%2E%2E%2Fmanifest.json", "01%2F..%2Fuv.lock", "..%5Cuv.lock",
                "01%00.csv", "%252e%252e%252f", "06.xlsx", "01_design_section_schedule.csv"]:
        assert client.get(BASE + "ledgers/" + key + "?download=1").status_code in {400, 404}
    for key in ["ledgers/01?offset=-1", "ledgers/02?limit=0", "ledgers/01?download=true", "ledgers/01?limit=9999"]:
        assert client.get(BASE + key).status_code == 422


@pytest.mark.parametrize("url", ["smaa_matrix?weight_regime=unknown", "smaa_matrix?scenario=unknown",
                                 "smaa_matrix?top_k=0", "pareto_frontier?gap_mode=alien",
                                 "pareto_frontier?budget_yuan=-1", "pareto_frontier?route_cap=0.123",
                                 "strip_map?route_id=no", "unit/no_such_unit", "ledgers/06?sheet=other"])
def test_unknown_parameters_do_not_fall_back(client, url):
    assert client.get(BASE + url).status_code in {404, 422}


def test_protected_manifests():
    assert verify_archived_manifests(ROOT)["all_intact"]
    manifest = json.loads((ROOT / "results/research/decision_v3/manifest.json").read_text())
    assert all(sha256(release_path(ROOT, k)) == v for k, v in manifest["protected"]["frontend"].items())


@pytest.fixture(scope="module")
def external(tmp_path_factory):
    """Build real Phase A decisions and Phase C MILPs over synthetic Phase B marginals."""
    root = tmp_path_factory.mktemp("unseen")
    a, b, c = [root / "results/research" / p for p in ("knowledge_v4_1", "prediction_v3_1", "decision_v3")]
    data = root / "data/prediction_v3_1"
    for directory in (a, b, c / "ledgers", data, root / "configs/knowledge_v4_1", root / "configs/decision_v3"):
        directory.mkdir(parents=True)
    k = load_config()
    k.pop("operational_benchmark")
    k["treatment_catalog"] = {
        "LARCH": dict(name="林道磨耗层", rule_treatment="TRT_NOVACHIP", pavement_type="asphalt"),
        "BIRCH": dict(name="沥青表处", rule_treatment="TRT_MICRO_SURFACING", pavement_type="asphalt")}
    k["test_packages"] = {"LAB_X": dict(label="承载复核", fields=["structural_strength_adequate"],
        mobilisation_cost_yuan=123, unit_cost_yuan=17, method_ref="合成核验")}
    (root / "configs/knowledge_v4_1/knowledge_v4_1.yaml").write_text(yaml.safe_dump(k))
    cfg = decision_config()
    cfg.pop("local")
    cfg.update(budget_grid_yuan=[41000, 93500, 167000], ledger_budget_yuan=93500,
               smaa_samples=160, top_k=2, epsilon_fractions=[0., 1.])
    (root / "configs/decision_v3/decision_v3.yaml").write_text(yaml.safe_dump(cfg))
    engine = Screening(k)
    samples, forecasts, paths = [], [], []
    for i, route in enumerate(["ORCHARD-11", "LAKE-28", "HILL-07"]):
        start = 2234.5 + 1200*i
        for j, length in enumerate([145, 125, 200, 180]):
            sid = f"{route}/east/{j}"
            pci = 96 if j == 1 else 86 + i
            samples.append(dict(segment_id=sid, route_id=route, direction_code="E", lane_code="outer",
                                start_m=start, end_m=start+length, highway_grade="expressway" if i else "class_1",
                                pavement_type="asphalt", pci=pci, rqi=93., rdi=94., pbi=97., sri=89.,
                                source_record_id=f"OBS-{i}-{j}", detail_id=f"POINT-{i}-{j}"))
            forecasts.append(dict(segment_id=sid, route_id=route, as_of_year=2033, target_year=2034, tau_crit=88,
                                  knowledge_kind="model_prediction", advisory_only=True, input_mode="full_5",
                                  pci_standard_t=pci, pci_standard_q10=pci-4, pci_standard_q50=pci-2,
                                  pci_standard_q90=pci+1, pci_standard_conformal_lo=pci-6, pci_standard_conformal_hi=pci+2,
                                  pci_standard_prob_lt90_cdf=.2 + j/10, pqi_q10=83., pqi_q50=86., pqi_q90=93.,
                                  pqi_conformal_lo=80., pqi_conformal_hi=94., pqi_copula="synthetic",
                                  ood_warning_level="UNSEEN" if i == 2 else "NORMAL"))
            paths.extend(dict(segment_id=sid, route_id=route, scenario="medium", as_of_year=2033,
                              horizon=h, pci_stabilized_ipcw=pci-h*.9) for h in range(1, 6))
            start += length
    network = NetworkAdapter.from_dataframe(pd.DataFrame(samples), config=k)
    evidence = []
    for u in network:
        for d in engine.screen_unit(u):
            row = dict(segment_id=u.segment_id, route_id=u.route_id, start_m=u.start_m, end_m=u.end_m,
                       direction_code=u.direction_code, lane_code=u.lane_code, candidate=u.candidate,
                       source_record_id=u.source_record_id, detail_id=u.detail_id, highway_grade=u.highway_grade,
                       pavement_type=u.pavement_type, screening_inputs=json.dumps(u.facts),
                       treatment_id=d.treatment_id, region=d.region, Bel_hard=d.Bel_hard, Pl_hard=d.Pl_hard,
                       S_adv=d.S_adv, U_hard=d.U_hard, Bel_eff=d.Bel_eff, l2_verified=d.l2_verified)
            for key in ("obstacles", "l2_missing", "advisory_deviations", "min_verification_set", "pretreatment_codes"):
                row[key] = json.dumps(getattr(d, key))
            evidence.append(row)
    e, f, env = map(pd.DataFrame, (evidence, forecasts, paths))
    e.to_parquet(a / "evidential_unit_matrix_v4_1.parquet")
    pd.DataFrame([dict(segment_id=network[0].segment_id, package_id="LAB_X", budget_yuan=451)]).to_csv(
        a / "voi_workorder_preview.csv", index=False)
    (a / "combinatorial_voi_frontier.csv").write_text("budget_yuan,objective\n451,1\n")
    (a / "pcst_graph_ablation_v4_1.csv").write_text("split,version\nexternal,test\n")
    f.to_parquet(data / "operational_2033_v3_1.parquet")
    env.to_parquet(data / "5yr_ipcw_envelope_v2_1.parquet")
    (b / "known_stratum_coverage.csv").write_text("indicator,stratum,model,n,coverage\npci_standard,full_5,test,3,1\n")
    raw = pd.DataFrame(samples).rename(columns={k: k+"_t" for k in ["rdi", "rqi", "pbi", "sri"]})
    raw = raw.assign(structure="subgrade", width_m=3.25, safety_recheck=False,
                     natural_traffic_veh_per_day=3100., service_age_years=3, pqi_t=89.)
    raw.loc[3, "structure"] = "bridge"
    raw.loc[4, "safety_recheck"] = True
    adapter = DecisionNetworkAdapter(raw, e, f, env, config=cfg)
    pool = adapter.select()
    pool.candidates.to_csv(c / "network_candidates.csv", index=False)
    pool.candidates.iloc[:1].to_csv(c / "pending_field_reinspection_queue.csv", index=False)
    archive = run_smaa(pool.candidates, cfg)
    archive.rankings.to_csv(c / "smaa_unit_rankings.csv", index=False)
    archive.pairs.to_csv(c / "smaa_contested_pairs.csv", index=False)
    for regime, matrix in archive.matrices.items():
        suffix = "" if regime == cfg["primary_regime"] else "_" + regime
        matrix.to_parquet(c / f"smaa_rank_acceptability_matrix{suffix}.parquet")
    catalog = dict(price_basis="test", ancillary_per_m2={}, pretreatments_per_m2={}, treatments={})
    for i, (method, spec) in enumerate(k["treatment_catalog"].items()):
        catalog["treatments"][method] = dict(name=spec["name"], source_ref="synthetic", price_lo=21+i,
            price_mid=23+i, price_hi=27+i, setup_yuan=1500, min_length_m=110, life_years=[3, 5],
            recovery=dict(pci=.5+i/5, rqi=.7, sri=.6, rdi=.6), restores_skid=True)
    frames, main, eps, duel, spent, safety = [], [], [], [], [], []
    for mode in cfg["gap_modes"]:
        options, _ = price_options(adapter.select(gap_mode=mode), archive.primary(cfg), cfg, catalog)
        d, p, s, details, _, eq = budget_grid(options, cfg, mode)
        frames.append(details)
        main.extend(row for row in d if row["strategy"] == "Sectional-LCCA-MILP")
        eps.extend(p)
        duel.extend(d)
        spent.extend(eq)
        safety.extend(s)
    options.to_parquet(c / "unit_treatment_lcca.parquet")
    pd.concat(frames, ignore_index=True).to_parquet(c / "frontier_selected_options.parquet")
    for name, rows in {"pareto_budget_frontier": main, "epsilon_pareto_grid": eps,
                       "matched_baseline_duel": duel, "matched_spend_audit": spent,
                       "safety_policy_sensitivity": safety}.items():
        pd.DataFrame(rows).to_csv(c / (name + ".csv"), index=False)
    (c / "scenario_sensitivity.csv").write_text("group,setting,gap_mode,budget_yuan\n")
    (c / "frozen_v2_replay.csv").write_text("strategy,budget_yuan,selected_keys\n")
    rule = next(iter(engine.rules.values()))[0]
    anchor = rule["source_locator"].split("#L")
    (c / "standard_anchors.json").write_text(json.dumps([dict(source=Path(anchor[0]).name,
        line=int(anchor[1].split("-")[0]), verbatim=rule["raw_source_excerpt"].splitlines()[0])]))
    for i in range(1, 6):
        (c / f"ledgers/{i:02}_synthetic.csv").write_text(f"route,number\nORCHARD-11,{i}\n")
    pd.DataFrame({"route": ["LAKE-28"], "budget": [93500]}).to_excel(c / "ledgers/06_overview.xlsx", index=False)
    for phase, folder in zip("ABC", (a, b, c)):
        files = {str(path.relative_to(folder)): sha256(path) for path in folder.rglob("*") if path.is_file()}
        if phase == "B":
            files.update({str(p.relative_to(root)): sha256(p) for p in data.iterdir()})
        (folder / "manifest.json").write_text(json.dumps(dict(phase=phase, status="ok", drift=[], outputs_sha256=files)))
    return root


def test_external_network_all_endpoints_without_local_road_data(external, monkeypatch):
    # Shared reviewed standards are allowed. No local road tables, decisions, forecasts or ledgers are.
    blocked = [ROOT / x for x in ("data/raw", "data/processed", "data/prediction_v2", "data/prediction_v3_1",
               "databases", "results/research/knowledge_v4_1", "results/research/prediction_v3_1",
               "results/research/decision_v3", "data/operational_inputs/h1", "data/operational_inputs/h2",
               "data/operational_inputs/pcst_candidate_pools.json.gz", "archive")]
    for obj, name in [(Path, "open"), (pd, "read_csv"), (pd, "read_parquet")]:
        original = getattr(obj, name)

        def guard(p, *args, original=original, **kw):
            assert not any(Path(p).resolve().is_relative_to(base) for base in blocked), p
            return original(p, *args, **kw)

        monkeypatch.setattr(obj, name, guard)
    before = {f: sha256(f) for f in external.rglob("*") if f.is_file()}
    repository = ResearchRepository(data_root=external)
    with TestClient(create_research_v3_app(repository=repository)) as api:
        assert get(api, "health")["unit_count"] == 12
        meta = get(api, "network_meta")
        assert {r["route_id"] for r in meta["routes"]} == {"ORCHARD-11", "LAKE-28", "HILL-07"}
        assert meta["highway_grades"] == ["class_1", "expressway"]
        assert meta["budget_grid_yuan"] == [41000, 93500, 167000] and meta["default_budget_yuan"] == 93500
        assert {t["label"] for t in meta["treatment_catalog"]} == {"林道磨耗层", "沥青表处"}
        assert [p["package_id"] for p in meta["test_packages"]] == ["LAB_X"]
        for r in meta["routes"]:
            strip = get(api, "strip_map", route_id=r["route_id"], direction="E", lane="outer", budget_yuan=99500)
            assert len(strip["units"]) == 4 and strip["budget_yuan"] == 93500
            sid = strip["units"][0]["segment_id"]
            unit = get(api, "unit/" + quote(sid, safe=""))
            assert unit["segment_id"] == sid and unit["prediction"]["target_year"] == 2034
            assert unit["prediction"]["tau_crit"] == 88 and unit["provenance"]["source_record_ids"][0].startswith("OBS-")
            response = api.post(BASE + "counterfactual_voi", json=dict(segment_id=sid, selected_packages=["LAB_X"],
                                                                     assume_pass=True))
            assert response.status_code == 200
            assert response.json()["single_unit_cost_yuan"] == 140
            assert {t["treatment_id"] for t in response.json()["treatments"]} == {"LARCH", "BIRCH"}
            for scenario in meta["scenarios"]:
                ranks = get(api, "smaa_matrix", route_id=r["route_id"], scenario=scenario)
                assert ranks["rows"] and all(t["route_id"] == r["route_id"] for t in ranks["rows"])
        for mode in meta["gap_modes"]:
            frontier = get(api, "pareto_frontier", gap_mode=mode)
            assert frontier["selected"]["total_cost_yuan"] <= 93500 and frontier["selected"]["n_units"] > 0
            assert set(frontier["treatment_shares"]) <= {"LARCH", "BIRCH"}
        items = get(api, "ledgers")
        assert len(items) == 6
        for item in items:
            assert get(api, "ledgers/" + item["ledger_id"])["total"] == 1
            assert api.get(item["download_url"]).content == (repository.c / "ledgers" / item["filename"]).read_bytes()
    assert before == {f: sha256(f) for f in external.rglob("*") if f.is_file()}


def test_config_overlay_and_missing_or_drifted_release(external, tmp_path):
    config = tmp_path / "overlay.yaml"
    config.write_text(yaml.safe_dump(dict(data_root=str(external), display_budget_yuan=167000)))
    app = create_research_v3_app(config_path=config)
    assert get(TestClient(app), "network_meta")["default_budget_yuan"] == 167000
    with pytest.raises(ValueError, match="phase_a manifest"):
        ResearchRepository(data_root=tmp_path)
    bad = tmp_path / "manifest.json"
    for doc in [dict(status="failed"), dict(drift=["oops"]), dict(passed=False), dict(phase="C"),
                dict(status=None), dict(protected=[]), dict(phase=1), dict(outputs_sha256=[])]:
        bad.write_text(json.dumps(doc))
        with pytest.raises(ValueError, match="phase_a manifest"):
            ResearchRepository(data_root=external, config={"paths": {"phase_a": str(tmp_path)}})


def test_corrupt_or_misbound_archive_is_rejected(external, tmp_path):
    root = copytree(external, tmp_path / "network")
    phase = root / "results/research/decision_v3"
    anchors = phase / "standard_anchors.json"
    manifest = phase / "manifest.json"
    original = json.loads(manifest.read_text())
    anchor = json.loads(anchors.read_text())[0]
    anchors.write_text(json.dumps([anchor | {"line": anchor["line"] + 1}]))
    with pytest.raises(ValueError, match="hash mismatch"):
        ResearchRepository(data_root=root)
    original["outputs_sha256"][anchors.name] = sha256(anchors)
    manifest.write_text(json.dumps(original))
    with pytest.raises(ValueError, match="standard anchor"):
        ResearchRepository(data_root=root)


def test_cross_phase_pins_checked_before_loading(external, tmp_path):
    root = copytree(external, tmp_path / "network")
    path = root / "results/research/decision_v3/manifest.json"
    upstream = root / "results/research/knowledge_v4_1/manifest.json"
    doc = json.loads(path.read_text())
    doc["protected"] = {"inputs_sha256": {str(upstream.relative_to(root)): sha256(upstream)}}
    path.write_text(json.dumps(doc))
    upstream.write_text(upstream.read_text() + "\n")
    with pytest.raises(ValueError, match="hash mismatch: manifest.json"):
        ResearchRepository(data_root=root)


def test_missing_and_misaligned_trajectories(external, tmp_path):
    root = copytree(external, tmp_path / "network")
    path = root / "data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet"
    manifest = root / "results/research/prediction_v3_1/manifest.json"
    doc = json.loads(manifest.read_text())
    env = pd.read_parquet(path)
    sid = env.segment_id.iloc[0]

    def load(frame):
        frame.to_parquet(path)
        doc["outputs_sha256"][str(path.relative_to(root))] = sha256(path)
        manifest.write_text(json.dumps(doc))
        return ResearchRepository(data_root=root)

    partial = load(env[env.segment_id.ne(sid)])
    assert partial.unit(sid)["prediction"]["trajectory"] == []
    assert len(partial.unit(sid)["prediction"]["pci_standard"]["dots"]) == 20
    with pytest.raises(ValueError, match="IPCW"):
        load(env.assign(route_id="other"))
    with pytest.raises(ValueError, match="IPCW"):
        load(env.assign(target_year=env.as_of_year))
