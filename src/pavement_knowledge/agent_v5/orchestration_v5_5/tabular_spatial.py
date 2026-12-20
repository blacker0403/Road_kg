"""Local spatial comparisons. Keep declared scenarios apart from measured records."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from statistics import fmean, pstdev

_WINDOW = re.compile(r"前后各\s*([一二两三四五六七八九十]|\d+)\s*(?:个)?(?:记录|观测|检测|相邻)?(?:点|值|段|条)")
_PART = re.compile(r"([\w-]*?\d+)\s*(?:需|须|要)?按\s*(\d+(?:\.\d+)?)\s*[%％]\s*(?:的)?长度")
_RAMP = re.compile(r"K(\d+)\+(\d{1,3})\s*(?:至|到|[-~—])\s*K(\d+)\+(\d{1,3})(?!\d)")


def local_window(text):
    if "标准差" not in text or "相邻" not in text or "突变" not in text:
        return None
    matches = _WINDOW.findall(text)
    if not matches:
        return 0
    n = matches[-1].replace("两", "二")
    return int(n) if n.isdecimal() and len(n) < 3 else "零一二三四五六七八九十".find(n)


def _by(rows, keys):
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r.get(k) for k in keys)].append(r)
    return groups.values()


def _runs(rows, dimensions):
    """Partition by group and interrupt a window at every gap, overlap or duplicate."""
    for group in _by(rows, dimensions):
        counts = defaultdict(int)
        for r in group:
            counts[r.get("起点m")] += 1
        valid = [r for r in group if r.get("起点m") is not None and r.get("终点m") is not None]
        run = []
        for r in sorted(valid, key=lambda row: row["起点m"]):
            if run and run[-1]["终点m"] != r["起点m"]:
                yield run
                run = []
            if r["终点m"] <= r["起点m"] or counts[r["起点m"]] > 1:
                if run:
                    yield run
                run = []
            else:
                run.append(r)
        if run:
            yield run


def adjacent_screen(data, n, fields, dimensions, units, warnings):
    """For a boundary, compare |right-left| with population SD of the n+n observations."""
    if not 1 <= n <= 50:
        warnings.add("请明确标准差窗口的前后点数，未回退到其他判据。")
        return [], "未设定可核对的窗口。", {"candidates": 0, "windows": 0}
    tested = boundaries = 0
    candidates = []
    for run in _runs(data, dimensions):
        if not run[0].get("方向") or not run[0].get("年份"):
            continue
        boundaries += max(0, len(run)-1)
        for i in range(n, len(run)-n+1):
            left, right = run[i-1], run[i]
            window = run[i-n:i+n]
            for f in fields:
                values = [r.get(f) for r in window]
                bases = ("路面", units[f], "PCI口径") if f == "PCI" else ("路面", units[f])
                if None in values or any(len({r.get(k) for r in window}) != 1 for k in bases):
                    continue
                tested += 1
                sigma = pstdev(values)
                delta = round(right[f] - left[f], 9)
                if abs(delta) <= sigma or math.isclose(abs(delta), sigma, abs_tol=1e-12, rel_tol=1e-12):
                    continue
                candidates.append({"类型": "相邻突变候选", **{k: left[k] for k in dimensions if k in left},
                                   "行号": left["行号"] + "、" + right["行号"], "指标": f,
                                   "起点m": left["起点m"], "分界桩m": right["起点m"], "终点m": right["终点m"],
                                   "前段值": left[f], "后段值": right[f], "后段减前段": delta, "绝对变化": abs(delta),
                                   "窗口行号": "、".join(r["行号"] for r in window),
                                   "窗口均值": round(fmean(values), 8), "窗口标准差": round(sigma, 8),
                                   "复核原因": "相邻上升" if delta > 0 else "相邻下降",
                                   "待查事项": "仪器精度、采集遗漏、分段或现场变化，原因未定"})
    if not tested:
        warnings.add("无完整窗口，不能据此判定不存在突变。")
    distinct = len({tuple(row.get(k) for k in (*dimensions, "分界桩m")) for row in candidates})
    note = (f"按新条件，以同年、同路线及管理范围、同方向、同车道、同路面的相接桩号分界为中心，前后各{n}点，"
            f"含边界两段。逐项按{2*n}个观测值的总体标准差计算，严格要求相邻绝对差大于该标准差。"
            f"共{tested}个有效指标窗口，候选{len(candidates)}项，涉及{distinct}个分界。缺值、断段或不足完整窗口时不列入。"
            "此处将均值标准差按窗口内各值围绕均值的标准差理解，未据此认定病因。")
    return candidates, note, {"window_each_side": n, "windows": tested, "boundaries": boundaries,
                              "candidates": len(candidates), "candidate_boundaries":distinct, "strict": True}


def partially_weighted(text):
    return bool("桥梁" in text and "路基" in text and re.search("并入|计入|纳入", text)
                and re.search("加权|半段|[%％]", text))


def bridge_scenario(data, text, fields, dimensions, units, warnings):
    """The pure comparison excludes every split segment; report the unassigned remainder."""
    matches = _PART.findall(text)
    if not matches:
        warnings.add("无法识别被分配的行和长度比例，未合并全表。")
        return [], "请明确按行分配的长度比例。", {}
    token, percent = matches[-1]
    fraction = float(percent)/100
    # The question is uppercased before parsing. Preserve ambiguity if two
    # source IDs differ only by case. Never attach a bare suffix to another ID.
    labels = {token}
    for prefix in ("即", "也就是", "即将", "将", "把", "请将", "请把", "假设", "其中", "行号"):
        if token.startswith(prefix):
            labels.add(token[len(prefix):])
    selected = [r for r in data if r["行号"].upper() in labels]
    if not 0 < fraction < 1 or len(selected) != 1:
        warnings.add("行标识不唯一或部分长度比例不在零至百分之百之间。")
        return [], "未作部分长度试算。", {}
    split = selected[0]
    group = [r for r in data if all(r.get(k) == split.get(k) for k in dimensions)]
    bridges = [r for r in group if "桥" in str(r.get("构造物"))]
    bases = [r for r in group if r is not split and "路基" in str(r.get("构造物"))]
    if ("路基" not in str(split.get("构造物")) or not bridges or not bases or
            any(not (r.get("长度m") and r["长度m"] > 0) for r in [*bridges, split])):
        warnings.add("分割行、桥梁、纯路基或计量长度不全，不能核定两组。")
        return [], "未作部分长度试算。", {}
    if len(bridges) > 1:
        named = [r for r in bridges if re.search(re.escape(r["行号"]) + r"(?:整段|全段)", text)]
        if not named:
            warnings.add("有多处桥梁，需指定参与重分组的整段。")
            return [], "未合并不同桥梁。", {}
        bridges = named
    parts = sorted((min(r["起点m"],r["终点m"]), max(r["起点m"],r["终点m"])) for r in [*bridges, split]
                   if r.get("起点m") is not None and r.get("终点m") is not None)
    if len(parts) != len(bridges)+1 or any(a[1] != b[0] for a,b in zip(parts,parts[1:])):
        warnings.add("分割单元与桥梁的桩号衔接关系不明确，未跨段合并。")
        return [], "请核实参与分配区间的边界。", {}
    declared = re.findall(r"(?:单元长度|改为|调整为|变为)\s*(\d+(?:\.\d+)?)\s*(?:米|M)", text)
    requested = float(declared[-1]) if declared else None
    mixed = [(r, r["长度m"]) for r in bridges] + [(split, split["长度m"] * fraction)]
    pure = [(r, r["长度m"]) for r in bases if r.get("长度m") and r["长度m"] > 0]
    assigned = math.fsum(w for _, w in mixed)
    gap = round(requested - assigned, 8) if requested is not None else None
    notes = [f"假设桥梁组按整段加{split['行号']}的{percent}%计，共{assigned:g}米。"
             f"被分割行余下{split['长度m']*(1-fraction):g}米单列，不计入纯路基组。"]
    if gap:
        warnings.add("假设目标长度与已分配长度不闭合，未补造剩余权重。")
        notes.append(f"目标{requested:g}米，目标减已分配为{gap:g}米，以下仅按已分配长度试算。")
    output = []
    for f in fields:
        refs = [r for r, _ in [*mixed, *pure]]
        if len({r.get(units[f]) for r in refs}) > 1 or (f == "PCI" and len({r.get("PCI口径") for r in refs}) > 1):
            warnings.add(f"{f}计量口径不一致，未合并。")
            continue
        def mean(group):
            valid = [(r, w) for r, w in group if r.get(f) is not None]
            denom = math.fsum(w for _, w in valid)
            value = math.fsum(r[f] * w for r, w in valid) / denom if denom else None
            formula = "+".join(f"{r[f]:g}×{w:g}" for r, w in valid)
            return denom, value, f"({formula})/{denom:g}" if denom else None
        w, x, form = mean(mixed)
        v, y, ref = mean(pure)
        delta = round(x-y, 6) if x is not None and y is not None else None
        if delta is None:
            warnings.add(f"{f}缺少一组有效分母。")
        output.append({"类型": "假设长度加权", "指标": f, "行号": "、".join(r["行号"] for r, _ in mixed),
                       "纯路基行号": "、".join(r["行号"] for r, _ in pure), "已分配长度m": assigned,
                       "待核长度m": gap, "桥梁有效长度m": w, "桥梁算式": form, "纯路基算式": ref,
                       "桥梁加权均值": round(x, 6) if x is not None else None, "纯路基有效长度m": v,
                       "纯路基均值": round(y, 6) if y is not None else None, "桥梁减纯路基": delta})
    notes.append("差值为桥梁减纯路基，未据此推定异常扣分或评定等级。")
    if re.search("异常扣分|等级评定|评定等级",text):
        warnings.add("需核定适用评价单元、扣分规则和等级界限。")
        notes.append("相邻差值不是扣分量。须核定局部扣分规则、分项汇总方法与等级界限，再按同范围比较调整前后等级。")
    notes.extend(f"{r['指标']}差值{r['桥梁减纯路基']:+g}。" for r in output if r["桥梁减纯路基"] is not None)
    stats = {"assigned_m": assigned, "gap_m": gap, "metrics": {r["指标"]:r["桥梁减纯路基"] for r in output}}
    return output, "".join(notes), stats


def ramp_comparison(data, text, fields, dimensions, warnings):
    """Compare designated intervals with directly touching control segments, not the whole route."""
    # Bind the narrower interval to its label, not the extent of the whole extract.
    candidates = [m for m in _RAMP.finditer(text) if "匝道" in text[max(0,m.start()-5):m.end()+15]]
    if not candidates:
        return "", {}
    a,b,c,d = candidates[-1].groups()
    start, end = int(a)*1000 + int(b), int(c)*1000 + int(d)
    notes, stats = [], {}
    for group in _by(data, dimensions):
        inside, neighbors = [], []
        for row in group:
            lo, hi = row.get("起点m"), row.get("终点m")
            if None in (lo, hi):
                continue
            lo, hi = sorted((lo, hi))
            if start <= lo < hi <= end:
                row["位置分类"] = "匝道"
                inside.append(row)
            elif hi == start or lo == end:
                row["位置分类"] = "相邻主线"
                neighbors.append(row)
            elif hi > start and lo < end:
                row["位置分类"] = "跨边界待核"
                warnings.add("存在跨边界单元，未拆分测值。")
        if not inside or not neighbors:
            continue
        for f in fields:
            keys = ["路面", f.removesuffix("原列")+"单位"]
            if f == "PCI":
                keys.append("PCI口径")
            if any(len({r.get(k) for r in [*inside,*neighbors]}) > 1 for k in keys):
                warnings.add(f"{f}计量口径或路面属性有差异，未合算。")
                continue
            x = [r[f] for r in inside if r.get(f) is not None]
            y = [r[f] for r in neighbors if r.get(f) is not None]
            if not x or not y:
                continue
            delta = round(fmean(x) - fmean(y), 6)
            notes.append(f"按所述桩号划分，{f}匝道{len(x)}段等权均值{fmean(x):g}，"
                         f"紧邻主线{len(y)}段等权均值{fmean(y):g}，匝道减主线为{delta:g}。")
            stats[f] = {"target_count": len(x), "control_count": len(y), "difference":delta}
    if not stats:
        warnings.add("缺少可共同对照的匝道及相邻主线实测值。")
    if re.search("成因|责任|归属|列支", text):
        warnings.add("仅凭本期指标与未经核实的历史陈述，不能核定成因、责任或列支渠道。")
    if "历年" in text and "均值" in text:
        historical = re.findall(r"历年([A-Z]{2,6})均值分别为(\d+(?:\.\d+)?)(?:和|、|与)(\d+(?:\.\d+)?)", text)
        control = re.findall(r"主线.{0,10}历年均值.{0,6}?(\d+(?:\.\d+)?)(以上|以下)", text)
        if historical and historical[-1][0] in fields and control:
            metric, first, second = historical[-1]
            threshold, side = control[-1]
            notes.append(f"用户补充的历年{metric}均值为{first}、{second}，主线为{threshold}{side}，"
                         "仅作差异线索，未给出时间序列，不能由分段均值推断逐年下降。")
        else:
            notes.append("用户补充的历年均值单列为陈述，未用作本期实测，也不能替代逐年序列。")
    notes.append("现有差异不能单独证明病因、施工责任或费用归属。")
    return "".join(notes), stats


_TOTAL_LENGTH = re.compile(r"(?:总长(?:度)?|总里程|里程共|合计长度|长度合计|全长|合计里程|共计)\s*(?:为|约|是)?\s*(\d+(?:\.\d+)?)\s*(公里|千米|KM|米|M)(?![²2])")


def check_extent(question, interval, rows, dimensions, warnings):
    """Compare like-for-like record lengths and the union of observed intervals separately."""
    notes = []
    total = _TOTAL_LENGTH.search(question)
    if not (total or interval):
        return notes
    if total:
        stated = float(total[1]) * (1000 if total[2] in ("公里","千米","KM") else 1)
        if len({tuple(r.get(k) for k in dimensions) for r in rows}) != 1:
            notes.append("涉及多个年份或空间分组，未将各组长度累加核对口述总长。")
        elif any(not r.get("长度m") or r["长度m"] <= 0 for r in rows):
            warnings.add("部分记录缺有效长度，无法核实口述总长。")
        else:
            actual = math.fsum(r["长度m"] for r in rows)
            note = f"口述总长{stated:g}米，原表记录长度合计{actual:g}米，原表减口述{actual-stated:+g}米。"
            notes.append(note)
            if not math.isclose(actual,stated,rel_tol=0,abs_tol=1e-6):
                warnings.add("口述总长与原表记录合计不一致，按原表列示，覆盖范围待核。")
    if interval:
        lo,hi = interval
        spans = sorted((min(r["起点m"],r["终点m"]),max(r["起点m"],r["终点m"]))
                       for r in rows if r.get("起点m") is not None and r.get("终点m") is not None)
        if not spans:
            return notes
        front = lo
        gaps = 0
        for a,b in spans:
            gaps += max(0,min(a,hi)-front)
            front = max(front,min(b,hi))
        gaps += hi-front
        start,end = spans[0][0],max(b for _,b in spans)
        if gaps > 1e-6 or start<lo or end>hi:
            notes.append(f"委托[{lo:g},{hi:g})米，所选记录外界[{start:g},{end:g})米。"
                         f"原表起点减委托起点{start-lo:+g}米，终点差{end-hi:+g}米，区间内未覆盖空档共{gaps:g}米。"
                         "按相交完整记录列示，空档不补算。")
            warnings.add("区间边界或覆盖存在差异，不能将委托全长作为检测长度。")
    return notes


def coverage_gaps(text, rows, dimensions, warnings):
    """Subtract each declared sample interval from one shared observation footprint."""
    if not ("覆盖" in text and "补测" in text and ("缺口" in text or "缺失" in text)):
        return [], ""
    spans = {}
    for match in _RAMP.finditer(text):
        label = re.search(r"方案([甲乙丙丁戊己庚辛壬癸A-Z]|\d+)(?:只|仅)?覆盖\s*$",text[:match.start()])
        if label:
            a,b,c,d = map(int,match.groups())
            spans[label[1]] = (a*1000+b,c*1000+d)
    if len(spans)<2:
        return [], ""
    units = {tuple(r.get(k) for k in (*dimensions[1:],"起点m","终点m")) for r in rows}
    if len(units)!=1 or None in next(iter(units))[-2:]:
        warnings.add("取样方案未对应唯一检测区间，需核实对照范围。")
        return [], ""
    lo,hi = sorted(next(iter(units))[-2:])
    if not all(lo<=start<end<=hi for start,end in spans.values()):
        warnings.add("假设取样区间超出原表单元或边界有误，未自动裁切。")
        return [], ""
    rate = re.search(r"每米\s*(\d+(?:\.\d+)?)\s*元",text)
    days = re.search(r"每段(?:需|用时)?\s*(\d+)天",text)
    window = re.search(r"窗口(?:共|为)?\s*(\d+)天",text)
    common = max(0,min(b for a,b in spans.values())-max(a for a,b in spans.values()))
    notes = [f"假设各方案共同重叠{common:g}米，各自按原区间减去取样范围列缺口。历年同桩不重复计。"]
    gaps = []
    for label,(a,b) in spans.items():
        missing = [(x,y) for x,y in ((lo,a),(b,hi)) if y>x]
        for start,end in missing:
            gaps.append({"类型":"假设覆盖缺口","方案":label,"起点m":start,"终点m":end,"补测长度m":end-start,
                         "补测费元":round((end-start)*float(rate[1]),2) if rate else None,
                         "补测天数":int(days[1]) if days else None})
        note = f"方案{label}需补测{len(missing)}段"
        if days:
            duration = len(missing)*int(days[1])
            note += f"，串行需{duration}天"
            if window:
                note += f"，窗口余量{int(window[1])-duration}天"
        notes.append(note+"。")
    return gaps,"".join(notes)
