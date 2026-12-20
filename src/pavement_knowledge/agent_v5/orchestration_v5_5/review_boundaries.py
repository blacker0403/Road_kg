"""Scenario boundaries and document evidence remain distinct from observations."""
from __future__ import annotations

from collections import defaultdict
import re

from .reconcile import _PAIR
from .review_policy import _num
from .scope import _station
from .tabular import _text


_LOC = ("路线","管理段","地区","方向","车道","起点m","终点m")
_ORIGIN = ("行号","原表行号","文件物理行号","年份",*_LOC,"PQI","PCI","RQI")


def _entry(row,name,needs,**values):
    return {"核查事项":name,"来源":"委托条件与检测表","核对状态":"待核原件","待补字段":needs,
            **{k:row[k] for k in _ORIGIN if k in row},**values}


def _bounds(row):
    a,b = (_num(row.get(k)) for k in ("起点m","终点m"))
    return sorted((a,b)) if None not in (a,b) and a!=b else (None,None)


def _span(match):
    return tuple(_station(x,None) for x in match.groups())


def _overlap(a,b,l,h):
    return max(0,min(b,h)-max(a,l))


_BOUNDARY = re.compile(r"合同\s*([A-Za-z甲乙丙丁\d])(?:的)?(起点|终点)(?:桩号)?"
                       r"(?:改为|调整为|更正为|为|是|[:：])?\s*(K\d+(?:\+\d+)?|\d+(?:\.\d+)?(?:米|[mM]))(?![\d+.])")


def _join_contracts(text, rows):
    """Reconcile adjacent contract edges as half-open lengths, never as payment authority."""
    fields = {}
    for turn in text.splitlines():
        pairs = defaultdict(set)
        for name, role, station in _BOUNDARY.findall(turn):
            unit = station[-1] in "米mM"
            value = _station(station[:-1], "米") if unit else _station(station,None)
            pairs[name.upper(),role].add(value)
        for key, values in pairs.items():
            fields[key] = next(iter(values)) if len(values)==1 and "或" not in turn and "可能" not in turn else None
    if not fields:
        return [], ""
    names = sorted({name for name,_ in fields})
    known = [(a,b) for a in names for b in names if a!=b and
             fields.get((a,"终点")) is not None and fields.get((b,"起点")) is not None]
    need = "两份合同原件、行车方向、桩号基准和实际工作内容"
    pending = [_entry({},"合同相邻边界",need,关系="待核",相交长度m=None,空档m=None)]
    if len(names)!=2 or not known:
        return pending,"合同边界组合待确认，请指定相邻的前段终点和后段起点。"
    if len(known)==2:
        known.sort(key=lambda pair:fields[pair[0],"起点"])
    a,b = known[0]
    end, start = fields[a,"终点"], fields[b,"起点"]
    lower, upper = fields.get((a,"起点")), fields.get((b,"终点"))
    if ((lower is not None and lower>=end) or (upper is not None and upper<=start)
            or any(v is None for v in fields.values())):
        return pending,"存在冲突或未决端点，合同顺序及范围待核。"
    left=max(start,lower) if lower is not None else start
    right=min(end,upper) if upper is not None else end
    length=max(0,right-left)
    gap=max(0,start-end)
    relation="重叠" if length else "有空档" if gap else "端点相接"
    out=[_entry({},"合同相邻边界",need,前合同=a,后合同=b,前段终点m=end,后段起点m=start,
                关系=relation,相交长度m=length,空档m=gap)]
    for row in rows if length else ():
        lo,hi=_bounds(row)
        if lo is not None and _overlap(lo,hi,left,right):
            out.append(_entry(row,"合同交跨段",need,路面=row.get("路面"),重叠起点m=max(lo,left),
                              重叠终点m=min(hi,right),重叠长度m=_overlap(lo,hi,left,right)))
    return out,(f"按合同{a}在前、{b}在后且同一桩号基准试核，{relation}。"
                f"相交{length:g}米，空档{gap:g}米。只接触端点不计重叠，检测行交集不证明重复计量。")


