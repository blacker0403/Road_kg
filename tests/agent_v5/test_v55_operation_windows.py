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


def test_asset_label_is_not_a_bridge_work_order():
    q = "附件构造物含桥梁。工序要求护栏更换先于路面加铺，比较共用窗口与分开实施。"
    x = analyze_operations(q, [dict(units()[0], 构造物="桥梁")], instructions="先桥后路")
    assert "先桥" not in str(x) and "伸缩缝" not in str(x)
    plans = [r for r in x["rows"] if r["核查项"] == "协同施工"]
    assert len(plans) == 2 and all(r["前置关系"] == "护栏→加铺" for r in plans)
    assert all(r["移交核对"] and r["干扰来源"] for r in plans)


def test_shared_window_does_not_create_a_precedence_or_ignore_sheet():
    x = analyze_operations("排水与路面施工共用窗口还是分开实施？比较交通干扰。", [],
                           worksheet={"rows": [dict(组合="A", 工作="占道施工", 核验="资源可行")]})
    assert any(r.get("组合") == "A" for r in x["rows"])
    plans = [r for r in x["rows"] if r["核查项"] == "协同施工"]
    assert len(plans) == 2 and all(r["前置关系"] == "未指定" for r in plans)


def test_lane_options_apply_only_explicit_common_constraints():
    q = ("车道封闭窗口上限8小时，最低通行净宽3.5米，导改费预算6万元。"
         "方案A封闭右车道，封闭时长9小时，剩余净宽3.7米，导改费42000元；"
         "方案B占道6小时，剩余净宽3.2米，导改费7万元。")
    x = analyze_operations(q, [], followups=["方案B导改费改为5万元"], instructions="方案A导改费1万元")
    a, b = [r for r in x["rows"] if r["核查项"] == "占道约束"]
    assert (a["窗口余量小时"], a["净宽余量米"], a["费用余量万元"]) == (-1, .2, 1.8)
    assert (b["窗口余量小时"], b["净宽余量米"], b["费用余量万元"]) == (2, -.3, 1)
    assert "超窗" in x["summary"] and "净宽不足" in x["summary"] and not x["complete"]


def test_lane_cost_conflicts_and_missing_limits_stay_unknown():
    x = analyze_operations("占道方案甲导改费3万元，导改费5万元；方案乙净宽3米，工期5天。项目预算20万元。", [])
    a, b = [r for r in x["rows"] if r["核查项"] == "占道约束"]
    assert a["导改费万元"] is None and b["净宽余量米"] is None
    assert b["占道小时"] is None and b["费用上限万元"] is None


def test_reversed_sequence_preserves_other_explicit_dependencies():
    x = analyze_operations("工序要求护栏先于加铺，排水先于加铺。比较共用窗口与分开施工。", [],
                           followups=["调整为先加铺再更换护栏。"])
    plan = next(r for r in x["rows"] if r["核查项"] == "协同施工")
    assert set(plan["前置关系"].split("、")) == {"加铺→护栏", "排水→加铺"}


def test_different_modes_do_not_form_a_single_unnamed_closure():
    x = analyze_operations("借道封闭4小时，导改费3万元；半幅封闭8小时，导改费2万元。", [])
    plans = {r["方案"]: r for r in x["rows"] if r["核查项"] == "占道约束"}
    assert set(plans) == {"借道", "半幅"}
    assert plans["借道"]["占道小时"] == 4 and plans["半幅"]["导改费万元"] == 2


def test_missing_window_and_unit_rates_do_not_create_totals():
    x = analyze_operations("封闭右车道，方案甲占道时长4小时，导改费2万元/天。方案乙占道时长6小时。", [])
    a, b = [r for r in x["rows"] if r["核查项"] == "占道约束"]
    assert a["导改费万元"] is None and b["窗口余量小时"] is None


def test_daily_impact_and_independent_traffic_charges_are_never_added_as_same_unit():
    text=("比较占道和交通组织。方案丁占道工期3天，日均影响车辆约4000辆次，通行能力折减系数0.75，"
          "上游渐变段长度75m、作业区长度800m、下游渐变段长度90m。"
          "方案戊工期5天，日均影响2500辆次，临时标志标线费用约2.8万元。")
    x=analyze_operations(text,[],followups=["方案戊工期改为4天。"])
    a,b=[r for r in x["rows"] if r["核查项"]=="工期累计影响"]
    assert a["累计影响辆次"]==12000 and b["累计影响辆次"]==10000
    assert a["三段合计米"]==965 and b["三段合计米"] is None
    assert a["按保留比例的损失天"]==.75 and a["按损失比例的损失天"]==2.25
    assert b["标志标线元"]==28000 and a["标志标线元"] is None
    assert "安全净空" in x["summary"] and "方案戊" in x["summary"] and not x["complete"]


def test_daily_costs_never_bind_a_project_total_to_a_rate():
    q="补测需占道。A方案需封闭路肩4天，日均延误成本3000元。B方案工期3天，延误成本2万元。"
    rows=[r for r in analyze_operations(q,[])["rows"] if r["核查项"]=="工期累计影响"]
    assert len(rows)==2 and rows[0]["累计延误成本元"]==12000 and rows[1]["累计延误成本元"] is None


