"""Offline checks for survey identity, measured endpoints and maintenance chronology."""
import pandas as pd
import pytest

from pavement_knowledge.agent_v6 import supplemental_tables as tables
from pavement_knowledge.agent_v6 import unified_project
from pavement_knowledge.agent_v6.unified_knowledge_store import local_case_frame
from test_supplemental_tables import commit, inspections, panel, project, sheet


PLACE = dict(route_id="S14", direction_code="上行", lane_code="1", start_m=587000, end_m=587100)
EVENT = dict(PLACE, reported_year=2023, raw_measure_name="微表处", source_locator="history!R2", table_id="T")
SURVEYS = [dict(PLACE, segment_id="seed-0", as_of_year=y, pci_standard_t=v, source_locator=f"survey!R{y}")
           for y, v in ((2022, 76), (2025, 84))]


def _without_id(year):
    rows = inspections(year)
    for row in rows:
        row.pop(1)
    rows[1][1] = "UP"  # The original survey uses the equivalent 上行.
    return rows


def test_append_recovers_unique_seed_id_and_rejects_duplicate_year_before_publication(tmp_path):
    manager = project(tmp_path, inspections(2022))
    path = sheet(tmp_path, "无编号", _without_id(2024))
    result = commit(manager, path)
    assert panel(manager).segment_id.tolist() == ["A0", "A0"]
    assert manager.get_project("test").history_coverage["interpolation"]["missing_rows"] == 1
    key = result["item"]["table_id"]
    for state in (False, True):
        tables.set_table_active(manager, manager.get_project("test"), key, state)
    observed = panel(manager)
    assert observed.segment_id.tolist() == ["A0", "A0"] and observed.source_locator.nunique() == 2
    duplicate = sheet(tmp_path, "重复年份", _without_id(2022))
    for fn in (tables.preview_join, tables.commit_table):
        with pytest.raises(ValueError, match="重复"):
            fn(manager, manager.get_project("test"), duplicate)
    pd.testing.assert_frame_equal(panel(manager), observed)


def test_append_does_not_guess_a_lane_or_ambiguous_identity(tmp_path):
    rows = inspections(2022)
    rows.append(rows[1].copy())
    rows[2][1] = "A1"
    manager = project(tmp_path, rows)
    with pytest.raises(ValueError, match="单元编号"):
        commit(manager, sheet(tmp_path, "身份不唯一", _without_id(2023)))
    other_lane = _without_id(2023)
    other_lane[1][2] = "2"
    commit(manager, sheet(tmp_path, "其他车道", other_lane))
    assert panel(manager).iloc[-1].segment_id not in {"A0", "A1"}


def test_missing_ids_in_a_partially_filled_sheet_preserve_explicit_ids(tmp_path):
    manager = project(tmp_path, inspections(2022, count=2))
    rows = inspections(2023, count=2)
    rows[1][1], rows[2][1] = "explicit", None
    result = commit(manager, sheet(tmp_path, "部分缺失", rows))
    for active in (False, True):
        tables.set_table_active(manager, manager.get_project("test"), result["item"]["table_id"], active)
    current = panel(manager).query("as_of_year == 2023").sort_values("start_m")
    assert current.segment_id.tolist() == ["explicit", "A1"]


@pytest.mark.parametrize("field", ["quality_blocked", "conflict"])
@pytest.mark.parametrize("endpoint", [0, 1])
def test_ineligible_measurement_is_preserved_but_never_used_for_case(field, endpoint):
    source = pd.DataFrame(SURVEYS)
    source[field] = False
    source.loc[endpoint, field] = True
    original = source.copy(deep=True)
    assert local_case_frame(source, [tables._maintenance(EVENT)]).empty
    pd.testing.assert_frame_equal(source, original)
    clean = dict(SURVEYS[endpoint], as_of_year=2021 if endpoint == 0 else 2026, source_locator="eligible")
    case, = local_case_frame(pd.concat([source, pd.DataFrame([clean])], ignore_index=True),
                             [tables._maintenance(EVENT)]).to_dict("records")
    assert case["before_source_locator" if endpoint == 0 else "after_source_locator"] == "eligible"


def test_old_seed_projection_uses_inspection_identity_and_year(monkeypatch):
    source = pd.DataFrame(SURVEYS).assign(inspection_id=["old", "isolated"])
    monkeypatch.setattr(unified_project, "seed_quality_keys", lambda: {("isolated", 2025)})
    assert local_case_frame(source, [tables._maintenance(EVENT)]).empty
    assert local_case_frame(source.to_dict("records"), [tables._maintenance(EVENT)]).empty
    assert local_case_frame(source.assign(quality_blocked=False), [tables._maintenance(EVENT)]).empty
    assert len(local_case_frame(source.assign(as_of_year=[2022, 2026]), [tables._maintenance(EVENT)])) == 1


