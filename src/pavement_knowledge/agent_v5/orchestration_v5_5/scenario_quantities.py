"""Dimensioned, user-supplied scenarios. All outputs are conditional on the stated inputs."""
from __future__ import annotations

import re
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from .tabular import _text
from .diagnosis import _basis, _score
from .lifecycle import compare_lifecycle
from .investigation_choice import compare_investigation
from .worksheet import _fmt, _num

N = r"\d+(?:\.\d+)?"
STATION = r"K\d+\+\d{1,3}"
METRIC = r"PCI|RQI|PQI|RDI|PBI"


def _last(pattern, text):
    values = re.findall(pattern, text)
    return _num(values[-1]) if values else None


def _deflection(text, out, notes, warnings):
    if "弯沉" not in text:
        return
    threshold = _last(rf"(?:降低幅度|降幅|阈值)(?:阈值)?(?:不足|低于|改为|为|至少|不低于)({N})%", text)
    pairs = {}
    conflicts = set()
    for part in re.split(r"[；;。\n]|(?=第[一二三四五六七八九十\d]+段)", text):
        before = _last(rf"前弯沉值?[为约]?({N})", part)
        after = _last(rf"后弯沉值?[为约]?({N})", part)
        if before is None or after is None:
            if before is not None or after is not None:
                warnings.append("弯沉前后配对不完整，该组未判达标。")
            continue
        span = re.search(rf"({STATION})[至到—-]({STATION})", part)
        name = span[0] if span else f"第{len(pairs)+1}组"
        units = re.findall(r"(?:单位)?((?:0\.\d+)?mm|毫米)", part)
        if len(set(units))>1:
            warnings.append(f"{name}弯沉单位不一致，需统一后计算。")
            continue
        record=(before,after,units[0] if units else "同单位假设")
        if name in pairs and pairs[name]!=record:
            conflicts.add(name)
            warnings.append(f"{name}前后值存在冲突，未替用户选定。")
        pairs[name]=record
    for name in conflicts:
        pairs.pop(name)
    for name,(before,after,unit) in pairs.items():
        change = (before-after)*100/before if before else None
        passed = change>=threshold if change is not None and threshold is not None else None
        out.append(dict(核查项="假设弯沉变化", 来源="委托假设", 范围=name, 单位=unit, 处治前=before,
                        处治后=after, 降低值=before-after, 达标=passed,
                        **{"降低幅度%":change,"最低降幅%":threshold}))
        if change is None:
            warnings.append(f"{name}前值为零，降幅无定义。")
        else:
            verdict = "待核" if passed is None else "达标" if passed else "未达标"
            notes.append(f"{name}降幅{change:.2f}%，{verdict}。")
    if pairs:
        if threshold is None:
            warnings.append("未明确降幅门槛，暂不判达标。")
        else:
            notes.append(f"按假设降幅≥{_fmt(threshold)}%判达标，未达标{sum(r.get('达标') is False for r in out)}段。")


