"""Causal panel, prediction roster and disjoint natural / treatment samples."""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from . import CFG
from ._shared import BLOCK, CORE, FIVE, KEY, ds

_R = CFG["routing"]
_YEAR = "evaluation_year"
_DOMAINS = ("pci_version", "pci_basis", "pci_domain", "pci_standard_version")
_STRUCT = [*ds.THICK, "structure_category", "base_category", "structure_effective_year"]
_MEASURES = list(
    dict.fromkeys(
        ds.IND
        + ds.INDIVIDUAL
        + [
            "pavement_age",
            "segment_length_m",
            "inspected_area_m2",
            "start_stake_m",
            "end_stake_m",
        ]
    )
)


@dataclass(frozen=True)
class Vintage:
    origin: int
    panel: pd.DataFrame
    origin_roster: pd.DataFrame
    pairs: pd.DataFrame
    donors: pd.DataFrame
    donor_pairs: pd.DataFrame
    excluded_donor_rows: int


@dataclass(frozen=True)
class DataConditionProfile:
    origin: int
    horizon: int
    history_cycles: int
    route_count: int
    natural_pairs: int
    spatial_blocks: int
    donor_routes: int
    donor_cycles: int
    donor_pairs: int
    donor_blocks: int
    excluded_donor_rows: int
    unique_ages: int
    age_span: float
    missing_age_fraction: float
    non_c1a_rate: float
    positive_jump_rate: float
    large_jump_rate: float
    jump_rate_change: float
    distress_fraction: float
    maintenance_events: int
    maint_pairs: int
    f1_available: bool
    metric_counts: dict[str, int]


def load_asphalt_panel(db_path: Path, origin: int, *, h1_path: Path) -> pd.DataFrame:
    """The v3.5 loader opens DuckDB with read_only=True and binds the origin in SQL."""
    return ds.build_duckdb_asphalt_panel(db_path, origin, h1_path=h1_path)


def _number(p, k):
    return (
        pd.to_numeric(p[k], errors="coerce")
        if k in p
        else pd.Series(np.nan, index=p.index)
    )


def _events(p, origin):
    # Keep both time axes for later prequential refits, including late disclosures.
    keys = set(zip(p.segment_id, p.route_id))
    records = []
    for e in p.attrs.get("events", ()):
        if tuple(e[:2]) not in keys or pd.isna(e[2]) or e[2] > origin:
            continue
        if pd.isna(e[-1]):
            records.append((*e[:3], "unknown", "unknown", True, e[2]))
        elif e[-1] <= origin:
            records.append(tuple(e))
    if "raw_measure_name" in p:
        names = p.raw_measure_name
        active = names.notna() & names.astype(str).str.strip().ne("")
        reported = _number(p, "reported_year").fillna(
            _number(p, "maintenance_reported_year")
        )
        reported = reported.fillna(p.evaluation_year)
        seen = _number(p, "maintenance_available_year")
        timely = active & reported.le(origin) & seen.le(origin)
        # Undated records cannot establish a C2 label. Quarantine the affected
        # transition from natural training without using the unknown action.
        missing = active & seen.isna() & reported.le(origin)
        conflict = p.get("conflict_flag", pd.Series(False, index=p.index)).fillna(True)
        treatment = p.get("treatment_id", names).fillna(names)
        use = timely | missing
        records.extend(
            zip(
                p.segment_id[use],
                p.route_id[use],
                reported[use].astype(int),
                treatment[use].mask(missing, "unknown"),
                names[use].mask(missing, "unknown"),
                (conflict | missing)[use],
                seen[use].fillna(p.evaluation_year).astype(int),
            )
        )
    return tuple(dict.fromkeys(records))


