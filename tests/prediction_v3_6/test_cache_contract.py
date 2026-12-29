"""T32–T33. Cache identity, generation consistency and handover contract."""

from dataclasses import replace
from multiprocessing import get_context
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_6 import CONFIG_SHA256, META, cache
from pavement_knowledge.prediction_v3_6.cache import ForecastCache, cache_key

KEY = "ab" * 32
ACTION = "1cm超级微表"


def panel():
    f = pd.DataFrame(
        {
            "route_id": "R",
            "segment_id": ["s", "s"],
            "evaluation_year": [2020, 2021],
            "segment_length_m": 100.0,
            "direction_code": "UP",
            "lane_code": "A",
            "start_stake_m": 0.0,
            "end_stake_m": 100.0,
            "pavement_age": [3, 4],
            "spatial_block_1km_id": "R|UP|0",
            "pci_standard": [98.0, 97.0],
            "pqi": 95.0,
            "rqi": 95.0,
            "rdi": 95.0,
            "sri": 95.0,
            "pbi": 95.0,
            "pci_version": "standard",
            "heavy_vehicle_ratio_pct": 12.0,
            "natural_traffic_veh_per_day": 2000,
            "traffic_year": 2020,
            "traffic_available_year": 2020,
            "structure_category": "subgrade",
            "structure_available_year": 2020,
            "surface_thickness_cm": 12.0,
            "is_masked": False,
            "patch_block_m2": 0.1,
            "maintenance_available_year": 2020,
        }
    )
    f.attrs["events"] = (("s", "R", 2020, "t", ACTION, False, 2020),)
    return f


def test_t32_causal_input_digests(monkeypatch, tmp_path):
    from pavement_knowledge.prediction_v3_6.contract import ForecastRequest

    f = panel()
    r = ForecastRequest(panel=f, origin=2021)
    key = cache_key(r)
    # An appended, partially observed future inspection may change int columns
    # to float and add columns having no non-null values at the forecast origin.
    later = pd.concat(
        [
            f,
            pd.DataFrame(
                [{"evaluation_year": 2022, "future_only": 17, "pci_standard": 0.0}]
            ),
        ],
        ignore_index=True,
    )
    later.attrs["events"] = f.attrs["events"] + (
        ("s", "R", 2022, "t", ACTION, False, 2021),
        ("s", "R", 2020, "t", ACTION, False, 2022),
    )
    assert key == cache_key(
        replace(r, panel=later, cache_dir=tmp_path, cache_read_only=True)
    )
    for field, value in {
        "pci_standard": 93,
        "pavement_age": 5,
        "patch_block_m2": 0.0,
        "is_masked": True,
        "traffic_available_year": 2021,
        "structure_available_year": 2021,
        "maintenance_available_year": 2021,
        "structure_category": "bridge",
        "natural_traffic_veh_per_day": 6000,
        "surface_thickness_cm": 13,
        "pci_version": "other",
        "start_stake_m": 1.0,
    }.items():
        assert key != cache_key(replace(r, panel=f.assign(**{field: value}))), field
    for event in (
        ("s", "R", 2020, "t", ACTION, False, 2021),
        ("s", "R", 2020, "t", ACTION, True, 2020),
        ("s", "R", 2020, "t", "就地热再生", False, 2020),
    ):
        changed = f.copy()
        changed.attrs["events"] = (event,)
        assert key != cache_key(replace(r, panel=changed))
    donors = f.assign(route_id="D", segment_id="d")
    for arg in (
        {"horizon": 2},
        {"origin": 2020},
        {"seed": 24},
        {"data_version": "revision"},
        {"treatment": ACTION},
        {"exclusions": ("D",)},
        {"donors": donors},
    ):
        assert key != cache_key(replace(r, **arg))
    assert cache_key(replace(r, donors=donors)) != cache_key(
        replace(r, donors=donors.assign(pci_standard=96))
    )
    for digest in ("CODE_SHA256", "CONFIG_SHA256"):
        with monkeypatch.context() as ctx:
            ctx.setattr(cache, digest, "0" * 64)
            assert key != cache_key(r)


def product(generation):
    frame = pd.DataFrame({"generation": [generation], "pqi": [96.5]})
    return {"annual": frame, "paths": frame.assign(horizon=1)}


