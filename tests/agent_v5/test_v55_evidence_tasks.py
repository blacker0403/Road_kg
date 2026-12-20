"""Offline commissions. Review tasks must not authorize, identify or infer missing evidence."""
from pavement_knowledge.agent_v5.orchestration_v5_5.review_actions import catalogue, execute, work_list


def row(year, **kw):
    return dict({"年份":year, "行号":f"摘{year-2019}", "路线":"T7", "方向":"下行", "车道":"D",
                 "起点m":100, "终点m":200, "RDI":96}, **kw)


def review(name, rows, *turns):
    assert name in catalogue(turns)
    result = execute([name], rows, turns)
    assert not result["complete"] and result["evidence"]["needs_review"]
    return result


def test_suggested_annual_plan_has_its_own_year_and_no_implied_authority():
    x = review("引用时效", [row(2030)], "编制2032年度路面养护建议计划，所用检测记录有无过时？")
    assert x["rows"][0]["计划年减检测年"]==2
    assert "2年" in x["summary"] and "截止日" in x["summary"]


def test_period_and_plan_lag_do_not_confuse_publication_and_measurement():
    x = review("引用时效", [row(2020),row(2022),row(2024)], "报告分析时段为2021至2023年，核2023年年度计划引用时效。")
    assert [r["周期对照"] for r in x["rows"]] == ["早于周期","周期内","晚于周期"]
    assert [r["计划年减检测年"] for r in x["rows"]] == [3,1,-1]
    assert "可用" in x["summary"] and "晚于计划" in x["rows"][2]["引用意见"]
    x = review("引用时效",[row(2020)],"请核历史技术状况分析时段，条文于2021年发布。")
    assert x["rows"][0]["周期对照"] == "起止年待核"
    assert x["rows"][0]["计划年减检测年"] is None


def test_same_unit_intervals_exclude_other_lanes_and_duplicate_years():
    x = review("检测间隔", [row(2023,RDI=90),row(2020),row(2021,车道="A"),row(2025),row(2025)],
               "核检测间隔和加密建议，约定最大间隔2年。")
    a,b,c,d,e = x["rows"]
    assert a["间隔年"] == 3 and a["RDI年均变化分"] == -2 and "超" in a["间隔对照"]
    assert b["间隔年"] is None and c["间隔年"] is None
    assert d["间隔年"] is None and "重复" in e["间隔对照"]
    assert "加密" in x["summary"]


def test_rut_scores_do_not_locate_a_distress_or_assign_a_wheel_path():
    x = review("病害定位", [row(2024),row(2024,病害桩号m=150,轮迹位置="右轮迹"),
                         row(2024,病害桩号m=200)], "按轮迹带定位车辙并提出同点复测方案。")
    a,b,c = x["rows"]
    assert "待核" in a["定位核对"] and "区间内" in b["定位核对"] and "边界" in c["定位核对"]
    assert "轮迹" in a["复核办法"] and "槽深" in x["summary"]


def test_independence_comparison_never_exposes_persons_or_grants_qualification():
    x = review("独立签认", [row(2021,复核人="虚构姓名",签认授权="私有附件",复核资格="私有凭据")],
               "核独立复核人资格，复核人甲参与原自检，复核人乙为外段人员，增加3个工作日。")
    assert not any(k in str(x) for k in ("虚构姓名","私有附件","私有凭据"))
    assert "甲" in x["summary"] and "乙" in x["summary"] and "3个工作日" in x["summary"]
    assert "资格" in x["rows"][0]["签认条件"]
    assert work_list(["独立签认","病害定位","检测间隔"],catalogue(["独立复核、定位复测、检测间隔"])) == ()


def test_independence_does_not_reprint_identity_from_a_followup():
    x = review("独立签认",[row(2020)],"核独立复核资格。","摘1复核人甲姓名为虚构人员，回避记录为本地私件。")
    assert "虚构人员" not in str(x) and "本地私件" not in str(x)


def test_availability_cutoff_and_measurement_period_are_separate():
    x = review("引用时效",[row(2020,资料可用日="2022-01-01",编制截止日="2021-12-31"),
                       row(2021,资料可用日="无法读取",编制截止日="2021-12-31")],
               "报告分析周期为2019至2021年，核年度计划引用。")
    assert all(r["周期对照"]=="周期内" for r in x["rows"])
    assert "晚于" in x["rows"][0]["可用时点对照"]
    assert "待核" in x["rows"][1]["可用时点对照"]


def test_missing_fields_are_not_document_failures_when_user_supplies_time_range():
    x = review("引用时效",[row(2022)],"报告周期为2018至2021年。","分析时段改为2020至2022年。")
    assert x["rows"][0]["周期对照"] == "周期内"
    assert "原件" in x["summary"]


def test_two_reviews_cannot_reintroduce_private_signer_claims():
    x = execute(["独立签认","档案与版本"], [row(2020)], ["独立复核并核档案。","摘1复核人甲的姓名为仅本地可见。"])
    assert "仅本地可见" not in str(x) and len(x["rows"]) == 2


def test_missing_direction_and_changed_instrument_do_not_create_annual_pairs():
    x = review("检测间隔",[row(2020,方向="空白"),row(2022,方向="空白"),row(2020,检测方法="甲"),row(2022,检测方法="乙")],
               "请比较检测间隔。")
    assert all(r["间隔年"] is None for r in x["rows"])


