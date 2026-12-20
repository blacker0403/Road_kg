"""Conditional waiting losses. Never infer the treated trajectory from field scores."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import re

from .diagnosis import _SITE, _basis, _score, _year
from .scenario_checks import _METRICS, _count, _result, _source
from .tabular import _number
from .worksheet import _replay

TITLE = "养护等待期轨迹与累计损失"
_DELAY = r"延迟|延后|推迟|推延|后延|延期|暂缓"
_YEARS = r"[一二两三四五六七八九十\d]{1,4}"
_WINDOW = re.compile(rf"(?:{_DELAY}|等待期|延期年限|改为|改成|调整为)(?:实施|介入|养护|决策|干预|为|至|到|分别)*"
                     rf"({_YEARS}(?:年?[、和或至到~～—-]{_YEARS})*)年")
_RATE = re.compile(r"(?:年均|每年|(?<!\d)年)(?:下降|降幅|衰减|扣减|降低)(?:按|为|改为)?"
                   r"(\d+(?:\.\d+)?)(?:[至到~～—-](\d+(?:\.\d+)?))?[分点]")
_METRIC = re.compile("|".join(_METRICS))


def _window(turns):
    for turn in reversed(turns):
        if hits := _WINDOW.findall(turn):
            try:
                periods = [_count(n) for hit in hits for n in re.findall(_YEARS, hit)]
            except (ValueError, IndexError):
                return None
            if min(periods) >= 1 and max(periods) <= 50:
                return max(periods)
            break
    return None


def _rates(turns, metrics):
    """A shared rate requires a single metric. Never silently ignore an explicit model."""
    result = {}
    for turn in turns:
        changes = {}
        for clause in re.split("[，,。；;]", turn):
            if not re.search(r"(?:年均|每年|(?<!\d)年)(?:下降|降幅|衰减|扣减|降低)[为按改]*(?:[+%-]?\d)|[倍%]|复利|指数衰减", clause):
                continue
            if any(k in clause for k in ("历史", "实测", "观测")) and not any(k in clause for k in ("假设", "按", "采用")):
                continue
            names = set(_METRIC.findall(clause)) or set(metrics)
            matches = _RATE.findall(clause)
            if len(names) != 1 or len(matches) != 1 or "%" in clause or "倍" in clause:
                return None
            name = names.pop()
            a, b = matches[0]
            low, high = Decimal(a), Decimal(b or a)
            if name in changes or not 0 <= low <= high <= 100:
                return None
            changes[name] = low, high
        result.update(changes)
    return result


def _series(group, metric, horizon, rate, out, notes, warnings):
    label = _source(group) + metric
    years = [_year(r) for r in group]
    if None in years or len(set(years)) != len(years) or len({_basis(r, metric) for r in group}) != 1:
        warnings.append(f"{label}年份不明、同年重复或评分口径变化，未跨断点外推。")
        return
    points = sorted((y, Decimal(str(v))) for y, r in zip(years, group) if (v := _score(r, metric)) is not None)
    if not points or points[-1][0] != max(years):
        warnings.append(f"{label}末次评分缺失或无效，未代填基期。")
        return
    start, first = points[0]
    end, base = points[-1]
    slope = (base-first)/(end-start) if end > start else None
    common = {k: group[0].get(k) for k in _SITE}
    common.update(来源=_source(group), 指标=metric, 起始年=start, 起始分=first, 基期年=end, 基期分=base,
                  实际间隔年=end-start, 有效年数=len(points), 缺测年数=end-start+1-len(points), 年均变化分=slope)
    if rate is None and (slope is None or slope >= 0):
        out.append(dict(common, 核查项="历史变化"))
        warnings.append(f"{label}缺少两期有效观测或历史未净下降，需另给年降幅，不推定延期损失。")
        return
    if rate is None:
        # Interval slopes use actual elapsed time, including across missing years.
        declines = [max(0, (a-b)/(t-s)) for (s,a),(t,b) in zip(points, points[1:])]
        low, high = min(declines), max(declines)
        central = -slope
        source = "端点年均下降，分期年降幅极值作敏感性边界，上升期按零降幅"
    else:
        low, high = rate
        central = low if low == high else None
        source = "委托给定固定年降幅区间"
    common.update(假设年衰减下界分=low, 假设年衰减上界分=high, 假设年降幅分=central, 依据=source)
    totals = [Decimal(0)] * 3
    for n in range(1, horizon+1):
        losses = [min(base, n*d) if d is not None else None for d in (low, high, central)]
        for j, loss in enumerate(losses):
            if loss is not None:
                totals[j] += loss
        small, large, point = losses
        out.append(dict(common, 核查项="延期敏感性", 延期年数=n, 推演年=end+n,
                        推演分下界=base-large, 推演分上界=base-small, 推演分=base-point if point is not None else None,
                        累计降分下界=small, 累计降分上界=large, 累计降分=point,
                        累计损失下界分年=totals[0], 累计损失上界分年=totals[1],
                        累计损失分年=totals[2] if point is not None else None))
    if len(notes) < 6:
        trend = f"历史年均变化{slope:+.3f}分" if slope is not None else "仅有一期有效值"
        notes.append(f"{label}，{trend}。按{source}，等待{horizon}年末为{base-large:.2f}至{base-small:.2f}分，"
                     f"累计损失{totals[0]:.2f}至{totals[1]:.2f}分年。")


def analyze_delay(original, rows, *, followups=(), instructions="", worksheet=None):
    if followups and re.search(rf"(?:撤回|取消|撤销)(?:{_DELAY})(?:养护|分析|推演)", followups[-1]):
        return _result([], [], [])
    text = re.sub(r"[ \t　]", "", _replay(original, followups)).upper()
    turns = text.splitlines()
    if ((worksheet and (worksheet.get("applicable") or worksheet.get("rows"))) or "工作单类型" in (instructions or "")
            or not re.search(_DELAY, text) or not re.search("养护|干预|介入|处治", text)
            or not re.search("轨迹|累计损失|累计降|逐年|推演|量化|性能损失|路况损失", text)
            or not (_METRIC.search(text) or re.search("路况|路面性能|评分", text))
            or re.search(rf"(?:无需|不用|取消|不再)(?:计算|比较|推演)?(?:{_DELAY})", text)):
        return _result([], [], [])
    horizon = _window(turns)
    metrics = [m for m in _METRICS if m in text] or [m for m in _METRICS if any(m in r for r in rows)]
    rates = _rates(turns, metrics)
    if not horizon and not _WINDOW.search(text) and not re.search("轨迹|累计损失|累计降|性能损失|路况损失", text):
        return _result([], [], [])
    if not horizon or "撤销对象待核" in text or rates is None or not metrics:
        return _result([], [], ["请核实延期年数（1至50年）、指标和逐项年降幅口径，暂不套用默认参数。"])
    if any(len({r.get(k) for r in rows}) > 1 for k in ("项目ID", "project_id")):
        return _result([], [], ["不同项目不能合并推演。"])
    periods = re.findall(r"(\d{4})年?[至到—~-](\d{4})年", text)
    bases = re.findall(r"(\d{4})年(?:为|作为)基期|基期(?:为|改为)?(\d{4})年", text)
    first, last = map(int, periods[-1]) if periods else (None, None)
    if bases:
        base = int(next(filter(None, bases[-1])))
        if last is not None and last != base:
            return _result([], [], ["历史时段终点与指定基期不一致，需核实外推起点。"])
        last = base
    groups = defaultdict(list)
    out, notes, warnings = [], [], []
    for row in rows:
        year = _year(row)
        if year is not None and ((first and year < first) or (last and year > last)):
            continue
        try:
            start, end = (Decimal(str(row.get(k))) for k in ("起点m", "终点m"))
        except InvalidOperation:
            start = end = None
        if (start is None or not start.is_finite() or not end.is_finite() or end <= start or start < 0 or end > 10**12
                or (row.get("长度m") is not None and _number(row["长度m"]) != float(end-start))
                or not row.get("路线") or not row.get("方向") or row.get("knowledge_kind") == "model_prediction"):
            warnings.append("非实测或空间范围不明的记录未参与推演。")
            continue
        groups[tuple(row.get(k) for k in _SITE[:-2]) + (start, end)].append(row)
    if len(groups)*len(metrics)*horizon>50000:
        return _result([], [], ["待展开的轨迹超过五万行，请分路线或缩短延期年限。"])
    for group in groups.values():
        observed = {_year(r) for r in group}
        if (first and first not in observed) or (last and last not in observed):
            warnings.append(f"{_source(group)}缺指定时段端点，未采用相邻年份。")
            continue
        for metric in metrics:
            if first and any(_year(r) == first and _score(r, metric) is None for r in group):
                warnings.append(f"{_source(group)}{metric}指定起年无有效值，未改用其他年度。")
                continue
            _series(group, metric, horizon, rates.get(metric), out, notes, warnings)
    if not groups:
        warnings.append("缺同址实测记录，无法计算等待期变化。")
    if notes:
        notes.append("以末次实测为起点，假设等待期间等速扣分，最低零分。相对基期持平，累计降分为期末差，"
                     "累计损失为历年年末分差之和，边界仅作敏感性对照。提前介入可缩短等待期，后延可暂缓占资。"
                     "历史变化及等待损失不能解释为养护效果，未估计恢复量、寿命或金额。")
    return _result(out, notes, warnings)
