"""Conditional traffic plans. Only user turns and reviewed worksheet values supply amounts."""
from __future__ import annotations

import re
from graphlib import CycleError, TopologicalSorter

from .scenario_checks import _result
from . import work_packages
from .worksite_limits import contraflow, cumulative_impact, lane_limits, survey_wait
from .worksheet import _fmt, _num, _replay


_TRAFFIC = re.compile("保通|交通组织|施工组织|通行保障|通行影响|通行能力|应急通行|单侧通行|分段通行|封道|车道封闭|封闭(?:左|右|内侧|外侧)?车道|封闭施工|半幅封闭|错峰|占道|导改")
_SCHEDULE = re.compile("插排|工序调度|工序组合|分期施工|分期实施|分期养护|连续施工|分批实施|合并施工")
_BORROW = r"(?:借(?:用|道)?对向(?:车道|行车道)?|借道)"
_HALF = r"(?:分段)?半幅(?:封闭|施工|通行)?"
_NUMBER = r"(\d{1,12}(?:\.\d{1,8})?)"
_MOD = r"(?:假设|约|为|是|可保|改为|改成|更正为|调整为|[:：=])*"


def _value(text, label, unit):
    pattern = re.compile(f"(?:{label}){_MOD}{_NUMBER}{unit}")
    for turn in reversed(text.splitlines()):
        hits = pattern.findall(turn)
        if hits:
            return _num(hits[-1]) if len(set(hits)) == 1 or re.search("改为|改成|调整为|更正为", turn) else None
    return None


def _by_mode(text):
    parts = {"借道": [], "半幅": []}
    for turn in text.splitlines():
        active = None
        for chunk in re.split(r"([。；;]|"+_BORROW+"|"+_HALF+")", turn):
            if chunk in {"。","；",";"}:
                active = None
            elif re.fullmatch(_BORROW, chunk):
                active = "借道"
            elif re.fullmatch(_HALF, chunk):
                active = "半幅"
            elif active and chunk:
                parts[active].append(chunk)
    return {k: "\n".join(v) for k,v in parts.items()}


def _detour(text, out, notes):
    values = _by_mode(text)
    for mode, policy in (("借道","本幅作业面完整，需核中央开口、隔离设施和对向双向分流余量"),
                         ("半幅","分段换边，复核瓶颈净宽、队列回溢和重复转换时间")):
        body = values[mode]
        out.append(dict(核查项="组织方案", 来源="委托假设", 方案=mode,
                        费用万元=_value(body,"费用|投入|成本|造价",r"万元(?![/／每])"),
                        工期天=_value(body,"工期|耗时|用时","天"), 通行条件=policy))
    a,b = out[-2:]
    for key,unit,more,less in (("费用万元","万元","多","少"),("工期天","天","长","短")):
        u,v = a[key],b[key]
        if None not in (u,v):
            delta = u-v
            notes.append(f"借道{_fmt(u)}{unit}，半幅{_fmt(v)}{unit}，借道"+
                         (f"{more if delta>0 else less}{_fmt(abs(delta))}{unit}。" if delta else "与半幅相同。"))
            if delta:
                goal = "费用" if unit=="万元" else "工期"
                notes.append(f"{goal}优先时先核{'借道' if delta<0 else '半幅'}。")
    flow = _value(text,"日交通量|日均流量","辆")
    if flow is not None:
        notes.append(f"日交通量{_fmt(flow)}辆，需分方向高峰小时需求与各方案剩余容量才能判定保通。")
    notes.append("借道会挤占对向容量，若开口、隔离或对向余量不足，转核半幅换边和分流。")


def _segments(rows, out, disposition):
    previous = {}
    for r in rows:
        group = tuple(r.get(k) for k in ("管理段","路线","方向","车道","年份","项目ID","地区"))
        join = "本组起点"
        try:
            a,b = (_num(r.get(k)) for k in ("起点m","终点m"))
            if b<=a:
                raise ValueError
            if group in previous:
                diff = a-previous[group]
                join = "相接，核工序和窗口" if not diff else f"空档{_fmt(diff)}米，拆开" if diff>0 else "倒序或重叠，先复核"
            previous[group] = b
        except ValueError:
            previous.pop(group,None)
            join = "桩号待核，暂分列"
        fields = {k:r.get(k) for k in ("行号","管理段","路线","年份","方向","车道","起点m","终点m","构造物")}
        check = "桥面净宽、护栏及救援入口" if "桥" in str(r.get("构造物")) else "作业净宽、沿线出入口与绕行节点"
        out.append(dict(核查项="逐段核验", **fields, 衔接=join, 暂拟安排=disposition, 现场核对=check))


