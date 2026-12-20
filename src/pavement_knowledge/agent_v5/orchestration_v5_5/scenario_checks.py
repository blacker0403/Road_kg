"""Independent checks on explicit comparison scenarios, with no normative inference."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from statistics import mean

from .scenario_quantities import quantify
from .worksheet import _fmt, _num, _replay

_METRICS = ("PQI", "PCI", "RQI", "RDI", "PBI")
_N = r"\d+(?:\.\d+)?"
_C = r"[\d一二两三四五六七八九十]+"
_ID = ("路线","管理段","地区","方向","车道","路面","构造物","技术等级")
_SPAN = ("起点m","终点m")


def _count(value):
    if value.isdigit():
        return int(value)
    digits = "零一二三四五六七八九"
    value = value.replace("两","二")
    if "十" in value:
        left,right = value.split("十")
        return 10*(digits.index(left) if left else 1)+(digits.index(right) if right else 0)
    return digits.index(value)


def _value(row,key):
    try:
        return _num(row.get(key))
    except ValueError:
        return None


def _year(row):
    return _num(row.get("年份"),integer=True)


def _same(row,keys):
    return tuple(_num(row[k]) if k in _SPAN and k in row else str(row.get(k,"")).strip() for k in keys)


def _groups(rows):
    units = defaultdict(list)
    for row in rows:
        units[_same(row,_ID+_SPAN)].append(row)
    return [sorted(group,key=_year) for group in units.values()]


def _source(rows):
    return "、".join(str(r.get("行号","行号待核")) for r in rows)


def _station(value):
    km,_,part = value.lstrip("Kk").partition("+")
    if part and int(part)>=1000:
        raise ValueError("桩号米位须小于1000。")
    return int(km)*1000+int(part) if part else int(km)


def _range_checks(text,rows,out,notes,warnings):
    station = r"(?:[Kk]\d+\+\d{1,3}|\d{3,})"
    pattern = rf"({station})\s*(?:至|到|—|-)\s*({station})(?:米|m)?[，,]?(?:共|这|全长|总长|长)\s*({_N})(?:米|m)"
    claims = {}
    for x,y,n in re.findall(pattern,text):
        a,b = _station(x),_station(y)
        claims[a,b] = _num(n)
    if not claims:
        return False
    changes = re.findall(rf"长度(?:更正为|修正为|修改为|改为|调整为)({_N})(?:米|m)",text)
    corrected = len(claims)==1 and bool(changes)
    if corrected:
        claims[next(iter(claims))] = _num(changes[-1])
    units = _groups(rows)
    for (a,b),declared in claims.items():
        if b<=a:
            raise ValueError("委托桩号方向或边界待核。")
        conflict = declared!=b-a
        single = len(units)==1
        ref = units[0][0]
        offset = a-_num(ref["起点m"]) if single else None
        end_offset = b-_num(ref["终点m"]) if single else None
        if not conflict and not offset and not end_offset and not corrected:
            continue
        out.append(dict(核查项="范围",来源="委托与"+_source(rows),声明起点米=a,声明终点米=b,
                        声称长度米=declared,桩差米=b-a,起点偏移米=offset,终点偏移米=end_offset))
        if corrected and not conflict:
            notes.append(f"按更正后的长度复核，{b}−{a}={b-a}米，与声明一致。")
        if conflict:
            notes.append(f"委托桩差{b}−{a}={b-a}米，与声称{_fmt(declared)}米相差{_fmt(abs(declared-b+a))}米。")
        if offset or end_offset:
            notes.append(f"委托[{a},{b})与摘录[{ref['起点m']},{ref['终点m']})米起点偏移{_fmt(offset)}米，终点偏移{_fmt(end_offset)}米，不能当作同一范围。")
    if any(r["声称长度米"]!=r["桩差米"] or r["起点偏移米"] or r["终点偏移米"] for r in out if r["核查项"]=="范围"):
        warnings.append("请核定以桩号还是文字长度为准；核定前仅按摘录范围作对照，不外推相邻段。")
    return bool(out)


def _baseline(groups,metric,year,first,last,out,notes,warnings):
    if not 0<=last-first<=100:
        raise ValueError("均值窗口顺序或年数待核。")
    for group in groups:
        observed = {_year(r):_value(r,metric) for r in group}
        if len(observed)!=len(group):
            raise ValueError("同一单元同年记录不唯一，不能直接求平均。")
        values = [observed[y] for y in range(first,last+1) if observed.get(y) is not None]
        missing = [str(y) for y in range(first,last+1) if observed.get(y) is None]
        partial = mean(values) if values else None
        base = observed.get(year)
        out.append(dict(核查项="基准对照",来源=_source(group),指标=metric,基期年=year,基准分=base,
                        窗口起年=first,窗口末年=last,有效年数=len(values),缺测年份="、".join(missing),
                        可用年均值分=partial,完整期均值分=None if missing else partial))
        if base is not None:
            notes.append(f"{year}年{metric}为{_fmt(base)}分，可作单年基准。")
        else:
            warnings.append(f"{year}年{metric}缺测，单年基准不可用。")
        if partial is not None:
            notes.append(f"{first}–{last}年只按{len(values)}个有值年份求均值，{metric}为{_fmt(partial)}分。")
        if missing:
            warnings.append("、".join(missing)+"年缺测，不能报告为完整期均值。")
        warnings.append("时间基准只代表原检测单元，不能由整段值拆出未观测的空间分区差异。")


def _chosen_baseline(followups,out,notes,warnings):
    """Carry the latest explicit baseline into the deliverable. No new effective observations."""
    selected=None
    for line in followups:
        for match in re.finditer(r"(?:选|选择|采用|改用|按|以)(?:(\d{4})年(?:竣工)?值?|(?:[一二三四五六七八九十\d]+年|多年|窗口)?均值)(?:做|作|为|作为)基[准期]",line):
            selected=int(match[1]) if match[1] else "窗口均值"
    if selected is None:
        return
    for record in out:
        if record.get("核查项")=="基准对照":
            if selected=="窗口均值":
                record.update(选定基准=selected,选定完整基准分=record["完整期均值分"])
                notes.append("按用户指定的窗口均值作对照。缺测年份未补，已观测年份均值与完整期均值分别列示。")
            elif selected==record["基期年"]:
                record.update(选定基准="单年",选定完整基准分=record["基准分"])
                notes.append(f"按用户指定{selected}年单期值作为对照基准。")
            else:
                warnings.append("指定年份未与原单年基准配对，暂不切换。")
        if record.get("核查项")=="端点变化" and isinstance(selected,int):
            record["指定基期"]=selected
            if selected==record["基期年"]:
                record["对照用途"]="自基期起实测变化"
            elif selected>=record["末年"]:
                record["对照用途"]="基期前变化"
                warnings.append(f"指定{selected}年为基期，缺少后续同口径实测，只保留此前变化作参考。")
            else:
                record["对照用途"]="原窗口对照"
                warnings.append("指定基期与原窗口起年不同，原端点变化不能用作基期后效果。")
    if isinstance(selected,int) and any(r.get("对照用途")=="自基期起实测变化" for r in out):
        notes.append(f"按用户指定{selected}年为基期，已列同范围的后续实测变化。")


def _bands(rows,metric,cuts,out,notes,warnings):
    marks = [_num(n) for n in re.findall(_N,cuts)]
    if len(marks)<2 or sorted(set(marks))!=marks:
        raise ValueError("阈值应按从小到大列明且不得重复。")
    for row in rows:
        value = _value(row,metric)
        if value is None:
            position = "缺值"
        elif value in marks:
            position = "等于"+_fmt(value)
        elif value<marks[0]:
            position = "低于"+_fmt(marks[0])
        elif value>marks[-1]:
            position = "高于"+_fmt(marks[-1])
        else:
            a,b = next((a,b) for a,b in zip(marks,marks[1:]) if a<value<b)
            position = f"{_fmt(a)}与{_fmt(b)}之间"
        out.append(dict(核查项="假设阈值",来源=_source([row]),年份=_year(row),指标=metric,
                        原值分=value,数值位置=position,处治类别="待核"))
        notes.append(f"{_source([row])} {metric}{_fmt(value) if value is not None else '空白'}，{position}。")
    warnings.append(f"{len(marks)}个分界可形成{len(marks)+1}个开区间；端点归属、分界方向及区间与类别的对应规则未核定，不能据此认定正式养护等级。")


def _neighbors(rows,ref,metric,value,out,notes,warnings):
    matches = [r for r in rows if str(r.get("行号"))==ref]
    if len(matches)!=1:
        raise ValueError("假设所指摘录行缺失或不唯一。")
    base = matches[0]
    old = _value(base,metric)
    if old is None or not 0<=value<=100:
        raise ValueError("基准值缺失或假设指标超出取值范围。")
    notes.append(f"{ref}原{metric}为{_fmt(old)}分，改用假设值{_fmt(value)}分，假设减原值={_fmt(value-old)}分。")
    for row in rows:
        if _same(row,_ID)!=_same(base,_ID) or _year(row)!=_year(base):
            continue
        if not (_num(row["终点m"])==_num(base["起点m"]) or _num(row["起点m"])==_num(base["终点m"])):
            continue
        observed = _value(row,metric)
        if observed is None:
            warnings.append("相邻段同项指标缺测，未插值。")
            continue
        out.append(dict(核查项="局部情景",来源=_source([base,row]),年份=_year(base),指标=metric,
                        原值分=old,假设值分=value,邻段原值分=observed,假设减邻段分=value-observed,
                        假设减原值分=value-old,原值减邻段分=old-observed))
        notes.append(f"与同年相接的{_source([row])}（{_fmt(observed)}分）相比，原差{_fmt(old-observed)}分，假设差{_fmt(value-observed)}分。")
    if not any(r["核查项"]=="局部情景" for r in out):
        warnings.append("没有可核对的同年同口径相邻记录。")
    notes.append("假设差异仅支持单列复核，不能回写检测值或据此确定施工分界。")


def _trends(groups,metrics,factors,out,notes,warnings):
    for group in groups:
        for metric in metrics:
            pairs = [(_year(r),_value(r,metric),r) for r in group if _value(r,metric) is not None]
            if len(pairs)<2:
                warnings.append(f"{metric}缺少两个可用年度。")
                continue
            years = {y for y,_,_ in pairs}
            if len(years)!=len(pairs):
                warnings.append(f"{metric}同年有重叠记录，需明确取值口径。")
                continue
            first,x,left = pairs[0]
            last,y,right = pairs[-1]
            span = last-first
            if not 1<=span<=150:
                raise ValueError("观测年份跨度待核。")
            delta = y-x
            rate = -delta/span
            missing = [str(v) for v in range(first,last+1) if v not in years]
            low = high = None
            if factors and rate>0:
                low,high = sorted(rate*k for k in factors)
            annual = [b[1]-a[1] for a,b in zip(pairs,pairs[1:])]
            reversal = min(annual)<0<max(annual)
            if reversal:
                notes.append(f"{metric}观测变化方向反转，区间最低{_fmt(min(p[1] for p in pairs))}分，不能直接当作单调衰减。")
            out.append(dict(核查项="端点变化",来源=_source([p[2] for p in pairs]),走势反转=reversal,
                            观测期内最低分=min(p[1] for p in pairs),指标=metric,基期年=first,末年=last,
                            基期分=x,末年分=y,实际间隔年=span,变化分=delta,年均变化分=-rate,
                            假设年衰减下界分=low,假设年衰减上界分=high,未观测年份="、".join(missing)))
            notes.append(f"{metric} {first}–{last}年，{_fmt(y)}−{_fmt(x)}={_fmt(delta)}分，年均变化{-rate:.3f}分/年。")
            if missing:
                notes.append("、".join(missing)+"年无值，按实际跨年数计算，不补值。")
            if low is not None:
                notes.append(f"假设对照年衰减{low:.3f}–{high:.3f}分/年。")
            elif factors:
                warnings.append(f"{metric}未呈净衰减，不套用相对减缓率。")
    if factors:
        warnings.append("对照采用端点年均衰减乘相对系数，仅为假设；缺同条件实测、初值和介入阈值，不能据此确定养护周期。")



def _cycles(groups,period,limit,as_of,out,notes,warnings,metrics):
    if period<1:
        raise ValueError("检测周期须为正数。")
    cutoff = as_of or max(_year(r) for group in groups for r in group)
    notes.append(f"以{cutoff}年为核查时点（{'委托指定' if as_of else '摘录最近年'}），每{period}年一轮，超过{limit}轮须时滞严格大于{limit*period}年。")
    count = 0
    for group in groups:
        observed = [r for r in group if _year(r)<=cutoff and
                    all(_value(r,m) is not None for m in metrics)]
        if not observed:
            warnings.append("存在核查时点前无完整指标的单元，不按缺测行刷新时点。")
            continue
        latest = _year(observed[-1])
        if cutoff-latest>period*limit:
            count+=1
        for r in observed:
            age = cutoff-_year(r)
            cycles = Decimal(age)/period
            out.append(dict(核查项="时滞",来源=_source([r]),指标="、".join(metrics),检测年=_year(r),核查年=cutoff,
                            本单元超期未更新=bool(cutoff-latest>period*limit and r is observed[-1]),
                            时滞年=age,周期年=period,时滞周期=cycles,超过周期限制=age>period*limit,
                            后续已有记录=latest>_year(r),本单元最近年=latest))
            notes.append(f"{_source([r])} {_year(r)}年距核查年{age}年，即{cycles:.2f}轮。")
    notes.append(f"按同一空间单元最近记录核算，超期未更新{count}个；旧记录的年龄不等于路段未更新时长。")
    if not as_of:
        notes.append("摘录最新年不能证明外部完整检测台账也截至该年。")


def _case_costs(text,groups,notes,warnings):
    prices = re.findall(rf"每百米({_C}|{_N})万元",text)
    if len(prices)!=2 or len(groups)!=1:
        return
    lengths = {_num(r["长度m"]) for r in groups[0]}
    if len(lengths)!=1:
        warnings.append("历年长度不一致，按百米估算须先定范围。")
        return
    length = lengths.pop()
    costs = [length*(_num(p) if re.fullmatch(_N,p) else _count(p))/100 for p in prices]
    notes.append(f"仅按摘录{_fmt(length)}米线性折算（历年不重复累计），两项假设费用依次为{_fmt(costs[0])}万元、{_fmt(costs[1])}万元，共{_fmt(sum(costs))}万元。")


def _result(out,notes,warnings):
    active = bool(out or notes or warnings)
    evidence = {}
    if active:
        evidence = dict(checks=sorted({r["核查项"] for r in out}),row_count=len(out),
                        needs_review=bool(warnings))
        if any(r["核查项"]=="时滞" for r in out):
            evidence["stale_units"] = sum(r.get("本单元超期未更新",False) for r in out)
        derived = ("桩差米","起点偏移米","终点偏移米","可用年均值分","有效年数","假设减邻段分","假设减原值分",
                   "年均变化分","假设年衰减下界分","假设年衰减上界分","时滞周期","超过周期限制","后续已有记录")
        for row in out:
            for key,value in row.items():
                if isinstance(value,Decimal):
                    row[key] = int(value) if int(value)==value else float(value)
        evidence["derived"] = [{k:r[k] for k in derived if r.get(k) is not None} for r in out[:12]]
    warnings = list(dict.fromkeys(warnings))
    return dict(applicable=active,summary="".join(notes+warnings),rows=out,evidence=evidence,
                warnings=warnings,complete=bool(out and not warnings))


def analyze_scenarios(question, rows, *, followups=(), instructions="", unit_prices_handled=False):
    """Read user-authored assumptions and mapped observations only, never execute prose."""
    notes,out,warnings = [],[],[]
    text = _replay(question,followups).replace("％","%")
    try:
        if any(len({str(r[k]) for r in rows if r.get(k)})>1 for k in ("项目ID","project_id")):
            warnings.append("项目标识不一致，不能跨项目绑定假设。")
            return _result(out,notes,warnings)
        if rows:
            _range_checks(text,rows,out,notes,warnings)
        if not warnings:
            quantify(text, rows, _groups, out, notes, warnings, unit_prices_handled=unit_prices_handled)
        if not rows:
            return _result(out,notes,warnings)
        if not re.search(r"基准|阈值|假设|情景|衰减速率|触发|基期|周期",text):
            return _result(out,notes,warnings)
        groups = _groups(rows)
        base = re.findall(r"以(\d{4})年(?:完整)?(PCI|PQI|RQI|PBI|RDI)(?:数据)?(?:做|为|作)基准",text)
        window = re.findall(r"以(\d{4})年?[至到](\d{4})年?[^；。\n]{0,8}均值",text)
        if base and window:
            year,metric = base[-1]
            first,last = window[-1]
            _baseline(groups,metric,int(year),int(first),int(last),out,notes,warnings)
        marks = re.findall(rf"(PCI|PQI|RQI|PBI|RDI)(?:处置|分级)?阈值(?:划在|改为|为|调整为|设为)\s*({_N}(?:[、,，]\s*{_N})+)",text)
        if marks:
            _bands(rows,*marks[-1],out,notes,warnings)
        changes = re.findall(rf"(摘\d+)(?:路)?段?(PCI|PQI|RQI|PBI|RDI)(?:从{_N})?(?:骤降至|降至|升至|改为|调整为|修正为)({_N})",text)
        if changes and ("假设" in text or "情景" in text) and not any(row["核查项"]=="假设补测范围" for row in out):
            active = {(ref,k):_num(v) for ref,k,v in changes}
            for (ref,metric),value in active.items():
                _neighbors(rows,ref,metric,value,out,notes,warnings)
        relative = re.findall(rf"衰减速率[^；。\n]{{0,20}}?(低|降低|下降|高|增加|提高)约?({_N})%\s*[至到~—-]\s*({_N})%",text)
        trigger = re.search(r"(PCI|PQI|RQI)[^。\n]{0,32}触发[^。\n]{0,18}(?:介入|养护)",text)
        if any(row["核查项"] in {"假设联合门槛","假设资源取舍"} for row in out):
            trigger = None
        anchors = re.findall(r"以(\d{4})年(?:竣工)?值为基期",text)
        if relative or trigger or len(anchors)>=2:
            factors = None
            if relative:
                direction,a,b = relative[-1]
                sign = -1 if direction in {"低","降低","下降"} else 1
                if _num(a)>_num(b) or (sign==-1 and _num(b)>100):
                    raise ValueError("相对衰减区间无效。")
                factors = [1+sign*_num(x)/100 for x in (a,b)]
                notes.append(f"相对系数{_fmt(min(factors))}–{_fmt(max(factors))}，年均衰减=(基期分−末年分)/实际间隔年。")
            metrics = [trigger[1]] if trigger else [k for k in _METRICS if any(_value(r,k) is not None for r in rows)]
            _trends(groups,metrics,factors,out,notes,warnings)
            if trigger:
                thresholds = re.findall(rf"{trigger[1]}(?:介入|触发)?阈值(?:为|取|调整为|改为)({_N})分?",text)
                if thresholds:
                    threshold = _num(thresholds[-1])
                    notes.append(f"仅以补充假设阈值{_fmt(threshold)}分作对照。")
                    for record in out:
                        if record.get("核查项")=="端点变化":
                            record["假设阈值分"] = threshold
                            record["末值减阈值分"] = record["末年分"]-threshold
                    warnings.append("假设阈值不代表已审核规则；缺少已验证衰减曲线，不能据此认定计划偏差年数。")
                else:
                    warnings.append("实测变化不能推出介入阈值；未核定适用阈值和衰减曲线，不能判定计划提前或滞后年数。")
            if len(anchors)>=2:
                _case_costs(text,groups,notes,warnings)
                warnings.append(f"{anchors[0]}年基准只支持已观测区间，{anchors[1]}年起外推还需后续复测或衰减模型。两条记录不能验证两年目标或养护因果效果。")
        if followups and (base and window or len(anchors)>=2):
            _chosen_baseline(followups,out,notes,warnings)
        periods = re.findall(rf"周期(?:为|改为|调整为)?每?({_C})年(?:一轮|一次)",text)
        limits = re.findall(rf"超(?:过)?({_C})个?周期",text)
        if periods and limits:
            cutoff = re.findall(r"以(\d{4})年为(?:核查时点|基准日|截止年)",text)
            metrics = [m for m in _METRICS if m in text]
            _cycles(groups,_count(periods[-1]),_count(limits[-1]),int(cutoff[-1]) if cutoff else None,out,notes,warnings,metrics)
    except (ValueError,KeyError,TypeError,ArithmeticError):
        warnings.append("缺少可核对的行号、年份、数值或一致的比较范围，相关计算暂缓。")
    return _result(out,notes,warnings)
