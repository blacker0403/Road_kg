"""Measured, same-site transitions only. Fit a new project scenario, never a research release."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math

import numpy as np

from ..portfolio_v2 import decay
from .diagnosis import _basis, _score, _year
from .project_assessment import _state, is_observation
from .source_union import _site
from .tabular import _text

METRICS = ("PCI", "RQI", "RDI", "SRI")
CURVES = ("exponential", "modified_s", "piecewise")
VERSION = "measured-pairs-v1"
_LOCATION = ("行号","路线","管理段","地区","方向","车道","起点m","终点m","路面","技术等级")
_TRACE = ("原行号","来源编号集","来源定位","原文件","工作表","文件物理行号","原表行号")
_IDENTIFIERS = ("项目ID","project_id","单元编号","桩号编码规则","结构层类型")


@dataclass(frozen=True)
class Spec:
    metric: str = "PCI"
    horizon: int = 5
    origin: int | None = None
    kind: str = "exponential"

    def __post_init__(self):
        if self.metric not in METRICS or self.kind not in CURVES:
            raise ValueError("不支持该指标或曲线。")
        if type(self.horizon) is not int or not 1 <= self.horizon <= 5:
            raise ValueError("预测期须为一至五年。")
        if self.origin is not None and (type(self.origin) is not int or not 1900 <= self.origin <= 2200):
            raise ValueError("基期须为有效年度。")


def _value(row, field):
    if field not in row or _state(row, field, set((row.get("冲突字段") or "").split("、"))) not in {"非零值","零值"}:
        return None
    if field == "RDI" and "水泥" in _text(row.get("路面")):
        return None
    return _score(row, field)


def _stratum(row, metric):
    # Matching is intentionally stricter than just sharing a route or a score.
    return (*_basis(row, metric), _text(row.get("结构层类型")))


def _same_unit(r, s):
    return all(_text(r.get(k)) == _text(s.get(k)) for k in _IDENTIFIERS)


def _pair_info(start, end, metric, x, y):
    return dict(前期行号=start.get("行号"),后期行号=end.get("行号"),前期年份=_year(start),后期年份=_year(end),
                指标=metric,前期实测=x,后期实测=y,用于拟合的降幅=round(max(0.,x-y),6),
                **{k:end.get(k) for k in _LOCATION[1:]},
                前期出处=start.get("来源定位",start.get("文件物理行号")),
                后期出处=end.get("来源定位",end.get("文件物理行号")))


def _informative(kind, x):
    if kind=="modified_s":
        return decay.LEVELS[-1] < x < decay.LEVELS[0]
    return x > (0 if kind=="exponential" else decay.LEVELS[-1])


def predict(rows, spec: Spec, trace=None):
    """Fit curve parameters on comparable adjacent years ending no later than the origin.

    The exponential objective is min sum((min(x,y) - b*x)^2), 0 <= b <= 1.
    Every informative transition has unit weight. Report unit means over a fixed
    set of predicted origins, never over records that lack a compatible fit.
    """
    field, kind = spec.metric, spec.kind
    if trace:
        trace.begin("匹配同址相邻年度")
    measured = [r for r in rows if is_observation(r) and _year(r) is not None]
    origin = spec.origin or max((_year(r) for r in measured),default=None)
    slots = {}
    current = []
    for r in measured:
        year = _year(r)
        if year > origin:
            continue
        site = _site(r)
        if year == origin:
            current.append((r,site))
        if site is not None:
            key = site, year
            slots[key] = r if key not in slots else None
    pairs, samples = [], defaultdict(list)
    for (site, year), end in slots.items():
        start = slots.get((site,year-1))
        if not end or not start or not _same_unit(start,end):
            continue
        group = _stratum(start,field)
        if group != _stratum(end,field):
            continue
        x, y = _value(start,field), _value(end,field)
        if x is None or y is None:
            continue
        entry = _pair_info(start,end,field,x,y)
        entry["参与拟合"] = _informative(kind, x)
        if entry["参与拟合"]:
            samples[group].append((x,y))
        pairs.append(entry)
    if trace:
        trace.finish(f"{len(pairs):,} 对同址、同口径的实测值。", "done" if pairs else "blocked")
    groups, detail = defaultdict(list), []
    valid = []
    for r,site in current:
        x = _value(r,field)
        reason = ""
        if site is None:
            reason = "位置或方向不明"
        elif slots[site,origin] is None:
            reason = "同址同年不唯一"
        elif x is None:
            reason = "基期评分缺失、冲突或不可用"
        else:
            valid.append(x)
            group = _stratum(r,field)
            if not samples[group]:
                reason = "同口径组无可拟合的相邻年实测"
        entry = {k:r.get(k) for k in _LOCATION if k in r}
        entry.update(指标=field,基期年=origin,基期实测=x,状态=reason or "情景预测")
        entry.update({k:r[k] for k in _TRACE if k in r})
        if not reason:
            groups[group].append(entry)
        detail.append(entry)
    if trace and groups:
        trace.begin("分组拟合"+decay.NAMES[kind])
    fits, used = {}, 0
    for key in groups:
        x, y = np.asarray(samples[key],float).T
        # Same model primitives as the regional workbench. Unmeasured cells
        # never receive an assumed annual drop or another pavement's curve.
        params = decay.calibrate(kind, x, y, np.ones_like(x))
        fits[key] = params
        used += len(x)
    if trace and groups:
        trace.finish(f"以 {used:,} 对实测值拟合 {len(fits)} 组参数。")
        trace.begin("计算逐段年度预测")
    annual = []
    summary = dict(metric=field, origin=origin, horizon=spec.horizon, kind=kind, model=decay.NAMES[kind],
                   scenario="无新增养护", version=VERSION, comparable=len(pairs), training=used, groups=len(fits),
                   baseline_rows=len(current), valid=len(valid), projected=sum(map(len,groups.values())),
                   observed_mean=round(math.fsum(valid)/len(valid),4) if valid else None)
    if groups:
        h = np.arange(1,spec.horizon+1)
        keys = [str(origin+i)+"年" for i in range(1,spec.horizon+1)]
        for key, entries in groups.items():
            baseline = np.array([r["基期实测"] for r in entries])[:,None]
            values = decay.curve(kind,baseline,h,fits[key])
            if not (np.isfinite(values).all() and (values>=0).all() and (values<=baseline+1e-9).all()):
                raise ValueError("情景结果越界。")
            for item, sequence in zip(entries, values, strict=True):
                item.update({k:round(float(v),6) for k,v in zip(keys,sequence,strict=True)})
                item.update(累计降幅=round(item["基期实测"]-item[keys[-1]],6),拟合样本对数=len(samples[key]),
                            模型=summary["model"],情景=summary["scenario"],knowledge_kind="model_prediction")
        selected = [e for e in detail if e.get("knowledge_kind")=="model_prediction"]
        n = len(selected)
        mean = math.fsum(r["基期实测"] for r in selected)/n
        for j,k in enumerate(keys,1):
            value = math.fsum(r[k] for r in selected)/n
            annual.append(dict(预测年=origin+j,指标=field,预测均值=round(value,4),累计降幅=round(mean-value,4),
                               预测单元数=n,基期年=origin,基期均值=round(mean,4),基期记录数=len(current),
                               拟合样本对数=used,模型=summary["model"],情景=summary["scenario"],
                               knowledge_kind="model_prediction"))
        if trace:
            trace.finish(f"覆盖 {n:,}/{len(current):,} 条基期记录，推演至 {origin+spec.horizon} 年。")
    summary["excluded"] = dict(Counter(r["状态"] for r in detail if r["状态"]!="情景预测"))
    return dict(annual=annual,detail=detail,pairs=pairs,summary=summary)
