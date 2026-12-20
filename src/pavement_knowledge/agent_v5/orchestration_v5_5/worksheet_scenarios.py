"""Explicit arithmetic scenarios in user-supplied prose. No tools or model calls."""
from __future__ import annotations

from collections import defaultdict
import itertools
import math
import re
from decimal import Decimal

from .diagnosis import _basis, _score, _year
from .score_limits import named_limit
from .worksheet import _changed, _fmt, _lookup, _num

N = r"(\d+(?:\.\d+)?)"
CODE = r"([A-Z甲乙丙丁戊己庚辛壬癸])"


def _capacity(data, text, params, notes, out, warnings):
    rate, days, speed = map(_num,params)
    rate = _changed(text,"补测单价",rate,"元")
    days = _changed(text,"每月可安排(?:作业日)?",days)
    speed = _changed(text,"每作业日完成",speed)
    if not speed or not days or days!=int(days):
        raise ValueError("单日能力和月可用作业日须为正，作业日须为整数。")
    if len({tuple(r.get(k) for k in ("年份","路线","方向","车道")) for r in data})!=1:
        raise ValueError("需明确同年、同方向及车道的补测范围。")
    intervals = sorted((_num(r["起点m"]),_num(r["终点m"]),_num(r["长度m"])) for r in data)
    if any(b-a!=length for a,b,length in intervals) or any(x[1]>y[0] for x,y in zip(intervals,intervals[1:])):
        raise ValueError("长度与桩号不符或重复，补测范围待核。")
    total = sum(x[2] for x in intervals)/1000
    batches = [("全段",total)]
    if "分批" in text:
        refs = set(re.findall(r"(摘\d+)(?:段)?(?:横缝|纵缝|坑槽|优先)",text))
        lengths = sum((_num(_lookup(data,k)["长度m"]) for k in refs),Decimal(0))/1000
        if 0<lengths<total:
            batches += [("优先"+"、".join(sorted(refs)),lengths),("余段",total-lengths)]
    notes.append(f"单价{_fmt(rate)}元/公里，每日{_fmt(speed)}公里，每月{_fmt(days)}个作业日。按整日向上取整。")
    for name,length in batches:
        duration = math.ceil(length/speed)
        cost = length*rate
        notes.append(f"{name}：{_fmt(length)}公里×{_fmt(rate)}={_fmt(cost)}元，需{duration}天，"+("当月可容纳。" if duration<=days else "超过当月窗口。"))
        out.append(dict(来源="委托及摘录长度",范围=name,公里=length,费用元=cost,作业日=duration,月窗口余量天=days-duration))
    if len(batches)>1:
        notes.append(f"分批合计{sum(x['作业日'] for x in out[1:])}天，按里程收费总额不变；转场成本未给。")
    return True


def _inverse_boundary(series, text, metric, notes):
    """Solve S0 - t*d = b. Crossing time remains unidentified without a rate."""
    bound = named_limit(text,metric,projection=True)
    if bound is None:
        return
    groups = defaultdict(list)
    for row, annual in series:
        current = _score(row,metric)
        if current is None:
            for item in annual:
                item.update(界值指标=metric,界值分=bound.value,边界状态="同口径基期值待核")
            continue
        score = Decimal(str(current))
        gap = max(Decimal(0),score-bound.value)
        state = ("基期已低于界值" if score<bound.value else
                 "严格低于需超过临界降幅" if bound.inclusive is False else
                 "基期等于界值" if score==bound.value else "到达界值的临界降幅")
        for item in annual:
            item.update(界值指标=metric,界值分=bound.value,界值指标基期分=score,边界状态=state,
                        临界年均降幅=gap/item["推迟年数"],同组近界="不排序")
        group = tuple(row.get(k) for k in ("年份","路线","管理段","地区","方向","车道"))
        groups[group,_basis(row,metric)].append((gap,annual))
    nearest = []
    for members in groups.values():
        if len(members)<2:
            continue
        smallest = min(gap for gap,_ in members)
        for gap,annual in members:
            if gap==smallest:
                nearest.append(str(annual[0]["来源"]))
            for item in annual:
                item["同组近界"] = "是" if gap==smallest else "否"
    notes.append(f"{metric}按委托界值{_fmt(bound.value)}分逆算，临界年均降幅为基期分超出界值的正差除以延后年数，"
                 "基期不高于界值按零列示，单位为分/年。严格低于时须区分等号。")
    if nearest:
        names = "、".join(nearest[:8]) + ("等" if len(nearest)>8 else "")
        notes.append(f"同年同组有效记录中，{names}所需降幅最小，优先核验。")
    notes.append("逆算只说明到界条件，不能确定实际触阈顺序。")


