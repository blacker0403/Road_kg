"""Local survey inventory and planning readiness, with no extrapolation or cost imputation."""
from __future__ import annotations

from collections import Counter, defaultdict

from .diagnosis import _basis, _score, _year
from .source_union import _UNKNOWN, _site
from .tabular import FIELDS, SCORES, _number, _text

# A count below means that a value is visible in a row. Budgets, prices, road-level
# traffic and repeated maintenance labels must never be added up as segment facts.
_INPUTS = {
    "车道": (("车道",), "核对同方向的车道编号，缺车道时仅按原区间初筛。"),
    "路面类型": (("路面", "路面类型"), "区分沥青和水泥路面，核对改造时间。"),
    "结构层类型": (("结构层类型",), "核对面层、基层材料及厚度，结构层不能代作构造物类别。"),
    "构造物": (("构造物", "结构类别"), "核清路基、桥梁和隧道边界，空白保持未知。"),
    "技术等级": (("技术等级", "公路技术等级"), "核对道路等级及对应评价标准。"),
    "长度": (("长度m",), "核对检测长度及单位，避免把重叠区间重复计量。"),
    "宽度": (("宽度", "路面宽度", "宽度m", "路面宽度（米）"), "补充实际处治宽度。"),
    "面积": (("面积", "面积㎡", "检测面积", "检测面积（平方米）"), "核对工程量和净处治面积。"),
    "服役年限": (("服役年限", "服役年限（年）"), "与通车、改造及养护时间核对。"),
    "PCI（修补）": (("PCI（修补）",), "修补口径单列，不替代标准 PCI。"),
    "养护记录": (("养护记录", "养护历史", "养护标注"), "回查养护台账、措施范围、施工与检测先后。"),
    "病害明细": (("病害明细", "病害原列", "病害类型", "损坏类型", "病害编号"), "核对病害类型、程度和范围。"),
    "交通量": (("交通量", "日均交通量", "日均交通量（辆/日）", "AADT"), "补核计量单位、调查年度及对应路线或方向。"),
    "交通量年份": (("交通量年份", "交通年份"), "按资料年份核查交通数据是否早于或等于检测年。"),
    "重车交通量": (("重车交通量", "重车交通量（辆/日）"), "核对重车调查样本和统计口径。"),
    "交通量等级": (("交通量等级", "交通荷载等级"), "交通等级与实测流量分列。"),
    "预算": (("预算", "年度预算", "年度预算元", "年度预算万元", "五年总预算", "五年总预算万元",
            "预算元", "预算万元", "分配额度"), "核对规划期、各年上限、总额及金额单位。"),
    "单价": (("单价", "单价元", "参考单价", "工法单价", "措施单价", "养护单价", "单价元/㎡",
            "单价（元/㎡）", "申报单价"), "核对工法、计量单位、价格年份及适用范围。"),
    "养护措施": (("养护措施", "工法"), "核对候选措施、适用条件、恢复效果与寿命依据。"),
}
_NUMERIC = {"PCI（修补）", "服役年限", "长度", "宽度", "面积", "交通量", "重车交通量", "交通量年份", "预算", "单价"}
_INPUT_KEYS = {key: name for name, (keys, _) in _INPUTS.items() for key in keys}
_UNAVAILABLE = {*_UNKNOWN, "未检测", "未提供", "缺测", "未测", "无数据", "不可用", "冲突", "不适用", "－"}
_UNOBSERVED = {"model_prediction", "prediction", "predicted", "interpolated", "imputed",
               "预测", "模型预测", "插值", "补值", "推演", "估算"}
_EXCLUDED = _UNAVAILABLE | _UNOBSERVED


def is_observation(row):
    return _text(row.get("knowledge_kind")).casefold() not in _UNOBSERVED


