import json
from copy import deepcopy

from pavement_knowledge.agent_v5.orchestration_v5_5.scenario_checks import analyze_scenarios


def row(i,year=2030,start=3000,**scores):
    return {"行号":f"摘{i}","路线":"私有线路","管理段":"内部资料","方向":"上行","车道":"A",
            "起点m":start,"终点m":start+150,"长度m":150,"年份":year,**scores}


def solve(q,rows,*updates):
    before=deepcopy(rows)
    r=analyze_scenarios(q,rows,followups=updates)
    assert r["applicable"]
    assert rows==before
    assert "私有" not in json.dumps(r["evidence"],ensure_ascii=False)
    json.dumps(r,allow_nan=False)
    return r


def test_statement_scope_and_mileage_error():
    r=solve("相邻段起点3150至3210这600m范围做加密检测",[row(1)])
    assert r["rows"][0]["桩差米"]==60
    assert r["rows"][0]["声称长度米"]==600
    assert not r["complete"]
    r=solve("K3+020至K3+170共150米。",[row(1)])
    assert r["rows"][0]["起点偏移米"]==20
    assert not r["complete"]


def test_single_year_vs_observed_only_mean():
    rows=[row(1,PQI=97),row(2,2031,PQI="空白"),row(3,2032,PQI=93),row(4,2033,PQI=91)]
    r=solve("以2030年完整PQI数据做基准，或以2031至2033三年均值做基准。",rows)
    assert r["rows"][-1]["可用年均值分"]==92
    assert r["rows"][-1]["完整期均值分"] is None
    assert "2031" in r["summary"] and not r["complete"]


def test_numeric_bands_do_not_invent_categories_or_boundary_rules():
    rows=[row(1,PCI=70),row(2,start=3150,PCI=50),row(3,start=3300,PCI=79)]
    r=solve("PCI处置阈值划在60、70、80三档。",rows)
    assert [x["数值位置"] for x in r["rows"]]==["等于70","低于60","70与80之间"]
    assert not r["complete"]
    assert solve("PCI处置阈值划在60、70、80三档。",rows,"PCI处置阈值改为65、75、85。")["rows"][0]["数值位置"]=="65与75之间"


def test_adjacency_not_a_mean_or_another_lane():
    rows=[row(1,RQI=90),row(2,start=3150,RQI=89),dict(row(3,start=3150,RQI=55),车道="B")]
    r=solve("假设摘1段RQI从90骤降至80。",rows,"摘1段RQI改为82。")
    assert len(r["rows"])==1
    assert r["rows"][0]["假设减邻段分"]==-7
    assert r["rows"][0]["假设减原值分"]==-8
    assert r["rows"][0]["原值分"]==90


def test_missing_trigger_is_not_reverse_engineered():
    r=solve("根据PQI推算何时触发预防养护介入。",[row(1,PQI=92),row(2,2032,PQI=93)])
    assert not r["complete"]
    assert r["rows"][0]["年均变化分"]==0.5
    assert "阈值" in r["summary"]


def test_rate_interval_preserves_real_year_spacing_and_later_edits():
    rows=[row(1,PQI=90,PCI=88),row(2,2033,PQI=84,PCI=89)]
    r=solve("假设性能衰减速率比原路面低约10%至25%。",rows,"衰减速率改为降低20%到30%。")
    q=next(x for x in r["rows"] if x["指标"]=="PQI")
    assert q["假设年衰减下界分"]==1.4 and q["假设年衰减上界分"]==1.6
    assert "2031" in r["summary"]
    assert next(x for x in r["rows"] if x["指标"]=="PCI")["假设年衰减下界分"] is None


def test_elapsed_cycles_are_strict_and_same_segment():
    rows=[row(1,PCI=85),row(2,2034,PCI=87),row(3,2034,start=3150,PCI=91)]
    r=solve("定期检测周期为每两年一轮，超两个周期未更新。",rows)
    assert r["rows"][0]["时滞周期"]==2 and not r["rows"][0]["超过周期限制"]
    assert r["rows"][0]["后续已有记录"]
    r=solve("定期检测周期为每两年一轮，超两个周期未更新。",rows,"周期改为每一年一轮，以2036年为核查时点。")
    assert r["rows"][0]["时滞周期"]==6