def _contract(text,rows):
    # A detection corridor is not a contractual start or end.
    lo = hi = None
    for clause in re.split("[，。；\n]",text):
        if "合同" not in clause or "是否" in clause:
            continue
        for m in _PAIR.finditer(clause):
            if re.search(r"合同(?:附件|清单|约定)?(?:范围|路段)?(?:为|是|从)?$",clause[:m.start()]):
                lo,hi = _span(m)
        for label,value in re.findall(r"(起点|终点)(?:桩号)?(?:改为|调整为|为|是)\s*(K\d+(?:\+\d+)?|\d+(?:\.\d+)?米)",clause):
            point = _station(value.removesuffix("米"),"米" if value.endswith("米") else None)
            if label=="起点":
                lo=point
            else:
                hi=point
    if lo is not None and hi is not None and lo>=hi:
        lo=hi=None
    out=[]
    for row in rows:
        a,b=_bounds(row)
        needs=[k for k,v in (("合同起点",lo),("合同终点",hi),("有效桩号",a)) if v is None]
        needs+=["合同清单及变更","计量项与签认凭证"]
        before=max(0,min(b,lo)-a) if None not in (lo,a) else None
        after=max(0,b-max(a,hi)) if None not in (hi,a) else None
        common=_overlap(a,b,lo,hi) if None not in (a,lo,hi) else None
        excluded=b-a-common if common is not None else None
        out.append(_entry(row,"合同范围归属","、".join(needs),合同起点m=lo,合同终点m=hi,
                          超出终点m=after,起点前m=before,合同交集m=common,合同外m=excluded,
                          交集起点m=max(a,lo) if common else None,交集终点m=min(b,hi) if common else None,
                          已知界内候选m=b-a-(before or 0)-(after or 0) if a is not None and (lo is not None or hi is not None) else None,
                          归属意见="超出已知边界部分单列，先核变更" if after or before else "未证结算资格，先核合同范围和工作项"))
    return out,"按桩号交集核空间归属。缺一侧边界时仅辨认已知越界量。相邻或落在界内均不能证明可计入结算。"


def _responsibility(text,rows):
    spans={}
    for match in _PAIR.finditer(text):
        if tag:=re.match(r"归([一-龥]{2,10}?)段落",text[match.end():]):
            spans[tag[1]]=_span(match)
    winner=re.findall(r"以([一-龥]{2,10}?)段落优先",text)
    out=[]
    for r in rows:
        a,b=_bounds(r)
        needs="独立归属清单、两个段落的条目编号、责任岗位及版本"
        if a is None or not spans:
            out.append(_entry(r,"责任边界",needs+"、有效分界桩号",归属="待核"))
            continue
        cuts=sorted({a,b,*(point for span in spans.values() for point in span if a<point<b)})
        for x,y in zip(cuts,cuts[1:]):
            names=[k for k,(l,h) in spans.items() if l<=x and y<=h]
            label=names[0] if len(names)==1 else winner[-1] if winner and winner[-1] in names else "交叉待核" if names else "未覆盖"
            out.append(_entry(r,"责任边界",needs,原起点m=a,原终点m=b,起点m=x,终点m=y,
                              长度m=y-x,命中段落="、".join(names) or "无",归属=label))
    return out,"按委托分界逐段切分，重叠按指定顺序只列一次。分界不能证明实际责任，独立清单与段落条目须分别追溯。"


def _inventory(text,rows):
    years=re.findall(r"以(20\d{2})年[^。\n]{0,18}基准",text)
    groups=defaultdict(list)
    for r in rows:
        groups[tuple(r.get(k) for k in _LOC)].append(r)
    out=[]
    for key,group in groups.items():
        year=int(years[-1]) if years else max((_num(r.get("年份")) or 0 for r in group),default=0)
        base=[r for r in group if _num(r.get("年份"))==year and year]
        ref=base[0] if len(base)==1 and key[0] and key[3] and None not in key[-2:] else {}
        for row in group:
            out.append(_entry(row,"跨冬盘点","材料批次、进场数量、存储防护、半成品位置和实物量、停工验收、复工检验及原计量凭证",
                              时点角色="当前检测基准" if row is ref else "历史对照" if ref else "基准待核",
                              基准年度=year or None,基准PCI=ref.get("PCI"),基准PQI=ref.get("PQI"),
                              复核路径="逐批复检合格且核清已计量部分后列复用候选，不合格先隔离复验，再核处置依据与重计净量"))
    return out,"同桩历年检测均保留，不重复盘点。以选定年份为路况基准，不能据历史低分排除材料，也不能据当前高分决定复用或报废。"