def _costs(text, out, notes, warnings, rows=()):
    approved = _last(rf"预算批复(?:为)?(?:假设)?({N})万元",text)
    planned = _last(rf"原编计划数?(?:为)?(?:假设)?({N})万元",text)
    if approved is not None and planned is not None:
        out.append(dict(核查项="假设预算差额",来源="委托假设",计划万元=planned,批复万元=approved,
                        计划减批复万元=planned-approved))
        notes.append(f"计划减批复为{_fmt(planned-approved)}万元。按批复控制，优先保留必要作业，延期会延后效果。")
        if "压缩" in text and ("延期" in text or "延至" in text):
            for option,retained in (("压缩至批复",min(approved,planned)),("整体延期",Decimal(0))):
                now = option == "压缩至批复"
                out.append(dict(核查项="资金调整",来源="委托假设",安排=option,本年保留万元=retained,
                                计划未覆盖万元=planned-retained,可释放上限万元=approved-retained,实际可调剂万元=None,
                                养护效果="优先保留关键功能，减项范围的风险仍在" if now else "本期无新增处治效果，复测等待期风险",
                                工期条件="须能独立完工并验收，核对缩量后的连续作业窗口" if now else "复核次年额度、季节窗口和重新进场时间",
                                取舍条件="风险紧迫且能拆分时优先" if now else "仅在允许等待且本期难以形成完整功能时考虑"))
            notes.append(f"压缩后额度余{_fmt(max(Decimal(0), approved-planned))}万元。整体延期最多释放{_fmt(approved)}万元，"
                         "次年须另核资金、工期与延误风险。风险紧迫且可独立完工时优先压缩，不能拆分时先核过渡防护和等待风险。")
        warnings.append(f"差额不代表可调剂资金。即使整体延期，也只能核实批复{_fmt(approved)}万元中的未占用部分。")
    labour = re.findall(rf"([\u4e00-\u9fa5]{{1,15}})需({N})个?工日[、，,]每工日({N})元",text)
    for raw,days,price in labour:
        label = raw.split("假设")[-1]
        if not label:
            continue
        extra = _last(rf"费(?:为)?({N})元[^。\n]{{0,20}}计入{re.escape(label)}",text)
        total = _num(days)*_num(price)+(extra or 0)
        out.append(dict(核查项="假设人工费",来源="委托假设",方案=label,工日=_num(days),工日单价元=_num(price),
                        附加费元=extra or 0,费用元=total))
        notes.append(f"{label}{days}工日，含已列附加费共{_fmt(total)}元。")
    if len(labour)==2 and len(out)>=2 and all("费用元" in r for r in out[-2:]):
        a,b = out[-2:]
        notes.append(f"后者减前者为{_fmt(b['费用元']-a['费用元'])}元、{_fmt(b['工日']-a['工日'])}工日。同等有效时优先低成本方案。")
    if compare_investigation(text, rows, out, notes, warnings):
        return
    costs = re.findall(rf"([\u4e00-\u9fa5]{{1,14}})费用约?({N})万元[、，,]工期({N})天",text)
    if len(costs)==2:
        for label,cost,days in costs:
            out.append(dict(核查项="假设费用工期",来源="委托假设",方案=label.split("假设")[-1],费用万元=_num(cost),工期天=_num(days)))
        a,b=out[-2:]
        notes.append(f"第二项减第一项费用{_fmt(b['费用万元']-a['费用万元'])}万元，工期{_fmt(b['工期天']-a['工期天'])}天。")
        if "调查" in text:
            warnings.append("调查提供诊断证据，不能折算为实施工程的延寿效果。")


_SYMMETRY = re.compile(r"(?:上下行|完全|假设的?[上下]行)(不?对称)")
_DIRECTION_RATE = re.compile(rf"(上行|下行)(?:单价)?(?:为|改为|调整为|按)?([-−负]?{N})(万元|元)/([a-zA-Z²0-9]+|平方米|[一-龥])")


def _area(text, units, out, notes, warnings, *, ratio=Decimal(1)):
    prices = {}
    symmetry = _SYMMETRY.findall(text)
    mirror = bool(symmetry and symmetry[-1]=="对称")
    for turn in text.splitlines():
        updates = {}
        for match in _DIRECTION_RATE.finditer(turn):
            direction, raw, currency, unit = match.groups()
            if unit not in ("平方米","m²","m2") or raw.startswith(("-", "−","负")):
                warnings.append("分方向报价应为非负面积单价，需核对单位。")
                return
            rate = _num(raw)*(10000 if currency=="万元" else 1)
            if direction in updates and updates[direction]!=rate:
                warnings.append("同一方向存在多项单价，需指定生效价格。")
                return
            updates[direction]=rate
        if not updates and symmetry:
            shared = re.findall(rf"([-−负]?{N})(万元|元)/(?:平方米|m²|m2)", turn)
            if len(set(shared))==1:
                raw,currency=shared[0]
                if raw.startswith(("-", "−","负")):
                    warnings.append("共用面积报价不能为负数。")
                    return
                updates=dict.fromkeys(("上行","下行"),_num(raw)*(10000 if currency=="万元" else 1))
            elif shared:
                warnings.append("共用面积报价有多个版本，需核对。")
                return
        prices.update(updates)
    if not prices:
        return
    widths = {}
    for direction,raw in re.findall(rf"(上行|下行)?(?:(?:计价|路面|车道)?宽度|净宽)(?:为|改为)?({N})米",text):
        widths[direction]=_num(raw)
    directions={g[-1].get("方向") for g in units}
    geometry = {}
    combined = Decimal(0)
    for direction,price in prices.items():
        width=widths.get(direction,widths.get(""))
        if not width:
            warnings.append(f"缺{direction}计价宽度，分方向费用为各自长度×宽度×单价。")
        matches = [g[-1] for g in units if g[-1].get("方向")==direction]
        mirrored=False
        if not matches and mirror and len(directions)==1 and directions<=set(prices):
            matches = [g[-1] for g in units]
            mirrored=True
            warnings.append(f"{direction}仅按对称假设，缺该方向原表。")
        if not matches:
            warnings.append(f"缺{direction}可绑定里程。")
            continue
        geometry[direction]=sorted((_num(r["起点m"]),_num(r["终点m"])) for r in matches)
        values=[None if mirrored else _score(r,"PCI") for r in matches]
        low=min((v for v in values if v is not None),default=None)
        amount=Decimal(0)
        for r,value in zip(matches,values):
            length=_num(r["长度m"])
            amount+=length*price*ratio
            out.append(dict(核查项="假设面积费用",来源=str(r.get("行号","待核")),方向=direction,
                            对称假设=mirrored,起点米=_num(r["起点m"]),终点米=_num(r["终点m"]),长度米=length,
                            单价元每平方米=price,每米宽费用元=length*price*ratio,宽度米=width,
                            面积平方米=length*width*ratio if width else None,费用元=length*width*price*ratio if width else None,
                            PCI=value,组内PCI最低=value==low if value is not None else None))
        notes.append(f"{direction}每米计价宽度{_fmt(amount)}元。")
        if width:
            combined+=amount*width
            notes.append(f"按宽{_fmt(width)}米共{_fmt(amount*width)}元。")
        if low is not None and len(set(values)-{None})>1:
            refs="、".join(str(r.get("行号")) for r,v in zip(matches,values) if v==low)
            notes.append(f"{direction}{refs}的PCI为{_fmt(Decimal(str(low)))}，组内最低，优先核查。")
    if len(geometry)>1:
        if geometry["上行"]!=geometry["下行"]:
            warnings.append("两方向分段范围不一致，须核对缺段和分界。")
        if all(widths.get(d,widths.get("")) for d in geometry):
            notes.append(f"已匹配双向合计{_fmt(combined)}元。")
        notes.append("建议按方向拆分便于追溯。合并时保留方向单价及面积，各计一次则与拆分差额为0元。")


