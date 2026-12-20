"""Comparisons are descriptive. Keep references to source observations and distinct units."""
from __future__ import annotations

import re

from .tabular_plan import compile_plan
from .station_anchors import verify as verify_station_anchors
from collections import defaultdict


COMMON_BASIS = ("口径", "检测方法", "评分版本", "检测单位", "检测机构")


def basis_keys(field):
    name = field.removesuffix("原列")
    return (*COMMON_BASIS, name+"单位", name+"口径", name+"检测方法", name+"评分版本")


def mixed_basis(rows, field):
    if len(rows) < 2:
        return False
    first = rows[0]
    return any(any(r.get(k) != first.get(k) for r in rows) for k in basis_keys(field))


def ledger_requested(text):
    return bool(re.search("统一编号|段落台账|构造物.{0,15}(?:合并整理|重叠|漏段|去重)", text))


def structure_ledger(rows, dimensions, fields, warnings):
    """A sweep over half-open intervals; nested segments do not create false gaps."""
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        a, b = row.get("起点m"), row.get("终点m")
        # Unknown boundaries never deduplicate.
        key = (min(a, b), max(a, b)) if None not in (a, b) else (None, len(groups), id(row))
        groups[tuple(row.get(d) for d in dimensions)][key].append(row)
    result = []
    for intervals in groups.values():
        frontier = previous = None
        for key, members in sorted(intervals.items(), key=lambda item: (item[0][0] is None, item[0][:2])):
            row = dict(members[0])
            row.update({"类型": "段落台账", "行号": "、".join(r["行号"] for r in members),
                        "统一编号": f"SEG-{len(result)+1:04d}", "原记录数": len(members)})
            for k in ("原表行号", "文件物理行号"):
                if any(k in r for r in members):
                    row[k] = "、".join(str(r[k]) if r.get(k) not in (None, "") else "未提供" for r in members)
            conflicts = []
            basis = dict.fromkeys(k for r in members for k in r
                                  if k in COMMON_BASIS or k.endswith(("单位", "口径", "检测方法", "评分版本")))
            for k in ("构造物", "长度m", "路面", "技术等级", *basis, *fields):
                values = [r.get(k) for r in members]
                if len(set(values)) > 1:
                    conflicts.append(k)
                    row[k] = "、".join(f"{r['行号']}={v if v not in (None, '') else '未提供'}"
                                      for r, v in zip(members, values))
            if conflicts:
                row["冲突列"] = "、".join(conflicts)
                warnings.add("同区间存在冲突，保留各原值，未裁定采用值。")
            if key[0] is None:
                row["衔接"] = "未知"
                warnings.add("部分记录缺少起终桩，未计入去重覆盖。")
            else:
                start, end = key
                row["新增覆盖m"] = round(end - max(start, min(end, frontier)), 8) if frontier is not None else end - start
                row["长度闭合差m"] = (round(row["长度m"] - (end-start), 8)
                                     if isinstance(row.get("长度m"), (int, float)) else None)
                row["桩差m"] = end-start
                if frontier is not None:
                    row["与前段间距m"] = round(start - frontier, 8)
                    row["衔接"] = "连续" if start == frontier else "断开" if start > frontier else "重叠"
                    if start == frontier and previous.get("构造物") != row.get("构造物"):
                        row["构造物衔接"] = f"{previous.get('构造物') or '未知'}→{row.get('构造物') or '未知'}"
                if frontier is None or end > frontier:
                    frontier, previous = end, row
            result.append(row)
    return result


def cumulative(group, fields, warnings):
    """Net decline = first minus last, over the elapsed years between actual observations."""
    years = [r.get("年份") for r in group]
    if len(group) < 2 or len(set(years)) != len(years) or not all(isinstance(y, int) for y in years):
        return
    series = sorted(group, key=lambda r: r["年份"])
    for f in fields:
        keys = ("构造物", "路面", *basis_keys(f))
        if any(len({r.get(k) for r in group}) > 1 for k in keys):
            continue
        valid = [r for r in series if r.get(f) is not None]
        if len(valid) < 2:
            warnings.add(f"{f}可比年份不足，无法算累计变化。")
            continue
        first, last = valid[0], valid[-1]
        elapsed = last["年份"] - first["年份"]
        decline = first[f] - last[f]
        last[f + "基年"] = first["年份"]
        last[f + "基期行号"] = first["行号"]
        last[f + "累计劣化"] = round(decline, 8)
        last[f + "年均退化"] = round(decline / elapsed, 6)


