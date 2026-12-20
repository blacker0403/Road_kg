"""Evidence checks for longitudinal comparisons. Free text stays in local rows."""
from __future__ import annotations

from collections import defaultdict
import re

from .tabular import _number, _text


def agency(row):
    return _text(row.get("检测单位")) or _text(row.get("检测机构"))


def agency_check(groups, rows, fields, score, notes, out, counts):
    matched = 0
    for group in groups.values():
        providers = defaultdict(set)
        for r in group:
            if agency(r) and _number(r.get("年份")) is not None:
                providers[_number(r["年份"])].add(agency(r))
        matched += sum(len(names)>1 for names in providers.values())
    missing = sum(not agency(r) for r in rows)
    counts.update(agency_missing=missing, paired_agency_count=matched)
    notes.append(f"检测机构标识缺{missing}行，同年同断面多机构候选{matched}组。"
                 "先核同日同车道、温度、车速、仪器和评分版本，再看多组配对差是否同向且超过重复测量波动。"
                 "不同区间的分差不能确定机构系统偏差。")
    for f in fields:
        values = [v for r in rows if (v:=score(r,f)) is not None]
        if values:
            notes.append(f"{f}原列范围{min(values):g}至{max(values):g}分。")
    for r in rows:
        out.append(dict(行号=r.get("行号"),年份=r.get("年份"),起点m=r.get("起点m"),终点m=r.get("终点m"),
                        检测机构=agency(r) or "缺标识", 核查项="跨机构可比性",状态="须核同断面同期复测及评分版本"))


def stages(text, groups, rows, notes, out, counts):
    # Bind only references explicitly associated with a stage in the same clause.
    assigned = {}
    for clause in re.split(r"[，,。；;\n]",text):
        stage = [s for s in ("交工验收","定期检测") if s in clause]
        if len(stage)!=1 or any(k in clause for k in ("是否","假设","？","?")):
            continue
        for start,end in re.findall(r"摘(\d+)(?:[至到—-]摘?(\d+))?",clause):
            if 0 <= int(end or start)-int(start) <= len(rows):
                for i in range(int(start),int(end or start)+1):
                    assigned[f"摘{i}"] = stage[0]
    paired = set()
    for group in groups.values():
        if {assigned.get(r.get("行号")) for r in group} >= {"交工验收","定期检测"}:
            paired.update(r.get("行号") for r in group if r.get("行号") in assigned)
    counts["stage_unpaired"] = len(rows)-len(paired)
    for r in rows:
        ref = r.get("行号")
        out.append(dict(行号=ref,年份=r.get("年份"),起点m=r.get("起点m"),终点m=r.get("终点m"),
                        口述阶段=assigned.get(ref,"未指定"),状态="同址候选，待核日期" if ref in paired else "缺同址跨阶段配对"))
    if len({_number(r.get("年份")) for r in rows}) == 1:
        notes.append("原表同年标记，须核实际检测日期及资料所属年，不能据此验证口述间隔。")
    notes.append(f"按口述阶段与桩号核对，{counts['stage_unpaired']}行缺同址跨阶段配对。"
                 "先统一检测方法，再查交工缺陷、运营期新增病害及合同责任边界，不能用异址差值归责。")


def calibration(text, rows, notes, out, counts):
    revised = any(k in text for k in ("重新标定","重标定","标定系数不同"))
    counts["calibration_breaks"] = int(revised)
    for r in rows:
        value = _number(r.get("弯沉原列",r.get("弯沉")))
        out.append(dict(行号=r.get("行号"),年份=r.get("年份"),弯沉原值=value,单位=_text(r.get("弯沉单位")) or "待核",
                        核查项="弯沉复核",状态="缺原值" if value is None else "待核原始读数、校准曲线与温度荷载"))
    count = sum(x.get("弯沉原值") is not None for x in out)
    notes.append(f"弯沉原值可查{count}条，不能由路况评分反推。")
    if revised:
        notes.append("口述重新标定构成待核断点，同机也要复核新旧系数、适用日期、校准证书和原始读数。")
    notes.append("按各期标定曲线统一修正温度和荷载，用参考设备在稳定对照段与目标段同桩复测。"
                 "若共同偏移经校正消失，先查仪器漂移。若对照稳定、目标段校正后仍持续恶化并有结构证据，再评估提前养护。"
                 "核实前不据此改变预防时机。")