def _bounds(data, params, text, notes, out, warnings):
    metric, low, high, start, end = params
    low, high = _num(low),_num(high)
    if high<low or not 1<=int(start)<=int(end)<=50:
        raise ValueError("衰减区间或年限无效。")
    growth = re.search(r"交通量年均增长"+N+"%",text)
    notes.append(f"{metric}按基值减年数×{_fmt(low)}至{_fmt(high)}分作线性敏感性试算。")
    separate = set(re.findall(r"(摘\d+)[^摘，。；\n]{0,15}(?:单独|另设|不能共用|不适用)",text))
    series = []
    clipped = False
    if len(data)*(int(end)-int(start)+1)>150000:
        raise ValueError("推演结果超过十五万行，请分方向或缩短年限。")
    for row in data:
        value, year = _score(row,metric), _year(row)
        base = Decimal(str(value)) if value is not None else None
        if row["行号"] in separate or year is None:
            out.append(dict(来源=row["行号"],基期年=year,指标=metric,基值=base,
                            状态="单列，待独立基准及衰减率" if year else "待核基期年",下界=None,上界=None))
            warnings.append(f"{row['行号']}按最新条件单列，保留原检测值，另核干预前后时点、独立起点与衰减率，不套用共同曲线。"
                            if year else f"{row['行号']}基期年份待核，未推演。")
            continue
        annual = []
        series.append((row,annual))
        for n in range(int(start),int(end)+1):
            item = dict(来源=row["行号"],基期年=year,指标=metric,指标单位="分",情景年份=year+n,推迟年数=n,基值=base,
                        下界=base-high*n if base is not None else None,
                        上界=base-low*n if base is not None else None)
            if base is not None and item["下界"]<0:
                item["下界"] = 0
                item["上界"] = max(0,item["上界"])
                item["量表边界"] = "原式越界，按零截断"
                clipped = True
            if growth:
                item["交通量相对倍数"] = (1+_num(growth[1])/100)**n
            out.append(item)
            annual.append(item)
        if base is None:
            warnings.append(f"{row['行号']}的{metric}基期分或单位待核，未推演该指标。")
        elif len(series)<=8:
            notes.append(f"{row['行号']}第{end}年{_fmt(item['下界'])}–{_fmt(item['上界'])}分。")
    if len(series)>8:
        notes.append("其余路段见逐年明细。")
    if clipped:
        warnings.append("线性试算有负值，按评分下限零截断，不据此外推实际触底时间。")
    other = [k for k in ("PCI","RQI","PQI") if k!=metric and k in text]
    if other:
        targets = [k for k in other if named_limit(text,k,projection=True) is not None]
        if len(targets)==1 and "阈值" in text:
            _inverse_boundary(series,text,targets[0],notes)
        warnings.append("未核准"+"、".join(other)+"衰减模型，不能把其他指标降幅或交通增长直接折算成触阈年份。")
        return False
    return not separate and not warnings


_ZONE = r"(摘\d+)(?:路段|段)?"
_LABEL = r"日均交通量|(?:PCI)?年降幅|绕行(?:增加)?成本"
_SET = r"(?:调整为|调整至|修正为|变更为|改为|改成|更新为|设为|为)"
_PAIR = re.compile(rf"(?:{_ZONE}[、，,和与]{_ZONE}的?)?(?<![A-Za-z])({_LABEL})分别{_SET}"
                   rf"([^、，,和与；;。\n]*)(?:[、，,和与](?!摘\d|{_LABEL})([^、，,；;。\n]+))?")
_SINGLE = re.compile(rf"(?:的|假设)?({_LABEL})(?:假设)?{_SET}?(.*)")


def _zone_value(field, raw):
    """Return counts per day, PCI points per year, or ten thousand yuan per day."""
    if field == "日均交通量":
        count = re.fullmatch(r"(\d{1,12})辆(?:/日|/天|每天)?", raw)
        return int(count[1]) if count else None
    if field == "年降幅":
        rate = re.fullmatch(N + r"分(?:/年)?", raw)
        return _num(rate[1]) if rate else None
    cost = re.fullmatch(r"(每天|每日)?" + N + r"(万元|元)(/日|/天)?", raw)
    if cost and bool(cost[1]) != bool(cost[4]):
        return _num(cost[2]) / (10000 if cost[3] == "元" else 1)
    return None


