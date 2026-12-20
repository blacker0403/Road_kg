from pavement_knowledge.agent_v5.orchestration_v5_5.longitudinal import analyze_longitudinal as run


def series(*pairs):
    return [dict(行号=f"行{i}", 年份=y, 路线="S1", 方向="上行", 起点m=100, 终点m=200,
                 PCI=v, PQI=v) for i, (y, v) in enumerate(pairs, 1)]


def items(result, name):
    return [r for r in result["rows"] if r["核查项"] == name]


def test_endpoint_projection_and_gap():
    rows = series((2019, 92), (2021, 84), (2022, 89))
    result = run("以2019年PCI为基期，按2019至2022年年均下降值恒定推演2023至2025年", rows)
    assert [r["推演分"] for r in items(result,"恒定年变化")] == [88,87,86]
    assert items(result,"跨期汇总")[0]["极差分"] == 8
    assert "2020" in result["summary"] and "2021" in result["summary"]


def test_regression_by_elapsed_years_and_conflicts():
    rows = series((2018, 82), (2020, 78), (2023, 72))
    result = run("PCI回归分析，寻找拐点",rows)
    assert items(result,"跨期汇总")[0]["回归斜率分每年"] == -2
    assert "拐点" in result["summary"] and not result["complete"]
    assert not items(run("PCI回归分析",rows + rows[:1]),"跨期汇总")


def test_no_cross_lane_or_source_instruction():
    rows = series((2018, 82), (2020, 78))
    rows[0]["车道"] = "A"
    rows[1]["车道"] = "B"
    assert not items(run("PCI回归分析",rows),"跨期汇总")
    assert not run("列出PCI",rows,instructions="年均变化恒定，推演至2030年")["applicable"]


def test_explicit_grade_comparison():
    text = ("假设三段路2020年PCI依次为81、75、71，年降幅均为3点，"
            "等级阈值A≥80、B为70至79、C<70。立即养护使PCI回到85，比较推迟一年与立即养护的等级滑坡概率。")
    result = run(text,[],followups=["按2021年为决策年，比较推迟至2022年与2021年立即养护后结果。"])
    assert [r["降级段数"] for r in items(result,"降级占比")] == [1,0]
    assert "1/3" in result["summary"]
    assert not items(run(text.replace("70至79","71至79"),[]),"降级占比")


def test_window_tradeoff():
    sheet = dict(complete=True, rows=[dict(情景=k, 年份=y, 年末值=score, 假定误差分=e,
        假定覆盖率百分数=c, 来源=k, 指标="PCI") for k,score,e,c in [("东",88,1,70),("西",85,2,96)]
        for y in [2026,2027]])
    r = run("比较短期和远期窗口的取舍", [], worksheet=sheet)
    assert "东" in r["summary"] and "西" in r["summary"] and "26个百分点" in r["summary"]
    assert len(items(r,"窗口取舍")) == 2
    sheet["complete"] = False
    assert not items(run("比较短期和远期窗口",[],worksheet=sheet),"窗口取舍")


def test_multiple_decrements():
    r = run("以2022年PCI 83为基期，假设每年PCI下降幅度分别为1和3，推演2023年PCI与历史最低值比较",
            series((2020,81),(2022,83)))
    assert [x["低于历史最低"] for x in items(r,"给定降幅")] == [False,True]


def test_horizontal_and_unavailable_metric():
    rows = series((2020,91),(2020,83))
    assert not run("统计全线各路段PCI极差", rows)["applicable"]
    assert not run("RQI回归分析", rows)["applicable"]


def test_conflicting_base_and_percentage_not_points():
    rows = series((2020,91),(2021,83))
    r = run("以2020年PCI 98为基期，按年均变化恒定推演2022至2024年",rows)
    assert not items(r,"恒定年变化") and r["warnings"]
    r = run("假设每年PCI下降幅度为3%，推演2022年",rows)
    assert not items(r,"给定降幅")


