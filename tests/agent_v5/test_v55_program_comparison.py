"""Use audited worksheet outputs, not model judgments, to construct local tradeoffs."""
from copy import deepcopy
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
from pavement_knowledge.agent_v5.orchestration_v5_5.scope import select
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

TITLE = "项目取舍与分期核查"
SHEET = "工作单与情景试算"
DATA = [dict(行号=f"摘{i}", 年份=2025, 路线="S81", 方向="上行", 车道="B", 起点m=base, 终点m=base+100,
             长度m=100, PCI=90+i, PQI=92+i, 构造物="桥梁" if i==2 else "路基")
        for i,base in enumerate(range(329900,330300,100),1)]
QUOTE = """可选一个或两个互不重叠的项目，各量相加。
本轮经费上限为 88。
代号 | 候选工作 | 对应记录 | 资源·经费(万元) | 效果·覆盖度(公里) | 负担·人力(人日)
甲 | 摘1预防养护 | 摘1 | 40 | 8 | 7
乙 | 摘2修复养护 | 摘2 | 55 | 10 | 12
丙 | 摘4预防养护 | 摘4 | 30 | 6 | 6"""
FUNDS = "依据附单逐段核预防养护与修复养护各自的资金需求差异、挤占金额。"
PICK = "摘1先核原表，优先安排预防养护。"


def run(q, *turns, sheet=QUOTE, rows=DATA, provisional=False):
    active=select([q,*turns],rows).active
    return dict(_calculate(q, active[1:],rows,sheet,provisional=provisional))


def take(result,kind):
    return [r for r in result[TITLE]["rows"] if r["核查项"]==kind]


def test_bind_segment_preference_and_record_marginal_not_gross_gap():
    result=run(FUNDS,PICK)
    by_target={r["待加入"]:r for r in take(result,"增量缺口") if r["保留方案"]=="甲"}
    assert by_target["乙"]["新增缺口"]==7 and by_target["乙"]["全项需求"]==55
    assert by_target["乙"]["优先保留"] is True and by_target["乙"]["待加入来源"]=="摘2"
    assert by_target["丙"]["新增缺口"]==0 and by_target["丙"]["合选核验"]=="资源可行"
    assert all(r["修复减预防"] is None for r in take(result,"分用途报价"))
    assert "甲+丙" in result[TITLE]["summary"]
    revised=run(FUNDS,PICK,"经费上限改为100万元。")
    assert next(r for r in take(revised,"增量缺口") if r["保留方案"]=="甲" and r["待加入"]=="乙")["新增缺口"]==0
    assert run(FUNDS,PICK,"经费上限改为100万元。","撤销上次变更")[TITLE]==result[TITLE]


def test_two_prices_for_one_segment_are_compared_but_cannot_be_combined():
    result=run(FUNDS,"摘1优先安排修复养护。",sheet=QUOTE.replace("摘2","摘1"))
    quote=next(r for r in take(result,"分用途报价") if r["来源"]=="摘1")
    assert quote["修复减预防"]==15
    row=next(r for r in take(result,"增量缺口") if r["保留方案"]=="乙" and r["待加入"]=="甲")
    assert row["优先保留"] and row["新增缺口"] is None and "重叠" in row["合选核验"]


def test_unbound_or_excluded_choice_does_not_get_a_recommendation():
    for msg in ("摘9优先安排预防养护。","摘1和摘4均优先安排预防养护。","摘1是否优先安排预防养护？"):
        result=run(FUNDS,msg)
        assert not any(r["优先保留"] for r in take(result,"增量缺口"))
    result=run(FUNDS,PICK,"排除甲。")
    assert not any(r["保留方案"]=="甲" for r in take(result,"增量缺口"))


def test_special_funds_separate_work_types_and_never_relabel_as_approved():
    sheet=QUOTE.replace("摘2修复养护","摘2桥梁加固与路面修复").replace("摘4预防养护","摘4护栏升级")
    result=run("请按附单分项目给出专项归属及取舍。",sheet=sheet)
    by_code={r["方案"]:r for r in take(result,"专项分项")}
    assert "桥梁" in by_code["乙"]["候选归口"] and "路面" in by_code["乙"]["候选归口"]
    assert by_code["乙"]["原表PCI"]==92 and by_code["乙"]["拆分金额"] is None
    assert "安全" in by_code["丙"]["候选归口"]
    assert not result[TITLE]["complete"] and "不得重复" in result[TITLE]["summary"]


def test_payment_control_grade_and_verified_quantity_are_distinct():
    sheet=QUOTE.replace("摘1预防养护","统一估算总价").replace("摘2修复养护","按PQI等级控制").replace("摘4预防养护","实测工程量结算")
    result=run("附单方案如何取舍，支付依据和估价误用风险是什么？",sheet=sheet)
    rows={r["方案"]:r for r in take(result,"支付依据")}
    assert "超付" in rows["甲"]["偏差风险"] and "少付" in rows["甲"]["偏差风险"]
    assert "等级" in rows["乙"]["缺件"] and "计量" in rows["丙"]["核验条件"]
    assert all("已付" not in r for r in rows.values())


