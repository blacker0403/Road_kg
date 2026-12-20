"""Explicit arithmetic scenarios in user-supplied prose. No tools or model calls."""
from __future__ import annotations

import itertools
import math
import re
from decimal import Decimal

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


def _bounds(data, params, text, notes, out, warnings):
    metric, low, high, start, end = params
    low, high = _num(low),_num(high)
    if high<low or not 1<=int(start)<=int(end)<=50:
        raise ValueError("衰减区间或年限无效。")
    growth = re.search(r"交通量年均增长"+N+"%",text)
    notes.append(f"{metric}按基值减年数×{_fmt(low)}至{_fmt(high)}分作线性敏感性试算。")
    separate = set(re.findall(r"(摘\d+)[^摘，。；\n]{0,15}(?:单独|另设|不能共用|不适用)",text))
    for row in data:
        base = _num(row[metric])
        if row["行号"] in separate:
            out.append(dict(来源=row["行号"],基期年=row["年份"],指标=metric,基值=base,
                            状态="单列，待独立基准及衰减率",下界=None,上界=None))
            warnings.append(f"{row['行号']}按最新条件单列，保留原检测值，另核干预前后时点、独立起点与衰减率，不套用共同曲线。")
            continue
        for n in range(int(start),int(end)+1):
            item = dict(来源=row["行号"],基期年=row["年份"],指标=metric,指标单位="分",情景年份=int(row["年份"])+n,推迟年数=n,基值=base,
                        下界=base-high*n,上界=base-low*n)
            if growth:
                item["交通量相对倍数"] = (1+_num(growth[1])/100)**n
            out.append(item)
        notes.append(f"{row['行号']}第{end}年{_fmt(item['下界'])}–{_fmt(item['上界'])}分。")
    if "PCI" in text and metric!="PCI":
        warnings.append("缺少PCI衰减模型，不能把其他指标降幅或交通增长直接折算成PCI触阈年份。")
        return False
    return not separate


def _sequence(data, text, params, costs, notes, out, warnings):
    days, window = map(int,params)
    days = int(_changed(text,"每段(?:连续封闭)?工期",days,"天"))
    window = int(_changed(text,"(?:可用)?施工窗口",window,"天"))
    refs = list(costs)
    amount = sum(_num(v) for v in costs.values())*days
    notes.append(f"连续串行占用{2*days}天，窗口余{window-2*days}天。两种顺序绕行总成本相同，均为{days}×({_fmt(_num(costs[refs[0]]))}+{_fmt(_num(costs[refs[1]]))})={_fmt(amount)}万元。")
    rates = re.search("PCI年降幅分别为"+N+"分和"+N+"分",text)
    by_ref = {}
    if rates and re.findall(r"摘\d+",text)[:2]==refs:
        by_ref = {ref:_num(value) for ref,value in zip(refs,rates.groups())}
    for ref,value in re.findall(r"(摘\d+)[^摘。；\n]{0,32}?(?:PCI)?年降幅(?:调整为|改为|修正为|变更为)"+N+"分",text):
        if ref in refs:
            by_ref[ref] = _num(value)
    traffic = dict(re.findall(r"(摘\d+)(?:路段)?(?:日均交通量)?为(\d+)辆",text))
    records = {k:_lookup(data,k) for k in refs}
    spans = sorted((_num(r["起点m"]),_num(r["终点m"])) for r in records.values())
    if spans[1][0]>spans[0][1]:
        warnings.append(f"两段桩号间隔{_fmt(spans[1][0]-spans[0][1])}米，不能直接视为相接。")
    for a,b in itertools.permutations(refs):
        item = dict(来源=f"{a}/{b}",顺序=f"{a}→{b}",占用天数=2*days,窗口余量天=window-2*days,绕行成本万元=amount)
        if b in by_ref:
            item["后段年降幅分"] = by_ref[b]
            loss = by_ref[b]*days/365
            item["后段等待损失分"] = round(loss,5)
            notes.append(f"若按365日线性摊算，{a}先做时{b}等待损失约{loss:.3f}分。")
        if all(k in traffic for k in refs):
            item["作业期暴露车次"] = days*sum(int(traffic[k]) for k in refs)
        out.append(item)
    if window<2*days:
        warnings.append("串行作业超过可用窗口，两种顺序均不可行。")
    elif len(by_ref)==2 and len(set(by_ref.values()))>1:
        priority = max(by_ref,key=by_ref.get)
        notes.append(f"以减少等待损失为目标，建议{priority}先做，其假设年降幅{_fmt(by_ref[priority])}分更大。")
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
    notes.append(f"各单元仅做一次，未折现总额均为{_fmt(total)}万元。")
    warnings.append("有效期不等于性能不降，整体年均衰变不能直接作为各单元干预后曲线。")
    return False


def _quantities(text, notes, out, warnings):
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
    periods = re.search(r"每段连续封闭工期均为(\d+)天[^。\n]*?可用施工窗口共(\d+)天",text)
    costs = dict(re.findall(r"(摘\d+)绕行(?:增加)?成本(?:假设)?每天"+N+"万元",text))
    if periods and len(costs)==2:
        return "错峰施工", _sequence(data,text,periods.groups(),costs,notes,out,warnings)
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
        return "审查人日",_labor(single,phases,notes,out,warnings)
    life = re.findall("每公里(?:造价)?约"+N+"万元但有效期(?:可达|只有)?"+N+"[至到]"+N+"年",text)
    if life:
        return "简单年均成本",_life_cost(life,text,notes,out,warnings)
    crossing = re.search(r"年度(?:恶化率|降幅)(?:约|为)?"+N+r"[分，,。\s]*(?:推算)?(PCI|RQI|PQI)降至"+N+"以下",text)
    if crossing and data:
        return "触阈时间", _crossing(data,crossing,notes,out,warnings)
    return "",False


def _handover(text, tol, notes, out, warnings):
    pairs = re.findall(CODE+r"(?:路段|段)基准日PCI为?\s*"+N+r"[，,]移交前(?:目视)?预估PCI为?\s*"+N,text)
    notes.append(f"按假设口径，|移交前预估PCI−基准日PCI|>{_fmt(tol)}才超差。")
    for code,old,new in pairs:
        delta = _num(new)-_num(old)
        state = "超差" if abs(delta)>tol else "未超差"
        out.append(dict(来源=f"委托/{code}",基准PCI=_num(old),目视预估PCI=_num(new),差值=delta,偏差核验=state))
        notes.append(f"{code}差{_fmt(delta)}分，{state}。")
    if not pairs:
        warnings.append("缺逐段基准PCI与移交前目视预估PCI配对值，不能按全段统一判定。")
    warnings.append("目视估计不能替代同口径实测，超差段优先复评。")
    return bool(pairs)


def _labor(single, phases, notes, out, warnings):
    for name, work in (("一次审查",[single.groups()]),("分阶段审查",phases)):
        days = sum(int(d) for d,_ in work)
        labor = sum(int(d)*int(n) for d,n in work)
        out.append(dict(来源="委托审查条件",方案=name,净作业日=days,人日=labor))
        notes.append(f"{name}净作业{days}天，占用{labor}人日。")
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
