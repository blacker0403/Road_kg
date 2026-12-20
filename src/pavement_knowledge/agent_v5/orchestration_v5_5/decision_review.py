"""Verifiable review queues, trend evidence and decision prerequisites.

A review order is a partial order. There is no conversion of a road score to a
work type, an engineering threshold, a monetary return or an approval.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from .diagnosis import _basis, _score, _year
from .engineering_checks import field_checks, performance_checks, reliability_checks
from .priorities import layers
from .risk_segments import provisional_queue
from .tabular import _metrics, _number, _text
from .worksheet import _replay

TITLE = "分段判断与复核依据"
_COMPONENTS = ("PCI", "RQI", "RDI", "PBI", "SRI", "PWI")
_SCORES = ("PQI", *_COMPONENTS, "PSSI")
_GRAIN = ("路线","管理段","地区","方向","车道","技术等级","路面","构造物")
_SITE = (*_GRAIN,"起点m","终点m")
_KEYS = ("行号","原表行号","文件物理行号","年份",*_SITE,"长度m","PCI口径")
_HAS_ACTION = ("处置优先","优先级排序","优先级清单","优先级方案","养护优先级","优先级依据","分批安排",
               "先修","暂缓修复","优先投","修复顺序","排查顺序","处治先后","结构修复与功能","功能恢复与结构")
_CONDITION = ("养护时机","介入时机","预防性养护计划","预防养护计划","预防性和修复性","预防与修复",
              "适用方案","修复性养护的适用","等效服务年限","提前大修","提前进入大修")
_QUALITY = ("等级判定","养护等级","逻辑是否一致","逻辑一致性","异常记录","关键指标复核","分项逻辑","综合评级",
            "指标缺测","缺测指标","缺测原因","对当年等级评定","指标缺失的影响","检测可靠性","衰变异常")
_CAUSE = ("病害成因","成因排查","反复损坏","隐性衰退","隐性结构","考核偏差","适用性上还是措施执行","超载因素")
_GRADE_EXCLUSION = re.compile(r"((?:[A-Z]{3,4}(?:和|、|及|与)?)+)不参与(?:本次)?(?:等级判定|评级|判级)")
_THRESHOLD = re.compile(r"(PCI|PQI|RQI)(?:不低于|低于|≥|<)(\d+(?:\.\d+)?)(?:分)?(?:和|与|、)(?:\1)?(?:低于|不低于|<|≥)\2(?![\d.])")


def _key(row, names):
    return tuple(_text(row.get(k)) for k in names)


def _location(row):
    # Surface, grade and structure are facts to compare, never independent
    # locations that could make duplicate observations appear unique.
    return (*_key(row,("路线","管理段","地区","方向","车道")),
            _number(row.get("起点m")), _number(row.get("终点m")))


def _addressable(row):
    start, end = [_number(row.get(k)) for k in ("起点m","终点m")]
    return bool(_text(row.get("路线")) and _text(row.get("方向")) and _year(row)
                and None not in (start,end) and start < end)


@dataclass(frozen=True)
class Intent:
    queue: bool
    intervention: bool
    quality: bool
    cause: bool
    contribution: bool


def _intent(text):
    def any_of(terms):
        return any(x in text for x in terms)
    contribution = any_of(("分项指标对综合","劣化程度排序","影响排序","拉低PQI","分项按劣化"))
    components = "分项" in text and any_of(("取舍","排序","优先","修复顺序","衰减速度","衰变速度"))
    contribution = contribution or components
    queue = any_of(_HAS_ACTION) or components or any_of(("优先排序","养护顺序","先后顺序","处治优先","优先次序",
                                                        "分级排序","优先养护","优先安排养护","按病害"))
    origin = any_of(_CAUSE) or any_of(("成因","归因","病因","主导机理")) or (
        any_of(("未达","达标","绩效")) and any_of(("材料","工序","工艺","开放交通")))
    return Intent(queue,any_of(_CONDITION),any_of(_QUALITY) or ("等级" in text and "弯沉" in text),origin,contribution)


def _serial(rows, data, fields):
    members = defaultdict(list)
    for i,r in enumerate(rows):
        if _addressable(r):
            members[_location(r)].append(i)
    for indexes in members.values():
        years = Counter(_year(rows[i]) for i in indexes)
        prev = None
        for i in sorted(indexes,key=lambda j:_year(rows[j])):
            year = _year(rows[i])
            for f in fields:
                value = data[i][f]
                delta = None
                streak = 0
                if (prev is not None and years[year]==1 and year==_year(rows[prev])+1
                        and _basis(rows[i],f)==_basis(rows[prev],f)
                        and value is not None and data[prev][f] is not None):
                    delta = round(value-data[prev][f],8)
                    data[i]["前期行号"]=rows[prev].get("行号")
                    if delta < 0:
                        streak = data[prev][f+"连续下降期数"] + 1
                data[i][f+"年变化分"] = delta
                data[i][f+"连续下降期数"] = streak
            prev = i if years[year]==1 else None


def _queues(rows,data,notes,seen):
    """Rank PCI and RQI independently of PQI to avoid counting the composite twice."""
    groups = defaultdict(list)
    for i,row in enumerate(rows):
        data[i].update(初筛批次=None,组内最低项="待核",分期意见="单独核实，未作跨组排序")
        if not _addressable(row) or seen[_year(row),_location(row)]!=1:
            continue
        group = (_year(row),_key(row,_GRAIN),_basis(row,"PCI"),_basis(row,"RQI"))
        groups[group].append(i)
    for members in groups.values():
        for f in ("PCI","RQI","PQI"):
            common = defaultdict(list)
            for i in members:
                if data[i][f] is not None:
                    common[_basis(rows[i],f)].append(i)
            for comparable in common.values():
                ranks = {}
                for pos,v in enumerate(sorted(data[i][f] for i in comparable),1):
                    ranks.setdefault(v,pos)
                if len(ranks)>1:
                    for i in comparable:
                        data[i][f+"低值位次"]=ranks[data[i][f]]
        pairs = {i:(data[i]["PCI"],data[i]["RQI"]) for i in members
                 if data[i]["PCI"] is not None and data[i]["RQI"] is not None}
        rank = layers(pairs.values())
        for i in members:
            first = [f for f in ("PCI","RQI","PQI") if data[i].get(f+"低值位次")==1]
            data[i]["组内最低项"] = "、".join(first) or "无可区分的最低项"
            if i in pairs and len(rank)>1:
                tier = data[i]["初筛批次"] = rank[pairs[i]]
                data[i]["分期意见"] = ("首批复核病害和通行需求，核实后再排工" if tier==1
                                   else f"列第{tier}批，排除安全与快速发展风险后可暂缓")
    first = [str(r.get("行号","待定位")) for r in data if r["初筛批次"]==1]
    notes.append("按相同年度、方向、车道、路面、构造物和检测口径分组。"
                 "同组内PCI和RQI均不高且至少一项更低的先核，逐层取出，同层并列。PQI另列，不重复赋权。")
    if first:
        notes.append(f"各组首批共{len(first)}条，包括"+"、".join(first[:8])+("等。" if len(first)>8 else "。"))
    else:
        notes.append("缺少两项有效且可区分的同组对象，未强排不同年份或不同口径的记录。")


def _component_order(item):
    values = defaultdict(list)
    for f in _COMPONENTS:
        if item.get(f) is not None:
            values[item[f]].append(f)
    return " < ".join(" = ".join(values[score]) for score in sorted(values)) or "无有效分项"


_PROBES = {"PCI":"病害类型与层位", "RQI":"纵断面与平整度", "RDI":"轮迹深度与积水",
           "PBI":"跳车点与接缝", "SRI":"摩擦与积水", "PWI":"磨耗与构造深度"}


def _component_findings(data, notes, fields):
    components = [f for f in _COMPONENTS if f in fields]
    candidates, losses = [], []
    for row in data:
        present = {f: row[f] for f in components if row.get(f) is not None}
        order = sorted(present, key=present.get)
        distinct = len(set(present.values())) > 1
        first = [f for f in order if distinct and present[f] == present[order[0]]]
        later = [f for f in order if distinct and f not in first]
        changes = {f: row.get(f+"年变化分") for f in present}
        drops = {f: -d for f,d in changes.items() if d is not None and d < 0}
        fastest = [f for f, loss in drops.items() if loss == max(drops.values())]
        conflict = bool(first and fastest and set(first) != set(fastest))
        ref = str(row.get("行号", "未定位行"))
        row.update(先核分项="、".join(first) or None, 后续候选="、".join(later) or None,
                   未参与分项="、".join(f for f in components if f not in present) or None,
                   最快下降分项="、".join(fastest) or None, 最大年降分=max(drops.values(),default=None),
                   现场核对="、".join(_PROBES[f] for f in dict.fromkeys(first+fastest)) or "先补同口径分项与病害记录",
                   核查顺序="低值与降幅交叉复核" if conflict else "现状低项先查" if first else "单项或同分，不强排行内次序")
        if first:
            candidates.append(f"{ref}先核{row['先核分项']}（{present[first[0]]:g}分）")
        if fastest:
            losses.append(f"{ref}的{row['最快下降分项']}年降{row['最大年降分']:g}分")
    if candidates:
        notes.append("分项初筛中，"+"，".join(candidates[:5])+("，其余见表。" if len(candidates)>5 else "。"))
    if losses:
        notes.append("按相邻年同址可比分项，"+"，".join(losses[:5])+"。现状低项与降幅最大项不一致时并列调查。")
    else:
        notes.append("未取得支持分项下降的相邻年对照，年降幅不能从单年低分反推。")
    notes.append("优先核实安全异常和快速发展项，再比现状低项。后续候选须经现场排除紧急风险且下周期可复查后才考虑后移。")


def _quality_findings(rows, data, assessed, notes):
    # Missing cells, out-of-scale entries and legitimate differences require different checks.
    invalid, incomplete = [], []
    for raw, row in zip(rows, data, strict=True):
        bad = [f for f in assessed if (n := _number(raw.get(f))) is not None and not 0 <= n <= 100]
        values = [row[f] for f in _COMPONENTS if f in assessed and row.get(f) is not None]
        row["异常原列"] = "、".join(bad) or None
        row["分项极差分"] = round(max(values)-min(values), 8) if len(values) >= 2 else None
        ref = str(row.get("行号", "未定位行"))
        if bad:
            invalid.append(ref)
        if any(row.get(f) is None and f not in bad for f in assessed):
            incomplete.append(ref)
    notes.append(f"所查分数越界{len(invalid)}条" + ("（"+"、".join(invalid[:5])+"）" if invalid else "") +
                 f"，另有缺测或口径待核{len(incomplete)}条。分项极差按同一行有效分项最高减最低计算，"
                 "不含综合值。分值不同本身不能证明错录，复算综合值要核适用权重和原始扣分。")


def _probe(row):
    road = _text(row.get("路面"))
    if "水泥" in road:
        return "水泥路面先核断板、脱空、接缝与错台，按病害范围再比保养、局部修复或结构处治"
    if "沥青" in road:
        return "沥青路面先核裂缝层位、车辙和水损害，区分表层功能恢复与深层修复需求"
    return "核路面类型、病害形态和层位后再定复核项目"


def _diagnostic(text, rows, data, notes):
    if "超载" in text or "货车比例" in text:
        rates = re.findall(r"货车比例(?:上升|提高|增加)(?:了)?(?:约)?([0-9.]{1,10})个百分点",text)
        if rates and (n:=_number(rates[-1])) is not None and 0<=n<=100:
            notes.append(f"按委托假设，货车比例上升{n:g}个百分点。")
        if "未增加" in text or "投入未增" in text:
            notes.append("同期投入未增加是情景前提，不能推出养护工作量或质量必然下降。")
        notes.append("车种占比不能证明超载。按方向补轴载谱和超限记录，核养护工程量、时点及天气，"
                     "用同构造同龄对照段比较差分。现有观测不能分配超载与投入的贡献率。")
    if "考核" in text:
        notes.append("先按相同区间、时期和权重重算考核值。若实际改善与考核方向长期背离，复核适用对象和权重，"
                     "保留新旧口径并测。若口径一致而工序、工程量或质检存在偏差，优先核执行并跟踪复测。"
                     "单期评分缺目标值、前后对照和措施记录时，两类归因均待核。")
    if "反复损坏" in text or "成因排查" in text:
        for row,item in zip(rows,data,strict=True):
            item.update(病害明细=_text(row.get("病害类型")) or "待核",集中位置="需定位历次同类病害及构造物精确区间")
        notes.append("先对同类病害位置求跨期交集，只列同址候选。按处治完成、恢复及再检时点区分持续损坏和修后复发，再按实际调查长度或面积核密度。"
                     "区间平均分和构造物名称不能定位局部反复损坏，先调取逐病害桩号及构造物分界。")
    if "隐性" in text or "落锤" in text:
        notes.append("建议先用同荷载同温度的弯沉复测确认响应及范围，雷达连续排查层间异常并用少量钻芯核层位。"
                     "弯沉需短时占道，雷达干扰较小但需标定，钻芯能直接看材料而点位有限、需恢复。"
                     "复测接近或超过经核定的临界值时先做结构专项，证据未闭合前不据满分推迟或直接大修。")


def _next_period(rows, data, notes):
    """Only the latest unique observation per unit can seed next year's triage."""
    latest=defaultdict(list)
    for i,row in enumerate(rows):
        if _addressable(row):
            latest[_location(row)].append(i)
    eligible=[]
    for indexes in latest.values():
        year=max(_year(rows[i]) for i in indexes)
        matches=[i for i in indexes if _year(rows[i])==year]
        if len(matches)!=1:
            continue
        item=data[matches[0]]
        candidates={f:item.get(f+"年变化分") for f in ("PCI","PQI")}
        falling=[f"{f}变化{v:+g}分" for f,v in candidates.items() if v is not None and v<0]
        available=all(v is not None for v in candidates.values())
        advice=("列入预防养护计划初筛，优先复核" if falling else
                "两项未见下降，跟踪并核现场风险" if available else "待补同址可比分项，先安排资料复核")
        item.update(下一年度=year+1,次年初筛=advice,初筛依据="、".join(falling) or (
            "同址相邻年两项均未下降" if available else "相邻年有效对照不全"))
        eligible.append(item)
    if eligible:
        flagged=[r for r in eligible if "优先复核" in r["次年初筛"]]
        refs="、".join(str(r.get("行号","待定位")) for r in flagged[:6])
        notes.insert(0,f"次年初筛以各段最新唯一观测为准。{len(eligible)}段中有{len(flagged)}段的PCI或PQI较上年下降，"
                     +("优先复核"+refs+"。" if refs else "未筛出该类下降段。")
                     +"本次仅决定调查次序，仍需核病害深度、结构和实际工法条件。")