def test_discontinuous_jobs_cannot_be_called_one_closed_segment():
    result=run("附单按相邻路段比较班组的时序衔接与绕行冲突。")
    row,= [r for r in take(result,"作业衔接") if r["方案"]=="甲+丙"]
    assert row["中间未入选米"]==200 and row["相邻"] is False
    assert row["中间参考行"]=="摘2、摘3" and "恢复" in row["切换条件"]
    assert row["备选次序"]=="摘1→摘4" and "连续" not in row["备选次序"]
    assert not any(r.get("方案")=="甲+乙" for r in take(result,"作业衔接"))


def test_use_reference_territory_not_workload_to_measure_coverage():
    sheet=QUOTE.replace("摘1预防养护","K329900至K330000核查").replace("摘2修复养护","K330000至K330100调查").replace("摘4预防养护","K330200至K330300补测")
    result=run("按附单比较方案。",sheet=sheet)
    rows={r["组合"]:r for r in result[SHEET]["rows"]}
    assert rows["甲"]["假设工作量米"]==8000 and rows["甲"]["未覆盖米"]==0
    assert rows["甲"]["指定区间交集米"]==100 and rows["甲"]["指定范围未覆盖米"]==300
    assert rows["甲+丙"]["指定范围未覆盖米"]==200
    assert rows["甲+丙"]["指定区间交集米"]==200
    assert "指定" in result[SHEET]["summary"]


def test_coverage_handles_holes_overlaps_duplicates_and_missing_units():
    data=deepcopy(DATA)
    data.append(dict(data[0],行号="摘5",年份=2024))
    data.pop(2)
    sheet=QUOTE.replace("摘1预防养护","K329+900至K330+300补测").replace("摘2修复养护","K330000至K330200调查")
    by_id={r["组合"]:r for r in analyze_worksheet("比较方案",data,instructions=sheet)["rows"]}
    assert by_id["甲"]["指定区间交集米"]==300 and by_id["甲"]["指定范围未覆盖米"]==0
    assert by_id["甲"]["指定区间无原表米"]==100
    assert by_id["乙"]["指定区间交集米"]==100 and by_id["乙"]["指定范围未覆盖米"]==200
    assert "指定区间交集米" not in by_id["丙"] and "指定区间交集米" not in by_id["甲+丙"]
    assert by_id["甲+乙"]["指定区间交集米"]==300


def test_provisional_mapping_never_promotes_matched_coverage_or_overlapping_pairs():
    msg="请统计PCI均值，按附单比较，劳力占用优先，覆盖度不能低于8公里。"
    result=run(msg,sheet=QUOTE,provisional=True)
    rows=result[SHEET]["rows"]
    assert len(rows)==3 and all(not r["原表已配对"] and "摘录范围米" not in r for r in rows)
    assert all(r["核验"]!="资源可行" for r in rows)
    assert [r["组合"] for r in rows if r.get("假设目标并列第一")]==["甲"]
    assert "劳力" in result[SHEET]["summary"] and TITLE not in result
    assert result[SHEET]["evidence"]["feasible_count"]==0
    assert not any(k.endswith("均值") for r in result["指标与原表核查"]["rows"] for k in r)


WINDOW = """工作单类型 | 年内交接
建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2027 | 280 | 310 | 3
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
甲 | 280 | 7 | 3 | 2 | 1
乙 | 282 | 10 | 2 | 3 | 3
丙 | 300 | 9 | 2 | 4 | 4"""


def test_incomplete_coverage_produces_carryover_not_a_fake_stage_completion():
    result=run("年末请比较集中与分开作业的工作单，给跨年度衔接建议。",sheet=WINDOW)
    by_label={r["安排"]:r for r in take(result,"跨年衔接")}
    assert by_label["甲"]["至少待续行数"]==3 and by_label["乙"]["至少待续行数"]==1
    assert by_label["丙"]["至少待续行数"] is None and by_label["丙"]["最迟可开工日序"]==298
    assert by_label["乙"]["次年"]==2028 and "复核" in by_label["乙"]["次年动作"]
    assert "乙" in result[TITLE]["summary"] and "甲" in result[TITLE]["summary"]


PROJECTION = """基期摘录 | 指标 | 向后年数
摘1 | RQI | 2
情景 | 年度算法 | 首年参数 | 第二年起逐年参数 | 假定回算绝对误差均值（分） | 假定适用样本覆盖率（%）
甲 | 固定扣分（分） | 1.2 | 0.8 | 1 | 70
乙 | 比例折减（%） | 3 | 2 | 1.1 | 80"""