def describe_comparisons(output, fields, question, warnings):
    notes = []
    if not output:
        if not compile_plan(question,fields).all_valid and re.search("为空|空白|缺测|缺项|缺失", question) and not any("未提供字段" in w for w in warnings):
            notes.append("符合筛选条件的缺项0条。")
        return notes
    if output[0]["类型"] == "段落台账":
        total = sum(r.get("新增覆盖m", 0) for r in output)
        first,last=output[0]["统一编号"],output[-1]["统一编号"]
        merged=sum(r["原记录数"]-1 for r in output)
        notes.append(f"段落台账统一编号{first}至{last}，同区间归并{merged}条，原行号保留。"
                     f"按年度、路线、方向、车道分别核对，桩号区间去重覆盖{total:g}米。")
        joins=[r for r in output if r.get("构造物衔接")]
        for r in joins[:3]:
            notes.append(f"{r['统一编号']}在{min(r['起点m'],r['终点m']):g}米处衔接，{r['构造物衔接']}。")
        if len(joins)>3:
            notes.append(f"其余{len(joins)-3}处见台账构造物衔接列。")
    if re.search("相邻(?!年|期)", question) and not any(r.get("衔接") == "连续" for r in output):
        warnings.add("无同年同方向同车道且桩号相接的相邻段，不能作相邻比较。")
    if "距离" in question and re.search("构造物|桥涵|桥梁", question):
        warnings.add("缺少独立核验的目标病害与构造物位置配对，不能据普通裂缝值判定距离。")
    if re.search("累计劣化|累计退化|退化速率|衰减速率", question):
        notes.append("累计劣化按基期减末期计算，负值表示净改善，年均退化按实际间隔年数折算。")
        count = sum(any(f + "累计劣化" in r for f in fields) for r in output)
        if count == 1 and "排序" in question:
            notes.append("仅1个可比区间，不能作区间间优先级比较。")
    changes = sorted({r["属性变更"] for r in output if r.get("属性变更")})
    if changes:
        notes.append("存在属性变更，可比性受限：" + "、".join(changes[:3]) + "。")
        locations = [r for r in output if r.get("属性变更") and r.get("前期年份") and r.get("年份")
                     and r.get("起点m") is not None and r.get("终点m") is not None]
        for r in locations[:3]:
            notes.append(f"{r.get('前期行号','')}至{r.get('行号','')}（{r['前期年份']}至{r['年份']}年，"
                         f"[{r['起点m']},{r['终点m']})米）{r['属性变更']}，分项差异须分别核查，不能统一归因。")
    gaps = sorted({r["缺失年份"] for r in output if r.get("缺失年份")})
    if gaps:
        notes.append("区间内未见记录的年份为" + "、".join(gaps[:6]) + "，未插值。")
    for f in fields:
        adjacent = [r for r in output if r.get(f + "相邻差") is not None]
        if adjacent:
            row = max(adjacent, key=lambda r: abs(r[f + "相邻差"]))
            notes.append(f"{f}最大相邻绝对差{abs(row[f + '相邻差']):g}（{row['前段行号']}至{row['行号']}）。")
        if "最大" in question:
            peak = [r for r in output if r.get(f + "最大变化") == "是"]
            if peak:
                periods = "、".join(f"{r['前期年份']}至{r['年份']}年（{r[f + '变化']:+g}）" for r in peak[:4])
                notes.append(f"{f}最大变动区间为{periods}。")
    return notes


def _chains(data, dimensions):
    groups = defaultdict(list)
    for r in data:
        if r.get("起点m") is not None and r.get("终点m") is not None:
            groups[tuple(r.get(k) for k in dimensions)].append(r)
    output = []
    for members in groups.values():
        chain = None
        for row in sorted(members, key=lambda r: min(r["起点m"], r["终点m"])):
            a, b = sorted((row["起点m"], row["终点m"]))
            if chain is None or a != chain["终点m"]:
                chain = {"类型": "连续记录范围", **{k: row[k] for k in dimensions if k in row},
                         "起点m": a, "记录数": 0, "行号": []}
                output.append(chain)
            chain["终点m"] = b
            chain["桩差m"] = b - chain["起点m"]
            chain["行号"].append(row["行号"])
            chain["记录数"] += 1
    for row in output:
        row["行号"] = "、".join(row["行号"])
    return output


