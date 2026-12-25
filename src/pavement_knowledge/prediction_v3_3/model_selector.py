"""Deterministic P3 policy. The standards describe modelling criteria, not a winning estimator."""
from hashlib import sha256
from io import BytesIO
import json
from typing import Literal

import numpy as np
import pandas as pd

from . import CFG, META, ROOT

ANNUAL = "annual_v3_3"
AGE = "appendix_c_modified_s_age"
MECHANISTIC = "mechanistic_multi_index_v3_3"
DATA = ROOT / "data/prediction_v3_3"
MANIFEST = ROOT / "results/research/prediction_v3_3/manifest.json"
ANNUAL_FILE = "operational_annual_2025_v3_3.parquet"
MULTI_FILE = "operational_5yr_multi_index_v3_3.parquet"
METRICS = {"PCI": "pci_standard", "RQI": "rqi", "RDI": "rdi", "SRI": "sri", "PQI": "pqi"}
GROWTH = ("baseline", "low", "medium", "high")
JOINT_ADJUSTMENT = {
    "scope": "full_5 operational only, pci_fallback has no joint probability",
    "formula": "joint_any_exceed_prob = max(joint_any_exceed_prob_raw, prob_lt_threshold)",
    "raw": "global Gaussian rank copula frequency of PCI < 92 or min(RQI,RDI,SRI) < 90",
    "lower_bound": "hierarchically calibrated P(PCI < 90), a subset of the joint event",
    "interpretation": "minimum upward correction for subset coherence, no recalibration of other events",
}
STANDARD = "JTG/T 5310-2026 §5.5"
APPENDIX = STANDARD + " · JTG 5421-2018 附录 C"
ROUTES = {
    name: dict(selected_model=name, selection_rationale=why, normative_basis=basis)
    for name, why, basis in [
        (ANNUAL, "年度观测预警，ThreeState、非对称风险 CQR、降级风险校准，全样本分状态高斯未胜全局高斯。",
         STANDARD),
        (AGE, "按实测路龄锚定，内置路网九窗 PCI/PQI RMSE 3.3404/1.3443，满分起点可衰减。",
         APPENDIX + " 式(C.2.5-1)"),
        (MECHANISTIC, "交通或结构荷载压力测试、五估计量 IPCW，路龄与荷载系数为正，PCI 偏差 −1.17 分。",
         APPENDIX + " C.2.1、C.2.4(2)"),
        ("regional_markov", "缺可用路龄，按本项目相邻年转移估计。", APPENDIX + " C.2.4"),
        ("regional_stratified", "有路龄单元采用修正 S，缺龄单元采用项目内 Markov。", APPENDIX + " 式(C.2.5-1)"),
        ("appendix_c_exponential", "缺可用路龄，按本项目配对标定指数衰减。", APPENDIX + " 式(C.2.5-2)"),
        ("regional_persistence", "缺少本地同址相邻年配对，仅作持平初筛。", STANDARD + ".2"),
        ("prediction_v3_2", "单元潜在状态与假设养护情景，隔离诊断。", STANDARD + ".3"),
    ]
}
ROUTES[ANNUAL].update(research_reference_basis="JTG 5210-2018 表4.0.2 注1（待审核研究参照）",
                      normative_review_status="pending_review")


def select_model(horizon_years: int, *, source: Literal["road_kg_default", "project_parquet"] = "road_kg_default",
                 traffic_growth: Literal["baseline", "low", "medium", "high"] = "baseline",
                 stress_test: bool = False, ipcw: bool = False, has_age: bool = False, years_available: int = 0,
                 diagnostic: Literal["latent_noise", "counterfactual_treatment"] | None = None,
                 prefer_exponential: bool = False) -> dict:
    """Local support takes precedence over built-in-network skill estimates."""
    if (type(horizon_years) is not int or not 1 <= horizon_years <= 5 or traffic_growth not in GROWTH
            or source not in ("road_kg_default", "project_parquet")
            or type(years_available) is not int or years_available < 0
            or any(type(flag) is not bool for flag in (stress_test, ipcw, has_age, prefer_exponential))
            or diagnostic not in (None, "latent_noise", "counterfactual_treatment")):
        raise ValueError("Invalid prediction selection")
    if diagnostic:
        if source != "road_kg_default":
            raise ValueError("The isolated PCI diagnostic cannot consume regional projects")
        return ROUTES["prediction_v3_2"] | dict(status="advisory_diagnostic_only", diagnostic=diagnostic)
    if source == "project_parquet":
        if years_available < 2:
            return ROUTES["regional_persistence"] | dict(data_status="insufficient_local_pairs",
                                                         uncertainty="HIGH_UNSEEN_ROUTE_MODE")
        name = AGE if has_age else ("appendix_c_exponential" if prefer_exponential else "regional_markov")
    elif horizon_years == 1:
        name = ANNUAL
    else:
        name = MECHANISTIC if stress_test or ipcw or traffic_growth in ("medium", "high") else AGE
    return ROUTES[name].copy()


