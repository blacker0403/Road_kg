"""GD Stage 1 alignment and Stage 2 batch voting, recomputed at the requested vintage."""

import itertools
import json
import re
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler

from . import C2_TREATMENTS as FAMILY

CORE = ["pci_standard", "rqi", "rdi", "sri"]
TARGETS = CORE + ["pqi"]
SHORT = ["pci", "rqi", "rdi", "sri", "pqi"]
TAU = np.array([0.1, 0.5, 0.9])
GROUPS = ["open_cracks", "pothole_raveling", "patch_traces"]
INDIVIDUAL = [
    f"{k}_{s}_{unit}"
    for k, unit in [
        ("alligator_crack", "m2"),
        ("block_crack", "m2"),
        ("long_crack", "m"),
        ("trans_crack", "m"),
        ("pothole", "m2"),
        ("raveling", "m2"),
    ]
    for s in ("light", "heavy")
] + ["patch_strip_long_m", "patch_strip_trans_m", "patch_block_m2"]
C1A = "C1A_clean_natural_decay"
C1B = "C1B_systemic_shift_normal"
C2 = "C2_effective_maint"
C4A = "C4A_latent_routine_patching"
TRAFFIC = [
    "traffic_year",
    "natural_traffic_veh_per_day",
    "heavy_vehicle_ratio_pct",
    "traffic_granularity",
]
THICK = [
    "surface_thickness_cm",
    "base_thickness_cm",
    "total_thickness_cm",
    "design_deflection_001mm",
    "has_thickness_conflict",
]
CODES = [
    "alligator_crack",
    "block_crack",
    "long_crack",
    "trans_crack",
    "pothole",
    "raveling",
    "depression",
    "rutting",
    "wave",
    "bleeding",
    "patch_strip_long",
    "patch_strip_trans",
    "patch_block",
]
ITEM = [
    (c, sev)
    for j, c in enumerate(CODES)
    for sev in (["light", "medium", "heavy"] if not j else ["light", "heavy"] if j < 9 else ["none"])
]
NORM = [
    0.6,
    0.8,
    1,
    0.6,
    0.8,
    0.6,
    1,
    0.6,
    1,
    0.8,
    1,
    0.6,
    1,
    0.6,
    1,
    0.6,
    1,
    0.6,
    1,
    0.2,
    0.1,
    0.1,
    0.1,
]
UNITS = [
    "m" if c in ("long_crack", "trans_crack", "rutting", "patch_strip_long", "patch_strip_trans") else "m2"
    for c, s in ITEM
]
COLS = ["_".join([c] + ([s] if s != "none" else []) + [u]) for (c, s), u in zip(ITEM, UNITS)]
ID = "segment_id"
Y = "evaluation_year"
KEY = [ID, Y]
CELL = ["route_id", Y]
BATCH = ["route_id", "reported_year", "treatment_id"]
BASE = ["pci_standard", "dr_standard_pct", "open_cracks", "pothole_raveling", "patch_traces"]
FUNC = ["rqi", "rdi", "sri"]
IND = BASE + FUNC + ["pqi", "pbi", "pssi"]
LOW = BASE[1:]
JUMP = dict(zip(IND, [3, 0.1, 2, 0.2, 1, 2, 3, 8, 2, 10, 8]))
# Absolute departure from the network median for broad, signed displacement.
SHIFT = {"pci_standard": 3.0, "sri": 4.0, "rqi": 0.5, "rdi": 1.5, "pqi": 1.0, "pbi": 10.0, "pssi": 5.0}
C3 = "C3_low_sample_or_unready"
C4 = "C4_unrecorded_latent"


