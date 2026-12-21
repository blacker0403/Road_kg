"""Bind a requested operation to a verified local forecast, independently of general planning."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

from ..portfolio_v2 import decay
from .history import encode
from .multi_source import public_sources
from .performance_forecast import CURVES, METRICS, VERSION, Spec, predict
from .workbench_tools import FORECAST, record_action


@dataclass(frozen=True)
class Request:
    spec: Spec
    view: str
    saved_only: bool = False
    recalculate: bool = False
    issue: str = ""
    focus_year: int | None = None


_METRIC = re.compile(r"(?<![A-Z])(?:PCI|PQI|RQI|RDI|SRI|PSSI|PWI|PBI|MQI)(?![A-Z])", re.I)
_YEARS = re.compile(r"(?:未来|今后|往后|接下来|接着|改为|改成|预测期为?|预测|推演|做|算|看)?(?<![\d.])(\d{1,2}|[一二两三四五六七八九十])年(?!度)")
_N = dict(zip("一二三四五六七八九十",range(1,11)),两=2)
_ALL = re.compile(r"^(?:请|我要|展示|查看|列出|看看|给我|看|改成|改为|算|要|预测|包括|是|按|用|这次|整个|当前项目的)*(?:所有的?|全部的?|全项目的?|全网的?|全线的?|全路网的?)(?:路段|路线|区段|单元|道路|明细|路段的明细|路段明细|路段的结果)?(?:都算|都要|都看|呢|吧|的预测结果)?[。，！!？?]*$")
_FOLLOW = ("结果","明细","逐段","怎么算","怎么计算","用的什么模型","什么方法","用什么模型","为什么","哪些没算","没有预测",
           "降幅","下降最","衰减最","算了多少","覆盖","漏了","只看","只查","仅看","重新算","重算","再算","换成","改成","改为","给我看看","展开")
_FORMULA = ("年降幅","每年下降","每年衰减","折减系数","修正系数","按年均变化","假设","工作单","对照方案","弹性系数")
_METHODS = {"负指数":"exponential","分阶段折线":"piecewise","分段折线":"piecewise","修正S":"modified_s"}


def all_segments(text):
    """A standalone answer to a location question clears location, never a year cutoff."""
    return bool(_ALL.fullmatch("".join(text.split())))


def predicted_year_query(text, prior):
    years = re.findall(r"(20\d\d)年",text)
    return (len(years)==1 and int(years[0]) > prior["origin"] and
            not any(word in text for word in ("检测","实测","原表","起报","基期")))


def explicit(text):
    q = "".join(text.upper().split())
    if any(k in q for k in (*_FORMULA,"不要预测","不做预测","原始检测资料","能否支持","是否支持","能不能支持","预测覆盖完整性")):
        return False
    return bool((("预测" in q or "推演" in q) and (_METRIC.search(q) or any(
        k in q for k in ("衰减","衰变","路面性能","路况","预测结果","预测模型","性能变化","性能预测","劣化"))))
        or ("衰减" in q and any(k in q for k in ("未来","推算","计算","测算"))))


def requested(texts, previous):
    q = "".join(texts[-1].split())
    if explicit(q):
        return True
    if not (all_segments(q) or any(k in q for k in _FOLLOW) or re.fullmatch(r"20\d\d年呢[?？]?",q)):
        return False
    # Do not carry a forecast over a new measurement, budget or worksheet request.
    if any(k in q for k in ("原始","原表","实测","不要预测","预算","规划","养护方案","汇总检测",*_FORMULA)):
        return False
    if previous.get("task")==FORECAST:
        return True
    # Old clients erroneously labelled a forecast as planning and then failed
    # the requests to display it. Recover only within the current, unfinished task.
    return (not previous.get("artifacts") and any(explicit(t) for t in texts[-4:-1]))


def request(text, prior=None, *, view=None):
    q = "".join(text.upper().split())
    prior = prior or {}
    year = re.search(r"(?:以|按|从|截至)?(20\d\d)年?(?:为基期|为起点|作基期|作为基期|起报)",q)
    horizon = _YEARS.search(q)
    length = prior.get("horizon",5)
    if horizon:
        value = horizon[1]
        length = int(value) if value.isdigit() else _N[value]
    choices = set(_METRIC.findall(q))
    metric = next(iter(choices)) if len(choices)==1 else prior.get("metric","PCI")
    method = next((v for k,v in _METHODS.items() if k in q),prior.get("kind","exponential"))
    origin = int(year[1]) if year else prior.get("requested_origin")
    issue = ""
    if len(choices)>1 or metric not in METRICS:
        issue = "当前逐段预测一次计算一个指标，可选 PCI、RQI、RDI 或 SRI。你想先看哪一项？"
    elif not 1<=length<=5:
        issue = "目前可从基期向后推演一至五年。请指定这个范围内的预测期。"
    elif "马尔可夫" in q or "MARKOV" in q:
        issue = "这个对话入口尚未接入马尔可夫链。可以改用负指数、修正 S 曲线或分阶段折线。"
    if issue:
        return Request(Spec(),"show",issue=issue)
    spec = Spec(metric,length,origin,method)
    if any(k in q for k in ("降幅最大","降幅最","下降最","衰减最","降得最","最严重","掉得最")):
        view = "decline"
    elif any(k in q for k in ("怎么算","怎么计算","预测方法","什么模型","什么方法","计算依据","怎么做的","怎么预测","模型原理","为什么下降")):
        view = "method"
    elif any(k in q for k in ("哪些没算","哪些没有","缺口","覆盖","为什么没","漏了","多少路段")):
        view = "coverage"
    elif all_segments(q) or any(k in q for k in ("逐段","所有路段","所有的路段","各路段","明细","每个路段")):
        view = "segments"
    elif any(k in q for k in ("展示","查看","结果","显示","看看","给我看","多少分")):
        view = "show"
    only = any(k in q for k in ("只看之前","只看已有","只查已有","不要重算","不要重新计算","不重新计算","不要再算","只调取"))
    fresh = not only and any(k in q for k in ("重新计算","重算","重新预测","再算一遍"))
    focus = re.search(r"(20\d\d)年",q) if not year else None
    return Request(spec,view or ("show" if prior else "calculate"),only,fresh,focus_year=int(focus[1]) if focus else None)


def _answer(data, view, reused, recovery, focus_year):
    s, annual, details = data["summary"], data["annual"], data["detail"]
    metric, total, n, origin = s["metric"],s["baseline_rows"],s["projected"],s["origin"]
    if not annual:
        if not total:
            scope = f"{origin} 年" if origin else "当前范围"
            return f"{scope}没有可用的基期检测记录，未生成预测。请提供同一路段相邻两年的标准 {metric}、方向和起终桩。"
        if not s["valid"]:
            return f"{origin} 年的 {total:,} 条记录里，没有能唯一定位且可用的 {metric}。请核对原值、方向、桩号和同年重复记录，未生成预测。"
        return (f"{origin} 年可用的 {metric} 平均为 {s['observed_mean']:.2f} 分。未找到可用于基期分组拟合的同址相邻年样本，未生成预测。"
                f"请补 {origin-1} 年相同位置和口径的检测表，或核对两期的方向、车道和起终桩。")
    first,last = annual[0],annual[-1]
    final = last["预测年"]
    coverage = f"{origin} 年 {total:,} 条基期记录中，{n:,} 条有预测"
    if n!=total:
        coverage += f"，{total-n:,} 条未预测，原因见逐段表"
    if view=="method":
        return (f"我把 {s['training']:,} 对同址相邻年的 {metric} 实测值按路面、技术等级和检测口径分组，"
                f"拟合了 {s['groups']} 组{ s['model'] }参数。分数回升按零损失处理，"
                f"再从 {origin} 年实测分逐年推演，假定无新增养护。年度均值只统计各年都能预测的同一批单元。")
    if view=="decline":
        ranked = [d for d in details if d.get("累计降幅") is not None]
        top = max(ranked,key=lambda d:d["累计降幅"])
        count = sum(d["累计降幅"]==top["累计降幅"] for d in ranked)
        route = " ".join(str(top[k]) for k in ("路线","管理段","方向","车道") if top.get(k))
        location = f"{route} {top['起点m']}–{top['终点m']} 米"
        ties = f"共 {count} 个单元并列，列出其中一处。" if count>1 else ""
        return f"到 {final} 年，{metric} 预测降幅最大的是 {location}，下降 {top['累计降幅']:.2f} 分。"+ties
    if view=="coverage":
        gaps = "，".join(f"{key} {count:,} 条" for key,count in s["excluded"].items())
        return coverage + "。" + (gaps+"。" if gaps else "全部基期记录均有试算值。")
    if view=="segments":
        return (f"逐段表列出了 {origin} 年的全部 {total:,} 条基期记录，含 {n:,} 条 {metric} 预测。"
                + (f"其余 {total-n:,} 条保留原值和未预测原因。" if n!=total else "") +
                f"可按路线、方向和桩号查看 {origin+1} 至 {final} 年的结果。")
    if focus_year and (focus := next((r for r in annual if r["预测年"]==focus_year),None)):
        return f"{focus_year} 年的 {metric} 预测均值为 {focus['预测均值']:.2f} 分，较 {origin} 年下降 {focus['累计降幅']:.2f} 分，覆盖 {n:,} 个单元。"
    if view=="show" and reused:
        series = "、".join(f"{r['预测均值']:.2f}" for r in annual)
        return f"上次计算的 {origin+1} 至 {final} 年 {metric} 预测均值依次为 {series} 分。按无新增养护情景，累计下降 {last['累计降幅']:.2f} 分。"
    prefix = "之前没有生成可用的预测表，本次已重新计算。" if recovery and not reused else ""
    return (prefix+f"按无新增养护情景，{metric} 均值预计从 {origin} 年的 {first['基期均值']:.2f} 分降至 "
            f"{final} 年的 {last['预测均值']:.2f} 分。"+coverage+"。"
            f"按 {s['training']:,} 对实测值拟合{s['model']}，均值按可预测单元等权计算。")


def _recover(owner, prior, sid, rev, key):
    if not prior or prior.get("source_revision")!=rev or prior.get("forecast",{}).get("binding")!=key:
        return None
    data = {}
    for item in prior["artifacts"]:
        payload = owner.artifact(item["artifact_id"],sid)
        role = payload.get("forecast_role")
        if (role not in {"annual","detail","pairs"} or role in data or payload["source_revision"]!=rev or
                payload.get("forecast")!=prior["forecast"] or payload["title"]!=item["title"] or
                len(payload["rows"])!=item["row_count"] or payload["rows"][:8]!=item["preview"]):
            raise ValueError("预测表与原回执不一致。")
        data[role] = payload["rows"]
    if set(data)!={"annual","detail","pairs"}:
        raise ValueError("预测表不完整。")
    return {**data,"summary":prior["forecast"]}


def deliver(owner, result, trace, call, fault, selection, rows, plan, prior, meta, attachments, *, recovery=False):
    """Return publishable tables. Reuse goes through the original session and signed local artifacts."""
    sid,rev = result["session_id"], result["source_revision"]
    key = encode([VERSION,asdict(plan.spec),selection.constraints])
    trace.begin("核对预测条件和已有结果")
    existing = None
    if not plan.recalculate and not plan.issue and not selection.scope_note:
        existing = _recover(owner,prior,sid,rev,key)
    problem = plan.issue or selection.scope_note
    if plan.saved_only and not existing:
        problem = "本次对话没有与当前资料、范围和指标一致的已保存预测结果。我没有重新计算。"
    if problem:
        trace.finish("本轮没有生成预测。","blocked")
        result.update(answer=problem,delivery_status="needs_clarification",model_error=fault)
        record_action(result,call,fault=fault,complete=False,summary="条件待确认。")
        return []
    if existing:
        trace.finish("已核验同一版本、范围、参数和三份结果表。","reused")
        result["steps"].append("复用本对话已核验的预测结果，未重新拟合。")
        data=existing
    else:
        trace.finish("使用当前范围内的实测数据。")
        data=predict(rows,plan.spec,trace)
    s = data["summary"]
    projected = s["projected"]
    field = s["metric"]
    complete = bool(projected and projected==s["baseline_rows"])
    titles={"annual":field+" 年度预测","detail":field+" 逐段预测" if projected else field+" 基期核查",
            "pairs":field+" 相邻年拟合依据"}
    trace.begin("核对预测覆盖和输出")
    answer = _answer(data,plan.view,bool(existing),recovery,plan.focus_year)
    if projected:
        result["forecast"] = s | {"binding":key,"requested_origin":plan.spec.origin}
        result["steps"].append(f"使用{s['model']}，以 {s['training']} 对同址实测值拟合，基期 {s['baseline_rows']} 条，覆盖 {projected} 条。")
        result["warnings"].append("分数回升按零损失处理。未核实的历史养护可能影响拟合，模型试算不能替代实测。")
    trace.finish(f"{projected:,} 条记录有预测，{s['baseline_rows']-projected:,} 条未预测。", "done" if projected else "blocked")
    tables=[]
    if existing:
        result["evidence"]=list(prior["evidence"])
        result["artifacts"]=list(prior["artifacts"])
    else:
        for role,title in titles.items():
            if not data[role]:
                continue
            e_id=f"E{len(tables)+1}"
            result["evidence"].append(dict(id=e_id,title=title,summary=f"{title}，共 {len(data[role]):,} 行。",
                source_revision=rev,source_sha256=meta.source_sha256,material_hashes=[m["sha256"] for m in attachments]))
            tables.append((title,dict(title=title,rows=data[role],session_id=sid,project_id=meta.project_id,
                source_revision=rev,source_sha256=meta.source_sha256,evidence_id=e_id,detection_sources=public_sources(meta),
                sources=attachments,forecast_role=role,forecast=result.get("forecast"))))
    if plan.view in ("segments","decline","coverage"):
        tables.sort(key=lambda p:p[0]!=titles["detail"])
        result["artifacts"].sort(key=lambda a:a["title"]!=titles["detail"])
    else:
        result["artifacts"].sort(key=lambda a:a["title"]!=titles["annual"])
    status = "delivered" if complete and not (selection.missing_years or selection.missing_dimensions or selection.missing_pairs) else (
        "partial" if projected else "blocked_missing_data")
    result.update(answer=answer,delivery_status=status,model_error=fault)
    record_action(result,call,fault=fault,complete=bool(projected),reused=bool(existing),
                  summary=f"{s['baseline_rows']:,} 条基期记录，{projected:,} 条有预测。")
    return tables
