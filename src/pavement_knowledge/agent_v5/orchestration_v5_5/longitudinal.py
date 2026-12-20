"""Longitudinal checks on mapped rows, user assumptions and verified worksheet outputs."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from .diagnosis import _basis, _score
from .longitudinal_grades import compare_grades
from .traffic_scenarios import traffic_projection
from .reference_year import compare_reference
from .scenario_checks import _groups, _ID, _METRICS, _N, _result, _source, _SPAN, _value, _year
from .worksheet import _fmt, _num, _replay

_PERIOD = r"(\d{4})年?(?:至|到|—|-)(\d{4})年?"
_TREND = r"变化方向|转折|拐点|回归|(?:年度|年份|跨期|时间|时序|历年)衔接|衰减规律|衰减速度|荷载驱动|性能退化|养护缺口|交通量增长|逐年变化"
_DEC = rf"每年([A-Z]{{2,6}})下降(?:幅度)?(?:分别)?为({_N}(?:[、和及]{_N})*)"
_LOSS = re.compile(rf"({'|'.join(_METRICS)})(?:年均|每年|年)(?:衰减|下降|降低|降幅)(?:为|按|改为)?({_N})(点|分|%)")
_BASE = re.compile(r"(?:基期(?:改用|改为|调整为|为|采用)|以(?=\d{4}年[^。；\n]{0,80}为基期))(\d{4})年")
_TARGET = re.compile(r"(?:推演|外推|预测)(?:到|至)?(\d{4})年")


def _fixed_loss(text, rows, out, notes, warnings):
    """Use only the declared base record. Observations at the target are comparators."""
    rates,claims={},{}
    base=target=None
    for turn in text.splitlines():
        if found:=list(_BASE.finditer(turn)):
            base=int(found[-1][1]) if len({m[1] for m in found})==1 else None
            snippet=re.split(r"为基期|假设|[。；]|推演|预测",turn[found[-1].end():])[0]
            claims=defaultdict(set)
            for key,value in re.findall(rf"({'|'.join(_METRICS)})(?:为|=)?({_N})",snippet):
                claims[key].add(_num(value))
        if years:=set(_TARGET.findall(turn)):
            target=int(next(iter(years))) if len(years)==1 else None
        changes=defaultdict(set)
        for k,v,unit in _LOSS.findall(turn):
            changes[k].add(_num(v) if unit!="%" else None)
        for k,values in changes.items():
            rates[k]=next(iter(values)) if len(values)==1 else None
    if not rates or not _BASE.search(text) or not _TARGET.search(text):
        return False
    if "撤销对象待核" in text:
        warnings.append("撤销对象待核，请确认仍有效的基期、目标年和分项年降幅后再外推。")
        return True
    if base is None or target is None or not 0<target-base<=100:
        warnings.append("请给出唯一且连续可解释的基期和目标年，目标须晚于基期。")
        return True
    # Do not let additional observations or a later change of pavement shift the origin.
    own=defaultdict(list)
    for row in rows:
        if str(row.get("knowledge_kind","")).strip().lower()=="model_prediction":
            continue
        if str(row.get("年份")) in {str(base),str(target)}:
            own[tuple(row.get(k) for k in ("项目ID","project_id","路线","管理段","地区","方向","车道",*_SPAN))].append(row)
    if not own:
        warnings.append(f"未见{base}年基期记录，未借用邻年。")
    projected=0
    for subset in own.values():
        initial=[r for r in subset if str(r.get("年份"))==str(base)]
        observed=[r for r in subset if str(r.get("年份"))==str(target)]
        if len(initial)!=1:
            warnings.append(f"{base}年基期缺少唯一记录，相关区间未外推。")
            continue
        row=initial[0]
        for metric,rate in rates.items():
            start=_score(row,metric)
            if (rate is None or start is None or metric in claims and claims[metric]!={_num(start)}):
                warnings.append(f"{metric}基期、降幅单位或原值待核，保留其他有效分项。")
                continue
            value=_num(start)-rate*(target-base)
            if value<0:
                warnings.append(f"{metric}假设轨迹越过评分下界，未以零分替代。")
                continue
            actual=None
            if len(observed)==1 and _basis(row,metric)==_basis(observed[0],metric):
                actual=_score(observed[0],metric)
            if observed and actual is None:
                warnings.append(f"{target}年{metric}缺唯一同口径对照，未计算实测差。")
            delta=value-_num(actual) if actual is not None else None
            comparison=("同址同口径" if actual is not None else
                        "有记录但缺唯一有效同口径值" if observed else "目标年无同址记录")
            projected+=1
            out.append(dict(核查项="分项年降幅推演",来源=_source(initial),指标=metric,基期年=base,基期分=start,
                            实测对照=comparison,
                            年降幅分=rate,推演年=target,推演分=value,实测分=actual,推演减实测分=delta,
                            对照行=_source(observed) if actual is not None else None,性质="委托假设"))
            if projected<=8:
                detail=(f"同址实测{actual:g}分，推演减实测差{delta:+f}分。" if actual is not None else
                        f"{target}年无同址实测，未计算分差。" if not observed else "同口径对照待核。")
                notes.append(f"{_source(initial)} {metric}从{base}年到{target}年，{start:g}−{rate}×{target-base}={value}分。"+detail)
    if projected:
        notes.append("目标年记录仅供对照，不参与外推。假设分不回填实测，局部断面未覆盖时要核布点并补测。")
        if "拼接" in text:
            notes.append("新旧路面两侧与接缝分别布设横向对照，按车道和构造物分层复核，未实测前不改整段评分。")
    return True


def _windows(sheet,text,out,notes,warnings):
    tracks = defaultdict(list)
    for row in sheet["rows"]:
        if "假定误差分" in row and "假定覆盖率百分数" in row:
            tracks[row["情景"]].append(row)
    if len(tracks)<2:
        return
    scores = {}
    for label,rows in tracks.items():
        rows.sort(key=lambda r:r["年份"])
        values = {(_num(r["假定误差分"]),_num(r["假定覆盖率百分数"])) for r in rows}
        if len(values)!=1:
            warnings.append("误差及覆盖率随年度变化，需先统一窗口统计口径。")
            return
        scores[label] = values.pop()
    if len({tuple((r["指标"],r["年份"]) for r in rs) for rs in tracks.values()})!=1:
        warnings.append("各轨迹指标或年份不一致，窗口待对齐。")
        return
    short = min(scores,key=lambda k:(scores[k][0],-scores[k][1]))
    far = min(scores,key=lambda k:(-scores[k][1],scores[k][0]))
    for k,(error,coverage) in scores.items():
        first,last = tracks[k][0],tracks[k][-1]
        out.append(dict(核查项="窗口取舍",来源=first["来源"],情景=k,指标=first["指标"],
                        首年=first["年份"],首年分=first["年末值"],末年=last["年份"],末年分=last["年末值"],
                        假定误差分=error,假定覆盖率百分数=coverage,误差优先=scores[k]==scores[short],
                        覆盖优先=scores[k]==scores[far]))
    a,b = scores[short]
    c,d = scores[far]
    def names(key):
        return "、".join(k for k,v in scores.items() if v==scores[key])

    notes.append(f"工作单假设下，短期精度优先选{names(short)}（平均绝对误差{_fmt(a)}分，覆盖{_fmt(b)}%）；"
                 f"远期覆盖优先选{names(far)}（误差{_fmt(c)}分，覆盖{_fmt(d)}%），覆盖多{_fmt(d-b)}个百分点，误差多{_fmt(c-a)}分。"
                 "按窗口分别参考原轨迹，未覆盖样本另核。误差和覆盖均为给定整体假设，尚无分年验证。")
    if "窗口" in text and re.search("未定|没有定|待定|未确定",text) and not re.search("覆盖率优先|误差优先",text):
        warnings.append("请明确窗口分界年及取舍优先项，以上为条件建议。")
    if "资金" in text:
        warnings.append("短期先核当前严重病害，长期按累计降幅筛查储备。情景共用同一基段，缺候选段、预算和处治单价，不能分配金额。")


def _project(points,metric,text,common,out,notes,warnings):
    first,x = points[0]
    last,y = points[-1]
    base = re.search(rf"(\d{{4}})年{metric}({_N})?分?为基期",text)
    if base and (int(base[1]) not in dict(points) or
                 (base[2] and _num(base[2])!=dict(points)[int(base[1])])):
        warnings.append(f"{metric}指定基期或评分与观测不符，暂停外推。")
        return
    windows = [(int(a),int(b)) for a,b in re.findall(_PERIOD,text)]
    periods = [(a,b) for a,b in windows if a<=last and b<=last]
    future = [(a,b) for a,b in windows if a>last]
    if periods:
        start,end = periods[-1]
        observed = dict(points)
        if start not in observed or end not in observed or end<=start:
            warnings.append(f"{metric}缺指定起止年有效值，不能替代基期。")
            return
        first,last,x,y = start,end,observed[start],observed[end]
    if not future:
        horizon = re.search(r"(?:推演|预测|外推)至?(\d{4})年",text)
        if not horizon:
            warnings.append("需明确推演起止年份。")
            return
        future = [(last+1,int(horizon[1]))]
    start,end = future[-1]
    if not last<start<=end<=last+100:
        warnings.append("推演年份范围待核。")
        return
    rate = (y-x)/(last-first)
    notes.append(f"{metric}按({y}−{x})÷({last}−{first})={_fmt(round(rate,6))}分/年恒定延伸，仅作假设。")
    for year in range(start,end+1):
        value = x+(y-x)*(year-first)/(last-first)
        if not 0<=value<=100:
            warnings.append(f"{year}年起超出评分范围，停止延伸。")
            break
        out.append(dict(common,核查项="恒定年变化",起年=first,末年=last,年均变化分=rate,推演年=year,
                        推演分=value,算式=f"{x}+({y}−{x})×{year-first}/{last-first}"))
        if end-start<8 or year in (start,end):
            notes.append(f"{year}年{_fmt(round(value,4))}分。")


def _decrements(points,metric,text,common,out,notes,warnings):
    match = re.search(_DEC,text)
    if not match or match[1]!=metric:
        return
    if text[match.end():].startswith(("%","、","和","及")):
        warnings.append("降幅单位或多情景取值待核，未按固定分值扣减。")
        return
    year,score = points[-1]
    base = re.search(rf"(\d{{4}})年{metric}({_N})为基期",text)
    if base and (int(base[1]),_num(base[2]))!=(year,score):
        warnings.append("所指基期与末次观测不符，先核对年份和评分。")
        return
    low = min(v for _,v in points)
    for n in re.split("[、和及]",match[2]):
        loss = _num(n)
        if loss>score:
            warnings.append("给定降幅超出基值，需核对评分下界。")
            continue
        value = score-loss
        out.append(dict(common,核查项="给定降幅",基期年=year,基期分=score,推演年=year+1,年降幅分=loss,
                        推演分=value,历史最低分=low,低于历史最低=value<low,与最低差分=value-low))
        notes.append(f"假设降{loss}分，{year+1}年{metric}为{value}分，{'低于' if value<low else '不低于'}观测最低{low}分。")
    if "接缝" in text:
        notes.append("整段评分推演不能补齐沿缝裂缝、错台和差异沉降观测。")


def _series(group,metric,text,project,out,notes,warnings):
    # Bind the requested years before looking at the score series.
    period = re.search(r"(?:只算|仅算|只看|仅看|只核|仅核|限定为)"+_PERIOD,text)
    if period:
        group=[r for r in group if int(period[1])<=_year(r)<=int(period[2])]
    if not group:
        return
    if project:
        # Identify the requested horizon before looking at any observations.
        forecast = re.search(r"(?:推演|预测|外推)[^。；，,\n]{0,12}?(\d{4})年?", text)
        if forecast:
            cutoff = int(forecast[1])
            history = [(int(a),int(b)) for a,b in re.findall(_PERIOD,text[:forecast.start()])]
            start,end = history[-1] if history else (0,cutoff-1)
            base = re.search(rf"(\d{{4}})年{metric}(?:{_N})?分?为基期",text)
            if base and not history:
                end=min(end,int(base[1]))
            group = [r for r in group if start<=_year(r)<=end and _year(r)<cutoff]
            if not group:
                warnings.append("指定历史窗口内没有可用观测。")
                return
    if len({(_basis(r,metric),str(r.get("口径",""))) for r in group})>1:
        warnings.append(f"{metric}检测条件或评分口径不同，未跨口径推演。")
        return
    common = {k:group[0][k] for k in _ID+_SPAN if k in group[0]}
    common.update(来源=_source(group),指标=metric)
    points = []
    for r in group:
        score = _value(r,metric)
        if score is None or _score(r,metric) is None:
            warnings.append(f"{_source([r])}的{metric}缺测或越界，未补值。")
            continue
        points.append((_year(r),score))
    if len(set(y for y,_ in points))!=len(points):
        warnings.append(f"{metric}同单元同年多条记录，需确认可比版本。")
        return
    directions,turns = [],[]
    for i,(year,value) in enumerate(points):
        row = dict(common,核查项="逐期变化",年份=year,观测分=value)
        if i:
            before,v = points[i-1]
            delta = value-v
            sign = (delta>0)-(delta<0)
            if sign and directions and directions[-1]!=sign:
                turns.append(str(before))
            if sign:
                directions.append(sign)
            row.update(上期年=before,变化分=delta,间隔年=year-before,年均变化分=delta/(year-before))
        out.append(row)
    if len(points)<2:
        warnings.append("同单元不足两期，仅列基线。补齐后续同口径观测，与同类模型逐年比较残差并复测持续偏离段，暂不能判为异常。")
        return
    first,x = points[0]
    last,y = points[-1]
    if last-first>150:
        warnings.append("年份跨度待核。")
        return
    missing = sorted(set(range(first,last+1))-dict(points).keys())
    extent = max(v for _,v in points)-min(v for _,v in points)
    rate = (y-x)/(last-first)
    direction = "方向不一致，转折观测年"+"、".join(turns) if turns else (
        "均持平" if not directions else "方向一致（忽略持平），"+("上升" if directions[0]>0 else "下降"))
    summary = dict(common,核查项="跨期汇总",起年=first,末年=last,观测数=len(points),净变化分=y-x,
                   年均变化分=rate,极差分=extent,趋势=direction,缺测年="、".join(map(str,missing)))
    notes.append(f"{metric} {first}–{last}年净变{y-x}分，年均{_fmt(round(rate,4))}分，极差{extent}分，{direction}。")
    if missing:
        notes.append(f"{summary['缺测年']}年缺测，未插值。")
        if "衔接" in text or "连续序列" in text:
            for year in missing:
                out.append(dict(common,核查项="缺年占位",年份=year,观测分=None,状态="无可用观测，未插值"))
    if re.search("回归|拐点",text):
        n = Decimal(len(points))
        t = sum(a-first for a,_ in points)/n
        mean = sum(b for _,b in points)/n
        slope = sum((a-first-t)*(b-mean) for a,b in points)/sum((a-first-t)**2 for a,_ in points)
        intercept = mean-t*slope
        summary.update(回归斜率分每年=slope,起年拟合分=intercept,残差自由度=len(points)-2)
        notes.append(f"最小二乘拟合{metric}={intercept:.4f}+({slope:.4f})×(年份−{first})，残差自由度{len(points)-2}。")
        warnings.append("线性斜率仅描述已观测趋势，不能识别加速拐点或最佳介入年。需加密转折前后观测、核查养护事件并独立检验分段模型。")
    out.append(summary)
    if "养护缺口" in text:
        notes.append("优先复核下降项。仅有本段记录时无法确定跨段名次，需按同等级同年度补入候选段，核对弯沉及钻芯后再区分表层与基层缺口。")
    if project:
        _project(points,metric,text,common,out,notes,warnings)
    _decrements(points,metric,text,common,out,notes,warnings)


def analyze_longitudinal(original, rows, *, followups=(), instructions="", worksheet=None, growth_handled=False):
    """Never read executable parameters from unverified attachment prose."""
    text = re.sub(r"[ \t　]", "", _replay(original,followups))
    out,notes,warnings = [],[],[]
    if worksheet and worksheet.get("complete") and re.search("窗口|取舍|误差.*覆盖",text):
        _windows(worksheet,text,out,notes,warnings)
    if "假设" in text and "等级" in text and "推迟" in text and "立即养护" in text:
        try:
            compare_grades(text,out,notes,warnings)
        except ValueError:
            warnings.append("分档所需整数评分或段数待核。")
        return _result(out,notes,warnings)
    compared = compare_reference(text, rows, out, notes, warnings)
    if growth_handled or traffic_projection(text,rows,out,notes,warnings):
        return _result(out,notes,warnings)
    if not rows:
        if "衰减曲线" in text and re.search("恢复幅度|持续年数",text):
            warnings.append("已知委托指标与方案名称，未见逐段逐年评分、措施恢复值及效果持续参数。请按路段和措施补基期、介入年、恢复量及后续年降幅，再逐年对照未介入轨迹。")
        return _result(out,notes,warnings)
    if _LOSS.search(text) and _fixed_loss(text,rows,out,notes,warnings):
        return _result(out,notes,warnings)
    project = bool(re.search("恒定|固定速率|保持不变",text) and "年均" in text and re.search("推演|预测|外推",text))
    decrement = re.search(_DEC,text)
    temporal_range = "极差" in text and re.search(r"逐年|跨年|跨期|历年|[两二三四五六七八九十\d]年间|[两二三四五六七八九十]年|"+_PERIOD,text)
    if compared and not (project or decrement or temporal_range or re.search("回归|拐点|逐年变化|变化方向", text)):
        return _result(out,notes,warnings)
    if not (project or decrement or temporal_range or re.search(_TREND,text)):
        return _result(out,notes,warnings)
    metrics = [m for m in _METRICS if any(m in r for r in rows)]
    requested = [m for m in _METRICS if m in text]
    chosen = [m for m in requested if m in metrics] if requested else metrics
    if decrement:
        chosen = [decrement[1]] if decrement[1] in metrics else []
    if not chosen:
        return _result(out,notes,warnings)
    usable = []
    for r in rows:
        try:
            if not 1000<=_year(r)<=9999:
                raise ValueError
            for key in _SPAN:
                if key in r:
                    _num(r[key])
            usable.append(r)
        except ValueError:
            warnings.append(f"{_source([r])}年份或桩号待核。")
    for group in _groups(usable):
        for metric in chosen:
            _series(group,metric,text,project,out,notes,warnings)
    if "衔接" in text or "跨单位" in text:
        warnings.append("保留各期原值，跳变可能含设备、机构或养护差异。先核评定版本与同段同期平行检测，再估计偏差并留样验证，暂不折算。")
    if re.search("荷载驱动|低交通量|交通量增长",text):
        warnings.append("先列为荷载待核。需同段历年交通量、重车比例、轴载及同龄同结构低荷载对照，控制气候和养护史。未核增长与劣化关系，不能归因或据此加密周期。")
    if "性能退化" in text:
        warnings.append("端点变化仅供初筛，需补连续观测及独立检验，按病害深度、结构承载力和经核准的适用条件划分预防与修复区间。")
    if "独立评定单元" in text:
        boundary = "洞口" if "洞口" in text else "候选边界"
        warnings.append(f"整段评分不能确定独立评定边界。需核{boundary}位置、分界两侧连续平整度实测和适用划分依据。")
    return _result(out,notes,warnings)