def financial(rows, notes, out, counts):
    evidence = {"工程类别":("工程类别","工程类型"),"施工前同段检测":("施工前RQI","施工前PCI","施工前PQI"),
                "设计目标":("设计目标","设计值","设计RQI"),"实际投入或造价":("实际投入","实际造价","结算金额","实际支出"),
                "计划投资":("计划投资","计划支出")}
    missing = []
    for name, keys in evidence.items():
        valid = sum(any(_text(r.get(k)) for k in keys) for r in rows)
        if valid<len(rows):
            missing.append(name)
        out.append(dict(核查项=name,可查行数=valid,缺项行数=len(rows)-valid,状态="待补证" if valid<len(rows) else "须核项目和年度对应"))
    counts["financial_missing"] = len(missing)
    if missing:
        notes.append("资料欠缺或不全的字段为"+"、".join(missing)+"。")
    notes.append("按同一项目和年度算实际支出减计划支出、累计偏差，再按同址工后减施工前的改善量除以正的实际投入，分工程类别比较。"
                 "前置可能缩短低性能暴露期但提前占资，后延可缓解当期支出但有病害扩大风险。年度分差不能证明投资效果。")


def joint_projection(text, rows, groups, score, year, basis, notes, out, counts):
    special = ("接缝宽度","接缝错台","接缝裂缝长度","接缝差异沉降","接缝专项观测")
    count = sum(not any(_text(r.get(k)) for k in special) for r in rows)
    counts["joint_missing"] = count
    notes.append(f"{count}行未见接缝专项观测值。需定位拼宽线，沿缝复测裂缝宽度、错台和两侧差异沉降，整段评分不能排除早期局部损害。")
    for r in rows:
        out.append(dict(行号=r.get("行号"),年份=year(r),核查项="接缝专项观测",
                        可查项目="、".join(k for k in special if _text(r.get(k))) or "未见专列"))
    base = re.search(r"以(20\d{2})年\s*(PCI|PQI|RQI)\s*([\d.]+)为基期",text)
    rates = re.search(r"下降幅度分别为(\d+(?:\.\d+)?(?:[、和及]\d+(?:\.\d+)?)+)",text)
    target = re.search(r"推演(20\d{2})年",text)
    if not (base and rates and target) or text[rates.end():].lstrip().startswith(("%","％")):
        return
    f = base[2]
    candidates = [r for r in rows if year(r)==int(base[1])]
    if (len(groups)!=1 or sum(map(len,groups.values()))!=len(rows) or len(candidates)!=1
            or score(candidates[0],f) is None or score(candidates[0],f)!=_number(base[3])
            or int(target[1])!=int(base[1])+1 or len({basis(r,f) for r in rows})>1):
        notes.append("基期、下一年或口径未能唯一核准，不混用口述值推演。")
        return
    low = min(v for r in rows if year(r) and year(r)<=int(base[1]) and (v:=score(r,f)) is not None)
    for delta in re.split("[、和及]",rates[1])[:12]:
        loss = _number(delta)
        if loss is None or loss>score(candidates[0],f):
            continue
        value = round(score(candidates[0],f)-loss,9)
        out.append(dict(指标=f,基期年份=int(base[1]),推演年份=int(target[1]),假设下降分=loss,假设年末值=value,
                        历史最低分=low,低于历史最低=value<low,状态="用户假设，未作实测"))
        notes.append(f"假设降{loss:g}分，{target[1]}年{f}为{value:g}，{'低于' if value<low else '不低于'}历史最低{low:g}。")