def _zone_fields(text, refs, warnings):
    """Replay each (segment, quantity) separately. A conflict invalidates just that slot."""
    values = defaultdict(dict)
    for turn in text.splitlines():
        current = defaultdict(set)

        def record(ref, field, raw):
            if ref in refs:
                key = field.removeprefix("PCI").replace("绕行增加成本", "绕行成本")
                current[key, ref].add(_zone_value(key, raw))

        def pair(match):
            first, second, field, left, right = match.groups()
            labels = (first, second) if first else refs
            for ref, raw in zip(labels, (left, right) if right else ("", ""), strict=True):
                record(ref, field, raw)
            return "；"

        for group in re.split(r"[；;。]", _PAIR.sub(pair, turn)):
            owner = previous = None
            for part in re.split(r"[、，,]", group):
                label = re.search(_ZONE, part)
                if label:
                    owner = label[1]
                    part = part[label.end():]
                field = _SINGLE.fullmatch(part)
                if field and owner:
                    previous = field[1]
                    record(owner, previous, field[2])
                elif field and re.search(_SET, part):
                    for ref in refs:
                        record(ref, field[1], "")
                    previous = None
                elif label and previous and (verb := re.match(_SET, part)):
                    record(owner, previous, part[verb.end():])
                    previous = None
                else:
                    previous = None
                    if not label:
                        owner = None
        for (field, ref), choices in current.items():
            values[field][ref] = next(iter(choices)) if len(choices) == 1 else None
    for field in ("绕行成本", "日均交通量", "年降幅"):
        missing = [ref for ref in refs if values[field].get(ref) is None]
        if missing and (values[field] or field == "绕行成本"):
            warnings.append(f"{'、'.join(missing)}的{field}缺项、单位或同轮取值待核。")
    return values


def _sequence_days(text, field, initial):
    value = int(initial)
    pattern = re.compile(rf"{field}(?:均为|共|{_SET})([^，,、；;。\n]*)")
    for turn in text.splitlines():
        raw = pattern.findall(turn)
        if raw:
            days = {int(v[:-1]) if re.fullmatch(r"\d{1,12}天", v) else None for v in raw}
            value = next(iter(days)) if len(days) == 1 else None
    if value is None:
        raise ValueError("工期或窗口需给出同轮唯一的整数天数。")
    return value


def _sequence(data, text, params, refs, notes, out, warnings):
    days = _sequence_days(text, "每段(?:连续封闭)?工期", params[0])
    window = _sequence_days(text, "(?:可用)?施工窗口", params[1])
    if not days:
        raise ValueError("每段工期须为正整数天。")
    records = {k:_lookup(data,k) for k in refs}
    fields = _zone_fields(text, refs, warnings)
    traffic, costs = fields["日均交通量"], fields["绕行成本"]
    by_ref = {ref: rate for ref, rate in fields["年降幅"].items() if rate is not None}
    notes.append(f"连续串行占用{2*days}天，窗口余{window-2*days}天。")
    amount = None
    if all(costs.get(ref) is not None for ref in refs):
        amount = sum(costs.values()) * days
        notes.append(f"两种顺序绕行总成本相同，均为{days}×({_fmt(costs[refs[0]])}+{_fmt(costs[refs[1]])})={_fmt(amount)}万元。")
    spans = sorted((_num(r["起点m"]),_num(r["终点m"])) for r in records.values())
    if spans[1][0]>spans[0][1]:
        warnings.append(f"两段桩号间隔{_fmt(spans[1][0]-spans[0][1])}米，不能直接视为相接。")
    for a,b in itertools.permutations(refs):
        item = dict(来源=f"{a}/{b}",顺序=f"{a}→{b}",占用天数=2*days,窗口余量天=window-2*days,
                    绕行成本万元=amount,后段等待天数=days,后段基期PCI=_score(records[b],"PCI"),
                    后段开工前PCI试算=None,完工PCI=None)
        if b in by_ref:
            item["后段年降幅分"] = by_ref[b]
            loss = by_ref[b]*days/365
            item["后段等待损失分"] = round(loss,5)
            detail=""
            if item["后段基期PCI"] is not None:
                score=_num(item["后段基期PCI"])-loss
                if score>=0:
                    item["后段开工前PCI试算"]=round(score,5)
                    detail=f"，以原表为起点，开工前PCI约{score:.3f}分"
                else:
                    warnings.append(f"{b}估计分低于零，须核降幅和适用时段。")
            notes.append(f"若按365日线性摊算，{a}先做时{b}等待损失约{loss:.3f}分{detail}。")
        for name,ref in (("前段",a),("后段",b)):
            if traffic.get(ref) is not None:
                item[name+"暴露车次"]=days*traffic[ref]
        if all(traffic.get(k) is not None for k in refs):
            item["作业期暴露车次"]=item["前段暴露车次"]+item["后段暴露车次"]
        out.append(item)
    if "作业期暴露车次" in out[-1]:
        parts="、".join(f"{r}为{traffic[r]*days}车次" for r in refs)
        notes.append(f"按给定日均交通量估算，{parts}，两种顺序均为{out[-1]['作业期暴露车次']}车次。"
                     "改变顺序只调换高低流量作业时段，车次不能直接换算为延误。")
    if window<2*days:
        warnings.append("串行作业超过可用窗口，两种顺序均不可行。")
    elif len(by_ref)==2 and len(set(by_ref.values()))>1 and all(r["后段开工前PCI试算"] is not None for r in out[-2:]):
        priority = max(by_ref,key=by_ref.get)
        saving=(max(by_ref.values())-min(by_ref.values()))*days/365
        notes.append(f"以减少等待损失为目标，建议{priority}先做，其假设年降幅{_fmt(by_ref[priority])}分更大。"
                     f"按相同口径可少损失约{_fmt(round(saving,5))}分。")
    warnings.append("缺少处治恢复量及施工期变化规则，等待损失不能代表完工PCI。")
    return False


