"""Natural variations of the engineer's one-year, rolling and target commissions."""
import pytest
from tests.agent_v6.test_phase1_workbench import local

from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from pavement_knowledge.agent_v6.planning_text import _PlanConfirmation, workbench_controls

ROUTES = ("G80", "S14", ("G80","G80","广云_G80"), ("S14","S14","新阳东"), ("S14","S14","新阳西"))


@pytest.mark.parametrize("text,route,h,total,cap", [
    ("按广云高速2025年实测，编制2026年一年期养护项目库，专项预算300万元，按高速公路考虑。","G80",1,3000000,None),
    ("广云是高速公路。重新编制2026年300万元年度项目库。","G80",1,3000000,None),
    ("按全部路线编2026年一年期养护项目库，专项预算合计2000万元。按高速公路、已核实的沥青路面试排。",None,1,20000000,None),
    ("按全部高速做2026—2030年五年滚动养护项目库，合计5000万元，每年上限1000万元。",None,5,50000000,10000000),
    ("编广东三条高速2026至2030年五年项目库，五年合计5000万元，每一年都不超过1000万元。",None,5,50000000,10000000),
])
def test_class_mentions_are_not_phantom_route_filters(text, route, h, total, cap):
    args = _route_workbench(text, route_ids=ROUTES, origin=2025)
    assert args["library_years"] == h and args.get("budget_yuan") == total
    assert args.get("annual_budget_yuan") == cap
    assert args["scope"].get("route") == route
    if not route:
        assert args["scope"]["all_segments"]


def test_wrong_road_count_and_unmatched_named_road_require_clarification():
    for text in ("请排未知高速三年养护计划", "为广东七条高速编年度规划", "广云高速与新阳西高速合计500万"):
        with pytest.raises(_PlanConfirmation):
            _route_workbench(text, route_ids=ROUTES, origin=2025)


def test_funding_follow_up_same_survey_and_declared_single_goal():
    for text, score, h in [
        ("现在只按养后平均PQI这个单目标倒推。广东三条高速2026至2030年每一年按可评里程加权的平均PQI都要达到95分，五年最少需要多少资金？",95,5),
        ("这个高速公路养护项目2025年实测，2026到2030年每年可评里程加权平均PQI都不低于95分，五年最低要投多少钱？",95,5),
        ("上轮查到2025年有8634个有效PQI。请仍用这个基年，回到2026年一年期，养后平均PQI至少95.79分。请查最低需要多少钱。",95.79,1),
    ]:
        args = _route_workbench(text, route_ids=ROUTES, origin=2025)
        assert (args["library_years"], args["target_pqi"], args["funding_basis"]) == (h, score, "minimum")
        assert args.get("target_good_rate") is None


def test_dated_caps_and_other_years_exclude_old_example_amount():
    for text, expected in [
        ("请用项目参数编2026至2030年五年养护项目库。五年共4700万元，第二年700万元，其余各1000万元。",7000000),
        ("按五年参数排2026至2030年养护项目库。五年合计4050万元，2027年最多50万元，另外四年各不超过1000万元。"
         "单说清2027年比原来16段、87.3125万元少排哪些段。",500000),
    ]:
        result=workbench_controls(text,origin=2025)
        assert result["annual_caps_yuan"] == [10000000,expected,10000000,10000000,10000000]
        assert result["budget_yuan"] == sum(result["annual_caps_yuan"])


COMPARISON = ("请比较五年总预算三档，2026—2030年全网合计分别是3000万元、5000万元、8000万元，"
              "都是五年合计，单看总额变化，暂不另加年上限。都沿用性能优先、修正S曲线、PQI和参考价。"
              "逐档列实际支出、安排里程、施工段数、2030年路况和未排需求，能多消化哪些次差路？")


