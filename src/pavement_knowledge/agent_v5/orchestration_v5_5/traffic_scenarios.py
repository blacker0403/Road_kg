"""Annual score scenarios from an explicit origin and a user-specified correction rule."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from .diagnosis import _basis, _score, _year
from .scenario_checks import _ID, _METRICS, _N, _SPAN, _count, _source, _value
from .worksheet import _fmt

_G = r"(?:年交通量?|交通量?(?:年均|年)?|年均交通量?)增长率"
_ASSIGN = r"(?:假设|为|是|按|取|改为|改成|调整为|修正为|更正为|=|：)*"
_PARAM = {
    "增长率": (rf"(?:{_G}|(?:^|[，,。；])年增长率)", {"%"}),
    "弹性": (r"弹性(?:系数)?", {""}),
    "折减": ("折减系数", {""}),
    "年降幅": (r"(?:基准|基础|基期)?年(?:降幅|下降|衰减量)", {"分","点"}),
}
_RULES = {
    "递增": rf"年降幅(?:增速|增长率)(?:为|=|按)(?:{_G}[×*]弹性(?:系数)?|弹性(?:系数)?[×*]{_G})",
    "折减": r"(?:修正后?)?年降幅(?:为|=|按)基准年降幅[×*]折减系数",
    "线性": rf"(?:修正后?)?年降幅(?:为|=|按)基准年降幅[×*][(（]1[+]弹性(?:系数)?[×*]{_G}[)）]",
}
_FORMULA = {
    "递增": "第t年降幅=d×(1+g×e)^t，首年t=1",
    "折减": "各年降幅=d×k，交通增长率不重复计入",
    "线性": "各年降幅=d×(1+e×g)",
}


def _parameters(text):
    p = {}
    for turn in text.splitlines():
        for field, (label, units) in _PARAM.items():
            matches = re.findall(rf"{label}{_ASSIGN}([+-]?{_N})(%|分|点)?", turn)
            values = {Decimal(v) if unit in units and len(v)<=20 and not v.startswith("-") else None
                      for v,unit in matches}
            if values:
                p[field] = values.pop() if len(values)==1 else None
        rules = [k for k, pattern in _RULES.items() if re.search(pattern,turn)]
        if rules:
            p["关系"] = rules[0] if len(rules)==1 else None
    return p


def _losses(p, years):
    d, mode = p.get("年降幅"), p.get("关系")
    if d is None or not mode:
        return []
    if mode == "折减":
        return [] if p.get("折减") is None else [d*p["折减"]]*years
    if p.get("增长率") is None or p.get("弹性") is None:
        return []
    factor = 1 + p["增长率"] / 100 * p["弹性"]
    return [d*factor**(t if mode=="递增" else 1) for t in range(1,years+1)]


def _trial_horizon(text, last):
    """Only a request to set rates permits an empirical sensitivity example."""
    if (not re.search(r"(?:自行|分别|请|合理)(?:设定|假定|选取|设置)(?:两种)?(?:衰变|衰减|退化|下降)速率",text)
            or _parameters(text) or re.search(r"不要假设|不作假设|不得假设|禁止假设|只列公式|%|％|分[/／]年",text)):
        return None
    periods = {_count(n) for n in re.findall(r"未来(\d{1,4}|[一二两三四五六七八九十])年",text)}
    periods.update(int(y)-last for y in re.findall(r"(?:推演|预测|递推|外推|试算)(?:到|至)(\d{4})年",text))
    if not periods and "未来若干年" in text:
        return 3
    return next(iter(periods)) if len(periods)==1 and 1<=next(iter(periods))<=100 else None


def _stress_paths(context, years, horizon, out, notes, warnings, *, describe):
    # Given two descriptive rates d and u, compare S(t)=S(0)-t*r without clipping.
    metric = context["指标"]
    observations = [(y, years[y][0]) for y in sorted(years) if _score(years[y][0],metric) is not None]
    d = context["历史年均降幅分"]
    if len(observations)<3 or d<0:
        return
    slopes = [((_value(a,metric)-_value(b,metric))/(j-i), i, j)
              for (i,a),(j,b) in zip(observations,observations[1:])]
    high, first, last = max(slopes)
    if high<=d:
        return
    if describe:
        notes.append(f"另按委托做{horizon}年敏感性试算。暂把端点年均降幅{_fmt(round(d,5))}分作为不增长情景，"
                     f"把相继有效观测中最大的年化降幅{_fmt(round(high,5))}分（{first}至{last}年）作为增长压力情景。"
                     "按末次分减年数乘假设年降幅。两档仅作压力对照，不代表交通与评分的因果关系。")
    source = _source([r for _,r in observations])
    for label, rate in (("交通不增长",d),("交通增长",high)):
        for n in range(1,horizon+1):
            estimate = context["末次分"]-n*rate
            if not 0<=estimate<=100:
                warnings.append(f"{source}的{label}情景在{context['末年']+n}年评分越界，停止外推。")
                break
            out.append(dict(context,核查项="交通敏感性试算",来源=source,情景=label,性质="假设压力试算，未标定",
                            knowledge_kind="model_prediction",假设年降幅分=rate,压力起年=first,压力止年=last,
                            推演年=context["末年"]+n,试算分=round(estimate,6)))


def _conditional_history(rows, metric, base, out, notes, warnings, text):
    """Observed slopes are descriptive. Neither counterfactual is identified by the slope."""
    groups = defaultdict(lambda:defaultdict(list))
    for row in rows:
        year = _year(row)
        if not year or (base and year>base):
            continue
        a,b = (_value(row,k) for k in _SPAN)
        if None in (a,b) or a>=b or not row.get("路线") or not row.get("方向"):
            continue
        key = tuple(row.get(k) for k in ("项目ID","project_id",*_ID[:5]))
        groups[key,a,b][year].append(row)
    shown = 0
    for years in groups.values():
        first,last = min(years),max(years)
        endpoints = years[first]+years[last]
        records = [r for group in years.values() for r in group]
        if (first==last or (base and last!=base) or len(records)!=len(years)
                or len({(_basis(r,metric),r.get("口径")) for r in records})!=1
                or any(_score(r,metric) is None for r in endpoints)):
            warnings.append("部分区间缺唯一同口径起末观测，未借用相邻区间或年份。")
            continue
        initial,final = (_value(r,metric) for r in endpoints)
        if initial is None or final is None:
            continue
        loss = (initial-final)/(last-first)
        gaps = [str(y) for y in range(first+1,last) if y not in years or _score(years[y][0],metric) is None]
        context = {k:endpoints[-1][k] for k in _ID+_SPAN if k in endpoints[-1]}
        context.update(核查项="交通条件对照",性质="条件式，未标定",指标=metric,来源=_source(endpoints),
                       首年=first,末年=last,首期分=initial,末次分=final,间隔年=last-first,
                       缺测年份="、".join(gaps),历史年均降幅分=loss)
        for scenario,rate in (("交通不增长","d"),("交通增长","(d+δ)")):
            out.append(dict(context,情景=scenario,条件年降幅分=rate,条件轨迹=f"{_fmt(final)}−n×{rate}"))
        if horizon := _trial_horizon(text,last):
            _stress_paths(context, years, horizon, out, notes, warnings, describe=shown<4)
        if shown<4:
            trend = "回升" if loss<0 else "下降" if loss>0 else "持平"
            notes.append(f"{_source(endpoints)}的{metric}从{first}年{_fmt(initial)}到{last}年{_fmt(final)}，"
                         f"端点{trend}，历史年均降幅{_fmt(round(loss,5))}分，按实际年距计算，缺年不插值。")
        shown += 1
    if shown:
        notes.append("以末次分为起点，在评分有效范围内，若各情景年降幅恒定，交通不增长时每年降d分，"
                     "增长时每年降d+δ分，n年后增长情景较不增长低n×δ分。δ为增长引起的年降幅差，符号与大小均待核。")
    warnings.append("历史变化不能直接代表无增长情景。需按方向核轴载、交通量增长率、结构、养护史和对照段，"
                    "标定两种速率及年限。估计资金缺口还要明确触发条件、工程量、单价和可用资金。")


def traffic_projection(text, rows, out, notes, warnings):
    dual = (re.search(r"交通量?(?:年均|年|持续)?增长",text)
            and re.search(r"不增长|零增长|交通量?(?:保持)?不变",text))
    if not ((dual or re.search(_G,text)) and re.search("推演|预测|外推|递推|试算",text)):
        return False
    text = text.replace("为基准年","为基期").replace("乘以","×").replace("＝","=")
    metrics = [k for k in _METRICS if k in text]
    bases = set(re.findall(r"(\d{4})年[^。，；\n]{0,25}?为基期|基期(?:为|采用)(\d{4})年",text))
    targets = set(re.findall(r"(?:推演|预测|递推|外推|试算)(?:到|至)(\d{4})年",text))
    if len(bases)==1:
        origin = int("".join(next(iter(bases))))
        for count in re.findall(r"未来(\d{1,3}|[一二两三四五六七八九十])年",text):
            targets.add(str(origin+_count(count)))
    if dual and len(metrics)==1 and len(bases)<=1 and not (
            len(bases)==len(targets)==1 and _losses(_parameters(text),1)):
        _conditional_history(rows,metrics[0],origin if bases else None,out,notes,warnings,text)
        return True
    if len(bases)!=1 or len(targets)!=1 or len(metrics)!=1:
        warnings.append("交通试算待核唯一指标、基期年和目标年，未以末次记录替代基期。")
        return True
    metric = metrics[0]
    base, target = int("".join(bases.pop())), int(targets.pop())
    p = _parameters(text)
    years = target-base
    losses = _losses(p, years) if 0 < years <= 100 else []
    if not losses:
        warnings.append("待核年限、基准年降幅（分/年）、交通增长率（%）及修正关系。若逐年调整须给降幅增速，若固定折减须说明系数乘在哪一项。")
        return True
    prior = _losses(_parameters(text.splitlines()[0]), years)
    claims = set(re.findall(rf"{base}年{metric}(?:为|=)?({_N})分?为基期",text))
    initial = [r for r in rows if str(r.get("年份")) == str(base)]
    if not rows and len(claims)==1 and "假设" in text:
        initial = [dict(行号="委托假设",年份=base, **{metric:next(iter(claims))})]
    if not initial:
        warnings.append(f"待核{base}年{metric}基期原值，不以其他年份替代。")
        return True
    notes.append(f"委托假设，{_FORMULA[p['关系']]}。d为基准年降幅（分/年），g为年增长率除以100，e为弹性，k为折减系数。年末分=上年分−当年降幅。")
    groups = defaultdict(list)
    for row in initial:
        groups[tuple(str(row.get(k,"")) for k in (*_ID[:5], *_SPAN))].append(row)
    for index, group in enumerate(groups.values()):
        row = group[0]
        context = {k:row[k] for k in _ID+_SPAN if k in row}
        start = _score(row,metric)
        if len(group)!=1 or start is None or any(Decimal(c)!=Decimal(str(start)) for c in claims):
            warnings.append(f"{_source([row])}基期重复、缺测或口述冲突，待核。")
            continue
        score = original = Decimal(str(start))
        for t, loss in enumerate(losses, 1):
            score -= loss
            if score < 0:
                warnings.append(f"{_source([row])}在{base+t}年越过评分下界，后续未外推。")
                break
            if prior:
                original -= prior[t-1]
            baseline = Decimal(str(start))-p["年降幅"]*t
            ref = original if prior and original>=0 else None
            out.append(dict(context,核查项="交通情景递推",性质="委托假设",来源=_source([row]),指标=metric,
                            基期年=base,基期分=start,推演年=base+t,年降幅分=loss,推演分=score,
                            未经修正分=baseline if baseline>=0 else None,原情景分=ref,
                            较原情景分=score-ref if ref is not None else None,基准年降幅分=p["年降幅"],
                            增长率百分数=p.get("增长率"),弹性系数=p.get("弹性"),折减系数=p.get("折减")))
        else:
            if index<5:
                delta = f"，较原情景变化{_fmt(round(score-ref,5))}分" if ref is not None and ref!=score else ""
                notes.append(f"{_source([row])} {target}年{metric}试算{_fmt(round(score,5))}分{delta}。")
    return True
