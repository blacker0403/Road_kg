"""Eight-year paired paths and separate agency, road-user and carbon accounts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from pavement_knowledge.agent_v5.quality_targets import CARBON_SOURCE, EMISSIONS, TARGETS
from pavement_knowledge.core.economics import evaluate
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v3 import OUT as V3, load_catalog as v3_catalog
from pavement_knowledge.decision_v3.lcca_catalog import _cost, _risk, _validate, score_options
from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
from pavement_knowledge.decision_v3.tiered_queues import SafetyPreemptionQueue

from . import CONFIG, KEY, METHOD, OUT, ROOT, SOURCE, UNIT, load_catalog, load_config
from .copula_smaa_v4 import compare, replay, run_smaa
from .upstream_v4_adapter import load_upstream

PRIOR = "research_prior_or_scenario"
PROFILE = {"pci": "pci_standard", "rqi": "rqi", "rdi": "rdi", "sri": "sri", "pbi": "pbi", "pqi": "pqi"}


def validate_catalog(cfg, catalog):
    carbon = catalog["carbon"]
    if carbon["source"] != CARBON_SOURCE or carbon["he_2025"] != EMISSIONS or cfg["kpi_targets"] != TARGETS:
        raise ValueError("KPI or carbon source mismatch")
    support = pd.read_csv(ROOT / catalog["recovery_support"])
    support = support[support.cutoff.eq(catalog["support_cutoff"])].set_index(METHOD)
    if not support.index.is_unique:
        raise ValueError("Duplicate treatment support")
    old = v3_catalog()["treatments"]
    for key, spec in catalog["treatments"].items():
        _validate(spec)
        if any(spec[k] != old[key][k] for k in ("source_cell", "source_ref", "life_years",
                                                  "price_lo", "price_mid", "price_hi")):
            raise ValueError(f"Unmatched price or life: {key}")
        kind = spec["recovery_source_kind"]
        source = spec.get("proxy_treatment", key)
        row = support.loc[source]
        if pd.isna(row.point_estimate):
            if kind != PRIOR:
                raise ValueError(f"No empirical recovery: {key}")
        elif (kind != ("empirical_v3_2" if key == source else "empirical_v3_2_proxy")
              or spec["recovery"]["pci"] != row.point_estimate or spec["recovery_ci"] != [row.rho_lo, row.rho_hi]):
            raise ValueError(f"Unmatched v3.2 support: {key}")
        expected = "he_2025" if key in EMISSIONS else "category_scenario_range"
        if spec["carbon_source_kind"] != expected:
            raise ValueError(f"Unmatched emission basis: {key}")


def natural_paths(unit, rows, cfg):
    """Copy each released knot, then extrapolate from the origin-to-year-five secant."""
    h, n = cfg["planning_horizon"], cfg["horizon_years"]
    rows = rows.sort_values("horizon")
    if (not rows[UNIT].eq(unit[UNIT]).all() or rows.horizon.tolist() != list(range(1, h+1))
            or not rows.input_mode.eq(unit["input_mode"]).all() or not rows.as_of_year.eq(unit["as_of_year"]).all()
            or unit["pavement_type"] != "asphalt" or n < h):
        raise ValueError("Unmatched asphalt trajectory")
    curves = {}
    for k, field in PROFILE.items():
        if unit["input_mode"] == "pci_fallback" and k != "pci":
            if rows[field].notna().any():
                raise ValueError("Unexpected multi-index path for pci_fallback")
            continue
        origin = unit[field+"_t"]
        path = rows[field].to_numpy(float)
        if not (0 <= origin <= 100 and np.all((0 <= path) & (path <= 100))):
            raise ValueError(f"Missing or invalid origin/path for {k}")
        tail = path[-1] + np.arange(1, n-h+1)*(path[-1]-origin)/h
        curves[k] = np.r_[origin, path, np.clip(tail, 0, 100)]
    return curves


def retention(tau, life, alpha_m):
    if not (0 < life < np.inf and 0 < alpha_m < np.inf) or not np.all(np.isfinite(tau) & (np.asarray(tau) >= 0)):
        raise ValueError("Invalid service age, lifetime or exponent")
    return 1 - np.minimum(np.asarray(tau, float)/life, 1)**alpha_m


def treated_paths(base, spec, life, alpha_m, weights):
    n = len(base["pci"])-1
    t = np.arange(n+1)
    r = retention(t % life, life, alpha_m)
    # One-sided limits at renewal: the mean is the exact shared trapezoid endpoint.
    r[(t > 0) & (t % life == 0)] = 0.5
    if n % life == 0:
        r[-1] = 0.
    treated = {k: v+(100-v)*spec["recovery"].get(k, 0.)*r for k, v in base.items()}
    if "pqi" in base:
        treated["pqi"] = base["pqi"] + sum(weights[k]*(treated[k]-base[k]) for k in weights)
    return treated


def iri_from_rqi(values, grade, voc):
    a0, a1 = voc["expressway_class_1" if grade in ("expressway", "class_1") else "other"]
    # The inverse has physical support IRI >= 0. Saturate scores above RQI(0).
    rqi = np.clip(values, voc["rqi_floor"], 100/(1+a0))
    return np.maximum(0., np.log((100/rqi - 1)/a0)/a1)


def user_costs(unit, base, treated, life, cfg, catalog):
    """Positive users-only cash flows. Compute avoided VOC by differencing two present values."""
    ruc = catalog["ruc"]
    work, voc = ruc["work_zone"], ruc["voc"]
    n = cfg["horizon_years"]
    # Directional midpoint divided by half the two-way lane count.
    lane_flow = (unit["traffic_lo"] + unit["traffic_hi"])/unit["lane_count"]
    delay = np.zeros(n+1)
    delay[:n:life] = (lane_flow * work["hours_per_intervention"]/24 * work["delay_minutes_per_vehicle"]/60
                      * work["value_yuan_per_vehicle_hour"])
    user_basis = _cost(0., n, cfg, catalog, cfg["discount_rate"], PRIOR)
    user_basis.pop("omission_basis")

    def account(users):
        return evaluate(cost=dict(user_basis, users=users.tolist(), detour_differs=True))

    def operating(curves):
        # Split interior renewals before the nonlinear inverse and annual discounting.
        rqi = np.asarray(curves["rqi"])
        start, end = rqi[:-1].copy(), rqi[1:].copy()
        t = np.arange(life, n, life)
        end[t-1] = np.asarray(base["rqi"])[t]
        start[t] = 2*rqi[t] - end[t-1]
        iri = iri_from_rqi([start, end], unit["highway_grade"], voc).mean(axis=0)
        exposure = lane_flow * unit["length_m"]/1000 * voc["days_per_year"]
        return np.r_[0., iri * exposure * voc["incremental_yuan_per_vehicle_km_per_iri"]]

    has_voc = "rqi" in base
    delay_pv = float(account(delay)["pvc_yuan"])
    without = float(account(operating(base))["pvc_yuan"]) if has_voc else np.nan
    with_work = operating(treated) if has_voc else np.zeros(n+1)
    result = account(delay+with_work)
    return dict(ruc_scope="delay_and_roughness_voc" if has_voc else "delay_only_pci_fallback",
                lane_flow_scenario=lane_flow, delay_pvc_yuan=delay_pv, natural_voc_pvc_yuan=without,
                treated_voc_pvc_yuan=float(account(with_work)["pvc_yuan"]) if has_voc else np.nan,
                ruc_pvc_yuan=float(result["pvc_yuan"]), ruc_euac_yuan=float(result["euac_yuan"]),
                incremental_ruc_pvc_yuan=round(float(result["pvc_yuan"])-without, 2) if has_voc else delay_pv,
                users_yuan=json.dumps((delay+with_work).tolist()))


def carbon_account(method, area, cycles, catalog):
    spec, factors = catalog["treatments"][method], catalog["carbon"]
    kind = spec["carbon_source_kind"]
    if kind == "he_2025":
        bounds = np.repeat(np.asarray(factors[kind][method])[:, None], 2, axis=1)
    else:
        bounds = np.asarray(factors[kind][spec["carbon_category"]], float)
    if bounds.shape != (3, 2) or not np.all((0 <= bounds[:, 0]) & (bounds[:, 0] <= bounds[:, 1])):
        raise ValueError("Invalid stage carbon factors")
    kg = bounds * area * cycles / 1000
    result = dict(carbon_source_kind=kind, interventions=cycles)
    for j, bound in enumerate(("lo", "hi")):
        result[f"embodied_transport_kg_co2e_{bound}"] = kg[:2, j].sum()
        result[f"construction_kg_co2e_{bound}"] = kg[2, j]
        result[f"carbon_kg_co2e_{bound}"] = kg[:, j].sum()
    return result


def _cashflows(unit, evidence, spec, life, cfg, catalog):
    codes = json.loads(evidence["pretreatment_codes"])
    area = unit["area_m2"]
    pre = sum(catalog["pretreatments_per_m2"][c] for c in codes)
    ancillary = sum(catalog["ancillary_per_m2"].values())
    variable = {f"var_cost_{b}_yuan": round(area*(spec["price_"+b]+pre+ancillary), 2)
                for b in ("lo", "mid", "hi")}
    cost = variable["var_cost_"+cfg["cost_basis"]+"_yuan"]

    def agency(amount, setup):
        basis = _cost(amount, life, cfg, catalog, cfg["discount_rate"], spec["source_ref"], setup=setup)
        basis["omission_basis"] = "RUC accounted separately"
        return evaluate(cost=basis), basis["rebuild"]

    main, renewals = agency(cost, False)
    setup, _ = agency(spec["setup_yuan"], True)
    return dict(**variable, var_cost_yuan=cost, pretreatment_yuan=area*pre, ancillary_yuan=area*ancillary,
                setup_yuan=spec["setup_yuan"], setup_pvc_yuan=float(setup["pvc_yuan"]),
                setup_euac_yuan=float(setup["euac_yuan"]), residual_yuan=float(main["residual_yuan"]),
                agency_pvc_yuan=float(main["pvc_yuan"]), agency_euac_yuan=float(main["euac_yuan"]),
                lcca_euac_yuan=float(main["euac_yuan"]), renewal_cashflow_yuan=json.dumps(renewals))


def _encode(curves):
    return json.dumps({k: v.tolist() for k, v in curves.items()}, separators=(",", ":"))


def price_options(upstream, rankings, cfg, catalog):
    units = upstream.pool.units.set_index(UNIT, drop=False).to_dict("index")
    demand = rankings[rankings.weight_regime.eq(cfg["primary_regime"])].set_index(UNIT).expected_mri
    paths = upstream.paths[upstream.paths[UNIT].isin(units)]
    baseline = {}
    for (sid, model, scenario), frame in paths.groupby([UNIT, "model", "scenario"]):
        curves = natural_paths(units[sid], frame, cfg)
        baseline.setdefault(sid, []).append((model, scenario, curves, _encode(curves)))
    fields = ["route_id", "direction", "lane", "start_m", "end_m", "length_m", "area_m2", "source_record_id",
              "detail_id", "area_source", "input_mode", "as_of_year", "pavement_type", "highway_grade",
              "safety_recheck", "is_transition", "predecessor_id", "successor_id", "corridor_id",
              "corridor_length_m", "physical_pocket", "pci_standard_t", "sri_t", "traffic_lo", "traffic_hi",
              "traffic_source_record_id", "traffic_source_granularity", "lane_count"]
    rows, excluded = [], []
    for e in upstream.pool.evidence.to_dict("records"):
        sid, method = e[UNIT], e[METHOD]
        u, spec = units[sid], catalog["treatments"].get(method)
        if e["region"] not in cfg["epistemic"]["eligible_regions"]:
            reason = "excluded_evidence_region"
        elif u["is_special"]:
            reason = "L2_structure_review"
        elif not spec:
            reason = "L1_no_reference_price"
        elif pd.isna(u["area_m2"]):
            reason = "L2_missing_area"
        else:
            reason = None
        if reason:
            excluded.append((sid, method, e["region"], reason))
            continue
        life = spec["life_years"][{"lo": 0, "hi": 1}[cfg["life_case"]]]
        cycles = len(range(0, cfg["horizon_years"], life))
        profile = cfg["pqi_weights"][u["pavement_type"]][u["highway_grade"]]
        mri = demand.get(sid, np.nan)
        area = u["area_m2"]
        common = dict(**e, **{k: u[k] for k in fields}, name=spec["name"], price_ref=spec["source_ref"],
                      min_length_m=spec["min_length_m"], pocket_exempt_allowed=spec["pocket_exempt_allowed"],
                      restores_skid=spec["restores_skid"], service_life_years=life, cost_basis=cfg["cost_basis"],
                      recovery_source_kind=spec["recovery_source_kind"], expected_mri=mri,
                      recovery_source_id=spec.get("proxy_treatment", method), discount_rate=cfg["discount_rate"],
                      delta_risk_m2=_risk(u, spec["recovery"], cfg), evid_urgency_m2=area*mri/100*e["Bel_eff"],
                      legacy_risk_area_m2=area*u["pci_standard_prob_lt90_cdf"],
                      **_cashflows(u, e, spec, life, cfg, catalog), **carbon_account(method, area, cycles, catalog))
        for model, scenario, base, encoded in baseline[sid]:
            for mode, alpha in (("nonlinear", spec["alpha_m"]), ("linear", catalog["linear_ablation_alpha_m"])):
                treated = treated_paths(base, spec, life, alpha, profile)
                gains = {k: float(np.trapezoid(treated[k]-base[k])) for k in base}
                rows.append(dict(**common, model=model, scenario=scenario, retention_mode=mode, alpha_m=alpha,
                                 baseline_curves=encoded, treated_curves=_encode(treated),
                                 pci_gain_score_years=gains["pci"], delta_area_pqi_m2_yr=area*gains.get("pqi", np.nan)/100,
                                 **user_costs(u, base, treated, life, cfg, catalog)))
    return score_options(pd.DataFrame(rows), cfg), pd.DataFrame(excluded, columns=KEY+["region", "reason"])


def default_options(options, cfg):
    model, scenario = cfg["default_path"]
    return options[options.model.eq(model) & options.scenario.eq(scenario) & options.retention_mode.eq("nonlinear")]


def matched_frontier(primary, cfg):
    """Solve only the frozen two gap modes × budget grid, with mobilisation per section start."""
    rows = []
    for mode in cfg["gap_modes"]:
        frame = primary if mode == "allow_gap_bridging" else primary[~primary.is_transition]
        model = SectionalMILP(frame, cfg["mip_rel_gap"])
        for budget in cfg["budget_grid_yuan"]:
            queue = SafetyPreemptionQueue(model, budget, cfg)
            plan = queue.solve()
            d = model.selected(plan)
            spend = float(d.var_cost_yuan.sum() + d.charged_setup_yuan.sum())
            if not np.isclose(plan.spend, spend, atol=1e-6, rtol=0) or spend > budget+1e-6:
                raise ValueError("Agency commitment mismatch")
            rows.append(dict(gap_mode=mode, budget_yuan=budget, agency_spend_yuan=spend,
                             agency_pvc_yuan=round(d.agency_pvc_yuan.sum()+d.loc[d.is_start, "setup_pvc_yuan"].sum(), 2),
                             agency_euac_yuan=round(d.agency_euac_yuan.sum()+d.loc[d.is_start, "setup_euac_yuan"].sum(), 2),
                             carbon_kg_co2e_lo=d.carbon_kg_co2e_lo.sum(), carbon_kg_co2e_hi=d.carbon_kg_co2e_hi.sum(),
                             mip_gap=plan.gap, n_units=len(d), n_sections=int(d.is_start.sum()),
                             selected_keys=json.dumps(d[KEY].values.tolist(), separators=(",", ":")),
                             **{"share_"+k: d[METHOD].eq(k).mean() for k in sorted(primary[METHOD].unique())}))
    return pd.DataFrame(rows)


def _sections(options):
    """Enumerate legal contiguous endpoints, charging exactly one setup per isolated section."""
    model = SectionalMILP(options)
    o = model.o
    score = o.net_benefit_m2.to_numpy()
    start_cost = o.setup_penalty_m2.to_numpy()
    methods = o[METHOD].to_numpy()
    sections = {}
    for first, shortest in model.windows.items():
        value, cost = -start_cost[first], model.cost[model.n+first]
        i = first
        while i is not None:
            value += score[i]
            cost += model.cost[i]
            if i >= shortest[-1] and not model.transition[i]:
                endpoints = (model.ids[first], model.ids[i])
                sections.setdefault(methods[first], {})[endpoints] = (value, cost)
            i = model.next.get(i)
    return sections


def _dominance_rows(version, options, grid, methods, catalog):
    groups = {k: g.set_index(UNIT) for k, g in options[~options.is_transition].groupby(METHOD)}
    sections = _sections(options)
    choices = grid.selected_keys.map(json.loads)
    for key, x in groups.items():
        spec = methods[key]
        same_recovery, identical, better, section_wins = [], [], {}, {}
        for other, frame in groups.items():
            if other == key:
                continue
            rival = methods[other]
            if spec["recovery"] == rival["recovery"]:
                same_recovery.append(other)
                fields = ["price_lo", "price_mid", "price_hi", "life_years", "setup_yuan",
                          "min_length_m", "alpha_m", "restores_skid", "pocket_exempt_allowed"]
                if all(spec.get(k) == rival.get(k) for k in fields):
                    identical.append(other)
            if spec["restores_skid"] and not rival["restores_skid"]:
                continue
            idx = x.index.intersection(frame.index)
            a, b = x.loc[idx], frame.loc[idx]
            wins = (b.net_benefit_m2 > a.net_benefit_m2) & (b.var_cost_yuan <= a.var_cost_yuan)
            if wins.any():
                better[other] = int(wins.sum())
            n = sum(alt[0] > score+1e-9 and alt[1] <= cost
                    for ends, (score, cost) in sections.get(key, {}).items()
                    if (alt := sections.get(other, {}).get(ends)) is not None)
            if n:
                section_wins[other] = int(n)
        counts = choices.map(lambda cell: sum(method == key for _, method in cell))
        if not np.allclose(counts/grid.n_units, grid["share_"+key], atol=1e-12, rtol=0):
            raise ValueError(f"Selection share mismatch: {key}")
        selected = int(counts.gt(0).sum())
        source = catalog["treatments"][key]["recovery_source_kind"]
        yield dict(version=version, treatment_id=key, name=spec["name"], selected_cells=selected,
                   grid_cells=len(grid), selected_fraction=f"{selected}/{len(grid)}", selected_unit_rows=int(counts.sum()),
                   candidate_options=len(x), same_recovery="|".join(same_recovery),
                   identical_agency_and_recovery_parameters="|".join(identical),
                   unit_dominators=json.dumps(better, sort_keys=True), legal_sections=len(sections.get(key, {})),
                   section_dominators_including_setup=json.dumps(section_wins, sort_keys=True),
                   mean_net_benefit_m2=x.net_benefit_m2.mean(), mean_variable_yuan=x.var_cost_yuan.mean(),
                   mean_agency_euac_yuan=x.lcca_euac_yuan.mean(), recovery_source_kind=source,
                   recovery_identifiability=("observational_PCI_only" if source == "empirical_v3_2"
                                             else "non_identifiable_method_specific_recovery"))


def dominance_audit(primary, frontier, catalog):
    old = pd.read_parquet(V3 / "unit_treatment_lcca.parquet")
    grid = pd.read_csv(V3 / "pareto_budget_frontier.csv")
    if not grid[["gap_mode", "budget_yuan"]].equals(frontier[["gap_mode", "budget_yuan"]]):
        raise ValueError("Unmatched budget grid")
    return pd.DataFrame([*_dominance_rows("v3", old, grid, v3_catalog()["treatments"], catalog),
                         *_dominance_rows("v4", primary, frontier, catalog["treatments"], catalog)])


def _json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)+"\n")


def materialize(output_dir=None):
    target = Path(output_dir if output_dir is not None else OUT).resolve()
    release = OUT.parent.resolve()
    if target.is_relative_to(release) or (target.exists() and (not target.is_dir() or any(target.iterdir()))):
        raise ValueError("D1 replay requires an empty isolated --output-dir outside the decision release")
    cfg, catalog = load_config(), load_catalog()
    data = load_upstream(cfg, catalog)
    validate_catalog(cfg, catalog)
    appendix = replay(cfg)
    rankings, matrices = run_smaa(data.pool.candidates, cfg, data.fit)
    paired, summary = compare(rankings, cfg)
    options, excluded = price_options(data, rankings, cfg, catalog)
    primary = default_options(options, cfg)
    frontier = matched_frontier(primary, cfg)
    audit = dominance_audit(primary, frontier, catalog)
    metadata = cfg["metadata"] | dict(version="decision_v4/D1", seed=cfg["seed"], samples=cfg["smaa_samples"],
        horizon_years=cfg["horizon_years"], planning_horizon=cfg["planning_horizon"], default_path=cfg["default_path"],
        agency_basis="variable per unit plus setup per section start, renew before horizon, linear salvage",
        recovery_basis="PCI support where tagged, remaining fractions and alpha_m are scenarios",
        ruc_basis="unit scenario only, delay per intervention plus IRI-dependent VOC. Do not sum delays over a shared work zone.",
        extrapolation="origin-to-year-5 slope by index, clipped to [0, 100]",
        dominance_basis="strictly higher scalar net score, no greater upfront cost, preserve skid restoration. Unit: no setup. Section: same endpoints with connectors, one setup. Local comparisons only.",
        carbon_basis="production + transport + construction per treatment and renewal, no ancillary factors",
        option_rows=len(options), primary_options=len(primary), budget_cells=len(frontier))
    dependencies = [*(SOURCE/name for name in ("__init__.py", "upstream_v4_adapter.py", "copula_smaa_v4.py", "lcca_v4.py")),
                    CONFIG/"decision_v4.yaml", CONFIG/"treatment_lcca_v4.yaml",
                    ROOT/"tests/decision_v4/test_d4_upstream_and_smaa.py", ROOT/"tests/decision_v4/test_d4_lcca.py",
                    ROOT/"src/pavement_knowledge/agent_v5/quality_targets.py",
                    *(SOURCE.parent/"decision_v3"/name for name in ("__init__.py", "network_decision_adapter.py",
                      "integrity.py", "smaa_full_archive.py", "lcca_catalog.py", "sectional_milp.py", "tiered_queues.py"))]
    metadata["code_sha256"] = {str(p.relative_to(ROOT)): sha256(p) for p in dependencies if p.suffix == ".py"}
    metadata["config_sha256"] = {str(p.relative_to(ROOT)): sha256(p) for p in dependencies if p.suffix == ".yaml"}
    metadata["inputs_sha256"] = data.inputs
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as work:
        out = Path(work)
        _json(out/"upstream_delta.json", data.delta)
        _json(out/"cement_audit.json", data.cement)
        _json(out/"appendix_d_replay.json", appendix)
        _json(out/"smaa_v4_vs_v3.json", summary)
        paired.to_csv(out/"smaa_v4_rankings.csv", index=False)
        pd.concat(matrices, names=["weight_regime", UNIT]).reset_index().to_parquet(
            out/"smaa_v4_rank_acceptability.parquet", index=False, compression="zstd")
        options.to_parquet(out/"lcca_v4_options.parquet", index=False, compression="zstd")
        excluded.to_csv(out/"excluded_options.csv", index=False)
        frontier.to_csv(out/"matched_frontier.csv", index=False)
        audit.to_csv(out/"dominance_audit.csv", index=False)
        metadata["outputs_sha256"] = {p.name: sha256(p) for p in out.iterdir()}
        _json(out/"provenance.json", metadata)
        # Atomic directory publication cannot overwrite an existing non-empty run.
        out.rename(target)
    print(f"D1: {len(data.pool.candidates)} candidates, {len(paired)} rankings, "
          f"{len(primary)} primary options, {len(options)} scenario rows, {len(frontier)} budget cells")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Replay D1 without replacing pinned outputs")
    parser.add_argument("--output-dir", type=Path, required=True)
    materialize(parser.parse_args().output_dir)
