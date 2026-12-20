"""Synthetic station intervals only."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.spatial_gaps import analyze_spatial_gaps as audit


def segment(a, b, score=80, **extra):
    return dict({"年份": 2019, "路线": "X", "地区": "甲区", "管理段": "西段", "车道": "一",
                 "方向": "下行", "路面": "沥青", "构造物": "路基", "行号": f"R{a}",
                 "起点m": a, "终点m": b, "长度m": b-a, "PCI": score}, **extra)


def observations(**changes):
    return [segment(120,200,90,**changes), segment(0,40,0), segment(40,120,"—")]


def items(report, kind):
    return [r for r in report["rows"] if r["核查项"]==kind]


def test_nested_and_triple_overlap_are_measured_once():
    rows = [segment(10,40), segment(0,80), segment(20,30), segment(70,100), segment(120,160)]
    report = audit("按桩号核对重叠和断档", rows)
    summary, = items(report, "覆盖并集")
    assert (summary["并集米"],summary["重叠米"],summary["内部空档米"]) == (140,40,20)
    assert summary["重叠记录数"]==4
    assert sum(r["重叠米"] for r in items(report,"覆盖重叠"))==40
    gap, = items(report,"内部空档")
    assert (gap["左行号"],gap["右行号"])==("R70","R120")
    assert "不证明漏检" in report["summary"]


def test_irregular_centers_real_zero_and_no_mutation():
    rows = observations()
    before = deepcopy(rows)
    result = audit("对缺测路段PCI作插补敏感性分析",rows)
    r, = items(result,"分项缺值")
    assert (r["左中桩m"],r["中桩m"],r["右中桩m"]) == (20,80,160)
    assert r["左值"]==0 and r["情景估值"]==pytest.approx(90*60/140)
    assert r["原始状态"]=="短横线" and "非实测" in r["性质"]
    assert "PCI" not in r and rows==before and not result["complete"]
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("change", [
    {"方向":"上行"},{"年份":2020},{"地区":"乙区"},{"车道":"二"},{"管理段":"东段"},
    {"路线":"Y"},{"路面":"水泥"},{"技术等级":"一级"},{"构造物":"桥梁"},
    {"PCI口径":"新口径"},{"检测方法":"其他"},{"长度m":15},{"起点m":125},
    {"起点m":115},{"PCI单位":"米"},{"养护记录":"施工时间不明"},
])
def test_neighbors_cannot_cross_boundaries(change):
    result = audit("核对空间断档并插补PCI",observations(**change))
    assert items(result,"分项缺值")
    assert not any("情景估值" in r for r in result["rows"])


def test_requests_undo_and_explicit_cancellation():
    rows = observations()
    q = "评估PCI缺测的相邻段类比可信度"
    assert "情景估值" not in str(audit(q,rows))
    assert "情景估值" in str(audit(q,rows,followups=["再做插补"]))
    assert audit(q,rows,followups=["再做插补","撤销上次变更"])==audit(q,rows)
    assert "情景估值" not in str(audit(q+"，请插补",rows,followups=["撤销插补"]))
    assert not audit("只汇总PCI",rows,instructions="核查断档并插补PCI")["applicable"]
    assert not audit("合同工程区间重叠，请查重复计量",rows)["applicable"]
    assert not audit("路段PCI均值，缺测不插补",rows)["applicable"]


def test_uncertain_scope_or_contiguous_missing_rows_prevents_borrowing():
    rows = observations()
    rows.append(segment(200,230,None))
    rows[0]["PCI"] = None
    result = audit("对路段PCI插补",rows)
    assert len(items(result,"分项缺值"))==3 and "情景估值" not in str(result)
    result = audit("对路段PCI插补",[dict(r,车道="") for r in observations()])
    assert result["warnings"] and "情景估值" not in str(result)
    result = audit("核桩号缺段并插补PCI",observations()+[segment(220,200)])
    assert items(result,"定位待核") and "情景估值" not in str(result)


def test_missing_span_has_no_invented_observation_or_material():
    result = audit("路段断档，试作PCI插补",[segment(0,40),segment(60,100)])
    gap, = items(result,"内部空档")
    assert gap["空档米"]==20 and gap["指标"]=="PCI"
    assert "情景估值" not in gap and not items(result,"分项缺值")


def test_duplicate_spans_touching_at_endpoint_do_not_create_false_gaps():
    rows = [segment(0,100),segment(0,100,行号="duplicate"),segment(100,200,路面="水泥")]
    report = audit("检查路段重复覆盖和断档", rows)
    summary, = items(report, "覆盖并集")
    assert (summary["空档数"],summary["并集米"],summary["重叠米"]) == (0,200,100)
    assert len(items(report,"重叠来源")) == 2


def test_blank_and_conflicting_input_are_separate_from_invalid_scores():
    rows = observations()
    rows[2].update(PCI=102)
    r, = items(audit("PCI缺失路段插补", rows),"分项缺值")
    assert "情景估值" not in r and "待核" in r["可信度"]
    rows[2].update(PCI=None, PCI原始状态="未检测")
    result = audit("核查缺失路段，PCI不进行插补",rows)
    r, = items(result,"分项缺值")
    assert r["原始状态"]=="未检测" and "情景估值" not in r


def test_feasibility_question_only_assesses_evidence():
    result = audit("缺测路段的PCI能否插补？",observations())
    assert items(result,"分项缺值") and "情景估值" not in str(result)
    assert not audit("补齐财务报表缺失值，直接插补",observations())["applicable"]

def test_leave_one_out_reports_observed_error_per_measurement_basis():
    rows = [segment(i*100,i*100+100,v) for i,v in enumerate([75,82,79,80,85,None,87])]
    report = audit("对缺失路段PCI做插值并核可信度", rows)
    check, = items(report, "相邻留一核验")
    # Three known triplets, errors 5, 2 and 2. Rows around the blank are never labels.
    assert (check["检验数"],check["平均绝对误差分"],check["最大绝对误差分"])==(3,3,5)
    hole, = items(report, "分项缺值")
    assert hole["情景估值"] == 86
    assert "可信概率" in report["summary"] and "留一" in report["summary"]
    assert not items(audit("按桩号核对重叠",rows),"相邻留一核验")
    changed = [dict(r,评分版本="新" if i>2 else "旧") for i,r in enumerate(rows)]
    one, = items(audit("对路段插补PCI并核可信度",changed),"相邻留一核验")
    assert (one["检验数"],one["平均绝对误差分"])==(1,5)


def test_no_training_on_scenarios_or_unlocated_intervals():
    rows = [segment(i*100,i*100+100,v) for i,v in enumerate([90,91,92])]
    for change in ({"knowledge_kind":"model_prediction"},{"车道":""},{"施工日期":"2019-06-01"}):
        rows[1] = dict(segment(100,200,91),**change)
        assert not items(audit("路段PCI插值技术验证",rows),"相邻留一核验")