def review_decision(question, rows, *, followups=(), instructions=""):
    result = dict(applicable=False,complete=False,rows=[],summary="",warnings=[],evidence={})
    text = _replay(question,followups).upper()
    intent = _intent(text)
    if not rows:
        return provisional_queue(text) or result
    if not any(vars(intent).values()):
        return result
    if len(rows)>50000:
        result.update(applicable=True,summary="分段判读需按路线或年度拆分，原表统计另列。",
                      warnings=["本轮未展开超过五万行的逐段复核。"])
        return result
    fields = [f for f in _SCORES if any(f in r for r in rows) or f in text or f in ("PQI","PCI","RQI")]
    data = [{**{k:r[k] for k in _KEYS if k in r},**{k:_score(r,k) for k in fields}} for r in rows]
    notes = []
    seen = Counter((_year(r),_location(r)) for r in rows if _addressable(r))
    duplicate_count = sum(k for k in seen.values() if k>1)
    if duplicate_count:
        notes.append(f"同址同年重复记录共{duplicate_count}条，待核实唯一版本。未纳入跨年或组内排序。")
    if intent.queue or intent.intervention:
        _queues(rows,data,notes,seen)
    year_fields = [f for f in fields if f in text or f in ("PCI","PQI","RQI")]
    if intent.contribution:
        year_fields = fields
    _serial(rows,data,year_fields)
    groups = _THRESHOLD.findall(text)
    exclusions = _GRADE_EXCLUSION.findall(text)
    omitted = _metrics(exclusions[-1]) if exclusions else []
    main = re.findall(r"主要由([A-Z]{3,4})决定|以([A-Z]{3,4})为主判",text)
    principal = "".join(main[-1]) if main else None
    assessed = [f for f in fields if f in text and f not in omitted] or ["PCI","PQI","RQI"]
    grade = re.search(r"([A-Z]{3,4})等级",text)
    for raw,item in zip(rows,data,strict=True):
        item["复核项目"] = _probe(raw)
        structural = _number(raw.get("弯沉原列",raw.get("弯沉")))
        item["结构证据"] = ("弯沉原值待核荷载温度与限值" if structural is not None else
                          "有PSSI，须核对应判据" if item.get("PSSI") is not None else "待补同桩结构检测")
        item["结构对照"] = ("无弯沉原值，无法判断与评分是否矛盾" if structural is None
                          else "原值与分项异量纲，核试验条件与分级依据")
        if groups:
            metric,lim = groups[-1]
            score = item.get(metric)
            item["委托分组"] = metric+("待核" if score is None else ("<" if score<float(lim) else "≥")+lim)
        if intent.contribution:
            item["分项低值顺序"] = _component_order(item)
        if intent.quality:
            missing = [k for k in assessed if item.get(k) is None]
            item["判读缺项"] = "、".join(missing) or "无"
            if "等级" in text or "评定" in text:
                item["当年评定影响"] = ("、".join(missing)+"缺项，如属必需项则对应结论待核，其他有效分项保留"
                                        if missing else "所核分项无缺项，原等级仍核依据")
            item["需补测或查原件"] = "、".join(missing) or "所查分项有值，核评分和检测记录"
            if principal in _SCORES:
                item["主判依据"] = principal + ("有值" if item.get(principal) is not None else "缺测")
            if omitted:
                item["不参与本次判级"]="、".join(omitted)
            if grade and grade[1] in _SCORES:
                key = "原表"+grade[1]+"等级"
                item[key] = _text(raw.get(key)) or None
                item["等级复核"] = "保留原等级，核分级依据" if item[key] else "无原等级，不据评分补填"
            item["分项一致性"] = ("缺所查分项，保留可用值" if missing else
                              "所查分数在量表内，综合值与分项关系仍需公式和权重核验")
        if intent.intervention:
            falling = [f for f in year_fields if (item.get(f+"年变化分") or 0)<0]
            has_history = any(item.get(f+"年变化分") is not None for f in year_fields)
            item["时机意见"] = ("列入下一周期优先调查候选，先核"+"、".join(falling)+"下降原因" if falling
                           else "保持跟踪，复核区间内病害" if has_history else "单期先补同桩前期及病害，时机待核")
            if not has_history and (tier:=item["初筛批次"]):
                item["时机意见"] = ("首批核损坏范围及结构，确认实质损坏后比较局部与深层修复"
                                if tier==1 else f"第{tier}批核查，排除安全与结构异常后再比预防处治和继续观察")
            item["预防路径"] = "结构与病害调查支持、仅有轻微表层问题时比较预防措施"
            item["修复路径"] = "局部破损或深层损坏经核实后，按范围与层位比选修复措施"
    if intent.intervention and "预防" in text and any(k in text for k in ("下一年度","下一养护年度","次年","下年度","明年")):
        _next_period(rows,data,notes)
    if intent.contribution:
        _component_findings(data, notes, fields)
        notes.append("逐段按有效分项低值先查，相同分并列。分数高低只作复核线索，"
                     "PQI降分贡献还需适用版本、分项权重、扣分曲线与缺项处理规则。")
    if intent.quality:
        _quality_findings(rows, data, assessed, notes)
        notes.append("缺测原因先对照调查计划、设备日志和原始记录。未实施要补测，已测未录入先追档。"
                     "相邻段只作排查线索，不代填本段。等级限值和评分依据未核清前不直接调级。")
        if "等级" in text or "评定" in text:
            notes.append("当年必需项未检时保留缺测标志，补测注明实际日期，不能倒填为当年实测。"
                         "已测未录时先核同年同址底稿和批次，核准后追录并重算原年度等级，保留前后版本。"
                         "缺项能否改变等级及影响幅度取决于适用公式、权重和分档边界。")
        if omitted:
            notes.append("按本轮委托口径，"+"、".join(omitted)+"不参与本次判级，缺测不阻断该项判断。专项评价仍需对应实测。")
        if "其他路段" in text:
            notes.append("当前范围外其他路段缺少逐段原件，无法把缺测原因分配到未送达记录。")
    if intent.queue or intent.intervention or "弯沉" in text:
        notes.append("分项低值和同址年变化只用于网级初筛，不代替弯沉或结构承载力实测。"
                     "有结构疑点先核层位和承载，再定功能恢复范围，避免表层处治后返工。")
        if intent.queue and any(k in text for k in ("资金","成本","造价","预算")):
            notes.append("金额按逐段净工程量乘同口径报价，核定结构、宽度及报价前不估算缺失成本。"
                         "路网贡献另核交通量、通道替代性和施工影响。")
        if intent.intervention and any(k in text for k in ("年限","寿命","规划期")):
            notes.append("两类方案的实际适用性与寿命待核。规划期是比较窗口，不等于服务寿命。"
                         "还需各方案恢复值、衰减和失效界限，才能累计窗口内有效服务年数。")
    if intent.cause:
        _diagnostic(text,rows,data,notes)
    field_checks(text,rows,data,notes)
    performance_checks(text,rows,data,notes)
    if intent.quality and "PCI" in text:
        reliability_checks(rows,data,notes)
    if any(k in text for k in ("趋势","衰减","衰变","年变化","速率","下一年度")):
        valid=sum(any(r.get(f+"年变化分") is not None for f in year_fields) for r in data)
        notes.insert(0,f"同址同口径且相邻两年可比的后期记录有{valid}条，年变化按本年减上年。"
                     + ("缺跨期可比观测，不能据单年低值作衰减速度排序。" if not valid else "跨年断点不插值。"))
    result.update(applicable=True,rows=data,summary="".join(notes),
                  evidence=dict(screened=len(data),pending_items=sum(x["结构证据"]=="待补同桩结构检测" for x in data),
                                relative_low=sum(x.get("初筛批次")==1 for x in data)),
                  warnings=["本表用于初筛与证据复核，正式工程结论仍需对应判据及项目资料。"])
    return result
