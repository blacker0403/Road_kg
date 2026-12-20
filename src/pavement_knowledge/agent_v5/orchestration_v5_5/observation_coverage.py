"""Report forecast dimensions and matched observations without inferring calibration."""
from collections import defaultdict
from itertools import pairwise
import re

from .diagnosis import _SITE, _basis, _score, _year
from .scenario_checks import _result
from .tabular import SCORES, _number, _text
from .worksheet import _replay

TITLE = "预测指标覆盖与检测条件复核"
_CHECK = {
    "PCI": ("破损类型及程度", "同桩复判裂缝开合、影像和病害面积，核调查季节与识别阈值"),
    "RQI": ("行驶质量", "同轮迹复测纵断面与IRI，控制车速并核设备标定"),
    "RDI": ("车辙", "同轮迹复测横断面槽深，配对路温与荷载并核传感器"),
    "PBI": ("跳车", "复查局部高差和原始波形，控制车速及采样间隔"),
    "PQI": ("综合路况", "先核同版分项、缺项处理及权重，再比较综合分"),
    "SRI": ("抗滑", "同位置复测摩擦读数，记录温度、湿润条件和车速"),
    "PSSI": ("结构强度", "同桩配对弯沉、温度、荷载和设备标定"),
}
_CONDITIONS = {
    "季节": ("检测季节", "季节"), "温度": ("温度", "检测温度"),
    "设备": ("设备编号", "仪器编号", "检测设备", "设备", "仪器"),
    "车速": ("车速", "检测车速"), "标定": ("标定状态",),
}

CONDITION_FIELDS = frozenset(key for names in _CONDITIONS.values() for key in names)


def _site(row):
    return tuple(_text(row.get(k)) for k in _SITE[:-2]) + tuple(_number(row.get(k)) for k in _SITE[-2:])


def _coverage(sheet, rows, requested, out, notes, warnings):
    if not sheet or sheet.get("evidence", {}).get("type") != "性能情景":
        warnings.append("缺少已核算的性能情景工作单，不能按检测表有值项推定预测覆盖。")
        return
    tracks = defaultdict(list)
    for r in sheet.get("rows", []):
        if r.get("情景") and r.get("指标") in SCORES:
            ref = str(r.get("来源", "")).rsplit("/", 3)[0]
            tracks[ref, r.get("基期年份")].append(r)
    if sheet.get("complete") is False:
        warnings.append("工作单仍有待核事项，仅核对当前有效预测列。")
    if not tracks:
        warnings.append("工作单没有可定位的预测记录。")
    for (ref, base), stream in tracks.items():
        anchors = [r for r in rows if _text(r.get("行号")) == ref and _year(r) == base]
        if len(anchors) != 1 or base is None:
            warnings.append("预测基期行或年份未唯一绑定，未借用其他方向的指标。")
            continue
        anchor = anchors[0]
        if any(_score(anchor, r["指标"]) is None or _score(anchor, r["指标"]) != _number(r.get("基期值"))
               for r in stream):
            warnings.append(f"{ref}工作单基期评分与原表未能一致绑定，未引用其预测。")
            continue
        fields = [k for k in SCORES if k in requested or k in anchor or any(r["指标"] == k for r in stream)]
        years = [_year(r) or r.get("目标年") for r in stream]
        if not all(isinstance(y, int) and 1 <= y-base <= 100 for y in years):
            warnings.append("情景预测年度待核。")
            continue
        for name in dict.fromkeys(r["情景"] for r in stream):
            records = [r for r in stream if r["情景"] == name]
            parameters = defaultdict(set)
            for r in records:
                parameters[r["指标"]].add((_number(r.get("假定覆盖率百分数")), _number(r.get("假定误差分"))))
            if any(len(pairs) != 1 or any(c is None or not 0 <= c <= 100 or e is None or e < 0 for c,e in pairs)
                   for pairs in parameters.values()):
                warnings.append(f"{name}工作单覆盖率或误差口径不一致，未作跨年对照。")
                continue
            for year in range(base+1, max(years)+1):
                annual = [r for r in records if _year(r) == year]
                valid = {r["指标"] for r in annual if _score(r, "年末值") is not None}
                if len(annual) != len(valid):
                    warnings.append(f"{name}{year}年有重复指标或无效预测值，请复核工作单。")
                    valid = {k for k in valid if sum(r["指标"] == k for r in annual) == 1}
                if not valid:
                    warnings.append(f"{name}{year}年没有可用年末值。")
                missing = [k for k in fields if k not in valid]
                impact = "、".join(_CHECK.get(k, (k,))[0] for k in missing)
                for k in fields:
                    forecast = next((r for r in annual if r["指标"] == k and k in valid), {})
                    source = next((r for r in records if r["指标"] == k), {})
                    sample = source.get("假定覆盖率百分数")
                    out.append(dict({key: anchor.get(key) for key in _SITE}, 核查项="年度预测覆盖", 来源=ref,
                                    基期年份=base, 情景=name, 年份=year, 指标=k, 基期实测分=_score(anchor, k),
                                    年末值=forecast.get("年末值"), 已推演=k in valid,
                                    假定样本覆盖率百分数=sample, 假定误差分=source.get("假定误差分"),
                                    已推演指标数=len(valid), 核对指标数=len(fields),
                                    未推演指标="、".join(missing), 受限判断=impact or "所列指标均有预测"))
            if len(notes) < 6:
                rates = "、".join(f"{k}假定样本覆盖率{c:g}%、误差{e:g}分" for k, pairs in parameters.items() for c,e in pairs)
                notes.append(f"{ref}基期的{name}情景，{rates}。{max(years)}年推演{len(valid)}/{len(fields)}项，"
                             + (f"缺{'、'.join(missing)}，不能直接判断{impact}。" if missing else "所列指标齐全。"))
    if out:
        notes.append("分母取基期表内、委托点名及工作单指标的并集。样本覆盖率是工作单整体假设，逐年列示不代表逐年验证。"
                     "扩大样本覆盖不能补齐分项。综合分不能反推缺项，单项不能替代综合评价。先补决策所需指标，再比较同口径误差与样本覆盖。")


