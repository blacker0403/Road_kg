"""Origin-specific physical covariates. Only the annual cut-off is observable.

Static structure mappings retain their unknown effective dates. Directional toll
counts produce scenario loads, not measured lane axle spectra. No features here
read an annual outcome or a contemporaneous label from another origin.
"""
from collections import defaultdict
from functools import lru_cache
from math import exp, fsum, isclose, isfinite
from pathlib import Path
from statistics import median

import duckdb
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.special import expit

from pavement_knowledge.knowledge_v4_2 import KNOWLEDGE_KIND, load_config
from pavement_knowledge.knowledge_v4_2.empirical_voi import (
    EmpiricalBayesPssiPrior, _Pqi, _features, _group,
)
from pavement_knowledge.knowledge_v4_2.holistic_view import VEHICLES, _structures
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter, feature_columns

from . import META, ROOT

_DATABASE = "databases/pavement_knowledge.duckdb"
_PANEL = "data/prediction_v2/asphalt_panel_v2.parquet"
_OPERATIONAL = "data/prediction_v2/operational_2025_v2.parquet"
_LOADS = ("esal_annual_mid", "esal_cumulative_mid", "service_load_ratio_mid")
PHYSICS_FEATURES = (
    *_LOADS, "has_bridge_overlap", "has_tunnel_overlap", "has_alligator_crack",
    "has_non_patch_distress", "base_x_alligator", "base_x_load", "eb_pssi_prior_85",
)


def _exposures(db, frame, cfg):
    """V4.2 mid scenario, recomputing the outlier mask and fill at each origin.

    E_y = 365 η Σ_i n_{iy} f_i, cumulative = Σ_{opening..t} E_y.
    Use a directional length-weighted proxy only if there are no mapped links by t.
    """
    routes = dict(db.execute("""
        SELECT route_id, (opening_year, lane_count, design_cumulative_axle_loads) FROM routes
    """).fetchall())
    cutoff = int(frame.as_of_year.max())
    sources, proxies = {}, defaultdict(list)
    factors = cfg["factors"]["baseline"]
    for key, route, direction, year, length, volume, heavy, counts, source in db.execute(f"""
        SELECT traffic_record_id, route_id, direction_code, traffic_year, section_length_m,
               natural_traffic_veh_per_day, heavy_vehicle_veh_per_day, ({', '.join(VEHICLES)}),
               source_record_id FROM traffic_records WHERE traffic_year <= ? ORDER BY traffic_record_id
    """, [cutoff]).fetchall():
        if not isclose(fsum(counts[2:]), heavy) or not all(isfinite(n) and n >= 0 for n in counts):
            raise ValueError(f"Invalid toll class counts in {key}")
        daily = fsum(n * factors[k] for k, n in zip(VEHICLES, counts, strict=True))
        sources[key] = year, volume, daily, source
        proxies[route, direction].append((key, length))
    mapped = dict(db.execute("""
        SELECT segment_id, list((traffic_record_id, coverage_ratio) ORDER BY traffic_record_id)
        FROM segment_traffic_mapping JOIN traffic_records
        USING (traffic_record_id, traffic_year, route_id, direction_code)
        WHERE traffic_year <= ? GROUP BY segment_id
    """, [cutoff]).fetchall())

    @lru_cache(None)
    def estimate(route, year, links, scope):
        opened, lanes, design = routes[route]
        by_year = defaultdict(list)
        for key, weight in links:
            y, volume, daily, _ = sources[key]
            by_year[y].append((weight, volume, daily))
        if not by_year:
            return np.nan, np.nan, np.nan, None, "unavailable", (), ()
        annual = {}
        for y, rows in by_year.items():
            total = fsum(r[0] for r in rows)
            annual[y] = tuple(fsum(r[0] * r[j] for r in rows) / total for j in (1, 2))
        limit = cfg["outlier_multiple"] * median(v for v, _ in annual.values())
        valid = {y: d for y, (v, d) in annual.items() if v <= limit}
        fill = median(valid.values())
        imputed = tuple(sorted(set(range(opened, year + 1)) - valid.keys()))
        scale = 365 * cfg["eta"][lanes]
        cumulative = scale * (fsum(valid.values()) + len(imputed) * fill)
        return (scale * valid.get(year, fill), cumulative, cumulative / design, max(annual), scope,
                tuple(sources[k][3] for k, _ in links), imputed)

    def exposure(segment, route, direction, year):
        def causal(links):
            return tuple((k, w) for k, w in links if routes[route][0] <= sources[k][0] <= year)
        links = causal(mapped.get(segment, ()))
        if links:
            return estimate(route, year, links, "mapped_direction")
        return estimate(route, year, causal(proxies[route, direction]), "route_direction_proxy")

    keys = frame[["segment_id", "route_id", "direction_code", "as_of_year"]]
    return pd.DataFrame((exposure(*k) for k in keys.itertuples(index=False, name=None)),
                        index=frame.index, columns=[*_LOADS, "esal_traffic_year", "esal_traffic_scope",
                                                    "esal_source_record_ids", "esal_imputed_years"])