def _matched_periods(data, dimensions, fields):
    """Compare consecutive observation campaigns within route, never across direction/lane."""
    routes = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    # Campaign years belong to the route. Regions occurring only in a later
    # inventory must still be emitted as unmatched, never discarded or merged.
    spatial = (*dimensions[2:], "起点m", "终点m")
    for r in data:
        if isinstance(r.get("年份"), int):
            routes[r.get("路线")][r["年份"]][tuple(r.get(k) for k in spatial)].append(r)
    for periods in routes.values():
        years = sorted(periods)
        for a, b in zip(years, years[1:]):
            before, after = periods[a], periods[b]
            keys = dict.fromkeys((*before, *after))
            for key in keys:
                left, right = before.get(key, []), after.get(key, [])
                all_rows = left + right
                first = all_rows[0]
                entry = {"类型": "桩号对照", "前期年份": a, "后期年份": b,
                         **{k: first[k] for k in (*dimensions[1:], "起点m", "终点m") if k in first},
                         "行号": "、".join(r["行号"] for r in all_rows),
                         "前期行号": "、".join(r["行号"] for r in left),
                         "后期行号": "、".join(r["行号"] for r in right)}
                if not first.get("方向") or not first.get("路线") or None in key[-2:]:
                    entry["匹配状态"] = "空间字段不全"
                elif not left or not right:
                    entry["匹配状态"] = "缺前期" if not left else "缺后期"
                elif len(left) != 1 or len(right) != 1:
                    entry["匹配状态"] = "多记录待核"
                else:
                    u, v = left[0], right[0]
                    changes = [k for k in ("路面", "构造物", "技术等级") if u.get(k) != v.get(k)]
                    entry["匹配状态"] = "属性变化待核" if changes else "同桩候选"
                    if changes:
                        entry["属性变更"] = "、".join(changes)
                    for f in fields:
                        entry["前期" + f] = u.get(f)
                        entry["后期" + f] = v.get(f)
                        changed = [k for k in basis_keys(f) if u.get(k) != v.get(k)]
                        if changed:
                            entry["匹配状态"] = "指标口径待核"
                            for k in changed:
                                entry["前期"+k], entry["后期"+k] = u.get(k), v.get(k)
                        elif not changes and u.get(f) is not None and v.get(f) is not None:
                            entry[f + "变化"] = round(v[f] - u[f], 8)
                yield entry


def _screen(entries, dimensions, fields):
    """Return missing pairs and distributional outliers, with a reproducible diagnostic fence."""
    from statistics import quantiles

    strata = defaultdict(list)
    for row in entries:
        stratum = tuple(row.get(k) for k in ("前期年份", "后期年份", *dimensions[1:]))
        strata[stratum].append(row)
    flagged = []
    for group in strata.values():
        for field in fields:
            key = field + "变化"
            amplitudes = [abs(r[key]) for r in group if key in r]
            if len(amplitudes) < 4:
                continue
            q1, _, q3 = quantiles(amplitudes, n=4, method="inclusive")
            fence = q3 + 1.5 * (q3 - q1)
            for row in group:
                if key in row:
                    row[field + "绝对变化复核界"] = round(fence, 8)
                    if abs(row[key]) > fence:
                        row["复核原因"] = row.get("复核原因", "") + field + "变化幅度离群"
        for row in group:
            if row["匹配状态"] != "同桩候选":
                row["复核原因"] = "核对分段、资料覆盖与口径"
            elif any(f + "变化" not in row for f in fields):
                row["复核原因"] = "指标不全"
            if "复核原因" in row:
                flagged.append(row)
    return flagged