def _conditions(row):
    return {label: next((_text(row.get(k)) for k in names if _text(row.get(k))), "")
            for label, names in _CONDITIONS.items()}


def _unpaired(row, requested, reason, out):
    conditions = _conditions(row)
    for k in requested or [k for k in SCORES if k in row]:
        out.append(dict(zip(_SITE, _site(row)), 核查项="单期条件核验", 来源=row.get("行号"),
                        年份=_year(row), 指标=k, 本期分=_score(row, k), 原始分差=None, 对照状态=reason,
                        检测日期=_text(row.get("检测日期")),
                        已知条件="、".join(f"{key}{v}" for key,v in conditions.items() if v),
                        条件缺项="、".join(key for key,v in conditions.items() if not v),
                        分项复核=_CHECK.get(k, (k, "核原始读数及同版评分方法"))[1]))


def _compare(rows, requested, out, notes, warnings):
    groups = defaultdict(lambda: defaultdict(list))
    boundaries = defaultdict(set)
    count = len(out)
    for row in rows:
        site, year = _site(row), _year(row)
        if not site[0] or not site[3] or None in site[-2:] or site[-2] >= site[-1] or year is None:
            warnings.append("路线、方向、区间或年份不明确的记录未配对。")
            _unpaired(row, requested, "空间或时间键不全", out)
            continue
        groups[site][year].append(row)
        boundaries[site[0], site[3:]].add(site[1:3])
    for site, by_year in groups.items():
        years = sorted(by_year)
        if len(boundaries[site[0], site[3:]]) > 1:
            reason = "同桩跨地区或管理段，仅列候选，核路线沿革与断链后再配对"
        elif any(len(batch) != 1 for batch in by_year.values()):
            reason = "同址同年记录不唯一，先核检测批次"
        elif len(years) < 2:
            reason = "单期记录，不能用相邻区间代替同址复测"
        else:
            reason = ""
        if reason:
            warnings.append(reason+"。")
            for batch in by_year.values():
                for row in batch:
                    _unpaired(row, requested, reason, out)
            continue
        for a, b in pairwise(years):
            x, y = by_year[a][0], by_year[b][0]
            before, after = _conditions(x), _conditions(y)
            changed = [k for k in before if before[k] and after[k] and before[k] != after[k]]
            missing = [k for k in before if not before[k] or not after[k]]
            for k in requested or [k for k in SCORES if k in x or k in y]:
                p, q = _score(x, k), _score(y, k)
                same = _basis(x, k) == _basis(y, k)
                diff = round(q-p, 8) if same and p is not None and q is not None else None
                out.append(dict(zip(_SITE, site), 核查项="同址条件对照", 来源=f"{x.get('行号')}、{y.get('行号')}",
                                前期年份=a, 年份=b, 间隔年=b-a, 指标=k, 前期分=p, 本期分=q, 原始分差=diff,
                                前期检测日期=_text(x.get("检测日期")), 本期检测日期=_text(y.get("检测日期")),
                                条件变化="、".join(f"{m}{before[m]}→{after[m]}" for m in changed) or "未见已知变化",
                                条件缺项="、".join(missing), 对照状态="评分口径或属性变化" if not same else
                                "缺有效值" if diff is None else "仅作原始分差对照",
                                分项复核=_CHECK.get(k, (k, "核原始读数及同版评分方法"))[1]))
    if len(out) == count:
        warnings.append("无可配对的同址跨年指标。")
    else:
        notes.append("只对同址同口径分项计算本期减前期。先调取同址同期原始记录、标定日志和评分版本。季节、温度与设备影响不能由年际分差拆解。"
                     "同桩同车道用同一设备跨季跟测，记录路温、车速和同期养护，再于同日同温用新旧设备重复测量，"
                     "对照重复波动与配对差。另选稳定断面独立复验，验证前不直接折算，不据此判定真实劣化或敏感性排序。")