def _local_markov(x, y, current, horizon):
    """Markov reward process. Accumulate observed positive losses per state, including within-grade losses."""
    from pavement_knowledge.core.forecast_primitives import StateSpaceSpec, encode_states
    from .engineering_metrics import GRADES

    spec = StateSpaceSpec("regional", GRADES, (90, 80, 70, 60))
    a, b, start = (encode_states(v, spec) for v in (x, np.minimum(x, y), current))
    n = spec.n_states
    counts = np.bincount(a*n+b, minlength=n*n).reshape(n, n)
    mass = counts.sum(1)
    transition = np.divide(counts, mass[:, None], out=np.eye(n), where=mass[:, None] > 0)
    loss = np.maximum(x-y, 0)
    reward = np.divide(np.bincount(a, weights=loss, minlength=n), mass,
                       out=np.full(n, loss.mean()), where=mass > 0)
    total, scores = np.zeros(n), []
    for _ in range(horizon):
        total = reward + transition @ total
        scores.append(np.maximum(0., current-total[start]))
    return np.column_stack(scores)


def regional_forecast(history: pd.DataFrame | list[dict], *, metric: str, origin: int, horizon_years: int,
                      prefer_exponential=False, by_identity=False):
    """Use the same eligible series as the adapter for both fitting and serving."""
    from ..agent_v6.domain_adapter import _SERIES_KEY, _series_groups
    from .appendix_c_benchmark import anchored_curve, legacy, modified_s_age
    from scipy.optimize import least_squares

    if metric not in METRICS:
        raise ValueError("Unsupported forecast metric")
    if isinstance(history, pd.DataFrame):
        frame = history.rename(columns={"as_of_year": "year", "route_id": "route"})
        frame = frame.reindex(columns=[*_SERIES_KEY, "year", "value", "service_age_years",
                                       "available_year", "quality_blocked"])
        history = frame.astype(object).where(frame.notna(), None).to_dict("records")
    units, pairs, years = {}, [], set()
    for identity, _, _, _, usable in _series_groups(history, origin):
        if any(not 0 <= row["value"] <= 100 for row in usable.values()):
            raise ValueError("Invalid regional score")
        years.update(usable)
        pairs.extend((row["value"], usable[y+1]["value"], row.get("service_age_years"))
                     for y, row in usable.items() if y+1 in usable)
        if origin in usable:
            key = identity if by_identity else identity[0]
            if key in units:
                raise ValueError("Ambiguous segment ID, use by_identity=True")
            units[key] = usable[origin]
    age = np.array([r.get("service_age_years") for r in units.values()], float)
    aged = np.isfinite(age) & (age >= 0)
    x, y, t = np.asarray(pairs, float).reshape(-1, 3).T
    known = np.isfinite(t) & (t >= 0)
    n_age = int(aged.sum()) if known.any() else 0
    mixed = 0 < n_age < len(units)
    policy = select_model(horizon_years, source="project_parquet", years_available=(
        len(years) if pairs else 0), has_age=bool(n_age and n_age == len(units)),
        prefer_exponential=prefer_exponential)
    if mixed:
        policy = ROUTES["regional_stratified"] | dict(data_status="stratified")
    current = np.array([r["value"] for r in units.values()], float)
    steps = np.arange(1, horizon_years+1)
    name = policy["selected_model"]
    if not pairs:
        paths = np.broadcast_to(current[:, None], (len(current), len(steps)))
    else:
        if name == "appendix_c_exponential":
            params = legacy.calibrate("exponential", x, y, np.ones(len(x)))
            paths = legacy.curve("exponential", current[:, None], steps, params)
        else:
            paths = _local_markov(x, y, current, horizon_years)
        if name == AGE or mixed:
            # Same level + positive-loss objective as P2. Only fit the required
            # family, even when a regional sample cannot support four age knots.
            def residual(p):
                level = modified_s_age(t[known], *p)
                return np.r_[level-x[known], level-modified_s_age(t[known]+1, *p)
                             - np.maximum(x[known]-y[known], 0)]
            fit = min((least_squares(residual, initial, bounds=(0., np.inf))
                       for initial in ([.01, .1], [.001, .5], [.1, .05])), key=lambda r: r.cost)
            paths[aged] = anchored_curve("modified_s_age", current[aged, None], age[aged, None], steps,
                                         dict(a0=fit.x[0], a1=fit.x[1]))
    curves = {}
    counts = {}
    for j, segment in enumerate(units):
        used = (AGE if aged[j] else "regional_markov") if mixed else name
        counts[used] = counts.get(used, 0)+1
        override = dict(selected_model=used) if mixed else {}
        curves[segment] = [{"year": origin+h, metric.lower(): float(value), **override}
                           for h, value in enumerate(paths[j], 1)]
    policy["model_coverage_counts"] = counts
    return policy, curves