def _interventions(units, text, notes, out, warnings):
    budget = re.search("年度(?:可用)?预算上限"+N+"万元",text)
    start = re.search(r"从(\d{4})年起可启动",text)
    if not start or not budget:
        raise ValueError("需要明确首个可实施年度和年度预算上限。")
    year = int(start[1])
    cap = _changed(text,"年度(?:可用)?预算上限",_num(budget[1]),"万元")
    immediate = {}
    durations = {}
    for code,clause in re.findall("单元"+CODE+r"([^；。\n]+)",text):
        found = re.search(r"(?:延缓衰变|有效期)(\d+)年",clause)
        if found and 0<int(found[1])<=100:
            durations[code] = int(found[1])
    history = re.search(r"连续([一二三四五六七八九十]|\d+)年PCI从"+N+"降到"+N,text)
    if history:
        count = _count(history[1])
        if count>1:
            decline = _num(history[2])-_num(history[3])
            notes.append(f"若为{count}次连续年度观测，实际{count-1}个间隔，年降{_fmt(decline/(count-1))}分/年；若经过{count}整年则为{_fmt(decline/count)}分/年。须核实首末日期。")
    for code,base,cost,gain in units:
        immediate[code] = _num(cost)
        notes.append(f"{code}当前PCI按即时恢复试算{base}+{gain}={_fmt(_num(base)+_num(gain))}分，需{cost}万元。")
    if len(immediate)!=2:
        raise ValueError("单元代号重复。")
    total = sum(immediate.values())
    for first in (None,*immediate):
        cost = immediate[first] if first else total
        name = f"{first}先行" if first else "同期实施"
        state = "预算内" if max(cost,total-cost)<=cap else "超限"
        out.append(dict(来源="委托单元",方案=name,首年=year,次年=year+1,年度上限万元=cap,次年余量万元=cap-(total-cost),首年投入万元=cost,次年投入万元=total-cost,
                        首年余量万元=cap-cost,总投入万元=total,核验=state))
        notes.append(f"{name}：{year}年投入{_fmt(cost)}万元，次年{_fmt(total-cost)}万元，{state}。")
        for code in immediate:
            begin = year+int(first is not None and first!=code)
            out[-1][code+"介入年"] = begin
            if code in durations:
                end = begin+durations[code]-1
                out[-1][code+"假设末年"] = end
    if durations:
        notes.append("假设作用期从介入年起算，各单元起止年份见表。")
    if total<=cap:
        notes.append("同等总投入下，若工期和保通允许，建议同期介入，避免任一单元多等一年。")
    elif max(immediate.values())<=cap:
        lowest = min(_num(base) for _,base,_,_ in units)
        early = [code for code,base,_,_ in units if _num(base)==lowest]
        if len(early)==1:
            notes.append(f"同期超限，按当前PCI较低者优先复核{early[0]}先行，另一单元等待一年。")
    else:
        warnings.append("至少一项单独投入已超过年额度，整项错年仍不可行。")
    notes.append("错年使后做单元的恢复推迟一年，等待期间损失需该单元未处治曲线，不能把即时恢复量作为次年实测值。")
    notes.append(f"各单元仅做一次，未折现总额均为{_fmt(total)}万元。")
    warnings.append("有效期不等于性能不降，整体年均衰变不能直接作为各单元干预后曲线。")
    return False


