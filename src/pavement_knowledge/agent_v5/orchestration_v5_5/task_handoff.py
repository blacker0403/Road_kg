"""Resolve the current commission before offering operations to the planner.

The model may select an optional review. An explicitly commissioned evidence
check gets a reserved slot even when the model returns an empty array. Uploaded
documents, row values, and model-authored descriptions cannot add capabilities.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import commission_actions as jobs, review_actions as reviews
from .worksheet import _replay


@dataclass(frozen=True)
class Handoff:
    missions: tuple[str, ...] = ()
    required: str | None = None
    options: tuple[str, ...] = ()
    reserved: tuple[str, ...] = ()

    def describe(self, context):
        for key, values in (("主项工具",self.missions),("本地核查工具",self.options),
                            ("已委托的证据核验",self.reserved)):
            if values:
                context[key]=list(values)
        if self.required:
            context["已明确的逐项交付"]=self.required

    def reviews(self, suggested):
        selected=reviews.work_list(list(suggested),self.options)
        return tuple(dict.fromkeys((*self.reserved,*selected)))[:2]


# Column support is necessary but insufficient. These are topic prerequisites,
# not tests of the truth, applicability, or acceptability of a generated answer.
_OBJECTS = {
    jobs.GRADE: (("调级","重评","分级","等级核","等级复核","评级","原表等级","等级差","等级矛盾"),),
    jobs.DEFECT: (("横缝","纵缝","坑槽"),("调查","暂记","补调","非零","归类","分类","异常","登记")),
    jobs.RUT: (("车辙","轮迹","轮带","横断面"),("复测","布点","测点","偏移","补核","复核","加密")),
    jobs.STRUCTURE: (("加宽","拓宽","新旧","拼接","拼宽","接缝"),("弯沉","复测","布点","对照","测点")),
    jobs.LOTS: (("标段","施工段","作业段","合段","施工单元","连续施工","合并施工","合并实施"),),
    jobs.NETWORK: (("路网","新线","新增路线","新增线路","新纳入"),),
}
# Roles are compact and only reference existing read-only tools. Both the
# object and the requested judgement must be present, not merely a column name.
_REQUIRED = {
    "独立签认": (("独立复核","独立签认","独立抽检","补签","代签","签认授权"),("签","采信","资格","回避","人选","独立性")),
    "引用时效": (("过时","过期","时效","截止日","分析周期","选期","分析时段"),("报告","引用","计划","资料","编制","核对")),
    "计划变更与交接": (("交接","待办","未结","清单"),("变更","修订","交付版本","前版","未结","待办")),
    "投入与效果": (("投入产出","投入效果","投资效果","高投入","低效项目","资金效率"),("对比","评价","分析","评估","复核","比较")),
    "开放通行": (("开放通行","恢复通行","放行条件","开放交通"),("依据","条件","安全","记录","评估","核实")),
    "设计与复测": (("验收","交工","竣工"),("设计指标","设计目标","验收限值","验收标准","验收依据","达标")),
    "估算与结算": (("施工图预算","结算价","估算价","检测估值","材料调差"),("偏差","重叠","比较","差异","冲突")),
    "结构清单对照": (("基层","结构层"),("年报","清单","竣工图","台账")),
}


def _matches(text, groups):
    return all(any(word in text for word in terms) for terms in groups)


def prepare(requests,rows,*,provisional=False):
    if not rows or not requests:
        return Handoff()
    text=_replay(requests[0],requests[1:])
    turns=text.splitlines()
    if not turns:
        return Handoff()
    # The caller enforces table-only requests. A final narrower instruction
    # also supersedes earlier discretionary jobs.
    if turns[-1].startswith(("取消","不要","不再")):
        return Handoff()
    if turns[-1].startswith(("只","仅")):
        turns=turns[-1:]
        text=turns[0]
    raw=jobs.offer(rows)
    required=jobs.required_job(turns,raw,rows)
    if provisional:
        # Only explicit row checks survive a provisional extent. No ranking,
        # lot formation, field placement, physical quantities or recommendations.
        if required in (jobs.GRADE,jobs.DEFECT):
            return Handoff((jobs.DEFAULT,required),required)
        return Handoff()
    allowed=[job for job in raw if job==required or (
        job in _OBJECTS and _matches(text,_OBJECTS[job]))]
    if _matches(text,(("相邻","邻段","相接","两侧","前后段","左右段"),("分差","低分","低的","排序","排名","位次","先核"))):
        allowed.extend(job for job,field in jobs.RANK_METRICS.items() if job in raw and field in text)
    reserved=tuple(name for name,terms in _REQUIRED.items() if _matches(text,terms))
    menu=tuple(dict.fromkeys((*reserved,*reviews.catalogue(turns))))[:6]
    return Handoff((jobs.DEFAULT,*allowed) if allowed else (),required,menu,reserved[:2])
