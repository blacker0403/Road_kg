"""Synthetic revision and dimension checks for local worksheets."""
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet


DATA = [dict(行号=f"摘{i}", 年份=2030, 路线="S", 方向="上行", 起点m=100*i, 终点m=100*i+100,
             长度m=100, PCI=90, PQI=None) for i in range(1, 4)]
OPTIONS = """各方案互斥。经费(万元)上限为 50。
代号 | 候选工作 | 对应记录 | 资源·经费(万元)} | 效果·补测覆盖里程(公里) | 负担·设备占用(人·天)
甲 | 加密检测 | 摘1 | 40 | 0.3 | 8
乙 | 委托复测 | 摘1 | 22 | 0.3 | 4
丙 | 类比推断 | 摘1 | 12 | 0.2 | 2"""
PLAN = """资金口径 | 万元，不可结转
年度 | 2031 | 2032 | 2033
新增额度 | 30 | 50 | 40
方案 | 首年支出 | 第二年支出 | 第三年支出 | 预计覆盖的摘录行数 | 占用天数
甲 | 36 | 22 | 28 | 3 | 7
乙 | 24 | 30 | 32 | 2 | 12"""
WINDOW = """建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2032 | 40 | 61 | 5
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
甲 | 40 | 6 | 5 | 1 | 2
乙 | 45 | 7 | 3 | 2 | 3"""


def calc(sheet, *updates, question="", data=DATA):
    return analyze_worksheet(question, data, instructions=sheet, followups=list(updates))


def test_new_cap_replaces_old_and_wrong_units_never_fall_back():
    r = calc(OPTIONS, "经费上限从50万调整为18万，其他条件不变", question="经费上限假设50万")
    assert r["evidence"]["resource_cap"] == 18 and r["evidence"]["frontier"] == ["丙"]
    assert r["rows"][0]["资源单位"] == "万元" and r["rows"][0]["负担单位"] == "人·天"
    for edit in ("从50万调整为18元", "由50万降至18小时", "从50万调整为待核"):
        r = calc(OPTIONS, "经费上限" + edit)
        assert not r["complete"] and not r["evidence"]["preferred"]


def test_implicit_dimension_is_bound_to_unique_burden_and_priority():
    sheet = OPTIONS.replace("人·天", "标准车道小时")
    r = calc(sheet, "通行影响优先，标准车道小时控制在4以内")
    assert r["evidence"]["burden_cap"] == 4
    assert r["evidence"]["preferred"] == ["丙"] and "超限" in r["rows"][0]["核验"]
    assert r["rows"][1]["核验"] == "资源可行"


def test_equal_yield_dominated_option_never_recommended_and_extent_is_unique():
    r = calc(OPTIONS, data=DATA + [dict(DATA[0], 行号="摘4", 年份=2031)])
    assert "效果最高的乙" in r["summary"] and "效果最高的甲" not in r["summary"]
    assert r["rows"][1]["摘录范围米"] == 300
    assert r["rows"][2]["未覆盖米"] == 100 and "推断" in r["rows"][2]["覆盖性质"]


def test_annual_exclusion_precedes_total_budget_feasibility():
    sheet = OPTIONS.replace("加密检测", "单年全长修复").replace("委托复测", "分两期修复")
    r = calc(sheet, question="单年资金不足以覆盖全长，按跨年分期核对")
    assert "单年" in r["rows"][0]["核验"] and "甲" not in r["evidence"]["frontier"]
    assert "分期" in r["summary"]


def test_unconfirmed_funds_report_breakpoints_without_unconditional_choice():
    r = calc(OPTIONS, question="上限50万元，实际动用的经费额度还没定下来")
    assert r["evidence"]["available_unconfirmed"] and not r["complete"]
    assert "12万元" in r["summary"] and "22万元" in r["summary"]
    r = calc(OPTIONS, "经费上限调整为20万元", question="实际动用的经费额度还没定下来")
    assert not r["evidence"]["available_unconfirmed"]


def test_explicit_shift_conserves_total_and_binds_only_named_plan():
    r = calc(PLAN, "请将甲方案的首年支出调整为30万元以匹配额度，第二年支出相应调增，请重比均衡性")
    assert [v["支出"] for v in r["rows"]] == [30, 28, 28, 24, 30, 32]
    assert r["rows"][2]["累计支出"] == 86 and r["rows"][2]["支出极差"] == 2
    assert "均衡" in r["summary"] and "2032" in r["rows"][0]["低谷年份"]
    assert calc(PLAN, "甲方案的首年支出调整为30万元")["rows"][1]["支出"] == 22