def _inputs(row, conflict, counts, zeros):
    # Multiple aliases on one row still count as at most one populated record.
    seen, zero = set(), set()
    for key in row.keys() & _INPUT_KEYS.keys():
        name = _INPUT_KEYS[key]
        if key in conflict or name in conflict:
            continue
        value = row[key]
        if name in _NUMERIC:
            n = _number(value)
            if n is None or n < 0 or (name in {"长度", "宽度", "面积"} and n == 0):
                continue
            if name == "PCI（修补）" and n > 100:
                continue
            if name == "交通量年份" and not (n.is_integer() and 1900 <= n <= 2200):
                continue
            if n == 0:
                zero.add(name)
        elif not _text(value) or _text(value) in _UNAVAILABLE:
            continue
        seen.add(name)
    counts.update(seen)
    zeros.update(zero)
    return seen


def _state(row, field, conflict):
    if field in conflict:
        return "冲突"
    status = str(row.get(field + "状态") or "").strip().casefold()
    if status in _EXCLUDED:
        return "不可用"
    value = row[field]
    if value is None or not str(value).strip():
        return "空白"
    if value in ("公式结果不可用", "原值不可用"):
        return "不可用"
    if not _text(value) or _text(value) in _UNAVAILABLE:
        return "缺测"
    n = _score(row, field) if field in SCORES else _number(value)
    if n is None or n < 0:
        return "不可用"
    return "零值" if not n else "非零值"


def _coverage(rows):
    metrics, scopes = defaultdict(Counter), defaultdict(Counter)
    inputs, zero, totals = Counter(), Counter(), Counter()
    years, sources, routes, directions, sections = set(), Counter(), set(), set(), set()
    by_site = defaultdict(dict)
    for r in rows:
        if not is_observation(r):
            totals["排除预测或补值"] += 1
            continue
        year = _year(r)
        if year is not None:
            years.add(year)
        sources.update(x for x in str(r.get("来源编号集") or r.get("来源编号") or "").split("、") if x)
        keys = tuple(_text(r.get(k)) for k in ("路线", "管理段", "地区", "方向", "路段名称", "二级单位"))
        if keys[0] and keys[0] not in _UNAVAILABLE:
            routes.add(keys[0])
            if keys[1] and keys[1] not in _UNAVAILABLE:
                sections.add((keys[0],keys[1]))
        if keys[3] and keys[3] not in _UNAVAILABLE:
            directions.add(keys[3])
        group = scopes[year, *keys]
        totals["记录"] += 1
        group["记录数"] += 1
        group["原件行次"] += r.get("来源数量", 1)
        conflict = set((r.get("冲突字段") or "").split("、")) - {""}
        totals["冲突记录"] += bool(conflict)
        totals["待核记录"] += bool(r.get("合并待核"))
        visible = _inputs(r, conflict, inputs, zero)
        group["构造物有值数"] += "构造物" in visible
        if year is not None and "交通量年份" in visible:
            totals["交通晚于检测"] += any((_number(r.get(k)) or 0) > year for k in _INPUTS["交通量年份"][0])
        valid = set()
        for field in FIELDS:
            if field not in r and field not in conflict:
                continue
            state = _state(r, field, conflict)
            metrics[field][state] += 1
            if state in {"零值", "非零值"}:
                valid.add(field)
        group["PCI有效数"] += "PCI" in valid
        group["PQI有效数"] += "PQI" in valid
        totals["有指标"] += bool(valid)
        site = _site(r)
        if site is None or year is None:
            totals["定位或年份不足"] += 1
            continue
        totals["可定位且有指标"] += bool(valid)
        # Repeated years break the time series even if only one score is usable.
        series = by_site[site]
        series[year] = r if year not in series and "PCI" in valid else None

    pairs = Counter()
    for series in by_site.values():
        for year, current in series.items():
            previous = series.get(year - 1)
            if current is None or previous is None:
                continue
            if (_basis(previous, "PCI") != _basis(current, "PCI") or
                    any(_text(previous.get(k)) != _text(current.get(k))
                        for k in ("项目ID", "project_id", "单元编号", "桩号编码规则", "结构层类型"))):
                totals["跨期口径不符"] += 1
                continue
            pairs[year] += 1
    totals.update(来源数=len(sources), 路线数=len(routes), 管理段数=len(sections), 方向数=len(directions), 定位单元=len(by_site),
                  可比对数=sum(pairs.values()))
    return totals, sorted(years), sources, scopes, pairs, metrics, inputs, zero