def _impact(work):
    if "夜间" in work:
        return "若夜间流量低可减扰，核照明许可、视距及撤场时间"
    if "限速" in work:
        return "限速减容，核排队长度和人员隔离"
    if "低替代" in work:
        return "按应急通道拆分，须先定位边界并保持出入口"
    if re.search("半幅|单侧",work):
        return "保留单侧，核交替放行、排队及急救净宽"
    if "短时" in work:
        return "间歇中断，须有可用绕行或应急快速撤场安排"
    if re.search("封道|封闭|连续作业",work):
        return "连续占用风险较高，先核替代通道和最长封闭窗口"
    if re.search("分期|分两期|拆分|逐段",work):
        return "可逐段恢复，需重复布撤并复核各期接缝"
    return "核占道范围、分流容量与应急恢复时间"


def _options(sheet, out, notes):
    options = [r for r in sheet.get("rows",[]) if r.get("组合") and r.get("工作")]
    for r in options:
        data = {k:r.get(k) for k in ("组合","工作","核验","资源","资源单位","效果","效果单位","负担","负担单位","未覆盖米")}
        out.append(dict(核查项="候选通行影响", 来源="核算工作单", **data, 条件判断=_impact(r["工作"])))
    valid = [r for r in options if r.get("核验")=="资源可行"]
    if options:
        notes.append("满足工作单量化约束的候选为"+("、".join(r["组合"] for r in valid) or "无")+"。")
        for marker,reason in (("低替代","先保留应急出口并拆分作业"),("半幅通行","应急优先且净宽足够时先核单侧通行"),
                              ("夜间","低流量且照明获准时先核夜间分段"),("分两期全长","全长需求下先核逐年资金和分界")):
            names = [r["组合"] for r in valid if marker in r["工作"]]
            if names:
                notes.append(reason+"，对应"+"、".join(names)+"。")
        covered = [r["组合"] for r in valid if r.get("未覆盖米")==0 and r.get("摘录范围米")
                   and r.get("假设工作量米")==r["摘录范围米"]]
        if covered:
            notes.append("若一次补齐，名义工作量等于摘录范围的有"+"、".join(covered)+"，须确认无重叠且窗口足够。")
        if any(r.get("负担单位")=="人时" for r in options):
            notes.append("人时只计劳力。要求全覆盖时先核逐段工作量，允许分批时再核夜间低流量窗口和照明。")
        if not sheet.get("complete"):
            notes.append("工作单仍有待核项，候选仅作条件对照。")
    return bool(options)


def _segment_impacts(sheet, out, notes):
    """Conditional classes, never assignments inferred from nominal metres or a citation."""
    candidates = [r for r in sheet.get("rows", ()) if r.get("组合") and r.get("核验")=="资源可行"
                  and r.get("通行影响初筛") and "+" not in r["组合"]]
    segments = [r for r in out if r["核查项"]=="逐段核验"]
    if not candidates or not segments:
        return
    classes = []
    for option in candidates:
        label = option["通行影响初筛"].split("，")[0]
        if label not in ("高","中","低"):
            label = "待核（" + label + "）"
        classes.append(option["组合"] + label)
    for segment in segments:
        segment.update(通行影响分级="、".join(classes), 覆盖依据="各方式若用于该段的条件初筛，未分派实际作业位置")
    notes.append(f"按占道方式逐段列出{len(segments)}条条件分级。实际延误须结合现场流量、剩余容量及持续时间核算。"
                 "方案工作量和引用行不能证明作业落点。")


def _windows(text, out, notes):
    half = "半幅" if "半幅" in text else ""
    event = "活动" if "活动" in text else "高峰"
    for name,days,cost,impact in [
        ("连续"+half+"作业","连续占道，布撤次数少","集中设置导改标志、隔离及临时通道，维持时间长",
         f"{event}期间持续减容，需提前分流并核备用通道"),
        ("错峰分段"+half+"作业","短窗轮换，重复布撤可能拉长总工期","分段复用设施，增加搬迁、巡查及恢复投入",
         f"{event}前撤场恢复，窗口不足时缩短作业段或延期")]:
        out.append(dict(核查项="组织方案", 来源="条件推演", 方案=name, 占道天数依据=days,
                        导改投入=cost, 通行影响=impact))
    notes.append(f"优先核错峰分段，在{event}前预留养生、撤场和复查时间。若工序不能中断且分流容量足，再选连续作业。"
                 "占道天数按工程量、班产和净窗口核算，导改费按设施租期、布撤次数及单价计。")


