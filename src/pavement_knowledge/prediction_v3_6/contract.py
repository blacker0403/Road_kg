"""统一输入、预测产物和交接断言。请求中的原始面板不进入结果。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from . import CFG, CONFIG_SHA256, META
from ._shared import KEY, NAMES

CalibrationMode = Literal[
    "spatial_single_cycle", "prequential_cross_year", "donor_loro_cross_year"
]
MEDIANS = [f"{k}_q50" for k in NAMES]
BANDS = [f"pqi_q{q}_{track}" for track in ("obs", "nat") for q in (10, 90)]


@dataclass(frozen=True)
class ForecastRequest:
    """面板采用 v3.5 字段名。exclusions 是需要从拟合和校准排除的 1 km 块。"""

    panel: pd.DataFrame = field(repr=False)
    origin: int
    horizon: int = 1
    donors: pd.DataFrame | None = field(default=None, repr=False)
    seed: int = CFG["seed"]
    mode: Literal["production_strict", "sealed_parity"] = "production_strict"
    cache_dir: Path | None = None
    cache_read_only: bool = False
    treatment: str | None = None
    exclusions: tuple[str, ...] = ()
    data_version: str = ""

    def __post_init__(self):
        if (
            type(self.origin) is not int
            or type(self.horizon) is not int
            or self.horizon < 1
        ):
            raise ValueError("origin and horizon must be integers, horizon >= 1")
        if self.mode not in ("production_strict", "sealed_parity"):
            raise ValueError("unknown protocol")
        if (
            self.mode == "sealed_parity"
            and not 2020 <= self.origin < self.origin + self.horizon <= 2024
        ):
            raise ValueError("outside sealed period")
        if type(self.seed) is not int or not 0 <= self.seed < 2**31:
            raise ValueError("invalid seed")
        if not isinstance(self.panel, pd.DataFrame) or (
            self.donors is not None and not isinstance(self.donors, pd.DataFrame)
        ):
            raise TypeError("expected DataFrame panels")


@dataclass(frozen=True)
class ForecastAudit:
    origin: int
    horizon: int
    roster_n: int
    train_max_year: int | None
    cal_max_year: int | None
    calibration_mode: CalibrationMode
    cal_years: tuple[int, ...]
    natural_n: int
    maintenance_n: int
    n_cal_nat: int
    n_cal_obs: int
    model: str
    scenario: str
    validation_status: str
    warnings: tuple[str, ...]
    donor_routes: tuple[str, ...]
    excluded_donor_rows: int
    guard: dict
    cache_key: str
    code_sha256: str
    seed: int
    data_version: str
    feature: str
    mode: str = "production_strict"
    knowledge_kind: str = META["knowledge_kind"]
    version: str = META["version"]
    config_sha256: str = CONFIG_SHA256
    probability_calibrated: bool = False

    def __post_init__(self):
        if self.knowledge_kind != "model_prediction" or self.probability_calibrated:
            raise ValueError("invalid prediction provenance")
        if self.calibration_mode not in (
            "spatial_single_cycle",
            "prequential_cross_year",
            "donor_loro_cross_year",
        ):
            raise ValueError("unknown calibration mode")
        if self.cal_max_year != max(self.cal_years, default=None) or any(
            y is not None and y > self.origin
            for y in (self.train_max_year, self.cal_max_year)
        ):
            raise ValueError("vintage cutoff violated")


@dataclass(frozen=True)
class ForecastResult:
    annual: pd.DataFrame
    paths: pd.DataFrame
    audit: ForecastAudit
    conditional: pd.DataFrame = field(default_factory=pd.DataFrame)
    comparators: pd.DataFrame = field(default_factory=pd.DataFrame)

    def __post_init__(self):
        a, p, log = self.annual, self.paths, self.audit
        if (
            len(a) != log.roster_n
            or a.duplicated(KEY).any()
            or len(p) != len(a) * log.horizon
        ):
            raise ValueError("inconsistent roster")
        if not set(BANDS + ["p_deg", "p_pqi_le90", "probability_calibrated"]) <= set(a):
            raise ValueError("missing annual fields")
        for f in (a, p):
            if (
                not f.knowledge_kind.eq("model_prediction").all()
                or not f.origin.eq(log.origin).all()
                or not f.target_year.eq(f.origin + f.horizon).all()
            ):
                raise ValueError("invalid forecast metadata")
            if not f[MEDIANS].apply(lambda s: s.isna() | s.between(0, 100)).all().all():
                raise ValueError("out of range medians")
        for col in ("p_deg", "p_pqi_le90"):
            if not a[col].dropna().between(0, 1).all():
                raise ValueError("invalid probability")
        if a.probability_calibrated.any() or not a.horizon.eq(1).all():
            raise ValueError("invalid annual forecast")
        for default in ("pqi_q10", "pqi_q90"):
            if default not in a or not a[default].equals(a[default + "_obs"]):
                raise ValueError("observational interval must be the default")
        for lo, hi in (BANDS[:2], BANDS[2:]):
            valid = a[lo].notna() | a[hi].notna()
            if not (a[lo].between(0, a.pqi_q50) & a[hi].between(a.pqi_q50, 100))[
                valid
            ].all():
                raise ValueError("unordered interval")
        previous = a[MEDIANS].to_numpy(float)
        for h in range(1, log.horizon + 1):
            knot = p.loc[p.horizon.eq(h)].reset_index(drop=True)
            if not knot[KEY].equals(a[KEY].reset_index(drop=True)):
                raise ValueError("path roster mismatch")
            current = knot[MEDIANS].to_numpy(float)
            if (h == 1 and not np.array_equal(previous, current, equal_nan=True)) or (
                current > previous + 1e-9
            ).any():
                raise ValueError("anchor mismatch or upward natural path")
            previous = current
        if not self.conditional.empty and not self.conditional.scenario_only.all():
            raise ValueError("conditional forecasts are scenario-only")