def test_window_ending_before_available_data():
    rows = series((2018,94),(2020,90),(2022,99))
    r = run("按2018至2020年PCI年均变化恒定推演2021至2022年",rows)
    assert [a["推演分"] for a in items(r,"恒定年变化")] == [88,86]
    assert items(r,"跨期汇总")[0]["末年"] == 2020


def test_single_year_and_multiyear_evidence_gap():
    r = run("初筛衰减规律异常路段",series((2020,81)))
    assert items(r,"逐期变化") and not items(r,"跨期汇总") and not r["complete"]
    r = run("假设不同措施恢复幅度，绘制衰减曲线",[])
    assert r["applicable"] and not r["complete"] and not r["rows"]


def test_real_worksheet_schema_and_tied_scenarios():
    from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

    sheet = analyze_worksheet("",[dict(行号="摘2",年份=2020,PCI=91)],instructions="""基期摘录 | 指标 | 向后年数
摘2 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定回算绝对误差均值（分） | 假定适用样本覆盖率（%）
甲 | 比例折减（%） | 5 | 4 | 1 | 70
乙 | 固定扣分（分） | 3 | 2 | 1 | 70
丙 | 固定扣分（分） | 2 | 3 | 2 | 85""")
    r = run("误差与覆盖的窗口取舍", [], worksheet=sheet)
    assert [x["误差优先"] for x in items(r,"窗口取舍")] == [True,True,False]
    assert [x["覆盖优先"] for x in items(r,"窗口取舍")] == [False,False,True]
    assert not run("只列情景原参数",[],worksheet=sheet)["applicable"]


def test_replay_and_grade_endpoints():
    text = ("假设两段路2019年PQI依次为83、73，年降幅均为3分，"
            "等级阈值A≥80、B为70至79、C<70。立即养护使PQI回到86，比较推迟一年与立即养护的等级滑坡概率。")
    followups = ["按2020年为决策年，比较推迟至2021年与2020年立即养护后结果。"]
    assert items(run(text,[],followups=followups),"降级占比")[0]["降级段数"] == 2
    assert items(run(text,[],followups=followups+["撤销上次补充"]),"降级占比")[0]["降级段数"] == 0


def test_user_supplied_rates_keep_the_metric_and_move_the_baseline_independently():
    rows=series((2022,95),(2024,90),(2025,92))
    for row,ride in zip(rows,[88,87,86]):
        row["RQI"]=ride
    q=("以2022年PCI95、RQI88为基期，按PCI年均衰减2点、RQI年均衰减0.75点，"
       "推演2024年分项，并与实测比较。")
    initial=items(run(q,rows),"分项年降幅推演")
    assert {r["指标"]:r["推演减实测分"] for r in initial}=={"PCI":1,"RQI":-0.5}
    change="基期改用2024年实测值，即PCI90、RQI87，原假设不变，重新推演2027年。"
    revised=items(run(q,rows,followups=[change]),"分项年降幅推演")
    assert {r["指标"]:r["推演分"] for r in revised}=={"PCI":84,"RQI":84.75}
    assert all(r["基期年"]==2024 and r["实测分"] is None for r in revised)
    assert not any("行3" in r["来源"] for r in revised)


def test_mismatched_baseline_excludes_only_affected_metric_and_rates_do_not_mix_percent():
    rows=series((2022,95),(2024,90))
    q="以2022年PCI94、PQI95为基期，PCI年均衰减2点、PQI每年下降1分，推演至2026年。"
    assert [(r["指标"],r["推演分"]) for r in items(run(q,rows),"分项年降幅推演")]==[("PQI",91)]
    assert not items(run(q.replace("1分","1%"),rows),"分项年降幅推演")
    assert not items(run(q,rows+rows[:1]),"分项年降幅推演")
    assert not items(run(q,rows,followups=["基期改为2023年，重新推演2027年。"]),"分项年降幅推演")