def _batch(text,out,notes):
    saving = _value(text,r"(?:节省|节约|减少|省下)(?:一次)?(?:mobilization|进退场|进场|调遣)?(?:费用|费|成本)?","万元")
    extra = _value(text,r"连续封闭(?:时间|时长)?(?:增加|延长)","天")
    gap = _value(text,r"(?:每批|分批|批间|批次)?间隔","天")
    out.append(dict(核查项="组织方案",方案="同工序合并",来源="委托假设",节省万元=saving,连续封闭增加天=extra,
                    条件="相接、工法一致且封闭时长在许可窗口内"))
    out.append(dict(核查项="组织方案",方案="分批恢复",来源="委托假设",批间隔天=gap,
                    条件="短窗可用，核重复布撤、接缝和养生"))
    for label,value,unit in (("合并节省",saving,"万元"),("连续封闭增加",extra,"天"),("分批间隔",gap,"天")):
        if value is not None:
            notes.append(f"{label}{_fmt(value)}{unit}。")
    notes.append("建议断点处分批，组内仅合并同工序且窗口足够的相接单元。批间等待按（批数−1）×间隔计，不能直接当作封道时长。")


def _interfaces(text, out, notes):
    """Conditional work packages, with no assumed duration or permission to occupy a lane."""
    bridge = re.search("伸缩缝|桥梁(?:维修|施工|加固|养护|作业)|先桥后路|先路后桥", text) and re.search("路面|加铺|铺筑|先路|后路", text)
    jobs = work_packages.packages(text)
    trades = r"护栏|交安设施|安全设施|交安|排水|标线|照明|加铺|铺筑|绿化|路面(?:补测|复测|检测|调查)?"
    action = r"(?:更换|维修|安装|施工|修复|养护|工程|作业)?"
    edge = re.compile(rf"({trades}){action}(先于|早于|晚于|后于|→)(?:路面)?({trades})")
    ordered = re.compile(rf"先(?:做|施工|更换|安装)?({trades}){action}[，,]?(?:再|后)(?:做|施工|更换|安装)?(?:路面)?({trades})")
    relative = re.compile(rf"({trades}){action}(?:必须|需|须|要|得)?在(?:路面)?({trades}){action}(前|后)完成")
    dependencies = {}
    for turn in text.splitlines():
        current = {}
        for clause in re.split(r"[。；;]|[，,](?!再|后)", turn):
            if "前置关系已撤回" in clause:
                dependencies.clear()
                current.clear()
                clause = clause.rsplit("前置关系已撤回", 1)[1]
            if any(word in clause for word in ("是否", "能否", "还是", "未确定", "？", "?")):
                continue
            links = [(b,a) if op in ("晚于","后于") else (a,b) for a,op,b in edge.findall(clause)]
            links.extend(ordered.findall(clause))
            links.extend((a,b) if pos=="前" else (b,a) for a,b,pos in relative.findall(clause))
            for before,after in links:
                pair = frozenset((before,after))
                if len(pair) == 2:
                    current.setdefault(pair, set()).add((before,after))
        dependencies.update(current)
    for links in dependencies.values():
        if len(links)>1:
            out.append(dict(核查项="依赖冲突",前置关系="、".join("→".join(link) for link in sorted(links)),核验="相互前置"))
            notes.append("同轮出现相互前置的工序，先确认有效顺序，暂不排期。")
            return True
    edges = [next(iter(links)) for links in dependencies.values()]
    joint = bool(jobs or edges or (re.search("交安|安全设施|护栏|排水|标线|照明",text)
                  and re.search("路面|加铺|铺筑",text) and re.search("合并|共用|分开|协同|同步|工序|时序",text)))
    if joint:
        relation = "、".join("→".join(edge) for edge in edges) or "未指定"
        graph=TopologicalSorter()
        for before,after in edges:
            graph.add(after,before)
        try:
            graph.prepare()
            if jobs:
                work_packages.compare(jobs,edges,out,notes)
        except CycleError:
            out.append(dict(核查项="依赖冲突",前置关系=relation,核验="循环待解"))
            notes.append("前置关系存在循环，先更正依赖，再比较工序排期。")
            return True
        handoff = "核前序验收、作业面移交、设备净空和成品保护，未移交不转序"
        if "护栏" in text:
            handoff += "，复核护栏基础、临时防护与铺后标高"
        for plan, condition, impact in (
            ("共用窗口","位置相交、作业面相容且共同窗口覆盖关键路径，保留应急通道",
             "减少重复导改，按依赖串行移交，共享机械不得重复占用，连续减容可能跨高峰"),
            ("分开实施","范围错开、作业冲突或不能共用防护时分别留窗",
             "分次恢复通行，重复布撤、二次进场和再封闭增加累计干扰")):
            out.append(dict(核查项="协同施工", 方案=plan, 来源="委托关系与条件分析", 前置关系=relation,
                            移交核对=handoff, 适用条件=condition, 干扰来源=impact))
        notes.append(f"前置关系{relation}。{handoff}。共用窗口按依赖链核作业、移交和布撤时间，"
                     "仅独立作业面及班组可并行。按方向车道核位置交集，分流或应急条件未核先分开安排。")
    if bridge and any(k in text for k in ("工序","先后","时序","先桥","先路","资源调配")):
        plans=[("先桥后路","先核伸缩缝及桥头标高，移交后衔接面层","后续碾压须保护缝体和锚固区",
                "桥梁作业及养生后转铺筑，串行时间较长","先保桥头通行，移交后转换导改"),
               ("先路后桥","缝口位置已定，可预留接口和临时过渡","二次切割、标高错接及已铺面层返工",
                "路面可先用窗口，另计接口恢复与复验","二次进场及桥头局部再封闭"),
               ("分段搭接","分离作业面，独立班组、设备和应急通道可用","交叉运输污染、界面漏验",
                "按最长依赖链加移交间隔，不能把共用设备并行计算","同向工作面不得挤占同一保通空间")]
        notes.append("标高或锚固约束强时，先核桥梁接口再排路面班组。若桥梁材料未到，可先做接口外的独立段。"
                     "冲突窗口内把共享机械和防护班组一次只配给一个作业面，另验应急通道。")
    elif "工序" in text and any(k in text for k in ("成品","已修","多病害","病害层位")):
        plans=[("分层衔接","同址不同层位先查成因、深度和排水","深层处治后复核承载与接缝，避免再开挖表面",
                "调查、深层处治、复验和面层恢复顺序相加","一次连续占道，先检验可用窗口"),
               ("分区流水","病害范围可分离，首区具备独立恢复条件","分区封护，材料运输绕开已修部位",
                "各区按转序条件衔接，重复布撤另计","缩短单区占用，增加交通转换及接缝复核")]
        notes.append("同址上下层病害优先排查深层成因，分区独立时比较流水作业。未核病害层位和净窗口前保留两案。")
    else:
        return joint
    for name,basis,risk,time,traffic in plans:
        out.append(dict(核查项="接口时序",来源="条件分析",方案=name,前置条件=basis,成品风险=risk,
                        工期依据=time,占道依据=traffic,工期天=None))
    return True