def _quantities(text, notes, out, warnings):
    from .reconcile import _PAIR
    from .scope import _station
    demand = {}
    if "补充需求" in text and "年度计划方案" in text:
        for code,detail in re.findall(CODE+r"路段([^；。\n]+)",text.split("年度计划方案")[0]):
            demand.setdefault(code,[]).append(detail)
    for code,scope in re.findall(CODE+r"路段([^；。\n]+)",text):
        unit = re.search("预算单价"+N+r"元/(㎡|平方米|延米)",scope)
        quantity = re.search(r"(?:计划面积|总长)"+N+"(㎡|平方米|延米)",scope)
        if not unit or not quantity:
            continue
        if (unit[2]=="延米") != (quantity[2]=="延米"):
            raise ValueError("单价和工程量单位不匹配。")
        prefix = re.escape(code)+r"(?:路段|项目)?"
        price = _changed(text,prefix+"预算单价",_num(unit[1]),"元")
        count = _changed(text,prefix+"(?:计划面积|总长|工程量)",_num(quantity[1]))
        changes = re.findall(prefix+r"预算单价(?:改为|调整为|调至)[\d.]+元/([^，。；\n]+)",text)
        dimensions = {"延米"} if quantity[2]=="延米" else {"㎡","平方米"}
        revised_units = re.findall(prefix+r"(?:计划面积|总长|工程量)(?:改为|调整为|调至)[\d.]+\s*([^，。；\n]+)",text)
        if revised_units and revised_units[-1].strip() not in dimensions:
            raise ValueError("变更工程量的计量单位与原计划不一致。")
        if changes and changes[-1].strip() not in dimensions:
            raise ValueError("变更单价的计量单位与原计划不一致。")
        amount = price*count
        notes.append(f"{code}：{_fmt(count)}{quantity[2]}×{_fmt(price)}元/{unit[2]}={_fmt(amount)}元。")
        changed = [line for line in text.split("\n")[1:] if re.search(prefix,line) and re.search("改为|改成|换为|置换|更换",line)
                   and not re.search("预算单价|计划面积|工程量改为",line)]
        if changed:
            thickness = re.search(r"厚度[^\d]{0,10}"+N+r"(?:cm|厘米)",changed[-1],re.I)
            warnings.append(f"{code}处治内容或范围已变更，原价仅作对照，不得沿用原单价或直接合并；须重核工程量、结构设计、单价和工期。")
        out.append(dict(来源=f"年度计划/{code}",变更后价款元=None if changed else amount,
                        变更后厚度厘米=_num(thickness[1]) if changed and thickness else None,
                        计价状态="旧计划对照" if changed else "原计划",工程量=count,单位=quantity[2],单价单位="元/"+unit[2],单价元=price,计划费用元=amount))
        if len(demand.get(code,[]))==1:
            detail = demand[code][0]
            span = _PAIR.search(detail)
            month = re.search(r"计划实施时间(\d{4}年\d{1,2}月)",detail)
            proposed = re.search(r"原计划([^，,；。]+)",detail)
            work = scope.split("，")[1] if scope.startswith("同桩号范围，") else scope.split("，")[0]
            method = re.split(r"厚|总长|预算单价",work)[0]
            same = bool(method and proposed and method in proposed[1])
            row = out[-1]
            row.update(计划月份=month[1] if month else "待核",窗口核验="需核实双方开工时段、工期与保通",
                       处治核验="内容已变更" if changed else "工法名称对应" if same else "工法待核",
                       预算容量="新增净量及剩余额度待核")
            if span and "同桩号范围" in scope:
                lo,hi = (_station(x,None) for x in span.groups())
                if hi>lo:
                    row.update(起点米=lo,终点米=hi,重叠长度米=hi-lo)
            row["合并意见"] = ("内容变更，单列重核设计和量价" if changed else
                                "可作合并候选，先扣除已覆盖工作量" if same and "重叠长度米" in row else "范围或工法未核准，暂不合并")
            notes.append(f"{code}计划{row['计划月份']}，{row['处治核验']}，{row['合并意见']}。")
    if out:
        notes.append(f"已匹配计划费用共{_fmt(sum(r['计划费用元'] for r in out)/10000)}万元。")
    warnings.append("仅按原计划量价试算，缺新增净量、剩余额度和双方可用窗口，不足以判定可直接合并。")
    return False


def _overlap(matches, text, notes, out, warnings):
    intervals = {name:(_num(a),_num(b)) for name,a,b in matches}
    if len(intervals)!=2 or any(a>=b for a,b in intervals.values()):
        raise ValueError("计量清单边界待核。")
    left = max(a for a,b in intervals.values())
    right = min(b for a,b in intervals.values())
    duplicate = max(0,right-left)
    total = sum(b-a for a,b in intervals.values())
    names = "|".join(re.escape(k) for k in intervals)
    owners = re.findall(rf"(?:重叠段|交叉段)(?:最终)?(?:归属|计入|归入|划归)({names})(?:清单)?",text)
    owner = owners[-1] if owners else None
    item = dict(来源="委托清单区间",重叠起点米=left if duplicate else None,重叠终点米=right if duplicate else None,重复米=duplicate,去重米=total-duplicate,原合计米=total,归属=owner or "待定")
    notes.append(f"两清单长度合计{_fmt(total)}米，重复{_fmt(duplicate)}米，去重后{_fmt(total-duplicate)}米。")
    if duplicate:
        notes.append(f"交叉范围[{_fmt(left)}, {_fmt(right)})米，只能计量一次。")
    for name,(a,b) in intervals.items():
        item[name+"米"] = b-a-(duplicate if name!=owner else 0)
        notes.append(f"{name}暂计{_fmt(item[name+'米'])}米。")
    out.append(item)
    if not owner and duplicate:
        warnings.append("重叠段单列待定，未计入任一清单，实际支付记录仍需独立核验。")
        return False
    return True


