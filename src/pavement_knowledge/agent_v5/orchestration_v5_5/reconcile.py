"""Reconcile two supplied sources without promoting a user's scenario to measured data."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re

from .scope import _station

_K = r"[Kk]\d{1,7}(?:\+\d{1,3}(?:\.\d+)?|\.\d+)?"
_PAIR = re.compile(f"({_K})\\s*(?:到|至|[-—~～])\\s*({_K})")
_OBS = re.compile(r"(横缝|纵缝|裂缝|坑槽|沉陷|车辙|修补|破损)(?:长度|数量|面积|深度)?\s*"
                  r"(\d{1,10}(?:\.\d{1,5})?)\s*(平方米|米|厘米|毫米|m²|㎡|m2|mm|cm|m|处|个)")
_UNITS = {"平方米":"m²","㎡":"m²","m2":"m²","米":"m","厘米":"cm","毫米":"mm"}
_REGISTER = re.compile(r"(?:病害)?台账(?:记录|数据)?\s*[:：]")
_FIELD = re.compile(r"(?:分项)?(?:检测|调查|巡检)(?:结果|数据|记录)?\s*[:：]")
_DEDUCTION = re.compile(r"(?:其中|有|扣除|剔除|减去)\s*(\d{1,10}(?:\.\d{1,5})?)\s*(平方米|米|厘米|毫米|m²|㎡|m2|mm|cm|m|处|个)")
_EXPLICIT = re.compile(r"(?:剔除|扣除|去重|减去)")
_ROUTES = re.compile(r"(?<![A-Za-z0-9])(?:G|S)\d{1,6}(?!\d)",re.I)


def _unit(label):
    return _UNITS.get(label,label)


def _start(applicable):
    return dict(applicable=bool(applicable),complete=False,rows=[],warnings=[],summary="",evidence={})


def _parts(body):
    spans=list(_PAIR.finditer(body))
    for pos,m in enumerate(spans):
        lo,hi=(_station(s,None) for s in m.groups())
        if hi<=lo:
            raise ValueError("倒置或零长区间。")
        tail=body[m.end():spans[pos+1].start() if pos+1<len(spans) else None]
        for ob in _OBS.finditer(re.split(r"[；;。\n]",tail,1)[0]):
            yield (lo,hi,ob[1],_unit(ob[3])),Decimal(ob[2])


def _read(body):
    lookup=defaultdict(list)
    for key,val in _parts(body):
        lookup[key].append(val)
    return lookup


def _single(vals):
    return vals[0] if len(vals)==1 else None


def _compatible_scope(message, reference):
    """An explicit qualifier must resolve to one known scope."""
    for pattern in (_ROUTES, r"上行|下行|全幅", r"[A-Z一二三四五六七八九0-9]车道"):
        supplied = set(re.findall(pattern, message.upper()))
        if supplied and (len(supplied) != 1 or supplied != set(re.findall(pattern, reference.upper()))):
            return False
    return True


def _register_turns(followups):
    """Global undo consumes one turn. A named deduction undo consumes only a register edit."""
    active=[]
    for msg in followups:
        cmd=msg.strip("。 ")
        if cmd in {"恢复原始条件","撤销全部变更","恢复原方案"}:
            active.clear()
            continue
        undo=re.fullmatch(r"(?:撤销|取消|撤回)(?:上次|上一轮|刚才|上一次)的?(?:台账)?(扣除|扣重|去重|剔除|减去|变更|修改|调整|补充)?",cmd)
        if not undo:
            active.append(msg)
            continue
        if undo[1] in {"扣除","扣重","去重","剔除","减去"}:
            for i in range(len(active)-1,-1,-1):
                if "台账" in active[i] and _EXPLICIT.search(active[i]):
                    active.pop(i)
                    break
        elif active:
            active.pop()
    return dict.fromkeys(active)


def _edits(followups,ledger,warnings,question):
    updates={}
    for msg in _register_turns(followups):
        if "台账" not in msg or not _EXPLICIT.search(msg):
            continue
        if not _compatible_scope(msg,question):
            warnings.append("补充台账的路线、方向或车道与原清单不能唯一对应，未扣重。")
            continue
        item=list(_parts(msg))
        cut=list(_DEDUCTION.finditer(msg))
        if (len(item)==len(cut)==1 and "重复" in msg and
                not re.search("不(?:要|再)?(?:扣除|剔除|减去|去重)|暂缓|撤销|取消",msg)):
            key,origin=item[0]
            diff=Decimal(cut[0][1])
            if (_unit(cut[0][2])==key[-1] and 0<diff<=origin and _single(ledger.get(key,[]))==origin
                    and key not in updates and (key[-1] not in {"处","个"} or int(diff)==diff)):
                updates[key]=diff
                continue
            if key in updates:
                updates[key]=None
        warnings.append("台账变更的区间、原数、单位或重复量不能唯一核对，相关项保留原账待核。")
    return updates


def compare_registers(question,rows,*,followups=(),instructions=""):
    """Join on interval, distress and original unit. Duplicate observations never collapse."""
    field=_FIELD.search(question)
    ledger=_REGISTER.search(question)
    out=_start(field and ledger and _PAIR.search(question))
    if not out["applicable"]:
        return out
    if (len(set(_ROUTES.findall(question)))>1 or len(set(re.findall("上行|下行|全幅",question)))>1
            or len(set(re.findall("[A-Z一二三四五六七八九0-9]车道",question)))>1):
        out["warnings"].append("两组记录涉及不同路线、方向或车道，请分开给出同口径的两份清单。")
        return out
    left,right=sorted((field,ledger),key=lambda m:m.start())
    first=_read(question[left.end():right.start()])
    second=_read(question[right.end():])
    a,b=(first,second) if left==field else (second,first)
    if not a or not b:
        out["warnings"].append("未识别到可按同一区间、病害和单位配对的两份数量清单。")
        return out
    edits=_edits(followups,b,out["warnings"],question)
    missing=differences=0
    changes=[]
    for key in sorted(set(a)|set(b)):
        lo,hi,kind,unit=key
        x,y=_single(a[key]),_single(b[key])
        deducted=edits.get(key) or Decimal(0)
        z=y-deducted if y is not None else None
        d=z-x if None not in (x,z) else None
        if d is None:
            missing+=1
            state="同键多条，待核" if max(len(a[key]),len(b[key]))>1 else "缺配对记录或单位不一致"
        elif d:
            differences+=1
            state="台账较多，复查重复或检测遗漏" if d>0 else "台账较少，复查漏录或检测重复"
            changes.append(f"[{lo:g},{hi:g})米{kind}{d:+f}{unit}")
        else:
            state="扣重后相同" if deducted else "同量"
        row={"起点m":lo,"终点m":hi,"指标":kind,"单位":unit,
             "检测数":x,"台账原数":y,"扣重":deducted,"台账复核数":z,"差值":d,
             "状态":state,"复核优先": "是" if d!=0 else "否","来源":"用户提供的检测与台账对照，未回写"}
        out["rows"].append({k:float(v) if isinstance(v,Decimal) else v for k,v in row.items()})
    if missing:
        out["warnings"].append("未配对或同键多条的项目单列，不按零相减。")
    ncut=sum(bool(amount)for amount in edits.values())
    out["summary"]=(f"按台账复核数减检测数，共核对{len(out['rows'])}项，按补充说明扣重{ncut}项，"
                    f"仍有差异{differences}项，无法配对{missing}项。"
                    +("差异为"+"、".join(changes[:8])+("等，详见表。" if len(changes)>8 else "。") if changes else "")
                    +"漏录、重复或计量边界问题待核。优先在差异段核对原始病害编号、图像和分界，仍无法对齐再补测。")
    out["evidence"]=dict(comparisons=len(out["rows"]),differences=differences,unpaired=missing,deductions=ncut)
    out["complete"]=not out["warnings"]
    return out


def compare_positions(question,rows,*,followups=(),instructions=""):
    """Report distance to measured intervals, never to an unobserved distress point."""
    out=_start(rows and "距离" in question and re.search("桥涵|桥梁|构造物",question))
    if not out["applicable"]:
        return out
    reference = " ".join(str(rows[0].get(k) or "") for k in ("路线","方向"))
    points=set()
    for msg in (question,*followups):
        for line in re.split(r"[。；;\n]",msg):
            if not re.search("构造物|桥涵|桥梁",line):
                continue
            # Exclude both endpoints of the requested corridor.
            values=set(_station(m.group(),None) for m in re.finditer(_K,_PAIR.sub("",line)))
            if values:
                if not _compatible_scope(msg,reference):
                    out["warnings"].append("构造物点位与检测记录的路线或方向不一致，未计算距离。")
                    return out
                points=values
    group={tuple(r.get(k) for k in ("路线","管理段","地区","方向")) for r in rows}
    if not points or len(group)!=1:
        out["warnings"].append("缺少可唯一绑定到本路线和方向的构造物点位，暂不划分近远。")
        return out
    for r in rows:
        lo,hi=r.get("起点m"),r.get("终点m")
        if lo is None or hi is None or lo==hi:
            out["warnings"].append("有区间缺少有效起讫桩，未计算距离。")
            continue
        lo,hi=sorted((lo,hi))
        distances={p:max(0,lo-p,p-hi) for p in points}
        nearest=min(distances.values())
        loc="、".join(f"{p:g}"for p in sorted(points)if distances[p]==nearest)
        row={k:r[k]for k in ("行号","原表行号","年份","路线","方向","车道","起点m","终点m")if k in r}
        row.update({"最近构造物桩号m":loc,"最近区间距离m":nearest,"位置依据":"用户陈述，待核",
                    "水损害位置":"待核","关联结论":"仅为几何下界"})
        out["rows"].append(row)
    out["summary"]=(f"用户提供{len(points)}处点位。已算{len(out['rows'])}段至最近点位的最小桩距，"
                    "点在区间内或端点时下界为0。裂缝记录不能定位水损害，须另核病害坐标与近远分界。")
    out["evidence"]={"points":len(points),"candidate_intervals":len(out["rows"]),"damage_join_verified":False}
    return out