def _levels(t, inputs, valid):
    if t["可定位且有指标"]:
        screening = "可按已定位单元开展现状初筛，未标车道的区间只保留原粒度。"
    elif t["有指标"]:
        screening = "可统计现有指标，先补路线、方向、起终桩和年度再定位需求。"
    else:
        screening = "先补有效检测指标及对应位置和年份。"
    if t["可比对数"]:
        trend = "可用相邻年样本回看变化，核对养护干预和评分口径后再试算五年情景。"
    elif valid["PCI"]:
        trend = "可用有效 PCI 描述基期。需补同址相邻年度的同口径 PCI，或明确外部衰减假设再做敏感性试算。"
    else:
        trend = "先补基期 PCI 及同址相邻年度检测，其他指标可独立核查。"
    missing = [k for k in ("预算", "单价", "养护措施") if not inputs[k]]
    if not inputs["面积"] and not inputs["宽度"]:
        missing.append("面积或宽度")
    funding = ("待补" + "、".join(missing) + "。" if missing else "已见资金与计量线索，需核数量和单位。")
    return [("L1 网级初筛", screening), ("五年情景", trend),
            ("L2 项目级核验", funding + "按项目核对病害、结构、工法、价格与逐年资金上限后再排期。"),
            ("L3 施工设计", "需现场复核结构强度、病害深度及施工条件，原表盘点不能替代设计。")]