def test_bound_target_and_changed_base_do_not_silently_extrapolate():
    q="工作单请判断2026年各情景的适用条件。"
    data=[dict(DATA[0],年份=2024,RQI=91),dict(DATA[0],行号="摘2",年份=2023,RQI=92)]
    result=run(q,"基期摘录改为摘2，其他不变。",sheet=PROJECTION,rows=data)
    assert max(r["情景年份"] for r in result[SHEET]["rows"])==2025
    rows=take(result,"目标年边界")
    assert len(rows)==2 and all(r["目标年"]==2026 and r["目标年分值"] is None for r in rows)
    assert rows[0]["尚缺年数"]==1 and "2026" in result[TITLE]["summary"]
    assert not result[TITLE]["complete"]
    updated=run(q,"基期摘录改为摘2，其他不变。","目标年改为2025年。",sheet=PROJECTION,rows=data)
    assert take(updated,"目标年边界")[0]["目标年分值"]==90


@pytest.mark.parametrize("changed",["窗口条件", "增费未核","实际可支配经费未定"])
def test_invalid_sheets_and_missing_receipts_cannot_authorize_comparisons(changed):
    result=run(FUNDS,changed,sheet=QUOTE.replace("上限为 88","上限待定"))
    assert TITLE not in result


def test_declared_overlap_rejects_a_pair_even_when_reference_rows_are_disjoint():
    sheet=QUOTE.replace("摘1预防养护","K329+900至K330+250调查").replace("摘4预防养护","K330200至K330300检查")
    by_id={r["组合"]:r for r in run("按附单比较方案。",sheet=sheet)[SHEET]["rows"]}
    assert "重叠" in by_id["甲+丙"]["核验"]
    assert not by_id["甲+丙"].get("目标优选") and by_id["甲+丙"]["指定区间交集米"]==400


def test_compact_stations_need_unique_both_endpoints_in_the_same_corridor():
    rows=[dict(r,起点m=r["起点m"]-320000,终点m=r["终点m"]-320000) for r in DATA]
    sheet=QUOTE.replace("摘1预防养护","K9900至K10000调查").replace("摘2修复养护","K10000至K10099补测")
    by_id={r["组合"]:r for r in run("按附单比较方案。",sheet=sheet,rows=rows)[SHEET]["rows"]}
    assert by_id["甲"]["指定区间交集米"]==100 and "指定区间交集米" not in by_id["乙"]
    both=rows+[dict(rows[0],行号="摘5",起点m=9900000,终点m=10000000)]
    assert not any("指定区间交集米" in r for r in run("按附单比较方案。",sheet=sheet,rows=both)[SHEET]["rows"])


def test_estimates_for_a_pending_increment_do_not_generate_an_available_balance():
    result=run(FUNDS,PICK,"乙方案另加协调费用，数额待核。")
    pair=next(r for r in take(result,"增量缺口") if r["保留方案"]=="甲" and r["待加入"]=="乙")
    assert pair["新增缺口"] is None and "待核" in pair["合选核验"]
    assert all(r["保留方案"]!="乙" for r in take(result,"增量缺口"))

def test_historical_range_is_not_a_forecast_target():
    data=[dict(DATA[0],年份=2016,RQI=80),dict(DATA[0],行号="摘2",年份=2015,RQI=82)]
    q="请用2015年到2016年的资料做工作单情景推演。"
    result=run(q,sheet=PROJECTION,rows=data)
    assert not any(r.get("核查项")=="目标年边界" for a in result.values() for r in a["rows"])
    updated=run(q,"请推演到2018年。",sheet=PROJECTION,rows=data)
    assert take(updated,"目标年边界")[0]["目标年分值"]==78


COVER = ("请核对年度计划遗漏，比较方案覆盖率、工时和资源占用。"
         "方案甲为全部四段补入年度计划，假设每段调查工时约7人日、资源占用约1.25万元；"
         "方案乙为仅补入PCI低于93的区段，假设工时约9人日、资源占用约2万元。")
REVISION = "请将方案乙改为仅补入含桥梁构造物的区段，重新比较费用和覆盖。"


def coverage_records(*turns,rows=DATA,query=COVER):
    result=run(query,*turns,sheet="",rows=rows)[TITLE]
    return result, {r["方案"]:r for r in result["rows"] if r["核查项"]=="方案覆盖核算"}


