"""Scoped summaries must never be computed over only a browser page."""
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v6.forecast_view import select_forecast


META = dict(as_of_year=2025, horizon_years=2, metric="PQI")


def row(name, previous, first, second, length=100):
    return dict(route="S14", route_code="S14", route_name=name, section=None,
                segment_id="sample", start_m=10, end_m=10+length, baseline_pqi=previous,
                historical=[dict(year=2025, pqi=previous)] if previous is not None else [],
                reason=None, yearly=[dict(year=2026, pqi=first), dict(year=2027, pqi=second)])


def test_route_summary_and_point_range_use_all_matching_metres_and_keep_source_index():
    rows = [row("东段", 92, 80, 79), *[row("西段", 93, 90, 88) for _ in range(16)],
            row("西段", 65, 60, 50, 400)]
    before = deepcopy(rows)
    chosen, view = select_forecast(rows, META, route_id="S14", route_name="西段", forecast_year=2027)
    assert len(chosen) == view["total_segments"] == 17
    assert view["cohort_summary"]["yearly"][0]["mean"] == 84
    assert view["score_ranges"][-1] == dict(year=2027, low=50, high=88)
    assert view["cohort_summary"]["n"] == 17 and view["aggregation_basis"] == "length_m"
    assert chosen[-1]["artifact_row_index"] == 17 and rows == before
    assert "西段" in view["scope_label"]
    assert select_forecast(rows, META, route_id="S14")[1]["total_segments"] == 18
    assert select_forecast(rows, META, route_name="东段", query="不存在")[1]["cohort_summary"]["n"] == 0


@pytest.mark.parametrize("year,risk,expected", [(2026, "drop90", [1]), (2026, "drop80", [3]),
                                                (2027, "drop80", [0, 1]), (2027, "drop90", [2])])
def test_new_crossing_uses_adjacent_years_and_never_counts_a_missing_predecessor(year, risk, expected):
    rows = [row("东", 80, 80, 79), row("东", 90, 89, 70), row("西", None, 90, 89),
            row("西", 81, 79, 60), row("西", None, 78, 65)]
    chosen, view = select_forecast(rows, META, forecast_year=year, risk=risk)
    assert [r["artifact_row_index"] for r in chosen] == expected
    assert view["cohort_summary"]["n"] == len(expected)


def test_decline_is_local_and_does_not_hallucinate_an_annual_point():
    rows = [row("东", 80, 80, 79), row("东", 90, 89, 70), row("西", None, 88, 89)]
    rows.append(dict(rows[0], reason="no_model_support", yearly=[]))
    chosen, view = select_forecast(rows, META, forecast_year=2027, sort_decline=True)
    assert [r["annual_decline"] for r in chosen] == [19, 1, -1, None]
    assert view["missing_reasons"] == {"no_model_support": 1}
    assert view["forecastable_segments"] == 3
    for opts in ({"forecast_year": 2025}, {"forecast_year": 2028}, {"risk": "other"}):
        with pytest.raises(ValueError):
            select_forecast(rows, META, **opts)


def test_forecast_filter_removes_old_project_legend_and_updates_kpis():
    from tests.agent_v6.test_server_v6 import run_panel
    run_panel(r"""
        document.createElementNS = (_,tag) => document.createElement(tag);
        const yearly = [{year:2026,pqi:78}], rec = {route:"S14",route_name:"东段",baseline_pqi:81,
           historical:[{year:2025,pqi:81}],yearly,annual_decline:3};
        const summary = n => ({n,baseline_mean:81,historical:[],yearly:[{n,year:2026,mean:78}]});
        const metrics = {metric:"PQI",as_of_year:2025,horizon_years:1,cohort_summary:summary(81),
            total_segments:81,forecastable_segments:81,route_mapping:[
              {route:"S14",route_code:"S14",route_name:"东段"},{route:"S14",route_code:"S14",route_name:"西段"}]};
        const a={artifact_id:"test",artifact_kind:"forecast",metrics,l2_preview:[rec]};
        let called=0;
        renderPanel(root,"forecast",{panels:["forecast"],turns:[{turn:1,receipts:[a]}]},{
          artifactPage:async(id,params)=>{
            assert.equal(params.route_id,"S14");assert.equal(params.route_name,"东段");called++;
            return {rows:[rec],offset:0,total:31,forecast_view:{scope_label:"S14 东段",cohort_summary:summary(31),
              total_segments:31,forecastable_segments:31,score_ranges:[{year:2026,low:70,high:83}]}};
          }});
        const route = root.all().find(n=>n.attrs["aria-label"]==="筛选预测路线与管养分段");
        assert.ok(route); assert.equal(route.children.length,3);
        route.value=route.children[1].value;route.events.change();
        await new Promise(r=>setTimeout(r,0));
        assert.equal(called,1);
        assert.match(root.text(),/东段.*31/);assert.doesNotMatch(root.text(),/全项目均值/);
        for (const key of ["本年新跌破 80","本年新跌破 90","按预测年降幅","70","83"]) assert.ok(root.text().includes(key),key);
    """)



def test_annual_section_rollup_reconstructs_every_full_length_mean():
    rows = [row("东段", 92, 81, 79), row("西段", 96, 94, 82, 200), row("西段", 80, 68, 50, 400)]
    rows.append(dict(rows[0], reason="missing_baseline",yearly=[],baseline_pqi=None))
    _, view = select_forecast(rows, META)
    branches = view["section_forecasts"]
    assert [(r["route_name"],r["evaluated_m"],r["count"],r["total"]) for r in branches] == [
        ("东段",100,1,2),("西段",600,2,2)]
    for j, annual in enumerate(view["cohort_summary"]["yearly"]):
        assert sum(r["evaluated_m"]*r["means"][j] for r in branches)/700 == pytest.approx(annual["mean"])
    _, east = select_forecast(rows, META, route_name="东段")
    assert len(east["section_forecasts"])==1
    assert east["section_forecasts"][0]["means"]==[81,79]
    _, missing = select_forecast([rows[-1]], META)
    assert missing["section_forecasts"][0]["means"] == [None,None]
    _, fallback = select_forecast([dict(rows[0],end_m=None),*rows[1:]],META)
    assert fallback["aggregation_basis"]=="unit_count"
    assert all(r["evaluated_m"] is None for r in fallback["section_forecasts"])
    assert fallback["section_forecasts"][1]["means"][1] == 66