def test_old_seed_rebuild_keeps_raw_survey_and_rechecks_case_eligibility(tmp_path, monkeypatch):
    manager = project(tmp_path, inspections(2022))
    root = manager.project_dir("test")
    old = panel(manager).assign(inspection_id="isolated", seed_structure_locator="original!R2")
    old.to_parquet(root / "panel.parquet", index=False)
    snapshot = (root / "panel.parquet").read_bytes()
    monkeypatch.setattr(unified_project, "seed_quality_keys", lambda: {("isolated", 2022)})
    meta = manager.get_project("test")
    meta.overrides["seed_data_version"] = "synthetic"
    tables.commit_table(manager, meta, sheet(tmp_path, "后测", _without_id(2025)))
    rows = [["路线编码", "路线方向", "车道", "起点桩号", "终点桩号", "养护年份", "养护措施", "施工状态"],
            [*PLACE.values(), 2023, "微表处", "已实施"]]
    result = commit(manager, sheet(tmp_path, "养护", rows))
    assert not result["summary"]["local_case_count"]
    assert pd.read_parquet(root / "tables/local_cases.parquet").empty
    assert (root / "supplemental/initial_panel.parquet").read_bytes() == snapshot
    observations = panel(manager)
    assert observations.segment_id.tolist() == ["A0", "A0"]
    assert observations.quality_blocked.tolist() == [True, False]
    assert observations.iloc[0].pci_standard_t == old.iloc[0].pci_standard_t


@pytest.mark.parametrize("status", ["计划中", "未实施", "施工中", "未知", "待核实", "planned", "not_implemented"])
def test_approved_method_does_not_establish_implementation_or_remove_interference(status):
    event = tables._maintenance(dict(EVENT, event_status=tables._value("event_status", status)))
    assert event["review_status"] == "approved" and event["raw_event_status"] == status
    assert local_case_frame(SURVEYS, [event]).empty
    completed = tables._maintenance(dict(EVENT, reported_year=2024, event_status="已实施"))
    assert len(local_case_frame(SURVEYS, [completed])) == 1
    assert local_case_frame(SURVEYS, [event, completed]).empty
    assert local_case_frame(SURVEYS, [dict(EVENT, event_status=status, treatment_id=completed["treatment_id"])]).empty


@pytest.mark.parametrize(("day", "expected"), [
    ("2023-03-01", "not_started"), ("2023-04-10", "in_progress"), ("2023-05-02", "completed"),
    ("2023-04-01", "same_year_order_unknown"), ("2023-05-01", "same_year_order_unknown"),
    (None, "same_year_order_unknown"),
])
def test_same_year_uses_inspection_day_but_never_becomes_a_case_endpoint(day, expected):
    event = tables._maintenance(dict(EVENT, start_date="2023-04-01", end_date="2023-05-01", event_status="已完工"))
    now = dict(SURVEYS[0], as_of_year=2023, inspection_date=day)
    joined, _, _ = tables._join(pd.DataFrame([now]), {"maintenance_history": [event]})
    assert joined.iloc[0].maintenance_event_status == expected
    assert joined.iloc[0].maintenance_history_source_locator == "history!R2"
    assert local_case_frame([now, SURVEYS[1]], [event]).empty
    assert local_case_frame([SURVEYS[0], now], [event]).empty


def test_partial_dates_and_unimplemented_status_cannot_imply_completion():
    now = dict(SURVEYS[0], as_of_year=2023, inspection_date="2023-04-15")
    for extra, expected in [({"start_date": "2023-04-01"}, "same_year_order_unknown"),
                            ({"start_date": "2023-05-01"}, "not_started"),
                            ({"end_date": "2023-04-02"}, "completed"),
                            ({"event_status": "未实施", "end_date": "2023-04-02"}, "not_implemented")]:
        event = tables._maintenance(EVENT | extra)
        joined, _, _ = tables._join(pd.DataFrame([now]), {"maintenance_history": [event]})
        assert joined.iloc[0].maintenance_event_status == expected


def test_later_unimplemented_entry_is_not_a_confirmed_repeat_treatment():
    surveys = [*SURVEYS, dict(SURVEYS[-1], as_of_year=2027)]
    completed = tables._maintenance(dict(EVENT, event_status="已实施"))
    later = tables._maintenance(dict(EVENT, reported_year=2026, event_status="计划中"))
    case, = local_case_frame(surveys, [completed, later]).to_dict("records")
    assert pd.isna(case["re_maintenance_year"])
    assert case["truncation_status"] == "right_censored_at_last_survey"
