import json
from datetime import date

import pytest
from openpyxl import Workbook

def test_zero_and_duplicate(tmp_path):
    from pavement_knowledge.agent_s03 import inspect_file, preview
    path = tmp_path / "表.csv"
    line = "G1,上行,1,12000,12100,2025,沥青,0\n"
    path.write_text("路线,方向,车道,起点(m),终点(m),检测年,路面类型,标准PCI\n" + line * 2, encoding="utf-8")
    inventory = inspect_file(path, "f1", path.name)
    view = preview({"f1": path}, inventory["sheets"])
    assert (view["summary"]["added"], view["summary"]["duplicates"]) == (1, 1)
    assert view["facts"][0]["pci"] == 0
    assert len(view["facts"][0]["sources"]) == 2


HEADER = "路线,方向,车道,起点(m),终点(m),检测年,路面类型,标准PCI"
ROW = "G1,上行,1,12000,12100,2025,沥青,88"


def inventory(tmp_path, rows, header=HEADER, name="表.csv", file_id="f1", dictionary=None):
    from pavement_knowledge.agent_s03 import inspect_file
    path = tmp_path / name
    path.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return path, inspect_file(path, file_id, name, dictionary)["sheets"][0]


def workbook(tmp_path, name, header, rows, *, extras=False):
    from pavement_knowledge.agent_s03 import inspect_file
    book = Workbook()
    page = book.active
    page.title = "检测明细"
    for row in [*header, *rows]:
        page.append(row)
    if extras:
        for title in ["隐藏", "封面", "汇总", "交通量", "结构资料", "病害明细", "养护台账", "价格"]:
            item = book.create_sheet(title)
            if title == "隐藏":
                item.sheet_state = "hidden"
            if title == "封面":
                item.append(["封面"])
            else:
                item.append(HEADER.split(","))
                item.append(ROW.split(","))
    path = tmp_path / name
    book.save(path)
    book.close()
    return path, inspect_file(path, name[0], name)["sheets"]


def test_inventory_preserves_roles_and_physical_rows(tmp_path):
    header = "路线编号,行车方向,车道号,起点桩号(km),终点桩号(km),检测年度,路面材质,规范PCI".split(",")
    path, sheets = workbook(tmp_path, "甲.xlsx", [header], [
        ["G1", "上", 2, 12, 12.1, 2024, "沥青", 92], [],
        ["G1", "上", 2, 12.1, 12.3, 2025, "沥青", 93],
    ], extras=True)
    sheet = sheets[0]
    assert sheet["rows"] == 2 and sheet["selected"] and sheet["stake_unit"] == "km"
    assert sheet["years"] == [2024, 2025] and sheet["range_m"] == [12000, 12300]
    assert sheet["mapping"]["规范PCI"] == "pci_standard_t"
    assert sheet["mapping"]["起点桩号(km)"] == "start_m"
    assert sheet["reasons"]["规范PCI"] and sheet["signature"] and not sheet["locked"]
    assert {s["role"] for s in sheets[1:]} == {
        "hidden", "cover", "summary", "traffic", "structure", "damage", "maintenance", "price"}
    assert all(not s["selected"] and not s["selectable"] and s["issues"] for s in sheets[1:])
    assert str(path) not in json.dumps(sheets, ensure_ascii=False)


