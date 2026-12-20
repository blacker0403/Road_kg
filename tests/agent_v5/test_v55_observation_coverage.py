"""Synthetic examples, no external inference or project data."""
from pavement_knowledge.agent_v5.orchestration_v5_5.observation_coverage import analyze_coverage
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

REQUEST = "对比预测覆盖完整性及缺失指标的影响"
CONDITIONS = "复核跨年检测季节、温度和设备变化对分项指标可比性的影响"
SHEET = """基期摘录 | 指标 | 向后年数
摘2 | RQI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 误差 | 覆盖率
春 | 固定扣分 | 1 | 2 | 1.4 | 81
秋 | 固定扣分 | 2 | 2 | 1.7 | 99"""


def observations():
    return [dict(行号=f"摘{i+1}", 年份=2016+2*i, 路线="T", 方向="上行", 车道="A", 起点m=30, 终点m=190,
                 检测季节=("春","冬")[i], 温度=(20,0)[i], 设备编号=("L","Z")[i], PQI=80+i, RQI=75-i, PCI=69+i)
            for i in range(2)]


def test_worksheet_sample_coverage_separate_from_metrics():
    rows = observations()
    sheet = analyze_worksheet(REQUEST, rows, instructions=SHEET)
    report = analyze_coverage(REQUEST, rows, worksheet=sheet)
    assert report["complete"], report
    assert len(report["rows"]) == 12
    assert {r["年份"] for r in report["rows"]} == {2019, 2020}
    assert {r["未推演指标"] for r in report["rows"]} == {"PQI、PCI"}
    actual = [r for r in report["rows"] if r["已推演"]]
    assert [r["年末值"] for r in actual] == [73, 71, 72, 70]
    assert [r["假定样本覆盖率百分数"] for r in actual] == [81, 81, 99, 99]
    assert all((r["已推演指标数"], r["核对指标数"]) == (1, 3) for r in actual)


def test_missing_scenario_year_and_unbound_anchor():
    rows = observations()
    sheet = analyze_worksheet(REQUEST, rows, instructions=SHEET)
    sheet["rows"].pop()
    result = analyze_coverage(REQUEST, rows, worksheet=sheet)
    assert not result["complete"]
    assert result["rows"][-1]["已推演指标数"] == 0
    assert not analyze_coverage(REQUEST, rows[:1], worksheet=sheet)["rows"]


def test_measurement_pairs():
    rows = observations()
    result = analyze_coverage(CONDITIONS, rows + [dict(r, 方向="下行", RQI=42) for r in rows])
    assert len(result["rows"]) == 6
    first, second = [r for r in result["rows"] if r["指标"] == "RQI"]
    assert first["间隔年"] == 2 and first["原始分差"] == -1 and second["原始分差"] == 0
    assert "温度20→0" in first["条件变化"] and "设备L→Z" in first["条件变化"]
    assert "IRI" in first["分项复核"]


def test_changed_basis_missing_value_and_duplicate():
    rows = observations()
    rows[1].update(PCI口径="另一版本", RQI=None)
    result = analyze_coverage(CONDITIONS, rows)
    assert [r["原始分差"] for r in result["rows"]] == [1, None, None]
    for sample in (rows + rows[:1], rows[:1] + [dict(rows[1], 车道="B")]):
        unpaired = analyze_coverage(CONDITIONS, sample)
        assert not unpaired["complete"]
        assert all(r["原始分差"] is None for r in unpaired["rows"])
    assert not analyze_coverage(CONDITIONS, rows + [dict(rows[0], 项目ID="其他")])["rows"]


def test_scope_and_undo():
    rows = observations()
    for unrelated in ("检测设备采购资金比较", "预测交通量增长", "按覆盖率比较调查方案", "查温度"):
        assert not analyze_coverage(unrelated, rows)["applicable"]
    history = [CONDITIONS, "撤销上一轮补充"]
    assert not analyze_coverage("列检测记录", rows, followups=history)["applicable"]
    assert analyze_coverage("列检测记录", rows, followups=history[:1])["complete"]


def test_stale_sheet_and_inconsistent_sample_assumptions():
    rows = observations()
    sheet = analyze_worksheet(REQUEST, rows, instructions=SHEET)
    assert not analyze_coverage(REQUEST, rows, worksheet=sheet, followups=["取消预测覆盖复核"])["applicable"]
    rows[1]["RQI"] = 20
    assert not analyze_coverage(REQUEST, rows, worksheet=sheet)["rows"]
    sheet["rows"][1]["假定覆盖率百分数"] = 8
    result = analyze_coverage(REQUEST, observations(), worksheet=sheet)
    assert not result["complete"] and {r["情景"] for r in result["rows"]} == {"秋"}


def test_unreported_survey_conditions_are_not_inferred():
    rows = observations()
    for row in rows:
        del row["检测季节"], row["温度"], row["设备编号"]
    result = analyze_coverage("仅核检测季节变动对PCI指标的敏感性", rows)
    assert len(result["rows"]) == 1
    assert result["rows"][0]["条件缺项"] == "季节、温度、设备、车速、标定"
    assert result["rows"][0]["原始分差"] == 1
    assert not analyze_coverage("年度检测设备采购对资金的影响", rows)["applicable"]


def test_cross_region_is_unpaired_and_retains_conditions():
    for key in ("地区", "管理段"):
        rows = observations()
        rows[0][key], rows[1][key] = "东", "西"
        result = analyze_coverage(CONDITIONS, rows)
        assert len(result["rows"]) == 6
        assert all("仅列候选" in r["对照状态"] and r["原始分差"] is None for r in result["rows"])
        assert "温度0" in result["rows"][-1]["已知条件"]
        assert {r["本期分"] for r in result["rows"] if r["指标"] == "PCI"} == {69, 70}


def test_single_period_missing_keys_and_negative_scope():
    rows = observations()
    for sample in (rows[:1], [dict(rows[0], 方向=None)], [dict(rows[0], 起点m=None)]):
        report = analyze_coverage(CONDITIONS, sample)
        assert len(report["rows"]) == 3
        assert all(r["分项复核"] and r["原始分差"] is None for r in report["rows"])
        assert "同址同期" in report["summary"] and "独立复验" in report["summary"]
    assert not analyze_coverage(CONDITIONS, [rows[0], dict(rows[1], 项目ID="异项目")])["rows"]
    assert not analyze_coverage("无需" + CONDITIONS + "，仅列原始值", rows)["applicable"]
    assert not analyze_coverage(CONDITIONS, rows, followups=["不再核对检测季节影响"])["applicable"]
    assert analyze_coverage("不确定设备是否变化，请核对跨年检测指标可比性", rows)["applicable"]