class _OriginPrior(EmpiricalBayesPssiPrior):
    """Reuse v4.2's exact hierarchical fit, generalising its fixed 2025 horizon."""

    def _read(self, *, holdout):
        if holdout:
            raise ValueError("Origin priors cannot read the evaluation sample")
        return self.observations

    def probability(self, unit, forecast_year):
        posterior, coef, intercept, _ = self.models[85]
        key = _group(unit)
        mean = posterior.get(key, posterior.get(key[:1], posterior[()]))[0]
        previous = self.history.get((key, unit.segment_id))
        if previous:
            x = _features(previous, forecast_year)
            n = self.paired[key]
            w = exp(-self.cfg["lag_decay"] * x[2]) * n / (n + self.cfg["shrinkage_strength"])
            mean += w * (expit(intercept + coef @ x) - mean)
        lo, hi = self.cfg["probability_bounds"]
        return max(lo, min(hi, mean))


def refit_eb_pssi(frame: pd.DataFrame, root: Path = ROOT, *, excluded_routes=()) -> pd.Series:
    """P(PSSI[t+1] ≥ 85 | observations ≤ t), with route exclusion in the fit only."""
    root = Path(root)
    result = pd.Series(index=frame.index, dtype=float, name="eb_pssi_prior_85")
    cfg = load_config()
    with duckdb.connect(str(root / _DATABASE), read_only=True) as db:
        for year, rows in frame.groupby("as_of_year"):
            params = [int(year), list(excluded_routes)]
            eligible = ""
            if year >= 2025:
                # Keep the same 2025 quality boundary as the operational release.
                eligible = """AND (i.evaluation_year <> 2025 OR i.source_record_id IN
                                (SELECT source_record_id FROM read_parquet(?)))"""
                params.append(str(root / _OPERATIONAL))
            history = db.execute(f"""
                SELECT m.segment_id, i.route_id, i.direction_code, i.lane_code, i.evaluation_year,
                       i.pssi, i.source_record_id
                FROM inspections i JOIN segment_inspection_mapping m USING (inspection_id, route_id, evaluation_year)
                WHERE m.match_method='exact_lane_interval' AND i.source_table_type='PQI'
                  AND i.pavement_type='asphalt' AND i.pssi IS NOT NULL AND i.evaluation_year <= ?
                  AND i.route_id NOT IN (SELECT unnest(?)) {eligible}
                ORDER BY i.evaluation_year, m.segment_id
            """, params).fetchall()
            prior = _OriginPrior(root=root, config=cfg)
            prior.observations = [_Pqi(*obs) for obs in history]
            prior.fit()
            keys = rows[["route_id", "direction_code", "lane_code", "segment_id"]]
            result.loc[rows.index] = [prior.probability(u, year + 1) for u in keys.itertuples(index=False)]
    return result


def enrich_features(frame: pd.DataFrame, root: Path = ROOT, *, excluded_routes=()) -> pd.DataFrame:
    """Add 10 numeric predictors. Base interactions use coverage-weighted thickness in cm."""
    if (not frame.evaluation_year.eq(frame.as_of_year).all() or
            frame.traffic_year.gt(frame.as_of_year).any() or not frame.index.is_unique):
        raise ValueError("Expected unique origin rows and evidence dated no later than the origin")
    cfg = load_config()["esal"]
    with duckdb.connect(str(Path(root) / _DATABASE), read_only=True) as db:
        structures = _structures(db)
        loads = _exposures(db, frame, cfg)
        # Include PCI-only years as well as paired PQI detail. Missing inspections stay unknown.
        keys = frame[["route_id", "direction_code", "lane_code", "as_of_year", "distress_source_record_id"]]
        db.register("origins_v33", keys.assign(origin_pos=np.arange(len(frame))))
        flags = db.execute("""
            SELECT o.origin_pos,
                   count(*) FILTER (WHERE r.distress_code='ASPHALT_ALLIGATOR_CRACK'
                                     AND r.measured_value > 0) > 0 AS has_alligator_crack,
                   count(*) FILTER (WHERE NOT r.is_patch_trace AND r.measured_value > 0) > 0
                       AS has_non_patch_distress
            FROM origins_v33 o JOIN inspections i USING (route_id, direction_code, lane_code)
            LEFT JOIN distress_records r ON r.inspection_id=i.inspection_id AND r.evaluation_year=i.evaluation_year
            WHERE i.source_record_id=o.distress_source_record_id AND i.evaluation_year=o.as_of_year
              AND i.source_table_type='asphalt_PCI' AND i.distress_observation_status IN
                  ('inspected_with_distress','inspected_no_distress','inspected_only_patch_trace')
            GROUP BY o.origin_pos
        """).df().set_index("origin_pos").reindex(range(len(frame)))
    result = pd.concat([frame, loads], axis=1)
    for category in ("bridge", "tunnel"):
        by_segment = {k: float(category in s["structure_categories"]) for k, s in structures.items()}
        result[f"has_{category}_overlap"] = result.segment_id.map(by_segment)
    for field in flags:
        result[field] = flags[field].to_numpy(dtype=float, na_value=np.nan)
    base = result.base_thickness_cm.mask(result.has_thickness_conflict.eq(True).fillna(False))
    result["base_x_alligator"] = base * result.has_alligator_crack
    result["base_x_load"] = base * result.service_load_ratio_mid
    result["eb_pssi_prior_85"] = refit_eb_pssi(result, root, excluded_routes=excluded_routes)
    result["esal_knowledge_kind"] = KNOWLEDGE_KIND
    result.attrs.update(frame.attrs, **META, esal={"knowledge_kind": KNOWLEDGE_KIND,
                        "eta_source": cfg["eta_source"], "factors": cfg["factors"]["baseline"]},
                        availability="annual_cutoff_only_actual_release_time_unknown")
    return result


