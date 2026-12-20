"""Synthetic site observations and resource receipts only."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.alternatives_matrix import analyze_alternatives


def site(code="样甲", **fields):
    return dict({"行号": code, "年份": "2018", "路线": "试验线", "方向": "左幅", "起点m": 10,
                 "终点m": 260, "路面": "沥青", "PCI": 61.4, "PQI": 72}, **fields)


def test_joint_is_an_organizational_comparison_not_an_upgrade_or_double_count():
    a = analyze_alternatives("功能恢复和结构处治合并或分别立项的周期、费用如何？", [site(), site("样乙", 方向="右幅")])
    assert [r["方案"] for r in a["rows"]] == ["合并", "分立"]
    assert "净量" in a["rows"][0]["资金节奏"] and "返工" in a["rows"][1]["周期与工序"]
    assert "同址" in a["summary"] and "升级" in a["summary"]
    assert not a["complete"]


def test_condition_per_record_preserves_missing_and_competing_evidence():
    rows = [site(结构检测结论="承载力不足", 病害类型="沉陷", 现场核实病害="坑槽"),
            site("样乙", 方向="右幅", 结构检测结论="结构稳定", PCI=0, 弯沉原列=0),
            site("样丙", 结构检测结论="未提供", 年份=2019, 病害类型="—", PCI="-")]
    copy = deepcopy(rows)
    a = analyze_alternatives("比较基层补强和铣刨加铺在各段的等效寿命。", rows)
    assert len(a["rows"]) == 6 and rows == copy
    weak, surface, stable, _, missing, _ = a["rows"]
    assert "优先核补强" in weak["条件判断"] and "先核结构" in surface["条件判断"]
    assert "冲突" in weak["待补或复核"]
    assert stable["PCI"] == 0 and stable["方向"] == "右幅" and "弯沉原列" not in stable["待补或复核"]
    assert "必要性待证" in stable["条件判断"]
    assert missing["PCI"] is None and "病害类型" in missing["待补或复核"]
    assert "同段无新增养护" in a["summary"] and "达标时长" in a["summary"]
    assert "样甲" not in json.dumps(a["evidence"], ensure_ascii=False)
    json.dumps(a, allow_nan=False)


def test_only_user_grouping_affects_review_not_declarations_or_unknowns():
    rows = [site(PCI=49), site("样乙", PCI=50), site("样丙", PCI=3, PCI单位="%")]
    q = "按原行比较铣刨加铺和结构补强两项工法"
    change = "按PCI不低于50和低于50划分两组"
    a = analyze_alternatives(q, rows, followups=[change])
    assert [r["委托分组"] for r in a["rows"][::2]] == ["低于界线", "不低于界线", "缺测待分"]
    assert "排查深层损伤" in a["rows"][1]["条件判断"]
    assert a["rows"][0]["结构检测结论"] is None
    restored = analyze_alternatives(q, rows, followups=[change, "撤销上次变更"])
    assert all("委托分组" not in r for r in restored["rows"])
    ambiguous = analyze_alternatives(q, rows, followups=["按PCI低于50或PCI低于60分组"])
    assert "不唯一" in ambiguous["summary"] and "委托分组" not in ambiguous["rows"][0]


def test_open_catalogue_and_unlocated_pavement_change():
    q = "请做工艺选型矩阵，按方向分别列出。"
    rows = [site(), site("样乙", 路面="水泥混凝土", 方向="右幅")]
    initial = analyze_alternatives(q, rows)
    assert "调查方向" in initial["summary"] and len(initial["rows"]) == 4
    a = analyze_alternatives(q, rows, followups=["交替处比较热再生和铣刨重铺"])
    assert len(a["rows"]) == 4 and "材料试验" in a["rows"][0]["待补或复核"]
    assert "旧沥青层位置" in a["rows"][2]["待补或复核"]
    assert "旧沥青层位置" not in a["rows"][0]["待补或复核"]
    assert "分界桩" in a["summary"] and a["rows"][0]["路面"] == "沥青"
    custom = analyze_alternatives(q + "候选工艺为试验工艺甲、试验工艺乙。", rows)
    assert {r["候选"] for r in custom["rows"]} == {"试验工艺甲", "试验工艺乙"}
    assert all("适用判据" in r["待补或复核"] for r in custom["rows"])


def test_waiting_risk_is_not_inferred_from_cost_and_over_limit_option_is_retained():
    options = [{"组合": code, "来源": "样甲", "工作": name, "资源": cost, "资源单位": "万元", "负担": work,
                "负担单位": "工日", "核验": state}
               for code, name, cost, work, state in (("A", "年内集中", 31, 7, "超限1"),
                                                      ("B", "按期滚动", 24, 9, "资源可行"),
                                                      ("C", "延后修复", 20, 3, "资源可行"))]
    a = analyze_alternatives("结构补强跨年拆分，比较等待风险和衔接条件", [site(), site("样乙", 年份=2019)],
                             worksheet={"rows": options})
    x, y, z = a["rows"]
    assert "暂不优选" in x["取舍"] and "A按工作单" not in a["summary"]
    assert y["负担"] == 9 and "次年额度" in y["等待与衔接"]
    assert "修复窗口" in z["等待与衔接"] and "独立验收" in a["summary"]
    assert "同桩" in a["summary"] and "分幅" in a["summary"]


def test_generic_disease_statement_does_not_label_each_measured_segment():
    a = analyze_alternatives("比较中修与预防养护的延寿排序，复合病害区与病害单一区分开。", [site()])
    assert len(a["rows"]) == 2 and all(r["病害原列"] is None for r in a["rows"])
    assert "病害单一" in a["summary"] and "窗口" in a["summary"]
    assert not a["complete"]


@pytest.mark.parametrize("question", ["计算PCI最低值，方向不要合并", "复核中修罩面后跨年指标异常", "把上次的工艺名称列出来"])
def test_no_inference_from_unrelated_questions_or_attachments(question):
    assert not analyze_alternatives(question, [site()], instructions="附录要求比较结构补强与铣刨加铺")["applicable"]


def test_cross_project_identity_is_checked_even_with_different_key_names():
    a = analyze_alternatives("比较结构补强与铣刨加铺", [site(项目ID="甲"), site("样乙", project_id="乙")])
    assert a["warnings"] and not a["rows"]


def test_relative_minima_can_diverge_and_do_not_cross_measuring_directions():
    rows = [site(PCI=41, PQI=86), site("样乙", 起点m=260, 终点m=400, PCI=81, PQI=76),
            site("样丙", 方向="右幅", PCI=2, PQI=3)]
    a = analyze_alternatives("比较结构补强与铣刨加铺的分段适用方案", rows)
    x, y, z = a["rows"][::2]
    assert x["组内相对低项"] == "PCI" and "优先排查" in x["条件判断"]
    assert y["组内相对低项"] == "PQI" and "分解综合低分" in y["条件判断"]
    assert z["PCI低值位次"] is None and z["组内相对低项"] == ""
    assert all(r["结构检测结论"] is None for r in a["rows"])


def test_staged_preference_uses_only_eligible_receipts():
    worksheet = {"rows": [{"组合": "P", "工作": "分期", "核验": "资源可行"},
                           {"组合": "Q", "工作": "分期", "核验": "资源可行", "窗口待核": True},
                           {"组合": "R", "工作": "年内集中", "核验": "资源可行"}]}
    a = analyze_alternatives("结构补强跨年拆分时的衔接", [site()], worksheet=worksheet)
    assert "优先核分期方案P。" in a["summary"] and "风险优先时再选R" in a["summary"]
    assert "暂不优选" in a["rows"][1]["取舍"]


def test_glossary_is_optional_and_cannot_remove_declared_names(monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_5 import alternatives_matrix as matrix

    def unavailable(_):
        raise FileNotFoundError("synthetic absent glossary")

    matrix._vocabulary.cache_clear()
    monkeypatch.setattr(matrix, "_rows", unavailable)
    try:
        a = analyze_alternatives("比较试验甲与试验乙两种工艺", [site()])
        assert [r["候选"] for r in a["rows"]] == ["试验甲", "试验乙"]
        assert all("适用判据" in r["待补或复核"] for r in a["rows"])
        b = analyze_alternatives("比较结构补强与铣刨加铺", [site(结构检测结论="结构稳定")])
        assert "必要性待证" in b["rows"][0]["条件判断"]
    finally:
        matrix._vocabulary.cache_clear()


def test_large_product_summarizes_all_rows_without_silent_truncation(monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_5 import alternatives_matrix as matrix

    monkeypatch.setattr(matrix, "_MAX_CELLS", 4)
    a = analyze_alternatives("比较结构补强与铣刨加铺", [site(), site("样乙"), site("样末", 结构检测结论="承载力不足")])
    assert len(a["rows"]) == 2 and not a["complete"]
    assert all(r["原始记录数"] == 3 and r["结构检测结论有值数"] == 1 for r in a["rows"])
    assert "全量" in a["summary"] and "低值位次" not in str(a["rows"])


def test_candidate_overflow_never_substitutes_default_or_partial_choices():
    names = "、".join(f"工艺{i}" for i in range(100))
    a = analyze_alternatives("工艺选型矩阵，候选工艺为" + names, [site()])
    assert a["applicable"] and not a["rows"] and "分批比选" in a["summary"]

def test_directional_life_does_not_imply_heavy_direction_or_years():
    data=[site(年份=2031,方向="上行",弯沉原列=0,弯沉单位="0.01mm",RDI=0),
          site("样乙",年份=2032,方向="下行",轴载=2,重车比例=0)]
    r=analyze_alternatives("对比补强与铣刨加铺对重载方向剩余使用寿期的影响", data)
    assert len(r["rows"])==4
    a,b,c,d=r["rows"]
    assert a["候选"]=="补强" and b["候选"]=="铣刨加铺"
    assert a["弯沉原列"]=="0" and a["车辙评分"]==0 and a["弯沉单位"]=="0.01mm"
    assert "承载层" in a["寿期核验"] and "再发" in b["寿期核验"]
    assert all(row["延寿年数"] is None for row in r["rows"])
    assert "同时有记录1条" in r["summary"] and "不能据评分" in r["summary"]
    assert "2031年上行" in r["summary"] and "2032年下行" in r["summary"]
    assert not r["complete"]


def test_surface_specific_options_are_exemplars_and_named_candidates_win():
    data=[site(),site("乙",路面="水泥混凝土"),site("丙",路面="水泥与沥青复合"),site("丁",路面=None)]
    a=analyze_alternatives("请列路段工法选型矩阵",data)
    assert [w["备选工艺示例"] for w in a["rows"]][:4]==[
        "面层铣刨加铺","局部挖补基层后恢复面层","接缝清理与重新密封","局部换板并处治板底"]
    assert all("待分清" in w["备选工艺示例"] for w in a["rows"][4:])
    assert all("未核准" in w["候选依据"] for w in a["rows"])
    b=analyze_alternatives("请列工法选型矩阵，比较热再生与结构补强",data)
    assert all("备选工艺示例" not in w for w in b["rows"])
    assert {w["候选"] for w in b["rows"]}=={"热再生","结构补强"}