def _lengths(text, units, out, notes, warnings, *, structured=None, ratio=Decimal(1)):
    from .cost_scopes import structure_rates, structure_widths
    if not units:
        return
    if structured is None:
        structured = structure_rates(text)
    if structured:
        widths = structure_widths(text)
        notes.append("按原表构造物逐段匹配分项报价，不套用统一单价。")
        for label, rate in structured.items():
            if rate is None:
                warnings.append(f"{label}单价冲突或单位无效，生效报价待核。")
    else:
        rates = [m.groups() for m in re.finditer(rf"每(百米|公里|米)({N})(万元|元)",text)
                 if not re.search(r"(?:预算|额度|经费上限|资金上限)(?:上限)?(?:约|为|按|只有|大约|限制在|控制在)*$",text[:m.start()])]
        if not rates or not re.search("单价|经费|预算|费用比较|初始投入",text):
            return
        if re.search(rf"每(?:百米|公里|米){N}(?:万元|元)/",text):
            warnings.append("单价同时出现长度和其他分母，单位冲突，未计总额。")
            return
        if len(set(rates))>1 and not re.search("单价(?:改为|调整为)每",text):
            return
        scale, price, currency = rates[-1]
        uniform = _money(price,currency)/{"百米":100,"公里":1000,"米":1}[scale]
    caps=re.findall(rf"(?:(?:经费|预算)(?:上限)?|资金上限)(?:为|改为|调整为|提高到)?(?:假设)?({N})(万元|元)(?!/)",text)
    budget=_money(*caps[-1]) if caps else None
    subtotal=Decimal(0)
    details=[]
    for group in units:
        r=group[-1]
        kind=_text(r.get("构造物")).removesuffix("段")
        quote=structured.get(kind)
        if (structured and quote is None) or len({_num(x["长度m"]) for x in group})!=1:
            warnings.append(f"{kind or '构造物未知'}的单价或长度待核，未计入费用。")
            continue
        length=_num(r["长度m"])
        detail=dict(核查项="假设分段费用",来源=str(r.get("行号","待核")),构造物=kind,长度米=length)
        rate=quote.wan if structured else uniform
        if quote and quote.per_area:
            width = widths.get(kind, widths.get(""))
            detail.update(计量比例=ratio,单价元每平方米=rate*10000,每米宽费用元=length*ratio*rate*10000)
            if not width:
                warnings.append(f"{kind}缺有效计价宽度，暂列每米宽费用。")
                out.append({**detail, "费用万元": None})
                continue
            detail.update(宽度米=width,面积平方米=length*width*ratio)
            rate *= width*ratio
        amount=rate*length
        details.append({**detail,"每米单价万元":rate,"费用万元":amount})
        subtotal+=amount
    out.extend(details)
    if len(details) != len(units):
        if details:
            notes.append(f"已配价{len(details)}段小计{_fmt(subtotal)}万元。")
        warnings.append("尚有单元的工程量或单价待核，暂不计算全范围合计和预算余额。")
        return
    balance=budget-subtotal if budget is not None else None
    out.append(dict(核查项="假设范围合计",来源="摘录去重单元",合计万元=subtotal,预算万元=budget,余额万元=balance))
    notes.append(f"同一单元历年只计一次，共{len(details)}段，假设合计{_fmt(subtotal)}万元。")
    if balance is not None and balance<0:
        notes.append(f"缺口{_fmt(-balance)}万元。若需全覆盖则申请补足，否则先保留必要处置，按整段暂缓。")
        choices=[r for r in details if r["费用万元"]>=-balance]
        if choices:
            pick=min(choices,key=lambda x:x["费用万元"])
            notes.append(f"仅按最少削减金额试算，可暂缓{pick['来源']}的{_fmt(pick['长度米'])}米，余{_fmt(balance+pick['费用万元'])}万元，须先核其风险。")
    elif balance is not None:
        notes.append(f"范围内余{_fmt(balance)}万元，不能据此认定全线足额。")


