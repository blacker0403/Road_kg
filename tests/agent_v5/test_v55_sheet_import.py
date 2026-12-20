"""Synthetic inputs only. Preview, confirmation and registered readback use the same schema."""
from __future__ import annotations

import json

from openpyxl import Workbook
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_4.sql_artifact import ingest_attached
from pavement_knowledge.agent_v5.orchestration_v5_5.sheet_import import (
    SheetImportError, inspect_file, prepare_sheet,
)
from pavement_knowledge.agent_v5.orchestration_v5_5.sources import Sources, _read_table


def csv_file(tmp_path, data, name="样例.csv"):
    path = tmp_path / name
    path.write_text(data, encoding="utf-8-sig")
    return path


def book_file(tmp_path, pages):
    path = tmp_path / "合成2022.xlsx"
    book = Workbook()
    book.remove(book.active)
    for name, rows in pages.items():
        page = book.create_sheet(name)
        for row in rows:
            page.append(row)
        if name == "隐藏":
            page.sheet_state = "hidden"
    book.save(path)
    return path


def prepare(path, sheet=None, year=None, changes=None, unit="m"):
    return prepare_sheet(path, sheet_name=sheet, stake_unit=unit, year=year, mapping=changes or {})


def round_trip(tmp_path, path, **kwargs):
    mapping, opts, identity = prepare(path, **kwargs)
    src = Sources(tmp_path / "workspace")
    meta = ingest_attached(src.manager, src.store, "p_synthetic", path, mapping, overrides=opts,
                           parameters={"width_m": None}, display_name="合成")
    saved = src.metadata(meta.project_id)
    assert saved.overrides["sheet_mapping_v1"] == opts["sheet_mapping_v1"]
    return _read_table(src.store, saved), identity


def test_preview_returns_only_headers_and_choices(tmp_path):
    rows = [["路线编码", "起点桩号（公里）", "终点桩号（公里）", "路面损坏状况指数", "项目ID"],
            ["涉密值", 1, 1.1, 89, "0007"]]
    path = book_file(tmp_path, {"封面": [["保密说明"]], "检测2024": rows, "隐藏": rows,
                                "待匹配": [["甲", "乙", "丙"], ["涉密值", 1, 2]], "空表": []})
    data = inspect_file(path)
    payload = json.dumps(data, ensure_ascii=False)
    assert not any(token in payload for token in ["保密说明", "涉密值", "0007", str(path)])
    cover, survey, hidden, unknown, empty = data["sheets"]
    assert not any(item["selectable"] for item in [cover, hidden, empty])
    assert survey["recommended"] and survey["stake_unit"] == "km" and survey["year"] == 2024
    assert not survey["year_from_data"] and survey["columns"] == rows[0]
    assert survey["mapping"]["路面损坏状况指数"] == "pci_standard_t"
    assert unknown["selectable"] and not unknown["recommended"] and unknown["year"] == 2022
    assert "route_id" in {item["value"] for item in data["fields"]}
    for sheet in ("隐藏", "封面", "不存在", None):
        with pytest.raises(SheetImportError):
            prepare(path, sheet)
    _, opts, identity = prepare(path, "检测2024", year=2023)
    assert identity == "0007" and opts["sheet_name"] == "检测2024" and opts["as_of_year"] == 2023
    assert set(opts["unit_hints"].values()) == {"km"}


def test_manual_mapping_ignored_columns_and_custom_original_id(tmp_path):
    path = csv_file(tmp_path, "公路代称,里程甲,里程乙,损坏分,原号,方向,横缝,事件编号,项目ID\n"
                              "G8,1.2,1.3,84,0001,北,3,不应回读,0007\n")
    changes = {"公路代称": "route_id", "里程甲": "start_m", "里程乙": "end_m",
               "损坏分": "pci_standard_t", "原号": "source_record_id", "方向": "", "横缝": "", "事件编号": ""}
    rows, identity = round_trip(tmp_path, path, changes=changes, year=2024, unit="km")
    assert identity == "0007"
    row = rows[0]
    assert (row["路线"], row["起点m"], row["终点m"], row["PCI"], row["行号"]) == ("G8", 1200, 1300, 84, "0001")
    assert not {"方向", "横缝", "横缝原列", "事件编号", "损坏分"} & row.keys()


