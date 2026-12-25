"""H2 at 2025. Preserve both the dominant structure and all intersecting bridge/tunnel scopes.

Traffic and diagnosis are research scenarios. Historical year-only PSSI cannot
document the six-month test window in JTG 5421 §4.3.1. The observed PCI gap is
PCI_repaired − PCI_standard (positive means higher on the repaired basis).
"""
from collections import defaultdict
from dataclasses import dataclass, field, fields
from functools import lru_cache
from math import fsum, isclose, isfinite
from pathlib import Path
from statistics import median

import duckdb

from pavement_knowledge.knowledge_v4_1 import load_config as load_v41
from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter, RoadUnitRecord, load_operational_benchmark

from . import KNOWLEDGE_KIND, ROOT, load_config

YEAR = 2025
VEHICLES = tuple(f"vehicle_type_{n}_count" for n in range(1, 7))
SCENARIOS = ("conservative", "baseline", "heavy_loaded")


@dataclass(frozen=True, slots=True)
class Distress:
    """Counts are positive measurement records, not reconstructed physical events."""
    count: int
    area_m2: float | None
    length_m: float | None
    severities: tuple[str, ...]
    record_ids: tuple[str, ...]
    measured_zero_count: int

    @property
    def equivalent_area_m2(self):
        """JTG 5210-2018 §§5.2.3, 5.2.4, 5.2.11 (#L287,293,331), before PCI weighting."""
        return self.area_m2 if self.length_m is None else self.length_m * 0.2


@dataclass(frozen=True, slots=True, kw_only=True)
class HolisticUnit(RoadUnitRecord):
    structure_id: str
    structure_category: str
    structure_categories: tuple[str, ...]
    coverage_ratio: float
    multi_structure: bool
    coverage_tie: bool
    has_thickness_conflict: bool
    base_category: str
    surface_thickness_cm: float | None
    base_thickness_cm: float | None
    structure_source_record_ids: tuple[str, ...]
    structure_effective_time_status: str
    structure_layer_ids: tuple[str, ...]

    distress: dict[str, Distress]
    candidate_cause_types: tuple[str, ...]
    pci_standard: float
    pci_repaired: float
    patch_gap: float
    hist_pssi_value: float | None
    hist_pssi_year: int | None
    hist_pssi_lag_years: int | None
    hist_pssi_source_record_id: str | None
    stale_per_jtg5421_4_3_1: bool

    opening_year: int
    lane_count: int
    design_cumulative_axle_loads: float
    route_source_record_id: str
    traffic_scope: str
    traffic_source_granularities: tuple[str, ...]
    traffic_source_record_ids: tuple[str, ...]
    traffic_years: tuple[int, ...]
    traffic_outlier_years: tuple[int, ...]
    traffic_imputed_years: tuple[int, ...]
    traffic_partial_coverage_years: tuple[int, ...]
    esal_annual_lo: float
    esal_annual_mid: float
    esal_annual_hi: float
    esal_cumulative_lo: float
    esal_cumulative_mid: float
    esal_cumulative_hi: float
    service_load_ratio_lo: float
    service_load_ratio_mid: float
    service_load_ratio_hi: float
    traffic_load_class_interval: tuple[str, str]
    # Applies to the derived load estimates and diagnostic hypotheses, never to measured facts.
    knowledge_kind: str = field(default=KNOWLEDGE_KIND, init=False)

    @property
    def has_bridge_overlap(self):
        return "bridge" in self.structure_categories

    @property
    def has_tunnel_overlap(self):
        return "tunnel" in self.structure_categories

    @property
    def has_alligator_crack(self):
        return self.distress["alligator_crack"].count > 0

    @property
    def has_non_patch_distress(self):
        return _has_distress(self.distress)

    @property
    def requires_dual_point_coring(self):
        return self.has_alligator_crack


