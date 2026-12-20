"""Synthetic local records only."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.delay_effects import analyze_delay

Q = "请比较提前和延迟养护1至3年PCI逐年轨迹与累计损失"


def sample(*values):
    return [dict(行号=f"行{i}", 年份=2020+i, 路线="T", 方向="上", 车道="A", 起点m=0, 终点m=100,
                 PCI=v) for i, v in enumerate(values)]


def test_actual_intervals_and_loss_units():
    result = analyze_delay(Q, sample(90, None, 86, 81))
    assert result["complete"]
    assert [r["推演分"] for r in result["rows"]] == [78, 75, 72]
    last = result["rows"][-1]
    assert (last["年均变化分"], last["缺测年数"], last["累计降分"], last["累计损失分年"]) == (-3, 1, 9, 18)
    assert (last["推演分下界"], last["推演分上界"]) == (66, 75)
    assert (last["累计损失下界分年"], last["累计损失上界分年"]) == (12, 30)


def test_positive_slope_and_explicit_bounds():
    rows = sample(80, 82)
    result = analyze_delay(Q, rows)
    assert not result["complete"] and result["rows"][0]["年均变化分"] == 2
    revised = analyze_delay(Q, rows, followups=["假设PCI每年下降1至3分", "延后两年"])
    last = revised["rows"][-1]
    assert (last["推演分下界"], last["推演分上界"], last["推演分"]) == (76, 80, None)
    assert last["年均变化分"] == 2


def test_rate_withdrawal_and_floor():
    rows = sample(5, 4)
    turns = ["PCI每年下降3分", "撤销上次修改"]
    assert analyze_delay(Q, rows, followups=turns)["rows"][-1]["推演分"] == 1
    last = analyze_delay(Q, rows, followups=turns[:1])["rows"][-1]
    assert (last["推演分"], last["累计降分"], last["累计损失分年"]) == (0, 4, 11)
    assert not analyze_delay(Q, rows, followups=["取消延迟养护分析"])["applicable"]


@pytest.mark.parametrize("edit", [dict(年份=2020), dict(PCI=None), dict(评分版本="B"), dict(PCI=101)])
def test_invalid_history(edit):
    rows = sample(90, 80)
    rows[-1].update(edit)
    assert not analyze_delay(Q, rows)["complete"]


def test_groups_and_non_observation():
    rows = sample(90, 80) + [dict(r, 车道="B") for r in sample(71, 70)]
    rows.append(dict(rows[0], 年份=2025, knowledge_kind="model_prediction"))
    result = analyze_delay(Q, rows)
    assert [r["推演分"] for r in result["rows"]] == [70, 60, 50, 69, 68, 67]
    assert result["warnings"]


def test_guardrails():
    rows = sample(90, 85)
    assert not analyze_delay(Q, rows, worksheet={"applicable": True})["applicable"]
    assert not analyze_delay("推迟养护2年，量化资金损失", rows)["applicable"]
    assert not analyze_delay("逐年推演PCI变化", rows)["applicable"]
    for text in ("PCI每年下降5%", "撤回未知参数", "延迟养护0年"):
        assert not analyze_delay(Q, rows, followups=[text])["rows"]


def test_requested_observation_window():
    rows = sample(80, 79, 76, 10)
    final = analyze_delay("按2021至2022年历史趋势，" + Q, rows)["rows"][-1]
    assert (final["起始年"], final["基期年"], final["推演分"]) == (2021, 2022, 67)
    assert not analyze_delay("以2019年为基期，" + Q, rows)["rows"]


def test_date_is_not_a_future_decrement():
    rows = sample(80, 76, 74)
    last = analyze_delay("2022年下降2分。" + Q, rows)["rows"][-1]
    assert last["推演分"] == 65
    assert not analyze_delay("按2020至2022年，" + Q, sample(None, 76, 74))["rows"]
    assert not analyze_delay("逐年统计PCI，讨论养护资金延期", rows)["applicable"]


def test_nonclosing_and_mixed_project():
    rows = sample(85, 80)
    rows[0]["长度m"] = 50
    assert not analyze_delay(Q, rows)["complete"]
    rows[0]["项目ID"] = "other"
    assert not analyze_delay(Q, rows)["rows"]


def test_explicit_decision_window_and_bounded_expansion():
    q="按PCI量化推迟养护决策一至三年后的性能损失。"
    assert len(analyze_delay(q,sample(90,88))["rows"])==3
    many=[dict(r,起点m=i*100,终点m=(i+1)*100) for i in range(1001) for r in sample(90,88)]
    result=analyze_delay("延迟养护50年PCI逐年轨迹",many)
    assert not result["rows"] and "五万行" in result["summary"]