def test_named_coverage_per_segment_and_fixed_quotes():
    orig=deepcopy(DATA)
    first,options=coverage_records()
    full,partial=options["方案甲"],options["方案乙"]
    assert (full["覆盖段数"],full["工时人日"],full["费用万元"])==(4,28,5)
    assert (partial["覆盖段数"],partial["工时人日"],partial["费用万元"])==(2,9,2)
    assert partial["覆盖长度m"]==200 and partial["记录覆盖率%"]==50
    revised,options=coverage_records(REVISION)
    part=options["方案乙"]
    assert (part["覆盖段数"],part["覆盖长度m"],part["记录覆盖率%"])==(1,100,25)
    assert part["工时人日"] is None and part["费用万元"] is None
    assert "另核" in part["费用依据"] and "2万元" in part["费用依据"]
    assert "方案甲" in revised["summary"] and "28人日" in revised["summary"]
    status=[r for r in revised["rows"] if r["核查项"]=="年度计划逐段核对"]
    assert len(status)==4 and all(r["纳入状态"]=="待核" for r in status)
    assert [r["行号"] for r in status if r["本轮拟补入"]=="是"]==["摘2"]
    assert DATA==orig and not first["complete"]
    assert coverage_records(REVISION,"撤销上次修改")[0]==first


def test_enrollment_preserves_rates_but_rechecks_lump_sum_on_equal_count_substitution():
    query=COVER.replace("PCI低于93","PCI低于92")
    _,changed=coverage_records(REVISION,query=query)
    assert changed["方案乙"]["费用万元"] is None
    _,changed=coverage_records(REVISION,query=COVER.replace("假设工时约","假设每段工时约"))
    assert changed["方案乙"]["费用万元"]==2
    _,updated=coverage_records(REVISION,"方案乙工时改为4人日、费用改为8000元。")
    assert (updated["方案乙"]["工时人日"],updated["方案乙"]["费用万元"])==(4,.8)
    _,updated=coverage_records(REVISION,"方案乙费用改为8000元。","方案乙改为只纳入路基段。")
    assert updated["方案乙"]["费用万元"] is None and updated["方案乙"]["工时人日"] is None


@pytest.mark.parametrize("change", [{"构造物":None},{"行号":"摘2"},{"起点m":330000,"终点m":330100},{"年份":2024}])
def test_plan_scope_uncertainty_is_visible_and_never_assigns_unverified_costs(change):
    data=deepcopy(DATA)
    data[0].update(change)
    result,options=coverage_records(REVISION,rows=data)
    assert not result["complete"] and result["warnings"]
    assert options.get("方案乙",{}).get("费用万元") is None
    if "构造物" in change:
        assert options["方案乙"]["待核段数"]==1
        assert options["方案乙"]["覆盖段数"]==1
    else:
        assert options.get("方案甲",{}).get("费用万元") is None


def test_only_explicit_plan_fields_determine_reported_enrollment():
    data=[dict(r,年度计划纳入状态=s) for r,s in zip(DATA,["已纳入","未纳入",None,"拟核准"])]
    result,_=coverage_records(REVISION,rows=data)
    coverage=[r for r in result["rows"] if r["核查项"]=="年度计划逐段核对"]
    assert [r["纳入状态"] for r in coverage]==["原列已纳入","原列未纳入","待核","待核"]
    assert "复核" in coverage[1]["核对建议"]
    assert TITLE not in run("列出PCI",sheet=COVER)


def test_explicit_total_breaks_per_segment_and_incompatible_units_never_transfer():
    q=COVER.replace("资源占用约1.25万元","费用共1.25万元")
    _,arms=coverage_records(query=q)
    assert arms["方案甲"]["工时人日"]==28 and arms["方案甲"]["费用万元"]==1.25
    # A prior per-segment quote cannot remain active when its unit changes.
    _,arms=coverage_records("方案甲工时改为20人时，费用改为2万元/公里。",query=q)
    assert arms["方案甲"]["费用万元"] is None and arms["方案甲"]["工时人日"] is None


def test_multiple_rates_preserve_quantity_basis_and_isolate_whole_quote():
    _,arms=coverage_records(query=COVER.replace("每段调查工时约7人日、资源占用约1.25万元","工时共7人日、每段需12500元"))
    assert (arms["方案甲"]["工时人日"],arms["方案甲"]["费用万元"])==(7,5)
    _,arms=coverage_records(REVISION,"方案乙工时由9人日改为6人日，费用从2万元改为1万元。")
    assert (arms["方案乙"]["工时人日"],arms["方案乙"]["费用万元"])==(6,1)


def test_no_savings_assumed_for_costlier_subset_and_no_coverage_if_unclassified():
    query=COVER.replace("约9人日","约50人日").replace("约2万元","约12万元")
    result,arms=coverage_records(query=query)
    assert arms["方案乙"]["工时减全量人日"]==22 and arms["方案乙"]["费用减全量万元"]==7
    assert "资源受限可先核方案乙" not in result["summary"] and "均未节省" in result["summary"]
    result,arms=coverage_records(REVISION,rows=[dict(r,构造物=None) for r in DATA])
    assert arms["方案乙"]["记录覆盖率%"] is None and arms["方案乙"]["待核段数"]==4
    assert "资源受限可先核" not in result["summary"]
