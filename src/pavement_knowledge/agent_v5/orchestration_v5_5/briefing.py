"""Permit a model to choose an interpretation only within the available evidence.

Guidance is a choice among checks. Missing project evidence permits only
method advice and clarification, never a site finding or an action.
"""
from __future__ import annotations

from dataclasses import dataclass

from .review import _CHECKS
from .delivery import accept_questions


@dataclass(frozen=True)
class Brief:
    choices: dict[str,str]
    questions: tuple[str,...]
    ask: bool


def _any(text,terms):
    return any(x in text for x in terms)


def _decisions(data,choices):
    kind=data.get("type")
    limits={
        "候选比选":("核验","资源可行",[("效果",max),("资源",min),("负担",min),("单位资源效果",max)]),
        "分期投资":("整套核验","逐年可行",[("覆盖行数",max),("累计支出",min),("占用天数",min)]),
        "年内交接":("核验","窗口内可行",[("余裕天数",max),("班组日",min),("覆盖行数",max)]),
    }
    if data.get("selection_conflict") or data.get("incomplete_comparison"):
        choices["scope"]="本轮指定的方案未完全配对。先核代号和范围，保留已核数据，不扩大选择范围。"
        return
    if data.get("provisional"):
        choices["check"]="引用行号与里程范围分开核对。确认桩号单位后再核实际覆盖与组合条件。"
        return
    if data.get("pending_amendments"):
        choices["pending"]="原方案仅作基准。先核调整后的可用时段、关键工序工期和新增费用，再复核可行范围。"
        return
    if data.get("available_unconfirmed"):
        choices["funds"]="只能按所列假定上限比较。请先核定本期实际可动用额度，再确定可选范围。"
        return
    # An explicit choice has priority over an optimum under a different objective.
    if picked:=data.get("selected"):
        if data.get("selected_feasible") is True:
            choices["selected"]=f"按你的选择保留{picked}，已通过所列资源约束。其余方案只作比较。"
        else:
            choices["selected"]=f"你点选的{picked}未通过本次核验。先处理表内冲突，暂不替换为其他方案。"
        return
    if data.get("status")=="infeasible" or data.get("feasible_count")==0:
        choices["revise"]="现有约束下不作推荐。先核对冲突项，获准调整相应条件后再比选。"
        return
    if focus:=data.get("focus"):
        choices["focus"]=f"本次重点核对{focus}的工期、覆盖与班组。其余安排供比较，尚未选定。"
        return
    if kind not in limits:
        return
    state,required,criteria=limits[kind]
    feasible=[r for r in data.get("alternatives",[]) if r.get(state)==required]
    if kind=="候选比选" and ("frontier" in data or data.get("mixed_effect_units")):
        if data.get("mixed_effect_units"):
            choices["units"]="效果单位不同，不作综合优选。可分别核对资源、负担和各项产出。"
            return
        feasible=[r for r in feasible if r["id"] in data["frontier"]]
    if not feasible:
        return
    objective=data.get("objective_status")
    if objective in {"mixed_units","unmeasured"}:
        choices["objective"]=("效果单位不同，不能合并或按总效果推荐。可先核对资源和负担。"
                              if objective=="mixed_units" else
                              "新目标缺少可比的直接测量。先比较方法与覆盖范围，不能把成本效率当成该目标的实测结果。")
        return
    if objective=="quantified" or data.get("preferred"):
        selected=[r["id"] for r in feasible if r["id"] in data.get("preferred",[])]
        if selected:
            choices["objective"]="按指定目标，已通过约束的方案中可优先复核"+"、".join(selected)+"。其他指标的取舍见比较表。"
        return
    if len(feasible)==1:
        choices["single"]=f"按已列约束仅{feasible[0]['id']}通过核算。未列的工程条件仍需单独复核。"
    if data.get("mixed_effect_units"):
        choices["units"]="各项效果计量单位不同。先比较资源和负担，暂缓综合效果排序。"
        criteria=[(k,f) for k,f in criteria if "效果" not in k]
    for i,(key,extreme) in enumerate(criteria):
        if not all(type(r.get(key)) in (float,int)for r in feasible):
            continue
        best=extreme(r[key] for r in feasible)
        names="、".join(r["id"]for r in feasible if r[key]==best)
        target="最大" if extreme is max else "最小"
        choices["criterion_"+str(i)]=f"若以{key}{target}为目标，已通过核算的选项中可优先复核{names}。其余目标按表中差额权衡。"


