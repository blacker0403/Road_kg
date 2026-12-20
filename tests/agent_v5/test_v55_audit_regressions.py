"""Small synthetic counterexamples for the worksheet and local evidence checks."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.evidence_review import review_records
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

ROWS = [dict(行号=f"摘{i}", 路线="S8", 年份=2030, 方向="上行", 车道="A", PCI=90,
             起点m=100*i, 终点m=100*i+100, 长度m=100) for i in range(1, 4)]
WINDOW = """建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 40 | 61 | 5
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
甲 | 40 | 6 | 5 | 1 | 2
乙 | 45 | 7 | 3 | 2 | 3"""
OPTIONS = """互斥单选。经费(万元)上限为 50。
代号 | 候选工作 | 对应记录 | 资源·经费(万元) | 效果·补测覆盖里程(公里) | 负担·劳力占用(人日)
甲 | 复测 | 摘1 | 22 | 0.3 | 4
乙 | 检查 | 摘2 | 12 | 0.2 | 2"""
COST = """作业范围 | 假设净宽（米） | 假设含税综合单价（元/平方米） | 假设计量比例（%）
摘1 | 2 | 10 | 100"""
PROJECTION = """基期摘录 | 指标 | 向后年数
摘1 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定误差（分） | 假定覆盖率（%）
甲 | 固定扣分（分） | 3 | 2 | 2 | 80
乙 | 比例折减（%） | 10 | 5 | 2 | 80"""


def solve(sheet, *turns, rows=ROWS):
    return analyze_worksheet(turns[0] if turns else "", rows, instructions=sheet, followups=turns[1:])


def test_window_coverage_is_an_active_constraint_and_capacity_is_revisable():
    sheet = WINDOW + "\n所有路段均需补交，必须全覆盖。"
    assert solve(sheet)["evidence"]["feasible_count"] == 1
    changed = solve(sheet, "比较交件方案", "乙可覆盖摘录行数改为1行")
    assert changed["evidence"]["feasible_count"] == 0
    assert changed["rows"][1]["未覆盖行数"] == 2
    assert solve(sheet, "比较交件方案", "乙覆盖行数改为1行", "撤销上次变更")["evidence"]["feasible_count"] == 1
    assert solve(WINDOW, "必须全覆盖", "改为无需全覆盖")["evidence"]["feasible_count"] == 2
    unknown = solve(WINDOW, "必须全覆盖", rows=[])
    assert not unknown["complete"] and unknown["evidence"]["feasible_count"] == 0
    assert unknown["rows"][0]["交件日序"] == 46


def test_coverage_floor_and_labor_cannot_be_replaced_with_traffic_delay():
    sheet = OPTIONS + "\n覆盖度不能低于0.3公里。"
    assert solve(sheet, "劳力占用优先")["evidence"]["preferred"] == ["甲"]
    assert solve(sheet, "劳力占用优先", "覆盖度下限改为0.2公里")["evidence"]["preferred"] == ["乙"]
    result = solve(sheet.replace("劳力占用(人日)", "交通延误(标准车道小时)"), "优先按劳力占用最少来排序")
    assert result["evidence"]["objective_status"] == "unmeasured"
    assert not result["complete"] and not result["evidence"]["preferred"]


@pytest.mark.parametrize("ref", ["摘1", "摘2"])
def test_repeated_or_overlapping_scope_is_not_an_independent_billable_item(ref):
    rows = [ROWS[0], dict(ROWS[0], 行号="摘2", 年份=2031)]
    result = solve(COST+f"\n{ref} | 2 | 10 | 100", "不得重复计量。", rows=rows)
    assert [r["含税价款元"] for r in result["rows"]] == [2000, 2000]
    assert not result["complete"] and "重叠" in result["summary"]
    assert result["evidence"].get("total_amount") is None and result["evidence"].get("area_m2") is None
    separate = solve(COST+"\n摘2 | 2 | 10 | 100")
    assert separate["evidence"]["total_amount"] == 4000


def test_cost_does_not_consume_another_worksheet_or_a_nonarea_rate():
    assert not solve(COST+"\n"+WINDOW)["rows"]
    assert not solve(COST+"\n"+COST)["rows"]
    for edit in ("单价调整至12元/吨", "含税综合单价改为3元／延米", "摘1单价更新为每米5元"):
        assert not solve(COST, edit)["complete"]
    assert solve(COST, "摘1单价更新为12元/㎡")["evidence"]["total_amount"] == 2400
    assert solve(COST, "摘1单价改为每平方米12元")["evidence"]["total_amount"] == 2400
    assert solve(COST, "历史单价为3元/平方米，按工作单核价")["evidence"]["total_amount"] == 2000


def test_missing_location_retains_item_prices_without_an_unverified_sum():
    missing = [dict(r,起点m=None) for r in ROWS]
    result = solve(COST+"\n摘2 | 2 | 10 | 100",rows=missing)
    assert not result["complete"] and result["evidence"].get("total_amount") is None
    assert [r["含税价款元"] for r in result["rows"]] == [2000,2000]


def test_disjoint_scope_check_handles_descending_chainage_before_ranking():
    sheet = OPTIONS.replace("互斥单选", "可选一个或两个互不重叠的项目")
    rows = [dict(r, 起点m=200, 终点m=100) for r in ROWS]
    r = solve(sheet, "效果优先", rows=rows)
    assert "重叠" in r["rows"][-1]["核验"] and "甲+乙" not in r["evidence"]["frontier"]


def test_rebased_projection_checks_units_and_preserves_independent_scenarios():
    edit = "基期从摘1改为摘2"
    rows = [ROWS[0], dict(ROWS[1], PCI=0.8, PCI单位="比例")]
    assert not solve(PROJECTION, edit, rows=rows)["rows"]
    pending = solve(PROJECTION, edit, "甲情景首年参数改为待核")
    assert not pending["complete"] and pending["rows"][-1]["年末值"] == 76.95
    updated = solve(PROJECTION, edit, "甲情景首年参数改为待核", "甲情景首年参数更新为4分")
    assert updated["rows"][0]["年末值"] == 86 and updated["complete"]
    assert not solve(PROJECTION, edit, "首年参数改为4分")["complete"]
    single = PROJECTION.rsplit("\n",1)[0]
    assert solve(single,edit,"首年参数相应调整为4分")["rows"][0]["年末值"] == 86


def test_measurement_compares_actual_added_terms_with_current_exclusive_set():
    question = "按排他约定涵盖PQI和RQI，新增PCI能否并行计量？"
    update = "改为排他约定涵盖PCI和RQI。"
    r = review_records(question, ROWS)
    assert "重复条件" not in r["summary"] and "PCI" in r["summary"] and "冲突" in r["summary"]
    assert "重复条件" in review_records(question, ROWS, followups=[update])["summary"]
    assert review_records(question, ROWS, followups=[update, "撤销上次变更"])["summary"] == r["summary"]


def test_direction_pairs_require_a_site_and_respect_requested_lane():
    q = "按同车道核查双向覆盖。"
    assert not review_records(q, [{"方向":"上行"}, {"方向":"下行"}])["complete"]
    assert not review_records(q, [ROWS[0],dict(ROWS[0],方向="下行",车道="B")])["complete"]
    assert review_records(q, [ROWS[0],dict(ROWS[0],方向="下行")])["complete"]


def test_agency_break_prevents_longitudinal_claim():
    pair = [dict(ROWS[0], 检测机构="甲"), dict(ROWS[0], 年份=2031, 检测机构="乙", PCI=81)]
    result = review_records("按年度纵向对比PCI。", pair)
    assert not result["complete"] and "检测机构" in result["summary"]
    assert "PCI变化分" not in result["rows"][-1]
