"""Decision tables from an audited worksheet. No inferred prices, weights or permissions."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re

from .diagnosis import _score
from .plan_options import compare_enrollment
from .scenario_checks import _result
from .tabular import _number
from .worksheet import _fmt, _refs, _replay

TITLE = "项目取舍与分期核查"
_SITE = ("路线","管理段","地区","方向","车道")
_USES = {"预防": ("预防养护","预防性养护","预防处治"), "修复": ("修复养护","修复性养护","修复处治")}
_CATEGORY = {
    "桥梁": ("桥梁","桥面","桥涵","桥隧"),
    "路面": ("路面","预防养护","修复养护","预防性养护","补强罩面"),
    "安全设施": ("交安","护栏","安全设施","标线","标志标牌"),
    "路基": ("路基","边坡","挡墙"),
    "排水": ("排水","边沟","泄水"),
}


def _tags(text, terms):
    return [key for key, words in terms.items() if any(t in text for t in words)]


def _difference(left,right):
    if left is not None and right is not None:
        return Decimal(str(left))-Decimal(str(right))
    return None


def _funding(text, singles, pairs, out, notes, warnings):
    """For each ordered pair report max(0, cost(A+B)-cap), conditional on compatibility."""
    if not singles or not all(r["资源单位"] in ("万元","元") for r in singles.values()):
        return
    lookup = defaultdict(lambda:defaultdict(list))
    for code,row in singles.items():
        uses = _tags(row["工作"],_USES)
        refs = _refs(row["工作"],row["来源"])
        if len(uses)==len(refs)==1 and row["原表已配对"]:
            lookup[next(iter(refs))][uses[0]].append(code)
    unit = next(iter(singles.values()))["资源单位"]
    if set(_tags(text,_USES))==set(_USES) or "用途" in text:
        for ref,offers in lookup.items():
            item = dict(核查项="分用途报价",来源=ref,资源单位=unit)
            for use in _USES:
                codes = offers[use]
                item[use+"候选"]="、".join(codes)
                item[use+"需求"]=singles[codes[0]]["资源"] if len(codes)==1 else None
            item["修复减预防"]=_difference(item["修复需求"],item["预防需求"])
            item["比价条件"]="同一引用行，仍核工程边界及计量口径" if item["修复减预防"] is not None else "另一用途缺价或报价不唯一，不以零计"
            out.append(item)
        if any(r.get("核查项")=="分用途报价" and r["修复减预防"] is None for r in out):
            warnings.append("部分路段缺同段双用途的唯一报价，已分列需求，不借用邻段单价。")
    preferred=set()
    for turn in text.splitlines():
        for sentence in re.split(r"[。；;]",turn):
            if not re.search(r"(?:优先安排|优先保障|优先保留|先安排)",sentence):
                continue
            if any(k in sentence for k in ("是否","能否","还是","？","?","不优先","暂不","不再","假如","如果","若")):
                continue
            refs=_refs(sentence,"")-{""}
            uses=_tags(sentence,_USES)
            if not refs:
                continue
            preferred=set()
            if len(refs)==len(uses)==1:
                codes=lookup.get(next(iter(refs)),{}).get(uses[0],[])
                if len(codes)==1:
                    preferred=set(codes)
    for row in singles.values():
        if row.get("用户点选"):
            preferred={row["组合"]}
    if preferred and any(singles[k]["核验"]!="资源可行" for k in preferred):
        warnings.append("指定优先项未单独通过当前约束，不能直接安排。")
    if not pairs:
        return
    feasible=[]
    for pair in pairs:
        members=pair["组合"].split("+")
        if len(members)!=2 or not all(k in singles for k in members):
            continue
        if preferred.intersection(members) and pair["核验"]=="资源可行":
            feasible.append(pair)
        for base,extra in (members,members[::-1]):
            retained,added=singles[base],singles[extra]
            if retained["核验"]!="资源可行" or retained["实际额度待核"]:
                continue
            valid = pair["原表已配对"] and not any(
                s in pair["核验"] for s in ("重叠","排除","待核")) and pair["资源"] is not None
            gap = max(0,_difference(pair["资源"],pair["资源上限"])) if valid else None
            out.append(dict(核查项="增量缺口",保留方案=base,优先保留=base in preferred,保留来源=retained["来源"],
                            保留后余量=retained["余量"],待加入=extra,待加入来源=added["来源"],全项需求=added["资源"],
                            合选占用=pair["资源"],资源上限=pair["资源上限"],资源单位=unit,新增缺口=gap,
                            合选核验=pair["核验"],判断="范围、版本或条件待核" if gap is None else
                            "资金缺口，未计其他限制" if gap else "不缺资金，仍按合选核验判断"))
    if not any(r["核查项"]=="增量缺口" for r in out):
        return
    notes.append("新增缺口按合选占用超过额度的部分计算，未入选项目的全额需求另列。")
    if preferred:
        code=next(iter(preferred))
        if feasible:
            notes.append(f"按指定优先保留{code}，通过合选核验的有"+"、".join(
                f"{r['组合']}余{r['余量']}{unit}" for r in feasible[:8])+"。")
        elif singles[code]["核验"]=="资源可行":
            notes.append(f"保留{code}时未见可合选项。")
        losses = [r for r in out if r.get("优先保留") and r.get("新增缺口")]
        if losses:
            notes.append(f"保留{code}后，"+"、".join(
                f"再纳入{r['待加入来源']}的{r['待加入']}尚缺{_fmt(r['新增缺口'])}{unit}" for r in losses[:8])+"。")


def _fund_types(singles,records,out,notes,warnings):
    for code,row in singles.items():
        tags=_tags(row["工作"],_CATEGORY)
        proposal = "、".join(tags) or "用途待核"
        scope = _refs(row["工作"],row["来源"])
        for ref in sorted(scope):
            source=records.get(ref,{}) if row["原表已配对"] else {}
            criterion=("按分项工程量分别核价，共同费用只分摊一次" if len(tags)>1 else
                       "核对专项支持的具体工序，核实后按同一明细单列")
            if "预防" in row["工作"]:
                criterion+="。预防项目另核专项范围，不能直接列作大修"
            if "桥梁" in tags:
                criterion+="。加固需核结构专项检测及病害部位，表面分数不足以证明承载需求"
            if "安全设施" in tags:
                criterion+="。核设施缺损位置和数量，不用路面指标代替设施清单"
            out.append(dict(核查项="专项分项",方案=code,来源=ref,工作=row["工作"],候选归口=proposal,
                            原表构造物=source.get("构造物"),原表PCI=_score(source,"PCI"),原表PQI=_score(source,"PQI"),
                            方案总需求=row["资源"],资源单位=row["资源单位"],拆分金额=None,资源核验=row["核验"],
                            取舍依据=criterion,状态="归口建议待核" if source else "引用待核"))
    if singles:
        notes.append("按工作内容分列归口建议。复核专项适用范围和分项余额，同一方案总额只计一次，不得重复列支。")
        warnings.append("检测分值用于定位表观状况，不能证明专项准入或允许调拨。")


def _fund_conflicts(singles,rows,out,notes,warnings):
    """A candidate that cites a segment is a lead, never a payment or a reservation."""
    linked=defaultdict(list)
    for code,r in singles.items():
        if r["原表已配对"]:
            for source in sorted(_refs(r["工作"],r["来源"])):
                linked[source].append(code)
    for row in rows:
        ref=str(row.get("行号",""))
        codes=linked.get(ref,[])
        info={k:row.get(k) for k in ("行号","原表行号","文件物理行号","年份",*_SITE,"起点m","终点m","长度m","原表PQI等级")}
        direction=("多候选同引，查原用途是否撤列及变更前后明细" if len(codes)>1 else
                   "核已列支科目及剩余额度，查是否影响其他段" if codes else "未直接引用，仍须核全线调拨和余额")
        out.append(dict(info,核查项="专项冲突核查",来源=ref,对应候选="、".join(codes) or None,核验="资金流水待核",
                        原表PQI=_score(row,"PQI"),重复计列金额=None,被挪用金额=None,取舍依据=direction))
    notes.append(f"逐段排查{len(rows)}条，原表行被多个候选引用{sum(len(v)>1 for v in linked.values())}处。"
                 "互斥备选不能相加为实付，其他段未被引用也不代表没有挤占。核原专项明细、变更冲回、日常科目和支付凭证，逐笔按项目及工程量去重。"
                 "同量两边仍列支时先隔离重复项。仅在同口径余额因变更减少且能追到来源时列资金影响。")
    warnings.append("未核实账目流向，不能判断已经挪用或完全无冲突。")


def _payments(singles, records, out, notes, warnings):
    for code,row in singles.items():
        name=row["工作"]
        if "等级" in name:
            use="等级只作分类及工作量复核线索"
            risk="同级病害面积和深度不同，统一费率可能高估轻段、低估重段"
            need="等级原列及评分口径、合同项目和分段实测量"
            if "PQI" in name:
                absent=sum(r.get("原表PQI等级") not in ("优","良","中","次","差") for r in records.values())
                need+=f"，原表PQI等级待核{absent}行"
        elif any(k in name for k in ("估算","估价","概算","总价")):
            use="前期匡算或限额控制。总价合同另核约定范围、节点及变更"
            risk="估量大于验收量或包含未施工项会超付，漏项、现场增量或已核变更未计会少付"
            need="合同计价方式、节点验收及变更凭证"
        elif any(k in name for k in ("工程量","实测","据实","结算")):
            use="可计量单价项目按核准净量和对应合同单价逐项复核，变更另查签证"
            risk="重复计量导致超付，已验收增量漏计导致少付"
            need="实测计量单、合同清单与单价、验收回执及变更记录"
        else:
            continue
        out.append(dict(核查项="支付依据",方案=code,来源=row["来源"],核验条件=use,偏差风险=risk,缺件=need,
                        假设占用=row["资源"],资源单位=row["资源单位"],支付金额=None))
    if any(r["核查项"]=="支付依据" for r in out):
        notes.append("批量沿用同一估量会累积同向偏差，逐项核合同和验收量，再汇总正负差额。")
        warnings.append("附单占用是情景输入，不能替代合同计量或结算凭证。")


def _sequence(pairs,singles,records,out,notes,warnings):
    for row in pairs:
        if row["核验"]!="资源可行" or row["实际额度待核"]:
            continue
        codes=row["组合"].split("+")
        if not all(k in singles for k in codes):
            continue
        refs=[_refs(singles[k]["工作"],singles[k]["来源"]) for k in codes]
        if any(len(group)!=1 for group in refs):
            continue
        a,b=[records.get(next(iter(group))) for group in refs]
        if not a or not b or any(_number(r.get(k)) is None for r in (a,b) for k in ("起点m","终点m")):
            continue
        same = all(a.get(k)==b.get(k) for k in _SITE) and a.get("路线") and a.get("方向")
        a,b=sorted([a,b],key=lambda r:_number(r["起点m"]))
        end,start=_number(a["终点m"]),_number(b["起点m"])
        gap=_difference(start,end) if same and start>=end else None
        between=[str(r["行号"]) for r in records.values() if gap and all(r.get(k)==a.get(k) for k in _SITE)
                 and _number(r.get("起点m")) is not None and _number(r.get("终点m")) is not None
                 and max(end,_number(r["起点m"]))<min(start,_number(r["终点m"]))]
        order=f"{a['行号']}→{b['行号']}" if gap is not None else None
        out.append(dict(核查项="作业衔接",方案=row["组合"],备选次序=order,相邻=gap==0 if gap is not None else None,
                        中间未入选米=gap,中间参考行="、".join(between),次序依据="按桩号递增试排，行车方向及转场另核" if order else "跨作业面，顺序待核",
                        合并条件="边界相接，核同工序和保通后再连排" if gap==0 else "分工作面转场，未入选区间不能并入施工量",
                        切换条件="先核绕行及应急通道，前段完成复核并恢复通行后再切换。共用班组或通道时不并行"))
    if any(r["核查项"]=="作业衔接" for r in out):
        notes.append("可合选项目按引用段试排。相接才考虑连续作业，间隔段保留通行和复查。")
        warnings.append("逐段工期、实际作业界面和绕行能力未绑定，不能把人日直接换算为日期。")


def _handoff(work,records,out,notes,warnings,info):
    sites={tuple(r.get(k) for k in (*_SITE,"起点m","终点m")) for r in records.values()}
    feasible=[]
    for r in work:
        ok = r["核验"]=="窗口内可行"
        gap=r.get("未覆盖行数") if ok else None
        if ok:
            feasible.append(r)
        out.append(dict(核查项="跨年衔接",安排=r["安排"],年度=r["年度"],次年=r["年度"]+1,核验=r["核验"],
                        作业起日序=r["开工日序"],作业止日序=r["完工日序"],复核天数=r["复核天数"],
                        交件日序=r["交件日序"],最迟可开工日序=r["最迟可开工日序"],余裕天数=r["余裕天数"],
                        每日占用班组=r["每日班组数"],班组日=r["班组日"],覆盖容量行数=r["覆盖行数"],至少待续行数=gap,
                        本年动作=("先闭合已开工单元的作业和复核，余窗留给缺陷返修及交接" if ok else "原排程不采用，先调整开工、资源或复核窗口"),
                        次年动作="逐段复核未完界面、临时防护和通行状态，再计剩余量并核次年窗口" if gap!=0 else
                        "核对逐行交接回执，再安排复查，未销项的按剩余量接续"))
    if feasible and not any(info.get(k) for k in ("selected","focus","incomplete_comparison","selection_conflict")):
        fast=min(feasible,key=lambda r:r["交件日序"])
        wide=max(feasible,key=lambda r:(r["覆盖行数"],r["余裕天数"]))
        notes.append(f"若优先留出返修时间，先核{fast['安排']}，余{fast['余裕天数']}天。若优先减少跨年待续，"
                     f"先核{wide['安排']}，覆盖容量{wide['覆盖行数']}行，余{wide['余裕天数']}天。")
    if len(sites)<len(records):
        notes.append("多行可能属于同一物理位置，按年分行不等于不同作业段。")
    warnings.append("覆盖容量不等于完工量。平分窗口前须分别留足复核和恢复通行时间，不能按行数推算两段各完成一半。")


_TARGET = re.compile(r"(?:目标年(?:份)?(?:改为|调整为|为|是|[:：])?|判定|判断|(?:推演|预测|推算|外推|延伸)(?:至|到)|核查|截至)\s*(20\d{2})年")


def _horizon(text,work,out,notes,warnings):
    years=_TARGET.findall(text)
    if not years:
        return
    year=int(years[-1])
    groups=defaultdict(dict)
    for r in work:
        if r.get("情景年份") is not None:
            groups[r["情景"]][r["情景年份"]]=r
    for code,series in groups.items():
        terminal=series[max(series)]
        outside=year>max(series) or year<min(series)
        out.append(dict(核查项="目标年边界",情景=code,指标=terminal["指标"],基期年=terminal["基期年份"],
                        首个推演年=min(series),末个推演年=max(series),目标年=year,
                        目标年分值=series.get(year,{}).get("年末值"),尚缺年数=max(0,year-max(series)),
                        判定="不在本次推演窗口内" if outside else "已列条件值，适用判据另核",
                        后续="重定基期或核准推演年限和参数" if outside else "按同口径阈值、路面与结构适用条件复核"))
    if out:
        end=out[0]["末个推演年"]
        if any(r["目标年分值"] is None for r in out):
            warnings.append(f"目标{year}年超出本轮{out[0]['首个推演年']}至{end}年窗口，未延长递推，不能以末年值替代判定。")
        else:
            notes.append(f"已在原窗口内定位{year}年各情景，年末值和假定覆盖率分开核查。")
            if "适用" in text:
                warnings.append("样本覆盖率不能单独证明本段适用，须另核适用判据。")


def analyze_program(question,rows,*,followups=(),instructions="",worksheet=None):
    out,notes,warnings=[],[],[]
    text=_replay(question,followups)
    if not worksheet:
        compare_enrollment(text,rows,out,notes,warnings)
        return _result(out,notes,warnings)
    work=worksheet["rows"]
    kind=worksheet["evidence"].get("type")
    records={str(r.get("行号")):r for r in rows}
    if kind=="候选比选":
        singles={r["组合"]:r for r in work if "组合" in r and "+" not in r["组合"]}
        pairs=[r for r in work if "+" in r.get("组合","")]
        if any(t in text for t in ("挤占","两种用途","资金需求差异","优先安排")):
            _funding(text,singles,pairs,out,notes,warnings)
        if "专项" in text and any(t in text for t in ("归属","归口","列支","分配","冲突")):
            _fund_types(singles,records,out,notes,warnings)
        if "专项" in text and any(t in text for t in ("挪用","重复计列","重复列支")):
            _fund_conflicts(singles,rows,out,notes,warnings)
        if any(k in text for k in ("支付","结算","估价误用")):
            _payments(singles,records,out,notes,warnings)
        if any(k in text for k in ("时序","衔接","连续作业","绕行","班组互斥")):
            _sequence(pairs,singles,records,out,notes,warnings)
    elif kind=="年内交接" and any(k in text for k in ("跨年","次年","年末","下年","接续","集中","分摊")):
        _handoff(work,records,out,notes,warnings,worksheet["evidence"])
    elif kind=="性能情景":
        _horizon(text,work,out,notes,warnings)
    return _result(out,notes,warnings)
