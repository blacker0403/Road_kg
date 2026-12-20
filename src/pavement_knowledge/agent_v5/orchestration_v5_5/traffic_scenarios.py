"""Annual score scenarios from an explicit origin and a user-specified correction rule."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from .diagnosis import _score
from .scenario_checks import _ID, _METRICS, _N, _SPAN, _count, _source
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


def traffic_projection(text, rows, out, notes, warnings):
    if not (re.search(_G,text) and re.search("推演|预测|外推|递推|试算",text)):
        return False
    text = text.replace("为基准年","为基期").replace("乘以","×").replace("＝","=")
    metrics = [k for k in _METRICS if k in text]
    bases = set(re.findall(r"(\d{4})年[^。，；\n]{0,25}?为基期|基期(?:为|采用)(\d{4})年",text))
    targets = set(re.findall(r"(?:推演|预测|递推|外推|试算)(?:到|至)(\d{4})年",text))
    if len(bases)==1:
        origin = int("".join(next(iter(bases))))
        for count in re.findall(r"未来(\d{1,3}|[一二两三四五六七八九十])年",text):
            targets.add(str(origin+_count(count)))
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
