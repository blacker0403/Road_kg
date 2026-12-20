"""A typed handoff from a semantic commission to local evidence and a release check.

The model selects a *job*, never an observation, source, threshold or conclusion.
Each job publishes a row for every input identity, even when a required fact is absent.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from decimal import Decimal

from .diagnosis import _score
from .scenario_checks import _result
from .tabular import _number, _text

TITLE="主项逐段复核"
DEFAULT="沿用本轮已有成果"
GRADE="逐段核对原表等级、弯沉与调级依据"
DEFECT="病害非零记录与暂记补调"
RUT="轮迹偏移与横向复测布点"
STRUCTURE="新旧结构弯沉对照布点"
LOTS="连续标段合分与作业衔接"
NETWORK="新增路线与既有路网字段核对"
_SCORES=("PQI","PCI","RQI","RDI","PBI","SRI","PSSI")
RANK_METRICS={f"按{k}低分与邻段复核":k for k in _SCORES}
_DEFECTS=("纵缝","横缝","坑槽")
_ID=("行号","原表行号","文件物理行号","年份","路线","管理段","地区","方向","车道","起点m","终点m")
_GROUP=("年份","路线","管理段","地区","方向","车道","路面","技术等级","评分版本","检测方法")
_MAX=4000


def offer(rows):
    """Availability uses column names, never sample values or reference answers."""
    if not rows or len(rows)>_MAX:
        return []
    columns=set().union(*(r.keys() for r in rows))
    options=[DEFAULT]
    if set(_SCORES)&columns:
        options.append(GRADE)
    if any(f+"原列" in columns or f in columns for f in _DEFECTS):
        options.append(DEFECT)
    if {"起点m","终点m"}<=columns:
        options.extend((RUT,STRUCTURE,LOTS))
    if "路线" in columns:
        options.append(NETWORK)
    options.extend(name for name,k in RANK_METRICS.items() if k in columns)
    return options if len(options)>1 else []


def required_job(requests,options,rows=None):
    """Resolve explicit paired deliverables even if the semantic choice was 'use existing'."""
    for q in reversed(requests):
        if q.startswith(("仅","只","不要","取消")):
            break
        subjects=[f for f in _DEFECTS if f in q]
        if DEFECT in options and subjects and any(k in q for k in ("暂记","先登记","归类","直接按现有分类")) and any(
                k in q for k in ("补调","补充调查","调原始","调取")):
            if rows is None or all(any(f in row or f+"原列" in row for row in rows) for f in subjects):
                return DEFECT
        if GRADE in options and "弯沉" in q and ("等级" in q or "分级" in q) and any(
                k in q for k in ("复核","核查","核对","比对")):
            return GRADE
        if LOTS in options and any(k in q for k in ("标段","合段","合并施工","连续施工")) and any(
                k in q for k in ("划分","归并","合并","合分","分散","分开")):
            return LOTS
    return None


def _base(row,job):
    return {"主项":job,**{k:row[k] for k in _ID if k in row}}


def _geom(row):
    a,b=(_number(row.get(k)) for k in ("起点m","终点m"))
    return (a,b) if a is not None and b is not None and 0<=a<b else None


def _group(row,metric=None):
    extra=(metric+"单位",metric+"口径") if metric else ("构造物",)
    return tuple(_text(row.get(k)) for k in (*_GROUP,*extra))


def _rank(job,rows,out,notes,warnings):
    field=RANK_METRICS[job]
    groups=defaultdict(list)
    for row in rows:
        groups[_group(row,field)].append(row)
    by_id={}
    for group in groups.values():
        starts,ends=defaultdict(list),defaultdict(list)
        for r in group:
            if span:=_geom(r):
                starts[span[0]].append(r)
                ends[span[1]].append(r)
        counts=Counter(s for r in group if (s:=_score(r,field)) is not None)
        ranks={}
        offset=1
        for value,n in sorted(counts.items()):
            ranks[value]=offset
            offset+=n
        for r in group:
            score=_score(r,field)
            item=_base(r,job)
            item.update(指标=field,原表分值=score,原表等级=r.get("原表"+field+"等级"),
                        组内复核位次=ranks.get(score),组内有效数=offset-1,同分条数=counts[score] if score is not None else None)
            span=_geom(r)
            bound=all(_text(r.get(k)) for k in ("年份","路线","方向"))
            if not bound:
                item["组内复核位次"]=None
            for side,lookup,pos in (("前段",ends,0),("后段",starts,1)):
                matches=lookup.get(span[pos],()) if span and bound else ()
                state=("范围字段待核" if not span or not bound else "无相接记录" if not matches
                       else "边界重复，邻段待核" if len(matches)>1 else "同口径相接")
                ref=matches[0] if len(matches)==1 else None
                other=_score(ref,field) if ref else None
                item[side+"状态"]=state
                item["相邻"+side+"行号"]=ref["行号"] if ref else None
                item[side+"分值"]=other
                item["与"+side+"差分"]=(Decimal(str(score))-Decimal(str(other))
                                          if score is not None and other is not None else None)
            item["复核建议"]=("先补测或追查原始记录" if score is None else "先补定位及口径" if not bound else
                              "本组优先复核原始分项和相邻段" if item["组内复核位次"]==1 else "保留同口径顺序对照")
            by_id[id(r)]=item
    out.extend(by_id[id(r)] for r in rows)
    first=[r for r in out if r["组内复核位次"]==1]
    notes.append(f"按{field}低分优先分组初筛，同分同位。邻段只取同向同车道同测年、端点相接的唯一记录，差分为本段减邻段。")
    if first:
        notes.append("各组首位包括"+"、".join(f"{r['行号']}为{r['原表分值']:g}分" for r in first[:6])+"。")
    warnings.append("此序用于核查表观差异。承载、病因和处治紧迫性需另核专项资料。")


def _defects(rows,out,notes,warnings):
    for field in _DEFECTS:
        if not any(field in r or field+"原列" in r for r in rows):
            continue
        found=[]
        counts=Counter()
        for r in rows:
            originals={_number(r.get(k)) for k in (field,field+"原列") if _text(r.get(k))}
            value=next(iter(originals)) if len(originals)==1 else None
            state=("冲突待核" if len(originals)>1 else "缺测" if value is None else
                   "负值待核" if value<0 else "零值" if value==0 else "有非零记录")
            counts[state]+=1
            unit=_text(r.get(field+"单位"))
            if state=="有非零记录":
                found.append(f"{r['行号']}为{value:g}{unit or '（单位待核）'}")
            entry=_base(r,DEFECT)
            entry.update(指标=field,原列值=value,原列状态=state,原列单位=unit or None,
                         暂记处理=("暂记原列，保留位置和待核标记，不据此扩展病害类型或严重度" if state=="有非零记录"
                                   else "保留零值，核调查范围" if state=="零值" else "单列待核，不能替换为零"),
                         补调处理="补调同桩原始调查表、影像、单位及分类规则，核实后另记更正依据",
                         取舍="暂记便于及时交接，补调可校核归类但需等待。影响分级或计量时先核原始资料")
            out.append(entry)
        notes.append(f"{field}原列"+"、".join(f"{label}{count}条" for label,count in counts.items())+"。")
        if found:
            notes.append("非零记录包括"+"、".join(found[:5])+"。")
    warnings.append("非零只定位原列异常线索，不能自动改判病害或推断成因。")


def _detail(job,rows,out,notes,warnings):
    for r in rows:
        item=_base(r,job)
        span=_geom(r)
        if job in (RUT,STRUCTURE):
            item.update(建议断面m=sum(span)/2 if span else None,断面性质="建议以单元中点起查，现场复位后确定",
                        原表构造物=r.get("构造物"),原表路面=r.get("路面"))
            if job==RUT:
                item.update(原表RDI=_score(r,"RDI"),对照布点="保留原测线，在左右轮迹带、轮迹边缘和车道中部按同一横向基准复测",
                            复测范围="先复测本行起终桩之间的原横断面，曲线异常处向两侧加密并与邻单元接续",
                            执行条件="核行车方向、车道基准线和横断面原曲线，对比槽深及测线横向偏移")
            else:
                item.update(原表PCI=_score(r,"PCI"),对照布点="核实加宽界线后，同桩分设原主线、接缝两侧和加宽带测点",
                            复测范围="先分开结构层与施工批次，差异段加密，接缝值不并入主线均值",
                            执行条件="需盆形对照时核多点弯沉盆，已有单点资料则同法复测。荷载、温度、季节及仪器不同先校核可比性")
        elif job==GRADE:
            for field in _SCORES:
                if field in r or "原表"+field+"等级" in r:
                    item[field]=_score(r,field)
                    item["原表"+field+"等级"]=r.get("原表"+field+"等级")
            item.update(建议调级=None,弯沉核对="缺弯沉，无法判矛盾" if _number(r.get("弯沉原列",r.get("弯沉"))) is None
                        else "另核弯沉的荷载、温度、单位和适用判据，不能与表面分数相减",
                        分级复核="保留原等级及分值，核同版评分方法、阈值端点与原始分项" if _text(r.get("原表PCI等级"))
                        else "原PCI等级未明确，须先确认分级依据，不按分数反填")
        elif job==NETWORK:
            fields=("路线","方向","起点m","终点m","长度m","路面","技术等级")
            missing=[k for k in fields if not _text(r.get(k))]
            width=_number(r.get("长度m"))
            item.update(本表待核字段="、".join(missing) or "所查字段有记录",原表长度m=width,
                        技术等级=r.get("技术等级"),路面=r.get("路面"),
                        桩差减原长米=round(span[1]-span[0]-width,6) if span and width is not None else None,
                        既有路网对照="未绑定对应底表",是否一致=None,
                        所需对照="取得路网底表版本与路线编码映射，核方向、桩号基准、断链、车道、路面类型和技术等级")
        out.append(item)
    if job==NETWORK:
        notes.append("先逐行核本表字段和桩差。既有路网需独立底表，不能用同一张表自证一致。")
        warnings.append("未绑定既有路网的对应记录及版本，本轮无法判定跨表一致。")
    elif job==GRADE:
        notes.append("逐段保留可核原分与等级，不据单项分数调级。弯沉和表面指数分开核实。")
        warnings.append("调级须核适用版本与原始计算。缺弯沉的记录无法判定结构与表面是否冲突。")
    else:
        notes.append("建议断面由各有效区间中点计算，边界和对照布点详见表。")
        warnings.append("中点仅作复测定位建议，非原始测点或规范间距，实际布设按现场条件复核。")


def _pack(rows):
    """Partition by station connectivity. Isolate every overlapping source, including nested spans."""
    def location(r):
        return (_text(r.get("项目ID")),_text(r.get("project_id")),*_group(r)[:6])
    order=sorted(range(len(rows)),key=lambda i:(location(rows[i]),_geom(rows[i]) or (float("inf"),),i))
    blocked=set()
    furthest={}
    for i in order:
        r=rows[i]
        span=_geom(r)
        if not span:
            blocked.add(i)
            continue
        a,b=span
        key=location(r)
        if (not all(_text(r.get(k)) for k in ("年份","路线","方向","路面"))
                or _text(r.get("长度m")) and (_number(r["长度m"]) is None or abs(_number(r["长度m"])-(b-a))>1e-6)):
            blocked.add(i)
        end,other=furthest.get(key,(a,None))
        if end>a:
            blocked.update((i,other))
        if b>end:
            furthest[key]=b,i
    clusters=[]
    for i in order:
        if clusters and i not in blocked:
            prev=clusters[-1][-1]
            x,y=rows[prev],rows[i]
            if (prev not in blocked and location(x)==location(y) and _group(x)==_group(y)
                    and _geom(x)[1]==_geom(y)[0]):
                clusters[-1].append(i)
                continue
        clusters.append([i])
    return clusters


def _lots(rows,out,notes,warnings,requests):
    from .worksheet import _replay
    from .worksite_limits import contraflow
    direction=contraflow(_replay(requests[0],requests[1:])) if requests else ""
    clusters=_pack(rows)
    confirmed=0
    n_borrow=0
    keyed={}
    for n,members in enumerate(clusters,1):
        left,right=_geom(rows[members[0]]),_geom(rows[members[-1]])
        a,b=left[0] if left else None,right[1] if right else None
        length=round(b-a,6) if a is not None else None
        known=_text(rows[members[0]].get("构造物")) not in {"","不详","未知","待核","冲突"}
        borrow=bool(direction and direction==rows[members[0]].get("方向"))
        n_borrow+=int(borrow)
        for j,i in enumerate(members):
            r=rows[i]
            item=_base(r,LOTS)
            if not j or not known:
                confirmed+=1
            start,stop=(a,b) if known else _geom(r) or (None,None)
            item.update(候选作业段=confirmed,作业段起点m=start,作业段终点m=stop,
                        作业段范围米=round(stop-start,6) if start is not None else None,
                        原表构造物=r.get("构造物"),原表路面=r.get("路面"),
                        组成记录数=len(members) if known else 1,合并节约元=None,
                        协同组=n,协同起点m=a,协同终点m=b,协同范围米=length,
                        结构边界="构造物同类，核工艺" if known else "构造物待核，假设相容才可共用进场",
                        交通假设=direction+"整幅封闭、对向双向通行" if borrow else "共用导改窗口待核",
                        可少进场次数=len(members)-1,计次口径="同组一次汇总，不按组成行累加",
                        合并条件="同一窗口可共用进退场及布撤时，比较固定费与连续占道增量",
                        分开条件="分批调度，核重复布撤、驻地及多次验收费用，保留独立开通窗口")
            keyed[i]=item
    out.extend(keyed[i] for i in range(len(rows)))
    saving=len(rows)-len(clusters)
    notes.append(f"按行分开共{len(rows)}条，按已核的构造物边界保留{confirmed}个候选作业段。"
                 f"若相接段工艺相容且同一窗口可共用进场，试分{len(clusters)}个协同组，较逐条进场最多减少{saving}次。"
                 f"在相同工程量下，合并净节约按{saving}乘每次可避免费用，再减新增保通、转场和协调费。"
                 "差额为正且窗口足够时优先核合并，否则分开安排。")
    if n_borrow:
        notes.append(f"对{direction}对应的{n_borrow}个组按整幅封闭、对向双向通行假设核对，"
                     "不计本幅换边，但需核对向容量、中央开口、隔离、应急通道和一次封闭时长。")
    warnings.append("结构缺失时协同组仅用于比较管理成本，实际作业面仍分列。无已核单价不报节约额，交通假设不代表许可。")


def fulfil(job,rows,*,requests=()):
    if not job or job==DEFAULT or job not in offer(rows):
        return None
    notes,out,warnings=[],[],[]
    if job in RANK_METRICS:
        _rank(job,rows,out,notes,warnings)
    elif job==DEFECT:
        _defects(rows,out,notes,warnings)
    elif job==LOTS:
        _lots(rows,out,notes,warnings,requests)
    else:
        _detail(job,rows,out,notes,warnings)
    if not out:
        return None
    for r in out:
        r["核查项"]=job
    return _result(out,notes,warnings)


def audit(receipt,rows,job):
    """Validate membership and key measures independently of the model's completion claim."""
    if not receipt or job not in offer(rows) or job==DEFAULT:
        return "未绑定主项工具"
    source=receipt.get("rows",[])
    size=len(rows)
    fields=[k for k in _DEFECTS if any(k in r or k+"原列" in r for r in rows)] if job==DEFECT else [None]
    if not size or len(source)!=size*len(fields):
        return "未逐行覆盖原表"
    if job==LOTS:
        for n,members in enumerate(_pack(rows),1):
            left,right=_geom(rows[members[0]]),_geom(rows[members[-1]])
            width=round(right[1]-left[0],6) if left and right else None
            if any(source[i].get("协同组")!=n or source[i].get("协同范围米")!=width
                   or source[i].get("可少进场次数")!=len(members)-1 for i in members):
                return "协同范围或进场次数不符"
    domain=defaultdict(list)
    if job in RANK_METRICS:
        metric=RANK_METRICS[job]
        for row in rows:
            if (value:=_score(row,metric)) is not None:
                domain[_group(row,metric)].append(value)
        for nums in domain.values():
            nums.sort()
    for index,r in enumerate(source):
        original=rows[index%size]
        if r.get("核查项")!=job or any(r.get(k)!=original.get(k) for k in _ID):
            return "主项来源键不一致"
        if job in RANK_METRICS:
            score=_score(original,metric)
            valid=all(_text(original.get(k)) for k in ("年份","路线","方向"))
            rank=bisect_left(domain[_group(original,metric)],score)+1 if score is not None and valid else None
            if r.get("组内复核位次")!=rank or r.get("原表分值")!=score:
                return "原分或复核位次与分组不一致"
        elif job==DEFECT:
            field=fields[index//size]
            if r.get("指标")!=field or "补调处理" not in r or "暂记处理" not in r:
                return "病害字段或处理路径不完整"
        elif job in (RUT,STRUCTURE):
            span=_geom(original)
            if r.get("建议断面m")!=(sum(span)/2 if span else None) or not r.get("对照布点"):
                return "复测建议范围与原区间不一致"
        elif job==NETWORK and r.get("是否一致") is not None:
            return "跨表结论缺少对应底表"
        elif job==GRADE and r.get("建议调级") is not None:
            return "没有授权的调级判据"
        elif job==LOTS and (not r.get("候选作业段") or r.get("合并节约元") is not None):
            return "标段或核价依据未核准"
    return ""
