"""Canonical annual road panels. No imputation of missing condition measurements."""
from hashlib import sha256

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from . import CFG, PCI, SUBINDICES, require_history

WEIGHTS = [f"pqi_weight_{i}" for i in SUBINDICES]


def feature_columns(columns):
    """Do not even request retrospective flags or outcomes in an inference read."""
    return [c for c in columns if not c.startswith(("target_", "eval_")) and not c.endswith("_duplicate_flag")
            and c not in ("after_eval_year", "split")]


def _partition(block, seed):
    draw = int(sha256(f"{seed}:{block}".encode()).hexdigest(), 16) % 10
    return "prob" if draw == 0 else "interval" if draw in (1, 2) else "fit"


class PanelForecastAdapter:
    """Accept local or external canonical columns, including PCI-only snapshots.

    Required: route_id, segment_id, as_of_year, pci_standard_t. Use start_stake_m
    for 1 km clustering. Without chainage or a supplied block, one whole route
    is treated as one cluster. Unknown grade/profile combinations retain PCI.
    """
    def __init__(self, cfg=CFG, *, scenario=False):
        self.cfg = cfg
        self.scenario = scenario

    def adapt(self, source, *, origin=None, cutoff=None):
        if origin is not None and cutoff is not None:
            raise ValueError("Choose an inference origin or a historical cutoff")
        keys = ["route_id", "segment_id", "as_of_year"]
        columns = source.columns if isinstance(source, pd.DataFrame) else pq.read_schema(source).names
        if not set(keys+[PCI+"_t"]).issubset(columns):
            raise ValueError("Need route, segment, origin and PCI columns")
        if cutoff is not None and "target_pci_standard_t1" not in columns:
            raise ValueError("A training panel needs observed annual PCI targets")
        dated = "after_eval_year" in columns
        if isinstance(source, pd.DataFrame):
            if origin is not None:
                rows = source.loc[source.as_of_year.eq(origin), feature_columns(columns)]
            elif cutoff is not None:
                rows = source[source.after_eval_year.le(cutoff) if dated else source.as_of_year.lt(cutoff)]
            else:
                rows = source.copy()
        else:
            options = {}
            if origin is not None:
                options = dict(columns=feature_columns(columns),
                               filters=[("as_of_year", "=", origin)])
            elif cutoff is not None:
                options = dict(filters=[("after_eval_year", "<=", cutoff) if dated else ("as_of_year", "<", cutoff)])
            rows = pd.read_parquet(source, **options)
        if rows.empty or rows[keys].isna().any().any():
            raise ValueError("Empty panel or missing route/segment/year key")
        rows = rows.reset_index(drop=True)
        for key in ("route_id", "segment_id"):
            rows[key] = rows[key].astype(str)
            if rows[key].str.strip().eq("").any():
                raise ValueError(f"Empty {key}")
        if rows.duplicated(keys).any():
            raise ValueError("Duplicate route/segment/year key")
        if not (rows.as_of_year % 1 == 0).all():
            raise ValueError("Expected integer origin years")
        rows["as_of_year"] = rows.as_of_year.astype(int)
        for field in ("traffic_year", "maint_max_source_year_t", "maint_max_conflict_year_t"):
            if field in rows and (rows[field] > rows.as_of_year).any():
                raise ValueError(f"Future evidence in {field}")
        for lag in (1, 2):
            field = f"lag{lag}_evaluation_year"
            if field in rows and (rows[field] > rows.as_of_year-lag).any():
                raise ValueError(f"Future evidence in {field}")
        for i in SUBINDICES:
            if i+"_t" not in rows:
                rows[i+"_t"] = np.nan
            for c in (i+"_t", f"target_{i}_t1"):
                if c in rows:
                    v = pd.to_numeric(rows[c], errors="raise").astype(float)
                    if not v.dropna().between(0, 100).all() or (c == PCI+"_t" and v.isna().any()):
                        raise ValueError(f"Missing PCI or out-of-domain scores in {c}")
                    rows[c] = v
        if "panel_row_id" not in rows:
            rows["panel_row_id"] = np.arange(len(rows))
        if not rows.panel_row_id.is_unique or rows.panel_row_id.isna().any():
            raise ValueError("Expected unique panel_row_id")
        if "start_stake_m" in rows:
            km = np.floor(rows.start_stake_m / 1000).astype("Int64").astype("string").str.zfill(4)
            rows["spatial_block_id"] = rows.route_id + ("_KM" + km).fillna("_unlocated").astype(str)
            if cutoff is not None:
                # An unlocated observation could belong to ANY fold on a partially
                # located route. Never assign it a synthetic independent training block.
                located = km.notna()
                mixed = located.groupby(rows.route_id).transform("any")
                rows = rows.loc[located | ~mixed].reset_index(drop=True)
        elif "spatial_block_id" not in rows:
            rows["spatial_block_id"] = rows.route_id + "_unlocated"
        else:
            # External networks can reuse local kilometre numbers on different roads.
            if rows.spatial_block_id.isna().any():
                raise ValueError("Missing cluster assignment")
            blocks = rows.spatial_block_id.astype(str)
            scoped = [b if b.startswith(r+"_KM") else r+"_KM"+b for r, b in zip(rows.route_id, blocks)]
            rows["spatial_block_id"] = scoped
        rows.attrs["auto_partition"] = "partition" not in rows
        if rows.attrs["auto_partition"]:
            rows["partition"] = rows.spatial_block_id.map(
                {b: _partition(b, self.cfg["seed"]) for b in rows.spatial_block_id.unique()})
        if (not rows.partition.isin(["fit", "prob", "interval"]).all()
                or rows.groupby("spatial_block_id").partition.nunique().gt(1).any()):
            raise ValueError("Invalid or overlapping spatial partitions")
        for c, default in [("highway_grade", "expressway"), ("pavement_type", "asphalt")]:
            if c not in rows:
                rows[c] = default
            rows[c] = rows[c].fillna("unknown").astype(str)
        thresholds = self.cfg["critical_thresholds"]
        tau = rows.highway_grade.map(thresholds).fillna(thresholds["default"])
        if "tau_crit" in rows:
            tau = rows.tau_crit.fillna(tau)
        if not tau.between(0, 100, inclusive="right").all():
            raise ValueError("Critical condition must lie in (0,100]")
        rows["tau_crit"] = tau.astype(float)
        weights = self.profile_weights(rows)
        base = rows[[i+"_t" for i in SUBINDICES]].to_numpy(float)
        available = (weights.sum(axis=1) > 0) & ((weights == 0) | np.isfinite(base)).all(axis=1)
        if "input_mode" in rows:
            available &= rows.input_mode.ne("pci_fallback").to_numpy(bool)
        rows["input_mode"] = np.where(available, np.where(np.isfinite(base).all(axis=1),
                                                          "full_5", "profile"), "pci_fallback")
        rows[WEIGHTS] = weights
        rows["pqi_t"] = np.where(available, (weights*np.nan_to_num(base)).sum(axis=1), np.nan)
        if "target_pci_standard_t1" in rows:
            if "after_eval_year" not in rows:
                rows["after_eval_year"] = rows.as_of_year + 1
            require_history(rows, cutoff if cutoff is not None else rows.as_of_year.max()+1)
            for i in SUBINDICES:
                if f"target_{i}_t1" not in rows:
                    rows[f"target_{i}_t1"] = np.nan
            if self.scenario or "target_pqi_t1" not in rows:
                y = rows[[f"target_{i}_t1" for i in SUBINDICES]].to_numpy(float)
                ok = available & ((weights == 0) | np.isfinite(y)).all(axis=1)
                rows["target_pqi_t1"] = np.where(ok, (weights*np.nan_to_num(y)).sum(axis=1), np.nan)
        return rows.set_index("panel_row_id", drop=False)

    def profile_weights(self, rows):
        weights = np.zeros((len(rows), len(SUBINDICES)))
        for (grade, surface), idx in rows.groupby(["highway_grade", "pavement_type"]).indices.items():
            profile = self.cfg["pqi_profiles"].get(grade, {}).get(surface)
            if self.scenario:
                profile = self.cfg["scenario_profiles"].get(grade, {}).get(surface, profile)
            if not profile:
                continue
            if (set(profile) - {*SUBINDICES, "sri_or_pbi"} or min(profile.values()) < 0
                    or not np.isclose(sum(profile.values()), 1, rtol=0, atol=1e-10)):
                raise ValueError(f"Invalid PQI profile for {grade}/{surface}")
            weights[idx] = [profile.get(i, 0.) for i in SUBINDICES]
            if "sri_or_pbi" in profile:
                has_sri = rows.sri_t.iloc[idx].notna().to_numpy()
                weights[idx, np.where(has_sri, SUBINDICES.index("sri"),
                                      SUBINDICES.index("pbi"))] += profile["sri_or_pbi"]
        return weights


def split_history(panel, cutoff, *, excluded=()):
    history = panel[panel.after_eval_year.le(cutoff) & ~panel.route_id.isin(excluded)]
    require_history(history, cutoff, excluded=excluded)
    if history.groupby("spatial_block_id").partition.nunique().gt(1).any():
        raise ValueError("Cluster spans multiple folds")
    return tuple(history[history.partition.eq(k)] for k in ("fit", "prob", "interval"))
