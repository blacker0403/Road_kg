"""Compare only identified observations. A worksheet's coverage is never a survey area."""
from collections import defaultdict
from itertools import pairwise

from .decision_review import _addressable, _location
from .diagnosis import _basis, _score, _year
from .scenario_checks import _result
from .tabular import _text, _number
from .worksheet import _replay

TITLE="同址病害与指标跟踪"
_ID=("行号","原表行号","文件物理行号","年份","路线","管理段","地区","方向","车道","起点m","终点m")
_RAW=("横缝","纵缝","坑槽")
_SCORES=("PCI","PQI","RQI","RDI","PBI")


def _observed(row, name):
    cells=[_number(row[k]) for k in (name+"原列",name) if _text(row.get(k))]
    return cells[0] if cells and len(set(cells))==1 and cells[0] is not None and cells[0]>=0 else None


def _compare(old,row,provisional):
    rec={k:row[k] for k in _ID if k in row}
    rec.update(核查项="病害跟踪",前期行号=old.get("行号"),前期年份=_year(old),间隔年=_year(row)-_year(old),
               前期原表行号=old.get("原表行号"),范围状态="候选原表记录，单位待核" if provisional else "按本轮原表范围")
    score_changes=[]
    raw_changes=[]
    changes=[]
    gaps=[]
    for k in _SCORES:
        if k not in row and k not in old:
            continue
        a,b=(_score(r,k) for r in (old,row))
        value=None
        if None not in (a,b) and _basis(old,k)==_basis(row,k):
            value=round(b-a,9)
            score_changes.append(value)
        else:
            gaps.append(k)
        rec.update({k+"前值":a,k+"本值":b,k+"变化分":value})
    for k in _RAW:
        if not any(k in r or k+"原列" in r for r in (old,row)):
            continue
        a,b=(_observed(r,k) for r in (old,row))
        left,right=(_text(r.get(k+"单位")) for r in (old,row))
        value=None
        if None not in (a,b) and _basis(old,k)==_basis(row,k):
            value=round(b-a,9)
            raw_changes.append(value)
            if value>0:
                changes.append(k)
        else:
            gaps.append(k)
        rec.update({k+"前值":a,k+"本值":b,k+"原列差":value,
                    k+"单位":left if left and left==right else "单位待核" if left==right else "单位不一致"})
    rec["对照依据"]="相邻年度" if rec["间隔年"]==1 else "跨缺年端点，需先追中间批次"
    rec["不可比或缺值项"]="、".join(gaps) or "无"
    rec["病害原列增加"]="、".join(changes) or ("未见增加" if raw_changes else "无可比原列")
    if not score_changes or not raw_changes:
        rec["调查安排"]="追原始调查表及计分资料，核查缺测与口径后再比较"
    elif changes:
        rec["调查安排"]="先复核"+rec["病害原列增加"]+"位置与单位，优先加密核查"
        rec["对照依据"]+="，同步见分数下降" if min(score_changes)<0 else "，分数未降，核分类、计分及重复登记"
    elif min(score_changes)<0:
        rec["调查安排"]="分数下降且所核病害未见增加，先查其他分项、计分版本与漏记，必要时加密"
    elif gaps or rec["间隔年"]!=1:
        rec["调查安排"]="追缺失记录，再核其他病害和同口径趋势"
    else:
        rec["调查安排"]="可保留作趋势观察，复核隐蔽损伤与例行检测安排"
    return rec


def analyze_tracking(question,rows,*,followups=(),instructions="",provisional=False):
    text=_replay(question,followups)
    if (not rows or not any(k in text for k in ("病害","横缝","纵缝","坑槽"))
            or not any(k in text for k in ("跟踪","追踪","加密调查","跨年变化","跨年对照"))
            or "撤销对象待核" in text or text.splitlines()[-1].startswith(("只列","仅列","不要","不再"))):
        return _result([],[],[])
    by_site=defaultdict(lambda:defaultdict(list))
    out=[]
    def pending(r,reason):
        out.append(dict({k:r[k] for k in _ID if k in r},核查项="病害跟踪",对照依据=reason,
                        范围状态="桩号单位待核" if provisional else "按本轮原表范围",
                        调查安排="调原始批次补核，同址配对前不判断增减"))
    for r in rows:
        if not _addressable(r) or r.get("knowledge_kind")=="model_prediction":
            pending(r,"定位或实测依据不足")
            continue
        key=(_text(r.get("项目ID")),_text(r.get("project_id")),_location(r))
        by_site[key][_year(r)].append(r)
    for years in by_site.values():
        ordered=sorted(years)
        connected=set()
        for a,b in pairwise(ordered):
            if len(years[a])!=1 or len(years[b])!=1:
                continue
            out.append(_compare(years[a][0],years[b][0],provisional))
            connected.update((a,b))
        for year in sorted(set(ordered)-connected):
            for row in years[year]:
                pending(row,"同年记录重复" if len(years[year])>1 else "无可配对的另一观测期")
    count=sum("前期年份" in r for r in out)
    notes=["只对同一定位的原表记录核对，变化取本期减前期。病害按原列分别列差，单位缺失时只比原数，不换算工程量。"]
    if not provisional:
        notes.append(f"共{count}对跨期记录，单期和重复批次另列。")
    for item in (r for r in out if "前期年份" in r):
        values=[f"{k}{item[k+suffix]:+g}" for fields,suffix in ((_SCORES,"变化分"),(_RAW,"原列差"))
                for k in fields if item.get(k+suffix) is not None]
        notes.append(f"{item['前期行号']}至{item['行号']}，"+("、".join(values) or "缺可比数值")+"。"+item["调查安排"]+"。")
        if len(notes)>=5:
            break
    warn=["记录波动不能证明病因。复核同址影像、检测设备、维修范围及检测先后，确认后再定调查频次。"]
    if provisional:
        warn.append("桩号单位待核，仅对照候选记录。实际调查范围及工作单覆盖量待核，不据此下达任务。")
    return _result(out,notes,warn)