def _structures(db):
    # Aggregate layers first so that layer count cannot change the dominant overlap.
    rows = db.execute("""
        WITH layers AS (
            SELECT structure_id, list(layer_id ORDER BY layer_order, layer_id) AS ids
            FROM structure_layers GROUP BY structure_id
        )
        SELECT segment_id, p.structure_id, p.structure_category, m.coverage_ratio,
               p.base_category, p.surface_thickness_cm, p.base_thickness_cm, p.effective_time_status, l.ids,
               list(p.source_record_id ORDER BY m.coverage_ratio DESC, p.structure_id) OVER w,
               list(DISTINCT p.structure_category ORDER BY p.structure_category) OVER w,
               bool_or(m.has_thickness_conflict OR p.has_thickness_conflict) OVER w,
               count(*) OVER (PARTITION BY segment_id, m.coverage_ratio) > 1
        FROM segment_structure_mapping m JOIN pavement_structures p USING (structure_id, route_id, direction_code)
        LEFT JOIN layers l USING (structure_id)
        WINDOW w AS (PARTITION BY segment_id)
        QUALIFY row_number() OVER (PARTITION BY segment_id ORDER BY m.coverage_ratio DESC, p.structure_id) = 1
    """).fetchall()
    return {sid: dict(structure_id=key, structure_category=cat, coverage_ratio=coverage,
                      base_category=base, surface_thickness_cm=surface_cm, base_thickness_cm=base_cm,
                      structure_effective_time_status=status, structure_layer_ids=tuple(layers or ()),
                      structure_source_record_ids=tuple(ids), structure_categories=tuple(cats),
                      has_thickness_conflict=conflict, multi_structure=len(ids) > 1, coverage_tie=tie)
            for sid, key, cat, coverage, base, surface_cm, base_cm, status, layers, ids, cats, conflict, tie in rows}


# JTG 5421 Table 5.4.5. Several causes can match one sign. Patches are traces only.
_SIGNS = {
    "alligator_crack": ("ALLIGATOR_CRACK", "m2"), "transverse_crack": ("TRANS_CRACK", "m"),
    "longitudinal_crack": ("LONG_CRACK", "m"), "block_crack": ("BLOCK_CRACK", "m2"),
    "pothole": ("POTHOLE", "m2"), "raveling": ("RAVELING", "m2"),
    "strip_patch": ("PATCH_STRIP", "m"), "block_patch": ("PATCH_BLOCK", "m2"),
}
_EMPTY = {unit: Distress(0, 0. if unit == "m2" else None, 0. if unit == "m" else None, (), (), 0)
          for unit in ("m", "m2")}


def _has_distress(signs):
    return any(d.count > 0 for name, d in signs.items() if name not in {"strip_patch", "block_patch"})


def _diagnosis(records):
    by_code = defaultdict(list)
    for code, severity, value, unit, key in records or ():
        if code in ("ASPHALT_PATCH_STRIP_LONG", "ASPHALT_PATCH_STRIP_TRANS"):
            code = "ASPHALT_PATCH_STRIP"
        by_code[code].append((severity, value, unit, key))
    signs = {}
    for name, (code, metric) in _SIGNS.items():
        items = by_code.get(f"ASPHALT_{code}")
        if not items:
            signs[name] = _EMPTY[metric]
            continue
        if any(unit != metric or value is None or value < 0 for _, value, unit, _ in items):
            raise ValueError(f"Invalid distress measurement for {code}")
        levels = tuple(sev for sev, value, _, _ in items if value > 0)
        total = fsum(value for _, value, _, _ in items)
        signs[name] = Distress(len(levels), total if metric == "m2" else None, total if metric == "m" else None,
                               levels, tuple(item[-1] for item in items), len(items) - len(levels))
    causes = []
    if "heavy" in signs["longitudinal_crack"].severities:
        causes.append("路基结构不稳定")
    if any(sign.count for name, sign in signs.items() if name.endswith("_crack")):
        causes.extend(("基层结构破坏", "沥青面层结构破坏"))
    elif signs["pothole"].count:
        causes.append("沥青面层结构破坏")
    if signs["raveling"].count or any("light" in signs[k].severities for k in ("longitudinal_crack", "transverse_crack")):
        causes.append("沥青表面层性能衰减")
    return signs, tuple(causes)


