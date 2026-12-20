"""User-declared alternatives remain separate from any attachment or history."""
from pavement_knowledge.agent_v5.orchestration_v5_5.closed_scenarios import analyze_closed_scenarios
from pavement_knowledge.agent_v5.orchestration_v5_5.changes import compare_turns

BASE = ("假设K2+100到K2+600、K3+000到K4+000，PCI分别为96、52。"
        "备选措施为表处、局部重铺，PCI分别提升6、20分，费用分别每公里8万、33万。"
        "请比较投入和恢复效果，并筛选组合。")


def solve(q=BASE, *updates):
    return analyze_closed_scenarios(q, [], followups=updates)


def test_recovery_cartesian_matrix_preserves_pairing_and_caps_benefit():
    result = solve()
    rows = result["rows"]
    assert len(rows) == 4
    assert [(r["方案"], r["剩余提升空间分"], r["有效提升分"], r["试算费用万元"]) for r in rows] == [
        ("表处", 4, 4, 4), ("局部重铺", 4, 4, 16.5), ("表处", 48, 6, 8), ("局部重铺", 48, 20, 33)]
    assert rows[1]["同段被支配"] is True and not any(rows[i]["同段被支配"] for i in (0, 2, 3))
    assert rows[1]["恢复后分"] == 100 and "假设" in result["summary"] and not result["complete"]


def test_unsigned_short_station_requires_support_for_kilometre_quantity():
    q = BASE.replace("K2+100到K2+600、K3+000到K4+000", "K12-K13、K14-K17")
    r = solve(q)
    assert len(r["rows"]) == 4 and all(v["试算费用万元"] is None for v in r["rows"])
    assert r["rows"][3]["恢复后分"] == 72
    z = solve("K10至K20共10公里。" + q)
    assert z["rows"][-1]["试算费用万元"] == 99


def test_changes_keep_keys_and_explicit_hypotheses_never_overwrite_the_observations():
    x = solve()
    y = solve(BASE, "费用分别改为每公里10万元、20万元。")
    assert x["rows"] and y["rows"][0]["试算费用万元"] == 5
    title = "委托假设核验"
    d = compare_turns({title: x["rows"]}, {title: y["rows"]})
    assert any(v["字段"] == "试算费用万元" and v["上轮"] == 4 and v["本轮"] == 5 for v in d["rows"])
    assert solve(BASE, "费用分别改为每公里10万元、20万元。", "撤销上次修改") == x
    assert not analyze_closed_scenarios("分析恢复效果。", [], instructions=BASE)["applicable"]


def test_truncated_price_list_and_invalid_values_never_silently_zip():
    for q in (BASE.replace("96、52", "96、-"), BASE.replace("8万、33万", "8万"), BASE.replace("96、52", "105、52"),
              BASE.replace("6、20分", "6%、20%"), BASE.replace("8万、33万", "8万、-33万")):
        r = solve(q)
        assert not r["complete"] and not any(row.get("试算费用万元") is not None for row in r["rows"])


def test_tradeoff_identities_are_bound_to_rows_not_just_prose():
    result=solve()
    comparison=[(r["区间"],r["方案"],r["入选组合"]) for r in result["rows"]]
    assert comparison[0][-1]=="组合1、组合2" and comparison[1][-1]==""
    assert comparison[2][-1]=="组合1" and comparison[3][-1]=="组合2"
    assert "12万元" in result["summary"] and "37万元" in result["summary"]
    assert "最低58分" in result["summary"] and "最低72分" in result["summary"]
    assert "增加25万元" in result["summary"]
    assert "每段选一项" in result["summary"] and "不含" in result["summary"]


def test_no_joint_price_for_overlapping_intervals_or_ambiguous_units():
    for note in (BASE.replace("K3+000","K2+300"), BASE.replace("K2+100到K2+600、K3+000到K4+000","K5-K6、K6-K7")):
        data=solve(note)
        assert len(data["rows"])==4
        assert all("入选组合" not in r for r in data["rows"])
        assert "未合计" in data["summary"]


def test_tied_equal_cost_strategies_and_zero_cost_are_not_unique():
    data=solve(BASE.replace("8万、33万","0万、0万"))
    assert "同价同效" in data["summary"] and "0万元" in data["summary"]
    assert "唯一" not in data["summary"]
    assert {r["入选组合"] for r in data["rows"]}=={"组合1",""}


def test_disjoint_short_form_provenance_and_multiple_breakpoints():
    result=solve("K3至K17共14公里，按假设匹配措施组合。K3-K5、K7-K8、K12-K16，PQI分别为62、85、76。"
                 "候选工法为清理、表处、补强，PQI分别提升3、10、22分，费用分别每公里3万、7万、12万。")
    assert len(result["rows"])==9
    assert all("入选组合" in row for row in result["rows"])
    assert "21万元" in result["summary"] and "最低65分" in result["summary"]
    assert "55万元" in result["summary"] and "最低84分" in result["summary"]
    assert "7公里" in result["summary"] and "14公里" not in result["summary"]