def test_only_explicit_distinct_total_scenarios_are_expanded():
    from pavement_knowledge.agent_v6.planning_text import total_trials
    assert total_trials(COMPARISON)==[30000000,50000000,80000000]
    assert total_trials("五年总预算两档，0元和0.35亿元。") == [0,35000000]
    assert total_trials("2026—2030年总预算5000万元，年度上限分别为1000万元、1000万元、500万元。")==[]
    assert total_trials("原来花了90万元，现在年度计划100万元，比较下花费")==[]
    for query in ("总预算两档，分别是500万元、500万元。","五年总预算三档，分别100万、200万。",
                  "试编总预算两档，100万、200万，第二年50万元。","总预算两档，100万元到200万元。"):
        with pytest.raises(_PlanConfirmation):
            total_trials(query)


def test_multi_trial_keeps_prior_annual_caps_out_of_total_only_comparison(local):
    from tests.agent_v6.test_phase1_workbench import chat, create_project, ok, ui_session, PROJECTS
    pid,_=create_project(local)
    sid=ui_session(local,pid)["session_id"]
    chat(local,sid,"编制五年全网项目库，每年限5万元")
    result=chat(local,sid,COMPARISON)["turn"]
    assert result["delivery_status"] != "incomplete"
    trials = [r for r in result["receipts"] if r.get("artifact_kind")=="plan"]
    assert len(trials)==3 and all(r["artifact_id"] in result["deliverables"] for r in trials)
    for total, trial in zip([30000000,50000000,80000000],trials,strict=True):
        m=trial["artifact"]["key_metrics"]
        assert m["total_budget_yuan"] == total and m["spend_yuan"] <= total
        assert m["annual_caps_yuan"] == [None]*5
        assert m["unfunded_units"] >= 0 and m["unfunded_km"] >= 0
    other=[r for r in result["receipts"] if r.get("artifact_kind")=="comparison"]
    assert len(other)==1 and other[0]["l2_rows"]==2 and other[0]["artifact_id"] in result["deliverables"]
    assert ok(local.get(f"{PROJECTS}/{pid}/libraries"))["saved_libraries"]==0

def test_trial_comparison_keeps_spatial_filter_and_refuses_ambiguous_controls():
    from pavement_knowledge.agent_v6.server_v6 import _workbench_plans

    query = "请比较广云高速上行1车道 K86+200至K86+500 五年总预算两档，20万元、40万元。"
    plans = _workbench_plans(query, route_ids=ROUTES, origin=2025)
    assert [plan["budget_yuan"] for plan in plans] == [200000, 400000]
    for plan in plans:
        assert plan["scope"] == dict(route="G80", direction="上行", lane="1", start_m=86200, end_m=86500)
    with pytest.raises(_PlanConfirmation):
        _workbench_plans(query.replace("广云高速", "全网"), route_ids=ROUTES, origin=2025)
    with pytest.raises(_PlanConfirmation):
        _workbench_plans(query + "同时反求平均PQI达到95分的最低投入。", route_ids=ROUTES, origin=2025)


ANNUAL_TRIALS = ("先不倒推。只比较广东七条高速2026年全年预算1500万元、2000万元、3000万元三档，"
                 "都按上面能排出施工段的性能优先方案。分别算施工段数、里程、实际费用、养后平均PQI、"
                 "优良路率和安全待查数。多给1000万元能改善多少？")