def _snapshot(filename, origin):
    """Validate and decode the very same bytes even if a new snapshot is published concurrently."""
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if (manifest.get("version") != "prediction_v3_3" or manifest.get("as_of_year") != origin
            or manifest.get("trained_through") != CFG["locked_origin"]):
        raise ValueError("Operational manifest version or cutoff mismatch")
    payload = (DATA/filename).read_bytes()
    digest = sha256(payload).hexdigest()
    if manifest.get("outputs_sha256", {}).get("data/prediction_v3_3/"+filename) != digest:
        raise ValueError("Operational snapshot SHA-256 mismatch")
    return BytesIO(payload), digest


def operational_forecast(selection: dict, *, metric: str, origin: int, horizon_years: int,
                         traffic_growth="baseline") -> dict:
    """Bind selection to the verified snapshot. Omit unsupported metric/segment pairs."""
    model = selection["selected_model"]
    annual = model == ANNUAL
    if (metric not in METRICS or origin != CFG["operational_origin"] or type(horizon_years) is not int
            or not 1 <= horizon_years <= 5 or traffic_growth not in GROWTH
            or model not in (ANNUAL, AGE, MECHANISTIC) or annual != (horizon_years == 1)
            or (model == AGE and traffic_growth in ("medium", "high"))):
        raise ValueError("Incompatible model, forecast origin, horizon or metric")
    i, result = METRICS[metric], metric.lower()
    filters = [("as_of_year", "=", origin), ("model", "=", model), ("horizon", "<=", horizon_years)]
    names = {"target_year": "year"}
    if annual:
        names.update({i+"_mean_forecast": result, i+"_q50": result+"_q50", i+"_conformal_lo": result+"_min",
                      i+"_conformal_hi": result+"_max", "joint_any_exceed_prob": "joint_any_exceed_prob"})
        if metric == "PCI":
            names["prob_lt_threshold"] = "prob_lt_threshold"
    else:
        names[i] = result
        filters.append(("scenario", "=", traffic_growth if model == MECHANISTIC else "baseline"))
        if model == MECHANISTIC:
            names.update({i+k: result+k for k in ("_min", "_max")})
    cols = ["segment_id", "input_mode", "horizon", "trained_through", *META, *names]
    if annual and metric != "PCI":
        cols.append("prob_lt_threshold")
    snapshot, digest = _snapshot(ANNUAL_FILE if annual else MULTI_FILE, origin)
    rows = pd.read_parquet(snapshot, columns=cols, filters=filters)
    if (rows.empty or not rows.trained_through.eq(CFG["locked_origin"]).all()
            or not rows.target_year.eq(origin+rows.horizon).all() or not rows.horizon.between(1, horizon_years).all()
            or rows.duplicated(["segment_id", "horizon"]).any()
            or not rows.groupby("segment_id").size().eq(horizon_years).all()
            or any(not rows[k].eq(v).fillna(False).all() for k, v in META.items())):
        raise ValueError("Invalid operational snapshot or incomplete paths")
    rows = rows.rename(columns=names).sort_values("horizon")
    full = rows.input_mode.eq("full_5")
    use = full | (metric == "PCI")
    if (not rows.loc[use, result].between(0, 100).all() or rows.loc[~use, result].notna().any()
            or annual and (not rows.prob_lt_threshold.between(0, 1).fillna(False).all()
                           or not rows.loc[full, "joint_any_exceed_prob"].between(0, 1).fillna(False).all()
                           or (rows.loc[full, "joint_any_exceed_prob"] < rows.loc[full, "prob_lt_threshold"]-1e-12).any()
                           or rows.loc[~full, "joint_any_exceed_prob"].notna().any())):
        raise ValueError("Inconsistent metric support or joint risk")
    curves = {}
    for record in rows.loc[use, ["segment_id", *names.values()]].to_dict("records"):
        segment = record.pop("segment_id")
        curves.setdefault(segment, []).append({k: v for k, v in record.items() if pd.notna(v)})
    selection.update(forecast_snapshot_sha256=digest, forecast_release_version="v3_3")
    return curves


