"""Paired reference paths. Costs are in yuan and performance integrals use score-years."""
import json
from math import isfinite

import numpy as np
import pandas as pd

from pavement_knowledge.core.economics import compare_life, evaluate

from . import LANE, METHOD, UNIT

RISK = "delta_risk_m2"
AREA = "delta_area_pqi_m2_yr"
URGENCY = "evid_urgency_m2"
OBJECTIVES = (RISK, AREA, URGENCY)
SCORE = "net_benefit_m2"
LEGACY = "legacy_risk_area_m2"
INDICES = ("pci", "rqi", "sri", "rdi")


def untreated(unit, cfg):
    """Use the paired natural PCI trajectory directly, starting at the observed origin."""
    years = cfg["horizon_years"]
    curves = {}
    for index in INDICES:
        prefix = "pci_standard" if index == "pci" else index
        start = unit.get(prefix+"_t")
        if pd.isna(start) or (unit["input_mode"] == "pci_fallback" and index != "pci"):
            continue
        next_score = unit.get(prefix+"_q50")
        loss = cfg["annual_loss"][index]
        path = [start]
        if index == "pci":
            for t in range(1, years+1):
                value = unit.get(f"ipcw_pci_{t}")
                if pd.isna(value):
                    break
                path.append(min(path[-1], value))
            if len(path) > 1:
                loss = (start-path[-1])/(len(path)-1)
            elif pd.notna(next_score):
                path.append(min(start, next_score))
        elif pd.notna(next_score):
            path.append(next_score)
        while len(path) <= years:
            path.append(path[-1]-loss)
        curves[index] = np.clip(path, 0, 100).tolist()
    if "pci" in curves:
        assert np.all(np.diff(curves["pci"]) <= 1e-6)
    return curves


def _treated(baseline, recovery, life):
    # At an interior renewal, average pre- and post-work values for trapezoidal integration.
    # At the horizon no renewal is purchased. The last observation is the left limit.
    n = len(next(iter(baseline.values()))) - 1
    retention = np.array([1-(t % life)/life if t % life else (1. if t == 0 else 0. if t == n else .5)
                          for t in range(n+1)])
    return {k: (np.array(path) + (100-np.array(path))*recovery[k]*retention).tolist()
            for k, path in baseline.items()}


def _cost(initial, life, cfg, catalog, discount, ref, *, setup=False):
    n = cfg["horizon_years"]
    renewals = [initial if t % life == 0 and t < n else 0. for t in range(n+1)]
    # Mobilisation has no salvage. Each repeated work cycle requires a new mobilisation.
    return dict(evidence=ref, price_basis=catalog["price_basis"], comparable=True, review_status="synthetic",
                years=n, discount=discount, initial=0. if setup else initial,
                rebuild=[0.]*(n+1) if setup else [0., *renewals[1:]],
                maintenance=renewals if setup else [0.]*(n+1), last_life=n if setup else life,
                detour_differs=False, omission_basis="同绕行条件情景，缺少差异化使用者费用")


def _risk(u, recovery, cfg):
    spec = cfg["risk"]
    terms = [(spec["probability_weight"], u["pci_standard_prob_lt90_cdf"], recovery["pci"])]
    for key, threshold, raw, index in [
        ("skid_weight", spec["skid_target"], u.get("sri_t"), "sri"),
        ("condition_weight", spec["pci_threshold"], u.get("pci_standard_q10", u["pci_standard_t"]), "pci"),
    ]:
        if pd.notna(raw):
            terms.append((spec[key], np.clip((threshold-raw)/spec["deficit_span"], 0, 1), recovery[index]))
    return u["area_m2"] * sum(w*d*f for w, d, f in terms)/sum(w for w, _, _ in terms)


def _gain(unit, cfg, baseline, treated, result):
    # PBI (the bump index) is held unchanged. The Appendix A benefit index is a separate quantity.
    profile = cfg["pqi_weights"].get(unit["pavement_type"], {}).get(unit["highway_grade"])
    if (not profile or unit["input_mode"] == "pci_fallback" or not set(profile)-{"pbi"} <= baseline.keys()
            or ("pbi" in profile and pd.isna(unit.get("pbi_t")))):
        return np.nan
    if "components" in result:
        gains = {k: float(r["gain_area"]) for k, r in result["components"].items()}
    else:
        gains = {k: np.trapezoid(np.array(treated[k])-baseline[k]) for k in baseline}
    return unit["area_m2"] * sum(profile.get(k, 0.)*g for k, g in gains.items()) / 100


def _codes(row):
    values = row.get("pretreatment_codes", [])
    if isinstance(values, str):
        values = json.loads(values)
    if not isinstance(values, (list, tuple, np.ndarray)) or len(set(values)) != len(values):
        raise ValueError("Invalid pretreatment codes")
    return list(values)