def scenario(text, data, notes, out, warnings, *, initial=""):
    projects = re.findall(CODE+r"路段([^（(，。；]{1,28})[（(]原计划(\d{4})年(\d+)至(\d+)月，预算"+N+"万元",text)
    if projects:
        from .worksheet_roll import schedule
        try:
            return "滚动排期", schedule(projects,text,notes,out,warnings,initial=initial)
        except ValueError as exc:
            warnings.append("原算式仅供对照，不沿用旧可行性。"+(str(exc) if str(exc).endswith("。") else "变更字段待核。"))
            return "滚动排期",False
    units = re.findall("单元"+CODE+r"[^；。\n]*?当前PCI\s*"+N+r"[^；。\n]*?单次投入约?"+N+r"万元[^；。\n]*?恢复约?"+N+"分",text)
    if len(units)==2:
        return "介入时序", _interventions(units,text,notes,out,warnings)
    if "预算单价" in text and ("计划面积" in text or "总长" in text):
        return "计划量价", _quantities(text,notes,out,warnings)
    overlap = re.findall(r"(?:^|[，。；\n]|假设)([一-龥A-Za-z0-9]{1,16}?)清单覆盖"+N+"至"+N,text)
    overlap = [(name.removeprefix("假设"),a,b) for name,a,b in overlap]
    if len(overlap)>=2:
        return "清单交叉", _overlap(overlap,text,notes,out,warnings)
    capacity = re.search("补测单价每公里"+N+r"元[^。\n]*?每月可安排(\d+)个作业日，每作业日完成"+N+"公里",text)
    if capacity and data:
        return "补测能力", _capacity(data,text,capacity.groups(),notes,out,warnings)
    bounds = re.search(r"(PQI|PCI|RQI)年均衰减速率为"+N+"至"+N+r"分[\s\S]*?推迟(\d+)至(\d+)年",text)
    if bounds and data:
        return "衰减区间", _bounds(data,bounds.groups(),text,notes,out,warnings)
    compact = re.sub(r"[ \t　]+", "", text)
    periods = re.search(r"每段连续封闭工期均为(\d+)天[^。\n]*?可用施工窗口共(\d+)天",compact)
    if periods:
        scope = re.search(rf"{_ZONE}[、，,和与]{_ZONE}(?:两段|路段)?[，,]?$", compact[:periods.start()])
        refs = list(scope.groups()) if scope else list(dict.fromkeys(re.findall(r"摘\d+", initial or text)))
        if len(set(refs)) == 2:
            return "错峰施工", _sequence(data, compact, periods.groups(), refs, notes, out, warnings)
    delay = re.search(r"(?:等|延迟)(\d+)天[^。\n]*?调度费(?:假设)?增加"+N+"万元[^。\n]*?窝工费(?:假设)?每月"+N+"万元",text)
    if delay:
        days,fee,rate = map(_num,delay.groups())
        fee = _changed(text,"调度费",fee,"万元")
        rate = _changed(text,"(?:每月)?窝工费",rate,"万元")
        days = _changed(text,"(?:到货|材料)?延迟天数",days,"天")
        months = re.findall(r"按每月(\d+)天",text)
        basis = int(months[-1]) if months else 30
        if basis<=0:
            raise ValueError("计费月天数须为正数。")
        if not rate:
            raise ValueError("月窝工费为零，无正费用平衡点。")
        threshold = fee/rate
        notes.append(f"调度费{_fmt(fee)}万元，窝工费{_fmt(rate)}万元/月，平衡点为{threshold:.3f}月。按每月{basis}天线性折算仅作敏感性比较，{_fmt(days)}天顺延约{rate*days/basis:.3f}万元。")
        warnings.append("不足月计价规则待核，插排须确认工序独立。")
        out.append(dict(来源="委托延迟条件",延迟天数=days,调度万元=fee,月窝工万元=rate,盈亏平衡月=threshold,计费月天数=basis,计费依据="委托" if months else "敏感性假设",顺延试算万元=rate*days/basis))
        difference = rate*days/basis-fee
        choice = "插排" if difference>0 else "顺延" if difference<0 else "费用相同"
        out[-1].update(条件优选=choice,顺延减调度万元=difference)
        notes.append(f"若费用覆盖同一范围、工序独立且窗口允许，按给定增量费用比较，{choice}"+("。" if not difference else f"少支{_fmt(abs(difference))}万元，建议优先复核。"))
        scopes = re.findall(r"(?:整体顺延[，,]?(?:这|共|合计)?|顺延范围(?:改为|调整为))"+N+"米",text)
        if scopes:
            out[-1]["顺延范围米"] = _num(scopes[-1])
            notes.append(f"按补充说明，整体顺延涉及{scopes[-1]}米。仍以给定整项月费作对照，不按里程倍增；新增段是否另计窝工费、可否插排仍待核。")
        return "延迟费用",False
    tol = re.search("允许偏差±"+N,text)
    if tol and "移交" in text and "PCI" in text:
        return "交接偏差",_handover(text,_num(tol[1]),notes,out,warnings)
    single = re.search(r"单次审查周期为(\d+)个工作日，审查人力投入为(\d+)人",text)
    phases = re.findall(r"需(?:额外)?(\d+)个工作日投入(\d+)人",text)
    if single and phases:
        return "审查人日",_labor(single,phases,notes,out,warnings,data,text)
    life = re.findall("每公里(?:造价)?约"+N+"万元但有效期(?:可达|只有)?"+N+"[至到]"+N+"年",text)
    if life:
        return "简单年均成本",_life_cost(life,text,notes,out,warnings)
    crossing = re.search(r"年度(?:恶化率|降幅)(?:约|为)?"+N+r"[分，,。\s]*(?:推算)?(PCI|RQI|PQI)降至"+N+"以下",text)
    if crossing and data:
        return "触阈时间", _crossing(data,crossing,notes,out,warnings)
    return "",False