def test_plan_revision_explicit_mapping_stale_current_and_distinct_no_echo():
    common = dict(变更前版本="私前版", 变更后版本="私后版", 变更依据="私批件", 交接签收依据="私签收")
    rows = [row(2020, **common, 交付引用版本="私前版", 交付对应行号="摘1"),
            row(2021, **common, 交付引用版本="私后版", 交付对应行号="摘2"),
            row(2022, **common, 交付引用版本="私他版", 交付对应行号="摘3"),
            row(2023, **common, 交付引用版本="私后版")]
    x = review("计划变更与交接", rows, "逐行核查计划变更前后与交付清单引用版本，列交接待办。")
    a,b,c,d = x["rows"]
    assert [r["引用对照"] for r in x["rows"]] == ["引用前版","引用后版","均不匹配","映射待核"]
    assert "更正" in a["交接待办"] and "生效" in b["交接待办"] and "映射" in d["交接待办"]
    assert all(r["岗位动作"] and r["前版登记"] and r["后版登记"] and r["依据登记"] for r in x["rows"])
    assert all(secret not in str(x) for secret in [*common.values(),"私他版"])


def test_duplicate_reference_no_mapping_and_same_revision_do_not_match():
    rows = [row(2020,交付对应行号="摘1"),row(2020,交付对应行号="摘1"),
            row(2022,交付对应行号="摘3",变更前版本="相同",变更后版本="相同",交付引用版本="相同")]
    x = review("计划变更与交接",rows,"编写交接待办，核计划修订和交付版本。")
    assert [r["引用对照"] for r in x["rows"]] == ["映射待核","映射待核","前后版未区分"]
    assert "变更依据" in x["rows"][-1]["未核字段"]
    assert "签收" in x["rows"][-1]["交接待办"]


def test_mixed_audits_do_not_echo_unsanitized_document_values():
    data = row(2020,档案编号="私密编号",归档版本="私密版本",复核记录="私密姓名",报告编号="私密报告",
               变更依据="私密依据",资料来源="私密路径",抽检委托依据="私密委托")
    for actions in (["独立签认","档案与版本"],["档案与版本","计划变更与交接"]):
        x = execute(actions,[data],["核对独立签认和计划版本","摘1归档版本为私密版本。"])
        assert "私密" not in str(x)
    assert execute(["独立签认","档案与版本","计划变更与交接"],[data],["核验"]) is None


def test_interval_respects_metric_basis_and_invalid_dates():
    x = review("检测间隔",[row(2020,PCI=80,PCI口径="原评分"),row(2021,PCI=78,PCI口径="重算",RDI=95),
                         row(2022,检测日期="2023-01-01"),row(2023,检测日期="2023-02-30")],"复核检测间隔。")
    _,b,c,d = x["rows"]
    assert "PCI年均变化分" not in b and "口径" in b["PCI对照"] and b["RDI年均变化分"] == -1
    assert all(r["间隔年"] is None and "日期" in r["间隔对照"] for r in (c,d))


def test_period_conflicts_must_not_fall_back_to_plausible_source_values():
    r = row(2021,分析起年=2020,分析止年=2022,计划年度=2022,资料可用日="2020-01-01",编制截止日="2021-01-01")
    x = review("引用时效",[r],"报告周期为2018至2021年，分析时段为2021至2022年，比对2022年计划和2023年计划。")
    a = x["rows"][0]
    assert "冲突" in a["周期对照"] and a["计划年减检测年"] is None
    assert "冲突" in a["可用时点对照"]


def test_period_keeps_source_and_claim_conflict_and_flags_premature_availability():
    data = row(2021,分析起年=2020,分析止年=2022,计划年度=2022,检测日期="2021-07-10",
               资料可用日="2021-07-09",编制截止日="2021-08-01")
    a = review("引用时效",[data],"分析周期为2019至2020年，核2023年计划引用。")["rows"][0]
    assert "冲突" in a["周期对照"] and "冲突" in a["计划年度对照"]
    assert a["计划年减检测年"] is None and "冲突" in a["可用时点对照"]

def test_same_metric_grade_review_keeps_plan_claim_distinct_from_missing_sheet_column():
    result=execute(["引用时效","分项一致性"],[row(2031,PQI=0,原表PQI等级="差",PCI=78)],
                   ["为2034年度养护计划核实PQI数值与原表PQI等级对应关系，检查是否过时。"])
    period,grade=result["rows"]
    assert period["委托计划年度"]==2034 and period["计划年减检测年"]==3 and "原列另核" in period["年度依据"]
    assert "原表缺项" in result["summary"] and "PQI与原表同指标等级同时有值1条" in result["summary"]
    assert grade["核对指标"]=="PQI" and "分界待核" in grade["等级对照"]
    assert "原表PCI等级" not in grade["未核字段"] and "评分版本" in grade["未核字段"]
    assert "原列PQI与PCI等级配对" not in result["summary"]
    other=execute(["分项一致性"],[row(2032,PCI=84,PQI=80,原表PQI等级="良",原表PCI等级="中")],
                  ["逐项复核PQI等级与PCI等级对应情况"])
    assert "原列分级不同"==other["rows"][0]["等级对照"]
