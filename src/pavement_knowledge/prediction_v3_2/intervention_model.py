"""Year-bounded, project-clustered gap restoration. No treatment assignment inference."""
from typing import Literal

import duckdb
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field
from scipy.optimize import least_squares
from scipy.special import expit
import yaml

from . import CFG, DB, META, ROOT

CATALOGUE = ROOT/"ontology/treatment_taxonomy.yaml"
SPARSE = "insufficient_empirical_evidence"


class Treatment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, str_strip_whitespace=True)
    treatment_id: str = Field(min_length=1)
    segment_id: str = Field(min_length=1)
    treatment_year: int
    timing: Literal["pre_inspection", "post_inspection"]
    user_assumption: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)

    @property
    def effective_year(self):
        return self.treatment_year + int(self.timing == "post_inspection")


def _classify(reg, cutoff):
    """Only a contemporaneously visible competing event can disqualify a window."""
    known = reg.first_evidence_year.le(cutoff).fillna(False)
    criteria = [
        (reg.source_granularity.ne("lane_segment"), "direction_level_candidate"),
        (~reg.coverage_ratio.eq(1).fillna(False), "partial_coverage"),
        (reg.conflict_year.le(cutoff), "conflict"),
        (~known, "no_nonbackfill_source_by_cutoff"),
        (reg.reported_year.add(1).gt(cutoff), "outcome_after_cutoff"),
        (~reg.complete_window, "missing_clean_inspection_chain"),
        (reg.other_year.le(cutoff), "competing_event_in_window"),
        (reg.project_backfill_year.le(cutoff), "mixed_backfill_provenance"),
    ]
    return np.select([v.fillna(False).to_numpy(bool) for v, _ in criteria],
                     [s for _, s in criteria], default="same_lane_strict_order")


def build_registry(pairs, event_links):
    """Retain all segment × candidate event links. Evaluate only clean two-year windows."""
    with duckdb.connect(str(DB), read_only=True) as con:
        links = con.sql("""
            WITH backfill AS (
                SELECT m.event_id, min(s.source_eval_year) AS project_backfill_year
                FROM maintenance_event_observations m JOIN maintenance_observation_sources s USING(observation_id)
                WHERE s.is_backfilled_into_earlier_table GROUP BY m.event_id
            )
            SELECT t.segment_id, t.event_id, t.before_eval_year, t.after_eval_year,
                   t.evt_insp_link_id, e.has_backfill_evidence AS project_has_backfill,
                   b.project_backfill_year, e.available_time_status, e.contract_no
            FROM event_inspection_temporal_links t JOIN maintenance_events e USING(event_id)
            LEFT JOIN backfill b USING(event_id)
        """).df()
    keys = ["segment_id", "event_id"]
    reg = event_links.merge(links, on=keys, how="left", validate="1:1")
    # A compatible direction-level annotation does not create another project.
    other = reg[keys+["reported_year", "source_granularity", "treatment_id", "first_evidence_year"]]
    matches = other.merge(other, on="segment_id", suffixes=("", "_other"))
    dt = (matches.reported_year - matches.reported_year_other).abs()
    competing = matches.event_id.ne(matches.event_id_other) & (
        dt.eq(1) | (dt.eq(0) & (matches.source_granularity_other.eq("lane_segment") |
                               matches.treatment_id.ne(matches.treatment_id_other))))
    first = matches[competing].groupby(keys).first_evidence_year_other.min().rename("other_year")
    reg = reg.join(first, on=keys)
    p = pairs[["segment_id", "as_of_year", "pci_standard_t", "target_pci_standard_t1",
               "service_age_years", "heavy_vehicle_veh_per_day", "traffic_year", "spatial_block_id",
               "source_record_id", "target_source_record_id", "is_standard_100m"]]
    before = p.rename(columns={"pci_standard_t": "pci_before", "target_pci_standard_t1": "pci_middle",
                               "target_source_record_id": "middle_source_record_id"})
    after = p[["segment_id", "as_of_year", "target_pci_standard_t1", "target_source_record_id"]].rename(
        columns={"as_of_year": "reported_year", "target_pci_standard_t1": "pci_after"})
    reg = reg.assign(as_of_year=reg.reported_year-1).merge(
        before, on=["segment_id", "as_of_year"], how="left", validate="m:1").merge(
        after, on=["segment_id", "reported_year"], how="left", validate="m:1")
    reg["complete_window"] = (reg.before_eval_year.eq(reg.as_of_year) &
                              reg.after_eval_year.eq(reg.reported_year+1) &
                              reg[["pci_before", "pci_middle", "pci_after"]].notna().all(axis=1)).fillna(False)
    reg["net_change_2y"] = reg.pci_after-reg.pci_before
    reg["exclusion_reason"] = _classify(reg, int(pairs.after_eval_year.max()))
    reg["strict_order"] = reg.exclusion_reason.isin(["same_lane_strict_order", "mixed_backfill_provenance"])
    reg["exclusion_at_lock"] = _classify(reg, CFG["cutoff"])
    reg["eligible_at_lock"] = reg.exclusion_at_lock.eq("same_lane_strict_order")
    reg["eligible"] = reg.exclusion_reason.eq("same_lane_strict_order")
    pcols = ["route_id", "direction_code", "reported_year", "treatment_id", "event_start_m", "event_end_m"]
    reg["project_cluster_id"] = reg[pcols].astype(str).agg("|".join, axis=1)
    if reg[reg.eligible_at_lock].duplicated(["segment_id", "reported_year"]).any():
        raise ValueError("Multiple eligible projects for one unit and intervention year")
    return reg