def _annual(text, units, out, notes, warnings):
    if len(units)!=1:
        return
    rows=units[0]
    observations={int(r["年份"]):r for r in rows}
    if len(rows)!=len(observations):
        warnings.append("同一基期存在多条记录，推演须先核对。")
        return
    sections=re.split(r"[；;。\n]",text)
    forecasts=[]
    for section in sections:
        cost=_last(rf"投入({N})万元",section)
        anchor=re.search(rf"以(\d{{4}})年({METRIC})为基期",section)
        if not anchor or cost is None:
            continue
        base=int(anchor[1])
        target=re.search(r"推演(\d{4})年",section)
        period=re.search(r"推演([一二两三四五六七八九\d]+)年",section)
        if target:
            end=int(target[1])
        elif period and len(period[1])==1:
            end=base+(int(period[1]) if period[1].isdigit() else "零一二三四五六七八九".index(period[1].replace("两","二")))
        else:
            continue
        if base not in observations or not 0<end-base<=50:
            continue
        rates=re.findall(rf"({METRIC})(?:为基期按)?年衰减率?({N})(?![\d.%])",section)
        for metric,raw in rates:
            row=observations[base]
            score=_num(row.get(metric))
            change=-_num(raw)*(end-base)
            item=dict(核查项="假设投入对照",来源=str(row.get("行号","待核")),指标=metric,基期年=base,
                      基期分=score,推演年=end,推演分=score+change,投入万元=cost,变化分=change,
                      每万元变化分=change/cost if cost else None)
            forecasts.append(item)
            notes.append(f"{_fmt(cost)}万元假设，{base}至{end}年{metric}推至{_fmt(score+change)}分，变化{_fmt(change)}分。")
    if forecasts:
        out.extend(forecasts)
        warnings.append("表列单位投入对应的基期变化。不同基期及期限不能直接排序，缺同期未处治对照，无法推断净改善。")