def test_remap_does_not_resurrect_automatic_score(tmp_path):
    path = csv_file(tmp_path, "年份,路线,单元编号,PCI,实测,旧号\n2025,G1,甲,72,90,0007\n")
    rows, _ = round_trip(tmp_path, path, changes={"PCI": "rqi_t", "实测": "pci_standard_t",
                                                  "旧号": "source_record_id"})
    assert (rows[0]["PCI"], rows[0]["RQI"], rows[0]["行号"]) == (90, 72, "0007")


def test_year_precedence_and_missing_units(tmp_path):
    path = csv_file(tmp_path, "路线,起点,终点,日期码,PCI\nS8,1,2,2025,83\n")
    sheet = inspect_file(path)["sheets"][0]
    assert sheet["year"] is None and sheet["stake_unit"] is None and not sheet["year_from_data"]
    with pytest.raises(SheetImportError, match="年份"):
        prepare(path)
    final, opts, _ = prepare(path, changes={"日期码": "as_of_year"}, unit="km")
    assert final["日期码"] == "as_of_year" and "as_of_year" not in opts
    assert opts["unit_hints"] == {"起点": "km", "终点": "km"}
    with pytest.raises(SheetImportError, match="年份"):
        prepare(path, changes={"日期码": "as_of_year"}, year=2024)


@pytest.mark.parametrize("changes,year", [({"年份": ""}, 2023), ({"年份": "traffic_year"}, None),
                                          ({"PCI": "as_of_year"}, None), ({"伪列": ""}, None),
                                          ({"PCI": "arbitrary"}, None), ({}, 2026)])
def test_spoofed_columns_and_explicit_year_overrides_rejected(tmp_path, changes, year):
    path = csv_file(tmp_path, "年份,路线,单元编号,PCI\n2024,S8,A,82\n", "检测2026.csv")
    item = inspect_file(path)["sheets"][0]
    assert item["year_from_data"] and item["year"] is None
    with pytest.raises(SheetImportError):
        prepare(path, changes=changes, year=year)


def test_dated_metrics_protected_and_undated_age_not_backfilled(tmp_path):
    path = csv_file(tmp_path, "路线,单元编号,2024年PCI值,2025年PCI,2024年PCI口径,2025年PCI口径,路龄,knowledge_kind\n"
                              "S8,A,83,82,甲,乙,6,model_prediction\n")
    item = inspect_file(path)["sheets"][0]
    assert item["mapping"]["2024年PCI值"] == "pci_standard_t@2024" and item["year_from_data"]
    for changes, year in [({}, 2024), ({"2024年PCI值": ""}, None),
                          ({"2025年PCI": "rqi_t@2024"}, None), ({"knowledge_kind": ""}, None),
                          ({"2024年PCI口径": ""}, None)]:
        with pytest.raises(SheetImportError):
            prepare(path, year=year, changes=changes)
    rows, _ = round_trip(tmp_path, path)
    assert [(r["年份"], r["PCI"], r["PCI口径"]) for r in rows] == [(2024, 83, "甲"), (2025, 82, "乙")]
    assert all(r["knowledge_kind"] == "model_prediction" for r in rows)
    assert "服役年限" not in rows[0] and rows[1]["服役年限"] == "6"


@pytest.mark.parametrize("header,data,change", [("项目ID", ["秘密标识", "另一个标识"], {"项目ID": ""}),
                                                  ("PCI值", ["90", "82"], {"PCI值": ""}),
                                                  ("横缝,横缝密度", ["0,3", "1,1"], {"横缝": ""})])
def test_original_conflicts_cannot_be_ignored(tmp_path, header, data, change):
    path = csv_file(tmp_path, f"年份,路线,单元编号,PCI,{header}\n2024,S8,A,82,{data[0]}\n2024,S8,B,82,{data[1]}\n")
    with pytest.raises(SheetImportError, match="项目标识|冲突") as exc:
        prepare(path, changes=change)
    assert "秘密标识" not in str(exc.value) and str(path) not in str(exc.value)