def descriptive_support(registry, cutoff=CFG["origin"]):
    eligible = _classify(registry, cutoff)
    catalog = yaml.safe_load(CATALOGUE.read_text())["treatments"]
    rows = []
    cluster_col = "project_cluster_id" if "project_cluster_id" in registry else "event_id"
    for tr in catalog:
        key = tr["id"]
        match = registry.treatment_id.eq(key)
        valid = registry[match & (eligible == "same_lane_strict_order")]
        mixed = registry[match & (eligible == "mixed_backfill_provenance")]
        seen = registry[match & registry.first_evidence_year.le(cutoff)]
        rows.append(dict(treatment_id=key, standard_name=tr["standard_name"], family=tr["category_id"],
                         cutoff=cutoff, n_recorded_candidates=seen[cluster_col].nunique(),
                         n_projects=valid[cluster_col].nunique(), n_event_records=valid.event_id.nunique(),
                         n_units=len(valid), n_100m=int(valid.is_standard_100m.sum()),
                         n_routes=valid.route_id.nunique(),
                         routes="|".join(f"{r}={n}" for r, n in valid.groupby("route_id").size().items()),
                         pci_min=valid.pci_before.min(), pci_max=valid.pci_before.max(),
                         mixed_projects=mixed[cluster_col].nunique(), mixed_units=len(mixed),
                         mean_net_change_2y=valid.net_change_2y.mean()))
    return pd.DataFrame(rows)


def _covariates(model, x, age, traffic):
    age0, flow0 = model["centers"]
    age, traffic = np.asarray(age, float), np.asarray(traffic, float)
    age = np.where(np.isfinite(age), age, age0)
    traffic = np.where(np.isfinite(traffic), traffic, flow0)
    return (np.asarray(x)-90)/10, (age-age0)/10, np.log1p(traffic)-np.log1p(flow0)


def _design(model, method, x, age, traffic):
    x, age, traffic = np.broadcast_arrays(*_covariates(model, x, age, traffic))
    return np.stack([np.ones_like(x), x, age, traffic,
                     *(np.broadcast_to(np.asarray(method) == k, x.shape) for k in model["methods"])], axis=-1)


def _fit(model, rows, controls):
    # A signed control mean retains observed increases. Only expected latent loss is floored.
    band = pd.cut(controls.pci_standard_t, [-1, 85, 90, 95, 100, 101], right=False)
    drift = controls.assign(loss=controls.pci_standard_t-controls.target_pci_standard_t1).groupby(
        band, observed=True).agg(x=("pci_standard_t", "mean"), d=("loss", "mean"))
    model["control_pci"] = drift.x.tolist()
    model["control_loss"] = drift.d.clip(lower=0).tolist()
    model["n_controls"] = len(controls)
    model["methods"] = sorted(rows.treatment_id.unique())
    model["centers"] = rows[["service_age_years", "heavy_vehicle_veh_per_day"]].median().fillna(0).tolist()

    def loss(x):
        return np.interp(x, model["control_pci"], model["control_loss"])

    x0 = rows.pci_before.to_numpy(float)
    pre = np.maximum(0, x0-(rows.reported_year-rows.before_eval_year).to_numpy(float)*loss(x0))
    design = _design(model, rows.treatment_id, pre, rows.service_age_years, rows.heavy_vehicle_veh_per_day)
    post_gap = (rows.after_eval_year-rows.reported_year).to_numpy(float)
    observed = rows.pci_after.to_numpy(float)
    cluster_col = "project_cluster_id" if "project_cluster_id" in rows else "event_id"
    cluster, levels = pd.factorize(rows[cluster_col])
    weight = 1/np.sqrt(np.bincount(cluster)[cluster])

    def residual(beta):
        treated = pre + expit(design @ beta)*(100-pre)
        pred = np.maximum(0, treated-post_gap*loss(treated))
        # Method offsets shrink towards a shared intercept. Each project has unit mass.
        return np.r_[weight*(pred-observed), beta[1:]]

    opt = least_squares(residual, np.zeros(design.shape[1]))
    if not opt.success:
        raise ArithmeticError(opt.message)
    bread = np.linalg.pinv(opt.jac.T @ opt.jac)
    score = np.zeros((len(levels), design.shape[1]))
    np.add.at(score, cluster, opt.jac[:len(rows)]*opt.fun[:len(rows), None])
    model["coef"] = opt.x.tolist()
    model["cluster_cov"] = (bread @ score.T @ score @ bread * len(levels)/(len(levels)-1)).tolist()