def _growth(text, units, out, notes, warnings):
    """Evaluate a dated traffic window against matched history, never calibrate a model."""
    periods = re.findall(r"(\d{4})年?至(\d{4})年[^。\n]{0,15}交通量", text)
    if not periods or "交通增长修正系数" not in text:
        return
    fields = set(re.findall(rf"({METRIC})(?:年均|每年|年)?(?:衰减|下降|降幅)", text))
    if not fields:
        fields = set(re.findall(METRIC, text))
    if len(fields) != 1 or len(units) != 1 or len(set(periods)) != 1:
        warnings.append("需确认唯一的修正指标、同址记录及交通假设起止年，未跨段或跨指标合算。")
        return
    metric = fields.pop()
    # Treat "from X to Y" as one revision. Do not combine two contradictory current values.
    rates = []
    factor = None
    for line in text.splitlines():
        line = re.sub(rf"年均{N}%改为年均", "年均", line)
        values = re.findall(rf"(?:年均(?:增长率?)?|年增长率)(?:为|改为|调整为)?([-−负]?{N})(%?)", line)
        if values:
            valid = {_num(n) if u == "%" and not n.startswith(("-", "−", "负")) else None for n,u in values}
            rates.append(valid.pop() if len(valid) == 1 else None)
        factors = re.findall(rf"交通增长修正系数(?:为|改为|调整为)?([-−负]?{N})(%?)", line)
        if factors:
            valid = {_num(n) if not u and not n.startswith(("-", "−", "负")) else None for n,u in factors}
            factor = valid.pop() if len(valid) == 1 else None
    if not rates or rates[-1] is None or factor is None:
        warnings.append("交通增长率需明确百分数，修正系数及其单位须一致。未沿用被更正的数据。")
        return
    first, last = map(int,periods[-1])
    group = units[0]
    # Later observations, if supplied, can never move or tune the historical anchor.
    records = [r for r in group if int(r["年份"]) < first]
    if len(records) < 2 or int(records[-1]["年份"]) != first-1 or not 0 <= last-first < 50:
        warnings.append("递推须核对前后年份与预测起点。")
        return
    a, b = records[0], records[-1]
    if (len({int(r["年份"]) for r in records}) != len(records)
            or len({(_basis(r, metric), r.get("口径")) for r in records}) != 1
            or any(_score(r,metric) is None for r in (a,b))):
        warnings.append("起末观测缺失、同年重复或评分口径不同，不能合算历史斜率。")
        return
    score = _num(b[metric])
    decay = (_num(a[metric])-score) / (first-1-int(a["年份"]))
    growth = rates[-1]
    previous = rates[0] if len(rates) > 1 and rates[0] != growth else None
    additive = "叠加" in text and not any(w in text for w in ("乘以","相乘","×"))
    bounded = lambda z: z if 0 <= z <= 100 else None
    for year in range(first,last+1):
        t = year-first+1
        trend = score-decay*t
        data = dict(核查项="假设交通情景", 来源=f"{a.get('行号')}、{b.get('行号')}", 指标=metric,
                    基期年=first-1, 基期分=score, 推演年=year, 历史年均衰减分=decay,
                    未修正线性外推分=bounded(trend), 交通量相对基期倍数=(1+growth/100)**t,
                    修正系数=factor, **{"增长率%":growth})
        if previous is not None:
            data.update(原增长率百分数=previous, 原交通倍数=(1+previous/100)**t)
        if additive:
            # Separate unit interpretations. Neither one is selected as an estimated fact.
            data.update(小数代入分=bounded(trend-factor*growth*t/100),
                        百分点代入分=bounded(trend-factor*growth*t))
            if previous is not None:
                data.update(原增长率小数代入分=bounded(trend-factor*previous*t/100),
                            原增长率百分点代入分=bounded(trend-factor*previous*t))
        out.append(data)
    notes.append(f"从{first-1}年{metric}实测{_fmt(score)}分起，历史年均降幅{_fmt(round(decay,5))}分，"
                 f"按现行年增长{_fmt(growth)}%计算交通倍数。")
    if decay < 0:
        notes.append("历史端点净回升，不能把负降幅当成持续改善的保证。")
    if previous is not None:
        notes.append(f"原年增长{_fmt(previous)}%仅作变更对照，{last}年交通倍数从"
                     f"{_fmt(round(data['原交通倍数'],5))}变为{_fmt(round(data['交通量相对基期倍数'],5))}。")
    if additive:
        def show(key):
            value = data[key]
            return "越界停算" if value is None else _fmt(round(value,5))+"分"
        notes.append(f"若按加法，年降幅为历史降幅加{_fmt(factor)}乘增长率。{last}年未修正为{show('未修正线性外推分')}，"
                     f"增长率用小数代入为{show('小数代入分')}，用百分点代入为{show('百分点代入分')}。")
        warnings.append("两列是同一算式的单位敏感性检查。未明确修正系数对应的增长率单位，不能选定唯一预测或据此确定资金峰值。")
    else:
        warnings.append("年降幅的加法或乘法关系与系数单位待核。未把交通倍数直接当作评分变化。")
    warnings.append("线性外推仅列百分制内的数值。资金需求还需介入条件、处治工程量与单价。")


def quantify(text, rows, group_rows, out, notes, warnings, *, unit_prices_handled=False):
    raw = text
    text=re.sub(r"[ \t　]+","",text)
    start=len(out)
    _joint_limits(text,rows,out,notes,warnings)
    _deflection(text, out, notes, warnings)
    _costs(text, out, notes, warnings, rows)
    _funding(text, out, notes, warnings)
    if not rows and "追加条件" in text:
        cutoff=_last(rf"PQI低于({N})",text)
        if cutoff is not None:
            conditions=re.search(r"PQI低于[^。\n]+",text)
            notes.append(f"拟按委托条件联筛，{conditions[0]}。")
            warnings.append("缺逐段评定、病害明细和年度计划，无法确认命中数。截止日之后未更新的检测结果时效存疑。")
    groups = group_rows(rows) if rows and re.search("每百米|每公里|每米|元/|衰减|每段需|延迟|交通增长修正系数",text) else []
    if not unit_prices_handled and compare_lifecycle(raw, groups, out, notes, warnings):
        notes.insert(0, "以下按委托假设试算，不作为实测或批复。")
        return
    owns_prices = _portfolio(text,groups,out,notes,warnings)
    if groups:
        _visits(text,groups,out,notes,warnings)
        _delays(text,groups,out,notes,warnings)
        if not owns_prices and not unit_prices_handled and re.search(r"每(?:米|百米|公里)\d|元/(?:m²|平方米|m2)",text) and _disjoint(groups,warnings):
            _area(text,groups,out,notes,warnings)
            if not _alternatives(text,groups,out,notes,warnings):
                _lengths(text,groups,out,notes,warnings)
        if "衰减" in text:
            _annual(text,groups,out,notes,warnings)
        if "交通增长修正系数" in text:
            _growth(text,groups,out,notes,warnings)
    if len(out)>start:
        notes.insert(0,"以下按委托假设试算，不作为实测或批复。")