def _validate(spec):
    lo, hi = spec["life_years"]
    prices = [spec["price_"+k] for k in ("lo", "mid", "hi")]
    recovery = spec["recovery"]
    if (not (type(lo) is type(hi) is int and 0 < lo <= hi)
            or not (0 < prices[0] <= prices[1] <= prices[2] < np.inf)
            or not (0 <= spec["setup_yuan"] < np.inf and 0 <= spec["min_length_m"] < np.inf)
            or not all(0 <= recovery[k] <= 1 for k in INDICES)):
        raise ValueError("Invalid recovery, service life, length or price bounds")


def price_options(pool, rankings, cfg, catalog, *, gamma=None, discount=None, life_case="lo", cost_basis=None):
    """Price every licensed research scenario once. Return rejected pairs with explicit reasons."""
    gamma = cfg["gamma_green"] if gamma is None else gamma
    discount = cfg["discount_rate"] if discount is None else discount
    basis = cost_basis or cfg["cost_basis"]
    methods = catalog["treatments"]
    ancillary = sum(catalog["ancillary_per_m2"].values())
    pretreat = catalog["pretreatments_per_m2"]
    setups = {}
    for key, spec in methods.items():
        _validate(spec)
        life = spec["life_years"][{"lo": 0, "hi": 1}[life_case]]
        setups[key] = evaluate(cost=_cost(spec["setup_yuan"], life, cfg, catalog, discount,
                                          spec["source_ref"], setup=True))
    units = pool.units.set_index(UNIT).to_dict("index")
    rows, rejected = [], []
    permitted = set(cfg["epistemic"]["strict_pos_regions"]) | set(cfg["epistemic"]["eligible_regions"])
    if permitted & {"NEG", "BND_L1_MISSING"}:
        raise ValueError("Ineligible hard evidence region")
    if not 0 <= gamma <= 1:
        raise ValueError("Invalid green credit multiplier")
    if any(not 0 <= value < np.inf for value in [*catalog["ancillary_per_m2"].values(), *pretreat.values()]):
        raise ValueError("Invalid ancillary or pretreatment rate")
    for sid, group in pool.evidence.groupby(UNIT, sort=True):
        u = units[sid]
        if u["is_special"]:
            continue
        area = u["area_m2"]
        mri = np.nan if u["is_transition"] else float(rankings.at[sid, "expected_mri"])
        baseline, schemes, records = untreated(u, cfg), {}, {}
        for e in group.to_dict("records"):
            key = e[METHOD]
            spec = methods.get(key)
            codes = _codes(e)
            reason = None
            if e["region"] not in permitted:
                reason = "excluded_evidence_region"
            elif spec is None:
                reason = "no_reference_price"
            elif pd.isna(area):
                reason = "missing_quantity"
            elif "pavement_types" in spec and u["pavement_type"] not in spec["pavement_types"]:
                reason = "outside_price_pavement_scope"
            elif (e.get("requires_pretreatment", False) or e["region"] == "POS_PRETREAT") and not codes:
                reason = "unknown_pretreatment"
            elif set(codes)-pretreat.keys():
                reason = "unpriced_pretreatment"
            if reason:
                rejected.append((sid, key, e["region"], reason))
                continue
            life = spec["life_years"][{"lo": 0, "hi": 1}[life_case]]
            recovery = spec["recovery"]
            pre = sum(pretreat[k] for k in codes)
            credit = gamma * spec.get("rap_credit_per_m2", 0.)
            variable = {f"var_cost_{b}_yuan": round(area*(spec["price_"+b]+pre+ancillary-credit), 2)
                        for b in ("lo", "mid", "hi")}
            cost = variable[f"var_cost_{basis}_yuan"]
            if not isfinite(cost) or variable["var_cost_lo_yuan"] <= 0:
                raise ValueError("Invalid net treatment cost")
            treated = _treated(baseline, recovery, life) if baseline else {}
            response = None
            if set(baseline) == set(INDICES):
                response = dict(kind="paired_response", evidence=spec["source_ref"], review_status="synthetic",
                                baseline=baseline, treated=treated, weights=cfg["benefit_weights"])
            schemes[key] = dict(cost=_cost(cost, life, cfg, catalog, discount, spec["source_ref"]), response=response)
            setup = setups[key]
            records[key] = dict(segment_id=sid, treatment_id=key, name=spec["name"],
                                baseline_curves=json.dumps(baseline, separators=(",", ":")),
                                treated_curves=json.dumps(treated, separators=(",", ":")),
                                renewal_cashflow_yuan=json.dumps(schemes[key]["cost"]["rebuild"]),
                                response_kind="parametric_scenario",
                                **{k: u.get(k) for k in [*LANE, "start_m", "end_m", "length_m", "area_m2",
                                   "source_record_id", "detail_id", "area_source", "highway_grade", "pavement_type",
                                   "spatial_block_id", "safety_recheck", "is_transition", "predecessor_id",
                                   "successor_id", "corridor_id", "corridor_start_m", "corridor_end_m",
                                   "corridor_length_m", "physical_pocket",
                                   "ood_warning_level", "pci_standard_t", "sri_t", "pci_standard_prob_lt90_cdf"]},
                                region=e["region"], Bel_eff=e["Bel_eff"], expected_mri=mri,
                                l2_missing=e.get("l2_missing"), pretreatment_codes=json.dumps(codes),
                                price_ref=spec["source_ref"], price_proxy=spec.get("price_proxy", ""),
                                main_cost_yuan=area*spec["price_"+basis], pretreatment_yuan=area*pre,
                                ancillary_yuan=area*ancillary, green_credit_yuan=area*credit,
                                gamma_green=gamma, discount=discount, service_life_years=life,
                                min_length_m=spec["min_length_m"], setup_yuan=spec["setup_yuan"],
                                setup_pvc_yuan=float(setup["pvc_yuan"]), setup_euac_yuan=float(setup["euac_yuan"]),
                                pocket_exempt_allowed=spec.get("pocket_exempt_allowed", False),
                                restores_skid=spec["restores_skid"], cost_basis=basis, var_cost_yuan=cost, **variable,
                                **{RISK: _risk(u, recovery, cfg), LEGACY: area*u["pci_standard_prob_lt90_cdf"],
                                   URGENCY: area*mri/100*e["Bel_eff"]})
        if not schemes:
            continue
        for key, result in compare_life(schemes).items():
            row = records[key]
            response = schemes[key]["response"]
            treated = response["treated"] if response else (
                _treated(baseline, methods[key]["recovery"], row["service_life_years"]) if baseline else {})
            gain = _gain(u, cfg, baseline, treated, result)
            row.update(lcca_pvc_yuan=float(result["pvc_yuan"]), lcca_euac_yuan=float(result["euac_yuan"]),
                       residual_yuan=float(result["residual_yuan"]), lcca_pw_yuan=float(result["pw_yuan"]),
                       appendix_a_pbi_benefit=result["pbi_benefit"], lcca_gaps=json.dumps(result["gaps"]),
                       delta_area_pqi_m2_yr=gain, pqi_gain_available=pd.notna(gain))
            rows.append(row)
    if rows:
        options = score_options(pd.DataFrame(rows), cfg)
    else:
        # Preserve queue and frontier schemas even on an entirely unpriced network.
        options = pool.units.iloc[:0].copy()
        for col in (METHOD, "price_proxy", "cost_basis", "l2_missing"):
            options[col] = pd.Series(dtype=str)
        for col in (*OBJECTIVES, SCORE, LEGACY, "min_length_m", "var_cost_yuan", "lcca_pvc_yuan",
                    "lcca_euac_yuan", "setup_yuan", "setup_pvc_yuan", "setup_euac_yuan", "setup_penalty_m2"):
            options[col] = pd.Series(dtype=float)
        options["restores_skid"] = pd.Series(dtype=bool)
        options["pocket_exempt_allowed"] = pd.Series(dtype=bool)
    options.attrs["cost_basis"] = basis
    return options, pd.DataFrame(rejected, columns=[UNIT, METHOD, "region", "reason"])


