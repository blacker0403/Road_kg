"""Conditional reasoning over local evidence handles. No model-authored facts or actions."""
from __future__ import annotations

import re
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..orchestration_v5_4.privacy import private_payload

# Only these application capabilities can be referenced. Neither user input nor an
# uploaded column heading can create a tool, source ID or outbound argument.
_SOURCES = ("指标与原表核查","基准与假设对照","数量台账差异","点位与区间距离","分项复核顺序",
            "跨年与成因核查","跨资料核对底稿","工作单与情景试算","规范与随件核对","范围核对")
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
_PLAIN = re.compile(r"[0-9零〇]|[一二两三四五六七八九十百千万亿]+点[零〇一二三四五六七八九]+|[{}<>\\|\t\n\r]|https?://")
_CONDITIONAL = "供人工复核的条件分析"


def source_profile(rows):
    """Release counts only, including counts of usable observations for named features."""
    def present(value):
        return value is not None and str(value).strip() not in {"","-","—","－","未知","空白","未提供","不可用"}
    def coverage(keys):
        counts=dict.fromkeys(keys,0)
        for row in rows:
            for k in row.keys() & counts.keys():
                counts[k]+=int(present(row[k]))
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
    # Append a scope profile, never the rows, coordinates or actual names.
    return {"可核来源":sources,"复核重点":goals,"原表列概况":source_profile(rows)}


class Check(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True,str_strip_whitespace=True,frozen=True)
    source:str=Field(min_length=1,max_length=32)
    focus:str=Field(min_length=2,max_length=36)
    condition:str=Field(min_length=3,max_length=94)
    check:str=Field(min_length=4,max_length=128)
    when_true:str=Field(min_length=3,max_length=100)
    otherwise:str=Field(min_length=3,max_length=100)

    @field_validator("*")
    @classmethod
    def text_only(cls,value):
        if _PLAIN.search(normalize("NFKC",value)) or private_payload(value):
            raise ValueError("Conditional fields cannot supply numbers, source literals or markup")
        return value.strip(" ，。；;：:")


def check_schema(sources):
    fields={key:{"type":"string"} for key in Check.model_fields}
    fields["source"]["enum"]=list(sources)
    return {"type":"array","items":{"type":"object","additionalProperties":False,
            "properties":fields,"required":list(fields)}}


def verified_checks(raw,sources):
    """Optional reasoning can fail closed without discarding the verified tool outputs."""
    if not isinstance(raw,list) or not 1<=len(raw)<=3:
        return ()
    checked=[]
    for entry in raw:
        try:
            c=Check.model_validate(entry)
        except ValidationError:
            continue
        if c.source in sources and c.when_true!=c.otherwise and c not in checked:
            checked.append(c)
    return tuple(checked)


def render_plan(checks,refs):
    """Resolve references against the current turn only. Advice is never an observation."""
    items=[]
    for c in checks:
        if not isinstance(c,Check) or c.source not in refs:
            continue
        condition=c.condition.removeprefix("如果").removeprefix("若")
        items.append({"性质":_CONDITIONAL,"复核事项":c.focus,"依据":refs[c.source],
                      "对照材料":c.source,"待证条件":condition,"核验办法":c.check,
                      "条件成立时":c.when_true,"条件不成立或证据不足时":c.otherwise})
    if not items:
        return None
    lines=[_CONDITIONAL+"，未作现场认定。"]
    for row in items:
        lines.append(f"【{row['复核事项']} · {row['依据']}】{row['核验办法']}。若{row['待证条件']}，"
                     f"{row['条件成立时']}。否则，{row['条件不成立或证据不足时']}。")
    return {"rows":items,"summary":"\n".join(lines)}


REVIEW_SYSTEM = """你是道路养护研究助手。按已提供的委托和本轮核算摘要制作条件核验方案。只返回指定的JSON对象。
先区分原始观测、用户假定、变更版本、仍未知的资料。用户后续条件优先，既有更正不可撤回。列概况是当前原表内可用值的条数，零项只说明该列无有效值，不能否认另附记录。分数不能直接认定承载力、病因或施工效果。
question 是一个短问题，专问影响主交付且委托人有可能回答的未决事实、取舍口径或方案选择。原话已说明无法提供、仅做统计、无需询问或仍可询问为假时留空。已有补充不重问。应先问明确留待确认的条件，不要为继续工作而询问是否同意。
outcome 在正式交付物缺关键前提、需确认或只能给条件意见时为 partial，确可完整交付才用 answer。explanation 只选最贴合主项的可选意见键，无合适意见选 check。
checks 写一至三组有实质差异的复核方法，围绕委托主项和交付中未覆盖的关键部分。每组 source 选一个本轮可核来源，focus 是具体的核对事项，condition 是尚待检验的条件或并列方案的适用前提，check 是能区分两种情况的实际核验步骤，when_true 与 otherwise 分别写该条件成立与不成立时的不同研究解读或取舍依据。说明方案的各自代价、时点与关键差异。后续有变更，第一组必须针对变更本身，明确改变哪项取舍或证据要求。条件不要以如果、若开头。各字段仅写短语，不要标题和句末标点。
所有数值、行号、方案代号、原始位置、规范条款和确定性结论均由程序另行提供。checks 中不写数字、地名、路线、具体方案代号或新事实。禁止虚构已有的文件、限值、价格、工法适用条件和因果效果。不得作出工程签发、行政审批、派工、付款、验收通过或安全放行结论，不声称执行过任何动作。不要输出推理过程。"""
