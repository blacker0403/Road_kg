from pavement_knowledge.agent_v5.orchestration_v5_5.operation_windows import analyze_operations


def units():
    return [dict(行号=f"行{i}", 路线="S9", 方向="上行", 车道="左", 年份=2025,
                 起点m=a, 终点m=b, PCI=90-i) for i, (a,b) in enumerate([(0,90),(90,180),(210,300)])]


def test_scope():
    assert not analyze_operations("列出历年路况", units(), instructions="比较封道方式")["applicable"]
    assert not analyze_operations("只核对分期投资利息", [])["applicable"]


def test_named_costs():
    q = "比较交通组织，借用对向车道方案费用35万元，工期12天；分段半幅封闭方案费用21万元，工期18天。"
    x = analyze_operations(q, units(), followups=["借对向车道费用改为37万元"], instructions="工期2天")
    assert "多16万元" in x["summary"] and "短6天" in x["summary"]
    assert not x["complete"]
    assert "多14万元" in analyze_operations(q, [], followups=["借对向车道费用改为37万元","恢复原方案"])["summary"]


def test_group_boundaries():
    q = "工序合并或分期施工如何比选？合并节省4万元，连续封闭增加1天；分批间隔2天"
    x = analyze_operations(q, units())
    segments = [r for r in x["rows"] if r["核查项"]=="逐段核验"]
    assert "相接" in segments[1]["衔接"] and "空档30米" in segments[2]["衔接"]
    assert "节省4万元" in x["summary"] and "间隔2天" in x["summary"]


def test_resource_only():
    sheet = {"complete":True,"rows":[dict(组合=k, 工作=w, 核验=v, 负担=b, 负担单位="人时")
             for k,w,v,b in [("东","短时封闭","资源可行",2),("西","半幅通行","负担超限",1)]]}
    x = analyze_operations("病害调查如何保障应急通行？", units(), worksheet=sheet)
    assert "东" in x["summary"] and "人时" in x["summary"]
    assert any(r.get("核验")=="负担超限" for r in x["rows"])
    assert not x["complete"]


def test_event():
    x = analyze_operations("活动期需要半幅封闭，如何比选保通方案？", units())
    assert len([r for r in x["rows"] if r["核查项"]=="组织方案"])==2
    assert "活动" in x["summary"] and "占道" in x["summary"]


def test_dependency():
    x = analyze_operations("通行中断对关键路径有何影响？恢复8天", [], followups=["恢复调整为11天"])
    assert "11天" in x["summary"] and "时差" in x["summary"]


def test_cost_scope_and_dependency():
    sheet = {"rows":[dict(顺延减调度万元=1.5,顺延范围米=700,计费依据="敏感性假设")]}
    x = analyze_operations("工序延误，插排还是顺延？", units(), worksheet=sheet)
    item = next(r for r in x["rows"] if r["核查项"]=="调度费用")
    assert item["顺延范围米"]==700 and item["顺延减调度万元"]==1.5


def test_do_not_promote_infeasible_or_infer_from_scores():
    sheet = {"rows":[dict(组合="甲",工作="半幅通行",核验="负担超限"),
                     dict(组合="乙",工作="短时封闭",核验="资源可行")]}
    x = analyze_operations("应急通行安排", units(), worksheet=sheet)
    assert "甲" not in x["summary"]
    assert x==analyze_operations("应急通行安排", [dict(r,PCI=0) for r in units()], worksheet=sheet)


def test_unrelated_amounts_and_missing_cost():
    x = analyze_operations("交通组织，借对向车道工期为9天；半幅封闭费用为6万元，工期12天。预算为18万元。", [])
    assert "短3天" in x["summary"]
    assert x["rows"][0]["费用万元"] is None


def test_staggered_order():
    sheet = {"rows":[dict(顺序="北→南",占用天数=7,窗口余量天=-2,绕行成本万元=3)]}
    x = analyze_operations("错峰施工比选", units(), worksheet=sheet)
    assert x["rows"][0]["窗口余量天"]==-2
    assert "先排除" in x["summary"]


def test_interface_sequences_distinguish_rework_from_traffic_closure():
    q="比较桥梁伸缩缝与路面加铺的工序安排，交代成品保护、工期和交通干扰。"
    x=analyze_operations(q,units())
    plans={v["方案"]:v for v in x["rows"] if v["核查项"]=="接口时序"}
    assert set(plans)=={"先桥后路","先路后桥","分段搭接"}
    assert "返工" in plans["先路后桥"]["成品风险"]
    assert all(p["占道依据"] and p["前置条件"] for p in plans.values())
    assert not x["complete"] and "应急" in x["summary"]


def test_multi_discipline_work_compares_incompatible_and_shared_windows():
    x=analyze_operations("交安设施与路面养护合并一次施工还是分开做？比较交通干扰。",units())
    choices=[v for v in x["rows"] if v["核查项"]=="协同施工"]
    assert len(choices)==2 and all(v.get("适用条件") and v.get("干扰来源") for v in choices)
    assert "分开" in x["summary"] and "共用" in x["summary"]


def test_no_unverified_duration_for_protection_of_finished_work():
    x=analyze_operations("病害层位未知，多病害处治工序组合如何保护已修部位并减少通行干扰？",units())
    parts=[v for v in x["rows"] if v["核查项"]=="接口时序"]
    assert len(parts)>=2 and all(v.get("成品风险") and v.get("工期依据") for v in parts)
    assert all(v.get("工期天") is None for v in parts)