def test_work_dependencies_with_a_cycle_do_not_imply_a_valid_sequence():
    x=analyze_operations("排水先于加铺，加铺先于标线，标线先于排水。比较共用窗口和分开施工。",[])
    assert "循环" in x["summary"] and not x["complete"]
    assert not any(r.get("核查项")=="协同施工" for r in x["rows"])


def test_reverse_requirements_in_one_message_need_a_resolution():
    x=analyze_operations("标线先于排水，排水先于标线。比较共用窗口和分开施工。",[])
    assert "相互前置" in x["summary"] and not x["complete"]


def test_impact_classes_by_segment_preserve_resource_and_coverage_boundaries():
    sheet={"complete":False, "rows":[
        dict(组合="甲",工作="全段封道",核验="资源可行",通行影响初筛="高，须有替代通道"),
        dict(组合="乙",工作="分段限速",核验="资源可行",通行影响初筛="中，需核剩余容量"),
        dict(组合="丙",工作="夜间补测",核验="资源可行",通行影响初筛="若夜间流量较低可减轻干扰，需核照明和许可"),
        dict(组合="丁",工作="全段封道",核验="超限",通行影响初筛="高，须有替代通道")]}
    data=units()
    data[0]["构造物"]="桥梁"
    q="对三段比较作业方式，列出逐段通行影响分级和取舍。"
    x=analyze_operations(q,data,worksheet=sheet)
    segments=[r for r in x["rows"] if r["核查项"]=="逐段核验"]
    assert len(segments)==3
    for r in segments:
        assert "甲高" in r["通行影响分级"] and "乙中" in r["通行影响分级"]
        assert "丙" in r["通行影响分级"] and "待核" in r["通行影响分级"]
        assert "丁" not in r["通行影响分级"] and "未分派" in r["覆盖依据"]
    assert "桥面" in segments[0]["现场核对"] and "照明" in x["summary"]
    assert x==analyze_operations(q,[dict(r,PCI=0) for r in data],worksheet=sheet)
    assert not x["complete"] and "实际延误" in x["summary"]
    assert not any("通行影响分级" in r for r in analyze_operations("按工序分批实施",data,worksheet=sheet)["rows"])


def test_trade_windows_compare_each_package_and_pair_without_converting_man_hours():
    q = "三项交叉作业，路面复测、交安设施调整、绿化修剪。比较并行和错开时的断道要求。"
    x = analyze_operations(q, units(), worksheet={"rows":[{"组合":"丁","工作":"分段施工","核验":"资源可行",
                                                          "资源":500,"资源单位":"工时"}]})
    jobs = {r["专业作业"]:r for r in x["rows"] if r["核查项"]=="工序占道"}
    pairs = [r for r in x["rows"] if r["核查项"]=="工序组合"]
    assert set(jobs)=={"路面检测","交安设施","绿化"}
    assert all(r["占道要求"] and r["移交核对"] and r["占道小时"] is None for r in jobs.values())
    assert len(pairs)==3 and all("错开" in r["同作业面"] and r["分区并行条件"] for r in pairs)
    assert all(r["串行净小时"] is None and r["分区并行净小时"] is None for r in pairs)
    assert any(r.get("组合")=="丁" for r in x["rows"])
    assert "工时" in x["summary"] and "工期" in x["summary"]
    assert not x["complete"]


def test_package_precedence_chain_cannot_be_parallelized_even_between_nonadjacent_jobs():
    q = ("路面补测占道2小时，排水施工占道3.5小时，绿化修剪占道1小时。"
         "路面补测先于排水，排水先于绿化。按工序比较并行和错开的占道时间。")
    x = analyze_operations(q,[])
    pairs = [r for r in x["rows"] if r["核查项"]=="工序组合"]
    assert sorted(r["串行净小时"] for r in pairs)==[3,4.5,5.5]
    assert all(r["分区并行净小时"] is None and "前置" in r["分区并行条件"] for r in pairs)
    assert "6.5小时" in x["summary"] and "布撤" in x["summary"]
    assert "绿化" in x["summary"]


def test_package_time_edits_are_local_and_ambiguous_or_rate_values_remain_unknown():
    q = "交安设施占道4小时，绿化占道5小时。比较两道工序错开或并行的窗口。"
    def pair(*turns):
        return next(r for r in analyze_operations(q,[],followups=turns)["rows"] if r["核查项"]=="工序组合")
    row = pair("绿化占道改为2小时")
    assert (row["串行净小时"],row["分区并行净小时"])==(6,4)
    assert pair("绿化占道改为2小时","撤销上次修改")["串行净小时"]==9
    assert pair("绿化占道2小时，绿化占道3小时")["串行净小时"] is None
    assert pair("交安设施占道改为5小时/天")["串行净小时"] is None
    assert pair("交安设施占道时间待核")["串行净小时"] is None


def test_intersection_needs_explicit_user_jobs_and_no_cycle():
    for q in ("分开统计路面和交安设施的原值", "比较断道窗口，路面检测有两支班组", "我是路面养护岗的，比较绿化修剪的断道窗口"):
        x=analyze_operations(q,units(),instructions="绿化修剪占道2小时，排水占道4小时，路面补测占道2小时")
        assert not any(r["核查项"]=="工序组合" for r in x["rows"])
    x=analyze_operations("路面补测先于排水，排水先于绿化，绿化先于路面补测。比较并行方案。",[])
    assert any(r["核查项"]=="依赖冲突" for r in x["rows"])
    assert not any(r["核查项"]=="工序组合" for r in x["rows"])