def test_t32_versioned_levels_and_read_only(tmp_path):
    empty = tmp_path / "never_created"
    ro = ForecastCache(empty, read_only=True)
    assert ro.read("L3", KEY) is None
    with pytest.raises(PermissionError):
        ro.write("L3", KEY, product(0))
    assert not empty.exists()

    rw = ForecastCache(tmp_path)
    reader = ForecastCache(tmp_path, read_only=True)
    for generation, level in enumerate(("L1", "L2", "L3")):
        rw.write(level, KEY, product(generation))
    for generation, level in enumerate(("L1", "L2", "L3")):
        result = reader.read(level, KEY, strict=True)
        for name, expected in product(generation).items():
            pd.testing.assert_frame_equal(result[name], expected)
    for level, key in [("L4", KEY), ("L1", "../a")]:
        with pytest.raises(ValueError):
            rw.read(level, key)
    with pytest.raises(ValueError):
        rw.write("L1", KEY, {"../unsafe": pd.DataFrame()})


def test_t32_per_file_integrity_and_binding(tmp_path):
    store = ForecastCache(tmp_path)
    store.write("L1", KEY, product(1))
    entry = tmp_path / "prediction_v3_6" / "L1" / (KEY + ".zip")
    with ZipFile(entry) as z:
        members = {name: z.read(name) for name in z.namelist()}
    other = "cd" * 32
    store.write("L1", other, product(1))
    entry.with_name(other + ".zip").write_bytes(entry.read_bytes())
    assert store.read("L1", other) is None
    # The ZIP CRC still verifies after rewriting one valid Parquet member.
    with ZipFile(entry, "w") as z:
        for name, data in members.items():
            z.writestr(
                name, data if name != "paths.parquet" else members["annual.parquet"]
            )
    assert store.read("L1", KEY) is None
    with pytest.raises(ValueError, match="sha256"):
        store.read("L1", KEY, strict=True)
    with ZipFile(entry, "w") as z:
        z.writestr("manifest.json", "null")
    assert store.read("L1", KEY) is None


@pytest.mark.parametrize("link", ["root", "level", "lock", "zip"])
def test_t32_symlinks_are_never_followed(tmp_path, link):
    root = tmp_path / "root"
    store = ForecastCache(root)
    store.write("L2", KEY, product(1))
    d = root / "prediction_v3_6" / "L2"
    path = {
        "root": root,
        "level": d,
        "lock": d / (KEY + ".lock"),
        "zip": d / (KEY + ".zip"),
    }[link]
    real = path.rename(path.with_suffix(".saved"))
    path.symlink_to(real)
    assert store.read("L2", KEY) is None
    with pytest.raises((OSError, ValueError)):
        store.write("L2", KEY, product(2))
    path.unlink()
    real.rename(path)
    assert store.read("L2", KEY, strict=True)["paths"].generation.item() == 1


def test_t32_interrupted_publish_preserves_prior_generation(tmp_path, monkeypatch):
    store = ForecastCache(tmp_path)
    store.write("L3", KEY, product(3))

    def failed_write(frame):
        raise OSError("simulated serialization failure")

    monkeypatch.setattr(cache, "_parquet", failed_write)
    with pytest.raises(OSError, match="serialization"):
        store.write("L3", KEY, product(4))
    assert store.read("L3", KEY, strict=True)["annual"].generation.item() == 3
    assert not list(tmp_path.rglob(".tmp-*"))


def _writer(root, ready, start):
    store = ForecastCache(root)
    ready.set()
    assert start.wait(30)
    for generation in range(1, 13):
        store.write("L1", KEY, product(generation))


def test_t32_concurrent_publication_and_reads(tmp_path):
    store = ForecastCache(tmp_path)
    store.write("L1", KEY, product(0))
    context = get_context("spawn")
    ready, start = context.Event(), context.Event()
    writer = context.Process(target=_writer, args=(tmp_path, ready, start))
    writer.start()
    try:
        assert ready.wait(30)
        start.set()
        for _ in range(16):
            pair = store.read("L1", KEY, strict=True)
            assert pair["annual"].generation.item() == pair["paths"].generation.item()
        writer.join(timeout=30)
        assert writer.exitcode == 0
        assert store.read("L1", KEY, strict=True)["paths"].generation.item() == 12
    finally:
        if writer.is_alive():
            writer.terminate()
            writer.join()