def year1_coupling_audit(annual: pd.DataFrame, multi: pd.DataFrame) -> pd.DataFrame:
    """Signed gap = natural curve minus annual conditional mean. Keep both estimands intact."""
    from pavement_knowledge.prediction_v3_1 import INDICES, PCI

    keys = ["panel_row_id", "segment_id", "route_id", "as_of_year", "target_year", "input_mode", "trained_through"]
    if not annual.horizon.eq(1).all() or annual.segment_id.duplicated().any() or annual.empty:
        raise ValueError("Expected unique one-year observations")
    heads = [i+suffix for i in INDICES for suffix in ("_mean_forecast", "_q50", "_conformal_lo", "_conformal_hi")]
    observed = annual[keys+heads].copy()
    results = []
    for model in (AGE, MECHANISTIC):
        first = multi[multi.horizon.eq(1) & multi.scenario.eq("baseline") & multi.model.eq(model)]
        both = observed.merge(first[keys+list(INDICES)], how="outer", on=keys, validate="1:1", indicator=True)
        if not both._merge.eq("both").all():
            raise ValueError("Mismatched Year-1 cohorts")
        for i in INDICES:
            valid = both.input_mode.eq("full_5") | (i == PCI)
            cols = [i+"_mean_forecast", i+"_q50", i+"_conformal_lo", i+"_conformal_hi", i]
            if not both[cols].notna().eq(valid, axis=0).all().all():
                raise ValueError("Inconsistent Year-1 indicator support")
            for mode in (["all", "full_5", "pci_fallback"] if i == PCI else ["full_5"]):
                d = both[valid if mode == "all" else valid & both.input_mode.eq(mode)]
                if d.empty:
                    continue
                mean, q50, lo, hi, natural = (d[c].to_numpy(float) for c in cols)
                gap = natural-mean
                results.append(dict(model=model, indicator=i, stratum=mode, n=len(d),
                    origin=int(d.as_of_year.iloc[0]), target_year=int(d.target_year.iloc[0]),
                    annual_mean=mean.mean(), annual_q50_mean=q50.mean(), natural_mean=natural.mean(),
                    mean_gap=gap.mean(), mean_absolute_gap=np.abs(gap).mean(),
                    rms_gap=np.sqrt((gap**2).mean()), p95_absolute_gap=np.quantile(np.abs(gap), .95),
                    within_annual_cqr=((lo <= natural) & (natural <= hi)).mean(),
                    mean_gap_vs_q50=(natural-q50).mean(), **META))
    return pd.DataFrame(results)