def _consultation(text, followups):
    """A glossary and a data request are useful without measurements or authority."""
    names={"PQI":"路面技术状况","PCI":"路面损坏状况","RQI":"行驶质量","RDI":"车辙",
           "PBI":"跳车","SRI":"抗滑能力","PSSI":"路面结构强度"}
    items=[k+"反映"+v for k,v in names.items() if k in text.upper()]
    notes=["，".join(items)+"。"] if items else []
    if items or _any(text,("基层","结构","大修","补测","病害","处治")):
        notes.append("仅凭表面评分不能确认基层病害或确定处治等级。需核同桩病害、结构检测和维修时间。")
    if _any(text,("预算","费用","资金","造价")):
        notes.append("分段列净工程量、计价单位、适用单价和资金上限，区分估算、合同与实际支付。")
    if not notes:
        notes.append("先按路线、方向、车道、起终桩和检测时间整理原始记录。保留缺测状态，另列维修记录、版本和来源。")
    notes.append("当前未取得可核查的项目结果。具体路段判断需提供对应检测表或明确的试算条件。")
    ask=not followups and not (items and _any(text,("反映","含义","分别表示","解释","指什么")))
    questions=("要核查哪段路、哪期检测，可以提供相应资料或试算条件吗？",) if ask else ()
    return Brief({"consult":"".join(notes)},questions,ask)


