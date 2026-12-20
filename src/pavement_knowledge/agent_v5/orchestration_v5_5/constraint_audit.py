"""Independently reconcile active user amendments and structured local receipts.

This check neither imports the calculation tools nor interprets their prose.
Only exact subjects with explicit replacement values participate in the audit.
"""
from __future__ import annotations

import math
import re

from .comparison_scope import reserve_priority


_SHEET = "工作单与情景试算"
_SCENARIO = "基准与假设对照"
_ID = r"[甲乙丙丁戊己庚辛壬癸A-Z](?:\+[甲乙丙丁戊己庚辛壬癸A-Z])?"
_VALUE = r"\d+(?:\.\d+)?"
_UNIT = r"万元|亿元|万|元|标准车道小时|小时|工时|人时|人·天|人天|人日|工日|车次|组|天|日|行|分|米|%|％"
# Consume a complete affirmative assignment. A figure mentioned as context,
# a proposed alternative or a quoted old value is not an amendment.
_ASSIGN = re.compile(
    rf"(?:请)?(?:把|将)?(?:本轮|本次)?(?P<subject>.+?)"
    rf"(?:(?:从|由){_VALUE}(?:{_UNIT})?)?"
    rf"(?:改为|改成|调整为|调整至|调至|降至|提高至|变更为|设为|控制在|不超过|不得超过)"
    rf"(?P<number>{_VALUE})(?P<unit>{_UNIT})?(?:以内|之内|以匹配.*)?"
)
_LABEL = re.compile(rf"(?:安排|方案|情景)?({_ID})(?:方案|安排|情景)?的?(.+)")
_TARGETS = {"经费余量":("余量",max), "效果优先":("效果",max), "通行影响优先":("负担",min), "劳力占用优先":("负担",min),
            "资源节约优先":("资源",min), "资金效率优先":("单位资源效果",max)}


def _number(x):
    return type(x) in (int,float) and math.isfinite(x)


def _same(a,b):
    return _number(a) and _number(b) and math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-8)


def _clauses(requests):
    for request in requests:
        for clause in re.split(r"[，,。；;\n]",request):
            yield re.sub(r"\s+","",clause)


def _bound(subject, row, first):
    """Yield the actual column and its dimension, or None for unrelated scopes."""
    if "组合" in row:
        if subject in {"资金上限","经费上限","预算上限","预算","资源上限","可支配经费上限"}:
            return "资源上限",row.get("资源单位")
        if subject in {"负担上限","额外负担上限",row.get("负担单位")}:
            return "负担上限",row.get("负担单位")
    if "安排" in row:
        global_fields = {"每日可用班组上限":("每日班组上限","组"),"每日班组上限":("每日班组上限","组"),
                         "最迟交件日序":("最迟交件日序","日"),"最早开工日序":("最早开工日序","日")}
        if subject in global_fields:
            return global_fields[subject]
    if "年度" in row and "支出" in row and subject == f"{row['年度']}年新增额度":
        return "新增",row.get("金额单位")
    if row.get("核查项")=="局部情景":
        ref = str(row.get("来源","")).split("、")[0]
        if ref and subject in (ref+"的"+str(row.get("指标")),ref+str(row.get("指标"))):
            return "假设值分","分"
    m = _LABEL.fullmatch(subject)
    if not m:
        return None
    code,field = m.groups()
    if row.get("组合")==code:
        if field in {"费用","预算","经费","资源"}:
            return "资源",row.get("资源单位")
        if field in {"负担","效果"}:
            return field,row.get(field+"单位")
    if row.get("安排")==code:
        if field in {"开工日序","作业天数","复核天数","每日班组数","覆盖行数"}:
            return field,{"每日班组数":"组","覆盖行数":"行","开工日序":"日"}.get(field,"天")
    if row.get("方案")==code and "支出" in row:
        year = row.get("年度")
        if field=="占用天数":
            return field,"天"
        if year is not None and first is not None:
            period = {0:("首年支出","第一年支出"),1:("第二年支出","次年支出"),2:("第三年支出",)}
            if field==f"{year}年支出" or field in period.get(year-first,()):
                return "支出",row.get("金额单位") or row.get("单位")
    return None