def test_ambiguous_units_and_filename_are_not_evidence(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits
    _, sheet = inventory(tmp_path, ["G1,上,12,12.1,沥青,88"], "路线,方向,起点,终点,路面,PCI", "2026.csv")
    assert sheet["year"] is None and sheet["stake_unit"] is None and sheet["range_m"] is None
    assert "单位" in "".join(sheet["issues"]) and "口径" in "".join(sheet["issues"])
    changed, = apply_edits([sheet], sheet["id"], {"year": 2024, "stake_unit": "km"})
    assert changed["year"] == 2024 and changed["stake_unit"] == "km"
    assert sheet["year"] is None and sheet["stake_unit"] is None


def test_manual_decisions_and_project_dictionary_are_scoped(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, dictionary_for
    header = "路线代字,方向,起点,终点,检测年,路面类型,标准PCI"
    rows = ["G2,上,13,13.1,2024,沥青,87"]
    sheets = [inventory(tmp_path, rows, header, f"{i}.csv", str(i))[1] for i in range(4)]
    ids = [s["id"] for s in sheets]
    sheets = apply_edits(sheets, ids[1], {"locked": True})
    sheets = apply_edits(sheets, ids[2], {"stake_unit": "m"})
    edit = dict(mapping={"路线代字": "route_id"}, stake_unit="km")
    changed = apply_edits(sheets, ids[0], edit, batch=True)
    assert [s["stake_unit"] for s in changed] == ["km", None, "m", "km"]
    assert changed[-1]["mapping"]["路线代字"] == "route_id"
    assert "路线代字" not in sheets[0]["mapping"]
    manual = apply_edits(changed, ids[0], {"exclude_rows": [2], "locked": True})
    dictionary = dictionary_for(manual[:1])
    assert set(next(iter(dictionary.values()))) == {"mapping", "stake_unit"}
    _, similar = inventory(tmp_path, rows, header, "新.csv", "another", dictionary)
    assert similar["mapping"]["路线代字"] == "route_id" and similar["stake_unit"] == "km"
    assert not similar["exclude_rows"] and not similar["locked"]
    _, other = inventory(tmp_path, rows, header, "另.csv", "other")
    assert "路线代字" not in other["mapping"]


@pytest.mark.parametrize("edit", [
    {"mapping": {"不存在": "route_id"}}, {"mapping": {"方向": "lane_code"}},
    {"mapping": {"修补后PCI": "pci_standard_t", "标准PCI": ""}},
    {"mapping": {"预测PCI": "pci_standard_t"}}, {"mapping": {"PCI等级": "pci_standard_t"}},
    {"mapping": {"重算PCI": "pci_standard_t"}}, {"mapping": {"路面类型": ""}},
    {"mapping": {"方向": "bad"}}, {"mapping": {"路线": "pavement_type"}},
    {"year": 2023}, {"stake_unit": "km"}, {"selected": "yes"}, {"locked": 1},
    {"untrusted": True}, {"exclude_rows": [1]}, {"materials": {"2": " "}},
])
def test_reject_false_bindings(tmp_path, edit):
    from pavement_knowledge.agent_s03 import apply_edits
    _, sheet = inventory(tmp_path, [ROW + ",99,99,优,99"], HEADER + ",修补后PCI,预测PCI,PCI等级,重算PCI")
    with pytest.raises(ValueError):
        apply_edits([sheet], sheet["id"], edit)


def test_reject_unreadable_or_excess_columns_without_leaking_paths(tmp_path):
    from pavement_knowledge.agent_s03 import inspect_file
    path, sheet = inventory(tmp_path, [ROW + ",88"], HEADER + ",标准PCI")
    assert not sheet["selectable"] and "重复" in "".join(sheet["issues"])
    for bad in ("../file.csv", "invalid.xls", "invalid.xlsx"):
        with pytest.raises(ValueError) as err:
            inspect_file(path, "f", bad)
        assert str(tmp_path) not in str(err.value)
    with pytest.raises(ValueError, match="列|字段"):
        inventory(tmp_path, [ROW] * 30 + [ROW + ",多余"])
    with pytest.raises(ValueError) as err:
        inspect_file(tmp_path / "不存在.csv", "f", "表.csv")
    assert str(tmp_path) not in str(err.value)


def test_physical_csv_rows_and_non_measurements(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    rows = ['G1,上,1,0,100,2025,沥青,0,"跨\n行"', ""]
    for index, value in enumerate(["", "未检测", "未提供", "NaN", "100.01", "=2+3", "冲突"], 1):
        rows.append(f"G1,上,1,{index*100},{index*100+100},2025,沥青,{value},备注")
    path, sheet = inventory(tmp_path, rows, HEADER + ",备注")
    view = preview({"f1": path}, [sheet])
    facts = sorted(view["facts"], key=lambda f: f["start_m"])
    assert [f["state"] for f in facts] == [
        "observed", "blank", "not_tested", "not_provided", "invalid", "invalid", "formula", "conflict"]
    assert [f["pci"] for f in facts] == [0, None, None, None, None, None, None, None]
    assert [f["sources"][0]["cell"] for f in facts] == ["H2", "H5", "H6", "H7", "H8", "H9", "H10", "H11"]
    assert {i["row"] for i in view["issues"]} == set(range(5, 12))
    assert str(tmp_path) not in json.dumps(view, ensure_ascii=False, allow_nan=False)


def test_xlsx_units_formula_and_dates(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    header = ("管理段,路线,方向,车道,起桩(km),止桩(km),检测日期,路面类型,标准PCI,修补后PCI,"
              "RQI,养护标注年,施工日期,资料年份,资料可用时间").split(",")
    path, sheets = workbook(tmp_path, "乙.xlsx", [header], [
        ["甲", "G2", "上", 1, 10.001, 10.1, date(2024, 5, 6), "沥青混凝土", 82, 99, 90,
         2021, "2022-04-25", 2025, "2026-02-10"],
        [], ["甲", "G2", "上", 1, "K10+100", "K10+200", date(2024, 5, 6), "沥青", "=22+3", 88],
    ])
    view = preview({"乙": path}, sheets)
    fact, second = sorted(view["facts"], key=lambda f: f["start_m"])
    assert (fact["section"], fact["year"], fact["start_m"], fact["end_m"], fact["pci"]) == ("甲", 2024, 10001, 10100, 82)
    source = fact["sources"][0]
    assert source["column"] == "I" and source["cell"] == "I2" and source["raw_value"] == 82
    assert source["positions"]["start_m"] == {"cell": "E2", "raw_value": 10.001, "unit": "km"}
    assert source["times"] == dict(survey_date="2024-05-06", annotation_year=2021,
                                   construction_date="2022-04-25", document_year=2025, available_at="2026-02-10")
    assert source["metrics"]["rqi_t"]["value"] == 90
    assert source["references"]["修补后PCI"]["raw_value"] == 99
    assert second["start_m"] == 10100 and second["end_m"] == 10200
    assert second["sources"][0]["positions"]["start_m"]["unit"] == "K+m"
    assert second["state"] == "formula" and second["pci"] is None
    assert second["sources"][0]["cell"] == "I4"
    json.dumps(view, allow_nan=False)


def test_material_evidence_exclusions_and_late_invalid_rows(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    rows = [ROW] * 16 + [ROW.replace("沥青", kind) for kind in ("水泥混凝土", "", "未知", "非沥青")]
    rows += [ROW.replace("12000", "不明")]
    path, sheet = inventory(tmp_path, rows)
    view = preview({"f1": path}, [sheet])
    assert view["summary"]["unknown"] == 2 and view["summary"]["excluded"] == 2
    assert {i["row"] for i in view["issues"]} == {18, 19, 20, 21, 22}
    assert len(view["facts"][0]["sources"]) == 16
    with pytest.raises(ValueError, match="材质|沥青"):
        preview({"f1": path}, apply_edits([sheet], sheet["id"], {"materials": {"18": "错误覆盖"}}))
    sheets = apply_edits([sheet], sheet["id"], {"materials": {"19": "同桩设计表第5页"}, "exclude_rows": [20]})
    view = preview({"f1": path}, sheets)
    assert view["summary"]["excluded"] == 3 and view["summary"]["unknown"] == 0
    assert any(s.get("material_evidence") == "同桩设计表第5页" for s in view["facts"][0]["sources"])
    assert next(i for i in view["issues"] if i["row"] == 20)["sources"][0]["file"] == path.name


def test_disallow_prediction_and_adjusted_scores(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [
        ROW + ",原始,observed,90", ROW + ",修补后,observed,96", ROW + ",标准,model_prediction,98",
    ], HEADER + ",PCI口径,knowledge_kind,修补后PCI")
    view = preview({"f1": path}, [sheet])
    assert len(view["facts"]) == 1 and len(view["facts"][0]["sources"]) == 1
    assert {i["row"] for i in view["issues"]} == {3, 4}


def test_verify_immutable_source_and_original_binding(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + ",98"], HEADER + ",预测PCI")
    tampered = dict(sheet, mapping={**sheet["mapping"], "预测PCI": "pci_standard_t"})
    with pytest.raises(ValueError):
        preview({"f1": path}, [tampered])
    path.write_text(HEADER + "\n" + ROW.replace("88", "90") + "\n")
    with pytest.raises(ValueError, match="变化|摘要"):
        preview({"f1": path}, [sheet])


def test_append_conflict_resolution_and_idempotence(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    old, sheet = inventory(tmp_path, [ROW])
    base = preview({"f1": old}, [sheet])["facts"]
    original = json.dumps(base)
    new, other = inventory(tmp_path, [ROW.replace("88", "92"), ROW], name="新.csv", file_id="f2")
    added = preview({"f2": new}, [other], base)
    assert json.dumps(base) == original
    assert added["summary"]["conflicts"] == 1 and added["summary"]["duplicates"] == 1
    fact, = added["facts"]
    assert fact["pci"] is None and fact["state"] == "conflict" and len(fact["sources"]) == 3
    issue, = added["issues"]
    assert issue["fact_id"] == fact["id"] and {s["value"] for s in issue["sources"]} == {88, 92}
    assert added["summary"]["affected_rows"] == 3
    preferred = next(s for s in issue["sources"] if s["value"] == 92)
    sheets = apply_edits([other], other["id"], {"resolutions": {fact["id"]: preferred["id"]}})
    resolved = preview({"f2": new}, sheets, base)
    assert resolved["summary"]["conflicts"] == 0 and resolved["summary"]["added"] == 0
    assert resolved["facts"][0]["pci"] == 92 and len(resolved["facts"][0]["sources"]) == 3
    replay = preview({"new": new}, [inventory(tmp_path, [ROW.replace("88", "92"), ROW],
                     name="相同.csv", file_id="new")[1]], resolved["facts"])
    assert replay["facts"] == resolved["facts"] and replay["summary"]["added"] == 0
    assert replay["summary"]["duplicates"] == 2
    bad = apply_edits([other], other["id"], {"resolutions": {fact["id"]: "a" * 64}})
    with pytest.raises(ValueError, match="采信"):
        preview({"f2": new}, bad, base)


def test_union_coverage_comparison_by_exact_extent_direction_lane_and_section(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    rows = [
        "甲,G1,上,,0,200,2023,沥青,70", "甲,G1,上,1,0,100,2023,沥青,80",
        "甲,G1,上,1,50,150,2023,沥青,80", "甲,G1,上,2,0,100,2023,沥青,90",
        "甲,G1,下,1,0,100,2023,沥青,90", "乙,G1,上,1,0,100,2023,沥青,90",
        "甲,G2,上,1,0,100,2023,沥青,90", "甲,G2,上,1,100,200,2023,沥青,未检测",
    ]
    all_years = rows + [r.replace("2023", "2024") for r in rows]
    all_years += [r.replace("2023", "2025").replace(",G2,", ",G3,") for r in rows]
    path, sheet = inventory(tmp_path, all_years, "管理段," + HEADER)
    view = preview({"f1": path}, [sheet])
    summary = view["summary"]
    assert len(view["facts"]) == 24 and summary["years"] == [2023, 2024, 2025]
    assert summary["comparable_years"] == [[2023, 2024]]
    assert [item["effective_m"] for item in summary["coverage"]] == [600, 600, 600]
    assert summary["effective_m"] == 1800 and summary["coverage_basis"]
    assert summary["corrections"] and summary["affected_rows"] == 3


def test_same_year_different_surveys_and_versions_are_distinct(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [
        ROW + ",2025-01-01,甲", ROW.replace("88", "91") + ",2025-02-01,甲",
        ROW + ",2025-01-01,乙", ROW + ",2024-11-01,甲",
    ], HEADER + ",检测日期,评分版本")
    view = preview({"f1": path}, [sheet])
    assert len(view["facts"]) == 3 and view["summary"]["effective_m"] == 100
    assert view["issues"][0]["code"] == "period" and view["issues"][0]["row"] == 5


def test_missing_measurement_does_not_erase_zero(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW.replace("88", ""), ROW.replace("88", "0")])
    view = preview({"f1": path}, [sheet])
    assert view["facts"][0]["state"] == "observed" and view["facts"][0]["pci"] == 0
    assert [s["state"] for s in view["facts"][0]["sources"]] == ["blank", "observed"]
    assert view["summary"]["conflicts"] == view["summary"]["duplicates"] == 0


@pytest.mark.parametrize("metric", ["破损评分", "损坏状况指数", "自定义分值"])
def test_review_unknown_measurement_in_positioned_register(tmp_path, metric):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    header = f"路线,行别,车道,起点桩号,终点桩号,检测年,面层,{metric}"
    path, sheet = inventory(tmp_path, ["G1,上,1,K12+000,K12+100,2025,沥青,89"], header)
    assert sheet["selectable"] and not sheet["selected"]
    assert sheet["mapping"]["面层"] == "pavement_type" and sheet["mapping"]["行别"] == "direction_code"
    assert "单位" not in "".join(sheet["issues"])
    changed = apply_edits([sheet], sheet["id"], {"selected": True, "mapping": {metric: "pci_standard_t"}})
    fact, = preview({"f1": path}, changed)["facts"]
    assert fact["pci"] == 89 and fact["direction"] == "上"
    assert fact["sources"][0]["positions"]["start_m"]["unit"] == "K+m"


def test_reject_generic_binding_for_non_scores_and_mapped_material_override(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits
    header = "路线,方向,车道,起点(m),终点(m),检测年,面层,修补后得分,路况分级,车道数,预测值,数据类型"
    _, sheet = inventory(tmp_path, ["G1,上,1,0,100,2025,水泥,90,1,2,92,预测"], header)
    for col in ("修补后得分", "路况分级", "车道数", "预测值", "数据类型"):
        with pytest.raises(ValueError):
            apply_edits([sheet], sheet["id"], {"mapping": {col: "pci_standard_t"}})
    with pytest.raises(ValueError):
        apply_edits([sheet], sheet["id"], {"mapping": {"面层": ""}})


def test_km_unit_column_and_conflicts(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, ["G1,上,1,12,12.1,2025,沥青,81,公里"],
                            HEADER.replace("(m)", "") + ",桩号单位")
    assert sheet["range_m"] == [12000, 12100]
    fact, = preview({"f1": path}, [sheet])["facts"]
    assert fact["start_m"] == 12000
    path, sheet = inventory(tmp_path, [ROW + ",公里"], HEADER + ",桩号单位")
    view = preview({"f1": path}, [sheet])
    assert not view["facts"] and view["issues"][0]["row"] == 2


def test_duplicate_mapping_and_multiline_title(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    _, sheet = inventory(tmp_path, [ROW + ",89"], HEADER + ",PCI")
    assert not sheet["selected"] and "同一字段" in "".join(sheet["issues"])
    with pytest.raises(ValueError):
        apply_edits([sheet], sheet["id"], {"mapping": {"标准PCI": "pci_standard_t", "PCI": "pci_standard_t"}})
    path, sheets = workbook(tmp_path, "丙.xlsx", [["年度路面检测明细"], HEADER.split(",")], [ROW.split(",")])
    assert sheets[0]["header_rows"] == 2 and sheets[0]["selected"]
    fact, = preview({"丙": path}, sheets)["facts"]
    assert fact["sources"][0]["cell"] == "H3"


def test_reference_file_and_late_data_cannot_disappear(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    _, sheet = inventory(tmp_path, ["G1,2025,42"], "路线,年份,日均交通量")
    assert sheet["role"] == "traffic" and sheet["rows"] == 1 and not sheet["selectable"]
    path, sheets = workbook(tmp_path, "丁.xlsx", [HEADER.split(",")], [[]] * 15 + [ROW.split(",")])
    assert sheets[0]["rows"] == 1
    fact, = preview({"丁": path}, sheets)["facts"]
    assert fact["sources"][0]["cell"] == "H17"


def test_disabled_sheet_cannot_hide_oversized_grid(tmp_path):
    from pavement_knowledge.agent_s03 import inspect_file
    path = tmp_path / "大表.xlsx"
    book = Workbook()
    book.active.append(["表头"])
    book.active.cell(row=2, column=513, value="单元格")
    book.save(path)
    book.close()
    with pytest.raises(ValueError, match="512"):
        inspect_file(path, "f", path.name)


def test_reserved_status_and_table_purpose_protect_measurements(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + ",未检测", ROW + ",预测"], HEADER + ",记录状态")
    view = preview({"f1": path}, [sheet])
    assert not any(f["state"] == "observed" for f in view["facts"])
    _, predicted = inventory(tmp_path, [ROW], name="预测结果.csv")
    assert not predicted["selectable"]
    _, wide = inventory(tmp_path, [ROW + ",72"], HEADER + ",2024年标准PCI")
    assert not wide["selected"] and any("宽表" in note for note in wide["issues"])


def test_dictionary_does_not_grant_score_binding_on_different_type(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, dictionary_for
    header = HEADER.replace("标准PCI", "自定义分值")
    _, sheet = inventory(tmp_path, [ROW], header)
    mapped = apply_edits([sheet], sheet["id"], {"mapping": {"自定义分值": "pci_standard_t"}})
    _, new = inventory(tmp_path, [ROW.replace("88", "优")], header, "新表.csv", "f2", dictionary_for(mapped))
    assert not new["selected"] and "自定义分值" not in new["mapping"]
    assert "字典" in "".join(new["issues"])


def test_existing_conflict_keeps_correction_and_resolution_when_appending(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    old, sheet = inventory(tmp_path, [ROW, ROW.replace("88", "80")])
    base = preview({"f1": old}, [sheet])
    issue = base["issues"][0]
    repeat = preview({"f1": old}, [sheet], base["facts"])
    assert repeat["issues"] == base["issues"]
    chosen = apply_edits([sheet], sheet["id"], {"resolutions": {issue["fact_id"]: issue["sources"][0]["id"]}})
    resolved = preview({"f1": old}, chosen)
    new, other = inventory(tmp_path, [ROW], name="第二.csv", file_id="f2")
    updated = preview({"f2": new}, [other], resolved["facts"])
    assert updated["facts"][0]["pci"] == 88 and updated["summary"]["conflicts"] == 0


def test_summaries_and_aggregate_tokens_are_not_lane_ids(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW, ROW.replace(",1,", ",全车道,"), ROW.replace("G1", "合计")])
    view = preview({"f1": path}, [sheet])
    assert len(view["facts"]) == 2 and view["summary"]["effective_m"] == 100
    assert any(f["granularity"] == "direction" for f in view["facts"])
    assert view["issues"][0]["row"] == 4


def test_decision_counts_and_redacted_non_asphalt(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    stable = ROW.replace("G1", "G2")
    path, sheet = inventory(tmp_path, [ROW, ROW.replace("88", "91"), stable, stable,
                                      ROW.replace("沥青", "未知"), ROW.replace("沥青,88", "水泥,63.1234")])
    trial = preview({"f1": path}, [sheet])
    summary = trial["summary"]
    assert [summary[k] for k in ("observed_added", "source_only", "pending_rows", "excluded")] == [1, 1, 3, 1]
    assert summary["conflicts"] == 1 and summary["conflict_rows"] == 2
    assert "63.1234" not in json.dumps(trial)
    conflict = next(i for i in trial["issues"] if i["code"] == "conflict")
    selected = apply_edits([sheet], sheet["id"], {
        "resolutions": {conflict["fact_id"]: conflict["sources"][0]["id"]}})
    final = preview({"f1": path}, selected)
    assert [final["summary"][k] for k in ("observed_added", "source_only", "pending_rows", "excluded")] == [2, 2, 1, 1]
    repeat = preview({"f1": path}, selected, final["facts"])
    assert repeat["summary"]["observed_added"] == 0 and repeat["summary"]["source_only"] == 0


@pytest.mark.parametrize("name", ["预测结果.xlsx", "修补后评分.xlsx", "重算PCI.xlsx"])
def test_original_filename_cannot_be_overruled_by_generic_tab(tmp_path, name):
    from pavement_knowledge.agent_s03 import apply_edits
    _, sheets = workbook(tmp_path, name, [HEADER.split(",")], [ROW.split(",")])
    assert not sheets[0]["selectable"]
    with pytest.raises(ValueError):
        apply_edits(sheets, sheets[0]["id"], {"selected": True})


@pytest.mark.parametrize(("column", "value"), [("评分版本", "修补后"), ("评分版本", "预测"),
                                                ("口径", "重算"), ("评分版本", "重算2024")])
def test_row_level_nonstandard_score_basis_is_never_observed(tmp_path, column, value):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + "," + value, ROW + ",标准"], HEADER + "," + column)
    view = preview({"f1": path}, [sheet])
    assert [(issue["code"], issue["row"]) for issue in view["issues"]] == [("basis", 2)]
    assert [s["row"] for f in view["facts"] for s in f["sources"]] == [3]


@pytest.mark.parametrize("code", ["SRI", "PBI", "PWI", "IRI", "DR", "RD"])
def test_manual_pci_cannot_replace_a_different_named_measurement(tmp_path, code):
    from pavement_knowledge.agent_s03 import apply_edits
    col = code + "自编得分"
    _, sheet = inventory(tmp_path, [ROW + ",87"], HEADER + "," + col)
    with pytest.raises(ValueError):
        apply_edits([sheet], sheet["id"], {"mapping": {"标准PCI": "", col: "pci_standard_t"}})


def test_equivalent_survey_date_spelling_is_one_conflict(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + ",2025/01/01", ROW.replace("88", "87") + ",2025-01-01"],
                            HEADER + ",检测日期")
    view = preview({"f1": path}, [sheet])
    fact, = view["facts"]
    assert fact["state"] == "conflict" and fact["survey_date"] == "2025-01-01"
    assert [s["times"]["survey_date"] for s in fact["sources"]] == ["2025/01/01", "2025-01-01"]


def test_replayed_cell_cannot_silently_change_its_fact_or_transformation(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    path, sheet = inventory(tmp_path, [ROW.replace(",2025", "")], HEADER.replace(",检测年", ""))
    first = apply_edits([sheet], sheet["id"], {"year": 2024})
    old = preview({"f1": path}, first)["facts"]
    later = apply_edits([sheet], sheet["id"], {"year": 2025})
    with pytest.raises(ValueError, match="原格"):
        preview({"f1": path}, later, old)
    old[0]["sources"][0]["value"] = 90
    with pytest.raises(ValueError, match="原格"):
        preview({"f1": path}, first, old)


def test_dictionary_merges_independent_decisions_and_marks_conflicts(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, dictionary_for
    header = "路线代字,方向,车道,起点,终点,检测年,路面类型,标准PCI"
    sheets = [inventory(tmp_path, [ROW], header, f"{i}.csv", str(i))[1] for i in range(3)]
    ids = [s["id"] for s in sheets]
    changed = apply_edits(sheets, ids[0], {"mapping": {"路线代字": "route_id"}})
    changed = apply_edits(changed, ids[1], {"stake_unit": "m"})
    merged = dictionary_for(changed)
    assert merged == dictionary_for(changed[::-1])
    assert merged[sheets[0]["signature"]] == {"mapping": {"路线代字": "route_id"}, "stake_unit": "m"}
    conflict = apply_edits(changed, ids[2], {"stake_unit": "km"})
    conflict_dict = dictionary_for(conflict)
    assert conflict_dict == dictionary_for(conflict[::-1])
    _, other = inventory(tmp_path, [ROW], header, "新.csv", "new", conflict_dict)
    assert other["mapping"]["路线代字"] == "route_id" and other["stake_unit"] is None
    assert "字典" in "".join(other["issues"]) and "冲突" in "".join(other["issues"])
    disputed = apply_edits(changed, ids[2], {"mapping": {"路线代字": "raw_section"}})
    _, other = inventory(tmp_path, [ROW], header, "新.csv", "new", dictionary_for(disputed))
    assert "路线代字" not in other["mapping"] and other["stake_unit"] == "m"


@pytest.mark.parametrize("field,other", [("项目ID", "P2"), ("project_id", ""), ("项目标识", "=A1")])
def test_project_identity_conflicts_are_isolated_from_unrelated_sheets(tmp_path, field, other):
    from pavement_knowledge.agent_s03 import preview
    p, ambiguous = inventory(tmp_path, [ROW + ",P1", ROW + "," + other], HEADER + "," + field)
    q, plain = inventory(tmp_path, [ROW.replace("G1", "G2")], name="无标识.csv", file_id="q")
    view = preview({"f1": p, "q": q}, [ambiguous, plain])
    assert [f["route"] for f in view["facts"]] == ["G2"]
    assert [(i["code"], i["row"]) for i in view["issues"]] == [("project_identity", 2), ("project_identity", 3)]


def test_cross_file_and_existing_project_identity_consistency(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    p, first = inventory(tmp_path, [ROW + ",P1,付款1"], HEADER + ",项目标识,项目编号")
    q, second = inventory(tmp_path, [ROW + ",P2,付款2"], HEADER + ",project_id,项目编号", "另.csv", "q")
    r, third = inventory(tmp_path, [ROW + ",P1,付款3"], HEADER + ",项目ID,项目编号", "同.csv", "r")
    files = {"f1": p, "q": q, "r": r}
    ambiguous = preview(files, [first, second])
    assert not ambiguous["facts"] and len(ambiguous["issues"]) == 2
    base = preview(files, [first, third])
    assert len(base["facts"]) == 1 and len(base["facts"][0]["sources"]) == 2
    appended = preview(files, [second], base["facts"])
    assert appended["facts"] == base["facts"] and appended["issues"][0]["code"] == "project_identity"
    assert appended["summary"]["duplicates"] == 0


@pytest.mark.parametrize(("flag", "expected"), [("未检测", "not_tested"), ("未提供", "not_provided")])
def test_explicit_record_status_explains_unusable_numbers(tmp_path, flag, expected):
    from pavement_knowledge.agent_s03 import preview
    p, sheet = inventory(tmp_path, [ROW + "," + flag], HEADER + ",记录状态")
    view = preview({"f1": p}, [sheet])
    assert view["issues"][0]["code"] == expected and view["summary"]["observed_added"] == 0
    assert all(f["pci"] is None for f in view["facts"])


def test_workbook_collection_name_does_not_hide_independent_tab_roles(tmp_path):
    _, sheets = workbook(tmp_path, "检测资料汇总.xlsx", [HEADER.split(",")], [ROW.split(",")], extras=True)
    assert sheets[0]["selected"] and not any(s["selected"] for s in sheets[1:])


@pytest.mark.parametrize("header", ["项目（ID）", "项目ID：", "project.id"])
def test_punctuated_project_headers_preserve_identity_checks(tmp_path, header):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + ",P1", ROW + ",P2"], HEADER + "," + header)
    view = preview({"f1": path}, [sheet])
    assert not view["facts"] and [i["code"] for i in view["issues"]] == ["project_identity"] * 2


@pytest.mark.parametrize("second", ["P2", "", "=A1"])
def test_punctuated_alias_columns_do_not_overwrite_each_other(tmp_path, second):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + ",P1," + second], HEADER + ",项目（ID）,项目ID：")
    view = preview({"f1": path}, [sheet])
    assert not view["facts"] and view["issues"][0]["code"] == "project_identity"
    if second == "=A1":
        assert "公式" in view["issues"][0]["message"]


def test_equal_punctuated_aliases_propagate_to_existing_project_checks(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + ",P1,P1"], HEADER + ",项目（ID）,project.id")
    fact, = preview({"f1": path}, [sheet])["facts"]
    assert fact["sources"][0]["project_identity"] == "P1"


@pytest.mark.parametrize("name", ["PCI评分版本", "PCI 评分版本", "评分_版本"])
def test_score_version_alias_keeps_distinct_facts(tmp_path, name):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW + ",甲", ROW.replace("88", "87") + ",乙"], HEADER + "," + name)
    view = preview({"f1": path}, [sheet])
    assert {(f["score_version"], f["pci"]) for f in view["facts"]} == {("甲", 88), ("乙", 87)}
    assert not view["issues"]


def test_score_version_aliases_must_agree_and_preserve_basis_guards(tmp_path):
    from pavement_knowledge.agent_s03 import preview
    rows = [ROW + suffix for suffix in [",甲,乙", ",甲,甲", ",,乙", ",预测,", ",,修补后", ",甲,=A1"]]
    path, sheet = inventory(tmp_path, rows, HEADER + ",评分_版本,PCI 评分版本")
    view = preview({"f1": path}, [sheet])
    assert [(f["score_version"], len(f["sources"])) for f in view["facts"]] == [("甲", 1), ("乙", 1)]
    assert [(i["row"], i["code"]) for i in view["issues"]] == [
        (2, "basis"), (5, "basis"), (6, "basis"), (7, "basis")]


def test_local_profiles_count_all_rows_but_sample_only_original_asphalt(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, dictionary_for
    header = HEADER + ",破损评分,联系人电话,私有备注,机密代号,管理段"
    rows = [
        ROW.replace("沥青", "水泥").replace("G1", "C7") + ",98,13900000001,私人记录,123456,原水泥段",
        ROW.replace("沥青", "未知").replace("G1", "C8") + ",97,13900000002,保密备注,123457,未核路段",
        "", ROW.replace("88", " ") + ",,13900000003,内部备注,123458," + "长文本" * 100,
        ROW.replace("88", "0") + ",82.25,13900000004,私人记录,123459,甲段",
    ] + [ROW + ",,13900000005,,,"] * 16
    _, sheet = inventory(tmp_path, rows, header)
    profiles = sheet["profiles"]
    assert profiles["标准PCI"] == {"nonempty": 19, "example": {"cell": "H6", "raw_value": "0"}}
    assert profiles["破损评分"] == {"nonempty": 3, "example": {"cell": "I6", "raw_value": "82.25"}}
    assert profiles["管理段"]["example"] == {"cell": "M6", "raw_value": "甲段"}
    assert profiles["路线"]["example"]["raw_value"] == "G1"
    assert all("example" not in profiles[k] for k in ("联系人电话", "私有备注", "机密代号"))
    assert not any(token in str(profiles) for token in ("长文本", "原水泥段", "未核路段", "139000000"))
    edited = apply_edits([sheet], sheet["id"], {"mapping": {"标准PCI": "", "破损评分": "pci_standard_t"}})
    assert "82.25" not in str(dictionary_for(edited))


def test_xlsx_profiles_preserve_coordinates_zero_and_hide_non_survey_tabs(tmp_path):
    header = HEADER.split(",") + ["检测日期"]
    _, sheets = workbook(tmp_path, "样表.xlsx", [["年度检测明细"], header], [
        [], ["G1", "上行", 1, 12000, 12100, 2025, "沥青混凝土", 0, date(2025, 2, 1)],
    ], extras=True)
    assert sheets[0]["profiles"]["标准PCI"] == {"nonempty": 1, "example": {"cell": "H4", "raw_value": 0}}
    assert sheets[0]["profiles"]["检测日期"]["example"]["raw_value"] == "2025-02-01"
    assert all(not sheet.get("profiles") for sheet in sheets[1:])
    json.dumps(sheets, allow_nan=False)


def test_profiles_require_unambiguous_surface_and_bounded_safe_cells(tmp_path):
    _, missing = inventory(tmp_path, [ROW.replace(",沥青", "")], HEADER.replace(",路面类型", ""))
    assert all("example" not in entry for entry in missing["profiles"].values())
    _, ambiguous = inventory(tmp_path, [ROW + ",水泥"], HEADER + ",面层")
    assert all("example" not in entry for entry in ambiguous["profiles"].values())
    _, sheet = inventory(tmp_path, [ROW.replace("G1", "13900000001").replace("88", "=20+1")])
    assert sheet["profiles"]["标准PCI"] == {"nonempty": 1}
    assert sheet["profiles"]["路线"] == {"nonempty": 1}


def test_numeric_personal_identifiers_are_not_survey_examples(tmp_path):
    _, sheet = inventory(tmp_path, [ROW + ",112233,1990,66554"], HEADER + ",检测人编号,出生年份,检测员编号")
    for column in ("检测人编号", "出生年份", "检测员编号"):
        assert sheet["profiles"][column] == {"nonempty": 1}


@pytest.mark.parametrize("column", [
    "员工绩效评分", "个人信用评分", "检测员考核得分", "自定义分值", "满意度指数",
    "员工破损评分", "损坏状况指数备注", "个人检测年份", "个人里程",
])
def test_unverified_candidate_headers_show_counts_only(tmp_path, column):
    _, sheet = inventory(tmp_path, [ROW + ",81", ROW + ",", ROW + ",0"], HEADER + "," + column)
    assert sheet["profiles"][column] == {"nonempty": 2}


def test_candidate_examples_require_exact_normalized_road_header_and_matching_type(tmp_path):
    header = HEADER + ",破损_评分,损坏 状况指数,路面破损评分,路况调查年份,起始里程,路面检测年份"
    _, sheet = inventory(tmp_path, [ROW + ",0,83.1,2025,95,K12+010,2024"], header)
    profiles = sheet["profiles"]
    assert profiles["破损_评分"] == {"nonempty": 1, "example": {"cell": "I2", "raw_value": "0"}}
    assert profiles["损坏 状况指数"] == {"nonempty": 1, "example": {"cell": "J2", "raw_value": "83.1"}}
    assert profiles["路面破损评分"] == {"nonempty": 1}
    assert profiles["路况调查年份"] == {"nonempty": 1}
    assert profiles["起始里程"] == {"nonempty": 1, "example": {"cell": "M2", "raw_value": "K12+010"}}
    assert profiles["路面检测年份"] == {"nonempty": 1, "example": {"cell": "N2", "raw_value": "2024"}}


@pytest.mark.parametrize("column", [
    "路线", "管理段", "方向", "车道", "起点(m)", "终点(m)", "检测批次", "检测年", "检测日期",
    "路面类型", "养护标注年份", "施工日期", "资料年份", "资料实际可用时间",
])
def test_original_identity_survives_edit_batch_dictionary_and_preflight(tmp_path, column):
    from pavement_knowledge.agent_s03 import apply_edits, dictionary_for, preview
    header = HEADER + ",管理段,检测批次,检测日期,养护标注年份,施工日期,资料年份,资料实际可用时间"
    rows = [ROW + f",{section},A,2025-06-01,2024,2024-02-01,2025,2025-09-02" for section in ("甲", "乙")]
    path, sheet = inventory(tmp_path, rows, header)
    _, other = inventory(tmp_path, rows, header, "同结构.csv", "f2")
    field = sheet["original_mapping"][column]
    for batch in (False, True):
        with pytest.raises(ValueError):
            apply_edits([sheet, other], sheet["id"], {"mapping": {column: ""}}, batch=batch)
    bad = {sheet["signature"]: {"mapping": {column: ""}}}
    _, inherited = inventory(tmp_path, rows, header, "字典.csv", "f3", bad)
    assert inherited["mapping"][column] == field
    assert not dictionary_for([sheet | {"manual_mapping": {column: ""}}])
    forged = sheet | {"mapping": {k: v for k, v in sheet["mapping"].items() if k != column},
                      "original_mapping": {}}
    with pytest.raises(ValueError):
        preview({"f1": path}, [forged])
    view = preview({"f1": path}, [sheet])
    assert len(view["facts"]) == 2 and view["summary"]["effective_m"] == 200
    assert {f["sources"][0]["raw_location"]["raw_section"] for f in view["facts"]} == {"甲", "乙"}


def test_candidate_cannot_replace_identified_lane_but_score_can_be_corrected(tmp_path):
    from pavement_knowledge.agent_s03 import apply_edits, preview
    path, sheet = inventory(tmp_path, [ROW + ",2,75"], HEADER + ",编号代字,破损评分")
    for mapping in ({"车道": "", "编号代字": "lane_code"}, {"编号代字": "lane_code"}):
        with pytest.raises(ValueError):
            apply_edits([sheet], sheet["id"], {"mapping": mapping})
    fixed = apply_edits([sheet], sheet["id"], {"mapping": {"标准PCI": "", "破损评分": "pci_standard_t"}})
    fact, = preview({"f1": path}, fixed)["facts"]
    assert fact["lane"] == "1" and fact["pci"] == 75


@pytest.mark.parametrize("value,code", [("", "blank"), ("未检测", "not_tested"), ("未提供", "not_provided")])
def test_missing_rqi_does_not_report_pci(tmp_path, value, code):
    from pavement_knowledge.agent_s03 import preview
    path, sheet = inventory(tmp_path, [ROW.replace(",88", "," + value)], HEADER.replace("标准PCI", "RQI"))
    view = preview({"f1": path}, [sheet])
    problem, = view["issues"]
    assert problem["code"] == code and problem["sources"][0]["field"] == "rqi_t"
    assert "PCI" not in problem["message"] and problem["message"] in view["summary"]["corrections"]