def model_selection_matrix(results):
    """Reconcile the policy with P1/P2 receipts. Never optimise a fitted head against unsealed labels."""
    from .annual_model_v3_3 import PRED_S3_PATH, PRIMARY, PERSISTENCE

    p1, p2 = results/"p1", results/"p2"
    ladder = pd.read_csv(p1/"ablation.csv").set_index("model")
    archive = pd.read_csv(p1/"pred_s3_metrics.csv").set_index("model")
    loro = pd.read_csv(p1/"loro.csv")
    macro = loro.groupby("model")[["q50_mae", "mean_rmse"]].mean()
    legacy = pd.read_csv(PRED_S3_PATH.with_name("loro_route_generalization.csv"))
    old = legacy.query("split=='test' and regime=='all_operational' and mode=='unified_all_pci' "
                       "and indicator=='pci_standard' and scope=='macro'").set_index("model")
    m3 = "M3-KG-STMTN"
    scores = pd.read_csv(p2/"appendix_summary.csv")
    horizons = scores.groupby(["model", "scenario", "indicator"])[["mae", "rmse", "bias"]].mean()
    age = horizons.loc[AGE, "fixed", :]
    stress = horizons.loc[MECHANISTIC, "baseline", :]
    params = pd.read_csv(p2/"mechanistic_shrinkage.csv", float_precision="round_trip")
    fit = params[(params.trained_through == CFG["locked_origin"]) & (params.route_precision == 100)].iloc[0]
    copula = pd.read_csv(p2/"copula_bootstrap.csv")
    contrast = copula.query("stratum=='all' and reference=='global_gaussian' "
                            "and metric in ['pqi_crps','joint_brier']").set_index("metric")
    if (not ladder.n.eq(11052).all() or not archive.n.eq(11052).all()
            or not loro.groupby("model").held_route.nunique().eq(7).all()
            or old.loc[m3, "mae"] <= old.loc[PERSISTENCE, "mae"]
            or archive.loc[m3, "q50_mae"] <= ladder.loc["K1_v4_1", "q50_mae"]
            or macro.mean_rmse.idxmin() != PRIMARY or len(contrast) != 2 or not contrast.delta.gt(0).all()
            or not (fit.beta_age > 0 and fit.beta_esal > 0)
            or any(age.loc[i, "rmse"] > horizons.xs(i, level="indicator").rmse.min()
                   for i in ("pci_standard", "pqi"))):
        raise ValueError("The routing rationale needs review against changed empirical evidence")
    cases = [dict(horizon_years=h, traffic_growth=g) for h in range(1, 6) for g in GROWTH]
    cases.extend([dict(horizon_years=5, stress_test=True), dict(horizon_years=5, ipcw=True)])
    cases.extend(dict(horizon_years=5, source="project_parquet", years_available=n,
                      has_age=aged, prefer_exponential=exponential)
                 for n, aged, exponential in [(1, False, False), (2, True, False),
                                               (2, False, False), (2, False, True)])
    cases.extend(dict(horizon_years=1, diagnostic=kind) for kind in ("latent_noise", "counterfactual_treatment"))
    return dict(
        **META, evaluation=CFG["regime"], selection="policy_by_estimand_and_support",
        normative_basis={"JTG/T 5310-2026": "§5.5.2–5.5.5, PDF pp.21–22, retrospective framework",
                         "JTG 5421-2018": "C.2.1, C.2.4(2), C.2.5, PDF pp.42–43"},
        rules=[dict(request=case, **select_model(**case)) for case in cases] + [
            dict(request=dict(source="project_parquet", age_coverage="partial", local_age_pairs=True),
                 data_status="stratified", **ROUTES["regional_stratified"])],
        evidence={
            ANNUAL: dict(arm=PRIMARY, heads=["ThreeState", "Asymmetric Risk-Aware CQR", "HierarchicalRisk"],
                         research_reference_basis=ROUTES[ANNUAL]["research_reference_basis"],
                         normative_review_status=ROUTES[ANNUAL]["normative_review_status"],
                         clean=ladder.loc[PRIMARY].to_dict(), seven_route_macro=macro.to_dict("index"),
                         copula="global_gaussian", regime_split_beat_global=False, joint_adjustment=JOINT_ADJUSTMENT,
                         regime_minus_global=contrast[["delta", "paired_p_value"]].to_dict("index"),
                         pci_event="PCI < 90", joint_event="PCI < 92 or min(RQI,RDI,SRI) < 90"),
            AGE: dict(windows=9, averaging="equal origin-target windows", scores=age.to_dict("index"),
                      anchor="x + f(T+h) - f(T)", max_tested_horizon=4, year_5="extrapolation"),
            MECHANISTIC: dict(beta_age=fit.beta_age, beta_esal=fit.beta_esal, estimates=5,
                              band="within-unit min/max, estimator sensitivity", baseline=stress.to_dict("index"),
                              bias_reference="mixed observed endpoints"),
            m3: dict(status="benchmark_only", clean_n=int(archive.loc[m3, "n"]),
                     clean_q50_mae={m3: archive.loc[m3, "q50_mae"], "K1_v4_1": ladder.loc["K1_v4_1", "q50_mae"]},
                     archive_loro_native=old.loc[[m3, PERSISTENCE], ["n", "n_routes", "mae", "rmse"]].to_dict("index"),
                     rationale="Larger clean median MAE and larger original seven-route macro native errors than persistence.")},
        coupling=dict(file="year1_coupling_audit.csv", gap="natural minus annual conditional mean",
                      reconciliation="separate observational and untreated estimands, no splicing or re-anchoring"))