def analyze_operations(original, rows, *, followups=(), instructions="", worksheet=None):
    changes = [re.sub(r"(?:撤销|取消|撤回)(?:全部)?前置关系(?=[。；，,;]|$)", "前置关系已撤回", t)
               for t in followups or ()]
    text = re.sub(r"[ \t　]","",_replay(original,changes))
    out,notes,warnings = [],[],[]
    sheet = worksheet or {}
    impact=cumulative_impact(text,out,notes)
    if impact:
        survey_wait(text,rows,out,notes)
        warnings.append("累计影响为委托假设，尚需核各方案交通组织和现场净空。")
    if "关键路径" in text and "中断" in text:
        days = _value(text,"恢复|恢复时间|恢复时长","天")
        out.append(dict(核查项="依赖传递",来源="委托假设",恢复天数=days,直接影响="仅限方向和桩号相交且依赖通行的前置作业",
                        后续节点="取全部前置最晚完成日与计划开工日较晚者，再加剩余工期"))
        notes.append((f"恢复按{_fmt(days)}天推演。" if days is not None else "")+
                     "若绕行可替代或阻滞未超过总时差，完工日可不变。否则沿依赖链重排，超出总时差部分可能推迟完工。")
        warnings.append("待核中断起日、方向桩号、绕行能力、节点计划日、前置关系和剩余工期。")
    elif "插排" in text or ("工序" in text and "顺延" in text):
        out.extend([dict(核查项="工序依赖",方案="插排",代价="增加调度和二次进场",条件="只前移材料和前置工序均独立的工作，到货验收后再接续"),
                    dict(核查项="工序依赖",方案="整体顺延",代价="窝工及后续窗口损失",条件="无独立工作面或调度成本超过可免窝工费")])
        notes.append("先核独立工序能覆盖的等待天数，仅按可避免的窝工费与调度费比较。共用延迟材料的相邻段一并核排，不能相互替补。")
        for r in sheet.get("rows",[]):
            if "顺延减调度万元" in r:
                out.append(dict(核查项="调度费用",来源="核算工作单",**{k:r.get(k) for k in (
                    "延迟天数","计费月天数","计费依据","调度万元","顺延试算万元","顺延减调度万元","顺延范围米")}))
        _segments(rows,out,"核对材料批次、独立工作面和前置移交日")
        warnings.append("须核班组占用、到货验收日、后续节点时差与计费范围。")
    elif _interfaces(text,out,notes):
        _options(sheet,out,notes)
        lane_limits(text,out,notes)
        _segments(rows,out,"核交叉范围、移交条件与成品保护边界")
        warnings.append("需病害逐项定位、作业量、班产、养生与复核时间、应急及分流条件，不能据此确定封闭时长。")
    elif _TRAFFIC.search(text) or _SCHEDULE.search(text) or (re.search(_BORROW,text) and "半幅" in text):
        quantified = lane_limits(text,out,notes)
        options = _options(sheet,out,notes)
        orders = [r for r in sheet.get("rows",[]) if "顺序" in r and "窗口余量天" in r]
        if orders:
            for r in orders:
                out.append(dict(核查项="错峰顺序",来源="核算工作单",**{k:r.get(k) for k in (
                    "顺序","占用天数","窗口余量天","绕行成本万元","后段等待损失分","后段开工前PCI试算",
                    "前段暴露车次","后段暴露车次","作业期暴露车次","完工PCI")}))
            notes.append("先排除窗口余量为负的顺序，再比较绕行费和后段等待损失。暴露车次不能换算为实际延误。")
        elif (closed:=contraflow(text)) and any(r.get("方向")==closed for r in rows):
            out.append(dict(核查项="组织方案",方案=closed+"整幅封闭",来源="委托假设",
                            通行条件="对向双向通行，核中央开口、物理隔离及对向高峰余量",
                            导改投入="布撤、隔离、巡查与救援费用另计，省去本幅分批换边", 占道天数依据="工序依赖链加养生、交接和恢复时间"))
            notes.append(f"按委托假设，{closed}整幅作业、对向双向通行。同一窗口内共用布撤，先核对向双向需求与剩余容量，"
                         "容量不足或救援受阻时拆分窗口复核。")
        elif re.search(_BORROW,text) and "半幅" in text:
            _detour(text,out,notes)
        elif "合并" in text and re.search("工序|分批|进退场",text):
            _batch(text,out,notes)
        elif not options and not quantified and not impact:
            _windows(text,out,notes)
        if "低替代" in text or "可替代性低" in text:
            notes.append("优先按低替代通道边界拆分，通道单独留窗，其余相接段可同工序合并。先定位通道所在段，避免同时封堵两端。")
        if "跨年度" in text or "分期养护" in text:
            notes.append("各年同桩只计一处。以核实的病害边界作分界桩，首期优先紧迫段，恢复通行后再接续余段。逐期核额度、工程量和中断上限，合计不作均摊。")
        _segments(rows,out,"先保留应急通道，绕行和撤场条件核清后再比短封" if _TRAFFIC.search(text) else "按工序和窗口分组")
        warnings.append("逐段核分时流量、剩余通行能力、绕行及应急通道、许可窗口。检测分值不能证明允许封闭。")
    if "通行影响" in text and any(k in text for k in ("分级","分层","等级")):
        _segment_impacts(sheet,out,notes)
    return _result(out,notes,warnings)