def _schedule(text,rows,instructions):
    years=set()
    capacity={}
    header=[]
    for line in instructions.splitlines():
        cells=[x.strip() for x in line.strip().strip("|").split("|")]
        if "建议年度" in cells or "可覆盖摘录行数" in cells:
            header=cells
        elif len(cells)==len(header):
            doc=dict(zip(header,cells))
            if re.fullmatch(r"20\d{2}",doc.get("建议年度","")):
                years.add(int(doc["建议年度"]))
            if doc.get("安排") and doc.get("可覆盖摘录行数","").isdigit():
                capacity[doc["安排"]]=int(doc["可覆盖摘录行数"])
    year=next(iter(years)) if len(years)==1 else None
    out=[]
    for r in rows:
        observed=_num(r.get("年份"))
        delta=year-observed if year and observed else None
        out.append(_entry(r,"建议年度核对","安排与检测行对应、允许引用年限、资料可用时点"+("、建议年度" if not year else ""),
                          建议年度=year,计划减检测年=delta,对应安排="未绑定",
                          年度关系="待核" if delta is None else "同年" if not delta else "历史检测" if delta>0 else "晚于计划，核时点"))
    note="、".join(f"{k}覆盖{v}行" for k,v in capacity.items())
    return out,f"{note}。覆盖行数不能指定对应行号。历史检测不等于错引，须核引用年限、计划版本与资料可用日期。"


def _settlement(text,rows):
    labels=[_text(r.get("行号")) for r in rows]
    paid=set()
    for label in set(labels):
        if label and labels.count(label)==1 and re.search(r"(?<![A-Za-z0-9])"+re.escape(label)+r"(?![A-Za-z0-9])[^。；\n]{0,90}?(?:已完成结算|已结算|已完工并完成结算)",text):
            paid.add(label)
    rest=paid and re.search(r"其余[^。；\n]{0,16}未结算",text)
    out=[]
    for row in rows:
        yes=_text(row.get("行号")) in paid
        out.append(_entry(row,"结算情景分类","项目编号、完工验收、结算凭证、实付及待付余额",
                          假设资金状态="已结算" if yes else "待安排" if rest else "待核",
                          下年处理="原工作量不再分配" if yes else "核未付净额并防止重复安排" if rest else "先核清单"))
    return out,f"委托假设已结算{len(paid)}条，待安排{len(rows)-len(paid) if rest else 0}条。假设状态不作为支付或结算凭证。"


def scenario_review(text,rows,instructions):
    out,notes=[],[]
    if not rows:
        return out,notes
    handlers=[
        ("合同" in text and ("交叉" in text or "重叠" in text or "空档" in text),_join_contracts),
        ("科目" in text and "申报" in text and "重叠" in text,_claims),
        ("合同" in text and "计量" in text and "归属" in text,_contract),
        ("交叉引用" in text and "段落" in text,_responsibility),
        ("盘点" in text and ("半成品" in text or "跨冬" in text),_inventory),
        ("假设" in text and "已结算" in text and "待结算" in text,_settlement)]
    for active,process in handlers:
        if active:
            group,note=process(text,rows)
            out.extend(group)
            notes.append(note)
    if "尾款" in text and "新增" in text and "分账" in text:
        precondition="未见登记顺序要求，先核资金来源和可用额度"
        if "尾款台账登记后" in instructions:
            precondition="先核尾款台账已登记，再核新增项目立项、可用余额及付款条件"
        out.extend([_entry({},"已完尾款","验收计量、应付及实付、结转科目",可动用条件="按已核应付减实付列未付尾款，核原用途和结转条件"),
                    _entry({},"增量新增","新增项目清单、授权及净余额",可动用条件=precondition)])
        notes.append("存量尾款与新增工作分账，候选报价不等于存量欠款。"+precondition+"，登记不等于付清。")
    if "建议年度" in text and ("错配" in text or "检测年份" in text):
        group,note=_schedule(text,rows,instructions)
        out.extend(group)
        notes.append(note)
    if "关键路径" in text and "中断" in text:
        days=re.findall(r"恢复[^。；，\n\d]{0,15}(\d+)天",text)
        duration=int(days[-1]) if days else None
        out.append(_entry({},"中断影响","中断起日、方向范围、节点计划日、前置依赖、可用时差及替代通道",
                          假设恢复天数=duration,节点核查="受阻前置复工日加剩余工期，与节点计划日比较，超出可用时差再沿依赖链传递"))
        notes.append(f"按恢复{duration}天试算。" if duration else "恢复时长待核。")
        notes.append("未定位受阻工序与里程碑依赖，不能把全部恢复时间当作计划延期。")
    if "护栏" in text and "加铺" in text and "合同" in text and ("工序" in text or "工期冲突" in text):
        pair=next((m for m in _PAIR.finditer(text) if "交叉" in text[max(0,m.start()-28):m.end()+28]),None)
        for r in rows:
            a,b=_bounds(r)
            length=_overlap(a,b,*_span(pair)) if pair and a is not None else None
            out.append(_entry(r,"工序交叉","两份合同、工序起止日期、移交时差、分期付款和可用额度",
                              交叉区内m=length,核查意见="区外记录不能定位施工交叉" if length==0 else "复核交叉区实际工序及窗口"))
        # Only operation_windows resolves precedence from the active turns.
        notes.append("核对护栏与加铺的合同工序。若前序完成加移交时间晚于后序开工，应核分段调整，资金按同期支付峰值与可用额核对。")
    return out,notes


