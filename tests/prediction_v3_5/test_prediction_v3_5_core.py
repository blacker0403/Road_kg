"""Physics, causal truncation and cache isolation on deterministic synthetic panels."""

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_5 import panel_builder as ds
from pavement_knowledge.prediction_v3_5.model_cache import (
    cache_key,
    load_cached_forecast,
)
from pavement_knowledge.prediction_v3_5.selector import ENGINES, run_triad_forecast
from tests.prediction_v3_4.test_prediction_v3_4_core import network

FAST = {"seeds": [42], "epochs": 2}
BINDING = {"project_id": "demo", "data_version": "v1", "origin": 2025}


def source():
    x = network(years=4, n=72)
    x.loc[x.segment_id.eq("s0"), "lane_code"] = "C"
    x.loc[x.segment_id.eq("s1"), "pbi_t"] = np.nan
    return x


def forecast(x, **kwargs):
    return run_triad_forecast(x, **({"metric": "PCI"} | FAST | BINDING | kwargs))


def test_triad_math_and_partial_bounds(tmp_path):
    x = source()
    choice, _ = forecast(x, project_dir=tmp_path)
    assert not choice["maint_head_available"] and not choice["distress_detail_available"]
    cached = load_cached_forecast(tmp_path, **BINDING, strict=True)
    for engine in ENGINES:
        frame = getattr(cached, engine)
        assert frame.p_deg.between(0, 1).all()
        for metric in ds.SHORT + ["pbi"]:
            lo, mid, hi = [frame[f"{metric}_q{q}"].dropna() for q in (10, 50, 90)]
            assert (
                len(mid) and (lo >= 0).all() and (lo <= mid).all() and (mid <= hi).all() and (hi <= 100).all()
            )
        for q in (10, 50, 90):
            expected = sum(
                frame[f"{k}_q{q}"] * w
                for k, w in zip(["pci", "rqi", "rdi", "sri", "pbi"], [0.35, 0.30, 0.15, 0.10, 0.10])
            )
            np.testing.assert_allclose(frame[f"pqi_q{q}"], expected, rtol=0, atol=1e-6, equal_nan=True)
        result, curves = forecast(x, project_dir=tmp_path, metric="PQI", decay_model=engine)
        assert result["cache_hit"] and result["selected_model"] == ENGINES[engine]
        for key in ["s0", "s1", "s5"]:
            assert key not in curves
            (bounds,) = result["_partial_pqi"][key]
            assert 0 <= bounds["lower"] < bounds["upper"] <= 100
        assert result["_partial_pqi"]["s1"][0]["upper"] - result["_partial_pqi"]["s1"][0][
            "lower"
        ] == pytest.approx(10)
    with pytest.raises(ValueError, match="C2"):
        forecast(x, scenario_treatment="就地热再生")


def test_calendar_edges_and_feature_masks():
    x = source().assign(
        traffic_year=2026,
        natural_traffic_veh_per_day=99999,
        has_thickness_conflict=True,
        surface_thickness_cm=500,
        direction_code="上行",
    )
    p = ds.build_regional_asphalt_panel(x, 2025)
    assert p[ds.INDIVIDUAL].isna().all().all() and p.direction_code.eq("UP").all()
    assert ds.extract_features(p).shape[1] == ds.extract_features(p, "F1").shape[1] == 45
    assert p.natural_traffic_veh_per_day.isna().all()
    p.loc[0, ["traffic_year", "natural_traffic_veh_per_day"]] = [2021, 10000.0]
    f = ds.extract_features(p, "F1")
    assert f.shape[1] == 63 and f.log1p_natural_traffic_veh_per_day.count() == 1
    assert f.surface_thickness_cm.isna().all()
    lag = ds.build_causal_lags(p[p.evaluation_year.ne(2024)])
    assert not lag.loc[p.evaluation_year.eq(2025), ["has_lag1", "has_lag2"]].to_numpy().any()
    g = p.iloc[:5].assign(
        evaluation_year=[2023, 2023, 2023, 2024, 2023],
        lane_code=["A", "A", "C", "A", "A"],
        start_stake_m=[0, 500, 0, 0, 1001],
    )
    e = ds.build_corridor_edges(g)
    assert set(zip(e.src, e.dst)) == {(0, 1), (1, 0), (0, 2), (2, 0)}
    scaler = ds.FoldScaler().fit([[1.0, 2.0], [1.0, 4.0]])
    np.testing.assert_allclose(scaler.transform([[500.0, np.nan]]), [[0.0, 0.0]])


def test_causal_counterfactual():
    x = network(years=5, n=60)
    y = x.copy()
    y.loc[y.as_of_year.eq(2025), ["pci_standard_t", "rdi_t", "sri_t"]] = [0, 100, 0]
    y.loc[y.as_of_year.eq(2025), "raw_measure_name"] = "就地热再生"
    pairs = []
    for frame in (x, y):
        p = ds.build_regional_asphalt_panel(frame, 2025)
        pairs.append(ds.build_causal_transitions(p, 2024))
    assert pairs[0].end_year.max() == 2024
    pd.testing.assert_frame_equal(*pairs)
    a, ca = forecast(x, origin=2024)
    b, cb = forecast(y, origin=2024)
    assert ca == cb and a["triad_comparison"] == b["triad_comparison"]