def _count(value):
    return int(value) if value.isdigit() else "零一二三四五六七八九十".index(value)


def _handover(text, tol, notes, out, warnings):
    pairs = re.findall(CODE+r"(?:路段|段)基准日PCI为?\s*"+N+r"[，,]移交前(?:目视)?预估PCI为?\s*"+N,text)
    notes.append(f"移交前目视预估PCI减基准日PCI，绝对差大于{_fmt(tol)}分才超差。")
    from .reconcile import _PAIR
    requested = re.search(r"(?<![十百\d])([一二三四五六七八九十]|\d+)段(?:路面|移交|评定|路段)",_PAIR.sub(" ",text))
    expected = _count(requested[1]) if requested else None
    if len({p[0] for p in pairs})!=len(pairs):
        raise ValueError("同一段存在多个PCI配对版本，请先核对批次。")
    for code,old,new in pairs:
        if max(_num(old),_num(new))>100:
            raise ValueError("PCI配对值超过百分制，需复核。")
        delta = _num(new)-_num(old)
        state = "超差" if abs(delta)>tol else "未超差"
        out.append(dict(来源=f"委托/{code}",基准PCI=_num(old),目视预估PCI=_num(new),差值=delta,偏差核验=state,
                        适用意见="暂缓沿用，复评后调整" if abs(delta)>tol else "同口径复核后可作编制参考"))
    if pairs:
        deviations = [r for r in out if r["偏差核验"]=="超差"]
        detail = "、".join(f"{r['来源'].split('/')[-1]}段{_fmt(r['差值'])}分" for r in deviations[:5])
        notes.append(f"{len(deviations)}段超差"+(f"（{detail}）" if detail else "")+"。")
    if expected and len(pairs)!=expected:
        warnings.append(f"委托{expected}段，已配对{len(pairs)}段，"+(f"缺{expected-len(pairs)}段，逐段待补。" if expected>len(pairs) else "记录超出委托范围。"))
    notes.append("按同桩号、方向、车道和时点关联两份证据，重复记录保留来源，冲突不平均。未超差须核实同口径后参考，超差复评后调整，缺配对暂不沿用。")
    if not pairs and not expected:
        warnings.append("缺逐段基准PCI与移交前目视预估PCI配对值，不能按全段统一判定。")
    warnings.append("目视估计不能替代同口径实测。")
    return bool(pairs) and (expected is None or expected==len(pairs))


def _labor(single, phases, notes, out, warnings, data, text):
    for name, work in (("一次审查",[single.groups()]),("分阶段审查",phases)):
        days = sum(int(d) for d,_ in work)
        labor = sum(int(d)*int(n) for d,n in work)
        out.append(dict(来源="委托审查条件",方案=name,净作业日=days,人日=labor))
        notes.append(f"{name}净作业{days}天，占用{labor}人日。")
    out[-1]["首阶段人日"] = int(phases[0][0])*int(phases[0][1])
    if "沥青" in text and "水泥" in text and data:
        asphalt = sum("沥青" in str(r.get("路面")) for r in data)
        concrete = sum("水泥" in str(r.get("路面")) for r in data)
        notes.append(f"当前沥青{asphalt}条、水泥{concrete}条。分类型核准适用阈值和版本后再判定，原表等级不能替代审查依据。")
        if asphalt and not concrete:
            notes.append(f"缺水泥记录，建议分阶段，先完成沥青{asphalt}条的审查，补齐水泥数据后单列复核，最后合并成果。统一审查须确认两类适用同一标准。")
    warnings.append("分阶段历时另加资料等待时间，先期成果仅限已覆盖部分。")
    return True