def score_options(options, cfg):
    o = options.copy()
    weights = cfg["objective"]
    # Only demand endpoints earn programme credit. Connecting segments cost money and
    # retain their modelled gains in the raw columns for separate engineering review.
    o[SCORE] = (weights["risk_weight"]*o[RISK] + weights["area_weight"]*o[AREA].fillna(0)/cfg["horizon_years"]
                + weights["urgency_weight"]*o[URGENCY]).where(~o.is_transition, 0.)
    o[SCORE] -= weights["euac_penalty_m2_per_yuan"] * o.lcca_euac_yuan
    o["setup_penalty_m2"] = weights["euac_penalty_m2_per_yuan"] * o.setup_euac_yuan
    return o


def eligible(options, cfg, *, regions=None, threshold=0., length_case="primary", catalog=None):
    if options.empty:
        return options.copy()
    regions = cfg["epistemic"]["eligible_regions"] if regions is None else regions
    o = options.loc[options.region.isin(regions) & options.Bel_eff.ge(threshold)].copy()
    if length_case == "unit":
        o["min_length_m"] = 0.
    elif length_case == "long":
        o["min_length_m"] = o[METHOD].map({k: v.get("sensitivity_length_m", v["min_length_m"])
                                           for k, v in catalog["treatments"].items()})
    elif length_case != "primary":
        raise ValueError("Unknown length case")
    return o.reset_index(drop=True)
