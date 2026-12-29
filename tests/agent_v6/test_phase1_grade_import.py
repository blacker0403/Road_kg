"""Road-class assumptions stay distinguishable from the imported measurements."""
from contextlib import nullcontext
import json

import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import data_onboarding as onboarding, project_parameters, server_uploads
from pavement_knowledge.agent_v5.schemas import ProjectParameters
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v6 import batch_import, supplemental_tables
from pavement_knowledge.core.hashing import digest


def _row(route="G80", start=0, year=2025, **extra):
    return dict(路线编码=route, 起点桩号米=start, 终点桩号米=start+100, 年份=year, 方向="上行", 车道="一",
                路面类型="沥青", 评定等级="优", PCI=82, **extra)


def _grade(route="G80", value="class_1", source="engineer_confirmed", **bounds):
    return dict(route_id=route, highway_grade=value, grade_source=source, **bounds)


def _csv(*rows):
    return pd.DataFrame(rows).to_csv(index=False).encode()


def _save(manager, meta, grades):
    params = meta.parameters.model_dump() | {"highway_grades": grades}
    return project_parameters.save_parameters(manager, meta, project_parameters.ParameterChange(
        expected_version=meta.parameter_version, parameters=params))


def test_single_file_inference_is_l1_and_engineer_change_is_versioned(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    raw = _csv(_row(year=2024), _row(), _row(start=100))
    staged = server_uploads.stage(manager, "检测.csv", raw)
    p = staged["proposal"]
    assert "highway_grade" not in p.mapping.values()
    expected = _grade(value="expressway", source="route_inferred_l1")
    assert p.profile["highway_grades"] == [expected]
    meta = server_uploads.confirm(manager, "route", server_uploads.Confirmation(
        staging_token=staged["staging_token"], mapping=p.mapping, purpose="portfolio"))
    assert meta.input_coverage["l1"] == 2 and "highway_grade" not in meta.missing_fields
    assert meta.parameters.highway_grades[0].grade_source == "route_inferred_l1"
    assert manager.get_project("route").parameter_version == meta.parameter_version
    root = manager.project_dir("route")
    original = {n: (root / n).read_bytes() for n in ("panel.parquet", "units.parquet", "metadata.json")}
    assert "highway_grade" not in pd.read_parquet(root / "units.parquet")
    assert manager.units("route").grade_source.tolist() == ["route_inferred_l1"] * 2
    updated = _save(manager, meta, [_grade(start_m=0, end_m=100)])
    assert updated.data_version == meta.data_version and updated.parameter_version != meta.parameter_version
    assert updated == manager.get_project("route")
    history = manager.units("route", history=True, columns=["highway_grade", "grade_source"])
    assert history.highway_grade.tolist() == ["class_1", "class_1", "expressway"]
    assert history.grade_source.tolist() == ["engineer_confirmed"] * 2 + ["route_inferred_l1"]
    assert list(manager.units("route", columns=["route_id"])) == ["route_id"]
    assert manager.units("route", filters=[("start_m", ">=", 100)]).grade_source.tolist() == ["route_inferred_l1"]
    assert all((root / n).read_bytes() == content for n, content in original.items())
    with pytest.raises(ValueError, match="已变更"):
        _save(manager, meta, [_grade()])


def test_grade_sources_do_not_override_records_or_fill_invalid_values(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    path = tmp_path / "检测.csv"
    path.write_bytes(_csv(_row(技术等级="二级公路"), _row(start=100, 技术等级=None),
                          _row(start=200, 技术等级="class_20"), _row(start=300, 技术等级="待核")))
    meta = onboarding.confirm_and_ingest("road", path, onboarding.propose_schema_mapping(path),
        projects_root=manager.projects_root, parameters={"highway_grades": [_grade()]})
    units = manager.units("road")
    assert units.highway_grade.iloc[:2].tolist() == ["class_2", "class_1"]
    assert units.grade_source.tolist() == ["source_table", "engineer_confirmed", "invalid", "engineer_confirmed"]
    assert pd.isna(units.highway_grade.iloc[2])
    assert meta.input_coverage["l1"] == 3 and "highway_grade" in meta.missing_fields
    assert "class_20" in (manager.project_dir("road") / "import_issues.jsonl").read_text()


def test_multisheet_keep_import_overrides_and_infer_from_source(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    path = tmp_path / "示例高速路况.xlsx"
    with pd.ExcelWriter(path) as book:
        for year in (2024, 2025):
            pd.DataFrame([_row("X01", year=year)]).to_excel(book, sheet_name=str(year), index=False)
    before = path.read_bytes()
    proposal = onboarding.propose_schema_mapping(path)
    assert proposal.profile["highway_grades"] == [_grade("X01", "expressway", "route_inferred_l1")]
    specs = [dict(sheet_name=str(year), mapping=proposal.mapping, highway_grade="二级" if year == 2024 else None)
             for year in (2024, 2025)]
    onboarding.confirm_and_ingest("multi", path, {}, projects_root=manager.projects_root, purpose="portfolio",
                                  sheets=specs, parameters={"highway_grades": [_grade("X01")]})
    panel = manager.units("multi", history=True)
    assert panel.grade_source.tolist() == ["import_override", "engineer_confirmed"]
    assert panel.highway_grade.tolist() == ["class_2", "class_1"]
    assert path.read_bytes() == before


def test_batch_collects_all_routes_and_section_beats_inference(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    files = [("早期.csv", _csv(_row(year=2024))), ("当期.csv", _csv(_row(), _row("S14"), _row("X1"))),
             ("路段表.csv", "路线编码,起点桩号,终点桩号,通车时间,公路技术等级\nG80,0,100,2011,二级公路\n".encode())]
    data = batch_import.stage_batch(manager, files)
    routes = {g["route_id"] for i in data["items"] if i["role"] == "inspection" for g in i["highway_grades"]}
    assert routes == {"G80", "S14", "X1"}
    body = dict(batch_token=data["batch_token"], display_name="合并", purpose="portfolio", items=data["items"],
                parameters={"highway_grades": [_grade("X1", "class_3")]})
    check = batch_import.precheck_batch(manager, body)
    assert {g["route_id"] for g in check["highway_grades"]} == {"S14", "X1"}
    assert not list(manager.projects_root.glob("p_*"))
    result = batch_import.commit_batch(manager, body, publish_lock_ctx=nullcontext)
    project = result["project_id"]
    assert result["project"]["parameter_version"] == manager.get_project(project).parameter_version
    assert manager.get_project(project).input_coverage["l1"] == 3
    by_route = manager.units(project).set_index("route_id")
    assert by_route.highway_grade.to_dict() == {"G80": "class_2", "S14": "expressway", "X1": "class_3"}
    assert by_route.grade_source.to_dict() == {"G80": "section_table", "S14": "route_inferred_l1",
                                               "X1": "engineer_confirmed"}
    assert by_route.loc["G80", "section_source_locator"]
    assert (manager.project_dir(project) / "originals" / "早期.csv").read_bytes() == files[0][1]
    section = next(t for t in supplemental_tables.read_manifest(manager, manager.get_project(project))["tables"]
                   if t["role"] == "section")
    supplemental_tables.set_table_active(manager, manager.get_project(project), section["table_id"], False)
    assert manager.units(project).set_index("route_id").loc["G80", "grade_source"] == "route_inferred_l1"
    assert manager.units(project).set_index("route_id").loc["X1", "grade_source"] == "engineer_confirmed"


def test_legacy_metadata_version_is_stable_and_missing_route_can_be_edited(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    path = tmp_path / "检测.csv"
    path.write_bytes(_csv(_row("X1"), _row("G80")))
    meta = onboarding.confirm_and_ingest("old", path, onboarding.propose_schema_mapping(path),
                                        projects_root=manager.projects_root)
    metadata = manager.project_dir("old") / "metadata.json"
    legacy = json.loads(metadata.read_text())
    legacy["parameters"].pop("highway_grades", None)
    legacy["parameter_version"] = digest(json.dumps([meta.data_version, legacy["parameters"]], sort_keys=True))
    legacy["columns"] = [c for c in legacy["columns"] if c not in ("highway_grade", "grade_source")]
    metadata.write_text(json.dumps(legacy))
    old = manager.get_project("old")
    assert old.parameter_version == legacy["parameter_version"]
    assert old.input_coverage["l1"] == 1
    candidates = {g["route_id"]: g for g in project_parameters.grade_candidates(manager, old)}
    assert candidates["X1"]["highway_grade"] is None and candidates["G80"]["grade_source"] == "route_inferred_l1"
    updated = _save(manager, old, [_grade("X1", "class_2")])
    assert updated.input_coverage["l1"] == 2 and "highway_grade" not in updated.missing_fields
    assert manager.units("old", columns=["highway_grade"]).highway_grade.tolist() == ["class_2", "expressway"]
    # A legacy form unaware of the new field must not silently erase a registered grade.
    old_form = updated.parameters.model_dump(exclude={"highway_grades"}) | {"budget_yuan": 500000}
    after = project_parameters.save_parameters(manager, updated, project_parameters.ParameterChange(
        expected_version=updated.parameter_version, parameters=old_form))
    assert after.parameters.highway_grades == updated.parameters.highway_grades


@pytest.mark.parametrize("entries", [
    [_grade(start_m=1)], [_grade(start_m=0, end_m=0)], [_grade(start_m=-1, end_m=100)],
    [_grade(start_m=True, end_m=100)], [_grade(start_m=0, end_m=float("inf"))], [_grade(" ")],
    [_grade(value="优")], [_grade(source="source_table")], [_grade(source="route_inferred_l1")],
    [_grade(start_m=0, end_m=101), _grade(start_m=100, end_m=200)],
])
def test_invalid_or_ambiguous_mappings_are_rejected(entries):
    with pytest.raises(ValueError):
        ProjectParameters(highway_grades=entries)


def test_adjacent_intervals_require_full_containment_and_do_not_mutate_input():
    from pavement_knowledge.agent_v5.highway_grades import apply_highway_grades
    raw = pd.DataFrame(dict(route_id=["X1"]*4, start_m=[0, 100, 50, 200], end_m=[100, 200, 150, 300]))
    frame = apply_highway_grades(raw, [_grade("X1", start_m=0, end_m=100),
                                     _grade("X1", "class_2", start_m=100, end_m=200)])
    assert frame.highway_grade.iloc[:2].tolist() == ["class_1", "class_2"]
    assert frame.highway_grade.iloc[2:].isna().all()
    assert list(raw) == ["route_id", "start_m", "end_m"]


def test_unknown_routes_remain_unfilled_and_partial_save_keeps_project_configuration(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    path = tmp_path / "路面.csv"
    path.write_bytes(_csv(_row("X1"), _row("X1", 100)))
    meta = onboarding.confirm_and_ingest("x", path, onboarding.propose_schema_mapping(path), purpose="portfolio",
        projects_root=manager.projects_root, parameters={"width_m": 4.5, "budget_yuan": 200000,
                                                       "planning": {"annual_yuan": [20000, None, None, None, None]}})
    assert meta.input_coverage["l1"] == 0 and "highway_grade" in meta.missing_fields
    assert manager.units("x").highway_grade.isna().all()
    for bad in ([_grade("Y1")], [_grade("X1", "expressway", "route_inferred_l1")]):
        with pytest.raises(ValueError):
            _save(manager, meta, bad)
    assert not (manager.project_dir("x") / "parameters.json").exists()
    after = project_parameters.save_parameters(manager, meta, project_parameters.ParameterChange(
        expected_version=meta.parameter_version, parameters={"highway_grades": [_grade("X1")]}))
    assert after.parameters.width_m == 4.5 and after.parameters.budget_yuan == 200000
    assert after.parameters.planning.annual_yuan[0] == 20000 and after.input_coverage["l1"] == 2
    cleared = _save(manager, after, [])
    assert not cleared.parameters.highway_grades and manager.units("x").highway_grade.isna().all()


def test_project_default_interval_exceptions_and_grade_filter(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    path = tmp_path / "路面.csv"
    path.write_bytes(_csv(_row(), _row(start=100), _row(start=200)))
    meta = onboarding.confirm_and_ingest("route", path, onboarding.propose_schema_mapping(path),
        projects_root=manager.projects_root,
        parameters={"highway_grades": [_grade(value="class_2", start_m=100, end_m=200), _grade()]})
    assert len(meta.parameters.highway_grades) == 2
    assert manager.units("route").highway_grade.tolist() == ["class_1", "class_2", "class_1"]
    assert manager.units("route", columns=["start_m"], filters=[("highway_grade", "=", "class_2")]).start_m.tolist() == [100]
    assert manager.units("route", columns=["start_m"], filters=[("grade_source", "=", "engineer_confirmed")]).shape == (3, 1)


def test_grade_only_import_keeps_legacy_width_unless_explicitly_replaced(tmp_path):
    path = tmp_path / "旧表.csv"
    path.write_bytes(_csv(_row()))
    for key, extra, expected in [("legacy", {}, 4.0), ("explicit", {"width_m": 4.25}, 4.25)]:
        meta = onboarding.confirm_and_ingest(key, path, onboarding.propose_schema_mapping(path),
            metadata_overrides={"width_m": 4.0}, projects_root=tmp_path/"projects",
            parameters=ProjectParameters(highway_grades=[_grade()], **extra))
        assert meta.parameters.width_m == expected


def test_batch_folder_context_and_untrusted_inference(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    data = batch_import.stage_batch(manager, [("巡检.csv", _csv(_row("X1")))], relative_paths=["测试高速/巡检.csv"])
    first = data["items"][0]
    expected = _grade("X1", "expressway", "route_inferred_l1")
    assert first["highway_grades"] == [expected]
    body = dict(batch_token=data["batch_token"], display_name="导入", purpose="portfolio", items=data["items"],
                parameters={"highway_grades": [expected]})
    checked = batch_import.precheck_batch(manager, body)
    assert checked["highway_grades"] == [expected]
    result = batch_import.commit_batch(manager, body, publish_lock_ctx=nullcontext)
    assert manager.units(result["project_id"]).grade_source.item() == "route_inferred_l1"
    data = batch_import.stage_batch(manager, [("巡检.csv", _csv(_row("X1")))])
    body.update(batch_token=data["batch_token"], items=data["items"], display_name="再导入")
    with pytest.raises(batch_import.BatchImportError):
        batch_import.precheck_batch(manager, body)


def test_legacy_explicit_defaults_and_quarantined_categories_survive_upgrade(tmp_path):
    manager = WorkspaceManager(tmp_path / "projects")
    for project, row, overrides, expected in [
        ("legacy_default", _row(), {"highway_grade": "一级"}, "import_override"),
        ("legacy_invalid", _row(技术等级="class_20"), {}, "invalid"),
    ]:
        path = tmp_path / (project + ".csv")
        path.write_bytes(_csv(row))
        onboarding.confirm_and_ingest(project, path, onboarding.propose_schema_mapping(path), overrides,
                                      projects_root=manager.projects_root)
        root = manager.project_dir(project)
        metadata = json.loads((root / "metadata.json").read_text())
        metadata["columns"].remove("grade_source")
        metadata["parameters"].pop("highway_grades")
        (root / "metadata.json").write_text(json.dumps(metadata))
        raw = pd.read_parquet(root / "units.parquet").drop(columns=["grade_source"])
        raw.to_parquet(root / "units.parquet", index=False)
        live = manager.units(project, columns=["highway_grade", "grade_source"])
        assert live.grade_source.item() == expected
        assert manager.get_project(project).input_coverage["l1"] == int(expected == "import_override")
        if expected == "invalid":
            assert pd.isna(live.highway_grade.item())
        else:
            assert live.highway_grade.item() == "class_1"
        (root / "originals").mkdir()
        (root / "originals" / path.name).write_bytes(path.read_bytes())
        section = tmp_path / "路段信息.csv"
        section.write_text("路线编码,起点桩号,终点桩号,通车时间\nG80,0,100,2018\n")
        added = supplemental_tables.commit_table(manager, manager.get_project(project), section, "section")
        assert manager.units(project).grade_source.item() == expected
        supplemental_tables.set_table_active(manager, manager.get_project(project), added["item"]["table_id"], False)
        assert manager.units(project).grade_source.item() == expected