def _paired(db):
    rows = db.execute("""
        SELECT p.source_record_id, d.source_record_id, p.pci_standard, p.pci_repaired,
               list((r.distress_code, r.severity, r.measured_value, r.unit, r.distress_record_id)
                    ORDER BY r.distress_record_id) FILTER (WHERE r.distress_record_id IS NOT NULL)
        FROM inspections p JOIN inspections d ON p.paired_pqi_inspection_id = d.inspection_id
             AND d.paired_pqi_inspection_id = p.inspection_id AND p.evaluation_year = d.evaluation_year
        LEFT JOIN distress_records r ON r.inspection_id = d.inspection_id AND r.evaluation_year = d.evaluation_year
        WHERE p.source_table_type = 'PQI' AND d.source_table_type = 'asphalt_PCI' AND p.evaluation_year = ?
              AND d.distress_observation_status IN ('inspected_no_distress','inspected_with_distress','inspected_only_patch_trace')
        GROUP BY ALL
    """, [YEAR]).fetchall()
    return {(pqi, pci): (standard, repaired, records) for pqi, pci, standard, repaired, records in rows}


def _history(db):
    return dict(db.execute("""
        SELECT m.segment_id, (i.pssi, i.evaluation_year, i.source_record_id)
        FROM inspections i JOIN segment_inspection_mapping m USING (inspection_id, route_id, evaluation_year)
        WHERE i.source_table_type = 'PQI' AND i.pavement_type = 'asphalt' AND i.evaluation_year <= 2024
              AND i.pssi IS NOT NULL AND m.match_method = 'exact_lane_interval'
        QUALIFY row_number() OVER (PARTITION BY m.segment_id ORDER BY i.evaluation_year DESC, i.inspection_id) = 1
    """).fetchall())


def traffic_load_class(esal, boundaries):
    """Lower bounds are inclusive, including the threshold of the highest class."""
    return max((lo, label) for label, lo in boundaries.items() if esal >= lo)[1]


def _traffic(db, cfg):
    # Source flows are already directional. Keep both corridor-level and section-level provenance.
    routes = dict(db.execute("""
        SELECT route_id, (opening_year, lane_count, design_cumulative_axle_loads, source_record_id) FROM routes
    """).fetchall())
    sources, proxies = {}, defaultdict(list)
    for key, route, direction, year, length, volume, heavy, counts, scope, source in db.execute(f"""
        SELECT traffic_record_id, route_id, direction_code, traffic_year, section_length_m,
               natural_traffic_veh_per_day, heavy_vehicle_veh_per_day, ({', '.join(VEHICLES)}),
               spatial_granularity, source_record_id FROM traffic_records WHERE traffic_year <= ?
        ORDER BY traffic_record_id
    """, [YEAR]).fetchall():
        if not isclose(fsum(counts[2:]), heavy) or not all(isfinite(n) and n >= 0 for n in counts):
            raise ValueError(f"Invalid toll class counts for {key}")
        factors = cfg["factors"]
        daily = tuple(fsum(n * factors[s][k] for k, n in zip(VEHICLES, counts, strict=True)) for s in SCENARIOS)
        if not (0 <= daily[0] <= daily[1] <= daily[2] < float("inf")):
            raise ValueError("Invalid ESAL scenario ordering")
        sources[key] = year, volume, daily, scope, source
        proxies[route, direction].append((key, length))
    mapped = dict(db.execute("""
        SELECT m.segment_id, list((m.traffic_record_id, m.coverage_ratio) ORDER BY m.traffic_record_id)
        FROM segment_traffic_mapping m JOIN traffic_records t
             USING (traffic_record_id, traffic_year, route_id, direction_code)
        WHERE m.traffic_year <= ? GROUP BY m.segment_id
    """, [YEAR]).fetchall())

    @lru_cache(None)
    def estimate(route, links, proxy):
        opened, lanes, design, route_source = routes[route]
        by_year = defaultdict(list)
        for key, weight in links:
            year, volume, daily, _, _ = sources[key]
            if year >= opened:
                by_year[year].append((weight, volume, *daily))
        annual, partial = {}, []
        for year, data in by_year.items():
            total = fsum(row[0] for row in data)
            if not proxy and total < 1 - 1e-6:
                partial.append(year)
            annual[year] = tuple(fsum(row[0] * row[i] for row in data) / total for i in range(1, 5))
        # Flag spikes by within-unit natural traffic. Never replace the underlying records.
        limit = cfg["outlier_multiple"] * median(v[0] for v in annual.values())
        usable = {y: v[1:] for y, v in annual.items() if v[0] <= limit}
        # E_y = 365 eta Σ n_i f_i. Missing and flagged service years use the median valid year.
        scale = 365 * cfg["eta"][lanes]
        fill = tuple(median(v[i] for v in usable.values()) for i in range(3))
        imputed = sorted(set(range(opened, YEAR + 1)) - usable.keys())
        result = {}
        for i, label in enumerate(("lo", "mid", "hi")):
            cumulative = scale * (fsum(v[i] for v in usable.values()) + len(imputed) * fill[i])
            result[f"esal_annual_{label}"] = scale * usable.get(YEAR, fill)[i]
            result[f"esal_cumulative_{label}"] = cumulative
            result[f"service_load_ratio_{label}"] = cumulative / design
        bounds = cfg["load_class_boundaries"]
        return dict(result, opening_year=opened, lane_count=lanes, design_cumulative_axle_loads=design,
                    route_source_record_id=route_source, traffic_scope="route_direction_proxy" if proxy else "mapped_direction",
                    traffic_source_granularities=tuple(sorted({sources[k][3] for k, _ in links})),
                    traffic_source_record_ids=tuple(sources[k][4] for k, _ in links),
                    traffic_years=tuple(sorted(annual)), traffic_partial_coverage_years=tuple(sorted(partial)),
                    traffic_outlier_years=tuple(sorted(annual.keys() - usable.keys())), traffic_imputed_years=tuple(imputed),
                    traffic_load_class_interval=tuple(traffic_load_class(result[f"esal_cumulative_{k}"], bounds)
                                                      for k in ("lo", "hi")))

    def for_unit(u):
        links = mapped.get(u.segment_id)
        return estimate(u.route_id, tuple(links or proxies[u.route_id, u.direction_code]), not links)

    return for_unit