def supplemental_details(data, question, dimensions, fields, warnings):
    """Supplemental statistics never displace explicitly requested spatial deliverables."""
    if "重复检测" in question and re.search("筛|同一|同向|同桩",question):
        # Pair by physical unit, not by a common start or by equal scores.
        grouped = defaultdict(list)
        location = (*[k for k in dimensions[1:] if k!="地区"],"起点m","终点m")
        for row in data:
            key = tuple(row.get(k) for k in location)
            if row.get("方向") and row.get("路线") and None not in key[-2:]:
                grouped[key].append(row)
        repeated = []
        required = ["温度","车速","标定状态"]
        for group in grouped.values():
            if len(group) < 2:
                continue
            missing = [k for k in required if any(not r.get(k) for r in group)]
            varied = [k for k in required if k not in missing and len({r.get(k) for r in group})>1]
            areas = list(dict.fromkeys(r.get("地区") or "未提供" for r in group))
            if len(areas)>1:
                missing.append("地区归属及桩号基准")
            if not group[0].get("车道"):
                missing.append("车道")
            repeated.append({"类型":"重复检测候选", **{k:group[0].get(k) for k in location},
                             "地区对照":"、".join(areas),
                             "行号":"、".join(r["行号"] for r in group),
                             "检测年份":"、".join(str(r.get("年份") or "待核") for r in group),
                             "待核条件":"、".join(missing) or "无缺列", "条件差异":"、".join(varied) or "未见可核差异",
                             "拟合可比性":"须核实检测条件和容差后再纳入"})
        if repeated:
            warnings.add("同址重复不证明检测可比。温度、车速、标定状态和可接受偏差须另核。")
        cross = sum("地区" in g["待核条件"] for g in repeated)
        return repeated, (f"按路线、管理段、方向、车道原列和起终桩对照，重复检测候选共{len(repeated)}组，"
                          f"其中{cross}组地区不同，先核桩号基准和管理归属，未合并指标。")
    if re.search("桩号.{0,8}(?:对照|映射|起算基准)|突变.{0,15}(?:排查|复核|清单)", question):
        entries = list(_matched_periods(data, dimensions, fields))
        if not entries:
            warnings.add("无可配对的两个检测年度，不能建立跨期位置对照。")
            return [], ""
        count = sum(r["匹配状态"] == "同桩候选" for r in entries)
        if "突变" in question:
            flagged = _screen(entries, dimensions, fields)
            warnings.add("仅有指标变化与覆盖差异，未证实病害类型、测量误差或养护原因。")
            return flagged, (f"同桩候选{count}对，待复核{len(flagged)}条。按路线、方向、车道和年对分组，"
                             "至少4个可比值时，以绝对变化的上四分位数加1.5倍四分位距作为探索性复核界。"
                             "同时列出未配对与缺项，不能据此认定病害突变。")
        translated = verify_station_anchors(entries, data, dimensions)
        warnings.add("起算基准、断链及编码规则须对照原件，同桩仅为候选映射。")
        if any(word in question for word in ("起算基准","编码规则","桩号编码")):
            for item in entries:
                for field in fields:
                    item.pop(field+"变化",None)
        return entries, (f"同桩候选{count}对，另有{len(entries)-count}项待核。两点平移候选{translated}对。"
                         "逐段核两期编码规则、同名基准点及校核点的桩号和断链表。仅当两点的后期减前期偏移相同、"
                         "控制区间无断链且平移后两端唯一对应，才列前转后与后溯前行号。未核实前不作统一定位。")
    if re.search("连续.{0,8}(?:区段边界|桩号边界|段落边界)|划出区段|相邻.{0,8}合并成连续", question):
        chains = _chains(data, dimensions)
        if "合并成连续" in question:
            lengths = "、".join(f"{g['起点m']:g}至{g['终点m']:g}米长{g['桩差m']:g}米" for g in chains[:6])
            return chains, f"按同年同路线同方向同车道的相接桩号拼为{len(chains)}段。{lengths}。"
        if "弯沉" in question and not any(r.get("弯沉原列") is not None for r in data):
            warnings.add("未提供弯沉原值，不能以平整度替代。")
            for row in chains:
                row["复核建议"] = "同桩补核弯沉与结构、病害记录，确认结构适用后再划预防养护范围"
                row["划分依据"] = "仅检测相接，方向、车道、材料或结构改变须另核分界"
        return chains, f"按同年度、方向、车道及桩号相接整理出{len(chains)}个连续检测范围，养护边界另核。"
    if re.search("按方向分别列出|逐段列出|分方向列出", question):
        keys = ("行号", *dimensions, "起点m", "终点m", "长度m", "路面", "构造物", *fields)
        output = [{"类型": "分段明细", **{k: row[k] for k in keys if k in row}} for row in data]
        output.sort(key=lambda r: (str(r.get("年份")), str(r.get("方向")), str(r.get("车道")),
                                   r.get("起点m") if r.get("起点m") is not None else float("inf")))
        return output, f"另按年度、方向、车道和桩号列出{len(output)}条分段明细。"
    return [], ""