def test_t33_contract_provenance_cutoffs_and_handover():
    from pavement_knowledge.prediction_v3_6.contract import (
        ForecastAudit,
        ForecastRequest,
        ForecastResult,
    )

    request = ForecastRequest(panel(), 2021, horizon=2)
    with pytest.raises(ValueError, match="sealed period"):
        replace(request, mode="sealed_parity", origin=2023)
    with pytest.raises(ValueError, match="horizon"):
        replace(request, horizon=0)
    audit = ForecastAudit(
        origin=request.origin,
        horizon=request.horizon,
        roster_n=1,
        train_max_year=2021,
        cal_max_year=2021,
        calibration_mode="spatial_single_cycle",
        cal_years=(2021,),
        natural_n=200,
        maintenance_n=10,
        n_cal_nat=40,
        n_cal_obs=45,
        model="TwoStage(B4-H)",
        scenario="E1",
        validation_status="research",
        warnings=("single_cycle_spatial_calibration",),
        donor_routes=(),
        excluded_donor_rows=0,
        guard={},
        cache_key=cache_key(request),
        code_sha256=cache.CODE_SHA256,
        seed=request.seed,
        data_version=request.data_version,
        feature="F0",
    )
    assert audit.knowledge_kind == META["knowledge_kind"] == "model_prediction"
    assert audit.config_sha256 == CONFIG_SHA256 and not audit.probability_calibrated
    assert cache_key(request) != cache_key(replace(request, mode="sealed_parity"))
    for change in (
        {"cal_years": (2022,), "cal_max_year": 2022},
        {"train_max_year": 2022},
        {"cal_max_year": 2020},
        {"knowledge_kind": "observation"},
        {"probability_calibrated": True},
    ):
        with pytest.raises(ValueError):
            replace(audit, **change)

    annual = pd.DataFrame(
        {
            "segment_id": ["s"],
            "route_id": "R",
            "origin": 2021,
            "horizon": 1,
            "target_year": 2022,
            "pci_q50": 96.0,
            "rqi_q50": 95.0,
            "rdi_q50": 95.0,
            "sri_q50": 95.0,
            "pqi_q50": 95.0,
            "pqi_q10_obs": 91.0,
            "pqi_q90_obs": 99.0,
            "pqi_q10_nat": 92.0,
            "pqi_q90_nat": 97.0,
            "pqi_q10": 91.0,
            "pqi_q90": 99.0,
            "pqi_bound_lo": 95.35,
            "pqi_bound_hi": 95.35,
            "pqi_reconciliation_gap": 0.35,
            "p_deg": 0.5,
            "p_pqi_le90": 0.04,
            "knowledge_kind": "model_prediction",
            "probability_calibrated": False,
        }
    )
    paths = pd.concat(
        [
            annual,
            annual.assign(horizon=2, target_year=2023, pci_q50=94.0, pqi_q50=94.5),
        ],
        ignore_index=True,
    )
    result = ForecastResult(annual=annual, paths=paths, audit=audit)
    assert result.conditional.empty and result.comparators.empty
    for change in (
        {"annual": annual.drop(columns="pqi_q10_nat")},
        {"annual": annual.assign(p_deg=np.inf)},
        {"annual": annual.assign(pqi_q90_obs=94)},
        {"annual": annual.assign(probability_calibrated=True)},
        {"paths": paths.assign(pci_q50=[96.0, 97.0])},
        {"paths": paths.assign(pci_q50=[95.0, 94.0])},
        {"paths": paths.assign(knowledge_kind="fact")},
        {"paths": paths.assign(segment_id=["s", "other"])},
        {"paths": paths.iloc[:1]},
        {"conditional": annual.assign(scenario_only=False)},
    ):
        with pytest.raises(ValueError):
            replace(result, **change)


def test_t33_load_lower_cache_tiers_without_retraining(panel, tmp_path, monkeypatch):
    from pavement_knowledge.prediction_v3_6 import api

    req = api.ForecastRequest(panel(cycles=1), 2021, 2, cache_dir=tmp_path)
    result = api.run_unified_forecast(req)

    def forbidden(*args, **kwargs):
        raise AssertionError("a valid raw holdout cache must prevent refitting")

    monkeypatch.setattr(api, "fit_hard_tabular", forbidden)
    for level in ("L3", "L2"):
        path = tmp_path / "prediction_v3_6" / level / (result.audit.cache_key + ".zip")
        path.write_bytes(b"damaged test fixture")
        restored = api.run_unified_forecast(replace(req, cache_read_only=True))
        pd.testing.assert_frame_equal(restored.annual, result.annual, check_exact=True)
        assert path.read_bytes() == b"damaged test fixture"