def briefing(requests,evidence,warnings):
    """Only bounded locally generated statements enter the enum. No attachment text."""
    original=requests[0]
    text="\n".join(requests)
    questions=[]
    choices={}
    table=evidence.get("指标与原表核查",{})
    sheet=evidence.get("工作单与情景试算",{})
    review=evidence.get("跨资料核对底稿",{})
    ranking=evidence.get("分项复核顺序",{})
    if not evidence:
        return _consultation(text,requests[1:])
    if sheet:
        if sheet.get("source_conflict"):
            questions.append("请问本轮采用哪份工作单的完整文件名？")
        _decisions(sheet,choices)
        kind=sheet.get("type")
        if kind=="分期投资":
            choices["finance"]="先看最早出现缺口的年度，再比较全期支出。未获准结转的余额不能冲抵后续支出。"
            if not sheet.get("baseline") and _any(original,("基准","哪套方案","调整对","方案之间")):
                questions.append("本次资源推演以哪套方案为基准？")
        if kind=="性能情景":
            choices["projection"]="短期按基期与逐年算式复算，远期同时比较终值差和假定误差。情景分歧越大，越需要用下一次实测更新。"
        if (kind=="候选比选" and sheet.get("feasible_count",0)>1
                and not sheet.get("selected") and not sheet.get("objective")):
            questions.append("几个可选方案发生冲突时，优先保障效果、节约资源还是降低施工负担？")
        if kind=="年内交接":
            choices["window"]="先满足工期、复核和班组约束，再以余裕天数检查延误风险。"
        if kind=="介入时序":
            choices["treatment"]="若先控制低分段风险，可让低分单元先行。若优先减少等待且当年施工条件允许，可对照同期实施。"
            questions.append("希望优先安排预防还是修复，评价期和年度资金节奏有什么要求？")
        if kind=="交接偏差":
            questions.append("可否按段提供基准PCI与移交前预估PCI的配对值？")
        if "跨类" in text or "专项用途" in text:
            choices["earmark"]="总额容纳不等于专项可调。逐项查用途限制、可用余额和变更权限，未核清的部分单列，避免影响整批支付与结算。"
            questions.insert(0,"各专项的可用余额和允许调拨的用途边界是什么？")
    if review:
        if review.get("pending_items"):
            choices["records"]="先补齐底稿中未能配对的原始凭证，再由有权限的岗位复核变更。"
            questions.extend(c.request for c in _CHECKS if c.name in review.get("checks",[])
                             and not (c.name=="计价依据" and review.get("scope_selected"))
                             and not (c.name=="分项归属" and review.get("allocation_rules")))
        else:
            choices["paired"]="已配对的字段可逐条回查。签认与审批仍由对应岗位办理。"
    if ranking:
        choices["screen"]="先核分项低值和缺测位置。出现分项排序冲突时，保留各自顺序，按实际目标复核。"
        if ranking.get("skid_check"):
            questions.insert(0,"洞口段的实测抗滑性能是否低于适用标准的抗滑下限？")
        if "薄面层修复" in text and "基层补强" in text:
            questions.insert(0,"本轮侧重薄面层修复还是基层补强，采用哪一种口径？")
        if ranking.get("structure_check"):
            questions.append("有同桩号的结构检测、重载条件或基层病害资料吗？")
        if ranking.get("budget_check"):
            questions.append("本轮可用资金上限、各方案单位造价和可调剂范围分别是多少？")
    if "重叠" in original and "归属" in original:
        questions.insert(0,"重叠区间最终归属哪份清单，另一份是否按同范围扣减？")
    if "假设" in original and _any(original,("改造","中修","罩面","曾维修")) and _any(original,("归因","跳变","波动","无法确认")):
        questions.insert(0,"是否有同段工程的施工时点、范围和完工记录可供核实？")
    if _any(original,("分立","合并升级")) and _any(original,("结构","表层","功能")):
        questions.insert(0,"结构与表面需求在空间和实施窗口上是否重合，优先合并还是分立？")
    if _any(original,("应急养护预算","追加预算")):
        questions.insert(0,"触发应急追加的现场风险、拟追加额度与可调整项目有哪些？")
    if "点位与区间距离" in evidence or "距离关联" in text:
        if not evidence.get("点位与区间距离",{}).get("points"):
            questions.insert(0,"可否提供沿线构造物位置桩号及水损害记录？")
    if _any(text,("归因","突变","衔接断裂","变更前后","跳变","测量误差","性能恢复","弯沉可比")):
        choices["causality"]="先比对检测口径与原始记录，再查同期工程和设备校核资料。仅凭相邻段差异或跨年波动无法区分误差、改造和实际病害。"
    if _any(text,("抗滑","承载","重载","路面病害类型","脱空")):
        choices["direct"]="综合指标仅作定位线索。复核专项检测、病害位置和适用条件后，再判断处治类型。"
    if _any(text,("重载","交通量")):
        choices["traffic"]="交通量变化不等于路况指标同比例变化。分方向核对轴载、路面结构和对照段后，再评估养护频次。"
        if "重载" in text and _any(text,("假设","上调","提高","情景")):
            questions.insert(0,"重载比例按什么幅度、哪些方向调整？")
        elif "对照" in text or "低交通量" in text:
            questions.append("是否有同结构的低交通量对照段和同期轴载记录？")
    if "补测" in text:
        choices["resurvey"]="可先整理已有记录。依赖缺测项的判断留待补测，若错过窗口的影响更大，宜优先安排这些项目。"
        if "不补测" in text:
            questions.insert(0,"补测窗口、费用和推迟决策哪一项优先，本轮选择补测还是暂缓？")
    if (_any(text,("两种口径","两种做法","两种方案")) and not review.get("scope_selected")
            and not evidence.get("跨年与成因核查",{}).get("period_picked")
            and not sheet.get("selected") and not sheet.get("objective")):
        questions.append("本次采用哪种口径或方案，优先满足哪项约束？")
    if "基准与假设对照" in evidence:
        choices["assume"]="保留实测基准，把假设变化单列。更换口径或范围时须同时更新比较分母。"
    if "数量台账差异" in evidence:
        choices["registry"]="按病害和计量单位分别复核，先查重复登记和分界点，再核实是否遗漏。"
    if "规范与随件核对" in evidence:
        choices["text"]="原文出现的指标名称只说明文字对应关系，不能据此扩展条款的适用范围。"
    if table:
        if table.get("trend"):
            choices["series"]="比较时区分端点净变化与期间波动。跨缺测年份的年均变化不代表每年都按同一幅度变化。"
        if any(n<table.get("matched",0) for n in table.get("valid",{}).values()):
            choices["blanks"]="缺测项保留原状态，不能作零值或据此判定没有病害。"
        if table.get("groups",0)>1:
            choices["denominator"]="各组独立核对有效分母。覆盖范围不同的组不能直接解释为同一批路段的变化。"
        if "资金缺口" in text and not sheet:
            choices["cost"]="技术指标用于筛查。资金缺口还需按净工程量和单价估算需求，再扣除可用额度。"
        if "排序" in text or "降序" in text:
            choices["order"]="指标顺序仅按本次约定展示，不能直接作为施工或资金拨付顺序。"
        if "单位" in text:
            choices["dimension"]="比较前需按表头、单位标识和检测口径逐一核对，不能只凭数值范围确认计量单位。"
    if "折算" in original and "基准" not in original:
        questions.insert(0,"本次折算以哪一年的检测口径为基准？")
    if "已完成" in original and "新增" in original and "边界" in original:
        questions.insert(0,"已完成和新增需求按什么依据划分，验收资料缺项时如何标记？")
    if "弯沉" in original and "现场" in original and "评估" in original:
        questions.insert(0,"本轮只依据附件初评，还是等现场弯沉与平整度补测后再评估？")
    choices["check"]="具体结果以本次核查记录为准。"
    # Clarification is about a decision or missing prerequisite, not a request to approve a receipt.
    unresolved=_any(original,("还没定","尚未确定","待我","需要你问","我再明确","由我","待确认","未报","没报","情况还","再补充",
                              "我后续","哪个","取舍","需决定","两种口径","由谁","选择","欠缺","暂未提供"))
    ask=bool((questions or unresolved or warnings) and accept_questions(requests[1:]) and len(requests)==1)
    if not unresolved and not review and not ranking and not questions:
        ask=False
    return Brief(choices,tuple(dict.fromkeys(questions))[:4] if ask else (),ask)