def test_formula_alias_conflict_and_duplicate_header(tmp_path):
    path = book_file(tmp_path, {
        "合成": [["路线", "单元编号", "PCI", "PCI值"], ["G1", "A", 88, "=40+48"]],
        "重复": [["路线", "单元编号", "PCI", "ＰＣＩ"], ["G1", "A", 88, 88]],
        "标识": [["路线", "单元编号", "项目ID"], ["G1", "A", "=1"]],
    })
    assert not inspect_file(path)["sheets"][1]["selectable"]
    for sheet, changes, match in [("合成", {"PCI值": ""}, "冲突"), ("重复", {}, "重复"), ("标识", {}, "公式")]:
        with pytest.raises(SheetImportError, match=match):
            prepare(path, sheet, changes=changes)


def test_confirmation_rechecks_rows_outside_preview(tmp_path):
    path = csv_file(tmp_path, "年份,路线,单元编号,项目ID,PCI\n" + "".join(f"2024,G1,{i},A,83\n" for i in range(30))
                    + "2024,G1,31,B,81\n")
    assert inspect_file(path)["sheets"][0]["recommended"]
    with pytest.raises(SheetImportError, match="项目标识"):
        prepare(path)


def understated_book(tmp_path, rows):
    import re
    from zipfile import ZipFile
    source = book_file(tmp_path, {"检测2024": rows})
    target = tmp_path / "错误尺寸.xlsx"
    with ZipFile(source) as reader, ZipFile(target, "w") as writer:
        for item in reader.infolist():
            content = reader.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                content, count = re.subn(rb'<dimension ref="[^"]+"', b'<dimension ref="A1"', content)
                assert count == 1
            writer.writestr(item, content)
    return target


def test_understated_dimensions_keep_formula_and_regional_context(tmp_path):
    path = understated_book(tmp_path, [
        ["路线", "路段名称", "二级单位", "结构层类型", "构造物", "车道", "起点m", "终点m", "评定等级",
         "养护历史", "交通量", "PCI", "PCI（修补）", "RQI"],
        ["S14", "甲管理段", "二级甲", "面层", "桥梁", "右一", 100, 200, "良", "记录A", 5600, 87, 73, "=45+41"],
    ])
    sheet = inspect_file(path)["sheets"][0]
    assert len(sheet["columns"]) == 14 and sheet["mapping"]["路段名称"] == "raw_section"
    assert "PCI（修补）" not in sheet["mapping"]
    with pytest.raises(SheetImportError, match="修补"):
        prepare(path, "检测2024", changes={"PCI": "", "PCI（修补）": "pci_standard_t"})
    rows, _ = round_trip(tmp_path, path, sheet="检测2024")
    row = rows[0]
    assert (row["管理段"], row["二级单位"], row["结构层类型"], row["评定等级"]) == ("甲管理段", "二级甲", "面层", "良")
    assert (row["养护记录"], row["交通量"], row["构造物"], row["车道"]) == ("记录A", 5600, "桥梁", "右一")
    assert row["PCI"] == 87 and row["PCI（修补）"] == 73 and row["RQI"] == "公式结果不可用"
    assert row["_formula_missing"] and row["文件物理行号"] == 2