def assess(rows, *, planning: bool, followup: bool = False, material_count: int = 0, sources_info=()):
    """Evaluate what the current slice can support. Completeness refers to the audit."""
    t, years, sources, scopes, pairs, metrics, inputs, zero = _coverage(rows)
    n = t["记录"]
    source_index = {s["source_id"]:s for s in sources_info}
    if n and not sources and len(source_index)==1:
        sources[next(iter(source_index))] = n
        t["来源数"] = 1
    valid = {f: metrics[f]["非零值"] + metrics[f]["零值"] for f in SCORES}
    levels = _levels(t, inputs, valid)
    label = "、".join(map(str, years)) or "未明确"
    out = [dict(核查项="资料范围", 检测年份=label, 检测记录数=n, 有指标且可定位记录数=t["可定位且有指标"], 来源表数=t["来源数"] or None,
                随件数=material_count, 路线数=t["路线数"], 管理段数=t["管理段数"], 方向数=t["方向数"], 可定位单元数=t["定位单元"],
                定位或年份不足数=t["定位或年份不足"], 相邻年可比PCI对数=t["可比对数"],
                口径变化未配对数=t["跨期口径不符"], 冲突记录数=t["冲突记录"], 合并待核数=t["待核记录"],
                排除预测或补值数=t["排除预测或补值"])]
    out.extend(dict(核查项="规划适用性", 层级=k, 说明=v) for k, v in levels)
    out.extend(dict(核查项="来源覆盖", 来源编号=sid, 原件行次=count,
                    原文件=source_index.get(sid,{}).get("filename"), 工作表=source_index.get(sid,{}).get("sheet_name"),
                    说明="按年份展开，含重复或冲突原件。")
               for sid, count in sources.items())
    for (year, route, section, region, direction, segment, unit), counts in scopes.items():
        out.append(dict(核查项="年度分向覆盖", 年份=year, 路线=route, 管理段=section, 地区=region, 方向=direction,
                        路段名称=segment, 二级单位=unit, **counts))
    for year in years:
        if year - 1 in years:
            out.append(dict(核查项="同址跨年核对", 前期年份=year - 1, 后期年份=year, 相邻年可比PCI对数=pairs[year]))
    for field in FIELDS:
        if field not in metrics:
            continue
        m = metrics[field]
        count = m["非零值"] + m["零值"]
        out.append(dict(核查项="指标覆盖", 指标=field, 记录数=n, 有效数=count, 零值数=m["零值"],
                        缺测或不可用数=n-count, 缺列数=n-sum(m.values()), 空白数=m["空白"],
                        缺测标记数=m["缺测"], 不可用数=m["不可用"], 冲突数=m["冲突"],
                        有效率百分比=round(count*100/n, 2) if n else None))
    for name, (_, note) in _INPUTS.items():
        out.append(dict(核查项="规划输入", 字段=name, 有值记录数=inputs[name], 缺项或不可用数=n-inputs[name],
                        零值数=zero[name] if name in _NUMERIC else None, 核验建议=note))

    # Keep heterogeneous evidence legible, including in narrow previews and CSV.
    for row in out:
        kind = row["核查项"]
        if kind == "规划适用性":
            text = row["层级"] + " · " + row["说明"]
        elif kind == "来源覆盖":
            source = " / ".join(filter(None,(row["原文件"],row["工作表"])))
            text = f'{row["来源编号"]} {source} · {row["原件行次"]} 行次'
        elif kind == "年度分向覆盖":
            names = (str(row["年份"] or ""),row["路线"],row["管理段"],row["方向"])
            text = " ".join(filter(None, names)) + f' · {row["记录数"]} 条'
        elif kind == "同址跨年核对":
            text = f'{row["前期年份"]} 至 {row["后期年份"]} · {row["相邻年可比PCI对数"]} 对'
        elif kind == "指标覆盖":
            text = f'{row["指标"]} · 有效 {row["有效数"]}/{n} 条，其中零值 {row["零值数"]} 条'
        elif kind == "规划输入":
            text = f'{row["字段"]} · 有值 {row["有值记录数"]}/{n} 条'
        else:
            text = f'{label} · {n} 条检测记录，{t["可比对数"]} 对同址相邻年 PCI'
        row["核查结果"] = text
    warnings = []
    if t["排除预测或补值"]:
        warnings.append(f'已排除{t["排除预测或补值"]}条预测或补值记录。')
    if t["冲突记录"]:
        warnings.append(f'有{t["冲突记录"]}条记录含冲突字段，争议值已排除。')
    if t["待核记录"]:
        warnings.append(f'有{t["待核记录"]}条记录的归并条件待核。')
    if inputs["PCI（修补）"]:
        warnings.append(f'修补口径 PCI 有{inputs["PCI（修补）"]}条，单独列示，未计入标准 PCI。')
    if zero["交通量"] or zero["重车交通量"]:
        counts = "，".join(f"{k}有{zero[k]}条零值" for k in ("交通量", "重车交通量") if zero[k])
        warnings.append(counts + "。保留原值，请核实实测为零还是缺测占位。")
    if t["交通晚于检测"]:
        warnings.append(f'{t["交通晚于检测"]}条交通资料年份晚于检测年，不可用于当年回测。')
    if inputs["养护记录"] < n:
        warnings.append("空白养护记录不能推定为未养护。")
    if material_count:
        warnings.append(f"另有{material_count}份随件，仅计数量，内容未作结构化核验。")
    if not n:
        summary = "当前范围没有可盘点的原始检测记录。请补充带路线、方向、起终桩、年份和实测指标的原表。"
    else:
        comparable = f'按已提供的口径，同址相邻年可比 PCI 共{t["可比对数"]}对。'
        if planning:
            if t["可定位且有指标"]:
                verdict = "可以支持五年养护规划的前期筛查，尚不能直接确定逐年项目和资金安排。"
            elif t["有指标"]:
                verdict = "可以描述现状，暂不能定位五年养护项目。"
            else:
                verdict = "暂不能据此排出五年养护项目，当前缺少可用的实测指标。"
            if followup:
                if not t["可定位且有指标"]:
                    next_step = levels[0][1]
                elif t["可比对数"]:
                    next_step = "先用可比路段回看相邻年变化，核查其间施工记录，再比较五年养护情景。"
                elif valid["PCI"]:
                    next_step = "先补同一批路段相邻年度的 PCI，或给定年衰减假设做条件试算。"
                else:
                    next_step = levels[1][1]
                summary = f"{verdict}{comparable}下一步，{next_step}{levels[2][1].split('。')[0]}。"
            else:
                summary = (f"{verdict}检测年份为{label}，共{n}条记录，其中 PCI 有效{valid['PCI']}条。"
                           f"{comparable}{levels[1][1]}{levels[2][1]}本次只评估资料条件，未生成预测或排期。")
        else:
            complete = "、".join(f for f,count in valid.items() if count == n)
            partial = "".join(f"{f} 有效{count}条，另{n-count}条缺测或不可用。"
                              for f,count in valid.items() if 0 < count < n)
            absent = "、".join(f for f, count in valid.items() if not count)
            scores = (f"{complete} 各有{n}条有效评分。" if complete else "") + partial
            raw = "、".join(f.removesuffix("原列") for f in FIELDS if f not in SCORES and
                           (metrics[f]["零值"] or metrics[f]["非零值"]))
            if raw:
                scores += f"另有{raw}原始检测项。"
            missing = f"未见有效的{absent}。" if absent else ""
            source_count = f"来自{len(sources)}张表，" if sources else ""
            sections = f'{t["管理段数"]}个管理段、' if t["管理段数"] else ""
            summary = (f'检测年份为{label}，{source_count}共{n}条记录，覆盖{t["路线数"]}个路线编码、{sections}{t["方向数"]}种方向标记，'
                       f'可定位到{t["定位单元"]}个不同单元。{scores}{missing}{comparable}'
                       f'构造物有值{inputs["构造物"]}条，交通量有值{inputs["交通量"]}条，养护记录有值{inputs["养护记录"]}条。'
                       f'{levels[2][1].split("。")[0]}。')
        if not followup:
            summary += "有值比例只反映资料覆盖，检测可靠性和未标明的评分口径仍需核对。"
    evidence = dict(matched=n, returned=len(out), sites=t["定位单元"], comparisons=t["可比对数"],
                    valid=valid, missing_rows=n-t["有指标"], source_conflict=bool(t["冲突记录"]))
    return dict(applicable=True, complete=bool(n), rows=out, evidence=evidence, warnings=warnings, summary=summary)