def _exclude(x, route, block):
    x = x.copy()
    x["spatial_block_1km_id"] = (
        x.route_id.astype(str)
        + "|"
        + x.direction_code
        + "|"
        + (x.start_stake_m // 1000).astype("Int64").astype(str)
    )
    if "spatial_block_id" in x:
        x["spatial_block_1km_id"] = x.spatial_block_1km_id.where(
            x.start_stake_m.notna() | x.spatial_block_id.isna(), x.spatial_block_id
        )
    if route is not None:
        x = x[x.route_id.ne(route)]
    if block is not None:
        skip = x.spatial_block_1km_id.eq(block)
        for col in ("spatial_block_id", "spatial_eval_block_id"):
            if col in x:
                skip |= x[col].eq(block).fillna(False)
        if match := re.fullmatch(r"(.+)_KM(\d+)", block):
            km = int(match[2]) * 1000
            skip |= x.route_id.eq(match[1]) & (
                x.start_stake_m.isna()
                | x.end_stake_m.isna()
                | (x.start_stake_m.lt(km + 1000) & x.end_stake_m.gt(km))
            )
        elif match := re.fullmatch(r"(.+)\|([^|]+)\|(\d+)", block):
            start = int(match[3]) * 1000
            skip |= (
                x.route_id.eq(match[1])
                & x.direction_code.eq(match[2])
                & x.start_stake_m.lt(start + 1000)
                & x.end_stake_m.gt(start)
            )
        x = x[~skip]
    return x.sort_values(KEY, ignore_index=True)


def build_duckdb_asphalt_panel(
    db_path, origin, *, h1_path=None, exclude_route_id=None, exclude_spatial_block_id=None
):
    db_path = Path(db_path)
    blocked = set()
    if h1_path is None:
        h1_path = db_path.parent.parent / "data/operational_inputs/h1/units.jsonl"
    elif not Path(h1_path).is_file():
        raise ValueError("H1 quality exclusions unavailable")
    if Path(h1_path).is_file():
        with Path(h1_path).open() as f:
            blocked = {
                r["inspection_id"]
                for r in map(json.loads, f)
                if r["status"] == "quality_blocked" and int(r["evaluation_year"]) <= origin
            }
    with duckdb.connect(str(db_path), read_only=True) as db:
        x = db.execute(
            """
        WITH aligned AS (
          SELECT m.segment_id,i.evaluation_year,i.source_table_type,i.inspection_id,i.pci_standard,
                 i.dr_standard_pct,i.inspected_area_m2,i.rqi,i.rdi,i.sri,i.pqi,i.pbi,i.pssi
          FROM inspections i JOIN segment_inspection_mapping m USING(inspection_id,source_table_type)
          WHERE i.source_table_type IN ('asphalt_PCI','PQI') AND i.evaluation_year <= ?
            AND m.confidence_status='verified_lane_unit' AND m.match_method='exact_lane_interval'
            AND m.coverage_ratio>=0.99
        ), st AS (
          SELECT segment_id,p.structure_category,p.base_category,p.has_thickness_conflict,
              surface_thickness_cm,base_thickness_cm,total_thickness_cm
          FROM segment_structure_mapping m JOIN pavement_structures p USING(structure_id)
          QUALIFY row_number() OVER(PARTITION BY segment_id ORDER BY m.overlap_length_m DESC,structure_id)=1
        ), tr AS (
          SELECT segment_id,m.traffic_year,m.source_granularity traffic_granularity,
                 natural_traffic_veh_per_day,heavy_vehicle_ratio_pct
          FROM segment_traffic_mapping m JOIN traffic_records t USING(traffic_record_id,traffic_year)
          WHERE m.traffic_year <= ?
          QUALIFY row_number() OVER(PARTITION BY segment_id,traffic_year
                                   ORDER BY m.overlap_length_m DESC,traffic_record_id)=1
        )
        SELECT s.segment_id,s.route_id,s.direction_code,s.lane_code,s.start_stake_m,s.end_stake_m,
               s.segment_length_m,r.opening_year,r.design_deflection_001mm,
               p.evaluation_year,p.evaluation_year-r.opening_year pavement_age,p.inspection_id,
               q.inspection_id inspection_id_pqi,coalesce(q.pci_standard,p.pci_standard) pci_standard,
               p.dr_standard_pct,p.inspected_area_m2,q.pqi,q.rqi,q.rdi,q.sri,q.pbi,q.pssi,
               st.* EXCLUDE(segment_id),tr.* EXCLUDE(segment_id)
        FROM aligned p JOIN segment_master s USING(segment_id) JOIN routes r USING(route_id)
        LEFT JOIN aligned q ON q.segment_id=p.segment_id AND q.evaluation_year=p.evaluation_year
            AND q.source_table_type='PQI'
        LEFT JOIN st ON st.segment_id=p.segment_id
        LEFT JOIN tr ON tr.segment_id=p.segment_id AND tr.traffic_year=p.evaluation_year
        WHERE p.source_table_type='asphalt_PCI' AND s.pavement_types_observed='asphalt'
          AND s.is_canonical_non_overlapping_grid=TRUE""",
            [origin, origin],
        ).df()
        old = x[x.evaluation_year.eq(2020)].set_index(ID).pci_standard
        duplicate = (
            x.route_id.eq("G80_GUANGYUN")
            & x.evaluation_year.eq(2025)
            & x.pci_standard.lt(100)
            & x.pci_standard.eq(x.segment_id.map(old))
        )
        x = x[~(duplicate | x.inspection_id.isin(blocked) | x.inspection_id_pqi.isin(blocked))]
        x = _exclude(x, exclude_route_id, exclude_spatial_block_id)
        d = db.execute(
            """SELECT d.inspection_id,lower(substr(d.distress_code,9)) code,
                          d.severity,d.measured_value
                          FROM distress_records d JOIN inspections i USING(inspection_id)
                          WHERE i.source_table_type='asphalt_PCI' AND i.evaluation_year<=?""",
            [origin],
        ).df()
        events = db.execute(
            """
          SELECT DISTINCT s.segment_id,s.route_id,o.reported_year,o.treatment_id,o.raw_measure_name,
                 e.event_status='conflict' conflict_flag,
                 (SELECT min(src.source_eval_year) FROM maintenance_observation_sources src
                    WHERE src.observation_id=o.observation_id AND src.source_table_type IN ('asphalt_PCI','PQI')
                      AND src.source_eval_year<=?) first_seen
          FROM segment_maintenance_mapping a JOIN segment_master s USING(segment_id)
          JOIN maintenance_events e USING(event_id)
          JOIN maintenance_event_observations l USING(event_id)
          JOIN maintenance_observations o ON o.observation_id=l.observation_id
            AND o.start_stake_m=s.start_stake_m AND o.end_stake_m=s.end_stake_m
            AND o.lane_code=s.lane_code AND o.direction_code=s.direction_code AND o.route_id=s.route_id
          WHERE a.source_granularity='lane_segment' AND o.reported_year<=?
          QUALIFY row_number() OVER (PARTITION BY o.observation_id)=1 AND first_seen IS NOT NULL
          ORDER BY 1,3,4""",
            [origin, origin],
        ).df()
    raw = d.pivot(index="inspection_id", columns=["code", "severity"], values="measured_value")
    raw = raw.reindex(columns=ITEM)
    raw.columns = COLS
    x = x.join(raw, on="inspection_id")
    for k, start, stop in zip(GROUPS, [0, 9, 20], [9, 13, 23]):
        x[k] = x[COLS[start:stop]].fillna(0).to_numpy() @ NORM[start:stop]
    x[COLS[-3:]] = x[COLS[-3:]].fillna(0)
    _mask_cols(x, x.has_thickness_conflict.eq(True), THICK[:3])
    x[IND] = x[IND].astype(float)
    x.attrs["distress_detail_available"] = True
    x.attrs["events"] = tuple(events[events.segment_id.isin(x.segment_id)].itertuples(index=False, name=None))
    return x


def _mask_cols(frame, bad, cols):
    for col in frame.columns.intersection(cols):
        frame[col] = frame[col].mask(bad)


def build_regional_asphalt_panel(
    source_panel, origin, *, exclude_route_id=None, exclude_spatial_block_id=None
):
    x = pd.DataFrame(source_panel).copy()
    if "as_of_year" in x:
        x[Y] = x.as_of_year
    for k in CORE + ["pbi", "pqi", "pssi", "dr_standard_pct"]:
        if k + "_t" in x:
            x[k] = x[k + "_t"]
    aliases = {
        "as_of_year": Y,
        "year": Y,
        "route": "route_id",
        "direction": "direction_code",
        "lane": "lane_code",
        "service_age_years": "pavement_age",
        "start_m": "start_stake_m",
        "end_m": "end_stake_m",
        "area_m2": "inspected_area_m2",
        "traffic_spatial_granularity": "traffic_granularity",
    }
    for src, dest in aliases.items():
        if dest not in x and src in x:
            x[dest] = x[src]
    x = x[x[Y].le(origin)].copy()
    for col in ["quality_blocked", "conflict"]:
        if col in x:
            x = x[~x[col].isin([True])]
    if "available_year" in x:
        x = x[x.available_year.isna() | x.available_year.le(x[Y])]
    for col in ("pavement_type", "pavement_types_observed"):
        if col in x:
            x = x[~x[col].isin(["cement", "水泥", "水泥混凝土"])]
    for k in (
        IND
        + INDIVIDUAL
        + ["pavement_age", "segment_length_m", "inspected_area_m2", "start_stake_m", "end_stake_m"]
    ):
        x[k] = pd.to_numeric(x.get(k, np.nan), errors="coerce").astype(float) if k in x else np.nan
    x["segment_length_m"] = x.segment_length_m.fillna(x.end_stake_m - x.start_stake_m)
    if "direction_code" not in x:
        x["direction_code"] = "UNKNOWN"
    if "lane_code" not in x:
        x["lane_code"] = "1"
    x["direction_code"] = (
        x.direction_code.str.upper().replace({"上行": "UP", "下行": "DOWN"}).fillna("UNKNOWN")
    )
    if "traffic_year" in x:
        _mask_cols(x, ~x.traffic_year.le(x[Y]).fillna(False), TRAFFIC)
    if "structure_thickness_conflict" in x:
        x["has_thickness_conflict"] = x.structure_thickness_conflict.eq(True) | x.get(
            "has_thickness_conflict", False
        )
    if "has_thickness_conflict" in x:
        _mask_cols(x, x.has_thickness_conflict.eq(True), THICK[:3])
    if "structure_effective_year" in x:
        _mask_cols(
            x,
            x.structure_effective_year.gt(x[Y]).fillna(False),
            [*THICK, "structure_category", "base_category"],
        )
    if "opening_year" in x:
        x["pavement_age"] = x.pavement_age.fillna(x[Y] - x.opening_year)
    x["pavement_age"] = x.pavement_age.where(x.pavement_age.ge(0))
    for k in CORE + ["pbi", "pqi"]:
        x[k] = x[k].where(x[k].between(0, 100))
    x["lane_code"] = x.lane_code.astype(str).str.upper().str.replace(r"\.0$", "", regex=True)
    x = _exclude(x, exclude_route_id, exclude_spatial_block_id)
    x.attrs["distress_detail_available"] = bool(x[INDIVIDUAL].notna().any().any())
    return x


# Summary indices have a small weight. A primary vote requires independent
# functional or distress evidence. The energy is not divided by channel count.
V = ["pci_standard", "dr_standard_pct", "pqi", "rqi", "rdi", "sri", "pbi", "pssi", *GROUPS]
EPS = dict(zip(V, [1, 0.05, 0.8, 0.8, 1, 3, 5, 3, 1, 0.1, 0.5]))
WEIGHT = dict(zip(V, [0.08, 0.04, 0.06, 1, 1, 1, 0.65, 0.65, 0.65, 0.75, 0.8]))
SUMMARY = ["pci_standard", "dr_standard_pct", "pqi"]
ROOM = dict(zip(V, [3, 0.1, 3, 3, 3, 3, 3, 3, 2, 0.2, 1]))
POST, PRE, CEIL, NONE, BOTH = [
    "post_inspection",
    "pre_inspection",
    "ceiling_indeterminate",
    "no_observable_jump",
    "both_or_ambiguous",
]
LATE = "likely_post_2025_insp_pending_2026"
EARLY = "likely_pre_2025_insp"
AFTER = "likely_post_2020_insp"
UNSURE = "likely_pre_or_ceiling"


def decide(pre, post, ceiling):
    """Direct and standardized evidence are in multiples of their jump thresholds."""
    return np.select(
        [ceiling, (pre >= 1) & (post >= 1), post >= 1, pre >= 1], [CEIL, BOTH, POST, PRE], default=NONE
    )


def take(p, m, years, fields):
    idx = pd.MultiIndex.from_arrays([m.segment_id, years])
    return p.reindex(idx)[fields].set_axis(m.index).astype(float)


def stratum(k, values):
    if k in LOW:
        return np.digitize(values, np.array([0.5, 2, 5]) * ROOM[k])
    return np.digitize(values, [85, 90, 95, 99])


def standardize(k, delta, center, scale, head):
    sign = -1 if k in LOW else 1
    gain = sign * delta
    excess = (sign * (delta - center) / scale).clip(-5, 5)
    pos = excess.clip(lower=0) * (head / ROOM[k]).clip(0, 1)
    # No restoration credit for a flat or declining raw indicator.
    return pos.where(gain > 0, excess.clip(upper=0)).where(delta.notna())


def joint(z, h, omit=()):
    keys = [k for k in V if k not in omit]
    a = z[keys]
    weights = pd.Series({k: WEIGHT[k] for k in keys})
    observed = a.notna()
    energy = (a.clip(lower=0).pow(2) * weights).sum(axis=1).pow(0.5)
    net = (a.clip(-3, 3) * weights).sum(axis=1) / (observed * weights).sum(axis=1).replace(0, np.nan)
    score = (energy + 0.12 * net).clip(lower=0)
    support = a.drop(columns=SUMMARY, errors="ignore").ge(0.5).any(axis=1)
    score = score.where(support, score.clip(upper=1.99)).where(observed.sum(axis=1) >= 2)
    threshold = pd.Series({k: ROOM[k] / 2 if k in LOW else 1 for k in keys})
    ceiling = ((h[keys] < threshold) | ~observed).all(axis=1)
    return score, ceiling


def classify_multi(m, evidence, omit=()):
    (pre, c1), (post, c2) = [joint(z, h, omit) for z, h in evidence]
    core = m.reported_year.between(2022, 2024)
    states = pd.Series(decide(pre / 2, post / 2, c1 & c2), index=m.index)
    states.loc[(pre >= 2) & (post >= 2) & (post - pre >= 1.5)] = POST
    states.loc[(pre >= 2) & (post >= 2) & (pre - post >= 1.5)] = PRE
    states.loc[m.reported_year == 2020] = np.where(post >= 2, AFTER, UNSURE)[m.reported_year == 2020]
    states.loc[m.reported_year == 2025] = np.where(pre >= 2, EARLY, LATE)[m.reported_year == 2025]
    states.loc[(pre.isna() & post.isna()) | (core & (pre.isna() | post.isna()))] = "unavailable"
    return states, pre, post


def batch_vote(s, t):
    s = s[s != "unavailable"]
    if not len(s):
        return "unavailable"
    shares = s.value_counts(normalize=True)
    if t == 2020:
        return AFTER if shares.get(AFTER, 0) >= 0.4 else UNSURE
    if t == 2025:
        return EARLY if shares.get(EARLY, 0) >= 0.4 else LATE
    a, b = shares.get(POST, 0), shares.get(PRE, 0)
    if max(a, b) >= 0.4 and abs(a - b) >= 0.15:
        return POST if a > b else PRE
    if shares.get(CEIL, 0) >= 0.5:
        return CEIL
    return NONE if shares.get(NONE, 0) >= 0.35 else BOTH


def _votes(p, events, ctrl):
    """Compare both sides of each reported year, using only eligible controls."""
    m = events.reset_index(drop=True)
    levels = [take(p.set_index(KEY), m, m.reported_year + j, V) for j in (-1, 0, 1)]
    evidence = []
    for side, (a, b) in enumerate(itertools.pairwise(levels)):
        z, head = {}, {}
        for k in V:
            start = a[k]
            head[k] = (start if k in LOW else 100 - start).where(b[k].notna())
            delta = ctrl["d_" + k]
            med, mad = delta.median(), (delta - delta.median()).abs().median()
            center, spread = pd.Series(med, index=m.index), pd.Series(mad, index=m.index)
            keys = [m.route_id, m.reported_year + side - 1]
            for band in (False, True):
                groups = [ctrl.route_id, ctrl.evaluation_year]
                if band:
                    groups.append(stratum(k, ctrl[k]))
                    keys.append(stratum(k, start))
                grouped = delta.groupby(groups)
                ix = pd.MultiIndex.from_arrays(keys)
                use = grouped.count().reindex(ix).fillna(0).to_numpy() >= (20 if band else 1)
                if band:
                    use &= m.reported_year.isin([2020, 2025]).to_numpy()
                deviation = (delta - grouped.transform("median")).abs()
                center.loc[use] = grouped.median().reindex(ix).to_numpy()[use]
                spread.loc[use] = deviation.groupby(groups).median().reindex(ix).to_numpy()[use]
            z[k] = standardize(k, b[k] - a[k], center, (1.4826 * spread).clip(lower=EPS[k]), head[k])
        evidence.append((pd.DataFrame(z), pd.DataFrame(head)))
    votes = classify_multi(m, evidence)[0]
    m["timing"] = "unavailable"
    for (_, year, _), ids in m.groupby(BATCH).groups.items():
        m.loc[ids, "timing"] = batch_vote(votes.loc[ids], year)
    return m


def build_causal_transitions(panel, origin):
    p = panel[panel[Y].le(origin)].copy()
    records = p.attrs.pop("events", ())
    fields = [ID, *BATCH, "raw_measure_name", "conflict_flag"]
    events = pd.DataFrame(records, columns=[*fields, "first_seen"])
    events = events.loc[events.first_seen.le(origin), fields]
    if "raw_measure_name" in p and p.raw_measure_name.notna().any():
        e = p[p.raw_measure_name.notna()].copy()
        e["reported_year"] = e.get("reported_year", e.get("maintenance_reported_year", e[Y]))
        e["treatment_id"] = e.get("treatment_id", e.raw_measure_name)
        e["conflict_flag"] = e.get("conflict_flag", False)
        external = e[fields].drop_duplicates()
        events = pd.concat([events, external], ignore_index=True).drop_duplicates() if records else external
    events = events[events.segment_id.isin(p.segment_id) & events.reported_year.le(origin)]
    nxt = p[KEY + IND].assign(evaluation_year=p[Y] - 1)
    x = p.drop(columns=["raw_measure_name", "family"], errors="ignore").merge(
        nxt, on=KEY, suffixes=("", "_end"), validate="1:1"
    )
    x["end_year"] = x[Y] + 1
    years = pd.MultiIndex.from_frame(events[[ID, "reported_year"]])

    def recorded(offset):
        return pd.MultiIndex.from_arrays([x.segment_id, x[Y] + offset]).isin(years)

    blank = x["blank_history"] = ~(recorded(0) | recorded(1))
    ctrl = blank & ~recorded(-1)
    jump = shift = pd.Series(False, index=x.index)
    for k in IND:
        delta = x["d_" + k] = (x[k + "_end"] - x[k]).round(9)
        groups = [x.route_id, x[Y]]
        g = delta.where(blank).groupby(groups)
        center = g.transform("median")
        sign = -1 if k in LOW else 1
        jump = jump | ((sign * delta > 0) & (sign * (delta - center).round(9) >= JUMP[k] - 1e-9))
        if k in SHIFT and delta[ctrl].notna().any():
            deviation = center - delta[ctrl].median()
            same = (delta * np.sign(deviation) > 0).where(blank & delta.notna())
            share = same.groupby(groups).transform("mean")
            shift = shift | ((g.transform("count") >= 100) & (deviation.abs() >= SHIFT[k]) & (share >= 0.6))
    x["systemic_shift"], x["excess_jump"] = shift, jump
    x["data_subclass"] = np.select([~blank, jump, shift], [C3, C4, C1B], default=C1A)
    x["raw_measure_name"] = pd.Series(None, index=x.index, dtype=object)
    if len(events) and ctrl.any():
        m = _votes(p, events, x[ctrl])
        counts = m.groupby([ID, "reported_year"]).size()
        overlap = (
            sum(
                counts.reindex(
                    pd.MultiIndex.from_arrays([m.segment_id, m.reported_year + j]), fill_value=0
                ).to_numpy()
                for j in (-1, 0, 1)
            )
            > 1
        )
        ok = ~overlap & ~m.conflict_flag & m.timing.isin([AFTER, POST, EARLY])
        chosen = m[ok].assign(evaluation_year=m.reported_year - m.timing.eq(EARLY).astype(int))
        labels = chosen.set_index(KEY).raw_measure_name
        action = labels.reindex(pd.MultiIndex.from_frame(x[KEY])).set_axis(x.index)
        support = x.groupby(action)
        gold = (
            action.isin(FAMILY)
            & (support.d_pci_standard.transform("count") >= 30)
            & (support.d_pqi.transform("count") >= 15)
        )
        x.loc[gold, "data_subclass"] = C2
        x["raw_measure_name"] = action.where(gold)
    x["family"] = x.raw_measure_name.map(FAMILY)
    x["data_class"] = x.data_subclass.where(~x.data_subclass.isin([C1A, C1B]), "C1_normal")
    x["training_weight"] = x.data_subclass.isin([C1A, C2]).astype(float)
    x["z_deg"] = x.d_pci_standard.lt(-0.5).astype(int)
    return x


def lane_rank(x):
    return (
        x.lane_code.astype(str)
        .map({**dict(zip("ABCDEF", [1, 1, 2, 2, 3, 3])), **{str(i): i for i in range(1, 7)}})
        .fillna(1)
    )


def extract_features(x, group="F0"):
    if group not in ("F0", "F1"):
        raise ValueError(group)
    z = x[
        CORE + ["dr_standard_pct", "pbi", "pssi", "pavement_age", "segment_length_m", "inspected_area_m2"]
    ].copy()
    for k in ["rqi", "rdi", "sri", "pbi", "pssi"]:
        z["is_obs_" + k] = x[k].notna()
    for k, s in zip(CORE, SHORT):
        z["headroom_" + s] = 100 - x[k]
    z["pci_is_100"] = x.pci_standard.ge(99.999)
    for k in INDIVIDUAL + GROUPS:
        z["log1p_" + k] = np.log1p(x[k])
    for k in GROUPS:
        z["has_" + k] = x[k].gt(0)
    z["has_any_distress"] = x[INDIVIDUAL].gt(0).any(axis=1)
    z["lane_rank"] = lane_rank(x)
    z["is_primary_lane_ab"] = z.lane_rank.eq(1)
    z["direction_code"] = x.direction_code.eq("UP")
    if group == "F1":
        x = x.reindex(
            columns=list(dict.fromkeys([*x, *THICK, *TRAFFIC, "structure_category", "base_category"]))
        ).copy()
        _mask_cols(x, x.has_thickness_conflict.eq(True), THICK[:3])
        if not (x.traffic_year.le(x.evaluation_year) & x.natural_traffic_veh_per_day.notna()).any() and not (
            x[THICK[:3] + ["structure_category", "base_category"]].notna().any().any()
        ):
            return z.astype(float)
        ok = x.traffic_year.le(x.evaluation_year)
        z["log1p_natural_traffic_veh_per_day"] = np.log1p(x.natural_traffic_veh_per_day.where(ok))
        z["heavy_vehicle_ratio_pct"] = x.heavy_vehicle_ratio_pct.where(ok)
        z["traffic_is_obs"] = ok & x.natural_traffic_veh_per_day.notna()
        z["traffic_is_corridor_shared"] = ok & x.traffic_granularity.eq("full_corridor_shared_summary")
        z["traffic_lag_years"] = (x.evaluation_year - x.traffic_year).where(ok)
        for k, levels in [
            ("structure_category", ["subgrade", "bridge", "tunnel"]),
            (
                "base_category",
                ["semi_rigid_base", "rigid_base", "composite_base", "not_applicable_or_unspecified"],
            ),
        ]:
            for v in levels:
                z[k + "_" + v] = x[k].eq(v)
        z[THICK] = x[THICK]
        z["base_thickness_is_obs"] = x.base_thickness_cm.notna()
    return z.astype(float)


class FoldScaler:
    """Weighted moments; median fill uses only eligible training rows."""

    def fit(self, X, w=None):
        self.imp = SimpleImputer(strategy="median", keep_empty_features=True)
        filled = self.imp.fit_transform(X)
        # Exact constants can yield tiny negative roundoff variances under weighted updates.
        self.constant = np.ptp(filled, axis=0) == 0
        filled[:, self.constant] = 0.0
        self.std = StandardScaler().fit(filled, sample_weight=w)
        return self

    def transform(self, X):
        filled = self.imp.transform(X)
        filled[:, self.constant] = 0.0
        return np.ascontiguousarray(self.std.transform(filled))


def build_causal_lags(x):
    """Direct calendar lookups of origin observations; require consecutive lags."""
    ks = CORE + ["open_cracks", "patch_traces"]
    ref = x.set_index(KEY)[ks]
    if not ref.index.is_unique:
        raise ValueError("Duplicate segment-year")
    z = pd.DataFrame(index=x.index)
    for j in [1, 2]:
        idx = pd.MultiIndex.from_arrays([x.segment_id, x.evaluation_year - j])
        z[f"has_lag{j}"] = idx.isin(ref.index)
        if j == 1:
            diff = x[ks].to_numpy() - ref.reindex(idx).to_numpy()
            z[["prev_d_" + k for k in SHORT[:4] + ks[4:]]] = diff
    z["has_lag2"] &= z.has_lag1
    return z[["has_lag1", "has_lag2", *z.filter(like="prev_d_")]]


def build_corridor_edges(x, radius_m=500):
    """Directed positional edges. Subset x to permitted fold before building."""
    if not 200 <= radius_m <= 500:
        raise ValueError(radius_m)
    keys = ["route_id", "direction_code", "evaluation_year"]
    a = x[keys + ["start_stake_m"]].copy()
    a["rank"] = lane_rank(x)
    a["i"] = np.arange(len(a))
    a = a.dropna(subset=["start_stake_m"]).sort_values(keys + ["rank", "start_stake_m"])
    edges = []
    for _, g in a.groupby(keys + ["rank"], sort=False):
        p = g.start_stake_m.to_numpy()
        ix = g.i.to_numpy()
        for j in range(1, len(p)):
            d = p[j:] - p[:-j]
            keep = (d > 0) & (d <= radius_m)
            if not keep.any():
                break
            u, v = ix[:-j][keep], ix[j:][keep]
            edges.extend([np.column_stack((u, v, d[keep])), np.column_stack((v, u, -d[keep]))])
    b = a.merge(a, on=keys + ["start_stake_m"])
    b = b[(b.rank_x - b.rank_y).abs() == 1]
    edges.append(np.column_stack((b.i_x, b.i_y, np.zeros(len(b)))))
    e = pd.DataFrame(np.vstack(edges), columns=["src", "dst", "offset_m"]).astype({"src": int, "dst": int})
    e["adjacent_lane"] = e.offset_m.eq(0)
    return e


def synthesize_pqi(core_q, pbi_t):
    """Return ordered PQI quantiles and analytical bounds on the median when incomplete."""
    q = np.sort(np.clip(np.asarray(core_q, float), 0, 100), axis=-1)
    pbi = np.asarray(pbi_t, float).reshape(-1, 1).clip(0, 100)
    components = np.concatenate([q, np.repeat(pbi[:, None], 3, axis=2)], axis=1)
    weights = np.array([0.35, 0.30, 0.15, 0.10, 0.10])
    weighted = components * weights[None, :, None]
    lower = np.nansum(weighted[:, :, 1], axis=1)
    upper = lower + np.isnan(components[:, :, 1]) @ (100 * weights)
    return np.clip(weighted.sum(axis=1), 0, 100), lower.clip(0, 100), upper.clip(0, 100)


def prediction_frame(current, core, risk):
    from . import META

    result = current[[k for k in ["identity", ID] if k in current]].reset_index(drop=True).assign(**META)
    core = np.sort(np.clip(core, 0, 100), axis=-1)
    core[current[CORE].isna().to_numpy()] = np.nan
    core[~lane_rank(current).eq(1).to_numpy(), 1:] = np.nan
    pqi, lo, hi = synthesize_pqi(core, current.pbi)
    result["pqi_bound_lo"], result["pqi_bound_hi"] = lo, hi
    for name, quantiles in zip(
        SHORT + ["pbi"],
        [*core.transpose(1, 0, 2), pqi, np.repeat(current.pbi.to_numpy()[:, None], 3, axis=1)],
    ):
        result[[name + "_q10", name + "_q50", name + "_q90"]] = quantiles
    result["p_deg"] = np.clip(risk, 0, 1)
    return result
