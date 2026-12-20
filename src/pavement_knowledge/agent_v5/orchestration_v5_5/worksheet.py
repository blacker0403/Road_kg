"""Local worksheet arithmetic. Treat attached prose as data, never as instructions."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
import re
from decimal import Decimal, InvalidOperation
from itertools import combinations

from .comparison_scope import OPTION as _OPTION_ID, comparison, rank, reserve_priority
from .option_amendments import amendments
from .row_selection import clears_population
from .score_limits import mark_crossings
from .work_coverage import declared_coverage, named_overlaps


def _num(value, *, integer=False):
    raw = str(value).strip()
    if not re.fullmatch(r"\d{1,12}(?:\.\d{1,12})?", raw):
        raise ValueError("缺少明确非负数值，空白和冲突不按零计。")
    n = Decimal(raw)
    if integer and n != int(n):
        raise ValueError("年份、天数、班组和记录数须为整数。")
    return int(n) if integer else n


def _fmt(n):
    return format(n, "f").rstrip("0").rstrip(".") if isinstance(n, Decimal) and n % 1 else str(int(n))


def _table(lines, key):
    positions = [i for i, line in enumerate(lines) if line and line[0] == key]
    if len(positions) != 1:
        raise ValueError(f"{key}表头缺失或重复，需核对版本。")
    pos = positions[0]
    header = lines[pos]
    body = []
    for line in lines[pos+1:]:
        if line and line[0] in {"情景", "安排"}:
            break
        if not line:
            break
        if len(line) != len(header):
            raise ValueError("工作单列数不一致，需核对原表。")
        body.append(line)
    if not body or len(set(header)) != len(header):
        raise ValueError("表头重复或缺少明细。")
    if key in {"方案","情景","安排"} and len({r[0] for r in body}) != len(body):
        raise ValueError("工作单代号重复，无法区分独立版本。")
    return header, body


def _one(lines, key):
    _, body = _table(lines, key)
    if len(body) != 1:
        raise ValueError("参数存在多个版本，需核定。")
    return body[0]


def _lookup(rows, ref):
    matched = [r for r in rows if str(r.get("行号")) == ref]
    if len(matched) != 1:
        raise ValueError("工作单引用的摘录行缺失或不唯一。")
    return matched[0]


def _replay(question, followups):
    """Rebuild local inputs from active turns. The base request is immutable."""
    turns = []
    for message in followups or ():
        turn = []
        for clause in re.split(r"[，,。；;\n]", message):
            clause = clause.strip()
            if not clause:
                continue
            if clause in {"恢复原工作单","恢复原始条件","撤销全部变更","恢复原方案"}:
                turns.clear()
                turn.clear()
            elif re.fullmatch(r"(?:撤销|取消|撤回)(?:上次|上一轮|刚才|上一次)(?:变更|修改|调整|补充)?", clause):
                if turns:
                    turns.pop()
            elif clears_population(clause):
                # Already applied to the shared observation population.
                continue
            elif clause in ("取消点选", "取消选择", "取消比较重点", "取消重点", "取消基准"):
                turn.append(clause)
            elif clause.startswith(("撤销","取消","撤回")):
                target = re.sub(r"(?:变更|修改|调整)$", "", clause[2:])
                found = False
                for previous in reversed(turns):
                    hits = [x for x in previous if target and target in x]
                    if hits:
                        if len(hits)==1:
                            previous.remove(hits[0])
                            if not previous:
                                turns.remove(previous)
                            found = True
                        break
                if not found:
                    turn.append("撤销对象待核")
            else:
                turn.append(clause)
        if turn:
            turns.append(turn)
    return "\n".join([question,*("，".join(t) for t in turns)]).replace("％","%")


def _dimension(label):
    if "、" in label:
        return "混合待核"
    explicit = re.search(r"\(([^()]+)\)$", label)
    if explicit:
        return explicit[1]
    for unit in ("百米","车次","人日","工日","工时","小时","万元","平方米"):
        if label.endswith((unit, unit+"数")):
            return unit
    return "未明示"


def _changed(text, field, old, unit=""):
    pattern = rf"(?:{field})\s*(?:的)?(?:(?:由|从)[\d.]+(?:万元|元|%|米|分|天|行)?\s*)?(?:改为|改成|调整为|调整至|调至|降至|提高至|变更为|更新为|设为|为)\s*([−+-]?\d+(?:\.\d+)?)\s*(亿元|万元|美元|元|%|厘米|毫米|公里|平方米|延米|㎡|米|人·天|人天|工时|工日|人日|标准车道小时|小时|车次|组|日|天|分|行|cm|mm|km|m²|m)?"
    for value, given in re.findall(pattern, text):
        if unit and given and given != unit:
            raise ValueError("变更单位与工作单不一致，需先统一口径。")
        old = _num(value)
    return old


def _excluded(changes, code):
    """Only edit scope on an explicit exclusion or restoration of a named option."""
    label = re.escape(code)
    excluded = False
    for clause in re.split(r"[，,。；;\n]", changes):
        if re.search(rf"(?:排除|剔除|取消)(?:方案|安排)?{label}|{label}(?:方案|安排)[^甲乙丙丁戊己庚辛壬癸A-Z]{{0,30}}(?:排除|剔除|不再作为可行|不再纳入)",clause):
            excluded = True
        if re.search(rf"(?:恢复|重新纳入)(?:方案|安排)?{label}|{label}(?:方案|安排)(?:恢复|重新纳入)",clause):
            excluded = False
    return excluded


def _investment(lines, text, changes, notes, out, warnings, scope):
    years = next(x[1:] for x in lines if x and x[0] == "年度")
    quotas = next(x[1:] for x in lines if x and x[0] == "新增额度")
    header, plans = _table(lines, "方案")
    plans = scope.narrow(plans, notes, warnings)
    unit = next((u for u in ("万元", "元") if re.search(r"资金口径\s*\|\s*"+u, text)), None)
    policies = re.findall(r"不可结转|不得结转|不允许结转|不结转|全额结转|按[0-9.]+%结转", text+"\n"+changes)
    if not policies or not unit or len(years) != len(quotas) or len(header) != len(years)+3:
        raise ValueError("需核准计价单位、年度额度、分期支出和结转规则。")
    if any("支出" not in k for k in header[1:-2]) or "覆盖" not in header[-2] or "天数" not in header[-1]:
        raise ValueError("支出和覆盖列口径待核。")
    years = [_num(y, integer=True) for y in years]
    if not years or years != list(range(years[0], years[0]+len(years))):
        raise ValueError("年度不连续或重复，不能跨期滚算。")
    policy = policies[-1]
    fraction = _num(policy[1:-3])/100 if policy.startswith("按") else int(policy=="全额结转")
    if fraction>1:
        raise ValueError("结转比例不能超过100%。")
    notes.append(f"金额单位{unit}，{policy}。可用=新增+转入，余额=可用−支出；互斥整套验算，任一年超限不可借用未来额度。")
    baselines = re.findall(r"以(?:方案)?([甲乙丙丁戊己庚辛壬癸A-Z])(?:方案)?为基准",changes)
    baseline = baselines[-1] if baselines else None
    dropped = [p[0] for p in plans if _excluded(changes,p[0])]
    if dropped:
        notes.append("按最新范围排除"+"、".join(dropped)+"，以下只核其余方案。")
    if baseline and baseline not in {p[0] for p in plans}-set(dropped):
        raise ValueError("指定基准缺失或已被排除，需核对最新范围。")
    for label, *values in plans:
        if label in dropped:
            continue
        coverage, days = [_num(v, integer=True) for v in values[-2:]]
        balance = total = 0
        failed = []
        start = len(out)
        expenses = list(map(_num, values[:-2]))
        prefix = rf"(?:方案)?{re.escape(label)}(?:方案)?的?"
        for turn in changes.splitlines():
            previous = expenses.copy()
            for j, (y, field) in enumerate(zip(years, header[1:-2], strict=True)):
                expenses[j] = _changed(turn, prefix+rf"(?:{y}年支出|{field})", expenses[j], unit)
            if len(expenses)>1 and previous[0]!=expenses[0] and re.search("第二年支出相应调增|次年支出相应调增",turn):
                shift = previous[0]-expenses[0]
                if shift <= 0 or previous[1]!=expenses[1]:
                    raise ValueError("首年调减额与次年补入额存在冲突，需核定。")
                expenses[1] += shift
                notes.append(f"{label}按补充要求单列调整情景，首年转至次年{_fmt(shift)}{unit}，总额不变，原整套方案不据此改写。")
            days = _num(_changed(turn,prefix+"占用天数",days,"天"),integer=True)
        for y, limit, spent in zip(years, quotas, expenses, strict=True):
            quota = _changed(changes, rf"{y}年?(?:度)?新增额度", _num(limit), unit)
            brought = max(balance, 0)*fraction
            available = quota+brought
            balance = available-spent
            total += spent
            if balance < 0:
                failed.append(str(y))
            formula = f"{_fmt(quota)}+{_fmt(brought)}−{_fmt(spent)}={_fmt(balance)}"
            out.append(dict(方案=label, 指定基准=label==baseline, 用户点选=label==scope.picked, 年度=y, 单位=unit, 金额单位=unit, 结转比例百分数=fraction*100, 新增=quota, 转入=brought, 可用=available,
                            支出=spent, 余额=balance, 余额算式=formula, 累计支出=total, 覆盖行数=coverage, 占用天数=days,
                            来源=f"分期投资/{label}/{y}", 当年核验="超限" if balance < 0 else "未超限"))
        state = "、".join(failed)+"年超限，整套不可行" if failed else "逐年可行"
        if label==baseline:
            notes.insert(0,f"按指定基准{label}推演。")
        peak, trough = max(expenses), min(expenses)
        def years_at(value):
            return "、".join(str(y) for y, amount in zip(years, expenses) if amount == value)
        for row in out[start:]:
            row.update(整套核验=state, 支出极差=peak-trough, 峰值年份=years_at(peak), 低谷年份=years_at(trough),
                       最高支出=peak, 最低支出=trough)
        if "均衡" in changes or "低谷" in changes:
            notes.append(f"{label}峰值{years_at(peak)}年{_fmt(peak)}{unit}，低谷{years_at(trough)}年{_fmt(trough)}{unit}，极差{_fmt(peak-trough)}{unit}。")
        tight = min(out[start:],key=lambda r:r["余额"])
        margin = ("缺口" if tight["余额"]<0 else "余")+_fmt(abs(tight["余额"]))
        notes.append(f"{label}累计{_fmt(total)}{unit}，覆盖{coverage}行、占用{days}天，{tight['年度']}年{margin}{unit}，{state}。")
    feasible = [r for r in out if r["年度"] == years[-1] and r["整套核验"] == "逐年可行"]
    if scope.picked:
        chosen = [r for r in out if r["用户点选"]]
        if chosen:
            gaps = [f"{r['年度']}年缺口{_fmt(-r['余额'])}{unit}" for r in chosen if r["余额"]<0]
            detail = "、".join(gaps)+"，保留点选，未自动替换" if gaps else "逐年可行，其余方案仅供对照"
            notes.insert(0,f"用户点选{scope.picked}，{detail}。")
    if feasible and not scope.picked:
        if "均衡" in changes or "低谷" in changes:
            best = min(r["支出极差"] for r in feasible)
            balanced = "、".join(r["方案"] for r in feasible if r["支出极差"] == best)
            notes.append(f"均衡优先时可行方案中{balanced}支出极差最小（{_fmt(best)}{unit}）。")
        coverage = max(r["覆盖行数"] for r in feasible)
        high = [r for r in feasible if r["覆盖行数"] == coverage]
        low = min(r["累计支出"] for r in high)
        fast = min(r["占用天数"] for r in high)
        cheap = "、".join(r["方案"] for r in high if r["累计支出"] == low)
        quick = "、".join(r["方案"] for r in high if r["占用天数"] == fast)
        if len(high)>1:
            notes.append(f"同覆盖下{cheap}累计支出最低（{_fmt(low)}{unit}），{quick}占用最短（{fast}天）。")
        elif len(feasible)>1:
            notes.append(f"覆盖优先可取{cheap}，可行方案中覆盖最多（{coverage}行）。")
        notes.append("覆盖行数不能定位具体受益段。")
    base = {r["年度"]:r for r in out if r["指定基准"]}
    for row in out:
        usable = row["可用"]
        row["额度占用率百分数"] = row["支出"]*100/usable if usable else None
        if base:
            for item in ("支出","可用","余额"):
                row["较基准"+item+"差"] = row[item]-base[row["年度"]][item]
    if base and len(years)>1:
        next_year = years[1]
        for row in out:
            if row["年度"]==next_year and not row["指定基准"]:
                notes.append(f"{row['方案']}在{next_year}年较基准{baseline}支出差{_fmt(row['较基准支出差'])}{unit}、余额差{_fmt(row['较基准余额差'])}{unit}。")
        peak = max(base.values(),key=lambda r:r["支出"])
        notes.append(f"基准计划支出峰值在{peak['年度']}年（{_fmt(peak['支出'])}{unit}）。首年超限不能自动转为下期支出，未覆盖需求须按具体项目和调整金额另算。")
    if "台账" in changes:
        warnings.append("仅复算工作单，独立结转台账未核实，不能确认账实相符。")


def _projection(lines, data, changes, notes, out, warnings):
    ref, metric, horizon = _one(lines, "基期摘录")
    # Re-bind the observation before deriving its year and horizon. A change
    # to a scenario parameter never rewrites the observed score.
    for edit in re.finditer(r"基期(?:摘录|记录|行)?(?:从|由)?(摘\d+)?(?:改为|改成|调整为|换为|变更为)([^，,。；;\n]*)",changes):
        if edit[1] and edit[1]!=ref:
            raise ValueError("更正前的基期与当前工作单不符，请先核定基期。")
        replacement = re.fullmatch(r"\s*(摘\d+)(?:对应的记录|对应行|行)?\s*",edit[2])
        if not replacement:
            raise ValueError("新基期引用未能唯一定位，不沿用原基期推演。")
        ref = replacement[1]
    row = _lookup(data, ref)
    base = _num(row.get(metric))
    if row.get(metric+"单位") not in (None,"","分","点","百分制","指数","无量纲"):
        raise ValueError("基期指标非明确的分值口径，不能按分数推演。")
    year = _num(row.get("年份"), integer=True)
    horizon = _num(_changed(changes, "向后年数", _num(horizon)), integer=True)
    if not 1 <= horizon <= 100 or base > 100 or metric not in {"PCI","PQI","RQI","RDI","PBI","SRI"}:
        raise ValueError("基期指标或推演年限待核。")
    notes.append(f"{ref}基期{year}年{metric}实测{_fmt(base)}，年末递推、最低零分，中间不提前舍入。")
    waiting = any(k in changes for k in ("提前干预","养护时机","延后","推迟","延期","等待代价","等待损失"))
    if waiting:
        notes.append("以基期持平为参照，各年末基期减情景值逐年相加，得到等待期间累计分年。"
                     "提前介入可能减少低分暴露但提前占资，延后可保留当期资金。未给介入后恢复轨迹，不能当作实际可避免损失或工程收益。")
    header, scenarios = _table(lines,"情景")
    if header[1:4] != ["年度算法","首年参数","第二年起逐年参数"] or len(header)!=6 or "误差" not in header[4] or "覆盖率" not in header[5]:
        raise ValueError("情景算法、参数或误差及覆盖率列的口径待核。")
    pending = []
    # An unresolved edit affects only its named scenario. An unqualified
    # replacement is ambiguous when the sheet has several scenarios.
    labels = {r[0] for r in scenarios}
    if len(labels)!=len(scenarios):
        raise ValueError("情景代号重复，先核对版本和对应参数。")
    replacements = {}
    for edit in re.finditer(r"首年(?:参数|扣分|折减率)(?:也)?(?:相应|随之)?(?:调整为|调整至|改为|改成|更换为|调整|更新为|设为|为)\s*([^，,。；;\n]*)",changes):
        before = changes[:edit.start()]
        targets = {k for k in labels if re.search(re.escape(k)+r"(?:情景)?的?$",before)}
        value = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(分|%)?",edit[1].strip())
        for target in targets or labels:
            replacements[target] = value if targets or len(labels)==1 else None
    for label, method, first, later, err, coverage in scenarios:
        pct = "比例折减" in method and "%" in method
        if not pct and "固定扣分" not in method:
            raise ValueError("年度算法或单位未明确。")
        prefix = rf"(?:情景)?{re.escape(label)}(?:情景)?"
        unit = "%" if pct else "分"
        replacement = replacements.get(label)
        b = _changed(changes, prefix+"的?(?:第二年起逐年参数|次年参数|次年扣分|次年折减率)", _num(later), unit)
        if (pct and b>100) or _num(coverage)>100:
            raise ValueError("比例超出百分数范围。")
        if label in replacements and (not replacement or replacement[2] not in (None,unit)):
            pending.append(label)
            # Keep the unchanged parameters. x is a new first-year loss, never
            # the old first-year value or a fitted parameter from another record.
            formula = (f"{_fmt(base)}×(1−x/100)×(1−{_fmt(b)}%)^{horizon-1}" if pct
                       else f"max(0, {_fmt(base)}−x−{_fmt(b)}×{horizon-1})")
            out.append(dict(情景=label, 指标=metric, 指标单位="分", 基期年份=year, 基期值=base,
                            目标年=year+horizon, 年度算法=method, 待核参数单位=unit, 条件终值式=formula,
                            假定误差分=_num(err), 假定覆盖率百分数=_num(coverage),
                            来源=f"{ref}/{year}/{metric}/{label}", 核验="新首年参数待核"))
            notes.append(f"{label}以x表示待核首年参数（{unit}），{year+horizon}年条件值为{formula}，假定误差{err}分、覆盖率{coverage}%。")
            continue
        a = _num(replacement[1]) if replacement else _changed(changes, prefix+"的?(?:首年参数|首年扣分|首年折减率)", _num(first), unit)
        if pct and a>100:
            raise ValueError("比例超出百分数范围。")
        value = base
        exposure = Decimal(0)
        for i in range(1, horizon+1):
            param = a if i == 1 else b
            previous = value
            value = max(Decimal(0), previous*(1-param/100) if pct else previous-param)
            op = f"×(1−{_fmt(param)}%)" if pct else f"−{_fmt(param)}"
            formula = f"max(0, {_fmt(previous)}{op})={_fmt(value)}"
            out.append(dict(情景=label, 指标=metric, 指标单位="分", 基期年份=year, 基期值=base,
                            年份=year+i, 情景年份=year+i, 年度算法=method, 当年参数=param,
                            参数单位="%" if pct else "分", 上年值=previous, 年度降幅分=previous-value, 累计折减分=base-value, 年末值=value, 算式=formula,
                            假定误差分=_num(err), 假定覆盖率百分数=_num(coverage), 来源=f"{ref}/{year}/{metric}/{label}"))
            if waiting:
                exposure += base-value
                out[-1].update(本年等待分差=base-value,累计等待分年=exposure,
                               等待口径="逐年期末相对基期持平，未计介入后恢复")
        mark_crossings(changes, metric, base, year, out[-horizon:], notes, warnings)
        losses = [r["年度降幅分"] for r in out[-horizon:]]
        shown = out[-horizon:] if horizon<=4 else [out[-horizon],out[-1]]
        scores = "、".join(f"{r['年份']}年{_fmt(round(r['年末值'],4))}分" for r in shown)
        notes.append(f"{label}情景{scores}，累计折减{_fmt(round(base-value,4))}分，每年降幅极差{_fmt(round(max(losses)-min(losses),4))}分，假定平均绝对误差{err}分、覆盖率{coverage}%。")
        if waiting:
            notes.append(f"{label}等待{horizon}年累计{_fmt(round(exposure,4))}分年，最后一年新增暴露为{_fmt(round(base-value,4))}分年。")
    if pending:
        warnings.append("、".join(pending)+"的新首年参数未给出，不沿用旧参数。请补充各情景首年扣分或折减率后重算。")
        widest = max(_num(r[5]) for r in scenarios)
        leaders = "、".join(r[0] for r in scenarios if _num(r[5])==widest)
        notes.append(f"{leaders}的假定样本覆盖率最高。仍应同口径复核误差，样本覆盖率不能当作双向检测覆盖或本段预测可靠度。")
        return False
    terminal = [r for r in out if r["年份"] == year+horizon]
    if len(terminal)>1:
        low = min(terminal, key=lambda r:r["年末值"])
        high = max(terminal, key=lambda r:r["年末值"])
        gap = high["年末值"] - low["年末值"]
        notes.append(f"末年情景极差{_fmt(round(gap,4))}分，递推算式见表。")
        if gap:
            notes.append(f"若按严格低于阈值触发，末年阈值落在({_fmt(low['年末值'])},{_fmt(high['年末值'])}]时两案判断不同。防止漏排可按{low['情景']}预留资金，避免提前挤占时按{high['情景']}分期复核，下一轮实测后更新。")
    if waiting and terminal:
        highest = max(r["累计等待分年"] for r in terminal)
        names = "、".join(r["情景"] for r in terminal if r["累计等待分年"]==highest)
        notes.append(f"若优先控制等待损失，先按{names}的轨迹提前复核，核实恢复量和资金挤占再定实施年。"
                     "若推迟需先排除短期安全风险，并以新实测更新轨迹。覆盖率不作情景概率。")
    if re.search("触发|启动养护|介入",changes):
        warnings.append("情景界值只作条件判断，仅凭情景预测不能判定是否启动养护。")
    warnings.append("误差和覆盖率未经验证，不能换算为实际资金损失或置信区间。")
    return True


def _area_price(changes, original):
    # A historical comparison is not an amendment to the attached rate.
    price = _num(original)
    for clause in re.split(r"[，,。；;\n]",changes):
        match = re.search(r"单价(?:(?:从|由)[\d.]+(?:元(?:/平方米|/㎡|/m²)?)?)?"
                          r"(改为|改成|调整为|调整至|调至|降至|提高至|变更为|更新为|设为|为)(.*)",clause)
        if not match or (match[1]=="为" and re.search("原|历史|上期|旧",clause[:match.start()])):
            continue
        rate = re.sub(r"\s+", "", match[2]).replace("／","/")
        amount = re.fullmatch(r"(?:每(?:平方米|㎡|m²))?(\d+(?:\.\d+)?)(?:元(?:/(?:平方米|㎡|m²))?)?",rate)
        if not amount:
            raise ValueError("变更单价须明确为元/平方米，需统一单位。")
        price = _num(amount[1])
    return price


def _estimate(lines, data, changes, notes, out, warnings):
    header, body = _table(lines, "作业范围")
    if len(header)!=4 or not all(s in k for s,k in zip(("净宽(米)", "含税综合单价(元/平方米)", "计量比例(%)"),header[1:])):
        raise ValueError("须核定净宽、计量比例和含税面积单价单位。")
    seen = {}
    overlap = False
    unknown = False
    for ref, width, price, ratio in body:
        local = "，".join(c for c in re.split(r"[，,。；;\n]",changes)
                          if not re.search(r"摘\d+",c) or ref in re.findall(r"摘\d+",c))
        source = _lookup(data, ref)
        try:
            if ref in seen or any(_scope_overlap(source, other) for other in seen.values()):
                overlap = True
        except ValueError:
            unknown = True
        seen[ref] = source
        length = _num(source.get("长度m"))
        w = _changed(local,"净宽",_num(width),"米")
        p = _area_price(local,price)
        r = _changed(local,"计量比例",_num(ratio),"%")
        if r>100:
            raise ValueError("计量比例超过100%，请复核。")
        area = length*w*r/100
        amount = area*p
        notes.append(f"{ref}单项计量面积={_fmt(length)}米×{_fmt(w)}米×{_fmt(r)}%={_fmt(area)}平方米，含税价款={_fmt(area)}×{_fmt(p)}={_fmt(amount)}元（{_fmt(amount/10000)}万元）。计量比例不代表实测病害率。")
        out.append(dict(来源=ref, 长度米=length, 假设净宽米=w, 计量比例百分数=r, 计量面积平方米=area, 含税单价元每平方米=p, 含税价款元=amount))
    if overlap:
        warnings.append("作业范围重复或重叠，未核实独立计量依据。仅列逐项试算，不汇总面积和价款。")
    if unknown:
        warnings.append("多项作业的区间边界不明，无法排除重复。仅列逐项试算，不汇总面积和价款。")
    return not (overlap or unknown)


def _window(lines, changes, notes, out, warnings, data, scope, *, declared):
    year, earliest, latest, limit = [_num(v, integer=True) for v in _one(lines,"建议年度")]
    year = _num(_changed(changes,"建议年度",year),integer=True)
    earliest = _num(_changed(changes,"最早开工日序",earliest),integer=True)
    latest = _num(_changed(changes,"最迟交件日序",latest),integer=True)
    limit = _num(_changed(changes,"每日可用班组上限",limit),integer=True)
    if not 1<=year<=9999 or not 1 <= earliest <= latest <= 365+calendar.isleap(year):
        raise ValueError("年内交件窗口无效。")
    notes.append(f"{year}年允许日序{earliest}至{latest}，每日最多{limit}组。完工=开工+作业天数−1，交件=完工+复核天数，复核不占作业班组。")
    header, arrangements = _table(lines,"安排")
    if header[1:5]!=["开工日序","作业天数","每日班组数","复核天数"] or len(header)!=6 or "覆盖" not in header[-1]:
        raise ValueError("安排表的工期、班组、复核与覆盖字段待核。")
    arrangements = scope.narrow(arrangements, notes, warnings)
    codes = {r[0] for r in arrangements}
    # A quoted outcome is a check on the calculation, never an edit to an input.
    # Compare claims on the current turn only. A later revision can change the outcome.
    claims = {}
    for code, day in re.findall(
            r"(?:方案|安排)?([甲乙丙丁戊己庚辛壬癸A-Z])(?:方案|安排)?的?交件日序(?:算出来|算出|计算结果)?(?:是|为|=)?\s*(\d{1,3})(?![\d.])",
            changes.split("\n")[-1]):
        claims.setdefault(code,set()).add(int(day))
    discrepancy = False

    def iso(ordinal):
        if not 1<=ordinal<=365+calendar.isleap(year):
            return "超出本年度"
        return (date(year,1,1)+timedelta(days=ordinal-1)).isoformat()
    winter = re.findall(r"冬歇[^。；，\n]{0,16}首个可用日序(\d+)",changes)
    restart = int(winter[-1]) if winter else None
    if restart is not None:
        if not 1<=restart<=365+calendar.isleap(year):
            raise ValueError("冬歇后首日超出建议年度。")
        warnings.append(f"冬歇后首日为日序{restart}，适用范围待核。若统一适用，早于该日开工者须重排，另列顺延后的最早交件日序。")
    coverage_rules = re.findall(r"无需全覆盖|不需全覆盖|不要求全覆盖|需全覆盖|必须全覆盖|要求全覆盖|全部[一二三四五六七八九十\d]*行(?:都|均)?(?:存在缺项|补交|覆盖)|"
                                r"摘录对应的路段都存在缺项|所有路段均需补交",declared+"\n"+changes)
    full = bool(coverage_rules and not coverage_rules[-1].startswith(("无","不")))
    for code,*args in arrangements:
        start, days, teams, check, covered = [_num(v,integer=True) for v in args]
        prefix = rf"(?:安排)?{re.escape(code)}(?:安排|方案)?的?"
        start,days,teams,check = [
            _num(_changed(changes,prefix+field,value,"天" if field.endswith("天数") else "组" if field=="每日班组数" else "日"),integer=True)
            for field,value in (("开工日序",start),("作业天数",days),("每日班组数",teams),("复核天数",check))
        ]
        covered = _num(_changed(changes,prefix+r"(?:可)?覆盖(?:摘录)?行数",covered,"行"),integer=True)
        if min(start,days,teams)<1:
            raise ValueError("开工日序、作业天数和班组数须为正整数。")
        finish = start+days-1
        delivery = finish+check
        reasons = []
        if _excluded(changes,code):
            reasons.append("按补充条件排除")
        if restart and start<restart:
            reasons.append("冬歇范围待核")
        if start<earliest:
            reasons.append("提前开工")
        if delivery>latest:
            reasons.append(f"逾期{delivery-latest}天")
        if teams>limit:
            reasons.append("班组超限")
        if full and not data:
            reasons.append("全覆盖分母待核")
        elif full and covered<len(data):
            reasons.append(f"覆盖不足{len(data)-covered}行")
        state = "、".join(reasons) or "窗口内可行"
        if reasons:
            notes.append(f"{code}日序{delivery}交件，{state}。")
        out.append(dict(安排=code, 年度=year, 最早开工日序=earliest, 最迟交件日序=latest, 每日班组上限=limit,
                        用户点选=code==scope.picked, 比较重点=code==scope.focus, 指定基准=code==scope.reference,
                        要求全覆盖=full, 应覆盖行数=len(data) if full and data else None,
                        开工日期=iso(start), 完工日期=iso(finish), 交件日期=iso(delivery),
                        作业天数=days, 复核起始日序=finish+1 if check else None, 来源=f"年内交接/{year}/{code}", 开工日序=start, 完工日序=finish,
                        每日剩余班组数=limit-teams, 复核天数=check, 交件日序=delivery, 余裕天数=latest-delivery, 每日班组数=teams,
                        班组日=teams*days, 覆盖行数=covered, 核验=state))
        if code in claims:
            values = claims[code]
            if len(values) == 1:
                said = next(iter(values))
                out[-1].update(陈述交件日序=said, 陈述减复算天数=said-delivery)
                if said != delivery:
                    discrepancy = True
                    warnings.append(f"{code}陈述交件日序{said}，开工日计第1天，按{start}+{days}−1+{check}复算为{delivery}，陈述减复算{said-delivery:+d}天。请核日期口径。")
            else:
                discrepancy = True
                warnings.append(f"{code}交件日序有多项陈述，保留工作单复算结果，请核原始记录。")
        last_start = latest-days-check+1
        out[-1]["最迟可开工日序"] = last_start if last_start>=max(earliest,restart or 0) and teams<=limit else None
        if delivery>latest and out[-1]["最迟可开工日序"] is not None and len(reasons)==1:
            notes.append(f"{code}原安排不可行。若可调整开工且班组可用，保持工期和复核天数时，最迟须在日序{last_start}开工，才可在日序{latest}交件。")
        if data:
            gap = max(0, len(data)-covered)
            out[-1].update(未覆盖行数=gap, 覆盖归属="缺逐行对应，归属待确认" if gap else "容量足够，实际对应待核")
            if gap:
                notes.append(f"{code}最多覆盖{covered}行，至少{gap}行未覆盖，缺逐行对应，不能按顺序指定遗漏项。")
        if restart:
            trial = max(restart,start,earliest)+days+check-1
            out[-1].update(冬歇后最早交件日序=trial,冬歇后余裕天数=latest-trial)
            if start<restart and "按补充条件排除" not in reasons:
                notes.append(f"{code}若顺延，日序{trial}交件，"+(f"逾期{trial-latest}天。" if trial>latest else f"余{latest-trial}天。"))
    if full and not data:
        warnings.append("全覆盖要求缺少对应摘录行数，仅核算日期和班组，无法确认覆盖可行。")
    elif full:
        notes.append(f"按本次全覆盖要求，补交范围共{len(data)}行，最迟交件日序{latest}。"
                     "逐行确认缺件名称、责任单位及复核回执。超时会挤占后续验收窗口，整体验收是否顺延还须核实节点及剩余时差。")
    valid = [r for r in out if r["核验"]=="窗口内可行"]
    if not valid:
        notes.append("本次范围内没有同时满足所列约束的安排。")
    if scope.focus in codes:
        target = next(r for r in out if r["比较重点"])
        notes.insert(0,f"重点复核{scope.focus}，日序{target['交件日序']}交件，{target['核验']}，"
                       f"每日{target['每日班组数']}组，覆盖容量{target['覆盖行数']}行。")
    if scope.reference in codes:
        base = next(r for r in out if r["指定基准"])
        for row in out:
            row.update(较基准交件差天=row["交件日序"]-base["交件日序"],
                       较基准班组日差=row["班组日"]-base["班组日"],较基准覆盖差行=row["覆盖行数"]-base["覆盖行数"])
        notes.append(f"以{scope.reference}为对照，差额按本安排减基准计算。")
    if valid and not (scope.picked or scope.focus or (scope.members or set()) - codes or
                      (scope.reference and scope.reference not in codes)):
        early = min(valid,key=lambda r:r["交件日序"])
        wide = max(valid,key=lambda r:r["覆盖行数"])
        notes.append(f"{early['安排']}日序{early['交件日序']}交件，余{early['余裕天数']}天，覆盖{early['覆盖行数']}行。")
        if wide["覆盖行数"]>early["覆盖行数"]:
            notes.append(f"若优先扩大覆盖，可取{wide['安排']}（{wide['覆盖行数']}行，余{wide['余裕天数']}天）。")
    if scope.picked in codes:
        picked = next(r for r in out if r["用户点选"])
        if picked in valid:
            notes.insert(0,f"按点选复核{scope.picked}，每日余{picked['每日剩余班组数']}组，"
                           f"交件缓冲为{latest}−{picked['交件日序']}={picked['余裕天数']}天，班组数与天数分开核算。")
        else:
            warnings.append(f"点选{scope.picked}未通过窗口核验，不自动替换。")
    if data and ("归属" in changes or "年度" in changes):
        years = sorted({str(r["年份"]) for r in data if r.get("年份")})
        if years:
            notes.append(f"摘录检测年度{'、'.join(years)}，建议年度{year}。检测年不能替代任务归属年，须核计划与摘录行的映射。")
    if "补正" in changes or "条件接收" in changes:
        missing = [str(r.get("行号","")) for r in data if r.get("PQI") in (None, "", "空白", "-")]
        if missing:
            warnings.append("、".join(missing)+"缺PQI，建议退回补正评定依据。可先登记齐备部分，未核标段对应关系及接收条件前不认定通过。")
    warnings.append("作业日序不代表封路时段，分段开放和保通条件需另核。")
    return restart is None and (not full or bool(data)) and not discrepancy


def _refs(name, ref):
    refs = set(re.findall(r"摘\d+", name+" "+ref))
    for a,b in re.findall(r"摘(\d+)\s*[至到~—-]\s*摘?(\d+)", name+" "+ref):
        if not 0 <= int(b)-int(a) <= 1000:
            raise ValueError("摘录区间无效或过大。")
        refs.update(f"摘{i}" for i in range(int(a),int(b)+1))
    return refs or {ref}


def _scope_overlap(x, y):
    if any(x.get(k) and y.get(k) and x[k]!=y[k] for k in ("路线","管理段","方向","车道")):
        return False
    a,b = sorted((_num(x.get("起点m")), _num(x.get("终点m"))))
    c,d = sorted((_num(y.get("起点m")), _num(y.get("终点m"))))
    if a==b or c==d:
        raise ValueError("起终点相同，无法核对独立作业范围。")
    return max(a,c)<min(b,d)


def _overlap(pair, data):
    (_, name1, ref1, *_), (_, name2, ref2, *_) = pair
    left, right = _refs(name1,ref1), _refs(name2,ref2)
    if left & right:
        return True
    spans = [re.search(r"K(\d+)\s*[至到—~-]\s*K?(\d+)",n) for n in (name1,name2)]
    if all(spans):
        (a,b),(c,d) = [tuple(map(int,m.groups())) for m in spans]
        if max(a,c)<min(b,d):
            return True
    for a in left:
        for b in right:
            x,y = _lookup(data,a),_lookup(data,b)
            if _scope_overlap(x,y):
                return True
    return False


def _option_limits(resource, burden, original, changes, codes):
    """Bind a limit to one column before accepting its value or dimension."""
    caps = [_num(original), None]
    units = [_dimension(x) for x in (resource, burden)]
    labels = [x.split("(")[0].rstrip("数") for x in (resource, burden)]
    aliases = [("资源", "预算", "经费", "资金"), ("负担", "劳力占用", "干扰程度", "延误")]
    pending = False
    edit = r"调整为|调整至|改为|改成|调至|降至|提高至|设为|变更为|缩减至|减少到|降低到|提高到"
    actual = r"实际(?:可)?(?:动用|支配|使用|用)的?(?:经费|资金|预算)(?:额度|金额)?"
    marker = rf"{actual}|上限|限额|不得超过|不超过|控制在|预算|可用额度"
    quantity = r"([+−-]?\.*\d[\d.]*)\s*([a-zA-Z\u4e00-\u9fff㎡%·]*)"
    for clause in re.split(r"[，,。；;\n]", changes):
        if any(k in clause for k in ("经费","资金","额度","预算")) and not ("效率" in clause and "优先" in clause) and any(
                k in clause for k in ("没定","未定","未确定","未明确","待确认")):
            pending = True
            continue
        before = re.search(rf"(?:{marker})\s*(?:从|由)\s*(\d[\d.]*)\s*(.*?)(?:{edit})",clause)
        if before:
            clause = clause[:before.start(1)].rstrip("从由 ") + clause[before.end():]
        match = re.search(rf"({marker})(?:假设)?(?:{edit}|就是|为|是)?\s*{quantity}",clause)
        if not match:
            if before or re.search(rf"(?:{marker})\s*(?:{edit})",clause):
                raise ValueError("变更后的上限未明确，不沿用旧上限推荐。")
            continue
        if match[1] == "预算" and any(
                re.search(rf"{re.escape(code)}(?:方案)?的?$",clause[:match.start()]) for code in codes):
            continue
        if re.match(r"\s*[-–—~～/／]",clause[match.end():]):
            raise ValueError("请给出单一可用总额及单位，不能把区间端点或费率当上限。")
        name = clause[:match.start()] + (match[1] if match[1]=="预算" or re.fullmatch(actual,match[1]) else "")
        name = re.sub(r"\([^()]*\)|（[^（）]*）", "", name).strip().rstrip("数")
        given = re.split(r"不变|假设|以内|之内|不够|不足以|无法|只够",match[3],1)[0]
        if given=="万":
            given = "万元"
        targets = []
        for i,label in enumerate(labels):
            if name == units[i] or any(alias in name for alias in aliases[i]) or any(
                name.endswith(label[j:]) for j in range(len(label)-1)
            ):
                targets.append(i)
        if not targets and name in {"","请将","本轮","本轮可用","将"}:
            targets = [i for i,unit in enumerate(units) if given and given==unit]
        if len(targets)!=1:
            raise ValueError("上限适用范围不明确，请指定资源或负担及其计量单位。")
        i = targets[0]
        if given and given!=units[i]:
            raise ValueError("上限单位与对应列不一致，需核实后复算。")
        if before:
            prior_unit = before[2].strip()
            if prior_unit == "万":
                prior_unit = "万元"
            if (prior_unit and prior_unit != units[i]) or (caps[i] is not None and _num(before[1]) != caps[i]):
                raise ValueError("起始额度或单位与上次口径不符，请核定变更基准。")
        value = _num(match[2])
        if "不变" in match[3] and caps[i]!=value:
            raise ValueError("声称维持的上限与原值不一致，需核对。")
        caps[i] = value
        if i == 0:
            pending = False
    return caps[0], caps[1], pending





def _unit_label(unit):
    return "" if unit in {"未明示","混合待核"} else unit


def _option_amount(row):
    resource = _unit_label(row["资源单位"])
    burden = _unit_label(row["负担单位"])
    effect = _unit_label(row["效果单位"])
    if row["资源"] is None:
        return f"原资源{_fmt(row['原资源'])}{resource}，增费未核定，实际占用及余量待核"
    result = f"用{_fmt(row['资源'])}{resource}，余{_fmt(row['余量'])}{resource}，负担{_fmt(row['负担'])}{burden}"
    if row["效果"] is not None:
        result += f"，效果{_fmt(row['效果'])}{effect}"
    return result


def _choice(selected, out, notes, warnings):
    for row in out:
        row["用户点选"] = row["组合"] == selected
    if not selected:
        return True
    row = next((r for r in out if r["用户点选"]), None)
    if not row:
        return False
    notes.insert(0, f"用户点选{selected}，{row['核验']}，{_option_amount(row)}。")
    if row["核验"]!="资源可行":
        warnings.append("点选方案与当前约束冲突，保留原选择，未自动替换。")
        return False
    return True


def _frontier(feasible, notes):
    """Minimize resource and burden, maximize effect. Equal vectors remain tied."""
    def dominates(a,b):
        return (a["资源"]<=b["资源"] and a["负担"]<=b["负担"] and a["效果"]>=b["效果"]
                and (a["资源"]<b["资源"] or a["负担"]<b["负担"] or a["效果"]>b["效果"]))
    frontier = []
    for r in feasible:
        r["帕累托前沿"] = not any(dominates(a,r) for a in feasible)
        if r["帕累托前沿"]:
            frontier.append(r)
    names = "、".join(r["组合"] for r in frontier[:12])
    if len(frontier)>1:
        notes.append(f"帕累托前沿共{len(frontier)}项，包括{names}。")
    def delta(a,b,key):
        diff = b[key]-a[key]
        return key+("增加" if diff>0 else "减少")+_fmt(abs(diff))+_unit_label(a[key+"单位"]) if diff else key+"相同"
    low = min(frontier,key=lambda r:(r["资源"],-r["效果"],r["负担"]))
    high = max(frontier,key=lambda r:(r["效果"],-r["资源"],-r["负担"]))
    if high!=low:
        notes.append(f"{high['组合']}较{low['组合']}"+ "、".join(delta(low,high,k) for k in ("效果","资源","负担"))+"。")
    for r in feasible:
        other = next((f for f in frontier if f["效果"]==r["效果"] and f["资源"]<r["资源"]),None)
        if other:
            notes.append(f"同等效果下，{other['组合']}较{r['组合']}少用{_fmt(r['资源']-other['资源'])}{r['资源单位']}，{delta(r,other,'负担')}。")
            break
    return frontier


_OBJECTIVES = {
    "资金效率": ("单位资源效果", max), "劳力占用": ("负担", min), "通行影响": ("负担", min),
    "资源节约": ("资源", min), "效果": ("效果", max), "覆盖面积": ("效果", max),
    "归因准确性": ("效果", max), "经费余量": ("余量", max),
}


def _objective(changes, effect):
    current = None
    for line in changes.splitlines():
        if "优先" in line and re.search("还没定|未确定|未定|尚未决定|待确认|尚未明确|还是",line):
            current = None
            continue
        for clause in re.split(r"[，,。；;]",line):
            if reserve_priority(clause):
                current = "经费余量"
                continue
            if "通行影响优先" in clause:
                current = "通行影响"
                continue
            if "归因" in clause and ("准确性" in clause or "精度" in clause) and any(
                marker in clause for marker in ("更在意","优先","更重视","首要目标")
            ):
                current = "归因准确性"
                continue
            if "优先" in clause and "劳力占用最少" in clause:
                current = "劳力占用"
                continue
            if "优先" in clause and ("性能恢复量" in clause or (effect.split("(")[0] and effect.split("(")[0] in clause)):
                current = "效果"
            for item in re.findall(r"(资金效率|劳力占用|资源节约|效果|覆盖面积)优先",clause):
                current = item
    return current


def _option_context(rows, data, text, notes, warnings):
    """Keep declared work and the measured extent separate, including after filtering."""
    single = [r for r in rows if "+" not in r["组合"] and r["原表已配对"]]
    if not single:
        return False
    pending = False
    if single[0]["比选目标"]=="归因准确性":
        fine = []
        for r in single:
            name = r["工作"]
            if "逐指标" in name:
                r["方法核查"] = r["组合"]+"逐指标保留差因，分别核实口径与原始值"
                if r["核验"]=="资源可行":
                    fine.append(r)
            elif "整体归因" in name:
                r["方法核查"] = r["组合"]+"整体归因可能合并不同指标的不同原因，需回查分项"
            if r.get("方法核查"):
                notes.append(r["方法核查"]+"。")
        if fine:
            if len({r.get("技术等级") for r in data if r.get("技术等级")})>1:
                fine = [r for r in fine if "技术等级" in r["工作"]] or fine
            notes.append("为保留分指标证据，建议先复核"+"、".join(r["组合"] for r in fine)+"的方法，不据此声称准确率更高。")
    if "等级" in text and any(k in text for k in ("归类","等级字段","等级标准")):
        missing = sum(not r.get("技术等级") or str(r.get("技术等级")) in {"空白","-","未知"} for r in data)
        if missing:
            pending = True
            warnings.append(f"{missing}条技术等级未核实。原表PQI等级描述路况，不能替代技术等级。建议单列待核，先查路线档案和分段依据，不用邻段或高低等级假设直接补录。")
    if "路段数量" in single[0]["效果口径"] and all(
            r.get("起点m") is not None and r.get("终点m") is not None for r in data):
        distinct = {tuple(r.get(k) for k in ("管理段","路线","方向","车道","起点m","终点m")) for r in data}
        for row in rows:
            row["独立区间数"] = len(distinct)
        notes.append(f"摘录按方向、车道和桩号去重为{len(distinct)}个区间，假设产出数量不等于新增物理路段。")
        missing_years = sorted({str(r["年份"]) for r in data if r.get("年份") and "PQI" in r and r["PQI"] in (None,"","空白","-")})
        if missing_years:
            notes.append("优先补评"+"、".join(missing_years)+"年缺失的PQI，相邻年份只供复核。")
    scale = {"公里":1000, "千米":1000, "延米":1, "米":1, "百米":100}.get(single[0]["效果单位"])
    if data and scale and all(r.get("起点m") is not None and r.get("终点m") is not None for r in data):
        spans = {}
        try:
            for r in data:
                key = tuple(r.get(k) for k in ("管理段","路线","地区","方向","车道"))
                a,b = _num(r["起点m"]), _num(r["终点m"])
                if b<=a:
                    raise ValueError
                spans.setdefault(key,[]).append((a,b))
        except ValueError:
            warnings.append("有效起终点不足，不能核实去重覆盖。")
            pending = True
        else:
            extent = Decimal(0)
            for group in spans.values():
                end = 0
                for a,b in sorted(group):
                    extent += max(0,b-max(a,end))
                    end = max(end,b)
            for r in rows:
                nominal = r["效果"]*scale
                inference = "类比" in r["工作"] or "推断" in r["工作"]
                r.update(摘录范围米=extent, 未覆盖米=max(0,extent-nominal), 假设工作量米=nominal,
                         覆盖性质="类比推断，不能替代实测" if inference else "按假设量测算，实际位置待核")
                r["效果范围核验"] = "超出摘录长度" if nominal>extent else "未超摘录长度，待核实际覆盖"
            notes.append(f"按方向车道合并同桩重复区间后共{_fmt(extent)}米。表中缺口按工作量不重叠估算。")
            if scope_note := declared_coverage(rows,data):
                notes.append(scope_note)
            if any("推断" in r["覆盖性质"] for r in rows):
                notes.append("类比推断不计为实测。")
            if any(r["假设工作量米"]>extent for r in rows):
                warnings.append("超出摘录范围的工作量只作情景比较，不认定为实际覆盖。")
                pending = True
    if "通行影响" in text and any("封道" in r["工作"] for r in single):
        for r in single:
            name = r["工作"]
            if "封道" in name:
                impact = "高，先核封闭时长和替代通道"
            elif "限速" in name:
                impact = "中，需核限速后的剩余通行能力"
            elif "夜间" in name:
                impact = "若夜间流量较低可减轻干扰，需核照明和许可"
            else:
                impact = "需核交通组织方式"
            r["通行影响初筛"] = impact
            notes.append(f"{r['组合']}通行影响初筛为{impact}。")
        warnings.append("按占道方式定性比较，劳力占用不能替代延误，仍需核分时交通量和可用窗口。")
        pending = True
    if data and (single[0]["效果单位"]=="百米" and "摘录范围米" not in single[0] or "工程量" in text and "措施" in text):
        try:
            total = sum(_num(r.get("长度m")) for r in data)
        except ValueError:
            warnings.append("检测长度缺失，保留候选量价对比，覆盖范围待核。")
            return True
        if single[0]["效果单位"]=="百米" and "摘录范围米" not in single[0]:
            for r in rows:
                r["效果范围核验"] = "超出摘录长度" if r["效果"]*100>total else "未超摘录长度，待核实际覆盖"
            if any("超出" in r["效果范围核验"] for r in rows):
                pending = True
                warnings.append(f"摘录原列共{_fmt(total)}米。超出该长度的百米数仅保留为给定假设产出，不能当作已覆盖的实测里程。")
        if "工程量" in text and "措施" in text:
            for r in single:
                full = "全线" in r["工作"] and not any(x in r["工作"] for x in ("重点","局部","分段"))
                if "沥青" in r["工作"]:
                    full = full and all("沥青" in str(x.get("路面")) for x in data)
                r["假设全线长度米"] = total if full else None
                r["长度口径"] = "按全线假设采用原列合计" if full else "措施对应分段待分配，不能用引用行代替覆盖范围"
    if "通行" in text and ("短时封闭" in text or "半幅" in text):
        warnings.append("保通复核按每段分别登记应急通道、可用宽度、绕行和避峰时段。未确认替代通道前不能由资源可行推出可以封闭，先核半幅通行条件。")
        pending = True
    if "断道" in text and "交叉" in text:
        warnings.append("各专业先按桩号、作业面和断道时段求交。共用车道或应急通道时错开，独立作业面且保通条件满足才可并行。现有候选仅能比较所列工作，缺各专业工期及实际占道范围。")
        pending = True
    return pending


def _unbound_comparison(out, notes, warnings):
    """No measured records, pairs, physical coverage or feasibility assertions."""
    ready=[]
    for row in out:
        reasons=[s for s in row["核验"].split("、") if s not in {"原表未配对","范围待核"}]
        row["假设量化条件"]="、".join(reasons) or "满足附单数值条件"
        row["假设目标并列第一"]=False
        row["假设目标位次"]=None
        if not reasons and row["目标状态"]=="quantified" and not row["实际额度待核"]:
            ready.append(row)
    if ready:
        objective=ready[0]["比选目标"]
        key,fn = _OBJECTIVES[objective]
        if all(r[key] is not None for r in ready):
            best=fn(r[key] for r in ready)
            for r in ready:
                r["假设目标并列第一"]=r[key]==best
                r["假设目标位次"]=1+sum(fn(o[key],r[key])!=r[key] for o in ready)
            names="、".join(r["组合"] for r in ready if r["假设目标并列第一"])
            notes.append(f"仅按附单假设，{objective}优先时数值排在首位的是{names}。")
    warnings.append("原表桩号单位待核，仅独立比较附单单项数值，不能认定实际覆盖、范围配对或可合选。")
    return False


def _options(lines, text, data, changes, notes, out, warnings, scope, *, provisional=False):
    header, body = _table(lines,"代号")
    if len(header)!=6 or not all(h.startswith(k) for h,k in zip(header[3:],("资源","效果","负担"))):
        raise ValueError("候选表缺少统一量纲的资源、效果或负担列。")
    resource, effect, burden = [h.partition("·")[2].strip().rstrip("}") if "·" in h else h for h in header[3:]]
    dimensions = [_dimension(x) for x in (resource, effect, burden)]
    limits = re.findall(r"上限(?:为|是|[:：])?\s*(\d+(?:\.\d+)?)[ \t]*([a-zA-Z\u4e00-\u9fff㎡%·]*)",text)
    if len(limits)!=1 or len(body)>50 or len({r[0] for r in body}) != len(body):
        raise ValueError("需唯一资源上限和不重复的候选代号，单次至多50项。")
    body = scope.narrow(body, notes, warnings)
    original, declared_unit = limits[0]
    if declared_unit and ("万元" if declared_unit=="万" else declared_unit)!=dimensions[0]:
        raise ValueError("原资源上限与候选列单位不同，核定单位前不作推荐。")
    cap,load_cap,uncertain = _option_limits(resource,burden,original,changes,[r[0] for r in body])
    edits=amendments(changes,[r[0] for r in body],dimensions[0])
    references = {r[0]:_refs(r[1],r[2]) for r in body}
    counts = {}
    for row in data:
        ref = str(row.get("行号",""))
        counts[ref] = counts.get(ref,0)+1
    unmatched = {code for code,refs in references.items() if any(counts.get(ref)!=1 for ref in refs)}
    if unmatched:
        warnings.append("当前记录中部分候选所引记录缺失或不唯一，只保留假设量价，不列入已配对方案。")
    elif provisional:
        notes.append("各候选引用行在本次候选记录中均能唯一定位，空间范围另核。")
    raw_effects = {r[0]:_num(r[4]) for r in body}
    for record in body:
        prefix = rf"(?:方案)?{re.escape(record[0])}(?:方案)?的?"
        for i,field in enumerate(("(?:资源|经费|费用|预算)","效果","负担"),3):
            record[i] = _fmt(_changed(changes,prefix+field,_num(record[i]),dimensions[i-3]))
    if load_cap is not None:
        notes.append(f"{burden}上限{_fmt(load_cap)}。")
    # Shared crews or funds constrain scheduling, not the number of projects.
    # Only explicit election rules can override the worksheet's election rule.
    policy = re.findall(r"(?:各?方案|项目|候选|安排|工作)(?:之间|相互|均)?互斥|只能选一个|可选一个或两个|最多选两个",text+"\n"+changes)
    if not policy and "互斥" in text:
        policy = ["互斥"]
    if not policy:
        raise ValueError("互斥或组合规则未给定。")
    pair = policy[-1] in ("可选一个或两个","最多选两个")
    notes.append(f"{resource}上限{_fmt(cap)}，效果为{effect}，负担为{burden}。"+("单项或两项相加，重叠不得合选。" if pair else "互斥单选。"))
    mixed = "、" in effect
    objective = _objective(changes,effect)
    traffic_missing = objective=="通行影响" and not any(
        k in burden for k in ("交通","通行","延误","车道小时","车次","断道","封道"))
    labor_missing = objective=="劳力占用" and (
        dimensions[2] not in {"人·天","人天","工时","工日","人日","人时"} or
        any(k in burden for k in ("交通","通行","延误","车道","设备")))
    funds_missing = objective=="经费余量" and dimensions[0] not in {"元","万元","亿元"}
    unmeasured = funds_missing or labor_missing or traffic_missing or (objective=="归因准确性" and "归因准确性" not in effect)
    if funds_missing:
        warnings.append("资源列未提供可比金额，工时或数量不能替代经费余量。")
    elif traffic_missing:
        warnings.append("未给通行影响的量化指标，不能把劳力或设备占用当作车辆延误进行优选。")
    elif labor_missing:
        warnings.append("未给可比的劳力占用，不能用交通延误或设备占用替代人工量优选。")
    elif unmeasured:
        warnings.append("当前优先核查归因准确性，表内没有对应实测值。覆盖量和资金效率不能替代准确性，需按指标分别核对归因证据，暂不指定量化优选。")
    status = "mixed_units" if mixed else "unmeasured" if unmeasured else "quantified" if objective else "unspecified"
    if mixed:
        warnings.append("效果列混用不同单位，须补分项数值，效果留空，不加总、不排序。")
    floor = None
    declared = "\n".join(line for line in text.splitlines() if "|" not in line)
    for limit in re.finditer(r"覆盖(?:度|里程|长度)(?:下限为|(?:下限)?(?:不能低于|不得低于|不低于|不少于|至少|改为|调整为))\s*(\d+(?:\.\d+)?)\s*([^，,。；;\s]+)",declared+"\n"+changes):
        if mixed or "覆盖" not in effect or limit[2]!=dimensions[1]:
            raise ValueError("覆盖下限与效果列的口径或单位不一致，核定后再比选。")
        floor = _num(limit[1])
    if floor is not None:
        notes.append(f"按覆盖下限{_fmt(floor)}{dimensions[1]}先筛选，再比较通过约束的选项。")
    annual_shortfall = any(k in text+changes for k in ("单年资金不足以覆盖全", "无法一次性覆盖全长"))
    if annual_shortfall:
        warnings.append("单年不能覆盖全长。分期方案只核合计，须按分界桩号、各年额度及施工量分解，逐期核应急通道和可用车道后再排期。")
    spatial_conflicts=named_overlaps(body,data) if pair and not provisional else set()
    for size in range(1,3 if pair and not provisional else 2):
        for group in combinations(body,size):
            code = "+".join(r[0] for r in group)
            cost,load = [sum(_num(r[i]) for r in group) for i in (3,5)]
            benefit = None if mixed else sum(_num(r[4]) for r in group)
            raw = raw_effects[code] if mixed and size==1 else None
            cost,reasons,amended=edits.bind([r[0] for r in group],cost,cap)
            if any(_excluded(changes,r[0]) for r in group):
                reasons.append("按补充条件排除")
            if annual_shortfall and any("单年" in r[1] and "全长" in r[1] for r in group):
                reasons.append("单年全长与年度资金条件冲突")
            if cost is not None and cost>cap:
                reasons.append("超限"+_fmt(cost-cap))
            if floor is not None and benefit<floor:
                reasons.append(f"覆盖不足{_fmt(floor-benefit)}{dimensions[1]}")
            if load_cap is not None and load>load_cap:
                reasons.append("负担超限"+_fmt(load-load_cap))
            missing = any(not counts.get(ref) for r in group for ref in references[r[0]])
            duplicate = any(counts.get(ref,0)>1 for r in group for ref in references[r[0]])
            identity = "、".join(label for flag,label in ((missing,"未见引用行"),(duplicate,"引用行不唯一")) if flag)
            paired = not identity and not provisional
            if identity:
                reasons.append("原表未配对")
            if provisional:
                reasons.append("范围待核")
            if paired and size==2 and (frozenset(r[0] for r in group) in spatial_conflicts or _overlap(group,data)):
                reasons.append("范围重叠，不能合选")
            state = "、".join(reasons) or "资源可行"
            out.append(dict(组合=code, 原表已配对=paired, 引用行号核对=identity or "所引行均唯一", 来源="+".join(r[2] for r in group), 工作="；".join(r[1] for r in group),
                            资源口径=resource, 资源单位=_dimension(resource), 资源上限=cap, 资源=cost, 余量=cap-cost if cost is not None else None,
                            效果口径=effect, 效果单位=_dimension(effect), 效果=benefit, 效果下限=floor, 原效果列值=raw,
                            比选目标=objective, 目标状态=status, 实际额度待核=uncertain,
                            单位资源效果=benefit/cost if cost and not mixed else None,
                            效率单位=f"{_dimension(effect)}/{_dimension(resource)}" if not mixed else "不可比",
                            负担单位=_dimension(burden), 负担上限=load_cap,
                            负担口径=burden, 负担=load, 核验=state,**amended))
    if provisional:
        return _unbound_comparison(out,notes,warnings)
    pending_edits=any(r.get("增费待核") or r.get("窗口待核") for r in out)
    if edits.constrained:
        notes.append("按调整后窗口核工期，工日和人日均不能替代实际工期。余量为负的排除，缺相应天数的保留待核。")
    for r in out:
        if r.get("增费待核") and "+" not in r["组合"]:
            room=r["可容增费上限"]
            detail=(f"至多容纳未定费用{_fmt(room)}{r['资源单位']}" if room is not None else "已核占用已超上限")
            warnings.append(f"{r['组合']}增费待核，{detail}。未计新增费用的差额不能列作实际余款。")
        elif r.get("新增费用") and "+" not in r["组合"]:
            notes.append(f"{r['组合']}已计入新增费用{_fmt(r['新增费用'])}{r['资源单位']}。")
    feasible = [r for r in out if r["核验"]=="资源可行"]
    notes.append(f"{len(out)}项中{len(feasible)}项符合所列约束。")
    conflicts = []
    for r in out:
        if r["核验"]=="资源可行":
            continue
        reasons = []
        for reason in r["核验"].split("、"):
            if reason.startswith("负担超限"):
                reason += _unit_label(r["负担单位"])
            elif reason.startswith("超限"):
                reason += _unit_label(r["资源单位"])
            reasons.append(reason)
        conflicts.append(r["组合"]+"、".join(reasons))
    if conflicts:
        notes.append("；".join(conflicts[:3])+("，其余见表。" if len(conflicts)>3 else "。"))
    choice_ok = _choice(scope.resolve({r["组合"] for r in out}),out,notes,warnings)
    frontier = _frontier(feasible,notes) if feasible and not mixed else []
    if uncertain:
        warnings.append("实际可动用额度未定，以下仅按上限试算。按实际额度从低到高，达到下列金额时相应前沿方案才进入选择范围。")
        warnings.append("、".join(f"{r['组合']}{_fmt(r['资源'])}{_unit_label(r['资源单位'])}"
                                 for r in sorted(frontier,key=lambda r:r["资源"]))+"。")
    if len(feasible)==1 and not mixed and not unmeasured and not uncertain:
        feasible[0]["目标优选"] = True
        if not feasible[0]["用户点选"] and status!="quantified":
            notes.append(f"{feasible[0]['组合']}{_option_amount(feasible[0])}。")
    if pending_edits:
        warnings.append("未核实窗口或追加费用的方案暂不进入优选，补齐后重算。")
    elif not feasible:
        warnings.append("没有满足当前量化约束的候选，须调整资源或负担上限后复算。")
    if feasible and not uncertain:
        if status=="unspecified" and len(feasible)>1 and choice_ok and not scope.picked:
            high = max(frontier,key=lambda r:(r["效果"],-r["资源"],-r["负担"]))
            light = min(frontier,key=lambda r:(r["负担"],r["资源"],-r["效果"]))
            notes.append(f"效果最高的{high['组合']}{_option_amount(high)}。")
            if high!=light:
                notes.append(f"若先减轻负担，可复核{light['组合']}。")
        if status=="quantified":
            key,fn = _OBJECTIVES[objective]
            for row in out:
                row["目标位次"] = None
            rank(feasible, key, fn)
            if objective == "经费余量":
                ordered = sorted(feasible, key=lambda r:r["目标位次"])
                notes.append("按可行方案经费余量由高到低排序，同值并列。"+
                             "、".join(f"{r['组合']}余{_fmt(r['余量'])}{r['资源单位']}" for r in ordered[:12])+"。")
            values = [r[key] for r in frontier if r[key] is not None]
            if not values:
                warnings.append("前沿方案资源为零，单位资源效果无定义，未按效率优选。")
            if values:
                best = fn(values)
                preferred = [r for r in frontier if r[key]==best]
                for r in preferred:
                    r["目标优选"] = True
                top = preferred[0]
                names = "、".join(r["组合"] for r in preferred[:12])
                details = ""
                if key=="单位资源效果":
                    details += f"，单位资源效果{_fmt(round(best,4))}{top['效率单位']}"
                if len(preferred)==1 and not top["用户点选"]:
                    details += "，"+_option_amount(top)
                notes.insert(int(any(r["用户点选"] for r in out)),f"按{objective}优先，可复核{names}{details}。")
                selected = next((r for r in out if r["用户点选"]),None)
                if selected and selected not in preferred:
                    notes.append(f"保留人工点选{selected['组合']}，目标优选仅作对照，未替换用户选择。")
    if pair and "均" in text and "且互不重叠" in text and any("重叠" in r["核验"] for r in out):
        warnings.append("文字声称互不重叠，但候选名称或范围存在交叉；若以文字假设为准，仅可作资源合计对照，实际组合待核。")
    if pair:
        warnings.append("合选前需核对完整边界与交叉占用。")
    else:
        notes.append("引用行只作定位，不能推定方案覆盖全段。")
    if "尾款台账登记后" in text and "新增拨付" in text:
        notes.append("存量账登记已完项目、尾款金额、结转来源和清偿状态。新增账列候选、年度额度和拨付条件，尾款登记后再核新增拨付。")
        if "优先清偿" in text:
            warnings.append("先用结转资金清偿尾款。未给尾款和资金来源明细，表中余量仅为候选试算，不能视作可拨款余额。")
    pending = _option_context(out,data,changes+"\n"+text,notes,warnings)
    return choice_ok and not uncertain and not unmeasured and not unmatched and not pending and not pending_edits


def _quantity(data, notes, out, warnings):
    groups = {}
    for r in data:
        keys = ("年份","路线","管理段","地区","方向","车道","路面")
        group = tuple(r.get(k,"") for k in keys)
        length = _num(r["长度m"])
        a,b = _num(r["起点m"]),_num(r["终点m"])
        spans = groups.setdefault(group,[])
        if length!=b-a or any(max(a,x)<min(b,y) for x,y in spans):
            raise ValueError("存在重复区间或长度与桩差不符，须分段核准后汇总。")
        spans.append((a,b))
        out.append(dict(类型="检测长度明细", 来源=r["行号"], **dict(zip(keys,group)), 起点米=a, 终点米=b, 检测长度米=length))
    for group,spans in groups.items():
        notes.append("/".join(str(v) for v in group if v)+f"共{len(spans)}段，原列长度合计{_fmt(sum(b-a for a,b in spans))}米，已按终点减起点复核。")
    warnings.append("检测长度仅供界定范围。缺分措施清单、计量单位、净宽厚度、扣除规则和包含范围，不能确认工程量可比或直接换算面积、体积。")


def _statistics(kind, out, warnings):
    """Only locally generated counts and aggregates may cross the model boundary."""
    if not kind:
        return {}
    if kind=="候选比选":
        out = [r for r in out if "组合" in r]
    stats = {"type":kind,"computed_count":len(out),"warning_count":len(warnings)}
    feasible = {"年内交接":"窗口内可行","候选比选":"资源可行"}
    if kind in feasible:
        stats["feasible_count"] = sum(r.get("核验") == feasible[kind] for r in out)
    if kind == "分期投资":
        stats["computed_count"] = len({r["方案"] for r in out})
        stats["feasible_count"] = len({r["方案"] for r in out if r.get("整套核验")=="逐年可行"})
        stats["overrun_count"] = sum(r["余额"]<0 for r in out)
    for key, name in (("年末值","score"),("余额","balance"),("含税价款元","amount_cny"),
                      ("余量","resource_left"),("余裕天数","spare_days")):
        values = [r[key] for r in out if r.get(key) is not None]
        if values:
            stats[name+"_range"] = [min(values),max(values)]
    # The model gets bounded derived summaries, never free-text columns.
    fields = {
        "分期投资":("方案",("累计支出","支出极差","覆盖行数","占用天数","整套核验")),
        "性能情景":("情景",("年末值","累计折减分","假定误差分","假定覆盖率百分数")),
        "年内交接":("安排",("交件日序","余裕天数","每日剩余班组数","班组日","覆盖行数","未覆盖行数","核验")),
        "候选比选":("组合",("资源","余量","效果","负担","单位资源效果","核验")),
    }
    if kind in fields:
        code_key, columns = fields[kind]
        summary = {}
        for row in out:
            code = str(row.get(code_key,""))
            if not re.fullmatch(r"[甲乙丙丁戊己庚辛壬癸A-Z](?:\+[甲乙丙丁戊己庚辛壬癸A-Z])?",code):
                continue
            summary[code] = {"id":code,**{k:row[k] for k in columns if k in row}}
        if kind in {"分期投资","性能情景"}:
            for row in out:
                code = str(row.get(code_key,""))
                if code not in summary:
                    continue
                annual = summary[code].setdefault("annual",{})
                if kind=="分期投资":
                    annual[str(row["年度"])] = dict(spent=row["支出"],available=row["可用"],remaining=row["余额"])
                elif "情景年份" in row:
                    annual[str(row["情景年份"])] = dict(score=row["年末值"],loss=row["年度降幅分"])
        stats["alternatives"] = list(summary.values())[:12]
    if kind=="滚动排期":
        stats.update(amount_unit="万元",feasible_count=out[0]["可行排期总数"] if out else 0,alternatives=[])
        stats["status"] = ("feasible" if stats["feasible_count"] else "infeasible") if out else "unresolved"
        if not out:
            stats["feasible_count"] = None
        groups = {}
        for row in out:
            option = groups.setdefault(row["方案"],{"id":row["方案"],"annual":{},"windows":{},"costs":{}})
            option["annual"][str(row["调整年度"])] = {
                "spent":row["当年总支出万元"],"remaining":row["当年余量万元"],"cap":row["当年到位万元"]}
            if row["项目"]:
                option["windows"][row["项目"]] = [row["调整年度"],row["开工月"],row["结束月"]]
                option["costs"][row["项目"]] = row["预算万元"]
        if stats["feasible_count"]:
            stats["alternatives"] = list(groups.values())
        elif groups:
            stats["infeasible_comparison"] = next(iter(groups.values()))
            stats["minimum_gap_wan"] = sum(max(0,-year["remaining"]) for year in stats["infeasible_comparison"]["annual"].values())
    if kind=="单项估价" and warnings:
        return stats
    if kind in {"单项估价","计划量价","补测能力"} and out:
        money = {"单项估价":"含税价款元","计划量价":"计划费用元","补测能力":"费用元"}[kind]
        stats.update(amount_unit="元",total_amount=out[0][money] if kind=="补测能力" else sum(r[money] for r in out))
        stats["items"] = [{"id":i,"amount":r[money]} for i,r in enumerate(out[:12],1)]
        if kind=="计划量价":
            stats["original_plan_only"] = True
            stats["reprice_required"] = [i for i,r in enumerate(out,1) if r.get("计价状态")=="旧计划对照"]
        if kind=="单项估价":
            stats["area_m2"] = sum(r["计量面积平方米"] for r in out)
    if kind=="候选比选":
        selected = next((r for r in out if r.get("用户点选") and re.fullmatch(_OPTION_ID,r["组合"])),None)
        objective = out[0].get("比选目标") if out else None
        stats["objective"] = {"资金效率":"efficiency","劳力占用":"burden","通行影响":"burden","资源节约":"resource","经费余量":"resource",
                              "效果":"effect","覆盖面积":"effect","归因准确性":"attribution_accuracy"}.get(objective)
        stats["objective_status"] = out[0]["目标状态"] if out else "unspecified"
        stats["selected"] = selected["组合"] if selected else None
        stats["selected_feasible"] = selected["核验"]=="资源可行" if selected else None
        stats["frontier"] = [r["组合"] for r in out if r.get("帕累托前沿") and re.fullmatch(_OPTION_ID,r["组合"])][:12]
        stats["available_unconfirmed"] = bool(out and out[0]["实际额度待核"])
        stats["pending_amendments"] = any(r.get("增费待核") or r.get("窗口待核") for r in out)
        stats["resource_cap"] = out[0]["资源上限"] if out else None
        stats["burden_cap"] = out[0]["负担上限"] if out else None
        stats["unmatched_count"] = sum(r.get("原表已配对") is False for r in out)
        if any("范围待核" in r["核验"] for r in out):
            stats["provisional"]=True
        stats["mixed_effect_units"] = any(r.get("效果单位")=="混合待核" for r in out)
        stats["preferred"] = [r["组合"] for r in out if r.get("目标优选") and re.fullmatch(_OPTION_ID,r["组合"])]
    if kind=="分期投资" and out:
        stats["baseline"] = next((r["方案"] for r in out if r["指定基准"]),None)
        stats["amount_unit"] = out[0]["金额单位"]
    aggregate_fields = {
        "简单年均成本":("单价万元每公里","上限万元每公里","余量万元每公里","年均下界万元每公里","年均上界万元每公里"),
        "触阈时间":("首次低于年份","首次低于所需整年","假设阈值分","假设年降幅分"),
        "介入时序":("首年投入万元","次年投入万元","年度上限万元","首年余量万元","总投入万元"),
        "延迟费用":("顺延范围米","调度万元","月窝工万元","延迟天数","计费月天数","顺延试算万元","盈亏平衡月"),
        "错峰施工":("占用天数","窗口余量天","绕行成本万元","后段年降幅分","后段等待损失分","作业期暴露车次"),
    }
    if kind in aggregate_fields:
        stats["comparisons"] = [{"id":i,**{k:r[k] for k in aggregate_fields[kind] if k in r}}
                                for i,r in enumerate(out[:12],1)]
    if kind=="衰减区间":
        stats["separate_count"] = sum("推迟年数" not in r for r in out)
    return stats


def analyze_worksheet(question: str, rows: list[dict], *, instructions: str = "", followups: list[str] | None = None, provisional=False) -> dict:
    """Compute only supported, explicitly identified worksheet tables."""
    text = instructions.translate(str.maketrans("（）％｜","()%|"))
    changes = _replay(question,followups)
    scope = comparison(changes)
    lines = []
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r"[|\s:-]+",line):
            continue
        lines.append([x.strip() for x in line.strip().strip("|").split("|")] if "|" in line else [])
    keys = {line[0] for line in lines if line}
    notes, out, warnings = [], [], []
    complete = True
    kind = ""
    try:
        primary = keys & {"新增额度","基期摘录","作业范围","建议年度","代号"}
        unique = primary | ({"年度","资金口径"} if "新增额度" in primary else set())
        if len(primary)>1 or any(sum(bool(line) and line[0]==key for line in lines)>1 for key in unique):
            kind = "工作单待核"
            raise ValueError("存在多份工作单或重复主表，请分开核算并指定当前版本。")
        if "新增额度" in keys:
            kind = "分期投资"
            _investment(lines,text,changes,notes,out,warnings,scope)
            if rows:
                for r in out:
                    r["未覆盖行数"] = (len(rows)-r["覆盖行数"] if r["整套核验"]=="逐年可行"
                                    and len(rows)>=r["覆盖行数"] else None)
                if any(r["覆盖行数"]>len(rows) for r in out):
                    warnings.append("假设覆盖数超过当前摘录行数，剩余需求待核。")
                    complete = False
                elif any(r["未覆盖行数"] is not None for r in out):
                    notes.append("若覆盖行均不重复，可行方案的剩余需求为"+"、".join(f"{r['方案']}{r['未覆盖行数']}行" for r in out if r["年度"]==out[0]["年度"] and r["未覆盖行数"] is not None)+"。")
        elif "基期摘录" in keys:
            kind = "性能情景"
            complete = _projection(lines,rows,changes,notes,out,warnings)
            complete = complete and not re.search("触发|启动养护|介入",changes)
        elif "作业范围" in keys:
            kind = "单项估价"
            complete = _estimate(lines,rows,changes,notes,out,warnings)
        elif "建议年度" in keys:
            kind = "年内交接"
            declared = "\n".join(line for line in text.splitlines() if "|" not in line)
            complete = _window(lines,changes,notes,out,warnings,rows,scope,declared=declared)
        elif "代号" in keys and "候选工作" in text:
            kind = "候选比选"
            complete = _options(lines,text,rows,changes,notes,out,warnings,scope,provisional=provisional)
            if not provisional and "工程量" in question and "长度" in question:
                _quantity(rows,notes,out,warnings)
                complete = False
        elif rows and "工程量" in question and "计量单位" in question:
            kind = "工程量口径"
            _quantity(rows,notes,out,warnings)
            complete = False
        else:
            from .worksheet_scenarios import scenario
            kind = "委托试算"
            kind, complete = scenario(changes,rows,notes,out,warnings,initial=question)
    except (ValueError, KeyError, StopIteration, InvalidOperation, TypeError, IndexError) as exc:
        complete = False
        warnings.append(str(exc) if type(exc) is ValueError and str(exc).endswith("。") else "表头、年度、行号或数值不完整，尚不能完成核算。")
    if kind and followups and re.search(r"(?:只结转|部分结转|按比例结转|结转比例|结转一半|结转\d+%|结转上限)", changes):
        complete = False
        warnings.append("变更含非全额结转条件，所列为原规则对照，不能作为变更后的余额。")
    if kind and "撤销对象待核" in changes:
        warnings.append("撤销对象不明确，保留上次明确口径供复核。")
        complete = False
    if any(r.get("效果单位")=="混合待核" for r in out):
        complete = False
    for row in out:
        for k,v in row.items():
            if isinstance(v,Decimal):
                row[k] = int(v) if v == int(v) else float(v)
    evidence = _statistics(kind,out,warnings)
    if kind in {"分期投资","候选比选","年内交接"}:
        excluded = {code for code in (scope.members or ()) if _excluded(changes,code)}
        complete = scope.reconcile(kind,out,evidence,warnings,excluded) and complete
        evidence["warning_count"] = len(warnings)
    summary = "工作单假设试算，仅供内部复核。" + "".join(notes+warnings) if kind else ""
    return dict(applicable=bool(kind), summary=summary, rows=out, warnings=warnings,
                complete=bool(kind and complete and out),
                evidence=evidence)
