"""S02 B1/B4. Test actual sample rows and the independently checked release boundary."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest


def test_projects_with_same_unit_name_and_version_use_different_rows(tmp_path):
    from pavement_knowledge.agent_s02.facts import FactStore

    store = FactStore(tmp_path)
    west, east = store.projects()
    assert (west["id"], west["name"], east["id"], east["name"]) == (
        "west",
        "青岚高速西段",
        "east",
        "青岚高速东段",
    )
    assert west["version"] == east["version"] == "V1"
    assert west["route"] == east["route"] == "青岚高速"
    assert west["years"] == east["years"] == [2024, 2025]
    assert west["as_of_year"] == east["as_of_year"] == 2026
    assert west["units"] == east["units"]
    assert [u["id"] for u in west["units"]] == [
        f"{direction}-{km}" for direction in ("up", "down") for km in range(12, 18)
    ]
    west["units"][0]["id"] = "changed"
    assert store.projects()[0]["units"][0]["id"] == "up-12"
    a = store.query("west", "V1", "up-12", 2025)
    b = store.query("east", "V1", "up-12", 2025)
    assert (a["total"], a["valid"], a["mean"], b["mean"]) == (1, 1, 94.1, 81.2)
    assert a["rows"][0]["source_id"] != b["rows"][0]["source_id"]
    assert store.query("west", "V1", "down-12", 2025)["mean"] == 90.5
    assert store.query("west", "V1", "up-12", 2024)["mean"] == 95.3
    with pytest.raises(ValueError):
        store.verify("east", "V1", "up-12", 2025, a)
    with pytest.raises(ValueError):
        store.trace("east", "V1", a["rows"][0]["source_id"])
    assert not list(tmp_path.iterdir()), "read-only queries should not create a second mutable facts database"


@pytest.fixture
def store(tmp_path):
    from pavement_knowledge.agent_s02.facts import FactStore

    return FactStore(tmp_path)


@pytest.mark.parametrize(
    "unit, year, state, value, raw",
    [
        ("up-12", 2025, "observed", 94.1, "94.1"),
        ("down-17", 2025, "observed", 0.0, "0.0"),
        ("up-14", 2025, "missing", None, ""),
        ("down-16", 2025, "not_tested", None, ""),
        ("down-17", 2024, "conflict", None, "86.7 / 88.0"),
    ],
)
def test_original_cells_missing_conflicting_and_zero_are_distinct(store, unit, year, state, value, raw):
    args = "west", "V1", unit, year
    result = store.query(*args)
    assert result["valid"] == int(state == "observed")
    assert result["total"] == 1
    assert result["mean"] == value
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert (row["unit_id"], row["value"], row["state"]) == (unit, value, state)
    assert bool(row["reason"]) == (state != "observed")
    trace = store.trace("west", "V1", row["source_id"])
    assert trace["raw_value"] == raw
    assert trace["year"] == year
    assert trace["unit_id"] == unit
    assert trace["source_id"] == row["source_id"]
    for field in ("lane", "direction", "station"):
        assert trace[field] == row[field]
    assert store.verify(*args, json.loads(json.dumps(result))) is None


def test_origin_reopens_on_another_instance_and_is_the_claimed_cell(store, tmp_path):
    from pavement_knowledge.agent_s02 import facts

    result = store.query("west", "V1", "up-12", 2025)
    trace = facts.FactStore(tmp_path).trace("west", "V1", result["rows"][0]["source_id"])
    assert (trace["file"], trace["sheet"], trace["row"], trace["column"], trace["cell"]) == (
        "west.csv",
        "CSV 正文",
        2,
        "J",
        "J2",
    )
    assert (trace["direction"], trace["station"], trace["lane"]) == ("上行", "K12–K13", "1 车道")
    assert trace["transform"]
    content = (Path(facts.__file__).parent / "fixtures" / trace["file"]).read_bytes()
    assert sha256(content).hexdigest() == trace["sha256"]
    assert content.decode().splitlines()[1].split(",")[9] == trace["raw_value"] == "94.1"


@pytest.mark.parametrize("project, expected", [("west", 83.12), ("east", 74.6)])
def test_all_includes_empty_slots_but_no_imputation_in_average(store, project, expected):
    args = project, "V1", "all", 2025
    result = store.query(*args)
    assert result["total"] == 12 and result["valid"] == 10
    assert result["mean"] == expected
    assert result["metric"] == "PCI" and result["unit"] == "分"
    assert len({r["source_id"] for r in result["rows"]}) == 12
    assert {r["unit_id"] for r in result["rows"] if r["value"] is None} == {"up-14", "down-16"}
    assert store.verify(*args, result) is None


@pytest.mark.parametrize(
    "project,version,unit_id,year",
    [
        ("west", "V2", "up-12", 2025),
        ("../east", "V1", "up-12", 2025),
        ("west", "V1", "down-20", 2025),
        ("west", "V1", "up-12' OR true --", 2025),
        ("west", "V1", "all", 2023),
        ("west", "V1", "up-12", 2025.0),
        ("west", "V1", "up-12", True),
        ("west", "V1", ["up-12"], 2025),
    ],
)
def test_unbound_scope_is_rejected_without_widening(store, project, version, unit_id, year):
    with pytest.raises(ValueError):
        store.query(project, version, unit_id, year)
    with pytest.raises(ValueError):
        store.verify(project, version, unit_id, year, {})


def test_delivery_verifier_independently_rejects_replacements_and_false_success(store, monkeypatch):
    args = "west", "V1", "all", 2025
    result = store.query(*args)
    wrong_origin = store.query("east", "V1", "up-12", 2025)["rows"][0]["source_id"]
    mutations = [
        lambda p: p.update(total=13),
        lambda p: p.update(valid=12),
        lambda p: p.update(mean=83.1),
        lambda p: p.update(year=2024),
        lambda p: p.update(unit="公里"),
        lambda p: p.update(metric="PQI"),
        lambda p: p.update(unit_id="up-12"),
        lambda p: p.update(verified=True),
        lambda p: p["rows"].pop(),
        lambda p: p["rows"].__setitem__(6, p["rows"][0].copy()),
        lambda p: p["rows"][0].update(source_id=wrong_origin),
        lambda p: p["rows"][0].update(direction="下行"),
        lambda p: p["rows"][0].update(station="K13–K14"),
        lambda p: p["rows"][0].update(lane="2 车道"),
        lambda p: p["rows"][0].update(value=94.0),
        lambda p: p["rows"][2].update(value=0.0, state="observed", reason=""),
        lambda p: p["rows"][2].update(reason=""),
        lambda p: p["rows"][-1].update(value=False),
    ]
    for mutate in mutations:
        forged = deepcopy(result)
        mutate(forged)
        # A verifier that asks the producer to repeat a wrong result must not pass.
        monkeypatch.setattr(store, "query", lambda *a: forged)
        with pytest.raises(ValueError):
            store.verify(*args, forged)
    store.verify(*args, result)


def test_raw_digest_drift_blocks_old_and_new_results(store, monkeypatch, tmp_path):
    from pavement_knowledge.agent_s02 import facts

    args = "west", "V1", "up-12", 2025
    result = store.query(*args)
    trace = result["rows"][0]["source_id"]
    current = Path(facts.__file__).parent / "fixtures" / "west.csv"
    (tmp_path / "west.csv").write_bytes(current.read_bytes().replace(b"94.1", b"94.2"))
    monkeypatch.setattr(facts, "_FIXTURES", tmp_path)
    with pytest.raises(ValueError):
        store.verify(*args, result)
    with pytest.raises(ValueError):
        store.trace("west", "V1", trace)
    with pytest.raises(ValueError):
        store.query(*args)


def test_source_check_does_not_accept_a_trace_producer_attesting_to_itself(store, monkeypatch):
    row = store.query("west", "V1", "up-12", 2025)["rows"][0]
    original = store.trace("west", "V1", row["source_id"])
    for change in (
        {"file": "east.csv"},
        {"sheet": "别的工作表"},
        {"sha256": "0" * 64},
        {"row": 18, "cell": "J18"},
        {"column": "K", "cell": "K2"},
        {"cell": "J3"},
        {"year": 2024},
        {"unit_id": "down-12"},
        {"direction": "下行"},
        {"station": "K14–K15"},
        {"lane": "2 车道"},
        {"transform": "补值"},
        {"raw_value": "55.4"},
        {"raw_value": "94.10"},
        {"source_id": "unknown"},
    ):
        forged = original | change
        monkeypatch.setattr(store, "trace", lambda *args: forged)
        with pytest.raises(ValueError):
            store.verify_source("west", "V1", row, 2025, forged)
    assert store.verify_source("west", "V1", row, 2025, original) is None
    for pid, version, year in (("east", "V1", 2025), ("west", "V2", 2025), ("west", "V1", 2024)):
        with pytest.raises(ValueError):
            store.verify_source(pid, version, row, year, original)


@pytest.mark.parametrize(
    "unit, year, bad_raw, change",
    [
        ("up-12", 2025, "73.4", {"value": 73.4}),
        ("down-17", 2025, "", {"value": False}),
        ("up-14", 2025, "0.0", {"state": "observed", "value": 0.0, "reason": ""}),
        ("down-16", 2025, "未提供", {"state": "missing"}),
        ("down-17", 2024, "86.7", {"state": "observed", "value": 86.7, "reason": ""}),
    ],
)
def test_source_verification_preserves_the_raw_value_and_reason(store, unit, year, bad_raw, change):
    row = store.query("west", "V1", unit, year)["rows"][0]
    source = store.trace("west", "V1", row["source_id"])
    assert store.verify_source("west", "V1", row, year, source) is None
    with pytest.raises(ValueError):
        store.verify_source("west", "V1", row, year, source | {"raw_value": bad_raw})
    with pytest.raises(ValueError):
        store.verify_source("west", "V1", row | change, year, source)
    with pytest.raises(ValueError):
        store.verify_source("west", "V1", row | change, year, source | {"raw_value": bad_raw})
