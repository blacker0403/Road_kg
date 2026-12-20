"""Synthetic dossier receipts. No project data, execution endpoint or remote model."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.dossiers import analyze_dossiers


def row(i=1, **extra):
    return {"行号": f"摘{i}", "年份": 2032, "路线": "S999", "管理段": "测试段", "方向": "下行",
            "车道": "C", "起点m": (i-1)*100, "终点m": i*100, "长度m": 100, "路面": "水泥", "构造物": "路基",
            "PQI": 91, "PCI": 0, "RQI": 83.5, **extra}


def run(text, *followups, data=None, doc=""):
    rows = [row(), row(2)] if data is None else data
    original = deepcopy(rows)
    result = analyze_dossiers(text, rows, followups=followups, instructions=doc)
    assert original == rows
    assert "S999" not in json.dumps(result["evidence"], ensure_ascii=False)
    json.dumps(result, allow_nan=False)
    return result


def test_only_role_specific_fields_are_comparable():
    q = "核对变更申请与评定台账路面类型及构造物是否一致。"
    original = "行号|路面|构造物\n摘1|水泥|路基"
    assert all(r["核对状态"] == "待核" for r in run(q, doc=original)["rows"])
    doc = "行号|申请路面类型|申请构造物类型\n摘1|水泥|桥梁\n摘2|水泥|路基"
    result = run(q, doc=doc)
    a, b = result["rows"]
    assert a["路面对照"] == b["构造物对照"] == "一致"
    assert a["构造物对照"] == "不一致" and a["随件合并行号"] == 2
    assert result["evidence"]["comparisons"] == 2


@pytest.mark.parametrize("body,issue", [
    ("行号|车道|申请路面类型\n摘1|A|水泥", "冲突"),
    ("行号|年份|申请路面类型\n摘1|2010|水泥", "冲突"),
    ("行号|申请路面类型\n摘1|水泥\n摘1|水泥", "多条"),
])
def test_ambiguous_link_is_never_used(body, issue):
    item = run("核对申请表与评定台账", doc=body)["rows"][0]
    assert issue in item["核对状态"] and item["申请路面类型"] is None


def test_patrol_zeros_and_blanks_are_distinct():
    data = [row(巡查病害标记=1, 评定病害标记=0), row(2, 巡查病害标记=1, PQI="空白"), row(3, 巡查病害标记="无", 评定病害标记="有")]
    result = run("巡查病害与评定成果比对", data=data)
    assert [r["核对状态"] for r in result["rows"]] == ["巡查有、评定无", "待核", "巡查无、评定有"]
    assert result["rows"][1]["PQI"] == "空白"
    assert "巡查有、评定无1条" in result["summary"]


def test_field_position_needs_original_distress_and_real_counterpart():
    q = "仅摘录网裂发生方向及位置，与现场复核表核对。"
    report = run(q, data=[row(方向="全幅", 横缝原列=3), row(2, 网裂原列=0), row(3, 网裂原列=6)],
                 doc="行号|现场病害类型|现场方向|现场起点m|现场终点m\n摘3|网裂|下行|200|300")
    assert [r["核对状态"] for r in report["rows"]] == ["非确认发生段", "非确认发生段", "一致"]
    assert report["rows"][0]["方向"] == "全幅"
    assert report["rows"][1]["发生依据"] == "原列为零"


def test_archived_versions_and_storage_are_independent_of_detection_granularity():
    result = run("核实档案版本和存储粒度", data=[row(档案编号="009", 归档版本="V4", 应有版本="V12", 归档粒度="整幅"), row(2)])
    statuses = [r["核对状态"] for r in result["rows"]]
    assert statuses[0].startswith("整幅归档") and "较低" in statuses[2]
    assert statuses[1] == statuses[3] == "待核"
    assert result["rows"][1]["摘录粒度"] == "方向及车道可追溯"
    assert all("资料室" in r["建议核实岗位"] for r in result["rows"])


def test_receipt_is_unsigned_and_missing_scores_are_not_zero_filled():
    r = run("核对登记单年度、桩号、方向、长度、PQI、PCI和RQI。给登记编号及接收日期并转档。",
            data=[row(), row(2, PQI="-", 长度m=80, RQI=121)])
    good, bad = r["rows"]
    assert good["缺项或异常"] == "无" and good["PCI"] == 0
    assert all(k in bad["缺项或异常"] for k in ("PQI", "RQI", "桩号与长度"))
    assert good["接收日期"] is good["登记编号"] is None
    assert not r["complete"] and "未转档" in good["办理状态"]


def test_source_classification_explicit_update_does_not_modify_original_or_assume_coverage():
    q = "来源分类拟稿，施工自检和监督抽检如何影响频次？"
    update = "补充说明，其中行号1和行号2的出具单位标识实际为施工单位自检。"
    data = [row(), row(2), row(3, 出具单位标识="监督抽检"), row(4)]
    report = run(q, update, data=data)
    assert [r["来源分类"] for r in report["rows"]] == ["施工自检", "施工自检", "监督抽检", "待核"]
    assert report["rows"][0]["出具单位标识"] is None and "用户补充" in report["rows"][0]["归类依据"]
    assert "覆盖1条" in report["summary"] and "则为2条" in report["summary"]
    for turns in [("假设行号1至2来源为监督抽检。",), (update, "撤销上次补充。"), ("行号1至9来源为监督抽检。",)]:
        assert run(q, *turns, data=data)["rows"][0]["来源分类"] == "待核"


def test_explicit_origin_conflict_is_preserved():
    result = run("检查出具单位标识", "行号1来源为监督抽检。", data=[row(出具单位标识="施工自检")])
    item = result["rows"][0]
    assert item["来源分类"] == "存疑"
    assert item["出具单位标识"] == "施工自检" and item["用户更正"] == "监督抽检"


def test_missing_acceptance_documents_are_not_negative_evidence():
    r = run("已完成和新增的验收依据齐全吗？", "齐全归已完成，不齐全归新增。",
            data=[row(), row(2, 验收依据状态="不齐全", 前版状态="拟建", 后版状态="调整")])
    a, b = r["rows"]
    assert a["委托口径试分"] == a["原表完成状态"] == "待核"
    assert b["委托口径试分"] == "新增" and b["原表完成状态"] == "待核"
    assert b["版本状态对照"] == "不一致" and "变更原因" in b["待补字段"]


def test_cross_cycle_is_not_inferred_from_neighboring_spans():
    report = run("核对跨周期维修记录，查重复立项和遗漏治理。", data=[
        row(), row(2, 上期周期="第一期", 本期周期="第二期", 上期维修分项="坑槽", 本期维修分项="坑槽")])
    assert [r["核对状态"] for r in report["rows"]] == ["相邻周期待核", "同项再现，查重复或复发"]


def test_material_does_not_activate_task_and_followup_can_narrow_it():
    assert not run("只摘录PCI", doc="请核对归档版本。")["applicable"]
    assert not run("核对归档版本", "只摘录PCI。")["applicable"]
    assert not run("查归档版本", data=[])["applicable"]