def test_understated_dimensions_do_not_bypass_limits(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.import_checks import TableSizeError, excel_cells
    path = understated_book(tmp_path, [["路线", "单元编号"], ["S14", "甲"] + [None] * 510 + ["尾列"]])
    with pytest.raises(TableSizeError):
        excel_cells(path, "检测2024")


def test_same_route_different_management_sections_remain_separate(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.source_union import combine_sources
    sources = []
    for n, (heading, section) in enumerate([("管理段", "甲"), ("路段名称", "甲"), ("路段名称", "乙")]):
        folder = tmp_path / f"source{n}"
        folder.mkdir()
        path = csv_file(folder, f"路线,{heading},方向,车道,起点m,终点m,年份,PCI\nS14,{section},上行,1,0,100,2024,86\n")
        rows, _ = round_trip(folder, path)
        sources.append(({"source_id": f"S{n}", "filename": f"{n}.csv"}, rows))
    records, quality, _ = combine_sources(sources)
    assert [(r["管理段"], r["来源数量"]) for r in records] == [("甲", 2), ("乙", 1)]
    assert quality["duplicates"] == 1


@pytest.mark.parametrize("suffix,declared,fallback,preview", [
    ("km", None, "m", "km"), ("（公里）", None, "m", "km"),
    ("", "千米", "m", "km"), ("", None, "km", None),
])
def test_mixed_stations_and_numbers_keep_the_numeric_scale(tmp_path, suffix, declared, fallback, preview):
    label = ",桩号单位" if declared else ""
    marker = "," + declared if declared else ""
    path = csv_file(tmp_path, f"路线,年份,起点{suffix},终点{suffix},PCI{label}\n"
                              f"S14,2024,K1+000,K1+100,82{marker}\n"
                              f"S14,2024,2.1,2.2,87{marker}\n")
    assert inspect_file(path)["sheets"][0]["stake_unit"] == preview
    rows, _ = round_trip(tmp_path, path, unit=fallback)
    assert [(r["起点m"], r["终点m"]) for r in rows] == [(1000, 1100), (2100, 2200)]


def test_mixed_station_scale_rejects_conflict_and_preserves_pure_k_format(tmp_path):
    path = csv_file(tmp_path, "路线,年份,起点km,终点km,PCI,桩号单位\n"
                              "S14,2024,K1+000,K1+100,82,m\nS14,2024,2.1,2.2,87,m\n")
    with pytest.raises(SheetImportError, match="单位"):
        prepare(path)
    path = csv_file(tmp_path, "路线,年份,起点,终点,PCI\nS14,2024,K1+000,K1+100,82\n", "纯桩号.csv")
    assert prepare(path, unit="km")[1]["unit_hints"] == {"起点": "K+m", "终点": "K+m"}
    rows, _ = round_trip(tmp_path, path, unit="km")
    assert (rows[0]["起点m"], rows[0]["终点m"]) == (1000, 1100)


def test_csv_scanner_honours_cell_limit_before_scanning_later_bad_input(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.import_checks import csv_lines, TableSizeError
    path=csv_file(tmp_path,"甲,乙\n"+"a,b\n"*150001+'"unterminated')
    with pytest.raises(TableSizeError, match="15 万行"):
        csv_lines(path)


def directional_headers():
    start = ["路线编码","评定年份","路线方向","起点桩号","终点桩号","长度（m）","交通量"]
    return [start + ["MQI","MQI","PQI","PQI分项指标","PQI分项指标"],
            start + ["MQI","MQI","PQI","PCI","RQI"]]


def damage_headers(*, asphalt=True):
    basic = ["路线编码","评定年份","路线方向","车道","起点桩号","终点桩号","长度（m）"]
    fields = ["破损率", "路面损坏状况指数", "路面损坏状况指数"]*2
    groups = ["规范PCI计算"]*3 + ["修补后PCI计算"]*3
    scores = ["DR(%)","规范PCI","评定等级","DR(%)","修补后PCI","评定等级"]
    severity = ["轻","重"]
    kinds = ["龟裂(㎡)" if asphalt else "破碎板(㎡)"]*2
    left, right = (basic[:4]+[v]*2+basic[6:] for v in ("规范PCI破损计算权重","修补后PCI破损计算权重"))
    heads = [basic+kinds+fields]
    if asphalt:
        heads.insert(0,basic+["裂缝类"]*2+fields)
    heads += [basic+severity+(groups if asphalt else fields),
              left+[0.7,1]+(scores if asphalt else groups),right+[0.2,0.3]+scores]
    return heads


def confirmed(agent,path,**kwargs):
    item=agent.imports.stage(path.name,path.read_bytes())
    table,=item["sheets"]
    source=dict(upload_id=item["upload_id"],sheet_name=table["sheet_name"],year=None,stake_unit="m",mapping={})
    project=agent.imports.commit(sources=[source],**(kwargs or dict(display_name="分层表头")))
    return project,agent.read_rows(agent.metadata(project["project_id"]))


@pytest.mark.parametrize("asphalt", [True,False])
def test_scored_damage_sheets_separate_basis_and_physical_row_on_append(tmp_path,asphalt):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    a=Assistant(tmp_path/"local")
    heads=damage_headers(asphalt=asphalt)
    values=["S99",2024,"上行","A",1200,1300,100,1,0,4.25,81,"良",1.1,93,"优"]
    path=book_file(tmp_path,{"病害":heads+[values]})
    page,=inspect_file(path)["sheets"]
    assert page["recommended"] and page["header_rows"]==len(heads)
    assert len(page["columns"])==len(set(page["columns"]))==len(values)
    assert "81" not in str(page) and "S99" not in str(page)
    item, (row,)=confirmed(a,path)
    assert row["PCI"]==81 and row["PCI（修补）"]==93
    assert row["原表PCI等级"]=="良" and row["修补后PCI等级"]=="优"
    assert row["DR（%）"]==4.25 and row["DR（修补）"]==1.1
    assert row["原表行号"]==row["文件物理行号"]==len(heads)+1
    assert row["病害原列"] and "轻" in row["病害原列"]
    assert item["sources"][0]["header_rows"]==len(heads)
    path=book_file(tmp_path,{"常规":[["路线","年份","方向","车道","起点m","终点m","PCI"],
                                 ["S99",2025,"上行","A",1200,1300,73]]})
    _,rows=confirmed(a,path,project_id=item["project_id"],expected_version=item["data_version"])
    assert len(rows)==2 and rows[0]["PCI"]==81 and rows[0]["文件物理行号"]==len(heads)+1


def test_directional_scores_share_one_denominator_when_only_traffic_disagrees(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    a=Assistant(tmp_path/"local")
    data=["G9",2025,"上行",0,1000,1000,1500,90,"优",86,75,82]
    path=book_file(tmp_path,{"方向表":directional_headers()+[data,data[:6]+[1200]+data[7:]]})
    page,=inspect_file(path)["sheets"]
    assert page["recommended"] and page["header_rows"]==2
    item,(row,)=confirmed(a,path)
    assert row["MQI"]==90 and row["原表MQI等级"]=="优" and row["PCI"]==75
    assert row["交通量"] is None and row["冲突字段"]=="交通量" and not row.get("车道")
    assert item["quality"]["input_rows"]==2 and item["quality"]["conflicts"]==1
    review=a.imports.cached(a.metadata(item["project_id"]),"review")
    assert {(r["文件物理行号"],r["原值"]) for r in review if r["处理类型"]=="冲突"}=={(3,1500),(4,1200)}


def test_multirow_does_not_infer_grade_from_second_number_or_skip_different_survey(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    row=["G9",2025,"下行",0,1000,1000,1500,90,80,86,75,82]
    path=book_file(tmp_path,{"方向表":directional_headers()+[row]})
    with pytest.raises(SheetImportError,match="MQI"):
        prepare(path,"方向表")
    row[8]="优"
    path=book_file(tmp_path,{"方向表":directional_headers()+[row,row[:-2]+[66,82]]})
    with pytest.raises(SheetImportError,match="重复"):
        confirmed(Assistant(tmp_path/"local"),path)
    heads=directional_headers()
    heads[1][1]="私有值"
    path=book_file(tmp_path,{"方向表":heads+[row]})
    page,=inspect_file(path)["sheets"]
    assert not page["selectable"] and "私有值" not in str(page)


def test_multirow_damage_formula_and_mqi_reference_do_not_shift_row_evidence(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    heads=damage_headers()
    values=["S1",2024,"上行","A",1200,1300,100,1,0,4.25,"=80+1","良",1.1,93,"优"]
    path=book_file(tmp_path,{"病害":heads+[values]})
    _,(row,)=confirmed(Assistant(tmp_path/"local"),path)
    assert row["PCI"]=="公式结果不可用" and row["_formula_missing"]
    assert row["PCI（修补）"]==93 and row["文件物理行号"]==len(heads)+1


def test_reference_only_sources_not_preselected_as_survey_observations(tmp_path):
    sheets={"路线资料":[["项目名称","路线编码","起点桩号","终点桩号","通车时间","车道数"],["样例","G9",1,2,2001,4]],
            "交通资料":[["路线编码","起点桩号","终点桩号","自然交通量","年份"],["G9",0,1,800,2024]]}
    for page in inspect_file(book_file(tmp_path,sheets))["sheets"]:
        assert not page["recommended"] and "检测指标" in "".join(page["issues"])


@pytest.mark.parametrize("key",["项目ID","交通量","路段名称","桩号单位","knowledge_kind","二级单位","路面类型"])
def test_damage_header_does_not_absorb_changed_provenance_or_context(tmp_path,key):
    heads = [[key]+h for h in damage_headers()]
    heads[1][0] = "私有说明"
    body=["A","G8",2024,"上行","1",100,200,100,0,1,4,89,"良",2,90,"优"]
    table, = inspect_file(book_file(tmp_path,{"分层表":heads+[body]}))["sheets"]
    assert not table["selectable"] and "私有说明" not in str(table)