def _portfolio(text,units,out,notes,warnings):
    count = re.search(r"([一二三四五六七八九两]|\d+)个?路段",text)
    size = _last(rf"各路段长度均按({N})米",text)
    prices = re.findall(rf"([\u4e00-\u9fa5]{{1,12}})综合单价为每公里({N})万元",text)
    budget = _last(rf"资金上限(?:从{N}万元)?(?:提高到|改为|为|降至)({N})万元",text)
    if not count or not size or len(prices)!=2 or budget is None:
        return
    n=int(count[1]) if count[1].isdigit() else "零一二三四五六七八九".index(count[1].replace("两","二"))
    if not 1<n<=10000:
        return
    (major,x),(minor,y)=prices
    extra=_last(rf"{re.escape(major)}费用需额外分摊(?:假设)?({N})万元",text)
    if "额外分摊" in text and extra is None:
        warnings.append("需核定附加费用的方案和计入次数。")
        return True
    if len(units)!=n:
        warnings.append(f"原表仅匹配{len(units)}个单元，与假设{n}段不一致。不能据此给出逐段排序。")
    # Cost is affine on the declared integer domain 1 <= k <= n. Preserve
    # the two requested examples and any intervening affordability boundary.
    offset = size*n*_num(y)/1000 + (extra or 0)
    slope = size*(_num(x)-_num(y))/1000
    minimum = 1 if extra is not None else 0
    lower,upper = minimum,n
    if slope > 0:
        upper = min(n, int(((budget-offset)/slope).to_integral_value(rounding=ROUND_FLOOR)))
    elif slope < 0:
        lower = max(minimum, int(((budget-offset)/slope).to_integral_value(rounding=ROUND_CEILING)))
    elif offset > budget:
        upper = -1
    feasible = lower <= upper
    domain = f"按至少1段采用{major}且分摊一次试算" if minimum else "按两种工法覆盖全部区段试算"
    if feasible:
        notes.append(f"{domain}，预算内可安排{major}{lower}至{upper}段，其余采用{minor}。")
    else:
        notes.append(f"{domain}，无可覆盖全部{n}段的预算内组合。")
    priority = "无指定先后"
    if any(w in text for w in ("优先安排应急","应急优先","先安排应急")):
        priority = "先核委托指定的应急范围，普通项目随后复核"
        notes.append(f"{priority}。若指定范围按1段试算，余下{n-1}段先分安全风险，再按同口径损伤程度分批，"
                     "未配对的区段暂不强排序。" + ("应急分摊仅计一次。" if extra is not None else ""))
    examples = {minimum, 1, n}
    for k in sorted(examples | {lower,upper} if feasible else examples):
        total=offset+k*slope
        out.append(dict(核查项="假设组合",来源="委托等长假设",方案一=major,方案二=minor,方案一段数=k,
                        方案二段数=n-k,每段米=size,附加万元=extra or 0,合计万元=total,余额万元=budget-total,
                        预算可行=total<=budget,先后约束=priority,方案一可行最少段数=lower if feasible else None,
                        方案一可行最多段数=upper if feasible else None))
        notes.append(f"{major}{k}段、{minor}{n-k}段共{_fmt(total)}万元，余额{_fmt(budget-total)}万元。")
    warnings.append("组合仅核预算，优先复核低PCI段病害，RQI尚可不能代替结构核验。各段工法仍需逐项确认。")
    return True


def _visits(text,units,out,notes,warnings):
    rate=re.search(rf"每段需({N})个工作日[、，,]费用约?({N})万元",text)
    if not rate or not units:
        return
    wanted=set(re.findall(r"摘\d+",text))
    refs={str(r.get("行号")) for group in units for r in group}
    if wanted-refs:
        warnings.append("点名摘录有缺失，未外推其补测费。")
    samples=[g for g in units if any(str(r.get("行号")) in wanted for r in g)]
    for subset in ([samples,units] if 0<len(samples)<len(units) else [units]):
        days,cost=len(subset)*_num(rate[1]),len(subset)*_num(rate[2])
        out.append(dict(核查项="假设补测范围",来源="、".join(str(g[-1].get("行号")) for g in subset),
                        段数=len(subset),串行工作日=days,费用万元=cost))
        notes.append(f"补测{len(subset)}段串行需{_fmt(days)}个工作日、{_fmt(cost)}万元。")
    if samples:
        notes.append("先查点名异常段，再决定是否扩大。直接采信可省补测费，但保留误排风险。")
    life=_last(r"设计使用年限为(\d+)年",text)
    used=_last(r"已使用(\d+)年",text)
    if life is not None and used is not None:
        notes.append(f"假设设计年限还余{_fmt(life-used)}年，若指标提前越界，应在越界前复核。")


