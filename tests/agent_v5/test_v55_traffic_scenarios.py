from pavement_knowledge.agent_v5.orchestration_v5_5.longitudinal import analyze_longitudinal as run


BASE = dict(行号="观测甲", 路线="S8", 方向="下行", 年份=2024, 起点m=500, 终点m=680, PCI=90)
QUESTION = ("以2024年为基期，PCI基准年降幅2分，交通量年增长率10%，弹性系数0.5，"
            "年降幅增速=交通增长率×弹性系数，逐年推演至2026年。")


def trajectory(x):
    return [r for r in x["rows"] if r["核查项"] == "交通情景递推"]


def test_compound_and_compare_against_original_after_replay():
    rows = [BASE, dict(BASE, 年份=2025, PCI=50)]
    x = run(QUESTION, rows, followups=["年交通增长率改为20%"], instructions="弹性系数8")
    a,b = trajectory(x)
    assert (a["年降幅分"], b["年降幅分"]) == (2.2, 2.42)
    assert b["推演分"] == 85.38 and b["原情景分"] == 85.695
    assert b["较原情景分"] == -.315 and b["未经修正分"] == 86
    assert "分/年" in x["summary"] and "假设" in x["summary"]
    assert trajectory(run(QUESTION, rows, followups=["弹性系数改为2", "恢复原方案"]))[-1]["推演分"] == 85.695


def test_constant_discount_is_not_annual_growth_or_percent_points():
    q = "以2024年为基期，PCI年降幅2分，交通量年增长率12%，折减系数0.8，修正年降幅=基准年降幅×折减系数，预测至2026年。"
    x = run(q, [BASE], followups=["折减系数改为0.75"])
    assert [r["推演分"] for r in trajectory(x)] == [88.5, 87]
    assert trajectory(x)[-1]["原情景分"] == 86.8
    assert not trajectory(run(q.replace("2分","2%"), [BASE]))


def test_parameters_do_not_imply_a_correction_formula_or_a_base():
    for q in (QUESTION.split("，年降幅增速")[0]+"，推演至2026年。", QUESTION.replace("以2024年为基期，",""),
              QUESTION.replace("弹性系数0.5","弹性系数0.5，弹性系数0.8")):
        x = run(q, [BASE])
        assert not trajectory(x) and not x["complete"] and "待核" in x["summary"]
    assert not trajectory(run(QUESTION, [dict(BASE, 年份=2023)]))
    assert not trajectory(run(QUESTION, [BASE,BASE]))


def test_explicit_hypothetical_origin_without_raw_rows_and_zero_rate():
    q = QUESTION.replace("以2024年为基期", "假设2024年PCI为90分为基期").replace("10%", "0%")
    assert [r["推演分"] for r in trajectory(run(q, []))] == [88,86]
    assert not trajectory(run(q,[dict(BASE,PCI=84)]))


def test_changed_units_cannot_reuse_stale_rate_or_loss():
    for change in ("年降幅改为3%", "交通量年增长率调整为0.2", "弹性系数改为50%"):
        assert not trajectory(run(QUESTION, [BASE], followups=[change]))


def test_constant_linear_correction_does_not_compound_and_groups_lanes():
    q = QUESTION.replace("年降幅增速=交通增长率×弹性系数","修正年降幅=基准年降幅×（1+弹性系数×交通增长率）")
    rows = [dict(BASE,车道="A"),dict(BASE,车道="B",PCI=95)]
    assert [r["推演分"] for r in trajectory(run(q, rows))] == [87.9,85.8,92.9,90.8]


def test_future_horizon_and_changed_growth_shorthand():
    q = ("以2024年为基准年，PCI基础年降幅2分，交通量年均增长率10%，弹性系数0.5，"
         "年降幅增长率为弹性系数乘以交通量年增长率，预测未来两年。")
    x = run(q, [BASE], followups=["年增长率调整为20%"])
    assert [r["推演分"] for r in trajectory(x)] == [87.8,85.38]
    assert not trajectory(run(q.replace("未来两年", "未来两年，推演至2027年"), [BASE]))
