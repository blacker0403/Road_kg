import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.unit_scenarios import analyze_unit_scenarios as price


def row(i, **changes):
    return {**dict(行号=f"摘{i}", 方向="上行", 年份=2031, 路线="S1", 车道="A",
                   起点m=2000+i*200, 终点m=2200+i*200, 长度m=200, PCI=91-i), **changes}


def select(result, kind):
    return [r for r in result["rows"] if r["核查项"] == kind]


def test_clipped_area_and_ratio():
    result = price("针对摘1区段K2+250至K2+350，净宽3米，修补单价20元/㎡，计量比例25%。", [row(0), row(1)])
    total, = select(result, "方案对照")
    assert (total["覆盖米"], total["面积平方米"], total["费用元"]) == (100, 75, 1500)
    assert select(result, "分段试算")[0]["费用元"] == 1500


@pytest.mark.parametrize("scope", ["针对摘8", "针对摘0，K2+200至K2+400", "计量比例130%", "计量比例-20%", "K2+100至K2+800"])
def test_bad_scope_never_falls_back_to_all(scope):
    result = price(f"{scope}，净宽3米，修补单价20元/㎡。", [row(0), row(1)])
    assert result["warnings"] and not result["rows"] and result["evidence"]["owns_unit_costs"]


def test_direction_revisions_are_exclusive_and_do_not_copy_scores():
    result = price("假设上下行对称，修补单价88元/m²。", [row(0), row(1)],
                   followups=["调整为下行40元/㎡、上行60元/㎡。"])
    details = select(result, "假设面积费用")
    assert len(details) == 4 and sum(r["每米宽费用元"] for r in details) == 40000
    assert all(r["PCI"] is None for r in details if r["对称假设"])
    assert not select(result, "方案对照") and not result["complete"]


def test_annual_caps_are_not_compared_to_cumulative_cost():
    result = price("年度预算上限9万元，方案甲2032年施工每米300元，方案乙推迟到2033年，"
                   "单价400元/米，2032年另追加2万元。", [row(0)],
                   followups=["年度预算上限从9万元调整为7万元。"])
    annual = select(result, "年度费用")
    assert [(r["年份"], r["费用元"], r["余额元"]) for r in annual] == [(2032,60000,10000),(2032,20000,50000),(2033,80000,-10000)]
    a, b = select(result, "累计费用")
    assert b["费用元"] == 100000 and b["较首项差额元"] == 40000 and "余额元" not in b


def test_recurring_rate_is_not_a_third_option():
    result = price("全段K3+000到K11+000，方案一立即对K4至K7实施，每公里2万元；"
                   "方案二推迟到2035年，每公里3万元。日常养护年费用每公里0.5万元。", [])
    a, b = select(result, "累计费用")
    assert (a["一次费用元"], b["一次费用元"], b["日常年费用元"]) == (60000,90000,15000)
    assert b["费用元"] is None and result["warnings"]


def test_change_is_bound_to_segment_and_quoted_area():
    result = price("第一段申请将修补变更为翻建；第二段申请增加罩面300平方米。资金总限额为8万元，"
                   "修补综合单价假设为每平方米12元，翻建综合单价假设为每平方米30元，罩面综合单价假设为每平方米20元。", [row(0),row(1)])
    original, revised, extra = select(result, "变更分项")
    assert (original["每米宽费用元"], revised["每米宽费用元"], extra["费用元"]) == (2400,6000,6000)
    assert revised["费用元"] is None and not result["complete"]


def test_shared_rate_then_one_direction_revised_and_undo():
    q = "按假设的下行对称数据比较双向拆分，养护单价30元/㎡，宽度4米。"
    original = price(q, [row(0)])
    assert sum(r["费用元"] for r in original["rows"]) == 48000
    revision = "下行单价改为50元/m²"
    result = price(q,[row(0)],followups=[revision])
    assert sum(r["费用元"] for r in result["rows"]) == 64000
    assert price(q,[row(0)],followups=[revision,"撤销上次修改"]) == original
    cancelled = price(q,[row(0)],followups=["上下行不对称"])
    assert all(r["方向"]=="上行" for r in cancelled["rows"])


@pytest.mark.parametrize("bad", ["下行改为-50元/㎡", "下行40元/米", "下行40元/吨", "下行40元/㎡、下行60元/㎡"])
def test_directional_invalid_rate_cannot_inherit_or_mix_units(bad):
    result = price("上下行对称，养护单价30元/㎡，宽度4米。", [row(0)], followups=[bad])
    assert not result["rows"] and result["warnings"]


def test_same_year_combines_once():
    result = price("年度预算20万元，方案甲2032年施工每百米2万元，方案乙2032年每公里25万元，2032年追加500元。", [row(0)])
    assert [r["费用元"] for r in select(result, "年度费用")] == [40000,50500]


def test_approved_release_is_bounded_by_uncommitted_balance():
    from pavement_knowledge.agent_v5.orchestration_v5_5.scenario_checks import analyze_scenarios
    r = analyze_scenarios("预算批复为8万元，原编计划数为13万元。方案一压缩至批复额度，方案二整体延至下年度执行。", [])
    a,b = select(r,"资金调整")
    assert a["可释放上限万元"]==0 and b["可释放上限万元"]==8
    assert b["实际可调剂万元"] is None


def test_one_linear_rate_is_clipped_before_length_multiplication():
    result = price("仅对K2+120至K2+320，单价每米80元。",[row(0),row(1)])
    total, = select(result, "方案对照")
    assert (total["覆盖米"],total["费用元"])==(200,16000)


def test_single_area_rate_without_label_retains_width_coefficient():
    result = price("仅算摘1，单价20元/平方米。",[row(0),row(1)])
    total, = select(result,"方案对照")
    assert total["每米宽费用元"]==4000 and total["费用元"] is None


def test_recurrent_comparison_reports_known_difference():
    result = price("全段K30+000至K42+000，方案一对K32至K38立即实施，每公里9万元；"
                   "方案二等到2036年，每公里12万元。日常养护年费用每公里0.4万元。", [])
    a,b = select(result,"累计费用")
    assert b["一次费用差额元"]==180000 and b["日常年费用元"]==24000


def test_directional_score_requires_valid_score_unit():
    result = price("上行60元/平方米，净宽3米。", [row(0,PCI单位="千克")])
    item, = select(result,"假设面积费用")
    assert item["PCI"] is None and item["费用元"]==36000


def test_direction_widths_and_partial_geometry_never_share_one_width():
    q = "上行60元/㎡、下行20元/㎡，上行宽度3米、下行宽度5米。"
    result = price(q,[row(0),row(0,方向="下行"),row(1)])
    assert [r["费用元"] for r in result["rows"]] == [36000,36000,20000]
    assert result["warnings"] and "不一致" in result["summary"]


def test_bad_shared_amount_is_not_signed_positive():
    result = price("上下行对称，养护单价-6元/㎡，净宽3米。",[row(1)])
    assert not result["rows"] and result["warnings"]


def test_duplicate_added_cost_requires_verification():
    result = price("年度预算20万元，方案甲2032年施工每百米2万元，方案乙2032年每公里25万元，"
                   "2032年追加500元，2032年追加500元。", [row(0)])
    assert not select(result,"累计费用") and "重复" in result["summary"]