def load_holistic_view(root=ROOT, config=None):
    """Preserve the audited H2 population, order and triage without mutating the adapter."""
    root = Path(root)
    base = load_v41()
    network = load_operational_benchmark(root=root, config=base)
    with duckdb.connect(str(root / base["operational_benchmark"]["database"]), read_only=True) as db:
        structures, paired, history = _structures(db), _paired(db), _history(db)
        traffic = _traffic(db, (config or load_config())["esal"])

    def enrich(u):
        structure = structures[u.segment_id]
        standard, repaired, records = paired[u.source_record_id, u.detail_id]
        signs, causes = _diagnosis(records)
        pssi, year, source = history.get(u.segment_id, (None, None, None))
        original = {f.name: getattr(u, f.name) for f in fields(u)}
        # The legacy adapter reads contemporary PSSI. Withhold its labels on
        # BOTH comparison arms; only evaluate_2025() may score against them.
        original["facts"] = {k: v for k, v in u.facts.items() if k != "pssi"}
        original["facts"]["structure_category"] = structure["structure_category"]
        original["facts"]["has_bridge_overlap"] = "bridge" in structure["structure_categories"]
        original["facts"]["has_tunnel_overlap"] = "tunnel" in structure["structure_categories"]
        exposure = traffic(u)
        original["facts"].update(
            has_alligator_crack=signs["alligator_crack"].count > 0,
            has_non_patch_distress=_has_distress(signs),
            screening_context=dict(has_thickness_conflict=structure["has_thickness_conflict"],
                                   base_category=structure["base_category"],
                                   surface_thickness_cm=structure["surface_thickness_cm"],
                                   hist_pssi_value=pssi, knowledge_kind=KNOWLEDGE_KIND,
                                   traffic_load_class_interval=exposure["traffic_load_class_interval"]))
        return HolisticUnit(**original, **structure, **exposure, distress=signs, candidate_cause_types=causes,
                            pci_standard=standard, pci_repaired=repaired, patch_gap=repaired - standard,
                            hist_pssi_value=pssi, hist_pssi_year=year, hist_pssi_source_record_id=source,
                            hist_pssi_lag_years=YEAR - year if year is not None else None,
                            stale_per_jtg5421_4_3_1=year is not None)

    return NetworkAdapter(enrich(u) for u in network)
