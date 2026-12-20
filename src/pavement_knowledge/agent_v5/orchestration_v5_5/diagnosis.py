"""Small, explicitly requested longitudinal audits. No attribution from scores alone."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re

from . import diagnosis_basis as basis
from .tabular import SCORES, _metrics, _number, _text
from .tabular_comparisons import basis_keys

_SITE = ("路线","管理段","地区","方向","车道","起点m","终点m")
_ATTRS = ("技术等级","路面","构造物")
_MEANING = {"PCI":"表面损坏","PQI":"综合路况","RQI":"行驶质量","RDI":"车辙",
            "PBI":"跳车","SRI":"抗滑","PSSI":"结构强度","PWI":"磨耗","MQI":"公路技术状况"}


def _year(row):
    value = _number(row.get("年份"))
    return int(value) if value is not None and value.is_integer() and 1900 <= value <= 2200 else None


def _score(row, field):
    if _text(row.get(field+"单位")) not in ("","分","点","百分制","指数","无量纲"):
        return None
    value = _number(row.get(field))
    return value if value is not None and 0 <= value <= 100 else None


def _basis(row, field):
    return tuple(_text(row.get(k)) for k in (*_ATTRS, *basis_keys(field)))


def _series(group, field, interventions, warnings, repair_year=None):
    """A duplicate year or a changed basis terminates the previous series."""
    campaigns = defaultdict(list)
    for row in group:
        campaigns[_year(row)].append(row)
    if None in campaigns:
        warnings.add("存在年份不明的记录，不能唯一确定时间顺序。")
        return []
    result = []
    blocks = [[]]
    prior = basis = None
    direction = 0
    for year, entries in sorted(campaigns.items()):
        row = entries[0]
        current = _basis(row,field)
        duplicate = len(entries)!=1
        if not duplicate and prior is not None and current!=basis:
            changed = [key for key,a,b in zip((*_ATTRS,*basis_keys(field)),basis,current) if a!=b]
            result.append({**{k:row.get(k) for k in _SITE}, "指标":field, "行号":row.get("行号"),
                           "前期年份":prior[0], "前期值":prior[1], "前期行号":prior[2], "本期年份":year,
                           "本期值":_score(row,field), "口径变更项":"、".join(changed), "状态":"口径断点，保留原值不算差"})
        if duplicate or (basis is not None and current!=basis):
            warnings.add("同段同年多条或属性、单位、评分口径变动，断点两侧不强行配对。")
            prior, direction = None, 0
            blocks.append([])
        basis = current
        record = {k:row[k] for k in (*_SITE,*_ATTRS,*basis_keys(field)) if k in row}
        record.update(指标=field,技术含义=_MEANING[field],本期年份=year,
                      行号="、".join(str(x.get("行号","")) for x in entries))
        value = _score(row,field)
        if _text(row.get(field+"单位")) and value is None and _number(row.get(field)) is not None:
            warnings.add("存在非分值量纲或超出评分范围的指标，未按分值计算。")
        if year == repair_year:
            prior, direction = None, 0
            blocks.append([])
        if duplicate or value is None:
            record.update(状态="同年多条，待核" if duplicate else "本期无可用分值",缺测年份="" if duplicate else str(year))
            result.append(record)
            warnings.add("缺测不补零，同年多条不取均值。")
            continue
        if year == repair_year:
            record.update(状态="用户口述修后基线，需核交工记录",本期值=value)
            result.append(record)
        if prior is not None:
            prev, initial, origin = prior
            gap = year-prev
            change = round(value-initial,9)
            sign = (change>0)-(change<0)
            missing = "、".join(map(str,range(prev+1,year)))
            record.update(前期行号=origin,前期年份=prev,前期值=initial,本期值=value,间隔年=gap,
                          变化分=change,年均变化分=round(change/gap,6),缺测年份=missing,
                          反转=bool(direction and sign and direction!=sign),
                          状态="跨缺测年度的端点差" if missing else "逐年实测差",
                          趋势="上升" if sign>0 else "下降" if sign<0 else "持平",
                          核查依据="回查同桩原始分项、评分版本、仪器标定及复测记录")
            record["方法核验"] = "须核两期检测单位、设备标定、原始分项和评分版本"
            if prev == repair_year:
                record["干预情景"] = "口述修后基线至运营期，不能反推工程效果"
            if missing:
                warnings.add("跨缺测年度只列端点变化，年均量不代表逐年实测。")
            assumed = [y for y in interventions if prev<=y<=year]
            if assumed:
                record["干预情景"]="、".join(map(str,assumed))+"年用户假设，施工及先后时序待核"
            direction = sign or direction
            blocks[-1].append(record)
            result.append(record)
        prior = year,value,row.get("行号")
    for block in blocks:
        peak = max((abs(x["变化分"]) for x in block),default=None)
        for entry in block:
            entry["最大绝对变化"] = abs(entry["变化分"]) == peak
    return result


def _tunnel(text, rows, fields, followups):
    structures = sorted({_text(r.get("构造物")) for r in rows if _text(r.get("构造物"))})
    notes = ["原表构造物为"+("、".join(structures[:4]) or "未标注")+"。"
             "隧道分区须先核设计分界桩号和现场位置，不能按假设长度拆分整段指数。"]
    window = re.search(r"(20\d{2})年?(?:至|到|—|-)(20\d{2})年?[^，。]{0,10}均值",text)
    if window and fields:
        first,last = map(int,window.groups())
        f = fields[0]
        samples = [r for r in rows if _year(r) is not None and first<=_year(r)<=last]
        selected = any(re.search("选|采用|按",m) and "均值" in m for m in followups)
        if (first<=last and len({_year(r) for r in samples})==len(samples)
                and len({tuple(r.get(k) for k in _SITE)+_basis(r,f) for r in samples})==1):
            scores = {_year(r):_score(r,f) for r in samples}
            valid = [x for x in scores.values() if x is not None]
            absent = [str(y) for y in range(first,last+1) if scores.get(y) is None]
            if valid:
                notes.append(("按指定" if selected else "按候选")+f"{first}至{last}年窗口，{f}有效{len(valid)}年，"
                             f"均值{sum(valid)/len(valid):.2f}分。"+("缺测年份"+"、".join(absent)+"，不能代表完整期。" if absent else ""))
    notes.append("单年基准可追溯但易受当年波动影响，多年均值可平滑波动但会掩盖年际变化。"
                 "两者均不能替代洞内外分段补测；同日同设备复测并控制交通、铺装及光照差异后再比较。")
    cost = re.search(r"补测[^。；]{0,25}?费用(?:约|为)?\s*(\d+(?:\.\d+)?(?:万元|元))",text)
    duration = re.search(r"补测[^。；]{0,45}?工期(?:约|为)?\s*(\d+(?:\.\d+)?(?:个工作日|天))",text)
    if cost and duration:
        notes.append(f"委托假设补测费用{cost[1]}、工期{duration[1]}，仅为情景代价。")
    return notes


def _sampling_window(rows, fields, notes, out):
    """Measure what an endpoint-only summary hides. No imputation or attribution."""
    years = [_year(r) for r in rows]
    if None in years or len(set(years))!=len(years) or len(rows)<3:
        notes.append("缺唯一的期中截面和两端记录，不能比较取样窗口。先追原始批次，不插入假观测。")
        return
    ordered = sorted(rows,key=_year)
    first,last = ordered[0],ordered[-1]
    start,end = _year(first),_year(last)
    notes.append(f"端点对照仅看{start}至{end}年净变。多截面复核纳入已有的"+
                 "、".join(str(_year(r)) for r in ordered[1:-1])+"年观测，增加核档工作，可发现被净变掩盖的反转。"
                 "已有中间年度不代表另一次新增检测。")
    for metric in fields:
        series = [_score(r,metric) for r in ordered]
        if None in series or len({_basis(r,metric) for r in ordered})!=1:
            notes.append(f"{metric}缺值或检测口径变化，未计算跨断点偏离。")
            continue
        values = [Decimal(str(v)) for v in series]
        left,right = values[0],values[-1]
        for r,value in zip(ordered[1:-1],values[1:-1],strict=True):
            year = _year(r)
            linear = left+(right-left)*(year-start)/(end-start)
            out.append({**{k:r.get(k) for k in _SITE}, "核查项":"取样截面对照","行号":r.get("行号"),
                        "指标":metric,"起年":start,"中间年":year,"末年":end,
                        "端点行号":"、".join(str(t.get("行号","")) for t in (first,last)),
                        "端点净变分":float(right-left),"中间实测分":float(value),
                        "端点线性参照分":float(round(linear,6)),"中间偏离分":float(round(value-linear,6)),
                        "前半段变化分":float(value-left),"后半段变化分":float(right-value),
                        "两段反向":(value-left)*(right-value)<0})
    notes.append("按实际年距计算端点连线，中间实测减连线只描述取样差异。先核仪器、工后复测和病害记录，再判成因。")


def diagnose(question, rows, *, followups=(), instructions=""):
    result = dict(applicable=False,complete=False,rows=[],warnings=[],summary="",evidence={})
    text = "\n".join((question,*followups))
    finance = any(k in text for k in ("投入产出","投入效率","资金使用效率","投资节奏","投资执行"))
    if not rows or (len(rows)>64 and not finance):
        return result
    institution = any(k in text for k in ("跨检测单位","不同检测单位","检测单位不同","跨机构","不同检测机构"))
    calibration = "弯沉" in text and any(k in text for k in ("标定","漂移","异常归因"))
    stage = "交工" in text and "定期检测" in text
    joint = "接缝" in text and "专项" in text
    sampling = "截面" in text and "取样" in text and any(k in text for k in ("中间","多截面","端点"))
    historical = (sampling or "历史对照取样" in text) and "年" in text and "空间覆盖缺口" not in text
    timing = "大修" in text and "提前" in text and ("延后" in text or "推迟" in text)
    counts = {}
    if len(rows)>64:
        notes = []
        basis.financial(rows,notes,result["rows"],counts)
        result.update(applicable=True,summary="".join(notes),evidence=counts)
        return result
    ramp = all(t in text for t in ("匝道","主线")) and re.search("列支|责任|成因|归属",text)
    tunnel = "隧道" in text and re.search("洞外|洞内外|明暗交替",text)
    design = bool(re.search("设计指标|设计目标|恢复达标率",text))
    linkage = bool(re.search("断裂(?!类)|维修记录.{0,12}衔接|养护记录.{0,12}衔接",text))
    attribution = re.search("检测偏差|跃变|单年异常|持续劣化|突变归因|波动异常|跳变|突变.{0,8}原因|测量误差.{0,12}修复",text)
    if not any((ramp,tunnel,design,linkage,attribution,finance,institution,calibration,stage,joint,historical,timing)):
        return result
    result["applicable"] = True
    warnings = set()
    notes = []
    out = result["rows"]
    if ramp:
        notes.append("PCI不是车辙深度，匝道与主线先按轮迹带同法复测，核对转弯制动、轴载及结构。"
                     "若施工缺陷由验收及追溯资料证实，按合同核质保责任和费用；"
                     "若证实为运营磨耗，再核养护专项用途与预算。责任未定时暂不指定列支渠道。")
        for reason,proof,channel in (("施工遗留","交工断面、压实检测、材料与质保条款","合同缺陷责任"),
                                    ("运营损耗","交工基线、逐年车辙深度及轴载谱","养护预算及专项用途")):
            out.append(dict(核查项=reason,待核资料=proof,证实后核查渠道=channel,状态="待核，未归责"))
        warnings.add("分段均值与口述趋势不足以认定责任或实际付款来源。")
    fields = [f for f in _metrics(text.upper()) if f in SCORES] or [f for f in SCORES if any(f in r for r in rows)]
    groups = defaultdict(list)
    if not ramp:
        for row in rows:
            site = tuple(row.get(k) for k in _SITE)
            start, end = map(_number,site[-2:])
            if not _text(site[0]) or not _text(site[3]) or start is None or end is None or start>=end:
                warnings.add("路线、方向或区间不全，未配对。")
                continue
            groups[site[:-2]+(start,end)].append(row)
        if calibration:
            basis.calibration(text,rows,notes,out,counts)
            fields = []
        if institution:
            basis.agency_check(groups,rows,fields,_score,notes,out,counts)
        if stage:
            basis.stages(text,groups,rows,notes,out,counts)
            fields = []
        if finance:
            basis.financial(rows,notes,out,counts)
        if timing:
            counts["single_year_only"] = int(len({_year(r) for r in rows if _year(r)})==1)
            notes.append("若弯沉、结构损伤和重载轴载同步上升，提前大修可减少继续损坏风险，但会提前占资和干扰通行。"
                         "若结构稳定且重载增长缓慢，可延后并跟踪病害，代价是错过干预窗口的风险。"
                         "单年表面指标不能确定承载力衰减或交通饱和时点，先同桩复测并对齐交通序列。")
            for r in rows:
                out.append(dict(行号=r.get("行号"),年份=_year(r),PCI=_score(r,"PCI"),PQI=_score(r,"PQI"),
                                核查项="大修时机",弯沉原值=_number(r.get("弯沉原列")),轴载=_number(r.get("轴载"))))
        if joint:
            basis.joint_projection(text,rows,groups,_score,_year,_basis,notes,out,counts)
        if historical or finance or institution:
            spatial = defaultdict(set)
            for site in groups:
                spatial[site[:2]+site[3:]].add(site[2])
            counts["basis_conflicts"] = sum(len(regions)>1 for regions in spatial.values())
            if counts["basis_conflicts"]:
                notes.append("同桩同方向的地区字段发生变化，先核管理移交及编码映射，不能直接拼接。")
            if historical:
                if sampling and len(groups)==1 and len(next(iter(groups.values())))==len(rows):
                    _sampling_window(rows, fields, notes, out)
                elif sampling:
                    notes.append("区间、归属或方向未唯一对应，须先按同一空间单元配对截面。")
                years = sorted({_year(r) for r in rows if _year(r)})
                requested = sorted({int(y) for y in re.findall(r"20\d{2}",text)}-set(years))
                paired = basis.period_choices(question,followups,rows,_year,_basis,fields,_SITE,notes,out,counts)
                if not paired and len(years)>=2 and len(spatial)==1:
                    notes.append(f"现有同址端点{years[0]}至{years[-1]}年，间隔{years[-1]-years[0]}年，优先核准现有记录对照。")
                    for y in requested[:5]:
                        notes.append(f"{y}年未见记录，与{years[-1]}年间隔{abs(years[-1]-y)}年，需另行调档，当前补测不能还原历史状态。")
                    for r in rows:
                        out.append({k:r.get(k) for k in (*_SITE,"年份","行号",*fields)})
        repair = []
        for message in (question,*followups):
            if any(k in message for k in ("假设","如果","是否","？","?")):
                continue
            repair.extend(re.findall(r"(20\d{2})年(?:检测的?是|为)(?:修复后|修后)(?:状态|基线)|(?:修复后基线为|修后基线为)(20\d{2})年",message))
        if len(groups)==1 and "PQI等级" in text:
            ordered = sorted(rows,key=lambda r:_year(r) or 0)
            grades = [_text(r.get("原表PQI等级")) for r in ordered]
            if all(grades):
                notes.append("原表PQI等级依次为"+"→".join(grades)+"，口述等级差异须回查原列，不能替代原表。")
        repair_year = None
        if repair and len(groups)==1 and len(rows)==len(next(iter(groups.values()))):
            repair_year = int("".join(repair[-1]))
            if sum(_year(r)==repair_year for r in rows)==1:
                counts["intervention_breaks"] = 1
                notes.append(f"按用户口述以{repair_year}年检测为修后基线，跨工程断开，另列修后运营期变化。施工和交工时序待核。")
            else:
                repair_year = None
        gaps = set()
        for group in groups.values():
            observed = {_year(r) for r in group if _year(r)}
            if observed:
                gaps.update(set(range(min(observed),max(observed)+1))-observed)
        counts["gap_year_count"] = len(gaps)
        if gaps:
            notes.append("同址序列缺年涉及"+"、".join(map(str,sorted(gaps)[:12]))+"，不补作实测。")
        interventions = sorted({int(y) for y in re.findall(r"假设[^，。；\n]{0,12}?(20\d{2})年[^，。；\n]{0,18}?(?:中修|罩面|改造|修复|大修|养护)",text)})
        if interventions and (len(groups)!=1 or sum(map(len,groups.values()))!=len(rows)):
            warnings.add("假设干预范围无法唯一对应，未指派给各段。")
            interventions = []
        for group in groups.values():
            for f in fields:
                out.extend(_series(group,f,interventions,warnings,repair_year))
        if interventions:
            notes.append("、".join(map(str,interventions))+"年干预仅为假设。若属实应以完工复测重建基线，不能把跨工程端点差认作改造后回落或退化加速。")
    changes = {tuple(r.get(k) for k in (*_SITE,"前期年份","本期年份")) for r in out if "口径变更项" in r}
    if changes:
        counts["basis_conflicts"] = counts.get("basis_conflicts",0)+len(changes)
        notes.append("口径断点涉及"+"、".join(sorted({r["口径变更项"] for r in out if "口径变更项" in r}))+"，保留前后原值，未直接计算趋势。")
    comparisons = [r for r in out if "变化分" in r]
    reversals = sum(r["反转"] for r in comparisons)
    if comparisons:
        notes.insert(0,f"按本期减前期，同段原表可计算对照{len(comparisons)}项，方向反转{reversals}次。")
        if len(groups)==1:
            summaries = []
            for f in fields:
                series = [r for r in comparisons if r["指标"]==f]
                if not series:
                    continue
                peak = max(series,key=lambda r:abs(r["变化分"]))
                if not peak["变化分"]:
                    summaries.append(f+"可比期持平")
                else:
                    summaries.append(f"{f} {peak['前期年份']}至{peak['本期年份']}年{peak['变化分']:+g}分")
            notes.append("按指标列最大绝对波动对应的观测差（并列列首项）："+"、".join(summaries)+"。")
            missing = sorted({y for r in out for y in r.get("缺测年份","").split("、") if y})
            if missing:
                notes.append("有缺测的年份为"+"、".join(missing[:12])+"，逐项见表。")
            elif not warnings and not counts.get("gap_year_count"):
                notes.append("所列观测期年度连续，未见缺年；资料连续不保证计分版本一致。")
            if any(r["反转"] for r in comparisons):
                notes.append("反转涉及"+"、".join(dict.fromkeys(r["指标"] for r in comparisons if r["反转"]))+"，不能按单向衰退外推。")
    elif not ramp:
        warnings.add("未形成同一空间单元、同一口径的有效跨年对照。")
    if comparisons and attribution:
        for f in fields:
            items = [r for r in comparisons if r["指标"]==f]
            if not items or len(groups)!=1:
                continue
            diffs = [r["变化分"] for r in items]
            if len(items)==len(rows)-1 and len(items)>=2 and all(r["间隔年"]==1 for r in items):
                if all(v<0 for v in diffs):
                    notes.append(f"{f}逐年持续下降。")
                elif not any(diffs[:-1]) and diffs[-1]<0:
                    notes.append(f"{f}此前持平，仅末年下降。")
            if any(v>0 for v in diffs):
                notes.append(f"{f}回升不表示劣化加速。")
        notes.append("缺独立复测不能确认单年检测偏差。")
    if finance:
        excluded = 0
        for site,group in groups.items():
            relevant = [r for r in comparisons if tuple(r.get(k) for k in _SITE[:-2])+
                        (_number(r.get("起点m")),_number(r.get("终点m")))==site]
            if len(group)==2 and len(relevant)==len(fields) and relevant and all(r["变化分"]>0 for r in relevant):
                excluded += 1
                for r in relevant:
                    r["增投未改善筛查"] = "不满足未改善条件"
        counts["improvement_excluded"] = excluded
        if excluded:
            notes.append(f"{excluded}段所选指标均改善，不满足增投但未改善条件，不能据此认定资金效率高。PCI也不能替代结构检测。")
    if tunnel:
        notes.extend(_tunnel(text,rows,fields,followups))
        warnings.add("未核定隧道分段观测和光照对照条件。")
    if linkage:
        notes.append("先查缺测、改版或大幅变化涉及的年度。核对维修台账、交工与检测日期，"
                     "无法衔接时暂缓校准措施效果和介入周期，保留当前分项复核。")
        warnings.add("年度评分不能证明维修发生或证明未维修。")
    if design:
        notes.append("首期检测值与候选恢复量均不能代替设计目标。逐项核对设计值、验收时点和复测条件，"
                     "明确达标判据后用达标单元数除以有可比目标及复测值的单元数，当前达标率待核。"
                     "气候查温雨冻融和排水，超载查轴载谱与交通量，施工质量查材料、压实及交工检测，按同条件对照分辨。")
        warnings.add("未经核实的设计目标和复测分母不用于达标率。")
    if attribution or linkage or design:
        notes.append("先对原始表排除录入差异，按同一版重算排查口径调整；同设备复测查测量误差，"
                     "同桩病害影像查发展，施工及验收记录查修复。反转或单项持平不能独立证明成因。")
        warnings.add("分值波动仅作复核线索，未确认原因。")
    result["summary"] = "".join(notes)
    result["warnings"] = sorted(warnings)
    result["evidence"] = dict(comparisons=len(comparisons),reversals=reversals,sites=len(groups),
                              missing_rows=sum(bool(r.get("缺测年份")) for r in out),**counts)
    return result