def _delays(text,units,out,notes,warnings):
    anchor=re.search(r"以(\d{4})年数据为基期",text)
    delay=re.search(r"延迟(\d{1,2}年(?:[、，,]\d{1,2}年)*)",text)
    if not anchor or not delay or len(units)!=1 or "交通" not in text:
        return
    base=int(anchor[1])
    rows=[r for r in units[0] if int(r["年份"])<=base]
    if len(rows)<2 or int(rows[-1]["年份"])!=base or len({int(r["年份"]) for r in rows})!=len(rows):
        warnings.append("需唯一基期记录及更早的同范围观测。")
        return
    for metric in dict.fromkeys(re.findall(METRIC,text)):
        if not all(re.fullmatch(N,str(r.get(metric,""))) for r in [rows[0],rows[-1]]):
            continue
        score=_num(rows[-1][metric])
        delta=(score-_num(rows[0][metric]))/(base-int(rows[0]["年份"]))
        for t in sorted({int(x) for x in re.findall(r"\d+",delay[1])}):
            out.append(dict(核查项="假设延迟趋势",来源=f"{rows[0].get('行号')}、{rows[-1].get('行号')}",
                            基期年=base,指标=metric,端点年均变化分=delta,推演年=base+t,未干预趋势分=score+delta*t))
    warnings.append("表中仅按历史端点年均变化线性延伸，未验证无干预趋势。还需交通增长率、增长与劣化的关系及介入后的性能恢复参数。")


def _disjoint(units, warnings):
    """Cost scopes use half-open spans. A change in pavement type is not extra mileage."""
    observed={}
    broad = {"", "未知", "待核", "未明确", "全幅", "整幅", "双向", "全车道", "全部车道"}
    for group in units:
        row=group[-1]
        a,b=_num(row["起点m"]),_num(row["终点m"])
        if b<=a or any(_num(r["长度m"])!=b-a for r in group):
            warnings.append("计价范围长度与桩号不闭合，须先核实工程量。")
            return False
        if len({int(r["年份"]) for r in group})!=len(group):
            warnings.append("同一范围同年有重复行，需先核对再计价。")
            return False
        key=tuple(_text(row.get(k)) for k in ("路线","管理段","地区"))
        direction, lane = (_text(row.get(k)) for k in ("方向", "车道"))
        scope = () if direction in broad else (direction,) if lane in broad else (direction, lane)
        observed.setdefault(key,[]).append((a,b,scope))
    for spans in observed.values():
        # An aggregate can overlap any child, but parallel lanes remain independent.
        exact, descendants = {}, {}
        for start, end, scope in sorted(spans):
            parents = [scope[:i] for i in range(len(scope)+1)]
            if descendants.get(scope, start)>start or any(exact.get(p, start)>start for p in parents):
                warnings.append("计价范围重叠或方向、车道粒度不明，未重复累计，需先明确边界。")
                return False
            exact[scope] = end
            for p in parents:
                descendants[p] = max(descendants.get(p, end), end)
    return True


def _money(value,unit):
    return _num(value)/(10000 if unit=="元" else 1)


def _funding(text,out,notes,warnings):
    pairs=re.findall(rf"专项债额度按({N})(万元?|元)[^。\n]{{0,24}}?可能只有({N})(万元?|元)",text)
    if not pairs:
        return
    a,u,b,v=pairs[-1]
    initial,current=_money(a,u),_money(b,v)
    delta=initial-current
    out.append(dict(核查项="假设资金结构",来源="委托情景",原专项债万元=initial,可能专项债万元=current,
                    等规模配套增量万元=delta))
    notes.append(f"专项债从{_fmt(initial)}万元变为可能的{_fmt(current)}万元。总规模不变时配套增量{_fmt(delta)}万元。"
                 f"配套不变时可用总额变化{_fmt(-delta)}万元。按等期等利率，年利息差为债额变化乘年利率。")
    warnings.append("可能额度尚未确认。缺分项造价、配套上限及利率期限，不能确定可实施组合和实际付息额。")