def analyze_coverage(question, rows, *, instructions="", followups=None, worksheet=None):
    text = _replay(question, followups).upper()
    clauses = [c.strip() for c in re.split("[，,。；;\n]", text)]
    text = "，".join(c for c in clauses if not c.startswith(("不需要", "无需", "不用", "不要", "不再")))
    performance = (worksheet or {}).get("evidence", {}).get("type") == "性能情景"
    forecast = ((performance or "性能情景" in (instructions or "") or "预测覆盖" in text)
                and re.search("覆盖完整|指标覆盖|预测覆盖|缺失指标|指标缺失|未推演|预测完整性", text))
    comparison = (re.search("季节|温度|设备|仪器|冬夏", text) and re.search("检测|测量|复测|调查", text)
                  and re.search("可比|敏感|偏差|影响|修正", text) and re.search("分项|指标|跨年|年度|"+"|".join(SCORES), text))
    out, notes, warnings = [], [], []
    if followups:
        last = followups[-1].strip()
        if last.startswith(("撤回", "取消", "撤销", "不需要", "无需", "不用", "不要", "不再")) and re.search("预测覆盖|指标覆盖|季节|设备|温度", last):
            if re.search("预测覆盖|指标覆盖", last):
                forecast = False
            if re.search("季节|设备|温度", last):
                comparison = False
    if not forecast and not comparison:
        return _result([], [], [])
    if "撤销对象待核" in text or any(len({_text(r.get(k)) for r in rows}) > 1 for k in ("项目ID", "project_id")):
        return _result([], [], ["请核实撤销范围及唯一项目，未合并计算。"])
    requested = [k for k in SCORES if k in text]
    if comparison and not forecast and not requested and not re.search("路面|路况|分项|评分|指标", text):
        return _result([], [], [])
    actual = [r for r in rows if r.get("knowledge_kind") != "model_prediction"]
    if forecast:
        _coverage(worksheet, actual, requested, out, notes, warnings)
    if comparison:
        if "分项" in text and not re.search("仅核|只比|只核|仅比", text):
            requested = [k for k in SCORES if k in requested or any(k in r for r in actual)]
        _compare(actual, requested, out, notes, warnings)
    return _result(out, notes, list(dict.fromkeys(warnings)))
