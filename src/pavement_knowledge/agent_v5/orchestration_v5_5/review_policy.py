"""Conditional review notes. Inputs describe evidence, never confer approval."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from itertools import combinations
from math import isfinite
import re

from .tabular import _text


METRICS = ("PQI","PCI","RQI","RDI","PBI","SRI")
VERSION_FIELDS = ("变更前版本","变更后版本","交接签收依据",*(prefix+k for k in METRICS for prefix in ("变更前","变更后")))


def _num(v):
    try:
        value=float(_text(v))
        if isfinite(value):
            return value
    except (ValueError,TypeError,OverflowError):
        pass
    return None


def _money(v):
    raw=_text(v)
    return Decimal(raw) if re.fullmatch(r"\d{1,12}(?:\.\d{1,6})?",raw) else None


def _earmarks(text, instructions):
    """Pair one unambiguous balance and proposed outgoing transfer per fund."""
    if not any(x in text for x in ("跨类调拨","专项调拨","专项用途变更","专项资金调剂")):
        return [],""
    ledger=defaultdict(list)
    header=None
    for line_no,line in enumerate(instructions.splitlines(),1):
        cells=[x.strip() for x in line.strip().strip("|").split("|")]
        if "专项" in cells:
            header=cells if len(set(cells))==len(cells) and "可用余额万元" in cells else None
        elif header and len(cells)==len(header):
            doc=dict(zip(header,cells))
            if re.fullmatch(r"[\u4e00-\u9fff]{2,16}",doc["专项"]):
                ledger[doc["专项"]].append((line_no,doc))
        else:
            header=None
    names=[x for x in ("路面","路基","桥涵","隧道","安全设施","交安设施","绿化") if x in text]
    if not names:
        listing=re.search(r"(?:^|[，。]|按)([一-龥]{2,8}(?:[、和与][一-龥]{2,8})+?)(?:分设|分列)?专项",text)
        if listing:
            names=re.split("[、和与]",listing[1])
    funds=list(dict.fromkeys([*names,*ledger])) or ["专项类别待补"]
    incoming=defaultdict(list)
    for refs in ledger.values():
        for _,item in refs:
            receiver=_text(item.get("调入专项"))
            if receiver:
                incoming[receiver].append((_money(item.get("拟调出万元")) if len(refs)==1 else None,
                                           _money(item.get("调入可用空间万元"))))
    # A common receiver's capacity cannot be spent independently by each sender.
    totals={}
    for receiver,entries in incoming.items():
        spaces={space for _,space in entries}
        if len(spaces)==1 and None not in spaces and all(amount is not None for amount,_ in entries):
            totals[receiver]=sum(amount for amount,_ in entries)
    records=[]
    for fund in funds:
        refs=ledger.get(fund,[])
        doc=refs[0][1] if len(refs)==1 else {}
        record={"专项":fund,"核查事项":"专项用途","来源":"用户委托及专项台账" if doc else "用户委托，台账待核",
                "用途绑定":f"按{fund}原批准用途核对合同清单。跨类使用须核变更权限、去向及调整凭证。",
                "支付复核":"逐项核对合同、计量签认、资金来源及可用余额，争议项与可独立核实项分列。",
                "结算复核":"核对变更前后科目、支付流水及竣工量，查漏列和重复冲抵。"}
        if doc:
            record["随件合并行号"]=refs[0][0]
        balance,amount=(_money(doc.get(k)) for k in ("可用余额万元","拟调出万元"))
        missing=[k for k in ("可用余额万元","拟调出万元") if _money(doc.get(k)) is None]
        missing.extend(k for k in ("用途变更依据","调入专项","接收专项限额依据") if _text(doc.get(k)) in ("","待核","未知"))
        state="同专项多条，先核期次与口径" if len(refs)>1 else "金额待核"
        if balance is not None and amount is not None:
            record.update(可用余额万元=float(balance),拟调出万元=float(amount),调后余额万元=float(balance-amount))
            state="拟调出超余额，当前金额不可行" if amount>balance else "调出侧余额可容纳，用途及调入侧另核"
        receiver=_text(doc.get("调入专项"))
        if receiver:
            record["调入专项"]=receiver
        capacity=_money(doc.get("调入可用空间万元"))
        if capacity is None:
            missing.append("调入可用空间万元")
        elif receiver and receiver not in totals:
            state+="，调入金额缺项或共享空间口径不一致"
        elif receiver:
            record["同去向拟调入合计万元"]=float(totals[receiver])
            record["调入剩余空间万元"]=float(capacity-totals[receiver])
            if totals[receiver]>capacity:
                state+="，调入侧超限"
            if receiver==fund:
                state+="，调出调入同类，另核科目"
        record.update(核对状态=state,待补字段="、".join(missing) or "无",比较结论="未核变更依据及两侧额度，不能认定可跨类调拨")
        records.append(record)
    return records,("、".join(funds)+"分账核对。原用途内先核未付承诺和净余额，跨类须复核调出余额、调入限额及用途变更凭证。"
                    "整批支付若共用审批或清单，争议项可能牵连同批进度；能独立计量的分列复核。结算按变更编号对账，估价不作付款证明。")


_TRADES=(
    ("路面补测",("路面补测","路面检测"),"检测轨迹、设备净空与测面清洁"),
    ("交安设施",("交安设施","安全设施改造"),"防护转换、机具进出与通行保障"),
    ("绿化修剪",("绿化修剪","绿化作业"),"修剪落物区、清运与视距"),
)


def _traffic(text,instructions):
    if not any(k in text for k in ("断道","交叉作业","占道冲突","通行冲突")):
        return [],""
    active=[(name,condition) for name,terms,condition in _TRADES if any(t in text for t in terms)]
    records=[]
    for (a,ca),(b,cb) in combinations(active,2):
        if "绿化修剪" in (a,b):
            order="落物可能进入作业带时，先隔离修剪并清运，再复核净空后安排另一工序。"
        else:
            order="先核临时防护及检测轨迹，再比较补测先行与设施移位后补测，变更前后记录分开。"
        records.append({"核查事项":"通行冲突","来源":"委托工序，条件推演","工序组合":a+"与"+b,
                        "断道核查":ca+"；"+cb,"错开条件":"共用车道、缓冲区或出入口且不能隔离时分窗复核。",
                        "并行前提":"作业区和进出流线隔离、保通能力与防护方案均经核实后才列并行候选。",
                        "先后建议":order,"待补字段":"分专业占道桩号、车道、时窗、班组工时、保通方案","核对状态":"条件待核"})
    exclusive="互斥方案不能叠加执行。" if "互斥" in text+instructions else ""
    return records,("分专业先核保通和防护，再比同窗分区与错峰分窗。前者可少占窗口但需独立隔离，后者减少相互干扰但增加转场。"
                    "单专业候选工时不能抵作多专业总工时。"+exclusive if records else "")


def policy_sections(text,instructions):
    rows=[]
    notes=[]
    for group,summary in (_earmarks(text,instructions),_traffic(text,instructions)):
        if group:
            rows.extend(group)
            notes.append(summary)
    return rows,notes


def overlap_note(text,rows):
    """Bound hypothetical length by the longest connected run in one spatial group."""
    matches=re.findall(r"(?:新增|计划养护|养护)[^，。；\n]{0,14}?长度(?:为|约为|约|是)?\s*(\d{1,9}(?:\.\d+)?)\s*(公里|千米|米|km|m)",text)
    if len(matches)!=1 or not any(k in text for k in ("假设","待定","尚未确定")):
        return ""
    value,unit=matches[0]
    target=float(value)*(1 if unit in ("米","m") else 1000)
    groups=defaultdict(list)
    for r in rows:
        a,b=(_num(r.get(k)) for k in ("起点m","终点m"))
        if a is not None and b is not None and a<b:
            groups[tuple(r.get(k) for k in ("年份","路线","管理段","地区","方向","车道"))].append((a,b))
    longest=0
    for intervals in groups.values():
        start=end=None
        for a,b in sorted(intervals):
            if end is None or a>end:
                start,end=a,b
            end=max(end,b)
            longest=max(longest,end-start)
    if not longest or not target:
        return ""
    bound="长度不足，不能在单一连续范围内全覆盖" if target>longest else "长度可容纳，实际交集仍待定位"
    return (f"仅假设摘录等同已完范围，同年同向同车道最长连续{longest:g}米，新增按约{target:g}米试算，{bound}。"
            "若整段落入且同一时期同一工作，剔除重复量可减少重复投入，留存原需求编号和已完关联以保数据连续性；"
            "若有新病害或未覆盖部分，整项剔除会漏掉需求。外移可保留计划量，但须另证末端外需求并另编区间，保留新旧关联；无依据时优先挂起复核。")


def grade_note(text,rows,evidence):
    values=[v for r in rows if (v:=_num(r.get("PCI"))) is not None and 0<=v<=100]
    pci=f"PCI为{min(values):g}至{max(values):g}，" if values else ""
    missing=sum(not _text(r.get("RQI")) for r in rows)
    memo=f"{len(rows)}条中{pci}RQI缺{missing}条。等级与单价待核，详见附表。"
    limits=re.findall(r"备注[^。；\n]{0,20}?(\d{1,5})\s*字",text)
    limit=int(limits[-1]) if limits else None
    if limit is None or len(memo)<=limit:
        evidence["memo"]=memo
        draft="备注拟稿："+memo
    else:
        draft="篇幅不足，建议仅保留附表索引。"
    return ((f"按备注上限{limit}字，" if limit is not None else "")+draft+
            "建议由养护技术人员核对逐段附表和映射版本后决定是否附入。造价人员仅凭简述不能判高价，"
            "若同口径申报等级对应单价高于核准单价，再按已核工程量复算价差。")


def _pair_status(fields,keys):
    if any(not _text(fields.get(k)) for pair in keys for k in pair):
        return "待补"
    if any(k.endswith("m") and _num(fields[k]) is None for pair in keys for k in pair):
        return "待补"
    def same(x,y):
        if x.endswith("m"):
            return _num(fields[x]) is not None and _num(fields[x])==_num(fields[y])
        return _text(fields[x])==_text(fields[y])
    return "一致" if all(same(x,y) for x,y in keys) else "有差异"


def enrich(name,record,fields,allocation,issue):
    if name=="通知进度":
        sent=_text(fields.get("通知状态"))
        feedback=_text(fields.get("执行反馈状态"))
        identity=_text(fields.get("通知编号"))
        record["待催反馈"]="待核"
        if not issue and identity and sent in {"已发","已发出","已发送"}:
            if feedback in {"未反馈","未回执"}:
                record["待催反馈"]="是"
            elif feedback in {"已反馈","已回执"}:
                record["待催反馈"]="否"
        record["通知核查"]=sent or "无逐项发送依据"
        record["进度核查"]=feedback or "缺反馈凭证，不能据空白判定未反馈"
    elif name=="规划长度":
        a,b=(_num(fields.get(k)) for k in ("长度m","规划登记长度m"))
        record["检测减登记m"]=round(a-b,8) if not issue and None not in (a,b) and min(a,b)>=0 else None
        if record["检测减登记m"] is None and not issue:
            record.update(核对状态="登记或检测长度待核",比较结论="缺少同段有效长度，不能判定差异")
    elif name=="设计实测量":
        units={"平方米":"㎡","m²":"㎡","m2":"㎡","米":"m","延米":"m","立方米":"m³","m3":"m³"}
        ua,ub=(units.get(_text(fields.get(k)),_text(fields.get(k))) for k in ("设计单位","实测单位"))
        a,b=(_num(fields.get(k)) for k in ("设计工程量","实测工程量"))
        record["实测减设计"]=None
        if issue:
            return
        if ua!=ub:
            record.update(核对状态="计量单位待核",比较结论="单位未对齐，未相减")
        elif ua and _text(fields.get("计量项")) and None not in (a,b) and min(a,b)>=0:
            record.update(实测减设计=round(b-a,8),差额单位=ua,核对状态="差异待复核" if a!=b else "字段相同",
                          比较结论="仅比较同项已列数量，漏计和重复另核")
            if a!=b:
                record["差异项"]="实测工程量与设计工程量"
    elif name=="批复与变更" and not issue:
        a,b,c,d=(_num(fields.get(k)) for k in ("批复起点m","批复终点m","变更起点m","变更终点m"))
        if None not in (a,b,c,d) and a<b and c<d:
            common=max(0,min(b,d)-max(a,c))
            record.update(重叠长度m=common,变更新增m=d-c-common,变更减少m=b-a-common)
        else:
            record.update(核对状态="两版桩号待核",比较结论="不能判定覆盖差异")
        before,after=(_num(fields.get(k)) for k in ("批复面积㎡","变更面积㎡"))
        if None not in (before,after) and min(before,after)>=0:
            record["面积差㎡"]=round(after-before,8)
        else:
            record.update(核对状态="两版面积待核",比较结论="不能判定面积差异")
    elif name=="缺项接收":
        record["检测缺项"]="、".join(k for k in (*METRICS,"原表PQI等级") if k in record and not _text(record[k])) or "已列项未见空白"
        record["接收意见"]="先核必交项和补正条款，未绑定标段不能判整批接收"
    elif name=="履责核对":
        missing=[k for k in METRICS if k in record and not _text(record[k])]
        seen=[k for k in METRICS if _text(record.get(k))]
        record["指标空白"]="、".join(missing) or "无已列空项"
        record["有值未见签认"]="、".join(seen) if seen and not _text(fields.get("签认人")) else "另核签认依据"
        record.update(现场复核="编制岗整理原始记录，按授权表核对现场复核人、签认人和日期，疑似越权另交有权岗确认。",
                      安全记录复核="另核安全记录原件、责任岗位及安全签认页，不能由检测表或现场签认替代。",
                      处理分支="无签认依据先补证。原结论与决策底稿显示越权时，原决定另行确认。")
    elif name=="分项归属":
        record["病害归属条件"]="若仅面层病害且维修在路面，列路面候选。若证实路基沉陷并处治路基，列路基候选。跨层按实物量去重，另核科目办法。"
        record["未定科目指标"]="、".join(k for k in METRICS if _text(record.get(k)) and k not in allocation) or "无已见待分指标"
    elif name=="等级依据":
        record["等级判断"]=("RQI缺失，不能映射养护等级" if not _text(fields.get("RQI")) else "核同版映射与申报清单，不能仅凭检测值认定差异")
        rq=_num(fields.get("RQI"))
        if issue or rq is None or not 0<=rq<=100:
            record["等级判断"]="RQI缺失、无效或配对待核，不能复核等级差异"
        elif all(_text(fields.get(k)) not in ("","待核","未知","待查") for k in ("等级映射依据","RQI对应等级","申报等级")):
            equal=_text(fields["RQI对应等级"])==_text(fields["申报等级"])
            record["等级判断"]="随件对应等级与申报等级"+("一致" if equal else "不一致")+"，映射适用性与单价待核"
            if not equal:
                record["差异项"]="随件RQI对应等级与申报等级"
                record["核对状态"]="等级字段差异待核"
                record["比较结论"]="仅核对所列等级，不认定实际高报"
    elif name=="交接参数":
        record["同步核验"]="原表是定位基准。须用同段生效版本及交接签收记录核实，邻段不同不等于未同步。"
        if not issue and all(_text(fields.get(k)) for k in ("变更前版本","变更后版本")) and fields["变更前版本"]!=fields["变更后版本"]:
            for k in METRICS:
                a,b=(_num(fields.get(prefix+k)) for prefix in ("变更前","变更后"))
                if a is not None and b is not None and 0<=a<=100 and 0<=b<=100:
                    record[k+"版本差"]=round(b-a,8)
    elif name in ("应急履约","重复安排"):
        emergency=name=="应急履约"
        if emergency:
            for key,pairs in (("桩号",(("计划起点m","实际起点m"),("计划终点m","实际终点m"))),
                              ("内容",(("计划内容","实际内容"),)),("工期",(("计划工期","实际工期"),))):
                record[key+"偏离"]="关联待核" if issue else _pair_status(fields,pairs)
            record["应急意见"]="合理性待核。仅当应急指令、必要范围、现场签证、变更与验收相互印证时列为可解释偏离，超出部分另审。"
        prefixes=("计划","实际") if emergency else ("已完","新增")
        points=[_num(fields.get(p+k)) for p in prefixes for k in ("起点m","终点m")]
        if issue or None in points:
            return
        a,b,c,d=points
        if a>=b or c>=d:
            if emergency:
                record["桩号偏离"]="待补"
            record["核对状态"]="区间顺序待核"
            return
        overlap=max(0,min(b,d)-max(a,c))
        if emergency and record.get("比对基准")=="重叠区间":
            record.update(重叠长度m=overlap,桩号偏离="仅核交集" if overlap else "无交集",
                          核对状态="待核交集内分项记录",比较结论="内容与工期须按交集重新配对")
            record["内容偏离"]=record["工期偏离"]="待核交集内明细"
        elif emergency:
            record.update(计划未覆盖m=b-a-overlap,实际超出m=d-c-overlap)
        else:
            record["新增未覆盖m"]=d-c-overlap
            record["重叠长度m"]=overlap
            record["重复候选区间"]=f"{max(a,c):g}–{min(b,d):g}米" if overlap else "无交集"
            record["复核意见"]="仅按桩号试算，另核路线方向车道、时点、实物量和对象。非重叠部分单列，不随交集核减。"
            record["核对状态"]="时点与对象待核，"+record["核对状态"]