def explain_results(question, rows, output, fields, evidence, warnings):
    """Summarize verified operations. Project labels are only used in local prose."""
    notes = []
    details = [r for r in output if r.get("类型") == "逐行核查"]
    if not output and re.search("筛|列出|找出|清单", question) and not re.search("为空|空白|缺测|缺项|缺失", question):
        notes.append("符合指定条件的记录为0条。" if not warnings else "未筛出可核实的匹配记录。")
    if "技术等级" in question and re.search("临界|定级|交界",question):
        grades = sorted({str(r["技术等级"]) for r in rows if r.get("技术等级")})
        labels = "、".join(grades[:8]) or "未提供"
        notes.append(f"可见技术等级为{labels}。分组最小值不能定位临界段，也不能据此改定公路技术等级。"
                     "先按行号或起终桩定位，核实原定级依据及适用分界，再比同桩历年和相邻段。")
        warnings.add("临界段定级依据及适用界限待核。")
    equality = re.search(r"([A-Z]{2,6})(?:与|和|、)([A-Z]{2,6})(?:是否)?均为(\d+(?:\.\d+)?)", question)
    if equality and all(f in fields for f in equality.groups()[:2]):
        left, right, raw = equality.groups()
        target = float(raw)
        unknown = sum(row.get(left) is None or row.get(right) is None for row in rows)
        equal = sum(row.get(left) == target and row.get(right) == target for row in rows)
        other = len(rows) - equal - unknown
        evidence["equality"] = {"equal":equal, "unknown":unknown, "other":other}
        notes.append(f"{left}与{right}均为{target:g}的有{equal}条，不同时满足{other}条，无法判断{unknown}条。")
        for r in details:
            r["核对结果"] = "、".join(f"{f}={r[f]:g}" for f in (left,right) if r.get(f) is not None and r[f] != target)
    if details and "方向" in question and re.search("规划.{0,12}方向|方向.{0,12}规划", question):
        missing = 0
        for r in details:
            planning = r.get("规划方向")
            r["规划方向"] = planning
            r["方向比对"] = "待核" if not planning or not r.get("方向") else "一致" if planning == r["方向"] else "不一致"
            missing += int(r["方向比对"] == "待核")
        if missing:
            notes.append("缺少可配对的规划方向或检测方向，无法确认是否误用。")
            warnings.add("缺少可配对的规划或检测方向，不能确认是否将单向数据用于双向。")
        notes.append(f"方向对照{len(details)}条，待核{missing}条。")
    if "病害类型" in question and "更正" in question:
        for r in details:
            r["更正状态"] = "有现场核实记录" if r.get("现场核实病害") else "待现场核实"
            r["更正病害类型"] = r.get("现场核实病害")
        if any(not r["更正病害类型"] for r in details):
            warnings.add("未提供全部路段的现场核实病害，不擅自更正。")
    if any("长度闭合差m" in r for r in output):
        checked = [r for r in output if "长度闭合差m" in r]
        requested = [k for k in ("年份","方向","车道") if k in question]
        if requested and "一致" in question:
            inconsistent_keys = [k for k in requested if len({r.get(k) for r in checked})>1]
            for row in checked:
                missing_keys = [k for k in requested if not row.get(k)]
                row["分组属性核查"] = ("缺少"+"、".join(missing_keys) if missing_keys else
                                     "组间不同，分开核对"+"、".join(inconsistent_keys) if inconsistent_keys else "一致")
        missing = sum(not r.get("方向") for r in checked)
        inconsistent = 0
        for r in checked:
            issues = []
            if r.get("长度闭合差m") not in (None, 0):
                issues.append("复核原始长度与桩号单位")
            if not r.get("方向"):
                issues.append("补核方向")
            if r.get("衔接") in {"断开", "重叠"}:
                issues.append("核对两段分界")
            if r.get("长度闭合差m") is None:
                issues.append("补核桩号与长度")
            inconsistent += bool(issues)
            if "校核" in question or "修正建议" in question:
                r["修正建议"] = "、".join(issues) or "无须更正"
        evidence["geometry"] = {"checked": len(checked), "missing_direction": missing, "inconsistent":inconsistent}
        if "方向" in question or "校核" in question:
            notes.append(f"方向缺失{missing}条，需复核{inconsistent}条。")
        if "保通单元" in question:
            keys = ("年份","路线","管理段","地区","方向","车道","路面","技术等级","构造物")
            single = len({tuple(r.get(k) for k in keys) for r in checked}) == 1
            if (single and not inconsistent and len(checked)==len(rows)>1
                    and sum(r.get("衔接")=="连续" for r in checked)==len(rows)-1):
                notes.append("原表同组相接、长度闭合，可先按整体保通候选协调，不剔除局部段。"
                             "若局部降分仅为假设，先单列复测；实测确认且工法、封闭窗口或绕行条件不兼容时再拆分。")
            else:
                notes.append("现有记录未形成单一连续同类范围，按断点及属性分开核对，保通边界须核实交通组织。")
        if re.search("变更前后|未同步更新|更新前后",question) and len({r.get("年份") for r in checked})==1:
            notes.append("同年相邻段差值只反映空间差异。须另核同段变更前后版本、交接时间和变更依据，不能仅凭相邻差判定未同步更新。")
            warnings.add("相邻检测表不能独立证明版本变更。")
            for r in checked:
                r["版本核对"] = "仅空间对照，另核同段前后版本"
    if any(r.get("类型") == "桥梁减路基" for r in output):
        notes.append("逐项按桥梁减路基计算。")
        spans = {}
        for f in fields:
            values = [r[f+"差值"] for r in output if r.get(f+"差值") is not None]
            if values:
                spans[f] = {"min":min(values), "max":max(values)}
                notes.append(f"{f}差值范围为{min(values):g}至{max(values):g}。")
        evidence["bridge_differences"] = spans
        if "扣分" in question or "评定等级" in question:
            warnings.add("差值不能替代异常扣分判据或等级计算规则。")
    ordered = [r for r in output if r.get("序位") is not None]
    if ordered:
        desc = ordered[0].get("排序方向") == "降序"
        notes.append(f"有值{len(ordered)}段按指定指标{'降序' if desc else '升序'}排列，排序本身不判定病害严重程度。")
        evidence["sorting"] = {"descending":desc, "ranked":len(ordered)}
    if "相邻" in question and any(f.endswith("原列") for f in fields):
        notes.append("保留原列量纲，未标单位时不作单位换算，最大差仅为复核线索，不作异常定性。")
    if "缺测" in question and "占" in question:
        for g in output:
            if g["类型"] != "分组统计":
                continue
            for f in fields:
                if f+"缺测数" in g:
                    notes.append(f"{f}缺测占比为{g[f+'缺测数']}/{g['记录数']}={g[f+'缺测占比%']}%。")
    for left in fields:
        for right in fields:
            key = left+"-"+right
            comparable = [r for r in details if r.get(key) is not None]
            if not comparable:
                continue
            greater = [r for r in comparable if r[key] > 0]
            years = sorted({r["年份"] for r in greater if type(r.get("年份")) is int and 1900 <= r["年份"] <= 2200})
            evidence["comparison"] = {"left":left, "right":right, "compared":len(comparable), "greater_count":len(greater),
                                      "greater_years":years[:12]}
            notes.append(f"差值按{left}减{right}计算。")
            if "高于" in question and years:
                notes.append(f"{left}高于{right}的年份为{'、'.join(map(str,years[:12]))}。")
            elif "高于" in question:
                notes.append(f"{left}高于{right}的记录为{len(greater)}条。")
            if "差值超过" in question:
                notes.append("按差值绝对值严格筛选。")
    for f in fields:
        cumulative_rows = [r for r in details if f + "累计劣化" in r]
        if len(cumulative_rows) == 1:
            r = cumulative_rows[0]
            notes.append(f"{f}累计劣化{r[f+'累计劣化']:g}，年均退化{r[f+'年均退化']:g}。")
            if not r[f+"累计劣化"] and any(t.get(f+"变化") not in (None, 0) for t in details):
                notes.append(f"{f}首末相同，期间有波动。")
    return notes