def test_yearly_comparison_must_not_treat_the_delta_as_a_fourth_cap_or_minimum_funding(local):
    from pavement_knowledge.agent_v6.server_v6 import _workbench_plans
    from tests.agent_v6.test_phase1_workbench import chat, create_project, ui_session

    text = ANNUAL_TRIALS.replace("广东七条高速", "全网")
    plans = _workbench_plans(text, origin=2025)
    assert len(plans) == 3
    for plan, value in zip(plans, [15_000_000, 20_000_000, 30_000_000], strict=True):
        assert plan["library_years"] == 1 and plan["policy_mode"] == "unified_milp"
        assert plan["budget_yuan"] == value and plan["annual_caps_yuan"] == [value]
    pid, _ = create_project(local)
    result = chat(local, ui_session(local, pid)["session_id"], text)["turn"]
    metrics = [r["artifact"]["key_metrics"] for r in result["receipts"] if r.get("artifact_kind") == "plan"]
    comparison, = [r for r in result["receipts"] if r.get("artifact_kind") == "comparison"]
    assert comparison["status"] == "complete"
    assert all(r["changed_constraints"] == ["budget_yuan"] for r in comparison["l2_preview"])
    assert result["delivery_status"] != "incomplete"
    assert [m["annual_caps_yuan"] for m in metrics] == [[15_000_000], [20_000_000], [30_000_000]]
    assert all(m["total_budget_yuan"] == m["annual_caps_yuan"][0] for m in metrics)
    for bad in ("年度预算100万元、100万元两档", "年度预算100万元、200万元三档",
                "五年计划每年年度预算100万元、200万元两档", "年度预算100万元、200万元两档，首年上限20万元"):
        with pytest.raises(_PlanConfirmation):
            _workbench_plans(bad, origin=2025)


def test_parallel_calendar_and_explicit_cap_guard_are_a_single_commission():
    from pavement_knowledge.agent_v6.server_v6 import _v41_request
    queries = [
        "这版五年计划看板上年度上限为什么是横线？请明确把2026年、2027年、2028年、2029年、2030年上限"
        "分别定为1000万元、1000万元、1000万元、1000万元、1000万元，五年总上限5000万元，再做一版。",
        "我已确认了分年上限。请现在实际重排2026到2030年五年项目库，五年合计不超5000万元，每年不超1000万元。"
        "请逐年列本轮真正用到的上限、拟支出、施工段数和里程，别改为每年5000万元。",
    ]
    for text in queries:
        assert _v41_request(text)
        r = _route_workbench(text, origin=2025)
        assert r["library_years"] == 5 and r["budget_yuan"] == 50_000_000
        assert r.get("annual_caps_yuan", [r.get("annual_budget_yuan")] * 5) == [10_000_000] * 5
    with pytest.raises(_PlanConfirmation):
        _route_workbench("请重排五年，合计5000万，每年1000万元。每年2000万元。", origin=2025)


def test_horizon_after_a_ui_verb_keep_decimals_invalid():
    from pavement_knowledge.agent_v6.guardrails import horizon_in

    assert horizon_in("我点一年期方案", strict=True) == 1
    assert horizon_in("我点五年规划", strict=True) == 5
    for text in ("规划一点五年", "试排三点二年", "试算1.5年", "排零年", "十五点三年"):
        with pytest.raises(ValueError):
            horizon_in(text, strict=True)


def test_reported_tiers_are_observations_not_a_new_commission():
    from pavement_knowledge.agent_v6.planning_text import reported_budget_means

    quote = "我点一年期方案，右边1000万元档平均PQI是95.20，300万元档是95.16。能直接除以8634吗？"
    assert reported_budget_means(quote) == [
        dict(budget_yuan=10000000, display="95.20"), dict(budget_yuan=3000000, display="95.16")]
    assert reported_budget_means("表中 0.1亿元档 PQI均值为96.3，500万元档平均PQI为95.01。")[0]["budget_yuan"] == 10000000
    assert workbench_controls(quote, origin=2025, strict=False) == {}
    for text in ("按1000万元档、300万元档比较平均PQI。", "试编年度预算300万、1000万两档，计算养后平均PQI。",
                 "300万元档目标95分，1000万元档目标96分。", "300万元档平均PCI是95，1000万元档是96。",
                 "300万元档路率是95%，1000万元档是96%。", "年平均PQI是95.2，1000万元档为95，200万元档为91。",
                 "300万元档平均PQI是95，300万元档是96。", "300万元档平均PQI是95%，500万元档是96%",
                 "300万元档平均PQI是101，500万元档是96。", "300万元档平均PQI为95，500万元档是93。最低需要多少资金？"):
        assert not reported_budget_means(text), text


