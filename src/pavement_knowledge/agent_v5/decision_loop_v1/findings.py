"""Local, claim-bound explanation of an autonomous turn. Full evidence remains in the workbench."""
from ..library_allocation import STRATEGIES
from . import AUDIT, TRACE


def finding(name, d, value):
    if name == AUDIT:
        message = f"本轮采用{d['model_name']}。{d['reason']}"
        if d["latest_count"]:
            message += (f"最近一期共同实测 {value('latest_count'):,} 对，平均绝对误差最低的是{d['lowest_mae']['name']}，"
                        f"均方根误差最低的是{d['lowest_rmse']['name']}。")
        return "模型回看", message
    if name == TRACE:
        message = f"已回查 {value('year')} 年备选窗口和原表位置。"
        if d["treatment_id"]:
            message += f"{d['methods'][0]['name']}在该单元仍缺试算参数。"
        if d["verified_rules"]:
            message += "可展开查看候选工法的审核规则和条文出处。"
        else:
            message += "现有条件不足以直接确定工法。"
        if d["possible_causes"]:
            message += "已根据原表病害列出可能原因和调查项目。"
        if d["survey_options"] and not d["treatment_id"]:
            message += "可按附录 B 逐项核查调查条件与备选技术。"
        return ("参数核对" if d["treatment_id"] else d["category"]+"样例"), message
    review = d["decision_review"]
    message = review["diagnosis"]["summary"]
    if d["static_comparison"]:
        message += "本轮按实测起点做静态比较，未推算下一年。"
    if d["selected_available"]:
        message += (f"按“{STRATEGIES[d['strategy']]}”试排，拟安排 {value('scheduled_sections'):,} 个施工段，"
                    f"预计用款 {value('spend_yuan','元')/10000:,.2f} 万元。")
        if review["remaining_yuan"] is not None:
            message += f"限额与支出的差额为 {value('decision_review.remaining_yuan','元')/10000:,.2f} 万元。"
        if review["envelope"]["min_gap_km_year"] is not None and not review["envelope"]["unassessed"]:
            message += f"方案路率缺口 {value('decision_review.final.shortfall_km_year','公里·年'):,.3f} 公里·年。"
            if review["envelope"]["min_gap_km_year"] > 1e-7:
                message += f"当前候选集的缺口下界为 {value('decision_review.envelope.min_gap_km_year','公里·年'):,.3f} 公里·年。"
        if review["accepted"]:
            message += (f"相对原试排，支出变动 {value('decision_review.delta.spend_yuan','元')/10000:+,.2f} 万元，"
                        f"均值缺口变动 {value('decision_review.delta.mean_gap_score_km_year','分·公里·年'):+,.2f} 分·公里·年。")
        elif len(review["steps"]) > 1:
            message += "本轮调整没有带来更优的可行组合，保留原试排。"
        if review.get("recovery_test"):
            from .feedback import recovery_summary
            message += recovery_summary(review,value)
    else:
        message += f"保留 {value('demand_count'):,} 条需求，未将未试排的金额当成零支出。"
    if (review["requests"] and review["requests"][0]["kind"] == "parameters"
            and review["diagnosis"]["code"] in ("coverage","mixed","no_eligible_sections")):
        first = review["requests"][0]
        message += (f"有 {value('decision_review.requests.0.units'):,} 条需求可优先核对{first['name']}参数，"
                    "补齐后还须重新筛查。")
    else:
        message += review["diagnosis"]["action"]
    if d.get("previous_review",{}).get("parameters_changed"):
        from .feedback import comparison
        message += comparison(d,value)
    return "决策建议", message
