"""End-to-end checks on synthetic extracts, without a model or project database."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.scenario_checks import analyze_scenarios


def session(tmp_path, records):
    agent = Assistant(tmp_path / "state")
    data = "年份,路线,方向,车道,起点m,终点m,长度m,构造物,PCI\n" + records
    pid = agent.import_project("synthetic.csv", data.encode(), "合成", "m")["project_id"]
    sid = agent.create_session(pid)

    def ask(prompt):
        turn = agent.chat(prompt, session_id=sid)
        rows = [r for a in turn["artifacts"] if a["title"] != "与上轮差异"
                for r in agent.artifact(a["artifact_id"], sid)["rows"]]
        return turn, rows
    return ask


RECORDS = ("2027,S910,下行,C,4500,4650,150,隧道,72\n"
           "2028,S910,下行,C,4500,4650,150,隧道,78\n"
           "2028,S910,下行,C,4650,4700,50,路基,87\n")
INITIAL = "S910下行C车道K4+500至K4+700，假设年度经费为4万元，修补综合单价为每百米1万元，核算费用。"


@pytest.mark.parametrize("quotes", [
    "分构造物计价，隧道段每百米2万元、路基段每公里6万元。",
    "按分项报价，隧道修补单价为200元/米，路基段单价6000元/百米。",
])
def test_scoped_rates_displace_flat_cost_for_active_turns_and_undo(tmp_path, quotes):
    ask = session(tmp_path, RECORDS)
    _, first = ask(INITIAL)
    assert any(r.get("费用元") == 20000 for r in first)
    for prompt in (quotes, "暂无其他资料。"):
        turn, rows = ask(prompt)
        totals = [r for r in rows if r.get("核查项") == "假设范围合计"]
        assert [(r["合计万元"], r["余额万元"]) for r in totals] == [(3.3, .7)]
        assert not any(r.get("核查项") == "方案对照" for r in rows)
        assert "合计2万元" not in turn["answer"]
        details = [r for r in rows if r.get("核查项") == "假设分段费用"]
        assert [(r["构造物"], r["费用万元"]) for r in details] == [("隧道", 3), ("路基", .3)]
    _, restored = ask("恢复原始条件")
    assert any(r.get("费用元") == 20000 for r in restored)


def test_unpriced_rows_never_inherit_flat_rate_but_known_costs_are_preserved(tmp_path):
    ask = session(tmp_path, RECORDS)
    ask(INITIAL)
    turn, rows = ask("改为分构造物计价，隧道段每百米2万元。")
    assert [r["费用万元"] for r in rows if r.get("核查项") == "假设分段费用"] == [3]
    assert not any(r.get("核查项") in {"方案对照", "假设范围合计"} for r in rows)
    assert "路基" in turn["answer"] and "待核" in turn["answer"]
    _, updated = ask("路基段每米60元。")
    assert any(r.get("合计万元") == 3.3 for r in updated)


def test_area_rates_require_each_width_and_do_not_displace_known_linear_costs(tmp_path):
    ask = session(tmp_path, RECORDS)
    ask(INITIAL)
    turn, rows = ask("按构造物分项计价，隧道段40元/㎡、路基段每米60元。")
    assert not any(r.get("核查项") in {"方案对照", "假设范围合计"} for r in rows)
    assert any(r.get("每米宽费用元") == 6000 and r.get("费用万元") is None for r in rows)
    assert any(r.get("费用万元") == .3 for r in rows) and "宽度" in turn["answer"]
    _, rows = ask("隧道段计价宽度为3.5米。")
    assert any(r.get("合计万元") == 2.4 for r in rows)
    assert any(r.get("面积平方米") == 525 and r.get("费用万元") == 2.1 for r in rows)
    _, rows = ask("隧道段计价宽度为4米。")
    assert not any("合计万元" in r for r in rows)
    _, rows = ask("隧道段计价宽度改为4米。")
    assert any(r.get("合计万元") == 2.7 for r in rows)


def test_area_quotes_can_replace_a_flat_area_rate_without_charging_prior_years(tmp_path):
    ask = session(tmp_path, RECORDS)
    ask("请计算费用。预算为5万元，统一宽度为4米，修补单价为每平方米50元。")
    _, rows = ask("隧道段每平方米30元，路基段40元/平方米。")
    assert [r["合计万元"] for r in rows if "合计万元" in r] == [2.6]
    assert not any(r.get("核查项") == "方案对照" for r in rows)


def test_one_conflicting_structure_does_not_erase_other_structure_costs():
    rows = [dict(行号=str(i), 年份=2029, 方向="上行", 起点m=i*40, 终点m=i*40+40, 长度m=40, 构造物=kind)
            for i, kind in enumerate(("桥梁", "隧道"))]
    r = analyze_scenarios("预算1万元，桥梁段每米96元、隧道段每米80元、桥梁段每米88元。", rows)
    assert not r["complete"] and "冲突" in r["summary"]
    assert [(x["构造物"], x["费用万元"]) for x in r["rows"]] == [("隧道", .32)]


def test_only_the_intersection_of_a_scoped_quote_is_charged(tmp_path):
    ask = session(tmp_path, RECORDS)
    ask(INITIAL.replace("K4+500至K4+700", "K4+575至K4+675"))
    _, rows = ask("隧道段每米200元、路基段每米60元。")
    assert [r["长度米"] for r in rows if r.get("核查项") == "假设分段费用"] == [75, 25]
    assert any(r.get("合计万元") == 1.65 for r in rows)


def test_proportion_of_structures_is_not_a_partial_length_allocation(tmp_path):
    ask = session(tmp_path, RECORDS.replace("隧道", "桥梁"))
    ask("请列出各段PCI。假设预算5万元，修补单价每米160元。")
    turn, rows = ask("按单元数桥梁段和路基段各占50%，请纳入分项报价，桥梁段每米200元、路基段每米60元。")
    assert "分配的长度比例" not in turn["answer"]
    assert [r["PCI"] for r in rows if r.get("类型") == "逐行核查"] == [72, 78, 87]
    assert any(r.get("合计万元") == 3.3 for r in rows)


def test_the_user_can_resolve_compact_stations_by_specifying_the_unit(tmp_path):
    ask = session(tmp_path, RECORDS)
    _, preview = ask("S910下行K4500至K4650，请统计PCI均值。")
    assert all("PCI均值" not in r for r in preview)
    _, checked = ask("委托桩号单位是米。")
    assert [r["PCI均值"] for r in checked if "PCI均值" in r] == [72, 78]


def test_unconfirmed_station_preview_contains_observations_but_no_population_statistics(tmp_path):
    ask = session(tmp_path, RECORDS.replace("隧道,78", "隧道,"))
    prompt = "附件为S910下行K4500至K4502的记录，列出各段PCI值，全部记录合计统计缺测条数、占比和均值。"
    turn, rows = ask(prompt)
    assert turn["delivery_status"] == "partial" and "待核" in turn["answer"]
    assert [r["PCI"] for r in rows if r.get("类型") == "逐行核查"] == [72, None]
    assert "50%" not in turn["answer"] and "50.0%" not in turn["answer"]
    assert "委托[" not in turn["answer"] and "分母" in turn["answer"]
    assert all(not any(k.endswith(("缺测数", "占比%", "均值")) for k in r) for r in rows)
    _, corrected = ask("改查K4+500至K4+650。")
    stats = [r for r in corrected if r.get("类型") == "分组统计"]
    assert [(r["PCI缺测数"], r["PCI缺测占比%"], r["PCI均值"]) for r in stats] == [(1, 50, 72)]