def load_panel(root: Path = ROOT, *, excluded_routes=()) -> pd.DataFrame:
    panel = PanelForecastAdapter().adapt(Path(root) / _PANEL)
    return enrich_features(panel, root, excluded_routes=excluded_routes)


def load_operational(root: Path = ROOT, *, excluded_routes=()) -> pd.DataFrame:
    path = Path(root) / _OPERATIONAL
    # Request inputs only; omit the frozen V2 forecast heads appended to this file.
    inputs = set(feature_columns(pq.read_schema(Path(root) / _PANEL).names))
    source = pd.read_parquet(path, columns=[k for k in pq.read_schema(path).names if k in inputs])
    snapshot = PanelForecastAdapter().adapt(source, origin=2025)
    return enrich_features(snapshot, root, excluded_routes=excluded_routes)


def audit_cement_pavement(root: Path = ROOT) -> dict:
    """Count source inspections, then compare only like-for-like annual PQI sheet rows."""
    with duckdb.connect(str(Path(root) / _DATABASE), read_only=True) as db:
        routes = db.execute("""
            SELECT DISTINCT route_id FROM inspections
            WHERE pavement_type='cement' AND evaluation_year BETWEEN 2020 AND 2025 ORDER BY route_id
        """).fetchall()
        annual = db.execute("""
            SELECT evaluation_year, count(*) FILTER (WHERE pavement_type='cement') AS cement,
                   count(*) FILTER (WHERE pavement_type='asphalt') AS asphalt
            FROM inspections WHERE evaluation_year BETWEEN 2020 AND 2025
            GROUP BY evaluation_year ORDER BY evaluation_year
        """).df()
        transitions = db.execute("""
            WITH units AS (
                SELECT * FROM inspections WHERE source_table_type='PQI' AND evaluation_year BETWEEN 2020 AND 2025
            )
            SELECT a.evaluation_year AS as_of_year, b.evaluation_year AS after_eval_year,
                   a.pavement_type AS from_surface, b.pavement_type AS to_surface, count(*) AS n,
                   avg(b.pci_standard - a.pci_standard) FILTER (WHERE a.pavement_type=b.pavement_type)
                       AS mean_delta_pci, avg(b.pqi - a.pqi) FILTER (WHERE a.pavement_type=b.pavement_type)
                       AS mean_delta_pqi
            FROM units a JOIN units b USING (route_id, direction_code, lane_code, start_stake_m, end_stake_m)
            WHERE b.evaluation_year = a.evaluation_year + 1 AND 'cement' IN (a.pavement_type, b.pavement_type)
            GROUP BY ALL ORDER BY 1, 3, 4
        """).fetchall()
    return dict(annual_counts=annual.to_dict("records"), cement_routes=[r[0] for r in routes],
                annual_transitions=[dict(as_of_year=t, after_eval_year=y, from_surface=a, to_surface=b,
                                         n=n, mean_delta_pci=pci, mean_delta_pqi=pqi)
                                    for t, y, a, b, n, pci, pqi in transitions],
                count_unit="inspections across MQI, PQI and PCI detail, not independent segments",
                transition_unit="PQI sheet, exact route/direction/lane/interval in consecutive years",
                scope_boundary="Cement uses different distress definitions and PCI weights and has limited "
                               "route coverage. Report matched changes descriptively only. Exclude cement "
                               "and surface changes from asphalt model fitting and scoring.")