_PERIOD = re.compile(r"方案([甲乙丙丁戊己庚辛壬癸A-Z])[:：]?以(20\d{2})年为(?:基准|基期)"
                     r"[，,、]?(?:向前|向后)?(?:假设)?(?:补取|调取|选取)?(20\d{2})年"
                     r"(?:同址|同段|历史|检测|记录|数据)*(?:为|作|作为)对照")


def period_choices(question, followups, rows, year, basis, fields, site_keys, notes, out, counts):
    """Join each declared pair separately. A project-wide year list cannot validate a pair."""
    from .comparison_scope import comparison

    declarations = _PERIOD.findall("".join(question.split()))
    if not declarations:
        return False
    periods = {code:(int(a),int(b)) for code,a,b in declarations if a!=b}
    choice = comparison("\n".join((question,*followups)))
    if len(periods)!=len(declarations):
        notes.append("取样方案代号或端点年份重复，取样范围待核，未自动替换。")
        return True
    if choice.members is not None:
        periods = {k:v for k,v in periods.items() if k in choice.members}
    picked = choice.picked
    if picked:
        selected = periods.get(picked)
        latest = next((q for q in reversed((question,*followups)) if comparison(q).picked==picked),"")
        restated = {int(y) for y in re.findall(r"(20\d{2})年",latest)} if latest!=question else set()
        changed = any(re.search(r"(?:改用|调整为|改为|更正为)(?:以)?20\d{2}年",q) for q in followups)
        if not selected or changed or restated.difference(selected):
            notes.append(f"点选{picked}，方案代号或端点与声明不一致，待核本轮基准年和对照年，不自动换案。")
            picked = None
    indexed = defaultdict(list)
    for row in rows:
        indexed[year(row)].append(row)
    for code,(base,other) in periods.items():
        dates = (base,other)
        a,b = (indexed[y][0] if len(indexed[y])==1 else None for y in dates)
        missing = "、".join(str(y) for y in dates if not indexed[y])
        gap = abs(base-other)
        span = None
        state = "端点记录不唯一，待核"
        action = "按路线、方向、车道和原始桩号消歧，复核同址与评定版本"
        if missing:
            state = "历史原件待核"
            action = f"先按{base}年基准核对断面，调档{missing}年原表和测期，核验后按时间正序计算年均变化"
        elif a and b:
            same = all(a.get(k)==b.get(k) for k in site_keys if k not in ("管理段","地区"))
            lo,hi = (_number(a.get(k)) for k in ("起点m","终点m"))
            if same and a.get("路线") and a.get("方向") and None not in (lo,hi) and lo<hi:
                span = round(hi-lo,9)
                comparable = (all(a.get(k)==b.get(k) for k in ("管理段","地区")) and
                              all(basis(a,f)==basis(b,f) for f in fields))
                if comparable:
                    state = "表内同址同口径候选"
                    action = "先核检测时点及期间工程，再按时间正序计算分差和年均变化"
                else:
                    state = "管理归属或测评口径待核"
                    action = "核移交映射及检测版本，未核前不直接计算跨期变化"
            else:
                state = "断面对应待核"
        out.append(dict(核查项="历史取样衔接",取样方案=code,用户点选=code==picked,基准年=base,对照年=other,
                        间隔年=gap,基准行=a.get("行号") if a else None,对照行=b.get("行号") if b else None,
                        缺件年=missing or "无",同址候选长度m=span,口径状态=state,衔接安排=action,
                        比较代价="需额外调档" if missing else "可查现有资料，先核口径"))
        notes.append(f"{'点选' if code==picked else '方案'}{code}以{base}年为基准，对照{other}年，间隔{gap}年。{state}，{action}。")
    counts["period_plans"] = len(periods)
    counts["period_picked"] = bool(picked)
    notes.append("跨度越长越需排查中途养护和改版。补测不能还原历史状态，缺年不插作实测。")
    return True
