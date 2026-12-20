"""Ordinal review priorities within measured cohorts. No construction or approval decisions."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from decimal import Decimal
import re


def layers(pairs):
    """Longest weakly increasing chain of distinct pairs ending at each pair, O(n log n).

    A lower score signals earlier review. The first layer has no measured alternative
    at or below both scores with at least one strict inequality. Equal pairs share a layer.
    """
    tails, result = [], {}
    for pair in sorted(set(pairs)):
        y = pair[1]
        pos = bisect_right(tails,y)
        if pos == len(tails):
            tails.append(y)
        else:
            tails[pos] = y
        result[pair] = pos+1
    return result


def joint_priority(text, rows, output, cohort, basis):
    """Partition by year, all cohort dimensions and both scales before sorting."""
    scale = "规模复核" in text or "维持原规模" in text
    axes = ("PCI","PQI") if "PQI" in text and "RQI" not in text else ("PCI","RQI")
    groups = defaultdict(list)
    for i,(item,raw) in enumerate(zip(output,rows,strict=True)):
        item["联核批次"] = None
        item["联核指标"] = "、".join(axes)
        item["复核理由"] = "缺少两项齐全、同口径且可区分的同组对照"
        if scale:
            item.update(规模复核="保留待核，未形成降级依据",可释放万元=None)
        if all(item.get(f+"低值位次") for f in axes):
            key = (cohort(raw),raw.get("年份"),*(basis(raw,f) for f in axes))
            groups[key].append(i)
    queues = []
    for members in groups.values():
        points = {i:tuple(output[i][f] for f in axes) for i in members}
        depth = layers(points.values())
        if len(depth)<2:
            continue
        highest = max(depth.values())
        for i,pair in points.items():
            item = output[i]
            tier = item["联核批次"] = depth[pair]
            item["复核理由"] = ("无另一可比段两项均不高且至少一项更低" if tier==1 else
                                "先核两项均不高且至少一项更低的同组段")
            if scale:
                if tier==1 or item.get("交叉复核"):
                    item["规模复核"]="暂维持原规模待核，优先核病害范围、深度和结构"
                elif tier==highest:
                    item["规模复核"]="可核查推迟条件，须排除结构、安全及发展性病害并复核下周期风险"
                else:
                    item["规模复核"]="复查局部处治或降级条件，核实结构与工法后再调规模"
        queues.append(members)
    details = ""
    if len(queues)==1 and len(queues[0])<=15:
        queue=defaultdict(list)
        for i in queues[0]:
            item=output[i]
            queue[item["联核批次"]].append(str(item.get("行号","待核行")))
        details="初筛顺序为"+" → ".join("、".join(queue[k]) for k in sorted(queue))+"，同批并列。"
    if queues:
        details=f"按{axes[0]}和{axes[1]}分批复核。两项均不高且至少一项更低的路段先核，逐层取出，并列不强排。"+details
    else:
        details="缺少同年、同方向且两项均可比的不同分数组合，未排联核批次。"
    if "覆盖" in text:
        details+="覆盖行数仅反映工作量。逐段对照受益清单，未覆盖的首批段优先转入下期核查，不能由总行数指定受益桩号。"
    if scale:
        details+="同批先核实际破损及安全风险。可释放额按各段原安排扣除调整后投入和必要过渡维护费，缺量价的段保持待核。"
    return details


def continuous_review(rows, output, cohort, basis, number):
    """Consecutive rows share a queue only if their strata, evidence, status and ends agree."""
    segments = defaultdict(list)
    for i,(raw,item) in enumerate(zip(rows,output,strict=True)):
        a,b=number(raw.get("起点m")),number(raw.get("终点m"))
        item.update(复核区段=None,区段起点m=None,区段终点m=None,区段记录数=None)
        item["复核条件"]="空间或属性缺失，单独复查"
        if a is None or b is None or b<=a or not raw.get("年份") or not raw.get("路线") or not raw.get("方向"):
            continue
        key=(cohort(raw),raw["年份"],*(basis(raw,f) for f in ("PCI","RQI")))
        segments[key].append((a,b,i))
    runs=[]
    overlaps=set()
    for members in segments.values():
        ordered=sorted(members)
        # The furthest end can belong to a segment surrounding several shorter ones.
        frontier=owner=None
        for a,b,i in ordered:
            if frontier is not None and a<frontier:
                overlaps.update((owner,i))
            if frontier is None or b>frontier:
                frontier,owner=b,i
        last=None
        for a,b,i in ordered:
            if i in overlaps:
                output[i]["复核条件"]="同组桩号重叠，先核原表范围"
                last=None
                continue
            item=output[i]
            diffs=[item[k+"年均变化"] for k in ("PCI","RQI") if k+"年均变化" in item]
            if len(diffs)<2:
                label="补齐同桩前期或缺项，再定优先级"
            elif max(diffs)<0:
                label="两项均下降，优先核病害及弯沉"
            elif min(diffs)<0:
                label="单项下降，分项复查"
            else:
                label="未见两项下降，保留跟踪"
            if last!=(a,label,item.get("结构核验")):
                runs.append([])
            runs[-1].append((a,b,item))
            item["复核条件"]=label
            last=(b,label,item.get("结构核验"))
    first=[]
    for index,run in enumerate(runs,1):
        start,end=run[0][0],run[-1][1]
        key=f"R{index:04d}"
        for _,_,item in run:
            item.update(复核区段=key,区段起点m=start,区段终点m=end,区段记录数=len(run))
        if item["复核条件"]=="两项均下降，优先核病害及弯沉":
            first.append(f"{key}（{item['年份']}年{item['方向']}，[{start:g},{end:g})米）")
    detail=("其中两项均下降的有"+str(len(first))+"段，先核"+"、".join(first[:3])+
            ("等，详见表中区段起终点。" if len(first)>3 else "。")) if first else ""
    if overlaps:
        detail+=f"另有{len(overlaps)}条范围重叠，未拼入复核区段。"
    return (f"同年同类同向相接且复核条件相同的记录共划为{len(runs)}个复核区段。{detail}"
            "先核同桩PCI和RQI均下降的区段，再查单项下降和前期缺口。前期记录仅作对照，方向间不合并。"
            "结构与病害深度核实后再筛预防性措施，复核区段不能直接作为养护边界。")


def _declared_amount(messages,field):
    """Only accept explicit monetary declarations with units. Zero remains a real amount."""
    for text in reversed(messages):
        for clause in reversed(re.split("[，。；,;\\n]",text)):
            if field not in clause:
                continue
            m=re.fullmatch(r".{0,50}"+field+r"(?:改为|调整为|是|为|取)?\s*(\d{1,9}(?:\.\d{1,4})?)\s*万元\s*",clause)
            return Decimal(m[1]) if m else None
    return None


def emergency(messages):
    cap=_declared_amount(messages,"预留资金上限")
    need=_declared_amount(messages,"应急净需求")
    note=("先查现场险情、通行影响及处置时限。仅有表面评分无法确认应急追加，"
          "有直接风险证据时先核必要的临时保通费用，再核永久处治。")
    if cap is None:
        return note+"未确认可调预留资金上限，待核净需求和可用余额。"
    note+=(f"按所报预留资金上限{cap}万元，实际可调额还受用途和余额限制。"
           f"若净需求不超过{cap}万元且可用余额充足，可先用预留。"
           f"超过上限时，其他项目的挤占下界为净需求减{cap}万元，最低取零。")
    if need is not None:
        note+=f"按净需求{need}万元，尚须另筹至少{max(need-cap,Decimal(0))}万元。"
    return note+"先比对可顺延项目的延期损失和追加应急成本，保留安全必需及用途锁定的资金。"