def _predict(model, treatment_id, x_pre, age, traffic):
    design = _design(model, treatment_id, x_pre, age, traffic)
    z = design @ model["coef"]
    se = np.sqrt(np.maximum(0, (design @ model["cluster_cov"] * design).sum(axis=-1)))
    return expit(z), expit(z-1.96*se), expit(z+1.96*se)


def fit_treatments(registry, pairs, *, cutoff=CFG["cutoff"], min_projects=CFG["min_projects"]):
    from .evidence import as_of
    if cutoff > 2024 or min_projects < 2:
        raise ValueError("Lock treatment selection by 2024 and require multiple projects")
    summary = descriptive_support(registry, cutoff)
    summary["evidence_tier"] = np.where(summary.n_projects >= min_projects, "clustered_observational", SPARSE)
    support = summary.astype(object).where(summary.notna(), None).to_dict("records")
    model = dict(trained_through=int(cutoff), min_projects=min_projects,
                 support={r["treatment_id"]: r for r in support}, **META)
    rows = registry[_classify(registry, cutoff) == "same_lane_strict_order"]
    if summary.n_projects.ge(min_projects).any():
        history = as_of(pairs, cutoff)
        controls = history[~(history.same_lane | history.conflict | history.direction_only |
                             history.suspected_routine_patch)]
        if rows.traffic_year.gt(rows.as_of_year).any():
            raise ValueError("Future treatment covariate")
        _fit(model, rows, controls)
    summary[["reference_pci", "point_estimate", "rho_lo", "rho_hi"]] = np.nan
    for i, item in summary.iterrows():
        key = item.treatment_id
        if item.evidence_tier != SPARSE:
            x = float(rows.loc[rows.treatment_id.eq(key), "pci_before"].median())
            summary.loc[i, ["reference_pci", "point_estimate", "rho_lo", "rho_hi"]] = [
                x, *_predict(model, key, x, None, None)]
    return model, summary


def predict_rho(model, treatment_id, x_pre, age=None, traffic=None):
    if model["support"][treatment_id]["evidence_tier"] == SPARSE:
        return None
    beta = model["coef"]
    x, a, z = _covariates(model, x_pre, age, traffic)
    return expit(beta[0] + beta[1]*x + beta[2]*a + beta[3]*z + beta[4+model["methods"].index(treatment_id)])


def estimate(model, request: Treatment, *, x_pre, age=None, traffic=None):
    if not 0 <= x_pre <= 100 or request.treatment_year <= model["trained_through"]:
        raise ValueError("Expected a prospective, bounded treatment scenario")
    support = model["support"]
    item = support[request.treatment_id]
    peers = {k: v["n_projects"] for k, v in support.items()
             if k != request.treatment_id and v["family"] == item["family"]}
    gap = None
    point = lo = hi = None
    if item["evidence_tier"] == SPARSE:
        gap = f"严格候选工程 {item['n_projects']} 项，低于 {model['min_projects']} 项，需补齐无回填同车道跨年证据"
    else:
        point, lo, hi = map(float, _predict(model, request.treatment_id, x_pre, age, traffic))
    assumed = request.user_assumption is not None
    return dict(**item, segment_id=request.segment_id, treatment_year=request.treatment_year,
                timing=request.timing, effective_year=request.effective_year, trained_through=model["trained_through"],
                related_methods=peers, evidence_gap=gap, point_estimate=point, rho_lo=lo, rho_hi=hi,
                in_support=item["pci_min"] is not None and item["pci_min"] <= x_pre <= item["pci_max"],
                applied_rho=request.user_assumption if assumed else point,
                scenario_source="user_assumption" if assumed else ("natural_only" if point is None else "empirical"),
                **META)
