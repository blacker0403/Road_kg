"""Build comparison sheets from explicit business fields. Detection data are not proof of sign-off."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import re

from .reconcile import _PAIR
from .review_policy import VERSION_FIELDS, METRICS, enrich, policy_sections, grade_note, overlap_note, _num
from .review_boundaries import scenario_review
from .scope import _station
from .tabular import _text

_KEY = ("文件物理行号","原表行号","行号","年份","路线","管理段","地区","方向","车道","起点m","终点m")
_FIELDS = ("路面","构造物","技术等级","原表PQI等级","原表PCI等级","PQI","PCI","RQI","RDI","PBI","SRI")
_NAMES = {"签认人","编制人","复核人","审批人","经办人","签字人","责任人","安全记录签认","原审查结论","决策底稿"}


@dataclass(frozen=True)
class Check:
    name: str
    terms: tuple[str,...]
    required: tuple[str,...]
    pairs: tuple[tuple[str,str],...]
    note: str
    request: str


_CHECKS = (
    Check("通知进度",("变更通知",),("通知编号","通知状态","执行反馈状态"),(),
          "以通知编号和原行核对。仅已发且明确未反馈的事项列入催办，空白不代表未反馈。","通知台账及反馈回执可否按行关联？"),
    Check("规划长度",("规划登记长度","规划路段长度差异"),("长度m","规划登记长度m"),(("长度m","规划登记长度m"),),
          "差值按检测长度减规划登记长度。缺登记单时不把检测长度再抄作规划值。","有同段规划登记长度吗？"),
    Check("设计实测量",("设计清单工程量","实测病害工程量"),("计量项","设计工程量","设计单位","实测工程量","实测单位"),(),
          "同段同计量项且单位相容时按实测减设计。差额另查漏项、变更和重复计量，检测长度不能充当病害工程量。","能否提供分项设计量和实测量？"),
    Check("批复与变更",("原批复养护方案","批复方案和变更设计","批复方案与变更设计"),
          ("批复起点m","批复终点m","变更起点m","变更终点m","批复面积㎡","变更面积㎡"),
          (("批复起点m","变更起点m"),("批复终点m","变更终点m"),("批复面积㎡","变更面积㎡")),
          "按变更减批复核面积，另列两个区间交集及增减。检测覆盖不能代替批复或变更边界。","有批复与设计变更两版明细吗？"),
    Check("质量验收",("验收标准",),("技术等级","适用验收标准","验收阈值","检测方法","验收批次"),(),
          "按实际技术等级逐指标核对验收版本、指标限值、检测方法和批次，原表路况等级不能替代验收判定。","验收标准及限值是否齐备？"),
    Check("分项扣分",("扣分规则","重复扣分"),("病害编号","损坏类型","分项扣分明细","扣分规则版本","适用条款"),(),
          "先按病害编号、位置和分项还原每次扣分，再核计量口径及允许并计范围。只列评分不能判错套或重复扣分。","有逐项扣分底表吗？"),
    Check("损坏归类",("损坏类型的分类","损坏类型分类","损坏类型，统一归类"),("调查批次","原损坏类型","分类标准版本","类别映射依据"),(),
          "相邻单元不能替代同桩不同调查批次。先按原始病害表现和映射版本逐项对齐，工法选用依据不能代替分类表。","有损坏记录和分类表吗？"),
    Check("缺项接收",("退回补正","有条件接收"),("标段编号","交接清单","必交项依据","签认页","补正期限"),(),
          "按标段核必交项。关键指标或签认缺失且影响复核时退回补正；允许后补的非关键材料可登记期限、有条件接收，不能代作验收。","有按标段的必交项清单吗？"),
    Check("交接参数",("技术参数未同步","变更前后技术参数","交接参数差异"),
          VERSION_FIELDS,tuple(("变更前"+k,"变更后"+k) for k in METRICS),
          "相邻空间差异不是同段版本差异。逐段对齐变更前后版本、变更单及接收方签收记录，核变化是否已同步。",
          "可否提供变更前后版本及对应交接签收记录？"),
    Check("版本更正",("更正依据","更正发生","另一版调查","更正记录"),
          ("调查日期","原版编号","修订编号","修订PCI","修订原因","签认依据"),(("PCI","修订PCI"),),
          "检测值只是当前版本。用调查日期、变更单和签认环节串联版本，未能对齐前两版并列。",
          "另一版对应的调查批次、更正记录和签认依据能否提供？"),
    Check("设计比对",("工程设计资料","设计路面类型","设计资料"),
          ("路面","设计路面类型"),(("路面","设计路面类型"),),
          "有差异时先核设计版本、变更和竣工记录，再查桩号错配、分段口径或录入。单一来源不能判定哪方有误。",
          "检测记录与设计资料以哪一版为比对基准？"),
    Check("应急履约",("应急项目","应急保通项目","应急保通合同","应急调整","应急履约"),
          ("项目编号","计划起点m","计划终点m","实际起点m","实际终点m","计划内容","实际内容","计划工期","实际工期"),
          (("计划起点m","实际起点m"),("计划终点m","实际终点m"),("计划内容","实际内容"),("计划工期","实际工期")),
          "分别查计划与实绩的区间、内容和工期。差异需结合应急指令、现场签证、变更审批和验收记录审阅。",
          "对部分重叠的项目，按重叠段还是整个项目核对？"),
    Check("资金衔接",("资金留底","留底记录","留底日期"),
          ("项目编号","安排养护类型","留底养护类型","审批日期","留底日期","变更依据"),(("安排养护类型","留底养护类型"),),
          "先按项目编号核对年度安排与留底类型，再核审批日和留底日。晚留底不能倒证审批当时已有依据，另查事后变更及补录凭证。",
          "有对应的留底和审批原件、变更依据吗？"),
    Check("计价依据",("养护定额","定额标准","定额匹配"),
          ("路面","定额适用路面","定额编号","定额版本"),(("路面","定额适用路面"),),
          "定额适用范围须逐段核实。按PCI抽查可缩短工时，却可能漏掉高PCI段的类型错报。资金拆分前宜完成全量核对。",
          "本次采用全量比对还是按条件抽查？"),
    Check("履责核对",("签认责任","签认栏","缺少签认","代作","代签","代填","签认分工","缺少签认依据","签认页未附","签认页也未附"),
          ("编制人","复核人","签认人","签认日期","授权依据","安全记录签认"),(),
          "编制岗位整理证据，复核和签认权限依岗位授权表核实。缺证据先补原件，疑似代填交有权岗位重新确认，不能把整体反馈摊到每一段。",
          "疑似代填或缺签的是哪些记录，能否提供签认页及岗位授权表？"),
    Check("重复安排",("已完项目和新增","已完成养护项目","已完项目范围","新增需求清单"),
          ("已完起点m","已完终点m","新增起点m","新增终点m","已完内容","新增内容"),(("已完内容","新增内容"),),
          "按同路线、同方向和同车道取区间交集，再查时点、对象和工作内容。仅相交不能认定重复。"
          "整段已覆盖且同一工作时先核减重复项，留存原标识；外移须另有区间外需求证据，不能平移预算。",
          "是否有新增项目的实际区间、内容和实施时点？"),
    Check("等级依据",("申报养护等级","申报等级","计量报告备注"),
          ("RQI","等级映射依据","RQI对应等级","申报等级","申报单价"),(),
          "附表逐行列示，备注只写差异范围和未核事项。缺RQI或映射规则时不能由PCI代判等级，也不能判定是否高报单价。",
          "能否提供本期等级映射和申报明细？"),
    Check("利益方异议",("利益方异议","异议焦点","异议处理","各方意见"),
          ("方案编号","利益方","异议焦点","支持依据","反对依据","待核证据","处理结论"),(),
          "按同一方案和同一可行集合登记各方意见。支持与反对理由分别落到资金、技术、施工窗口或风险证据，缺原件只列待核，不把排序结果代作利益方意见。",
          "请提供各方意见记录、方案编号和待核证据，以便逐项销项？"),
    Check("分项归属",("分项归属","资金归口科目","重复列支"),
          ("病害编号","病害类型","部位","维修工作内容","科目依据"),(),
          "按唯一病害编号和维修对象建立主项及关联项。路基与路面交界须复核病因和工程量，未分清前暂不重复计列。",
          "跨分项病害按主要维修对象还是实际工程量拆分归口？"),
)

_DECISION_FIELDS = ("原审查结论","决策底稿")
BUSINESS_FIELDS = frozenset(k for c in _CHECKS for k in c.required).union(_DECISION_FIELDS)


_WORK = {
    "通知进度":("通知台账、发送记录和接收回执","按唯一通知关联执行进度及反馈时点"),
    "规划长度":("检测表与规划登记单","按同段、同方向、同车道和同一单位核算差值"),
    "设计实测量":("分项设计清单、现场病害实测及变更记录","核清单项、计量单位和净量"),
    "批复与变更":("原批复、变更图纸及面积清单","核起终点、交集、面积及增减依据"),
    "质量验收":("验收标准及项目质量检验记录","按技术等级和指标值核实限值，不以路况等级判定合格"),
    "分项扣分":("病害原始调查表、分项扣分表和适用细则","同一病害按位置、类型、分项逐笔查重"),
    "损坏归类":("分批次调查表、分类标准及版本映射","核原始类别、位置和新旧编码"),
    "缺项接收":("标段移交目录、签认页和补正要求","缺项逐笔登记，不以覆盖行数代替标段清单"),
    "交接参数":("变更前后参数表、变更单和交接签收记录","逐项比对同段两个版本，版本差按后减前计算"),
    "版本更正":("原始调查表、修订表、变更单及签认页","按调查批次比对前后数值，追溯更正原因、日期和确认岗位"),
    "设计比对":("设计图纸、批准变更、竣工图、检测原表","核对生效版本和桩号，区分设计变更、空间错配与录入差错"),
    "应急履约":("原年度计划、应急指令、现场签证、结算及验收明细","逐项对照区间、工作内容和工期，另查偏离事由与批准链"),
    "资金衔接":("年度安排审批件、资金留底台账、变更及补录凭证","以项目编号核实类型与审批先后，追索更正记录"),
    "计价依据":("检测原表、路面结构档案、当期定额原册及适用说明","逐段核对路面、定额版本、编号及适用范围"),
    "履责核对":("现场复核签认页、安全记录原件、岗位授权表、审查意见与决策底稿","缺项补证，查编制、复核、签认及安全记录责任岗位"),
    "重复安排":("已完项目竣工图和验收清单、新增需求原表","同路线方向车道求交，复核时间、工作内容和工程量，保留两侧编号"),
    "等级依据":("RQI检测原表、当期等级映射、清单申报及单价明细","核对等级映射与单价，缺RQI时单列缺测，不以PCI代判"),
    "利益方异议":("方案比选记录、会议纪要、资金批复和技术核验材料","按方案编号登记各方理由与待核证据，逐项销项"),
    "分项归属":("病害调查原表、分项工程量清单、项目科目办法原件","按病害编号、维修对象及工程量核对主项和关联项"),
}


def _scope(question, followups):
    """Resolve the chosen method from its description, never from a fixed option code."""
    options = {}
    parts = re.split(r"方案([甲乙丙丁A-Z])",question)
    for code,description in zip(parts[1::2],parts[2::2]):
        options[code] = description.split("。")[0]
    for turn in reversed([question,*followups]):
        method = turn
        selected = re.search(r"(?:选定|选择|选|采用)方案([甲乙丙丁A-Z])",turn)
        if selected:
            method = options.get(selected[1],"")+" "+turn[selected.end():]
        elif "方案" in turn or "还是" in turn or "未定" in turn:
            continue
        if re.search(r"全量|全部.{0,14}(?:比对|核查|核对)",method):
            return "all",None
        if "抽查" in method or "深度比对" in method:
            rule = re.search(r"(PCI|PQI|RQI|RDI|PBI|SRI)\s*(低于|小于|不高于|不超过|<=|<)\s*(\d+(?:\.\d+)?)",method)
            return "sample",rule.groups() if rule else None
    return "unspecified",None


def _depth(row,scope,rule):
    if scope=="all":
        return "完整比对"
    if scope!="sample":
        return "未指定，逐行预核"
    if rule:
        metric,op,cut = rule
        try:
            value = float(row.get(metric))
            if 0<=value<=100 and 0<=float(cut)<=100:
                hit = value<float(cut) or (op in {"不高于","不超过","<="} and value==float(cut))
                return "抽中深核" if hit else "仅核字段完整性"
        except (TypeError,ValueError):
            pass
    return "抽样条件待核"


def _allocation(text):
    entries = defaultdict(set)
    for clause in re.split(r"[，,。；;\n]",text):
        match = re.search(r"(PCI|PQI|RQI|RDI|PBI|SRI)(?:指标)?(?:纳入|归入|归|计入)(路基|路面)科目",clause)
        if match and not any(x in clause for x in ("是否","假设","如果","？","?","不应","不得","不能","还是","不再")):
            entries[match[1]].add(match[2])
    return ({k:next(iter(v)) for k,v in entries.items() if len(v)==1},
            [k for k,v in entries.items() if len(v)>1])


def _supplement(text, requested):
    """Read narrow, row-keyed Markdown tables only. Arbitrary prose never supplies a field."""
    index=defaultdict(list)
    header=None
    for n,line in enumerate(text.splitlines(),1):
        if "|" not in line:
            header=None
            continue
        cells=[s.strip() for s in line.strip().strip("|").split("|")]
        if "行号" in cells:
            header=cells if set(cells)&set(requested) and len(set(cells))==len(cells) else None
        elif header and len(cells)==len(header):
            r=dict(zip(header,cells))
            if _text(r["行号"]) and not re.fullmatch(r"[-: ]+",r["行号"]):
                index[r["行号"]].append((n,r))
    return index


def _match(a,b):
    try:
        return float(a)==float(b)
    except (ValueError,TypeError):
        return _text(a)==_text(b)


def _new_intervals(followups,rows):
    known={(r.get("起点m"),r.get("终点m")) for r in rows}
    for m in followups:
        if not re.search("加进|新增|扩至|加入|纳入|增补|也有一笔",m):
            continue
        pairs=list(_PAIR.finditer(m))
        if len(pairs)!=1:
            continue
        lo,hi=(_station(x,None) for x in pairs[0].groups())
        if (lo,hi) in known or lo>=hi:
            continue
        known.add((lo,hi))
        add={"起点m":lo,"终点m":hi,"来源":"用户补充，未与检测表配对"}
        for f in ("PQI","PCI","RQI","RDI","PBI","SRI"):
            matched=re.search(f+r"(?:为|是|值为)?\s*(\d{1,3}(?:\.\d+)?)(?!\d)",m)
            if matched and float(matched[1])<=100:
                add[f]=float(matched[1])
        for metric,grade in re.findall(r"原表(PQI|PCI)等级(?:标注为|标的是|为|是)(优|良|中|次|差)",m):
            add["原表"+metric+"等级"]=grade
        if st:=re.search(r"构造物(?:为|是)\s*(隧道|桥梁|路基|涵洞)",m):
            add["构造物"]=st[1]
        yield add


def _assess(check,record,fields,decision):
    missing=[k for k in fields if _text(fields[k]) in {"","未知","待核","待查","未确认"}]
    if check.name=="交接参数":
        unused={prefix+m for m in METRICS if m not in record and not any(
            _text(fields.get(p+m)) for p in ("变更前","变更后")) for prefix in ("变更前","变更后")}
        missing=[k for k in missing if k not in unused]
        for x,y in check.pairs:
            for k in (x,y):
                if k not in missing and k not in unused:
                    val=_num(fields[k])
                    if val is None or not 0<=val<=100:
                        missing.append(k)
        if len(unused)==len(check.pairs)*2:
            missing.append("需核对的指标")
    diffs=[]
    if check.name=="版本更正" and _text(fields.get("原版编号")) and _text(fields["原版编号"])==_text(fields.get("修订编号")):
        decision=decision or "原版与修订版编号相同，关联待核"
    pairs=check.pairs
    if decision or record.get("比对基准")=="重叠区间":
        pairs=()
    if check.name=="交接参数":
        before,after=(_text(fields[k]) for k in ("变更前版本","变更后版本"))
        if not before or not after or before==after:
            decision=decision or "变更前后版本未区分"
            pairs=()
    for x,y in pairs:
        if check.name=="交接参数" and any(_num(fields[k]) is None for k in (x,y)):
            continue
        if x.endswith("m") and any(_num(fields[k]) is None for k in (x,y)):
            continue
        if x not in missing and y not in missing and not _match(fields[x],fields[y]):
            diffs.append(x+"与"+y)
    notes=[]
    if check.name=="资金衔接" and not {"留底日期","审批日期"}&set(missing):
        try:
            diff=(datetime.fromisoformat(str(fields["留底日期"])).date()-datetime.fromisoformat(str(fields["审批日期"])).date()).days
            record.update({"留底相对审批天数":diff,"时序":"晚于审批" if diff>0 else "同日" if not diff else "早于审批"})
            if diff>0:
                notes.append("留底晚于审批")
        except ValueError:
            notes.append("日期格式待核")
    if check.name=="履责核对" and _text(fields.get("签认人")) and _text(fields["签认人"])==_text(fields.get("编制人")):
        notes.append("编制与签认同名，核对授权")
    if check.name in ("应急履约","重复安排") and any(k.endswith("m") and _num(v) is None for k,v in fields.items()):
        notes.append("桩号待核")
    if diffs:
        notes.append("差异待复核")
        record["差异项"]="、".join(diffs)
    if missing:
        notes.append("待补证据")
    if decision:
        record["比较结论"]="关联未核定，不能判定差异"
    elif "桩号待核" in notes and not diffs:
        record["比较结论"]="缺有效桩号，不能判定空间差异"
    elif diffs:
        record["比较结论"]="已见字段差异，原因待核"
    elif any(k in missing for pair in check.pairs for k in pair):
        record["比较结论"]="对照字段未见，不能判定差异"
    elif check.pairs:
        record["比较结论"]="已见对照字段一致"
    else:
        record["比较结论"]="待核依据，不作差异认定"
    record["待补字段"]="、".join(missing) or "无"
    record["核对状态"]=decision or "，".join(notes) or ("字段相同" if check.pairs else "字段齐备，权限待核")


def _reported_signatures(text):
    """Commission-wide exceptions must never be repeated once per measurement."""
    from .scenario_checks import _count
    blanks=set()
    roster=False
    for clause in re.split(r"[。；;，,\n]",text):
        if any(t in clause for t in ("是否","待查","未发现","如果","假设","？","?")):
            continue
        found=re.search(r"(?:有|出现|发现|共)([一二两三四五六七八九十]|\d{1,3})[处个项]签认栏(?:均|为)?空白",clause)
        if found:
            blanks.add(_count(found[1]))
        if "开放通行" in clause and "签字人" in clause and "不在" in clause and "编制表" in clause:
            roster=True
    count=next(iter(blanks)) if len(blanks)==1 else 0
    if count>100:
        return []
    items=[]
    def add(kind,role,originals,action):
        items.append(dict(核查事项="签认异常登记",事项序号=len(items)+1,来源="用户陈述，原件待核",异常类型=kind,
                          核对状态="待核原件及授权",建议复核岗位=role,应核原件=originals,待补字段=originals,
                          核查工作=action,对应范围="委托整体，未指向具体检测行"))
    for _ in range(count):
        add("签认栏空白","资料经办核页码，原责任岗核履职记录","签认页、栏名、责任分工和在任授权",
            "定位原栏后由当时有权责任岗核实，缺授权或无法追认时交主管复核，不代签或倒签")
    if roster:
        add("开放通行签字人与编制表不符","通行管理责任岗和授权管理岗","开放通行记录、岗位编制表及临时授权或委托书",
            "核签字当日岗位和授权范围。编制表之外不直接判越权，授权不明交有权岗位重新确认")
    return items


def review_sources(question,rows,*,followups=(),instructions=""):
    out=dict(applicable=False,complete=False,summary="",rows=[],evidence={},warnings=[])
    text="\n".join([question,*followups])
    checks=[c for c in _CHECKS if any(term in text for term in c.terms)]
    policy,statements=policy_sections(text,instructions)
    reported=_reported_signatures(text)
    if reported:
        policy.extend(reported)
        statements.append(f"用户陈述的签认异常单列{len(reported)}项，仅作追查序号，不能按检测行分摊或据此指名补签。")
    spatial,notes=scenario_review(text,rows,instructions)
    policy.extend(spatial)
    statements.extend(notes)
    if not rows:
        checks=[]
    if not checks and not policy:
        return out
    out["rows"].extend(policy)
    out["applicable"]=True
    counts=Counter(_text(r.get("行号"))for r in rows)
    extra=list(_new_intervals(followups,rows))
    scope,rule = _scope(question,followups) if any(c.name=="计价依据" for c in checks) else ("unspecified",None)
    allocation,conflicts = _allocation(text) if any(c.name=="分项归属" for c in checks) else ({},[])
    if scope=="all":
        statements.append(f"已采纳用户全量核查要求，摘录{len(rows)}条均列入完整比对范围，实际结论以定额原件为据。")
    elif scope=="sample":
        statements.append("按用户指定条件抽查，"+("".join(rule)+"的记录深核，其余只查字段完整性。" if rule else "抽样条件待补，暂不划定样本。"))
    if allocation:
        statements.append("按用户提供的项目口径，"+"、".join(k+"归"+v+"科目" for k,v in allocation.items())+"，单列核对，不跨科目重复列支。尚须核对办法原件及对应病害、工程量。")
    if conflicts:
        statements.append("、".join(conflicts)+"科目意见冲突，暂不归口。")
    for c in checks:
        if c.name=="批复与变更":
            absent=[d for d in ("上行","下行") if d in text and not any(r.get("方向")==d for r in rows)]
            if absent:
                statements.append("、".join(absent)+"未见对应检测记录，缺件另列，不据另一方向推算。")
        if c.name=="重复安排":
            statements.append(overlap_note(text,rows))
        if c.name=="等级依据":
            statements.append(grade_note(text,rows,out["evidence"]))
        basis=None
        for turn in [question,*followups]:
            if any(k in turn for k in ("还是","未定","未确定","尚未","没定","是否")):
                continue
            if c.name=="设计比对":
                if "以工程设计" in turn or "以设计资料" in turn:
                    basis="设计资料"
                elif "以检测记录" in turn:
                    basis="检测记录"
            if c.name=="应急履约":
                if "按项目整体" in turn or "按整个项目" in turn:
                    basis="项目整体"
                elif "按重叠" in turn:
                    basis="重叠区间"
        required=c.required
        if c.name=="履责核对" and any(k in text for k in ("代作","决定","审查结论")):
            required+=_DECISION_FIELDS
        index=_supplement(instructions,required)
        valid=0
        for row in [*rows,*extra]:
            record={"核查事项":c.name,"来源":row.get("来源","检测表"),**{k:row[k] for k in (*_KEY,*_FIELDS) if k in row}}
            # A comparison may also depend on an original measurement, which
            # must come from this row, never from the revision document.
            fields={k:row.get(k) for k in required}
            for pair in c.pairs:
                for k in pair:
                    fields.setdefault(k,row.get(k))
            label=_text(row.get("行号"))
            refs=index.get(label,[])
            issue=""
            if len(refs)>1 or refs and counts[label]!=1:
                issue="同键多条，不能自动配对"
            elif refs:
                line,doc=refs[0]
                compare=(*_KEY,"项目编号",*fields)
                if any(_text(row.get(k)) and _text(doc.get(k)) and
                       (_text(row[k]) != _text(doc[k]) if k in {"路线","管理段","地区","方向","车道","项目编号","病害编号","原版编号","修订编号","定额编号"}
                        else not _match(row[k],doc[k])) for k in compare):
                    issue="关联键或核对字段冲突，保留原值"
                else:
                    record["随件合并行号"]=line
                    fields.update({k:doc[k] for k in required if k not in (*_FIELDS,"长度m") and _text(doc.get(k))})
            for k,v in fields.items():
                if k in _NAMES:
                    record[k+"登记"]="有" if _text(v) else "未见"
                elif _text(v):
                    record[k]=v
            record["应核原件"],record["核查工作"]=_WORK[c.name]
            if basis:
                record["比对基准"]=basis
                record["用户口径来源"]="用户指定比对基准，原件另核"
            if c.name=="履责核对" and _text(fields.get("签认人")) and _text(fields.get("签认人"))==_text(fields.get("编制人")):
                record["核查工作"]="核对同名人员与岗位授权，交有权岗位重新确认"
            if c.name=="分项归属":
                record["列支控制"]="病害编号与维修对象唯一对应，同一工程量仅列一次"
                if allocation:
                    record["用户口径来源"]="用户陈述，项目办法原件待核"
                    record["项目归口"]="、".join(k+"归"+v+"科目"+("（指标未见）" if not _text(row.get(k)) else "") for k,v in allocation.items())
            depth=_depth(row,scope,rule) if c.name=="计价依据" else None
            if depth:
                record["核查范围"]=depth
                if scope!="unspecified":
                    record["用户口径来源"]="用户指定核查范围"
            if depth in {"仅核字段完整性","抽样条件待核"}:
                record["核查工作"]=depth
                record["待补字段"]="、".join(k for k,v in fields.items() if not _text(v)) or "无"
                record["核对状态"]=issue or depth
                record["比较结论"]="未作深度比对"
            else:
                _assess(c,record,fields,issue)
                enrich(c.name,record,fields,allocation,issue)
                valid+=record["核对状态"]=="字段相同"
            out["rows"].append(record)
        if basis:
            statements.append(f"按用户指定的{basis}比对，未见原件的记录不作更正或偏离认定。")
        group=[r for r in out["rows"] if r["核查事项"]==c.name]
        differences=sum(bool(r.get("差异项")) for r in group)
        if c.name=="通知进度":
            statuses=Counter(r["待催反馈"] for r in group)
            statements.append(f"已发未反馈{statuses['是']}条，通知与反馈关系待核{statuses['待核']}条。")
        gaps=sum(r["待补字段"]!="无" for r in group)
        statements.append(f"{c.name}共{len(group)}条，{valid}条已核对字段一致，{differences}条可见差异，{gaps}条缺字段。"+c.note)
    if extra and checks:
        statements.append(f"{len(extra)}条补充区间单列，未混入原表统计。")
    out["summary"]="".join(statements)
    out["complete"]=all(r["核对状态"]=="字段相同"for r in out["rows"])
    out["evidence"]={**out["evidence"],"review_scope":scope,"scope_selected":scope!="unspecified","allocation_rules":allocation,
                     "sample_items":sum(r.get("核查范围")=="抽中深核" for r in out["rows"]),
                     "difference_items":sum(bool(r.get("差异项")) for r in out["rows"]),
                     "missing_items":sum(r["待补字段"]!="无" for r in out["rows"]),
                     "checks":list(dict.fromkeys(r["核查事项"] for r in out["rows"])),"supplemental":len(extra),
                     "review_items":len(out["rows"]),"pending_items":sum(r["核对状态"]!="字段相同"for r in out["rows"])}
    if not out["complete"]:
        out["warnings"].append("检测资料不能替代审批、签认、设计或结算原件。各项缺口和来源见核对底稿。")
    return out
