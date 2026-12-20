"""Independent illustrations of allocation arithmetic and conditional budget bounds."""
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate


def segment(i, length, score):
    return dict(行号=f"甲{i}",年份=2026,方向="下行",路线="S302",车道="B",起点m=i,终点m=i+length,
                长度m=length,路面="沥青",PCI=score,PQI=88,RQI=93)


ROWS = [segment(0,100,78),segment(100,100,80),segment(200,200,80)]
QUERY = "可调剂总额为70万元，比较按PCI从低到高优先分配与按长度比例均摊，列出差值和锁定额。"


def choice(q,*changes,rows=ROWS):
    values=dict(_calculate(q,list(changes),rows,""))
    return values.get("年度资金约束与分配",dict(rows=[],summary=""))


def test_priority_is_conditional_conserves_total_and_honours_reversed_order():
    old=choice(QUERY)
    assert [r["优先情景元"] for r in old["rows"]]==[700000,0,0]
    v=choice(QUERY,"改成按PCI从高到低优先分配，调剂总额改为60万元。")
    records=v["rows"]
    assert [r["优先情景元"] for r in records]==[0,200000,400000]
    assert [r["优先减均摊元"] for r in records]==[-150000,50000,100000]
    assert all(r["已锁定元"] is None for r in records)
    assert "上限" in v["summary"] and "假设" in v["summary"]


def test_missing_score_prevents_priority_but_preserves_area_independent_length_share():
    g=choice(QUERY,rows=[segment(0,100,None),segment(100,200,65)])["rows"]
    assert [z["按长度均摊元"] for z in g]==[233333.33,466666.67]
    assert all(z["优先情景元"] is None for z in g)


def test_overlapping_or_repeated_yearly_units_cannot_double_the_denominator():
    for other in (dict(ROWS[0],年份=2025),segment(20,80,71)):
        assert not any(r.get("按长度均摊元") is not None for r in choice(QUERY,rows=[*ROWS,other])["rows"])


def test_cost_pressure_reports_bound_when_quote_per_section_is_missing():
    q=("原总预算900万元，新增投入400万元，总预算不变。可将两项各缩减25%养护面积，"
       "也可将后一项推迟到次年，涨价系数约6%。比较资金缺口和跨期成本。")
    result=choice(q,rows=[])
    a,b=result["rows"]
    assert a["等比例可释放上界万元"]==225 and a["未弥补下界万元"]==175
    assert b["当年所需释放万元"]==400 and b["临界涨价额万元"]==24
    assert b["临界次年费用万元"]==424 and b["实际释放万元"] is None
    assert "线性" in result["summary"] and "固定" in result["summary"]


def test_survey_queue_respects_distinct_cost_and_capacity_constraints():
    q=("RDI和PBI缺测，给出补测优先顺序。每段费用约1.5万元，窗口最多覆盖三段，"
       "检测预算上限为3万元。")
    v=choice(q,rows=[dict(z,PQI=p)for z,p in zip(ROWS,[90,78,80])])
    by_basis={metric:[r for r in v["rows"] if r.get("排序指标")==metric] for metric in ("PCI","PQI")}
    assert [z["行号"] for z in by_basis["PQI"] if z["窗口内"]]==["甲100","甲200"]
    assert [z["行号"] for z in by_basis["PCI"] if z["窗口内"]]==["甲0"]
    assert all(z["同分待选名额"]==1 for z in by_basis["PCI"][1:])
    assert by_basis["PQI"][-1]["计划费用万元"]==3


def test_survey_does_not_schedule_already_measured_units_or_consume_a_fake_budget():
    r=choice("RDI补测优先顺序，每段费用为2万元，检测窗口只够覆盖两段。",
             rows=[dict(ROWS[0],RDI=98),*ROWS[1:]])
    assert {z["行号"]for z in r["rows"]}=={"甲100","甲200"}
    assert {z["计划费用万元"]for z in r["rows"]}=={4}
    assert "未核" in r["summary"]


def test_budget_activations_require_a_valid_scope_and_cannot_invent_a_new_rate():
    # An unpriced row and a row with invalid mileage cannot silently divide the pool.
    with_missing=choice(QUERY,rows=[dict(ROWS[0],方向=None),*ROWS[1:]])
    assert not any(r.get("按长度均摊元") is not None for r in with_missing["rows"])
    # An explicit alternative amount needs a decision, not the first number.
    uncertain=choice(QUERY,"可调剂总额为40万元或50万元，目前待定。")
    assert not any(r.get("按长度均摊元") is not None for r in uncertain["rows"])

def test_two_conditional_asset_budgets_keep_the_reserve_and_reconcile_cents():
    rows=[dict(z,构造物=t) for z,t in zip(ROWS,["路基","桥梁","桥梁"])]
    q="路面、桥梁、隧道跨类别资金分配，列最低和弹性投入。总预算为7万元。"
    f="隧道按假设全线长度占比12.5%预留。"
    items=choice(q,f,rows=rows)["rows"]
    groups={s:[r for r in items if r["方案"]==s] for s in ("按实列长度","剩余等分")}
    assert all(len(rs)==3 and sum(round(r["条件金额元"]*100) for r in rs)==7000000 for rs in groups.values())
    grouped={r["类别"]:r for r in groups["按实列长度"]}
    assert grouped["隧道"]["条件金额元"]==8750 and grouped["隧道"]["原表长度米"] is None
    assert grouped["桥梁"]["原表长度米"]==300 and grouped["桥梁"]["最低维持元"] is None
    assert grouped["路面"]["条件金额元"]==15312.5
    assert all(r["条件金额元"] is None for r in choice(q.split("总预算")[0],f,rows=rows)["rows"])
    assert choice(q,f,"撤销上次补充",rows=rows)["rows"]==[]


def test_tunnel_reserve_requires_an_explicit_assumption_and_no_overlap():
    rows=[dict(z,构造物=t) for z,t in zip(ROWS,["路基","桥梁","桥梁"])]
    q="路面、桥梁、隧道资金比例分配，隧道占5%。"
    assert not choice(q,rows=rows)["rows"]
    for bad in ([*rows,rows[0]], [*rows,dict(rows[0],构造物="其他",年份=2017)]):
        assert not choice(q,"按隧道长度占比8%预留。",rows=bad)["rows"]
    assert not choice(q,"隧道按120%预留。",rows=rows)["rows"]