def _screen(panel: pd.DataFrame, origin: int) -> pd.DataFrame:
    p = panel.copy()
    for old, new in (
        ("as_of_year", _YEAR),
        ("year", _YEAR),
        ("service_age_years", "pavement_age"),
        ("start_m", "start_stake_m"),
        ("end_m", "end_stake_m"),
        ("route", "route_id"),
        ("lane", "lane_code"),
        ("direction", "direction_code"),
        *[(k + "_t", k) for k in FIVE + ["pqi", "pssi", "dr_standard_pct"]],
    ):
        if new not in p and old in p:
            p[new] = p[old]
    if not {*KEY, _YEAR}.issubset(p):
        raise ValueError("required panel keys: segment_id, route_id, evaluation_year")
    year = _number(p, _YEAR)
    p = p.loc[year.le(origin)].reset_index(drop=True)
    p[_YEAR] = pd.to_numeric(p[_YEAR])
    if (
        p[KEY].isna().any().any()
        or p.duplicated(KEY + [_YEAR]).any()
        or (p[_YEAR] % 1).any()
    ):
        raise ValueError("invalid or duplicate unit-year key")
    p[_YEAR] = p[_YEAR].astype(int)
    for k in ("pavement_type", "pavement_types_observed"):
        if k in p and p[k].isin(["cement", "水泥", "水泥混凝土"]).any():
            raise ValueError("asphalt panel required")
    for name in _MEASURES:
        p[name] = _number(p, name).astype(float)
    for name in [*FIVE, "pqi"]:
        p[name] = p[name].where(p[name].between(0, 100))
    p["segment_length_m"] = p.segment_length_m.fillna(p.end_stake_m - p.start_stake_m)
    for col in ("direction_code", "lane_code"):
        if col not in p:
            p[col] = "UNKNOWN"
        p[col] = p[col].astype("string").fillna("UNKNOWN")
    if BLOCK not in p:
        km = (p.start_stake_m // 1000).astype("Int64").astype("string")
        p[BLOCK] = p.route_id.astype(str) + "|" + p.direction_code + "|" + km
    p[BLOCK] = p[BLOCK].astype("string").fillna("UNKNOWN")
    p["pavement_age"] = p.pavement_age.fillna(
        p.evaluation_year - _number(p, "opening_year")
    )
    p["pavement_age"] = p.pavement_age.where(p.pavement_age.ge(0))
    blocked = _number(p, "available_year").gt(p.evaluation_year)
    for k in ("quality_blocked", "conflict"):
        if k in p:
            blocked |= p[k].eq(True).fillna(False)
    ds._mask_cols(p, blocked, ds.IND + ds.INDIVIDUAL + ds.COLS)
    # Effective year alone does not establish information availability.
    traffic = _number(p, "traffic_year").le(p.evaluation_year) & _number(
        p, "traffic_available_year"
    ).le(p.evaluation_year)
    structure = _number(p, "structure_available_year").le(p.evaluation_year)
    structure &= ~_number(p, "structure_effective_year").gt(p.evaluation_year)
    ds._mask_cols(
        p, ~traffic.fillna(False), ds.TRAFFIC + ["traffic_spatial_granularity"]
    )
    ds._mask_cols(p, ~structure.fillna(False), _STRUCT)
    for k in ("has_thickness_conflict", "structure_thickness_conflict"):
        if k in p:
            ds._mask_cols(p, p[k].eq(True).fillna(False), ds.THICK[:3])
    records = _events(p, origin)
    # Prevent v3.5 from re-inserting raw inline events with no availability check.
    p = p.drop(
        columns=[
            "raw_measure_name",
            "treatment_id",
            "family",
            "conflict_flag",
            "reported_year",
            "maintenance_reported_year",
        ],
        errors="ignore",
    )
    p.attrs = {
        "events": records,
        "distress_detail_available": bool(p[ds.INDIVIDUAL].notna().any().any()),
    }
    return p


def _label_transitions(p, origin):
    """Use v3.5 votes but assign dates only to selected, unique actions.

    The legacy empty selection can re-expand on assigning a full-index Series.
    An empty vote must quarantine recorded actions, not remove untreated units.
    """
    if not p.attrs["events"]:
        return ds.build_causal_transitions(p, origin)
    events = pd.DataFrame(
        p.attrs["events"],
        columns=[
            "segment_id",
            *ds.BATCH,
            "raw_measure_name",
            "conflict_flag",
            "first_seen",
        ],
    ).drop(columns="first_seen")
    nxt = p[ds.KEY + ds.IND].assign(evaluation_year=p.evaluation_year - 1)
    x = p.merge(nxt, on=ds.KEY, suffixes=("", "_end"), validate="1:1")
    x["end_year"] = x.evaluation_year + 1
    times = pd.MultiIndex.from_frame(events[["segment_id", "reported_year"]])

    def recorded(offset):
        return pd.MultiIndex.from_arrays(
            [x.segment_id, x.evaluation_year + offset]
        ).isin(times)

    blank = ~(recorded(0) | recorded(1))
    ctrl = blank & ~recorded(-1)
    x["blank_history"] = blank
    jump = pd.Series(False, index=x.index)
    shift = jump.copy()
    groups = [x.route_id, x.evaluation_year]
    for k in ds.IND:
        delta = x["d_" + k] = (x[k + "_end"] - x[k]).round(9)
        g = delta.where(blank).groupby(groups)
        center = g.transform("median")
        sign = -1 if k in ds.LOW else 1
        jump |= (sign * delta > 0) & (
            sign * (delta - center).round(9) >= ds.JUMP[k] - 1e-9
        )
        if k in ds.SHIFT and delta[ctrl].notna().any():
            deviation = center - delta[ctrl].median()
            same = (delta * np.sign(deviation) > 0).where(blank & delta.notna())
            shift |= (
                (g.transform("count") >= 100)
                & (deviation.abs() >= ds.SHIFT[k])
                & (same.groupby(groups).transform("mean") >= 0.6)
            )
    x["systemic_shift"], x["excess_jump"] = shift, jump
    x["data_subclass"] = np.select(
        [~blank, jump, shift], [ds.C3, ds.C4, ds.C1B], default=ds.C1A
    )
    x["raw_measure_name"] = pd.Series(None, index=x.index, dtype=object)
    if ctrl.any():
        votes = ds._votes(p, events, x[ctrl])
        counts = votes.groupby(["segment_id", "reported_year"]).size()
        adjacent = sum(
            counts.reindex(
                pd.MultiIndex.from_arrays([votes.segment_id, votes.reported_year + j]),
                fill_value=0,
            ).to_numpy()
            for j in (-1, 0, 1)
        )
        valid = (
            (adjacent == 1)
            & votes.conflict_flag.eq(False)
            & votes.timing.isin([ds.AFTER, ds.POST, ds.EARLY])
        )
        chosen = votes.loc[valid].copy()
        if not chosen.empty:
            chosen["evaluation_year"] = chosen.reported_year - chosen.timing.eq(
                ds.EARLY
            ).astype(int)
            labels = chosen.set_index(ds.KEY).raw_measure_name
            action = labels.reindex(pd.MultiIndex.from_frame(x[ds.KEY])).set_axis(
                x.index
            )
            support = x.groupby(action)
            ok = (
                action.isin(ds.FAMILY)
                & support.d_pci_standard.transform("count").ge(
                    CFG["conditional"]["min_pci"]
                )
                & support.d_pqi.transform("count").ge(CFG["conditional"]["min_pqi"])
            )
            x.loc[ok, "data_subclass"] = ds.C2
            x["raw_measure_name"] = action.where(ok)
    x["family"] = x.raw_measure_name.map(ds.FAMILY)
    x["z_deg"] = x.d_pci_standard.lt(-CFG["risk"]["degradation"]).astype(int)
    return x


def _same_basis(panel, current):
    """Keep the origin PCI basis in *all* historical, donor and calibration vintages."""
    domains = [
        k
        for k in _DOMAINS
        if any(k in g and g[k].notna().any() for g in (panel, current))
    ]
    if not domains:
        return panel
    keep = pd.Series(True, index=panel.index)
    for k in domains:
        labels = current[k].dropna().unique() if k in current else []
        if len(labels) > 1:
            raise ValueError("mixed PCI bases at forecast origin; separate the panels")
        if not len(labels) or k not in panel:
            keep[:] = False
            break
        keep &= panel[k].eq(labels[0]).fillna(False)
    filtered = panel.loc[keep].reset_index(drop=True)
    ids = set(zip(filtered.segment_id, filtered.route_id))
    filtered.attrs["events"] = tuple(
        e for e in panel.attrs["events"] if tuple(e[:2]) in ids
    )
    return filtered


def _pairs(panel, origin):
    # v3.5 uses segment_id + year. Factorize route-specific identifiers when required.
    p = panel.copy()
    records = p.attrs["events"]
    if (
        p.segment_id.duplicated().any()
        and p.groupby("segment_id").route_id.nunique().gt(1).any()
    ):
        codes, units = pd.factorize(pd.MultiIndex.from_frame(p[KEY]))
        p["segment_id"] = codes
        aliases = {}
        for i, unit in enumerate(units):
            aliases.setdefault(unit[:2], []).append(i)
        p.attrs["events"] = tuple(
            (i, *e[1:]) for e in records for i in aliases.get(e[:2], ())
        )
    else:
        units = None
    x = _label_transitions(p, origin)
    if units is not None:
        x["segment_id"] = units.get_level_values(0).take(x.segment_id)
    x = x[x.d_pci_standard.notna()].reset_index(drop=True)
    x.attrs.clear()
    x["natural_weight"] = x.data_subclass.eq(ds.C1A).astype(float)
    x["maint_weight"] = x.data_subclass.eq(ds.C2).astype(float)
    x["training_weight"] = x.natural_weight
    return x


def _road(frame):
    """Explicit corridor ID takes priority over GD suffixed route aliases."""
    canonical = (
        frame.route_id.astype(str)
        .str.upper()
        .str.extract(r"^([GS]\d+)(?:_|$)", expand=False)
    )
    inferred = canonical.fillna(frame.route_id.astype(str))
    return (
        frame.physical_route_id.fillna(inferred)
        if "physical_route_id" in frame
        else inferred
    )


def _isolated_donors(target, donors):
    # Reject held routes and duplicate IDs. For aliases, test the union of
    # [start, end) intervals in O((n+m) log n), allowing touching boundaries.
    bad = donors.route_id.isin(target.route_id) | donors.segment_id.isin(
        target.segment_id
    )
    for road, ix in donors.groupby(_road(donors)).groups.items():
        ref = target.loc[
            _road(target).eq(road), ["start_stake_m", "end_stake_m"]
        ].drop_duplicates()
        if ref.empty:
            continue
        if not ref.end_stake_m.gt(ref.start_stake_m).all():
            bad.loc[ix] = True
            continue
        x, y = ref.sort_values("start_stake_m").to_numpy().T
        a, b = donors.loc[ix, ["start_stake_m", "end_stake_m"]].to_numpy().T
        j = np.searchsorted(x, b, side="left")
        overlap = (j > 0) & (np.maximum.accumulate(y)[np.maximum(0, j - 1)] > a)
        bad.loc[ix] |= ~(b > a) | overlap
    # One overlap excludes all years of the unit, including its event history.
    bad = bad.groupby([donors.route_id, donors.segment_id]).transform("any")
    keep = donors.loc[~bad].reset_index(drop=True)
    ids = set(zip(keep.segment_id, keep.route_id))
    keep.attrs["events"] = tuple(e for e in donors.attrs["events"] if e[:2] in ids)
    return keep, int(bad.sum())


def build_vintage(
    panel: pd.DataFrame, origin: int, donors: pd.DataFrame | None = None
) -> Vintage:
    p = _screen(panel, origin)
    current = p[p.evaluation_year.eq(origin)].reset_index(drop=True)
    current.attrs.clear()
    full = p
    p = _same_basis(p, current)
    pairs = _pairs(p, origin)
    if donors is None or donors.empty:
        d, other, n = p.iloc[:0].copy(), pairs.iloc[:0].copy(), 0
        d.attrs["events"] = ()
    else:
        d, n = _isolated_donors(full, _same_basis(_screen(donors, origin), current))
        other = _pairs(d, origin)
    return Vintage(origin, p, current, pairs, d, other, n)


def build_profile(vintage: Vintage, horizon: int = 1) -> DataConditionProfile:
    v = vintage
    cur = v.origin_roster
    pairs = v.pairs
    nat = pairs[pairs.natural_weight.gt(0)]
    donors = v.donor_pairs[v.donor_pairs.natural_weight.gt(0)]
    active = nat if len(nat) >= _R["min_pairs"] else donors if not donors.empty else nat
    age = active.pavement_age.dropna()
    positive = pairs.d_pci_standard.gt(0)
    rates = positive.groupby(pairs.end_year).mean()
    info = cur.columns.intersection(
        ds.THICK[:4]
        + ["structure_category", "base_category", "natural_traffic_veh_per_day"]
    )
    return DataConditionProfile(
        origin=v.origin,
        horizon=horizon,
        history_cycles=int(nat.end_year.nunique()),
        route_count=int(cur.route_id.nunique()),
        natural_pairs=len(nat),
        spatial_blocks=int(nat[BLOCK].nunique() - nat[BLOCK].eq("UNKNOWN").any()),
        donor_routes=int(donors.route_id.nunique()),
        donor_cycles=int(donors.end_year.nunique()),
        donor_pairs=len(donors),
        donor_blocks=int(donors[BLOCK].nunique() - donors[BLOCK].eq("UNKNOWN").any()),
        excluded_donor_rows=v.excluded_donor_rows,
        unique_ages=int(age.nunique()),
        age_span=float(age.max() - age.min()) if len(age) else 0.0,
        missing_age_fraction=float(cur.pavement_age.isna().mean()) if len(cur) else 1.0,
        non_c1a_rate=float(1 - len(nat) / len(pairs)) if len(pairs) else 0.0,
        positive_jump_rate=float(positive.mean()) if len(pairs) else 0.0,
        large_jump_rate=float(pairs.d_pci_standard.ge(_R["pci_jump_size"]).mean())
        if len(pairs)
        else 0.0,
        jump_rate_change=float(rates.diff().abs().max()) if len(rates) > 1 else 0.0,
        distress_fraction=float(cur[ds.INDIVIDUAL].notna().any(axis=1).mean())
        if len(cur)
        else 0.0,
        maintenance_events=sum(not e[5] for e in v.panel.attrs["events"]),
        maint_pairs=int(pairs.maint_weight.sum()),
        f1_available=bool(cur[info].notna().any().any()),
        metric_counts={k: int(active["d_" + k].notna().sum()) for k in CORE},
    )