def test_window_coverage_and_staff_are_not_deadline_margin():
    r = calc(WINDOW, "乙方案的作业天数调整为8天，优先考虑乙方案", question="退回补正还是有条件接收")
    a, b = r["rows"]
    assert a["未覆盖行数"] == 1 and "待确认" in a["覆盖归属"]
    assert b["每日剩余班组数"] == 2 and b["余裕天数"] == 7
    assert "补正" in r["summary"] and "乙" in r["summary"]


def test_cumulative_loss_is_not_yearly_spread():
    r = calc("""基期摘录 | 指标 | 向后年数
摘1 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定误差（分） | 假定覆盖率（%）
甲 | 比例折减（%） | 10 | 5 | 2 | 80""")
    assert r["rows"][-1]["累计折减分"] == 13.05 and "累计折减13.05分" in r["summary"]


def test_carryover_ledger_precedes_new_work_and_no_old_budget_pairs():
    sheet = OPTIONS.replace("各方案互斥", "可选一个或两个互不重叠的项目").replace(
        "复测 | 摘1", "复测 | 摘2").replace("推断 | 摘1", "推断 | 摘3")
    sheet += "\n结转资金优先清偿尾款，新增拨付须在尾款台账登记后方可启动。"
    r = calc(sheet, "经费上限从50万调整为30万，其他条件不变", question="分账核对尾款和新增项目")
    assert not any("+" in x for x in r["evidence"]["frontier"])
    assert "尾款" in r["summary"] and "登记" in r["summary"]


def test_scope_of_hypothetical_yield_and_missing_year_are_separate():
    data = [dict(DATA[0], 行号=f"摘{i}", 年份=2030+i, PQI=90 if i!=2 else None) for i in range(1,4)]
    r = calc(OPTIONS.replace("补测覆盖里程(公里)", "补充评定路段数量(个)"),
             question="同一路段的PQI缺失，比较各项产出", data=data)
    assert r["rows"][0]["独立区间数"] == 1 and "2032" in r["summary"]


def test_annual_and_burden_unit_changes_cannot_cross_dimensions():
    assert not calc(WINDOW, "乙方案的作业天数调整为2万元")["complete"]
    assert not calc(OPTIONS, "甲方案的负担改为3万元")["complete"]
    assert not calc(PLAN, "甲方案的首年支出调整为20工时")["complete"]


def test_mismatched_base_and_invalid_revised_cost_do_not_reuse_old_choice():
    for update in ("经费上限从60万调整为24万", "经费上限从50元调整为24万", "经费上限从50万调整为24美元"):
        r = calc(OPTIONS, update)
        assert not r["complete"] and not r["rows"]


def test_impact_profile_distinguishes_night_permit_and_nominal_coverage():
    sheet = OPTIONS.replace("加密检测","全段封道补测").replace("委托复测","限速补测").replace("类比推断","夜间作业")
    r = calc(sheet+"\n夜间作业需另行报批照明方案。", question="比较通行影响，给出最小干扰方式")
    assert "高" in r["rows"][0]["通行影响初筛"]
    assert "照明" in r["rows"][2]["通行影响初筛"]
    assert "实测" not in r["rows"][2]["覆盖性质"] and not r["complete"]


def test_same_sheet_cannot_relabel_original_cap_and_silent_surplus():
    r = calc(OPTIONS.replace("上限为 50。","上限为 50元。"))
    assert not r["complete"] and not r["rows"]
    r = calc(OPTIONS.replace("0.3", "2"))
    assert not r["complete"] and "超出" in r["rows"][1]["效果范围核验"]


def test_objective_and_cost_updates_are_reversible():
    r = calc(OPTIONS, "经费上限从50万调整为18万", "撤销上次变更")
    assert r["evidence"]["resource_cap"] == 50 and r["evidence"]["frontier"] == ["乙", "丙"]
    r = calc(OPTIONS, "经费上限从50万调整为18万", "经费上限从18万元调至25万元")
    assert r["evidence"]["resource_cap"] == 25


def test_traffic_objective_cannot_optimize_person_days_as_vehicle_delay():
    r = calc(OPTIONS, "通行影响优先")
    assert not r["evidence"]["preferred"] and not r["complete"]
    assert r["evidence"]["objective_status"] == "unmeasured"


def test_individual_option_budget_is_not_a_change_to_global_cap():
    r = calc(OPTIONS, "乙方案预算改为16万元")
    assert r["evidence"]["resource_cap"] == 50 and r["rows"][1]["资源"] == 16