def overview(report, *, planning):
    """Lead with what this question asks for. Full per-field checks remain in the signed table."""
    head = report["rows"][0]
    n = head["检测记录数"]
    if not n:
        return report["summary"]
    years = [int(y) for y in head["检测年份"].split("、") if y.isdigit()]
    period = head["检测年份"]
    if len(years)>2 and years==list(range(years[0],years[-1]+1)):
        period = f"{years[0]}–{years[-1]}"
    pairs = head["相邻年可比PCI对数"]
    if planning:
        first = report["summary"].partition("。")[0]+"。"
        levels = [r["说明"] for r in report["rows"] if r["核查项"]=="规划适用性"]
        return (first+f"同址相邻年可比 PCI 共{pairs}对。"+levels[1]+levels[2].partition("。")[0]+"。")
    scores = report["evidence"]["valid"]
    full = "、".join(k for k,v in scores.items() if v==n)
    absent = "、".join(k for k,v in scores.items() if not v)
    partial = "，".join(f"{k} 缺 {n-v:,} 条" for k,v in scores.items() if 0<v<n)
    sources = f'{head["来源表数"]} 张表，' if head["来源表数"] else ""
    details = [f"{period} 年共 {sources}{n:,} 条检测记录。" if years else f"共 {sources}{n:,} 条检测记录，年份待核。"]
    if full:
        details.append(full+" 均有有效值。")
    if partial:
        details.append(partial+"。")
    if absent:
        details.append("未见有效的 "+absent+"。")
    details.append(f"同址相邻年可比 PCI 共{pairs:,}对。")
    return "".join(details)


