"""Compare two verified turns, and answer focused follow-ups without recalculating the network."""
from . import AUDIT, REVIEW, TRACE


def focus(text):
    if any(s in text for s in ("敏感性","恢复比例降低","效果打折","恢复效果差","效果不及预期","效果没那么好","效果低于预期")):
        return "recovery"
    if "agent" in text.lower() and any(s in text for s in ("干了什么","做了什么","做了哪些","起了什么作用","有什么贡献")):
        return "actions"
    if any(word in text for word in ("为什么选这个工法","为什么换工法","为什么改工法","换了哪些工法","为什么换成这个工法")):
        return "changes"
    if "模型" in text and any(s in text for s in ("为什么选","为什么用","为何选","为何用","怎么选","怎么确定")):
        return "models"
    if "达标里程" in text and any(s in text for s in ("变","增加","减少","多少","对照","比较","逐年")):
        return "mileage"
    for topic, phrases in (
        ("previous", ("对比上次","和上次比","相比上次","相比上轮","比上轮","和上一轮比","补录前后","补完有用吗")),
        ("requests", ("先补什么","先补哪","优先补什么","优先补哪","先核对什么","先复核哪","为什么先补","为什么补录","补哪些参数")),
        ("changes", ("为什么这样调","为什么这么调","为什么采纳","为什么拒绝","为什么没采纳","为何采纳","为什么停止","多花的钱","多花了多少","为什么多花","多花钱值得吗")),
        ("models", ("选模依据","选这个模型","回看误差","为什么选马尔可夫","为什么选负指数")),
        ("funding", ("预算花不完","预算用不完","资金花不完","还有结余","追加预算有用吗","加钱有用吗","钱够吗","哪些年份超","受限年度","缺口为什么","为什么还有缺口"))):
        if any(term in text for term in phrases):
            return topic


def previous_turn(previous, data):
    """Expose only comparable totals. A model, scope or horizon change breaks the comparison."""
    prior = next(r.result for r in previous.receipts if r.tool_name == REVIEW)
    if any(prior[k] != data[k] for k in ("project_id","data_version","origin","horizon","route_id","metric","decay_model")):
        return None
    def totals(r):
        final = r["decision_review"]["final"] or {}
        return dict(paired=r["comparison"]["paired_units"], pending=r["pending_count"],
                    funded=final.get("funded_units"), spend_yuan=final.get("spend_yuan"),
                    gap_km_year=final.get("shortfall_km_year"), mean_gap=final.get("mean_gap_score_km_year"))
    return dict(turn=previous.turn_idx, source_digest=prior["selection_digest"],
                parameters_changed=prior["parameter_version"] != data["parameter_version"],
                prior=totals(prior), current=totals(data))


def recall(turn, previous, topic):
    """Bind the explanation to the exact earlier tool output. Do not create or promote a new plan."""
    tools = {AUDIT, REVIEW, TRACE} if topic=="actions" else {AUDIT} if topic=="models" else (
        {REVIEW, TRACE} if topic=="requests" else {REVIEW})
    reuse_receipts(turn, previous, topic, tools)


def reuse_receipts(turn, previous, topic, tools):
    turn.review_focus, turn.review_source_turn = topic, previous.turn_idx
    for r in previous.receipts:
        if r.tool_name in tools:
            turn.receipts.append(r.model_copy(update=dict(execution_mode="archived_query", cached_reuse=True,
                reused=True, source_execution_mode=r.execution_mode, elapsed_ms=0.)))
            turn.execution_modes[r.receipt_id] = "archived_query"
            turn.reused.append(r.tool_name)


def comparison(d, value):
    pair = d.get("previous_review")
    if not pair:
        return "没有同一范围、规划期、质量指标和预测模型的上轮结果可供比较。"
    def pair_value(which, key):
        return value("previous_review."+which+"."+key)
    text = ("项目参数已更新。" if pair["parameters_changed"] else "") + (
        f"同年有两类可计价方案的单元由 {pair_value('prior','paired'):,} 个变为 {pair_value('current','paired'):,} 个，"
        f"待核由 {pair_value('prior','pending'):,} 个变为 {pair_value('current','pending'):,} 个。")
    if all(pair[k]["spend_yuan"] is not None for k in ("prior","current")):
        text += (f"试排支出从 {pair_value('prior','spend_yuan')/10000:,.2f} 万元变为 "
                 f"{pair_value('current','spend_yuan')/10000:,.2f} 万元。")
    else:
        text += "其中有一轮未取得资金方案，无法比较支出。"
    return text+"两次设置间的变化只作对照。"


def recovery_summary(r, value):
    p = r.get("recovery_test")
    if not p:
        return "本轮没有新增采用且具备可用 PCI 恢复区间的工法，未对效果作额外假设。"
    key = "decision_review.recovery_test."
    text = (f"将{p['name']}的 PCI 恢复比例从 {value(key+'configured'):.2%} 调至参考下限 {value(key+'lower'):.2%}，"
            f"两套计划分别保持原选项，建议相对原试排的路况改善增量由 "
            f"{value('decision_review.delta.score_km_year','分·公里·年'):+,.3f} 变为 "
            f"{value(key+'fixed_gain','分·公里·年'):+,.3f} 分·公里·年。")
    if p["reselection"]:
        text += (f"在下限情景重新比选，采用该工法的单元从 {value(key+'proposed_count'):,} 个变为 "
                 f"{value(key+'reselection.count'):,} 个。")
    else:
        text += p["issue"]
    return text+"请核对本地养护前后检测资料。下限情景只作对照。"