def _alternatives(text,units,out,notes,warnings):
    data=re.findall(rf"(?:方案|安排)([甲乙丙丁A-D])为([^，,；;。\n]{{1,16}})[，,](?:假设)?单价每(米|百米|公里)({N})(万元|元)(?:[、，,]总费用({N})(万元|元))?",text)
    if len(data)<2:
        return False
    caps=re.findall(rf"(?:资金总额|预算|经费上限)(?:按|为|改为|调整为)?({N})(万元|元)",text)
    limit=_money(*caps[-1]) if caps else None
    length=sum(_num(g[-1]["长度m"]) for g in units)
    plans={label: (name,scale,value,currency,amount,unit) for label,name,scale,value,currency,amount,unit in data}
    if len(plans)<2:
        warnings.append("方案标识重复，不能确定独立备选。")
        return True
    first=None
    for label,(name,scale,value,currency,amount,unit) in plans.items():
        price=_money(value,currency)/{"米":1,"百米":100,"公里":1000}[scale]
        total=price*length
        if first is None:
            first=total
        declared=_money(amount,unit) if amount else None
        conflict=declared is not None and declared!=total
        if conflict:
            warnings.append(f"{label}声明总额与单价乘长度不一致，待核范围和单价。")
        balance=limit-total if limit is not None else None
        out.append(dict(核查项="假设等范围比价",来源="、".join(str(g[-1].get("行号")) for g in units),
                        方案=label,工作=name,长度米=length,每米单价万元=price,合计万元=total,声明万元=declared,
                        较首项差额万元=total-first,余额万元=balance,预算可行=None if conflict or balance is None else balance>=0))
        notes.append(f"{label}{name}按{_fmt(length)}米需{_fmt(total)}万元。")
        if balance is not None and not conflict:
            notes.append(f"预算余{_fmt(balance)}万元。" if balance>=0 else f"超预算{_fmt(-balance)}万元。")
    if limit is None:
        warnings.append("预算未给定，表内总额为各方案所需额度。")
    notes.append("先核额度，再按病害与结构需要复核适用性。历史指标变化不证明方案效果。")
    return True


def _joint_limits(text,rows,out,notes,warnings):
    rules=re.findall(rf"([\u4e00-\u9fa5]{{1,12}})阈值({METRIC})低于({N})[、,，]({METRIC})低于({N})",text)
    if len(rules)!=2 or not rows or not ("同时" in text or "双重" in text):
        return
    if any(x[1]==x[3] for x in rules):
        warnings.append("同一组合中指标重复，需核对门槛。")
        return
    labels=[rule[0].split("假设")[-1] for rule in rules]
    if not all(labels) or labels[0]==labels[1]:
        warnings.append("两组门槛的名称无法区分，需核对。")
        return
    # The table tool already supplies the general emergency/routine inventory.
    # Retain only the named decision and its resource implications in that case.
    named=set(re.findall(r"摘\d+",text))
    shared="双重" in text and any("应急" in l for l in labels) and any("常规" in l for l in labels)
    if shared and (not named or not ("取舍" in text or "共用" in text)):
        return
    count=unknown=0
    for row in rows:
        if shared and str(row.get("行号")) not in named:
            continue
        detail={"核查项":"假设联合门槛","来源":str(row.get("行号","待核"))}
        outcomes=[]
        for label,(_,k1,v1,k2,v2) in zip(labels,rules):
            checks=[]
            for k,v in ((k1,v1),(k2,v2)):
                value=_num(row[k]) if re.fullmatch(N,str(row.get(k))) else None
                detail[k]=value
                detail[f"{label}要求{k}低于"]=_num(v)
                checks.append(value<_num(v) if value is not None else None)
            flag=False if False in checks else None if None in checks else True
            detail[f"{label}触发"]=flag
            outcomes.append(flag)
        both=False if False in outcomes else None if None in outcomes else True
        detail["双重触发"]=both
        count+=both is True
        unknown+=both is None
        out.append(detail)
        if shared:
            detail["核查项"]="假设资源取舍"
            detail["资源处理"]="尚待补核" if both is None else "按共享资源先核冲突" if both else "不重复占用"
        if detail["来源"] in named:
            values="、".join(f"{m}={_fmt(detail[m]) if detail[m] is not None else '缺测'}" for m in dict.fromkeys([z[i] for z in rules for i in (1,3)]))
            status="、".join(f"{label}{'待核' if flag is None else '触发' if flag else '不触发'}" for label,flag in zip(labels,outcomes))
            notes.append(f"{detail['来源']}的{values}，{status}。")
    if shared:
        if not any(x["核查项"]=="假设资源取舍" for x in out):
            warnings.append("点名路段未配对，不能据此取舍。")
            return
        notes.append("仅核点名项的共用资源安排。")
    else:
        notes.append(f"按各项均严格低于门槛核验，双重触发{count}段，{unknown}段待核。")
    if unknown:
        warnings.append("缺测部分未按零值代入。")
    if not count and not unknown:
        notes.append("不按双重需求重复占用资源，按实际触发类别复核，临时措施另核现场风险。")
    elif count:
        notes.append("先协调共享班组和年度额度，同一工程量不得重复计费。")
