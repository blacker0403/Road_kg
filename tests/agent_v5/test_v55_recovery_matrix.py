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
