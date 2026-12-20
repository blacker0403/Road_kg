"""Source-scoped investigation plans. A waiting period is not labour expenditure."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re

from .diagnosis import _basis, _score, _year
from .scenario_checks import _count, _result
from .tabular import _number, _text
from .worksheet import _replay

TITLE="现场排查与处置约束"
_AREA=("路线","管理段","地区","车道")
_REF=("行号","原表行号","文件物理行号","年份",*_AREA,"方向","起点m","终点m","长度m")
_HOURS=re.compile(r"(?:工时|人工|复核时间)(?:上限|预算|限额)?(?:为|是|改为|调整为|不超过)?(\d{1,5}(?:\.\d+)?)小时")
_WAIT=re.compile(r"(?:等待|调档|另需|需时|需要|耗时)(?:为|约|改为|调整为)?([一二两三四五六七八九十\d]{1,4})个?工作日")
CONSTRAINT_FIELDS=frozenset(("沿线构造物清单","桥涵承载能力","交通量","资金安排","病害处置史"))
_DIRECTIONS=("上行","下行")


def _parameter(turns,pattern,read):
    for turn in reversed(turns):
        if values:=set(pattern.findall(turn)):
            if len(values)!=1:
                return None
            try:
                return read(values.pop())
            except (ValueError,IndexError):
                return None
    return None


def _key(r,index):
    # A missing dimension may be common to the whole excerpt. Never invent a
    # year, route or spatial interval, even if two empty cells compare equal.
    year=_year(r)
    a,b=(_number(r.get(k)) for k in ("起点m","终点m"))
    if not (year and _text(r.get("路线")) and a is not None and b is not None and 0<=a<b):
        return ("unbound",index)
    return (year,*(_text(r.get(k)) for k in ("项目ID","project_id",*_AREA)),a,b)


def _pairs(turns,rows,out,notes,warnings):
    hours=_parameter(turns,_HOURS,Decimal)
    days=_parameter(turns,_WAIT,_count)
    first=None
    for turn in turns:
        if ("同步" in turn or "同时" in turn) and any(k in turn for k in ("双向","两个方向","上下行","两向")):
            first="双向同步"
        elif "上行优先" in turn or "上行方向优先" in turn:
            first="上行先核"
        elif "下行优先" in turn or "下行方向优先" in turn:
            first="下行先核"
    groups=defaultdict(lambda:defaultdict(list))
    for i,r in enumerate(rows):
        groups[_key(r,i)][_text(r.get("方向"))].append(r)
    if hours is not None:
        notes.append(f"两条备选路径分别按全案{hours}小时封顶，双向共享该上限，档案等待另计。按已用工时逐步扣减，下一步预计超余量时先交已核清单。")
    if first:
        notes.append("首轮"+first+"。")
    absent=[d for d in _DIRECTIONS if not any(d in group for group in groups.values())]
    if absent:
        notes.append("未见"+"、".join(absent)+"原表，先索取对应年度、车道和桩段资料，不能据口述差异判因。")
    wait=f"{days}个工作日" if days is not None else "时长待核"
    options=(("表内先查",0,"核桩号、车道、原分缺项和评分版本，异常项再申请原档",
              "无需等待即可列疑点，缺独立原件时不能排除采集误差"),
             ("同步调档",days,"发起影像和原始记录调取，等待期间并行做表内筛查，收到后回算和同桩复测",
              "可追溯采集和换算误差，需预留调档与复验时间"))
    count=0
    for group in groups.values():
        exemplar=next(iter(group.values()))[0]
        view={k:exemplar[k] for k in _REF if k in exemplar and k not in ("行号","原表行号","文件物理行号","方向","长度m")}
        paired=all(len(group[d])==1 for d in _DIRECTIONS)
        for d in _DIRECTIONS:
            candidates=group[d]
            view[d+"行号"]="、".join(str(z.get("行号","")) for z in candidates) or None
            view[d+"记录数"]=len(candidates)
            view[d+"PQI状态"]=("未见对应记录" if not candidates else "同向重复待核" if len(candidates)>1
                            else "缺测或无效" if _score(candidates[0],"PQI") is None else "有值")
        view["其他方向行号"]="、".join(str(z.get("行号","")) for k,v in group.items() if k not in _DIRECTIONS for z in v) or None
        for m in ("PQI","PCI","RQI"):
            delta=None
            if paired:
                a,b=(group[d][0] for d in _DIRECTIONS)
                scores=[_score(r,m) for r in (a,b)]
                if None not in scores and _basis(a,m)==_basis(b,m):
                    delta=Decimal(str(scores[0]))-Decimal(str(scores[1]))
            view["上行"+m+"减下行"]=delta
        count+=view["上行PQI减下行"] is not None
        for path,wait_days,steps,tradeoff in options:
            out.append(dict(view,核查项="方向偏差排查",路径=path,全案工时上限=hours,
                            调档等待工作日=wait_days,首轮范围=first or "双向核查，顺序未指定",排查步骤=steps,取舍依据=tradeoff))
    notes.append(f"共{len(groups)}个定位组，PQI同址同口径可作差{count}组。若只需先报疑点，选表内先查，核设备、口径、重复与缺测。"
                 f"需区分采集误差和真实差异时，优先同步调档，等待{wait}，期间并行初核。核原始记录后若差异消失，先查数据处理。"
                 "若校准后同点复测差异仍在，再按方向查结构、轴载与干预史。")
    warnings.append("工序耗时及班组未核，时间上限不能证明两套方案均可按期完成。")


def _constraints(rows,out,notes,warnings):
    for r in rows:
        view={k:r[k] for k in _REF if k in r}
        def state(field, action):
            return field+("有登记，核原件及范围" if _text(r.get(field)) else "待核，"+action)
        cols={m:_score(r,m) for m in ("PCI","PQI","RQI")}
        out.append(dict(view,**cols,核查项="延迟处置约束",原表构造物=_text(r.get("构造物")) or None,
                        构造物核验=state("沿线构造物清单","核桥涵位置和相交作业面"),
                        承载核验=state("桥涵承载能力","调结构检测与限载记录"),
                        交通核验=state("交通量","按方向配对交通量、重车比例和增长年距"),
                        资金核验=state("资金安排","核净工程量、已占额度及可用窗口"),
                        处置核验=state("病害处置史","核病害跟踪与历次维修记录"),
                        可开工=None,提前条件="现场发现安全风险先报有权岗位复核。无紧急风险时按发展速度、交通和预算比较延期代价"))
    notes.append(f"逐段核查{len(rows)}条。构造物列只描述所在单元，不能代替沿线构造物清单及承载检测。"
                 "建议先安排病害与桥涵联合核查，现有路况分数不足以认定必须提前施工。若复测确认病害发展或承载风险，优先复核提前处置并核保通和资金。"
                 "风险稳定时可比较跟踪和分期安排，核清期限与资金后再确定窗口。")
    warnings.append("缺维修凭据不能推定从未维修，资金缺口亦不能由分数倒算。")


def analyze_investigation(original,rows,*,followups=(),instructions=""):
    text=_replay(original,followups)
    turns=text.splitlines()
    out,notes,warnings=[],[],[]
    if not rows or not turns or len(rows)>20000 or turns[-1].startswith(("只列","仅列","取消排查")):
        return _result([],[],[])
    if (any(k in text for k in ("方向","双向","上下行")) and any(k in text for k in ("归因","数据质量"))
            and any(k in text for k in ("排查","路径","调档","原始影像"))):
        _pairs(turns,rows,out,notes,warnings)
    if any(k in text for k in ("提前处置","延迟处置","推迟处置")) and "约束" in text:
        _constraints(rows,out,notes,warnings)
    return _result(out,notes,warnings)