def explain(topic, d, value):
    r = d["decision_review"]
    if topic == "previous":
        return "与前次建议对照", comparison(d, value)
    if topic == "recovery":
        return "工法效果敏感性", recovery_summary(r, value)
    if topic == "requests":
        if not r["requests"]:
            return "下一步", r["diagnosis"]["action"]
        q = r["requests"][0]
        prefix = ("这批单元在同一年度已有一类可计价方案，补齐另一类参数后可以重新筛选。"
                  if q["kind"]=="parameters" else "先按原始评定记录核对原因，再选择可行工法。")
        text = (f"{q['name']}涉及 {value('decision_review.requests.0.units'):,} 个单元。"
                +prefix+"优先核对"+"、".join(q["fields"])+"。")
        for i, task in enumerate(r["requests"]):
            if task["kind"] != "survey" or not task.get("at_stake_km_year"):
                continue
            path = f"decision_review.requests.{i}."
            if i:
                text += f"另外，{task['name']}涉及 {value(path+'units'):,} 个单元，需核对"+"、".join(task["fields"])+"。"
            text += (f"这类调查涉及的路率缺口上界为 {value(path+'at_stake_km_year','公里·年'):,.3f} 公里·年，"
                     "只用于安排调查，不能当作预计改善量。")
            break
        return "优先复核", text
    if topic == "funding":
        probe = r["funding_test"]
        cause = r["diagnosis"]["summary"]
        if probe and probe["status"]=="tested":
            if probe["identified"]:
                if probe["exceeded_hold"]:
                    cause += "对照支出超过原试排金额，本轮未采用。"
                elif r["diagnosis"]["code"]!="funding":
                    cause += "诊断对照不纳入建议。"
                if probe["exceeded_years"]:
                    cause += "对照支出超出年度上限的年份为"+"、".join(
                        str(value(f"decision_review.funding_test.exceeded_years.{i}")) for i in range(len(probe["exceeded_years"])))+" 年。"
                if probe["exceeded_total"]:
                    cause += "对照还超过了规划期总额。" if probe["exceeded_years"] else "对照超过了规划期总额。"
            else:
                cause += "单独解除资金限制后，未发现需要超出原资金上限才能取得的改善。"
        elif probe:
            cause += probe["note"]
        if r["envelope"]["min_gap_km_year"]:
            cause += f"按现有工法，即使解除资金限制，路率缺口仍至少有 {value('decision_review.envelope.min_gap_km_year','公里·年'):,.3f} 公里·年。"
        return "资金与缺口", cause+r["diagnosis"]["action"]
    if not r["final"]:
        return "调整依据", r["diagnosis"]["summary"]+r["diagnosis"]["action"]
    if topic == "mileage":
        if not any(x["evaluated_m"] for x in d["targets"]):
            return "达标里程", "本轮缺少有效评定长度，暂时无法比较达标里程。"
        text = (f"按各组分界累计，达标里程从原试排的 {value('decision_review.base.passed_km_year','公里·年'):,.3f} 公里·年"
                f"变为 {value('decision_review.final.passed_km_year','公里·年'):,.3f} 公里·年。"
                f"支出变动 {value('decision_review.delta.spend_yuan','元')/10000:+,.2f} 万元。")
        changed = any(abs(x["original_passed_m"]-x["passed_m"])>1e-5 for x in d["targets"])
        text += ("各组各年的达标里程均未变化。" if not changed else
                 "部分分组或年度有变化。超出本组目标的里程不抵扣其他分组或年度的缺口。")
        return "达标里程", text+"可展开原分析的逐年里程与支出对照。"
    if not r["accepted"]:
        return "调整依据", "没有采纳额外调整。"+r["stop"]
    text = ""
    if topic == "actions":
        text = f"我在原试排基础上调整了 {value('decision_review.changes.total'):,} 个单元的工法或实施安排。"
    text += (f"相对原试排，支出变动 {value('decision_review.delta.spend_yuan','元')/10000:+,.2f} 万元，"
            f"路率缺口变动 {value('decision_review.delta.shortfall_km_year','公里·年'):+,.3f} 公里·年，"
            f"均值缺口变动 {value('decision_review.delta.mean_gap_score_km_year','分·公里·年'):+,.3f} 分·公里·年。")
    if r["changes"]["examples"]:
        change = r["changes"]["examples"][0]
        before,after = change["before"] or "未安排",change["after"] or "未安排"
        text += (f"涉及单元最多的调整是从{before}改为{after}，"
                 f"共 {value('decision_review.changes.examples.0.units'):,} 个单元。可展开核对样例曲线。")
    if d["strategy"]=="quality" and abs(r["delta"]["shortfall_km_year"])<1e-7 and r["delta"]["mean_gap_score_km_year"]<0:
        text += "路率缺口持平，均值缺口缩小。按达标偏好，先比路率，再比均值，最后比较费用现值。"
    if r["delta"]["spend_yuan"]>0 and abs(r["delta"]["shortfall_km_year"])<1e-7:
        text += "增加支出未进一步缩小路率缺口。若只看这项目标，可按原支出复算。"
    return "调整依据", text+r["stop"]
