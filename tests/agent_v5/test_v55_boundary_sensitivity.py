"""Cross-indicator boundaries support inverse checks, never borrowed decline rates."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet
from pavement_knowledge.agent_v5.orchestration_v5_5.anchors import analyze_anchors


def solve(*changes, limit="以PCI降至55为风险阈值", values=(67,73,85), **attrs):
    data = [dict(行号=f"摘{i}",年份=2020,路线="S777",方向="下行",车道="A",PQI=90,PCI=n)
            for i,n in enumerate(values,1)]
    data[0].update(attrs)
    return analyze_worksheet(f"假设PQI年均衰减速率为1至2分，{limit}。比较推迟1至3年养护。",
                             data,followups=list(changes))


def test_distinct_metrics_use_inverse_distance_not_borrowed_rate():
    r = solve()
    assert len(r["rows"]) == 9 and not r["complete"]
    a,b,c = r["rows"][:3]
    assert [item["临界年均降幅"] for item in (a,b,c)] == [12,6,4]
    assert c["界值指标"] == "PCI" and c["指标"] == "PQI" and c["下界"] == 84
    assert "摘1" in r["summary"] and "实际触阈顺序" in r["summary"]
    assert "首次满足年" not in c and c["同组近界"] == "是"


def test_named_change_undo_and_independent_restart():
    f = "摘1单独另设基准。"
    r = solve(f,"PCI阈值改为61分。")
    assert r["rows"][0].get("临界年均降幅") is None
    assert r["rows"][1]["同组近界"]=="是" and r["rows"][1]["临界年均降幅"]==12
    assert r["rows"][1]["界值分"] == 61
    assert solve(f,"PCI阈值改为61分。","撤销上次修改")["rows"][1]["临界年均降幅"]==18


@pytest.mark.parametrize("followup", ["取消PCI阈值。","PCI阈值改为130。","PCI阈值改为60或PCI阈值改为65。"])
def test_invalidated_bound_is_not_recovered_from_an_older_turn(followup):
    r = solve(followup)
    assert len(r["rows"]) == 9 and not any("临界年均降幅" in item for item in r["rows"])


@pytest.mark.parametrize("limit",["以PQI降至55为阈值，另核PCI。","PCI为55分。","PCI阈值待核。","阈值为55分。"])
def test_no_implicit_cross_indicator_transfer(limit):
    assert not any("临界年均降幅" in x for x in solve(limit=limit)["rows"])


@pytest.mark.parametrize("values",[(55,55,80),(50,40,95)])
def test_existing_boundary_is_not_a_future_prediction(values):
    r = solve(values=values)
    assert [r["rows"][i]["临界年均降幅"] for i in (0,3)] == [0,0]
    assert [r["rows"][i]["同组近界"] for i in (0,3,6)] == ["是","是","否"]
    assert all("基期" in r["rows"][i]["边界状态"] for i in (0,3))


@pytest.mark.parametrize("extra",[dict(PCI="-"),dict(PCI=105),dict(PCI单位="%"),dict(PCI=None)])
def test_bad_secondary_measurement_preserves_primary_series(extra):
    r = solve(**extra)
    assert r["rows"][0]["上界"] == 89 and r["rows"][0].get("临界年均降幅") is None
    assert r["rows"][3]["临界年均降幅"]==18


@pytest.mark.parametrize("extra",[dict(方向="上行"),dict(年份=2019),dict(PCI口径="独立口径"),dict(车道="B")])
def test_nearest_comparison_is_never_global(extra):
    r = solve(**extra)
    assert r["rows"][0]["同组近界"]=="不排序" and r["rows"][3]["同组近界"]=="是"


def test_strict_comparison_and_equal_base():
    r = solve(limit="以PCI严格低于67分为阈值")
    assert r["rows"][0]["临界年均降幅"]==0 and "超过" in r["rows"][0]["边界状态"]


def test_method_excerpt_and_inventory_completeness_are_independent():
    q="按随附节选核实检测指标类别是否覆盖所要求的指标项，列缺失类别。"
    r=analyze_anchors(q,[dict(PCI=0,RDI=None),dict(PCI=87,RDI="-")],
                      instructions="附件条款节选：可采用人工调查或自动化检测方式。")
    assert not r["complete"] and "调查方式" in r["summary"] and "指标清单" in r["summary"]
    fields={x["指标"]:x for x in r["rows"] if "指标" in x}
    assert fields["PCI"]["有效记录数"]==2 and fields["RDI"]["有效记录数"]==0
    assert all(x["类别要求"]=="未能据此确定" for x in fields.values())


@pytest.mark.parametrize("excerpt", ["检测应包括PCI和RQI。","调查内容包括路面损坏和平整度。",""])
def test_other_excerpts_are_not_assumed_to_contain_methods_only(excerpt):
    r=analyze_anchors("核实随附条文的指标类别覆盖。",[dict(PCI=80)],
                      instructions="附件条款节选："+excerpt)
    assert "只说明调查方式" not in r["summary"]


def test_primary_gaps_preserve_secondary_evidence_and_other_rows():
    r = solve(PQI="-")
    assert len(r["rows"])==9 and not r["complete"]
    assert r["rows"][0]["临界年均降幅"]==12 and r["rows"][0]["下界"] is None
    assert r["rows"][-1]["下界"]==84 and "基期" in "".join(r["warnings"])


def test_invalidated_threshold_does_not_hide_primary_missing_value():
    r = solve("取消PCI阈值。",PQI=110)
    assert not r["complete"] and r["rows"][0]["下界"] is None
    assert all(r.get("临界年均降幅") is None for r in r["rows"])


def test_unrelated_numeric_clause_is_not_a_risk_threshold():
    r = solve(limit="历史PCI低于70的路段需查原件")
    assert all(i.get("临界年均降幅") is None for i in r["rows"])


def test_a_second_obligation_invalidates_method_only_description():
    r = analyze_anchors("核实随附条文的指标类别覆盖。",[dict(PCI=80)],
                        instructions="附件条款节选：可采用人工调查或自动化检测方式。必须记录路面塌陷处数。")
    assert "只说明调查方式" not in r["summary"]


def test_extrapolation_stops_at_the_scale_boundary():
    r = solve(PQI=1)
    assert [(x["下界"],x["上界"]) for x in r["rows"][:3]]==[(0,0)]*3
    assert "截断" in r["summary"] and r["rows"][0]["临界年均降幅"]==12
    assert solve(PQI=None)["evidence"]["separate_count"]==0