def test_new_projection_anchor_and_partial_parameters_never_reuse_the_old_projection():
    sheet = """基期摘录 | 指标 | 向后年数
摘1 | PCI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定误差（分） | 假定覆盖率（%）
甲 | 固定扣分（分） | 3 | 2 | 2 | 80
乙 | 比例折减（%） | 10 | 5 | 2 | 80"""
    rows = [DATA[0], dict(DATA[1], 年份=2031, PCI=80)]
    def run(*updates):
        return calc(sheet,*updates,data=rows)
    edit = "工作单基期摘录从摘1改为摘2"
    r = run(edit)
    assert [x["年末值"] for x in r["rows"]] == [77,75,72,68.4]
    assert all(x["来源"].startswith("摘2/2031/") for x in r["rows"])
    assert run(edit, "撤销上次变更")["rows"][0]["年末值"] == 87
    assert run("甲情景的首年参数调整为4分")["rows"][0]["年末值"] == 86
    assert not run("基期摘录改为摘9")["rows"]
    assert not run("基期摘录从摘2改为摘1")["rows"]
    r = run(edit+"，首年参数相应调整为新基期对应的参数")
    assert not r["complete"] and "摘2" in r["summary"] and "2031" in r["summary"]
    assert all(x.get("年末值") is None for x in r["rows"])
    assert "首年参数" in r["summary"]
    updated = run(edit+"，首年参数相应调整为新基期对应的参数", "甲首年参数改为4分")
    assert updated["rows"][0]["年末值"] == 76 and not updated["complete"]
    assert all(x.get("年末值") is None for x in updated["rows"] if x["情景"]=="乙")


def test_resource_exclusivity_is_not_a_ban_on_combining_disjoint_projects():
    sheet = OPTIONS.replace("各方案互斥", "可选一个或两个互不重叠的项目").replace(
        "复测 | 摘1", "复测 | 摘2").replace("推断 | 摘1", "推断 | 摘3")
    r = calc(sheet + "\n班组与资金互斥。", question="资金与班组互斥，资金上限50万，比较项目组合")
    assert r["evidence"]["computed_count"] == 6
    assert "乙+丙" in r["evidence"]["frontier"]
    assert calc(sheet, "改为各方案互斥")["evidence"]["computed_count"] == 3
    changed = calc(sheet,"实际可用经费假设改为20万元")
    assert changed["evidence"]["resource_cap"] == 20
    assert changed["evidence"]["frontier"] == ["丙"]


def test_minimum_coverage_filters_before_labor_ranking_and_rejects_wrong_unit():
    sheet = OPTIONS.replace("设备占用(人·天)", "劳力占用(人日)")
    change = "优先按劳力占用最少来排序，同时覆盖度不能低于0.3公里"
    r = calc(sheet,change)
    assert r["evidence"]["preferred"] == ["乙"] and "覆盖" in r["rows"][2]["核验"]
    assert r["rows"][1]["核验"] == "资源可行"
    assert not calc(sheet,change.replace("公里","万元"))["rows"]
    assert calc(sheet,change,"覆盖度下限改为0.2公里")["evidence"]["preferred"] == ["丙"]


def test_full_coverage_and_deadline_are_cumulative_requirements():
    sheet = WINDOW+"\n丙 | 58 | 4 | 1 | 2 | 3"
    r=calc(sheet,"全部三行都存在缺项，需全覆盖。",question="核对补交通知和交件时限")
    a,b,c=r["rows"]
    assert "覆盖不足" in a["核验"] and b["核验"]=="窗口内可行"
    assert "逾期2天" in c["核验"] and c["最迟可开工日序"]==56
    assert "甲日序46交件，余" not in r["summary"] and "乙日序" in r["summary"]
    assert r["evidence"]["feasible_count"]==1


def test_confirmation_of_actual_pool_closes_uncertainty_without_a_change_verb():
    q="预算上限50万元，实际动用的经费额度还没定下来。"
    for answer,n in [("实际可动用的经费额度就是23万元。",23),("经费实际可用额度为50万元。",50),
                     ("已确认实际可用经费是18万元。",18)]:
        r=calc(OPTIONS,answer,question=q)
        assert r["evidence"]["resource_cap"]==n and not r["evidence"]["available_unconfirmed"]
        assert all(not t["实际额度待核"] and t["资源上限"]==n for t in r["rows"])
    dubious=calc(OPTIONS,"实际可动用的经费额度是18万元还是25万元，尚未确定。",question=q)
    assert not dubious["complete"] and not any(t.get("目标优选") for t in dubious["rows"])
