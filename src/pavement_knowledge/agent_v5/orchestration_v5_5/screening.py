"""Descriptive, within-cohort inspection queues. No scores, treatment rules or assumed prices."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
import re

from .diagnosis import _basis
from .tabular_comparisons import COMMON_BASIS
from .tabular import _number, _text
from .priorities import continuous_review, emergency, joint_priority

_COHORT = ("路线","管理段","地区","方向","车道","技术等级","路面","构造物")
_SPAN = ("起点m","终点m")
_IMPACT={"PCI":"路面损坏","PQI":"路面综合状况","RQI":"行驶质量","RDI":"车辙","PBI":"跳车","SRI":"抗滑","PSSI":"结构强度"}
_MEASURES=tuple(_IMPACT)
_STRUCTURE = ("承载力","承载能力","结构承载","基层补强","结构强度","结构响应")
_BUDGET = ("资金约束","预算约束","资金释放","追加预算","应急养护预算","分批次实施","有限预算")
_SCREEN = ("性能短板","紧迫程度","补测资源","优先级标注","优先级判定","养护缺口","优先覆盖",
           "规模复核","先取舍","预防性养护的连续","结构性修复","补测优先","优先补齐","维持原规模")


def _any(text,terms):
    return any(key in text for key in terms)


def _valid(x):
    n=_number(x)
    return n if n is not None and 0<=n<=100 else None


def _at(r,fields):
    return tuple(str(r.get(k) or "").strip() for k in fields)


def _group(r):
    return _at(r,(*_COHORT,"项目ID","project_id"))


def _unit(r):
    return (_group(r), *(_number(r.get(k)) for k in _SPAN))


def _has_span(r):
    _,a,b = _unit(r)
    return a is not None and b is not None and a<b and r.get("路线") and r.get("方向")


def _timeline(rows,measures,out,warnings):
    spans=defaultdict(lambda:defaultdict(list))
    for i,row in enumerate(rows):
        key=_unit(row)
        year=_number(row.get("年份"))
        if _has_span(row) and year is not None and year.is_integer():
            spans[key][int(year)].append(i)
    for years in spans.values():
        previous=()
        for year,entries in sorted(years.items()):
            if len(entries)!=1:
                warnings.add("同一区间同年记录不唯一，未用于跨期变化或区间位次比较。")
                previous=()
                continue
            i=entries[0]
            if previous:
                j,prior=previous
                for f in measures:
                    old,new=out[j][f],out[i][f]
                    if old is None or new is None:
                        continue
                    if _basis(rows[i],f)!=_basis(rows[j],f):
                        warnings.add(f"{f}检测或评分口径变更，保留原值，未跨口径计算年均变化。")
                        continue
                    out[i][f+"年均变化"]=round((new-old)/(year-prior),6)
                    out[i]["对照年份"]=prior
                    out[i]["前期行号"]=rows[j].get("行号")
            previous=(i,year)


def _ranks(rows,measures,out):
    # Competition rank 1 + count strictly below. Tied minima share first place.
    by_group=defaultdict(list)
    counts=Counter((_unit(r),r.get("年份")) for r in rows)
    for i,r in enumerate(rows):
        by_group[(_group(r),r.get("年份"))].append(i)
    for (group,year),members in by_group.items():
        for f in measures:
            candidates=defaultdict(list)
            for i in members:
                candidates[_basis(rows[i],f)].append(i)
            for indices in candidates.values():
                valid=[i for i in indices if out[i][f] is not None]
                eligible=[i for i in valid if counts[(_unit(rows[i]),year)]==1
                          and _has_span(rows[i]) and year and group[0] and group[3]]
                ranks={}
                if len(eligible)>=2:
                    for k,value in enumerate(sorted(out[i][f]for i in eligible),1):
                        ranks.setdefault(value,k)
                for i in indices:
                    out[i][f+"有效数"]=len(valid)
                    out[i][f+"可比数"]=len(eligible)
                    out[i][f+"低值位次"]=None
                for i in eligible:
                    rank=ranks.get(out[i][f])
                    out[i][f+"低值位次"]=rank
                    if rank==1 and len(ranks)>1:
                        out[i]["低项"].append(f)
    return len(by_group)


def _treatment(followups):
    # A scenario is a user's instruction, never a field inferred from an observed score.
    for line in reversed(followups):
        choices=re.findall(r"(?:^|[，。\s])(?:我选|按|改按|采用|优先考虑)(薄面层修复|基层补强|表层修复)(?:口径|方案|处理|[，。]|$)",line)
        if choices and len(set(choices))==1:
            return choices[0]
    return None


def _joint_checks(out,measures,rows):
    # Use ranks within the same cohort. Do not use an external threshold or compare raw scales.
    result=[]
    paired=defaultdict(list)
    for raw,row in zip(rows,out,strict=True):
        row["较前期下降项"]="、".join(k for k in measures if row.get(k+"年均变化",0)<0) or (
            "未见下降" if "对照年份" in row else "缺同口径前期")
        if row.get("PCI低值位次") and row.get("RQI低值位次"):
            paired[(_group(raw),raw["年份"],_basis(raw,"PCI"),_basis(raw,"RQI"))].append(row)
    for members in paired.values():
        values={r["PCI"] for r in members}
        if len(values)<2:
            continue
        damage=min(values)
        comfort=min(r["RQI"] for r in members)
        for row in members:
            if row["PCI"]==damage and row["RQI"]>comfort:
                row["交叉复核"]="两项齐全的同组中PCI最低，RQI并非最低。先查实际破损及结构，不能因行驶质量较好推迟。"
                result.append(row)
    return result


def _traffic(text,followups):
    """Apply a relative perturbation to the specified direction only. No load-response law."""
    for line in reversed(followups):
        hint=re.search(r"(重载方向|上行|下行|全幅)(?:的?重载比例|方向)?(?:整体)?(?:上调|提高|增加|提升)(\d+(?:\.\d+)?)%",line.replace("％","%"))
        if hint:
            rate=1+Decimal(hint[2])/100
            target=hint[1]
            note="未标明重载方向与实际行车方向的对应关系，暂不套到具体记录。" if target=="重载方向" else ""
            return f"按用户假设，{target}重载比例为其原比例乘{rate}，其余方向维持基准。"+note
    return ""


def _skid_report(followups):
    for msg in reversed(followups):
        # Only an affirmative, explicitly reported comparison. Never fill missing SRI.
        if re.search(r"摆值(?:实测值)?(?:已)?低于[^，。；]{0,24}下限",msg):
            note="用户补充的摆值低于下限，待核检测原件及适用判据。"
            if re.search(r"构造深度(?:仍|还)?(?:在|为)?合格",msg):
                note+="构造深度合格不能抵消摆值这一单项风险。"
            return note
    return ""


def _spatial_segments(rows,out,metric):
    """Partition comparable runs at changes in the sign of the spatial first difference."""
    groups=defaultdict(list)
    for raw,item in zip(rows,out,strict=True):
        item.update(分段主项=metric,候选起点m=None,候选终点m=None,相邻主项差分=None,分界依据="定位待核")
        if _has_span(raw) and raw.get("年份"):
            groups[(_group(raw),raw["年份"],_basis(raw,metric))].append(item)
    runs=[]
    for group in groups.values():
        previous=None
        direction=0
        for item in sorted(group,key=lambda z:_number(z["起点m"])):
            reason=""
            score=item.get(metric)
            if score is None:
                reason="主项缺测，单列待核"
            elif previous is None:
                reason="同口径组起点"
            elif previous.get(metric) is None:
                reason="缺测后另起"
            elif _number(previous["终点m"])!=_number(item["起点m"]):
                reason="桩号断开或重叠，先核边界"
            else:
                change=round(score-previous[metric],8)
                item["相邻主项差分"]=change
                sign=(change>0)-(change<0)
                if direction*sign<0:
                    reason="相邻分数转折，核现场分界"
                direction=sign or direction
            if reason:
                runs.append([])
                direction=0
            runs[-1].append(item)
            item["分界依据"]=reason or "同向相接且未发生反向变化"
            previous=item
    for run in runs:
        for item in run:
            item.update(候选起点m=run[0]["起点m"],候选终点m=run[-1]["终点m"])
    return (f"按{metric}沿桩号的相邻差分划出{len(runs)}个初筛段。差分为后段减前段，方向反转时从后段另起。"
            "年度、方向、车道、构造物和路面分组，缺测单列。空间变化不表示承载力随时间衰减。"
            "施工边界须核病害位置、层位、同桩承载检测和交通组织。")


def screen_needs(question,rows,*,followups=(),instructions=""):
    text="\n".join((question,*followups))
    spatial=_any(text,("施工分段","施工划分","分段实施","施工段落划分"))
    continuous="连续" in text and "预防" in text and _any(text,("区段","区间","分段","边界"))
    joint=_any(text,("多指标综合判定","排序出现矛盾","多指标冲突","路段优先处置排序","剩余需求",
                     "规模复核","维持原规模","结合技术状况指标筛选","分段优先顺序"))
    structure=_any(text,_STRUCTURE) or continuous
    budget=_any(text,_BUDGET)
    skid="抗滑" in text and _any(text,("等级","降级","处置"))
    traffic=_any(text,("重载方向","养护频次","重载车辆比例","加密频次")) and _any(text,("重载","荷载","交通量"))
    treatment=_treatment(followups)
    sequencing = _any(text,("施工顺序","施工先后","处治顺序","先处治")) and _any(text,("干扰","保通","延误","交通影响"))
    active=bool(rows) and (sequencing or spatial or joint or structure or budget or skid or traffic or treatment or _any(text,_SCREEN))
    result=dict(applicable=bool(active),complete=False,rows=[],summary="",evidence={},warnings=[])
    if not active:
        return result
    present={k for row in rows for k in row}
    measures=[f for f in _MEASURES if f in present]
    warnings=set()
    facts=[]
    out=result["rows"]
    for row in rows:
        item={k:row[k] for k in ("文件物理行号","原表行号","行号","年份",*_COHORT,*_SPAN,"长度m","PCI口径",
                                 *COMMON_BASIS) if k in row}
        for f in measures:
            for key in (f+"检测方法", f+"评分版本"):
                if key in row:
                    item[key]=row[key]
            unit, scale = _text(row.get(f+"单位")), _text(row.get(f+"口径"))
            standard = unit in ("","分","点","百分制","指数","无量纲")
            item[f] = _valid(row.get(f)) if standard else None
            if not standard:
                warnings.add(f"{f}含非分值单位，相关记录未纳入位次和跨期变化。")
            if unit:
                item[f+"单位"]=unit
            if scale:
                item[f+"口径"]=scale
        item.update({"低项":[],"待核指标":"、".join(f for f in measures if item[f] is None) or "无"})
        out.append(item)
    _timeline(rows,measures,out,warnings)
    groups=_ranks(rows,measures,out)
    if sequencing:
        facts.append(_work_order(rows,out))
    if spatial:
        terms=re.findall(r"(PCI|PQI|RQI|RDI|PBI|SRI)(?:的)?(?:空间)?(?:梯度|相邻差|为主|作为主)",text)
        focus=terms[-1] if terms else "PCI"
        facts.append(_spatial_segments(rows,out,focus))
    priority=0
    for r,raw in zip(out,rows,strict=True):
        lows=r.pop("低项")
        r["先核指标"]="、".join(lows) or "无相对低项"
        if lows:
            priority+=1
        if "补测" in text:
            r["可先核查"]="、".join(k for k in measures if r[k] is not None) or "先核基础资料"
            r["延后判断"]="、".join(_IMPACT[k] for k in measures if r[k] is None) or "所列指标未见缺项"
        if treatment:
            r["用户情景"]=treatment
        if structure:
            if r.get("PSSI年均变化") is not None:
                r["结构核验"]="可核对PSSI变化，原因待查"
            elif r.get("PSSI") is not None:
                r["结构核验"]="单期有效或缺同口径前期"
            elif _number(raw.get("弯沉原列")) is not None:
                r["结构核验"]="有弯沉记录，先核温度、荷载和修正口径"
            else:
                r["结构核验"]="缺结构检测依据"
        if traffic:
            r["车辙风险依据"]="有RDI，须核槽深、温度和轮迹位置" if r.get("RDI") is not None else "缺车辙分项，需同桩槽深和轮迹记录"
            r["疲劳风险依据"]="核疲劳裂缝的形态、范围和层位，不能用综合分代替"
            r["结构风险等级"]=None
            r["情景判别"]="补基准轴载谱、交通组成、结构层参数及响应判据后重评"
        if skid:
            r["抗滑依据"]="有SRI，另核适用判据" if r.get("SRI") is not None else "缺有效SRI"
        if budget:
            r["资金核对"]="缺成本时仅列复核顺序，不推算可释放金额"
    facts.append(f"分{groups}组按年、路线、方向、车道及同类路段逐项初筛。"
                 f"{priority}条记录有组内相对低项。分项由低到高并列排位，仅一个可比区间或全组同值时不指定优先项。"
                 "不把分项名次合成综合处治排序。")
    if priority and len(out)<=60:
        facts.append("优先复核"+"、".join(str(r.get("行号","未编号"))+"的"+r["先核指标"]
                              for r in [v for v in out if v["先核指标"]!="无相对低项"][:5])+"。")
    if any("对照年份" in r for r in out):
        facts.append("年均变化按同一区间末值减前值，除以实际间隔年数。")
    cross=_joint_checks(out,measures,rows)
    if joint:
        facts.append(joint_priority(text,rows,out,_group,_basis))
        if "RQI" in text and "PCI" in text:
            facts.append("破损排查以PCI为主，舒适性复核以RQI为主，PQI用于定位综合短板。"
                         "分项排序不一致时复查各自原始检测，平整度高不能排除深层破坏。"
                         "结构或安全专项异常属于例外，先核专项，缺项不按正常处理。")
    if continuous:
        facts.append(continuous_review(rows,out,_group,_basis,_number))
    if cross:
        example=cross[0]
        facts.append(f"{len(cross)}条记录在两项齐全的同组中PCI最低，但RQI并非最低。例如{example.get('行号','首条')}的PCI为{example['PCI']:g}、RQI为{example['RQI']:g}。"
                     "先查局部破损及结构，不能因行驶质量较好就推迟复核。")
    if treatment:
        declines=sum("PCI" in r["较前期下降项"] for r in out)
        case="先查表面破损范围和适用条件，基层问题另核。" if treatment!="基层补强" else "先核同桩结构检测和病害深度，表面指标只作线索。"
        facts.append(f"按用户指定的{treatment}情景筛查，{declines}条记录的PCI较前期下降。"+case)
    if structure:
        facts.append("表面损坏和行驶质量不能代替承载力检测。先核同桩弯沉或结构强度序列，再区分表层修复和基层补强需求。")
        if _any(text,("需求合并","合并升级","合并处治","分立","合并实施")):
            if any(re.search(r"(?:以|由|按)结构层(?:需求)?单独决定(?:养护)?层级上限[，。！]?",m)
                   and "？" not in m and "?" not in m for m in (question,*followups)):
                facts.append("按你给定的约束，由结构层单独决定养护层级上限，功能需求只改变同层内的范围与次序。")
            facts.append("合并时按结构施工窗口统筹并从共同完工点跟踪两类需求，表面功能可能先到复查期。"
                         "分立时各按独立周期复核，若需开挖宜先结构后表面。"
                         "同址且结构性处治能覆盖表层需求时，合并可减少重复进场，前期资金更集中。"
                         "分立可错开支出，但要核对工序，避免后续开挖损失已完成的表层投入。寿命差还需工法和交通资料。")
    if traffic:
        facts.append(_traffic(text,followups))
        facts.append("车辙先核轮迹槽深和温度，疲劳先核裂缝形态、层位及轴载谱。"
                     "缺响应曲线与分界规则，重载比例上调不能直接折算为结构风险升档。")
        facts.append("先按轴载、交通量和路面结构匹配低交通量对照段。缺少同条件对照或荷载响应模型时，宜复测车辙和裂缝，暂不确定加密周期或风险等级。")
    if skid:
        facts.append(_skid_report(followups))
        structures=Counter(str(r.get("构造物") or "未标注") for r in rows)
        if _any(text,("隧道","洞口")) and not any("隧道" in val for val in structures):
            labels="、".join(k for k in ("桥梁","路基","涵洞") if k in structures) or "现有记录"
            facts.append(f"原表的{labels}未与隧道洞口配对，洞口条件只作单独复核。")
        facts.append("以同点位、同方法的抗滑实测与适用限值为依据。若单项确有不足，先保留处置需求，不能仅因综合指标较高降级。具体工法和等级另核。")
    if budget:
        if "应急" in text:
            facts.append(emergency([question,*followups]))
        if any(_any(m,("多做一段","多做一个","增加一段","新增一段")) for m in followups):
            facts.append("按增量情景，新增预算等于新增段的净工程量乘适用单价。未给出基准预算、追加区间和单价，暂不能重排资金和桩号分配。")
        facts.append("先核预算、适用工法、净工程量和单价。释放额按原安排减调整后投入核算，"
                     "挤占其他项目还须核对专项用途、不可延期任务及延期成本。缺项时不据分数分配资金。")
    if "补测" in text:
        missing=[f"{_IMPACT[k]}缺{sum(r[k] is None for r in out)}条" for k in measures if any(r[k] is None for r in out)]
        if missing:
            facts.append("、".join(missing)+"。先核有值指标和分布，依赖缺测项的判断留到补测后。")
        scenario=re.search(r"假设补测需(?:要)?(\d+个?工作日|\d+天)[，、, ]*(?:费用|成本)(?:约|为)?(\d+(?:\.\d+)?(?:万元|元))",text)
        if scenario:
            facts.append(f"按用户假设，补测占用{scenario[1]}、费用{scenario[2]}。")
        if "不补测" in text and "推迟一个养护周期" in text:
            facts.append("按不补测情景，依赖缺项的决策推迟一个养护周期，现有指标核对无需等待。")
    result["summary"]="".join(facts)
    result["warnings"]=sorted(warnings)
    result["evidence"]={"screened":len(out),"cohorts":groups,"relative_low":priority,
        "metrics":measures,"discordant":len(cross),"traffic_check":traffic,"user_scenario":treatment,"structure_check":structure,"skid_check":skid,"budget_check":budget,
        "structure_missing":sum(r.get("结构核验")=="缺结构检测依据"for r in out)}
    return result


def _work_order(rows, out):
    """Independent priorities. A missing delay cannot make a site appear preferable."""
    from .comparison_scope import rank

    groups = defaultdict(list)
    for source, item in zip(rows,out,strict=True):
        delay = _number(source.get("交通延误车时"))
        item.update(病害复核位次=item.get("PCI低值位次"),低干扰位次=None,
                    交通延误车时=delay if delay is not None and delay>=0 else None)
        groups[_group(source),source.get("年份"),_basis(source,"PCI")].append(item)
    for members in groups.values():
        if len(members)<2 or any(r["交通延误车时"] is None or r["病害复核位次"] is None for r in members):
            continue
        index = [{"x":r["交通延误车时"]} for r in members]
        rank(index,"x",min)
        for r,entry in zip(members,index,strict=True):
            r["低干扰位次"] = entry["目标位次"]
    def leaders(axis):
        return "、".join(str(r.get("行号","待定位")) for r in [x for x in out if x[axis]==1][:6])
    distress, delay = leaders("病害复核位次"),leaders("低干扰位次")
    a = (f"按同组PCI从低到高，先核{distress}，相同分并列。" if distress else "无同口径成组PCI，病害次序待核。")
    b = (f"同口径延误车时从小到大，先核{delay}。" if delay else "")
    if any(r["低干扰位次"] is None for r in out):
        b += "未列干扰次序的组须补齐可比路段的同窗延误车时，核流量、占道时长与绕行能力。"
    return (a+b+"建议按病害次序核实并预留窗口，先查紧急风险。排除紧急和快速发展风险后，"
            "同等紧迫时可让低干扰段先行。高风险段如遇高峰应另排保通窗口，不按低干扰顺序径直后移。")