_CURRENCY=r"(\d{1,8}(?:\.\d+)?|[一二两三四五六七八九十]{1,3})万元"


def _amount(raw):
    if raw[0].isdigit():
        return float(raw)
    units="零一二三四五六七八九"
    raw=raw.replace("两","二")
    if "十" not in raw:
        return units.find(raw) if len(raw)==1 else None
    tens,_,ones=raw.partition("十")
    if len(tens)>1 or len(ones)>1 or "十" in ones:
        return None
    return (units.index(tens) if tens else 1)*10+(units.index(ones) if ones else 0)


def _claims(text,rows):
    """Use separate envelopes per declared item. Never add overlapping work across accounts."""
    intervals={}
    for m in _PAIR.finditer(text):
        prefix=re.split(r"[，,。；;、\n：:]|假设|设定|假定",text[:m.start()])[-1].strip()
        if name:=re.fullmatch(r"([一-龥]{1,16}?)(?:科目)?申报",prefix):
            intervals[name[1]]=_span(m)
    if len(intervals)<2:
        return [],""
    if len({tuple(r.get(k) for k in ("年份",*_LOC[:-2])) for r in rows})!=1:
        return [],"科目未绑定唯一年度和空间组，暂停跨组分摊。"
    rates={}
    caps={}
    # Consume a label once, longest first (e.g. 路面排水 and 排水).
    names=re.compile("|".join(map(re.escape,sorted(intervals,key=len,reverse=True))))
    for clause in re.split("[，,。；;\n]",text):
        labels=names.findall(clause)
        if rate:=re.search(r"每百米"+_CURRENCY,clause):
            for name in (intervals if "各" in clause else labels):
                rates[name]=_amount(rate[1])
        if cap:=re.search(r"总额度上限(?:为|是|改为)?"+_CURRENCY,clause):
            for name in labels:
                caps[name]=_amount(cap[1])
    items=[]
    for row in rows:
        a,b=_bounds(row)
        if a is None:
            continue
        cuts=sorted({a,b,*(x for span in intervals.values() for x in span if a<x<b)})
        for low,high in zip(cuts,cuts[1:]):
            labels=[k for k,(l,h) in intervals.items() if l<=low and high<=h]
            if labels:
                items.append(_entry(row,"科目空间复核","工作内容、计量项和实际申报凭证",
                                    起点m=low,终点m=high,长度m=high-low,重叠科目="、".join(labels),
                                    核对状态="多项相交，逐项查重" if len(labels)>1 else "单项，待查实物量"))
    for label,(lo,hi) in intervals.items():
        rate=rates.get(label)
        eligible=sorted((r for r in items if label in r["重叠科目"].split("、")),key=lambda r:r["起点m"])
        if (rate is None or not eligible or eligible[0]["起点m"]!=lo or eligible[-1]["终点m"]!=hi
            or any(a["终点m"]!=b["起点m"] for a,b in zip(eligible,eligible[1:]))):
            continue
        cap=caps.get(label)
        limit=rate*(hi-lo)/100
        available=min(limit,cap) if cap is not None else limit
        for r in eligible:
            r[label+"均摊万元"]=round(available*r["长度m"]/(hi-lo),8)
        if any(_num(r.get("PQI")) is None for r in eligible):
            continue
        strata=defaultdict(list)
        for r in eligible:
            strata[_num(r["PQI"])].append(r)
        for score,group in sorted(strata.items()):
            length=sum(r["长度m"] for r in group)
            amount=min(available,rate*length/100)
            for r in group:
                r[label+"低值优先万元"]=round(amount*r["长度m"]/length,8)
            available-=amount
    return items,("按各科目独立额度试算，均摊按长度，低值优先按PQI升序、同分按长度分配，每段不超单价折算额。"
                  "空间交叉不等于同一工作，不叠加报销。缺单价、缺连续覆盖或缺分值的分配项暂空。")
