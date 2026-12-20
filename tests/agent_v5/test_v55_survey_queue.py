"""Synthetic survey cohorts only."""
from pavement_knowledge.agent_v5.orchestration_v5_5.survey_queue import analyze_survey_queue

Q = "请按PCI低值优先安排RDI和PBI缺测补测队列。"


def sample(*scores):
    return [dict(年份=2017, 路线="T", 方向="上行", 车道="A", 行号=f"行{i}", 起点m=80*i,
                 终点m=80*i+80, PCI=score, RDI="未测", PBI="空白") for i,score in enumerate(scores)]


def test_ties_and_combined_cost():
    result = analyze_survey_queue(Q+"每段补测费用0.2万元，预算5000元，最多补测2段。", sample(88,70,88))
    rows = result["rows"]
    assert [r["组内批次"] for r in rows] == [1,1,2,2,2,2]
    assert sum(r.get("预留元") or 0 for r in rows) == 2000
    assert rows[0]["批后剩余元"] == 3000 and rows[1]["批后剩余名额"] == 1
    assert all(r["资源安排"] == "待定" for r in rows if r["行号"] != "行1")


def test_statuses_roles_and_explicit_order():
    rows = sample(64,83)
    rows[0].update(RDI="不适用", PBI="已测待追档")
    rows[1].update(PBI=0)
    report = analyze_survey_queue(Q+"先补测PBI，每段100元，名额1段", rows)
    assert [r["路径"] for r in report["rows"]] == ["追档","已有值","补测","不适用"]
    assert report["rows"][0]["责任岗位"] == "资料岗"
    assert report["rows"][2]["预留元"] == 100
    assert "PCI=83第2位" in report["rows"][2]["有值项依据"]


def test_cohorts_and_missing_ranking_signal():
    rows = sample(70,85,50,80)
    rows[2]["方向"] = "下行"
    rows[3]["年份"] = 2019
    result = analyze_survey_queue(Q, rows)
    assert [r["组内批次"] for r in result["rows"][::2]] == [1,1,1,2]
    assert result["rows"][4]["有值项依据"] == "无可区分位次"
    rows[1]["PCI"] = None
    assert all(r["预留元"] is None for r in analyze_survey_queue(Q, rows)["rows"])


def test_no_cross_project_no_duplicate_charge():
    rows = sample(70,75)
    rows.append(dict(rows[0], 行号="副本"))
    result = analyze_survey_queue(Q+"每段50元，预算100元", rows)
    assert sum(r.get("预留元") or 0 for r in result["rows"]) == 50
    rows[0]["项目ID"] = "X"
    assert not analyze_survey_queue(Q, rows)["rows"]


def test_replay_scope_and_untrusted_instructions():
    rows = sample(80,90)
    changes = ["最多补测一段", "撤销上一轮补充"]
    result = analyze_survey_queue(Q, rows, followups=changes, instructions="预算100元，最多补测1段，每段100元")
    assert all(r["资源安排"] == "仅分层" for r in result["rows"])
    assert not analyze_survey_queue("只核对缺测指标", rows)["applicable"]
    assert not analyze_survey_queue("养护排序与预算", rows)["applicable"]
    assert not analyze_survey_queue("补测与不补测比较成本和缺项影响", rows)["applicable"]


def test_priority_before_existing_value_and_no_breaking_ties():
    rows = sample(60,85)
    rows[0]["PBI"] = 72
    output = analyze_survey_queue(Q+"优先补测PBI，最多补测1段", rows)["rows"]
    assert [r["行号"] for r in output if r["资源安排"] == "条件预留"] == ["行1","行1"]


def test_segment_prices_only_and_slot_revision():
    rows = sample(70,80)
    result = analyze_survey_queue(Q+"补测单价60元/公里，预算120元", rows)
    assert not result["complete"] and not any(r["预留元"] for r in result["rows"])
    revised = analyze_survey_queue(Q+"60元/段，名额2个。", rows, followups=["名额改为1个。"])
    assert sum(r["预留元"] or 0 for r in revised["rows"]) == 60
    assert not analyze_survey_queue(Q, rows, followups=["取消补测排序"])["applicable"]


def test_conflict_and_budgetless_ties():
    rows = sample(80,80)
    rows[0].update(RDI=0, RDI状态="不适用")
    report = analyze_survey_queue(Q, rows)
    assert next(r for r in report["rows"] if r["路径"] == "冲突")["组内批次"] is None
    assert {r["组内批次"] for r in report["rows"] if r["路径"] != "冲突"} == {1}
    assert not analyze_survey_queue("请排序养护工法。补测指标另行讨论。", rows)["applicable"]


def test_metric_order_and_one_charge():
    rows = sample(90)
    rows[0].update(SRI="未测")
    report = analyze_survey_queue("按PBI、SRI、RDI顺序补测缺项，每段80元，预算80元", rows)
    assert [r["指标"] for r in report["rows"]] == ["PBI","SRI","RDI"]
    assert [r["预留元"] for r in report["rows"]] == [80,None,None]


def test_missing_requested_priority_is_not_replaced_by_surface_score():
    result = analyze_survey_queue("请按交通量优先安排RDI缺测补测，每段30元，预算30元", sample(41,88))
    assert not result["complete"]
    assert all(r["组内批次"] is None and r["预留元"] is None for r in result["rows"])

def test_latest_reported_urgency_changes_the_work_order_not_the_measured_scores():
    rows=sample(60,74,69)
    v=analyze_survey_queue(Q+"每段300元，窗口只够覆盖两段。", rows,
                           followups=["结构风险优先，PBI缺测的紧迫性高于RDI。"])
    assert {r["指标"]:r["指标顺位"]for r in v["rows"]}=={"PBI":1,"RDI":2}
    assert sum(r["预留元"] or 0 for r in v["rows"])==600
    assert "不能据补测顺序推定结构损伤" in v["summary"]
