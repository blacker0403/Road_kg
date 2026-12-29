import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_6.api import ForecastRequest, run_unified_forecast
from pavement_knowledge.prediction_v3_6.profile import (
    build_vintage,
    ds,
    load_asphalt_panel,
)


def test_t01_future_sentinel_invariance(panel):
    x = panel(cycles=1)
    future = x[x.evaluation_year.eq(2021)].assign(
        evaluation_year=2022, pci_standard=0, pqi=0
    )
    y = pd.concat([x, future], ignore_index=True)
    y.attrs["events"] = ((1, "R0", 2020, "a", "unknown", True, 2022),)
    a, b = [run_unified_forecast(ForecastRequest(f, 2021, 2)) for f in (x, y)]
    pd.testing.assert_frame_equal(a.annual, b.annual, check_exact=True)
    pd.testing.assert_frame_equal(a.paths, b.paths, check_exact=True)
    assert a.audit == b.audit and a.audit.train_max_year == a.audit.cal_max_year == 2021


@pytest.mark.parametrize(
    "available,traffic,effective,ok_t,ok_s",
    [
        (2020, 2020, 2020, True, True),
        (2021, 2020, 2020, False, False),
        (np.nan, 2020, 2020, False, False),
        (2020, 2021, 2020, False, True),
        (2020, 2020, 2021, True, False),
    ],
)
def test_t02_t03_traffic_structure_asof(
    panel, available, traffic, effective, ok_t, ok_s
):
    x = panel(4, 1).assign(
        traffic_year=traffic,
        traffic_available_year=available,
        natural_traffic_veh_per_day=123,
        structure_effective_year=effective,
        structure_available_year=available,
        surface_thickness_cm=22.0,
        structure_category="bridge",
    )
    row = build_vintage(x, 2021).panel.iloc[0]
    assert pd.notna(row.natural_traffic_veh_per_day) == ok_t
    assert (
        pd.notna(row.surface_thickness_cm) == pd.notna(row.structure_category) == ok_s
    )


def test_t04_late_conflicting_and_undated_records(panel):
    x = panel(40)
    mask = x.evaluation_year.eq(2020) & x.segment_id.isin([0, 1, 2])
    x.loc[mask, "raw_measure_name"] = "1cm超级微表"
    x.loc[mask, "maintenance_available_year"] = [2022, 2021, np.nan]
    x["conflict_flag"] = x.segment_id.eq(1)
    before = build_vintage(x, 2021).pairs.set_index("segment_id")
    assert before.loc[0, "natural_weight"] == 1
    assert not before.loc[[1, 2], ["natural_weight", "maint_weight"]].to_numpy().any()
    after = build_vintage(x, 2022).pairs
    assert not after.loc[
        after.evaluation_year.eq(2020) & after.segment_id.le(2), "natural_weight"
    ].any()
    assert not (after.maint_weight * after.natural_weight).any()


@pytest.mark.parametrize(
    "k", ["pci_version", "pci_basis", "pci_domain", "pci_standard_version"]
)
def test_t05_cross_version_edges_blocked(panel, k):
    x = panel(5)
    x[k] = np.where(x.evaluation_year.eq(2020), "old", "new")
    v = build_vintage(x, 2022)
    assert len(v.pairs) == 5 and v.pairs.end_year.eq(2022).all()


def test_t06_no_gap_pair_or_duplicate_unit_year(panel):
    x = panel(7)
    v = build_vintage(x.loc[x.evaluation_year.ne(2021)], 2022)
    assert v.pairs.empty and len(v.origin_roster) == 7
    with pytest.raises(ValueError, match="duplicate"):
        build_vintage(pd.concat([x, x.iloc[:1]]), 2022)


def test_t07_database_read_only(monkeypatch, tmp_path):
    h1 = tmp_path / "quality.jsonl"
    h1.write_text("")

    def connect(path, **opts):
        assert opts == {"read_only": True}
        raise RuntimeError("checked read-only open")

    monkeypatch.setattr(ds.duckdb, "connect", connect)
    with pytest.raises(RuntimeError, match="checked read-only"):
        load_asphalt_panel(tmp_path / "test.duckdb", 2022, h1_path=h1)


def test_t05_prior_vintages_and_donors_use_the_target_basis(panel):
    x = panel(20, cycles=3)
    x["pci_version"] = np.where(x.evaluation_year < 2022, "old", "new")
    d = panel(60, cycles=3, routes=3, offset=300).assign(pci_version="old")
    v = build_vintage(x, 2023, d)
    assert v.panel.evaluation_year.min() == 2022
    assert v.pairs.end_year.eq(2023).all() and v.donors.empty and v.donor_pairs.empty


def test_t04_event_missing_first_seen_quarantines_pair(panel):
    x = panel(20, cycles=1)
    x.attrs["events"] = ((0, "R0", 2020, "a", "unknown", False, None),)
    v = build_vintage(x, 2021)
    assert (
        v.pairs.loc[v.pairs.segment_id.eq(0), ["natural_weight", "maint_weight"]]
        .eq(0)
        .all()
        .all()
    )