def _amendments(clauses,rows):
    changes = [m for clause in clauses if (m:=_ASSIGN.fullmatch(clause))]
    if not changes:
        return ""
    first = min((r["年度"] for r in rows if "支出" in r and _number(r.get("年度"))),default=None)
    for r in rows:
        bound = {}
        for m in changes:
            target = _bound(m["subject"],r,first)
            if target:
                bound[target] = m
        for (field,unit),m in bound.items():
            given = {"万":"万元","％":"%"}.get(m["unit"],m["unit"])
            if given and unit and given!=unit:
                return f"{m['subject']}变更单位为{given}，表中单位为{unit}，须统一后复算。"
            actual = r.get(field)
            if actual is None and field=="负担上限" and r.get("核验")!="资源可行":
                continue
            if actual is None and field!="负担上限":
                continue
            if not _same(actual,float(m["number"])):
                old = f"{actual:g}" if _number(actual) else "未绑定"
                return f"{m['subject']}已指定{m['number']}{given or unit or ''}，交付表为{old}，需按新条件复算。"
    return ""


def _candidate_checks(rows, evidence, clauses):
    candidates = [r for r in rows if "组合" in r]
    preferred = set(evidence.get("preferred") or ())
    frontier = set(evidence.get("frontier") or ())
    feasible = [r for r in candidates if r.get("核验")=="资源可行"]
    single_year = any(c.startswith(("单年资金不足以覆盖全长","但单年资金不足以覆盖全长")) for c in clauses)
    members = evidence.get("comparison_members")
    if members is not None:
        allowed = set(members)
        for row in rows:
            name = row.get("组合") or row.get("方案") or row.get("安排")
            if name and not set(name.split("+")) <= allowed:
                return "含本次比较范围以外的方案。"
        if any(not set(r["id"].split("+")) <= allowed for r in evidence.get("alternatives", ())):
            return "汇总含本次比较范围以外的方案。"
    if evidence.get("type")=="年内交接":
        for key, flag, name in (("selected","用户点选","点选"), ("focus","比较重点","重点"), ("baseline","指定基准","基准")):
            chosen = [r for r in rows if r.get(flag)]
            if [r.get("安排") for r in chosen] != ([evidence[key]] if evidence.get(key) else []):
                return f"{name}安排与汇总不一致。"
            if key=="selected" and chosen and evidence.get("selected_feasible") is not (chosen[0]["核验"]=="窗口内可行"):
                return "点选安排的可行性与汇总不一致。"
    target = next(("经费余量" if reserve_priority(c) else c for c in reversed(clauses)
                   if c in _TARGETS or reserve_priority(c)), None)
    if evidence.get("objective_status")=="quantified" and candidates:
        current = candidates[0].get("比选目标")
        if current=="经费余量":
            for row in candidates:
                pos = None
                if row["核验"]=="资源可行":
                    if not _number(row.get("余量")) or row.get("资源单位") not in ("元","万元","亿元"):
                        return "缺经费余量或金额单位。"
                    pos = 1 + sum(r["资源"] < row["资源"] for r in feasible)
                if row.get("目标位次") != pos or row.get("目标优选") and pos!=1:
                    return "按经费余量核算的位次不符。"
    for r in candidates:
        code = r["组合"]
        chosen = code in preferred or r.get("目标优选")
        ranked = chosen or code in frontier or r.get("帕累托前沿")
        if r.get("增费待核") and any(r.get(k) is not None for k in ("资源","余量","单位资源效果")):
            return f"{code}的追加费用未核实，却交付了变更后的占用或结余。"
        if (r.get("窗口待核") or r.get("增费待核") or (_number(r.get("窗口余量天")) and r["窗口余量天"]<0)) and (
                ranked or r.get("核验")=="资源可行"):
            return f"{code}的窗口或增费尚未通过核验，不能参加优选。"
        if all(_number(r.get(k)) for k in ("资源","原资源","新增费用")) and not _same(
                r["原资源"]+r["新增费用"],r["资源"]):
            return f"{code}新增费用与原资源合计不一致。"
        if ranked and r.get("核验") and r["核验"]!="资源可行":
            return f"{code}未通过约束核验，却被列入前沿或优选。"
        for key,cap_name in (("资源","resource_cap"),("负担","burden_cap")):
            cap, used = r.get(key+"上限"),r.get(key)
            if _number(evidence.get(cap_name)) and _number(cap) and not _same(cap,evidence[cap_name]):
                return f"{code}的{key}上限与汇总依据不一致。"
            if not _number(cap):
                cap = evidence.get(cap_name)
            if _number(cap) and _number(used):
                if used>cap and (ranked or r.get("核验")=="资源可行"):
                    return f"{code}的{key}{used:g}超过上限{cap:g}，无法按可行方案交付。"
                if key=="资源" and _number(r.get("余量")) and not _same(cap-used,r["余量"]):
                    return f"{code}的资源余量与上限减占用不一致。"
        if single_year and "单年全长" in str(r.get("工作","")) and r.get("核验")=="资源可行":
            return f"{code}要求单年完成全长，与已说明的年度资金约束冲突。"
        if not ranked:
            continue
        costs = ("资源","负担","效果")
        if all(_number(r.get(k)) for k in costs):
            for other in feasible:
                if not all(_number(other.get(k)) and other.get(k+"单位")==r.get(k+"单位") for k in costs):
                    continue
                diffs = [(r[k]-other[k])*(1 if k!="效果" else -1) for k in costs]
                if min(diffs)>=0 and max(diffs)>0:
                    return f"{code}被可行方案{other['组合']}支配，不能列为前沿或优选。"
        if chosen and target:
            k, fn = _TARGETS[target]
            if target=="通行影响优先" and not any(
                    t in str(r.get("负担口径",""))+str(r.get("负担单位","")) for t in ("交通","车道小时","车次","通行","延误")):
                continue
            values = [v[k] for v in feasible if _number(v.get(k))]
            if values and _number(r.get(k)) and not _same(r[k],fn(values)):
                return f"已指定{target}，{code}的{k}未达到可行方案中的目标最优值。"
    return ""


