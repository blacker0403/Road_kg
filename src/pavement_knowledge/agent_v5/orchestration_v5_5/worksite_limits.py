"""Compare explicit occupancy quantities. A duration is not a closure permit."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from .worksheet import _fmt, _num

_OPTION = re.compile(r"方案([甲乙丙丁戊己庚辛壬癸A-Z一二三四五六七八九]|\d+)")
_MODE = re.compile(r"(借用对向车道|借对向车道|借道|半幅)")
_FIELDS = {
    "窗口上限小时": (r"(?:封闭|施工|占道|可用)?窗口(?:上限|最长)?|(?:占道|封闭)(?:时间|时长)?(?:上限|不得超过)", "小时"),
    "最低净宽米": (r"(?:最低|最小|要求)(?:通行|保留)?净宽|净宽(?:下限|至少|不低于|不得小于)", "米"),
    "费用上限万元": (r"(?:交通)?导改费(?:用)?(?:预算|上限|不得超过)", "万元|元"),
    "占道小时": (r"(?:占道|封闭)(?:时间|时长|持续)?", "小时"),
    "通行净宽米": (r"(?:剩余|保留|通行|可用)?净宽", "米"),
    "导改费万元": (r"(?:交通)?导改费(?:用)?", "万元|元"),
}
_QUANTITY = re.compile("|".join(
    rf"(?P<f{i}>(?:{label})(?:约|为|是|改为|调整为|更正为|[:：=])*(\d{{1,12}}(?:\.\d{{1,8}})?)({unit}))"
    for i, (label, unit) in enumerate(_FIELDS.values())
))
_BALANCES = (
    ("窗口上限小时", "占道小时", "窗口余量小时", "超窗", "小时"),
    ("最低净宽米", "通行净宽米", "净宽余量米", "净宽不足", "米"),
    ("费用上限万元", "导改费万元", "费用余量万元", "超预算", "万元"),
)

_DAYS = {
    "工期天": (r"工期|占道时间|封闭(?:一条)?(?:车道|路肩|超车道|行车道)?", "天|日"),
    "日均影响辆次": (r"日均影响(?:车辆|交通量)?|每天影响(?:车辆)?", "辆次|车次"),
    "日均延误成本元": (r"(?:日均|每天|每日)延误(?:费用|成本|费)", "万元|元"),
    "通行能力系数": ("通行能力折减系数", r"(?![.\d%％])"),
    "标志标线元": (r"标志标线(?:费用|费)", "万元|元"),
    "上游米": (r"(?:上游渐变段|渐变段上游)(?:长度|长)?","公里|米|m"),
    "作业区米": (r"作业区(?:长度|长)?","公里|米|m"),
    "下游米": (r"(?:下游渐变段|渐变段下游)(?:长度|长)?","公里|米|m"),
}
_FACTORS = {"万元":10000,"公里":1000}
_RATES = {key:re.compile(rf"(?:{label})(?:约|为|是|改为|调整为|更正为|[:：=])*(\d{{1,10}}(?:\.\d{{1,8}})?)({unit})")
          for key,(label,unit) in _DAYS.items()}


_DAMAGE_RATE = re.compile(
    r"(?:(摘\d+)的?)?(横缝|纵缝|坑槽|裂缝)(?:当前)?(?:扩展|发展|增长)速率"
    r"(?:假设)?(?:修正一下[，,])?(?:按|为|是|改为|调整为|修正为|更正为|[:：=])?"
    r"([+-]?\d{1,10}(?:\.\d{1,8})?)([a-zA-Z²米厘毫平方0-9]+[/／每][天日年月])"
    r"(?:(?:仅|只)适用于(摘\d+))?"
)
_SURVEY = re.compile(r"(?:方案([甲乙丙丁戊己庚辛壬癸A-Z])|([甲乙丙丁戊己庚辛壬癸A-Z])方案)"
                     r"(?:为)?(?:针对|对|给|在)?(摘\d+)(?![\d、及和与至到])")


def _survey_rates(text, refs):
    """Bind each daily rate to an explicit observation and damage column."""
    rates = {}
    for turn in text.splitlines():
        assigned = defaultdict(set)
        reset = set()
        for m in _DAMAGE_RATE.finditer(turn):
            ref, kind, value, unit, only = m.groups()
            valid = (unit in {"米/日","米/天","m/日","m/天","米每日","米每天"}
                     and not value.startswith(("+","-")) and not turn[m.end():].startswith(("至","~","～","以上","以下")))
            if only:
                reset.add(kind)
                valid = valid and ref in (None,only)
            target = only or ref
            for key in ([target] if target else refs):
                assigned[kind,key].add(_num(value) if valid else None)
        for kind in reset:
            rates[kind] = {}
        for (kind,ref), values in assigned.items():
            if ref in refs:
                rates.setdefault(kind,{})[ref] = next(iter(values)) if len(values)==1 else None
    return rates


def survey_wait(text, rows, out, notes):
    """Non-overlapping tasks. Waiting growth is rate(second) times duration(first)."""
    if "补测" not in text or "速率" not in text or not re.search("排序|顺序|先后|排期",text):
        return
    jobs = {r["方案"][2:]: r for r in out if r.get("核查项")=="工期累计影响"}
    refs = {}
    for turn in text.splitlines():
        bindings = defaultdict(set)
        for prefix,suffix,ref in _SURVEY.findall(turn):
            bindings[prefix or suffix].add(ref)
        for name,values in bindings.items():
            refs[name] = next(iter(values)) if len(values)==1 else None
    if (len(jobs)!=2 or set(jobs)!=set(refs) or len(set(refs.values()))!=2
            or any(not ref or sum(row.get("行号")==ref for row in rows)!=1 for ref in refs.values())):
        return
    days = {k:r["工期天"] for k,r in jobs.items()}
    if not all(d and d==int(d) for d in days.values()):
        return
    rates = _survey_rates(text,set(refs.values()))
    if not rates:
        return
    costs = [r["累计延误成本元"] for r in jobs.values()]
    total = sum(costs) if None not in costs else None
    a,b = jobs
    notes.append(f"若依次补测且中间无间隔，两种顺序均占{_fmt(sum(days.values()))}天。"
                 + (f"按各自日均延误费用计算，合计均为{_fmt(total)}元。" if total is not None else "合计延误费用待核。"))
    for kind,values in sorted(rates.items()):
        options = []
        for first,second in ((a,b),(b,a)):
            wait = int(days[first])
            rate = values.get(refs[second])
            growth = rate*wait if rate is not None else None
            record = dict(核查项="补测等待",来源="委托假设",顺序=f"{first}→{second}",病害=kind,先测行号=refs[first],
                          等待行号=refs[second],等待天数=wait,后测起日=wait+1,总工期天=sum(days.values()),
                          后段假设日增米=rate,等待增量米=growth,累计延误成本元=total)
            out.append(record)
            options.append(record)
        if any(r["等待增量米"] is None for r in options):
            notes.append(f"{kind}日增量缺值、冲突或单位待核，暂不按此项排序。")
        else:
            best,other = sorted(options,key=lambda r:r["等待增量米"])
            detail = f"{kind}按后测段日增量乘等待天数，"
            if best["等待增量米"]==other["等待增量米"]:
                notes.append(detail+f"两种顺序均增{_fmt(best['等待增量米'])}米。")
            else:
                notes.append(detail+f"按此项先核{best['顺序']}，首段第1天开始，后段第{best['后测起日']}天开始，"
                             f"等待增量{_fmt(best['等待增量米'])}米，反序为{_fmt(other['等待增量米'])}米。")
    notes.append("这里只计补测前的等待增量，不跨病害相加。补测不能阻止病害继续发展。"
                 "先核坑槽等即时风险、天气和可用封闭窗口。公路等级仅作复核线索，不能代替实测交通量。")


def cumulative_impact(text,out,notes):
    """A daily rate is integrated only against the duration of the same option."""
    if not re.search(r"日均影响|每天影响|(?:日均|每天|每日)延误",text):
        return False
    states=defaultdict(dict)
    modes={}
    for turn in text.splitlines():
        seen=defaultdict(set)
        for sentence in re.split("[。；;！？]",turn):
            sentence=re.sub(r"(?<![A-Z])([甲乙丙丁戊己庚辛壬癸A-Z])方案",r"方案\1",sentence)
            parts=_OPTION.split(sentence)
            for name,clause in zip(parts[1::2],parts[2::2]):
                borrow=any(k in clause for k in ("借道","借用对向","借对向"))
                merge=any(k in clause for k in ("保留一条","保留1条","留一条","单车道","留一道","封闭一条"))
                if borrow or merge:
                    modes[name]="借道" if borrow and not merge else "并道" if not borrow else "混合"
                for key,pattern in _RATES.items():
                    for m in pattern.finditer(clause):
                        value=_num(m[1])*_FACTORS.get(m[2],1)
                        if clause[m.end():].startswith(("/","每","至","～","以上","以下")):
                            value=None
                        seen[name,key].add(value)
        for (name,key),values in seen.items():
            states[name][key]=values.pop() if len(values)==1 else None
    if not states:
        return False
    results=[]
    for name,raw in states.items():
        row=dict(核查项="工期累计影响",方案="方案"+name,来源="委托假设",**{k:raw.get(k) for k in _DAYS})
        d=row["工期天"]
        factor=row["通行能力系数"]
        lengths=[row[k] for k in ("上游米","作业区米","下游米")]
        row["三段合计米"]=sum(lengths) if all(lengths) else None
        for k,metric in (("累计影响辆次","日均影响辆次"),("累计延误成本元","日均延误成本元")):
            row[k]=row[metric]*d if d and row[metric] is not None else None
        valid=d and factor is not None and 0<=factor<=1
        row["按保留比例的损失天"]=d*(1-factor) if valid else None
        row["按损失比例的损失天"]=d*factor if valid else None
        row["组织核验"]={"借道":"作业前后各有一次流向转换，核对向余量、中央开口、双向隔离及标志标线恢复",
                         "并道":"核并道瓶颈、排队回溢和剩余车道应急通行，保留车道数不能证明净宽达标",
                         "混合":"先核分阶段流向、并道和对向分隔，再比较转换次数"}.get(modes.get(name),"待核车流组织及车道转换方式")
        results.append(row)
        detail=[f"{k}{_fmt(row[k])}" for k in ("工期天","累计影响辆次","累计延误成本元","标志标线元") if row[k] is not None]
        notes.append(row["方案"]+"，"+("，".join(detail) or "量值待核")+"。")
    for key in ("累计影响辆次","累计延误成本元","工期天","按保留比例的损失天","按损失比例的损失天"):
        if len(results)>1 and all(r[key] is not None for r in results):
            low=min(r[key] for r in results)
            winners="、".join(r["方案"] for r in results if r[key]==low)
            notes.append(f"按{key}最小比较，先核{winners}。")
    notes.append("按各方案日均量乘工期，影响车次不代表能力损失。标志标线为单列投入。"
                 "先核安全净空、分流和应急条件，纵向长度不能证明横向净空合格。")
    if modes:
        notes.append("组织取舍按转换节点和应急通道复核。借道需另核对向隔离，原幅并道重点检查瓶颈和回溢。"
                     "总成本需统一计入布撤、每日管理和延误成本，未报标线费不能按零计。")
    if any(r["通行能力系数"] is not None for r in results):
        notes.append("折减系数含义待核，按保留比例和损失比例分别列等效损失天数，实际损失还需基准能力。")
    out.extend(results)
    return True


def _collect(text):
    # One turn replaces only the fields explicitly bound to that option.
    states = defaultdict(dict)
    named = bool(_OPTION.search(text))
    marker = _OPTION if named else _MODE
    for turn in text.splitlines():
        seen = defaultdict(set)
        for sentence in re.split("[。；;！？]", turn):
            parts = marker.split(sentence)
            for name, part in zip([""] + parts[1::2], parts[::2]):
                if name:
                    name = "方案"+name if named else ("半幅" if name=="半幅" else "借道")
                for match in _QUANTITY.finditer(part):
                    if part[match.end():].startswith(("/", "／", "每", "以上", "以下", "至", "~", "～")):
                        continue
                    if part[:match.start()].endswith(("每天", "每日", "每小时", "单价", "每天的", "每次")):
                        continue
                    group = match.lastgroup
                    field = list(_FIELDS)[int(group[1:])]
                    pos = _QUANTITY.groupindex[group]
                    value = _num(match[pos+1])
                    if match[pos+2] == "元":
                        value /= Decimal(10000)
                    seen[name, field].add(value)
        for (name, field), values in seen.items():
            states[name][field] = next(iter(values)) if len(values) == 1 else None
    return states


def lane_limits(text, out, notes):
    if not re.search("封闭|占道|导改|通行净宽", text):
        return False
    states = _collect(text)
    common = states.pop("", {})
    if not states and not _OPTION.search(text) and any(k in common for _, k, *_ in _BALANCES):
        states[""] = common
    for name, values in states.items():
        row = dict(核查项="占道约束", 来源="委托假设", 方案=name or "本次占道")
        findings = []
        for limit, actual, balance, failure, unit in _BALANCES:
            cap = row[limit] = values.get(limit, common.get(limit))
            value = row[actual] = values.get(actual)
            row[balance] = None
            if value is None:
                continue
            findings.append(actual.removesuffix(unit)+_fmt(value)+unit)
            if cap is not None:
                margin = row[balance] = value-cap if limit == "最低净宽米" else cap-value
                if margin < 0:
                    findings.append(failure+_fmt(-margin)+unit)
        notes.append(row["方案"]+"："+("，".join(findings) or "量值待核")+"。")
        out.append(row)
    if states:
        notes.append("负余量方案需调整后再比。缺值或冲突保留待核，量化核对不代表获准占道。")
    return bool(states)

def contraflow(text):
    """An explicit full-carriageway hypothesis, scoped to the closed direction."""
    selected=""
    for turn in text.splitlines():
        if any(k in turn for k in ("撤销对象待核","取消借道","不得全封闭","改为半幅","恢复半幅","不能封闭","不允许封闭","不再借道")):
            selected=""
            continue
        if not re.search("整幅封闭|全幅封闭|封闭(?:上行|下行)?(?:整幅|全幅)|全封闭",turn):
            continue
        directions=set(re.findall("上行|下行",turn))
        if (len(directions)==1 and re.search("对向(?:双车道|车道)?(?:实行|组织|改为)?双向通行",turn)
                and not any(k in turn for k in ("禁止","不允许","不能","能否","是否","不得","不具备","不采用","暂不","无需全封闭"))):
            selected=directions.pop()
        else:
            selected=""
    return selected