def test_offline_budget_check_is_read_only_and_does_not_bypass_the_private_ingress(local):
    from tests.agent_v6.test_phase1_workbench import BASE, create_project, ui_session, ok
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    url = f"{BASE}/{sid}"
    evidence = ok(local.get(url))["turns"]
    message = "我点一年期方案，1000万元档平均PQI是95.20，300万元档是95.16。为什么？"
    body = dict(message=message, allow_local_review=True, mode="offline")
    review = ok(local.post(url+"/chat", json=body))["local_review"]
    assert review == dict(kind="budget_means", horizon=1, readings=[
        dict(budget_yuan=10000000,display="95.20"),dict(budget_yuan=3000000,display="95.16")])
    bad = local.post(url+"/chat", json=body | dict(message=message+" 联系 demo@example.invalid"))
    assert bad.status_code == 422 and "local_review" not in bad.json()
    legacy = local.post(url+"/chat", json=dict(message=message))
    assert legacy.status_code == 422 and "分·公里·年" in legacy.json()["detail"]
    prior = "2027年从原定1000万元压到700万元，另四年各1000万元。五年总预算4700万元。"
    data = ok(local.post(url+"/chat",json=body | dict(message=prior)))
    assert data["local_review"]["kind"]=="library_selection"
    assert ok(local.get(url))["turns"] == evidence


def test_budget_review_uses_only_the_selected_comparison_and_matches_printed_precision():
    from tests.agent_v6.test_server_v6 import run_node
    run_node(r"""
        import assert from "node:assert/strict";
        import {budgetReviewRows} from "./app/agent_v6/artifact_views.js";
        const plan=(id,budget,mean,metres=3000)=>({artifact_id:id,artifact_kind:"plan",ok:true,
            artifact:{created_turn:2,key_metrics:{decision_version:"v4_1",horizon_years:1,total_budget_yuan:budget,
              yearly_panel:[{year:2026,mean_pqi_exact:mean,evaluated_m:metres}]}}});
        const c={artifact_id:"c",artifact_kind:"comparison",l2_preview:[{baseline:"b",alternative:"a"}]};
        const items=[plan("a",10000000,95.204123),plan("b",3000000,95.12),plan("z",3000000,95.16),c];
        const s={turns:[{turn:2, receipts:items},{turn:3,receipts:[]}],selected_turn:2};
        const q={horizon:1,readings:[{budget_yuan:10000000,display:"95.20"},{budget_yuan:3000000,display:"95.16"}]};
        const r=budgetReviewRows(s,q);
        assert.deepEqual(r.map(x=>x.verdict),["一致","与本轮不符"]);
        assert.equal(r[1].mean,95.12);assert.equal(r[0].metres,3000);assert.equal(r[1].year,2026);
        assert.equal(budgetReviewRows({...s,selected_turn:3},q).length,0);
        assert.equal(budgetReviewRows(s,{...q,horizon:5}).length,0);
        assert.equal(budgetReviewRows(s,{...q,years:[2027]}).length,0);
        assert.equal(budgetReviewRows(s,{...q,years:[2026]}).length,2);
        assert.equal(budgetReviewRows(s,{...q,readings:[q.readings[0],{budget_yuan:123,display:"90"}]}).length,0);
        items[0]=plan("a",10000000,95.195);
        assert.equal(budgetReviewRows(s,q)[0].verdict,"一致","round exactly as the dashboard does");
        items[0]=plan("a",10000000,null,0);
        assert.equal(budgetReviewRows(s,q)[0].verdict,"缺可评数据");
        items[0]=plan("a",10000000,95.20);
        c.l2_preview.push({baseline:"a",alternative:"z"});
        assert.equal(budgetReviewRows(s,q).length,0,"same budget for two versions is ambiguous");
    """)