def _arithmetic(r):
    code = r.get("安排") or r.get("方案") or r.get("组合") or r.get("情景") or "本行"
    def has(*keys):
        return all(_number(r.get(k)) for k in keys)
    for a,b,c in (("可用窗口天","方案工期天","窗口余量天"),
                  ("可用","支出","余额"),("最迟交件日序","交件日序","余裕天数"),
                  ("陈述交件日序","交件日序","陈述减复算天数"),
                  ("每日班组上限","每日班组数","每日剩余班组数"),("假设值分","原值分","假设减原值分"),
                  ("声明终点米","声明起点米","桩差米"),("基期值","年末值","累计折减分"),
                  ("上年值","年末值","年度降幅分"),("当年到位万元","当年总支出万元","当年余量万元")):
        if has(a,b,c) and not _same(r[a]-r[b],r[c]):
            return f"{code}的{c}与{a}减{b}的差不一致。"
    if has("开工日序","作业天数","复核天数","交件日序"):
        if not _same(r["开工日序"]+r["作业天数"]-1+r["复核天数"],r["交件日序"]):
            return f"{code}的交件日序与开工、作业及复核天数不符。"
    if r.get("核验")=="窗口内可行":
        if r.get("要求全覆盖") and (not has("覆盖行数","应覆盖行数") or r["覆盖行数"]<r["应覆盖行数"]):
            return f"{code}未证明全覆盖，不能列为窗口内可行。"
        for a,b in (("每日班组数","每日班组上限"),("交件日序","最迟交件日序"),("最早开工日序","开工日序")):
            if has(a,b) and r[a]>r[b]:
                return f"{code}的{a}超出{b}约束，不能列为窗口内可行。"
    if has("余额") and r["余额"]<0 and (r.get("整套核验")=="逐年可行" or r.get("当年核验")=="未超限"):
        return f"{code}在{r.get('年度','该')}年资金余额为负，不能列为逐年可行。"
    if has("计量面积平方米","含税单价元每平方米","含税价款元"):
        if not _same(r["计量面积平方米"]*r["含税单价元每平方米"],r["含税价款元"]):
            return f"{code}的含税价款与面积乘单价不一致。"
    return ""


def audit(requests: list[str], title: str, value: dict) -> str:
    """Return one demonstrable contradiction, or an empty string if none is proven."""
    if title not in {_SHEET,_SCENARIO} or value.get("applicable") is False:
        return ""
    rows = [r for r in value.get("rows") or () if isinstance(r,dict)]
    if not rows:
        return ""
    clauses = list(_clauses(requests))
    found = _amendments(clauses,rows)
    if found:
        return found
    accumulated = {}
    for r in rows:
        if "累计等待分年" in r:
            group = (r.get("情景"),r.get("指标"),r.get("基期年份"))
            last, total = accumulated.get(group, (r.get("基期年份"), 0))
            if (not all(_number(r.get(k)) for k in ("年末值", "基期值", "情景年份"))
                    or not _number(last) or r["情景年份"]!=last+1):
                return "等待损失缺基期或年度不连续。"
            loss = r["基期值"]-r["年末值"]
            if not _same(loss,r.get("本年等待分差")) or not _same(total+loss,r["累计等待分年"]):
                return "等待损失未按本情景相对基期的逐年分差累计。"
            accumulated[group] = (r["情景年份"], total+loss)
        if issue:=_arithmetic(r):
            return issue
    if title==_SHEET:
        return _candidate_checks(rows,value.get("evidence") or {},clauses)
    return ""