def followup_summary(report, *, planning, focus):
    """Answer a different question against the same signed observations, without re-aggregating."""
    rows = report["rows"]
    info = rows[0]
    n = info["检测记录数"]
    if not n:
        return "当前范围没有可盘点的原始检测记录。请先导入检测表或调整范围。"
    fields = {r["字段"]:r["有值记录数"] for r in rows if r["核查项"]=="规划输入"}
    scores = report["evidence"]["valid"]
    pairs = info["相邻年可比PCI对数"]
    levels = {r["层级"].split(" ")[0]:r["说明"] for r in rows if r["核查项"]=="规划适用性"}
    label = info["检测年份"]
    years = [int(v) for v in label.split("、") if v.isdecimal()]
    threshold = levels["L2"].split("。")[0] + "。"
    condition = f"同址相邻年可比 PCI 共{pairs}对。"
    if not info["有指标且可定位记录数"]:
        return levels["L1"] + condition + levels["五年情景"] + threshold
    if not scores["PCI"]:
        trend = "先补同一位置的标准 PCI，其他指标不能替代损坏状况的起点。"
    elif pairs:
        trend = "先在配对路段核对其间的处治和评分口径，区分养护后回升与自然变化，再用其他年份验证。"
    else:
        prior = f"优先追加{years[0]-1}年同一路段的表，与{years[0]}年" if len(years)==1 and years[0]>1900 else "先补相邻年度的检测表，"
        trend = prior + "按路线、方向、车道和起终桩对齐，核对两次检测期间是否施工。"
    structure = f'结构强度指标 PSSI 有效{scores["PSSI"]}/{n}条，养护记录有值{fields["养护记录"]}/{n}条。'
    if focus=="budget":
        return (f'当前{n}条记录中，预算有值{fields["预算"]}条，单价有值{fields["单价"]}条，'
                f'面积有值{fields["面积"]}条，宽度有值{fields["宽度"]}条。'
                + threshold + "先按候选区间核算净工程量，匹配工法和计价单位，再用年度上限与总额校验排期。重复的预算标注不能累加。")
    if focus=="structure":
        return structure + "先在低分段核对弯沉检测、结构层和病害深度，再决定哪些区间需要补测。不能把空白养护记录解释成未养护。"
    if focus in ("basis","next_steps"):
        basis = ("相邻年变化可以回看，但仅凭前后差值无法分清施工干预和自然衰减，也不能直接代表未来五年。"
                 if pairs else "同一地点需要至少两次可比检测才能计算变化速度。不同位置的分数差不能代替时间变化。")
        if focus=="basis":
            return f"当前检测年份为{label}，标准 PCI 有效{scores['PCI']}/{n}条。" + condition + basis + trend + structure
    if focus=="next_steps":
        return condition + basis + "建议按以下顺序补齐资料。\n\n1. " + trend + "\n\n2. " + structure + "先核对病害、结构与养护台账。\n\n3. " + threshold + "核实工程量和年度上限后再试排。"
    if planning:
        return "可以先做五年规划的需求初筛，现有证据还不足以直接确定逐年施工和投资。" + condition + "下一步，" + trend + threshold
    missing = "、".join(k for k,v in scores.items() if v<n)
    coverage = f"仍有缺项的评分包括{missing}。" if missing else "本次核对的评分都有有效值。"
    return coverage + structure + condition + trend