def test_two_bases_costs_and_unequal_horizon():
    rows=[row(1,PQI=80,PCI=70),row(2,2031,PQI=79,PCI=72)]
    r=solve("假设养护成本为每百米三万元，两年跟踪检测费为每百米一万元。以2030年竣工值为基期，或以2031年值为基期外推。",rows)
    assert "4.5万元" in r["summary"] and "1.5万元" in r["summary"]
    assert not r["complete"]
    assert any(x.get("变化分")==2 for x in r["rows"])


def test_unrelated_request_is_not_claimed():
    assert not analyze_scenarios("列出PCI原值",[row(1,PCI=90)])["applicable"]


def test_missing_metric_is_not_a_refresh_and_current_year_is_per_unit():
    rows=[row(1,PCI=83),row(2,2036,PCI="空白"),row(3,2036,3150,PCI=90)]
    r=solve("核实时效，PCI定期检测周期为每两年一轮，超两个周期未更新。",rows)
    assert r["rows"][0]["本单元最近年"]==2030
    assert r["evidence"]["stale_units"]==1


def test_declared_length_correction_supersedes_prior_claim():
    q="相邻段起点3150至3210这600m做检测。"
    r=solve(q,[row(1)],"长度更正为60米，桩号不变。")
    assert not any(x.get("声称长度米")==600 for x in r["rows"])
    assert "相差540" not in r["summary"]


def test_latest_threshold_is_scenario_only_and_revised_trigger_is_not_missing():
    rows=[row(1,PQI=90),row(2,2031,PQI=89),row(3,2032,PQI=91)]
    r=solve("请以PQI推算何时触发预防养护介入。",rows,"假设PQI触发阈值为90分。")
    assert "90" in r["summary"] and "89" in r["summary"]
    assert r["rows"][0]["假设阈值分"]==90
    assert r["rows"][0]["观测期内最低分"]==89
    assert r["rows"][0]["走势反转"]


def test_unrelated_table_missing_keys_does_not_claim_question():
    assert not analyze_scenarios("说明工程量来源",[{"序号":"01"}])["applicable"]


def test_same_start_different_extent_is_a_scope_mismatch():
    r = solve("K3+000至K3+100共100米。", [row(1)])
    assert not r["complete"] and r["rows"][0]["终点偏移米"] == -50


def test_numeric_spans_group_together_across_serializations():
    rows = [row(1, PCI=80), row(2, 2035, start=3000.0, PCI=82)]
    r = solve("PCI检测周期为每一年一轮，超两个周期未更新。", rows)
    assert r["evidence"]["stale_units"] == 0


def test_choosing_a_window_retains_missingness_and_actual_denominator():
    rows=[row(1,PQI=95),row(2,2031,PQI=None),row(3,2032,PQI=90),row(4,2033,PQI=88)]
    q="以2030年完整PQI数据做基准，或以2031至2033三年均值做基准。"
    r=solve(q,rows,"选择三年均值做基准。")
    assert r["rows"][-1]["选定基准"]=="窗口均值" and r["rows"][-1]["选定完整基准分"] is None
    assert "指定" in r["summary"] and "89" in r["summary"]
    r=solve(q,rows,"选择三年均值做基准。","改用2030年为基准。")
    assert r["rows"][-1]["选定基准"]=="单年" and r["rows"][-1]["选定完整基准分"]==95


def test_explicit_aftercare_anchor_never_takes_an_observation_from_before_the_chosen_year():
    q="以2030年竣工值为基期，或以2031年值为基期外推，比较口径。"
    rows=[row(1,PCI=95),row(2,2031,PCI=90)]
    a=solve(q,rows,"以2031年值为基期。")
    assert "指定2031年" in a["summary"] and "缺少后续" in a["summary"]
    assert all(z["对照用途"]=="基期前变化" for z in a["rows"] if z["核查项"]=="端点变化")
    b=solve(q,rows,"以2030年竣工值为基期。")
    assert "指定2030年" in b["summary"] and b["rows"][0]["对照用途"]=="自基期起实测变化"