def _life_cost(pairs, text, notes, out, warnings):
    limits = re.findall(r"(?:资金|经费|预算)(?:上限|限额)(?:是|为|调整为|改为)?每公里"+N+"万元",text)
    cap = _num(limits[-1]) if limits else None
    for i,(p,lo,hi) in enumerate(pairs,1):
        price,low,high = _num(p),_num(lo),_num(hi)
        if low<=0 or low>high:
            raise ValueError("使用年限区间无效。")
        out.append(dict(来源=f"委托第{i}项",单价万元每公里=price,年均下界万元每公里=price/high,年均上界万元每公里=price/low))
        if cap is not None:
            out[-1].update(上限万元每公里=cap,余量万元每公里=cap-price,资金核验="超限" if price>cap else "额度内")
            notes.append(f"第{i}项按初始单价核对每公里上限{_fmt(cap)}万元，余{_fmt(cap-price)}万元/公里，{out[-1]['资金核验']}。")
        notes.append(f"第{i}项每公里{p}万元÷{lo}至{hi}年，简单年均约{price/high:.3f}至{price/low:.3f}万元/公里。")
    if cap is not None:
        within = [i for i,r in enumerate(out) if r["资金核验"]=="额度内"]
        labels = [m[1] or f"第{i}项" for i,m in enumerate(re.finditer(r"(铣刨加铺|预防性养护)?(?:假设)?每公里(?:造价)?约[\d.]+万元但有效期",text),1)]
        if not within:
            notes.append("各项初始单价均超限，需调整范围或另核资金。")
        elif len(within)==1:
            label = labels[within[0]] if len(labels)==len(out) else f"第{within[0]+1}项"
            notes.append(f"仅{label}进入预算内复核。病害类型、深度和结构承载满足适用条件后再调整原计划，结构不足时不能为压低费用直接替换。")
    warnings.append("未计折现、期间养护及残值；病害与措施适用性需独立校核。")
    return True



def _crossing(data,match,notes,out,warnings):
    rate,metric,threshold = _num(match[1]),match[2],_num(match[3])
    if not rate:
        raise ValueError("零年降幅无法推算未来首次低于阈值的时间。")
    groups = {}
    for row in data:
        identity = tuple(row.get(k) for k in ("路线","管理段","地区","方向","车道","起点m","终点m"))
        groups.setdefault(identity,[]).append(row)
    for group in groups.values():
        last_year = max(_num(r["年份"],integer=True) for r in group)
        latest = [r for r in group if int(r["年份"])==last_year]
        if len(latest)!=1:
            raise ValueError("最近年度同一空间单元不唯一，基期值待核。")
        base = _num(latest[0].get(metric))
        ordered = sorted(group,key=lambda r:_num(r["年份"]))
        if "PQI" in match.string and any(str(r.get("PQI")) in {"","None","空白","-"} for r in ordered):
            values = [_num(r[metric]) for r in ordered if str(r.get(metric)) not in {"","None","空白","-"}]
            if any(b>a for a,b in zip(values,values[1:])):
                notes.append(f"{metric}期间有回升，不能按单调下降认定紧迫性。")
            observed = latest[0].get("PQI")
            if str(observed) not in {"","None","空白","-"}:
                notes.append(f"末年PQI实测{_fmt(_num(observed))}分，历史缺测假设不得覆盖该值。")
            notes.append("时机外推可靠程度低。建议先用同期同类记录复核，缺可比参数不补值。过早介入会挤占窗口，推迟可能漏掉局部劣化，先预留复核窗口再按新证据调整。")
        years = (base-threshold)/rate
        steps = 0 if years<0 else math.floor(years)+1
        out.append(dict(来源=latest[0]["行号"],指标=metric,基期年=last_year,基值分=base,假设年降幅分=rate,
                        假设阈值分=threshold,首次低于年份=last_year+steps,首次低于所需整年=steps))
        if steps:
            notes.append(f"{metric}按固定年降幅，({_fmt(base)}−{_fmt(threshold)})÷{_fmt(rate)}≈{years:.3f}年达到给定值，严格低于须到第{steps}个年末，即{last_year+steps}年。")
        else:
            notes.append(f"基期{metric}已低于给定值。")
    warnings.append("仅为线性假设，不能作为实测趋势或规范时限；缺测年份的假定降幅不能直接替代后续实测。")
    return True
