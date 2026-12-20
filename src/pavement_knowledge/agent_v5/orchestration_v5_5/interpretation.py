"""Conditional reasoning over local evidence handles. No model-authored facts or actions."""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, ValidationError

from .diagnosis import _score

# Only these application capabilities can be referenced. Neither user input nor an
# uploaded column heading can create a tool, source ID or outbound argument.
_SOURCES = ("指标与原表核查","基准与假设对照","数量台账差异","点位与区间距离","分项复核顺序",
            "跨年与成因核查","跨资料核对底稿","工作单与情景试算","规范与随件核对","范围核对","分段判断与复核依据","逐段资料核对与回执草稿","分段费用与方案对照","逐项证据对照")
_SPECIAL = ("病害类型","现场核实病害","弯沉原列","结构类型","基层类型","轴载","交通量","检测单位",
            "施工日期","养护记录","设计指标","检测方法","工程量","单价","项目编号","合同编号","计划金额","实际支出")
_METRICS = ("PQI","PCI","RQI","RDI","PBI","SRI","PSSI","PWI","MQI")
_TASKS = {
    "适用边界":("适配","适用","选型","前提","依据","技术条件","门槛","条件是否","是否满足"),
    "比较取舍":("方案","取舍","利弊","优先","排序建议","推荐","对策","处理建议","安排建议","合并施工"),
    "判断原因":("判据","归因","原因","导致","是否存在","判定","证实","退化","偏差","合理性","影响"),
    "核验口径":("划分","可比","完整性","口径差异","一致性","核查意见","对照意见","异常","归属","分界","是否一致"),
    "补充证据":("专项","补测","复测","缺口","资料缺","不足","未确认","待核","尚未","待定","核实"),
    "条件变更":("按新","改用","改按","重排","调整后","重新评估","重新筛","补充一个条件","口径改为"),
}
_PURE = re.compile(r"(?:只|仅)(?:要|做|需)?(?:算|统计|汇总|摘录|抄录|列出|原文定位|查表)")
_CONDITIONAL = "供人工复核的条件分析"


def source_profile(rows):
    """Release counts only, including counts of usable observations for named features."""
    def present(value):
        return value is not None and str(value).strip() not in {"","-","—","－","未知","空白","未提供","不可用","未检测","缺测","公式结果不可用","未录入"}
    def coverage(keys):
        counts=dict.fromkeys(keys,0)
        for row in rows:
            for k in row.keys() & counts.keys():
                counts[k]+=int(_score(row,k) is not None if k in _METRICS else present(row[k]))
        return counts
    def distinct(dim):
        return len({str(r[dim]) for r in rows if present(r.get(dim))})
    return {"匹配行数":len(rows),"年度数":distinct("年份"),"方向数":distinct("方向"),
            "分项有效数":coverage(_METRICS),"专项字段有值数":coverage(_SPECIAL)}


def plan_for(requests, evidence, rows):
    """Choose a short review for an analytical task only. Never infer an award, rate or approval."""
    if not evidence or any(t.get("scope_conflict") or t.get("source_conflict") or
                           t.get("status")=="infeasible" for t in evidence.values()):
        return {}
    text="\n".join(requests)
    last=requests[-1]
    if _PURE.search(last) and not any(x in last for x in ("另外","还需","还要","再结合","同时请","然后")):
        return {}
    goals=[topic for topic,words in _TASKS.items() if any(word in text for word in words)]
    sources=[name for name in _SOURCES if evidence.get(name)]
    if not goals or not sources:
        return {}
    available = {}
    for focus, (terms, candidates, _) in _REVIEWS.items():
        if any(term in text for term in terms):
            match = next((s for s in candidates if s in sources), None)
            if match:
                available[focus] = match
    if not available:
        return {}
    return {"可核来源":list(dict.fromkeys(available.values())), "复核重点":goals,
            "核验选项":available, "原表列概况":source_profile(rows)}