def test_verified_batch_and_family_fallback(tmp_path):
    x = network(years=4, n=108)
    treated = x.segment_id.str[1:].astype(int).lt(42)
    x["pqi_t"] = x.pci_standard_t
    x.loc[treated & x.as_of_year.eq(2023), "raw_measure_name"] = "2cmHET-P"
    for k in ["pci_standard_t", "rdi_t", "rqi_t", "sri_t", "pqi_t"]:
        x.loc[treated & x.as_of_year.le(2023), k] -= 15
    pairs = ds.build_causal_transitions(ds.build_regional_asphalt_panel(x, 2025), 2025)
    assert pairs.data_subclass.eq(ds.C2).sum() == 42
    assert pairs.loc[~pairs.data_subclass.isin([ds.C1A, ds.C2]), "training_weight"].eq(0).all()
    for engine in ENGINES:
        info, curves = forecast(
            x, project_dir=tmp_path, scenario_treatment="1cm超粘磨耗层", decay_model=engine
        )
        assert info["maint_head_available"] and info["scenario_treatment"] == "1cm超粘磨耗层"
        assert all(
            0 <= pts[0]["pci_min"] <= pts[0]["pci"] <= pts[0]["pci_max"] <= 100 for pts in curves.values()
        )
    assert load_cached_forecast(tmp_path, **BINDING) is None


def test_invalidation_holdout_and_swap(tmp_path):
    x = source()
    info, _ = forecast(x, project_dir=tmp_path)
    assert not info["cache_hit"]
    key = cache_key(**BINDING)
    folder = tmp_path / "models/prediction_v3_5" / key
    assert {p.name for p in folder.iterdir()} == {
        *(k + ".parquet" for k in ENGINES),
        "long_term.parquet",
        "manifest.json",
    }
    held, units = forecast(x, project_dir=tmp_path, exclude_spatial_block_id="R_KM0001")
    assert not held["cache_hit"] and "s1" not in units
    assert forecast(x, project_dir=tmp_path)[0]["model_cache_sha256"] == info["model_cache_sha256"]
    assert load_cached_forecast(tmp_path, **(BINDING | {"data_version": "v2"})) is None
    (folder / "b3_linear.parquet").write_bytes(b"invalid")
    assert load_cached_forecast(tmp_path, **BINDING) is None
    assert not forecast(x, project_dir=tmp_path)[0]["cache_hit"]
    assert forecast(x, project_dir=tmp_path)[0]["cache_hit"]


def test_explicit_fallbacks():
    result, curves = forecast(network(years=1))
    assert result["forecast_release_version"] == "v3_4" and result["data_maturity_tier"] == "L1_cold_start"
    assert result["selected_model"] == "regional_persistence" and curves
    for x in (network(years=2, n=5), network(years=4, n=60).assign(start_m=0, end_m=100)):
        assert forecast(x)[0]["forecast_release_version"] == "v3_4"
    key = ("s", "R", "east", "up", "L1", 0, 100, "standard")
    single = [
        {"identity": key, "year": y, "metric": "RQI", "value": val, "pavement_type": "asphalt"}
        for y, val in [(2023, 94), (2024, 92), (2025, 90)]
    ]
    result, curves = forecast(single, metric="RQI", by_identity=True)
    assert result["selected_model"] == "regional_markov" and key in curves


def test_regional_panel_masks_strict_dtypes_without_type_error():
    base = network(years=2, n=6)
    base["structure_thickness_conflict"] = pd.Series(
        [True, False, None] * (len(base) // 3), dtype="object"
    )
    base["surface_thickness_cm"] = 10.0
    base["base_thickness_cm"] = 20.0
    base["total_thickness_cm"] = 30.0
    base["structure_category"] = pd.Series(["subgrade"] * len(base), dtype="str")
    base["base_category"] = pd.Series(["semi_rigid_base"] * len(base), dtype="str")
    base["traffic_year"] = np.where(base.as_of_year.eq(2025), 2026, 2024).astype("int64")
    base["natural_traffic_veh_per_day"] = 5000.0
    base["heavy_vehicle_ratio_pct"] = 25.0

    # All-null structure_effective_year with bool has_thickness_conflict (Yunluo case)
    all_null = base.copy()
    all_null["structure_effective_year"] = np.nan
    p1 = ds.build_regional_asphalt_panel(all_null, 2025)
    assert p1.loc[p1.has_thickness_conflict.eq(True), "surface_thickness_cm"].isna().all()
    assert p1.loc[p1.as_of_year.eq(2025), "traffic_year"].isna().all()
    assert p1.loc[p1.as_of_year.eq(2024), "natural_traffic_veh_per_day"].eq(5000.0).all()
    f1 = ds.extract_features(p1, "F1")
    assert f1.shape[0] == len(p1)

    # Future structure_effective_year masking bool, float and StringDtype columns
    future_struct = base.copy()
    future_struct["structure_effective_year"] = np.where(future_struct.as_of_year.eq(2025), 2026.0, 2020.0)
    p2 = ds.build_regional_asphalt_panel(future_struct, 2025)
    fut = p2.as_of_year.eq(2025)
    assert p2.loc[fut, "has_thickness_conflict"].isna().all()
    assert p2.loc[fut, "surface_thickness_cm"].isna().all()
    assert p2.loc[fut, "structure_category"].isna().all()
    assert p2.loc[~fut, "structure_category"].eq("subgrade").all()
    f2 = ds.extract_features(p2, "F1")
    assert f2.loc[fut, "has_thickness_conflict"].isna().all()
    assert f2.shape[0] == len(p2)