# The model selects an operation and its evidence. It cannot write a premise,
# invert a decision, infer a new obligation or turn a correlation into a cause.
_TABLE = "指标与原表核查"
_SHEET = "工作单与情景试算"
_REVIEWS = {
    "缺件与登记": (("回执","验收依据","原件","归档","档案","来源分类","巡查记录"),("逐段资料核对与回执草稿",),
                  "核对原件、记录编号和实际接收状态。草稿列明缺件及建议复核岗位，登记和转档须由有权岗位办理。"),
    "计价口径": (("单价","估价","造价","面积","年均成本"),("分段费用与方案对照",),
                "先核净工程量和单价分母，再比较同范围费用。追加检测费与后续未定支出分列，预算额度不能当作报价。"),
    "复核优先级": (("优先级","分期","时机","先修"),("分段判断与复核依据",),
                "按分项和同组次序检查现场风险，再以交通影响、病害位置和可用额度复核分期。初筛批次不等同施工优先权。"),
    "共同作业窗口": (("同步","工序","保通","封道","交通影响","封闭","施工窗口"),
                  (_SHEET,_TABLE),
                  "按构造物核对病害位置、封道时段与应急通道。共同作业面及保通条件未核清前，分列工序和窗口，暂不合并排期。"),
    "入选约束": (("窗口","工期","交件","班组","交接安排"), (_SHEET,),
               "先核最早开工、最迟交件和逐日班组上限。负余裕代表逾期，不能作为可用缓冲，改期后须重新核算。"),
    "计量边界": (("计量","重复列支","结算","排他"),("跨资料核对底稿","数量台账差异",_TABLE),
               "先查原约定、补充条款的生效顺序和计量对象。指标可同时核对，不能凭列值齐全并行计费。同一工程量应按合同归属核减重叠部分。"),
    "资金分期": (("分期","结转","年度资金","年度额度","逐年支出"), (_SHEET,),
               "逐年核对可用余额与支出，任一年超限都应排除整套原计划。只在通过核算的方案中比较覆盖、占用和总支出。"),
    "结构与功能": (("结构","承载","弯沉","补强","专项检测","大中修"), ("分项复核顺序",_TABLE),
                 "PCI、RQI、RDI分别反映表面损坏、行驶质量和车辙。承载力另核同桩弯沉和结构层检测，不能用分值或缺测直接决定补强。"),
    "跨期对照": (("可比","跨年","跨期","口径差异","衰减","温度","机构","折算","纵向"),
               ("跨年与成因核查",_TABLE),
               "配对核对同向同车道区间、评定版本、设备和检测条件。无共同样本与独立校验时保留原值，分期列示，不拟合折算系数。"),
    "成因辨别": (("成因","归因","偏差","影响因素","退化","衰退"), ("跨年与成因核查",_TABLE),
               "先核原始分项与评分过程，再核同址复测、交通和干预时点。仅凭得分变化无法区分真实劣化、检测偏差和同期工程影响。"),
    "专项与归属": (("专项资金","调拨","资金归属","重复安排","专项用途"),("跨资料核对底稿",_SHEET),
                 "按项目和支付对象核对专项用途、已列支金额及未付余额。总额有余不能推出专项间可以调拨，归属冲突项单列复核。"),
    "条文原件": (("条款","节选","规范","条文"),("规范与随件核对",),
               "核对标准版本、条款原文和适用对象。节选只支持已核文字，缺少适用前提时保留待核。"),
}


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    source: str
    focus: str


def check_schema(plan):
    return {"type":"array", "items":{"type":"object", "additionalProperties":False,
            "properties":{"source":{"type":"string","enum":plan["可核来源"]},
                          "focus":{"type":"string","enum":list(plan["核验选项"])}},
            "required":["source","focus"]}}


def verified_checks(raw, plan):
    """Validate the pair, not just membership in two independent schema enums."""
    if not isinstance(raw,list) or not 1 <= len(raw) <= 3:
        return ()
    checked = []
    for entry in raw:
        try:
            c = Check.model_validate(entry)
        except ValidationError:
            continue
        if plan["核验选项"].get(c.focus) == c.source and c not in checked:
            checked.append(c)
    return tuple(checked)


def render_plan(checks, refs, plan):
    items = []
    for c in checks:
        if (not isinstance(c,Check) or c.source not in refs or c.focus not in _REVIEWS
                or plan["核验选项"].get(c.focus) != c.source):
            continue
        items.append({"性质":_CONDITIONAL, "复核事项":c.focus, "依据":refs[c.source],
                      "对照材料":c.source, "核验办法":_REVIEWS[c.focus][2]})
    if not items:
        return None
    lines = [_CONDITIONAL+"，未作现场认定。"]
    for row in items:
        lines.append(f"【{row['复核事项']} · {row['依据']}】{row['核验办法']}")
    return {"rows":items,"summary":"\n".join(lines)}


REVIEW_SYSTEM = """你是道路养护研究助手。根据委托和核算摘要选择复核动作，只返回指定的JSON对象。
区分原始观测、用户假设及最新变更。以本轮核算为准，计数只反映已读表内有值记录，不能推断合同授权或现场情况。
question 只选一个影响交付且仍可补充的具体问题。已给信息、纯统计或无需追问时留空，不重复前轮问题。
outcome 缺关键证据或尚需确认填 partial，其余填 answer。explanation 只选最贴合主项的可选意见键，无合适选项用 check。
checks 从判读任务的核验选项中挑零至两项。优先与最新变更最直接相关的事项。focus 逐字选键，source 逐字选该键对应的来源。与本次交付无关时用空数组。不要增加其他字段。"""
