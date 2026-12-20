"""Compare evidence needed to distinguish alternatives, without certifying a design."""
from __future__ import annotations

from collections import Counter
from functools import cache
import re

from ..domain_search import _rows
from .diagnosis import _score
from .engineering_checks import recycling, reported_bases
from .routing import original_only
from .scenario_checks import _ID, _SPAN, _result
from .screening import _ranks
from .tabular import _text
from .worksheet import _replay


# Profiles specify questions to investigate, never an applicability rule or service life.
_PROFILES = {
    "结构": (("基层类型", "结构层厚度", "弯沉原列"),
           "先查承载不足的层位和范围，再核补强深度与恢复目标"),
    "面层": (("病害深度", "结构层厚度"),
           "若损伤限于面层，核铣刨深度、剩余层及加铺后标高"),
    "再生": (("材料试验", "结构层厚度", "病害深度"),
           "先定位旧沥青层，再核旧料老化、配合比及可处理深度"),
    "预防": (("病害深度", "适用判据"),
           "若结构稳定且病害浅，核对预防窗口与适用判据"),
    "修复": (("病害深度", "弯沉原列"),
           "先核主要病害层位，核对修复范围能否覆盖成因"),
    "板块": (("断板范围","板底支承","接缝传荷"),
           "按病害板编号定位断板和板底支承，核邻板及接缝传荷，分别统计需换板面积与基层修复量"),
    "加铺": (("结构检测结论","病害深度","剩余净空"),
           "核旧面层及接缝稳定性、病害预处理、层间黏结和加铺后标高与净空，排查反射裂缝风险"),
    "待核": (("适用判据", "病害深度"), "核工艺对象、适用判据及病害层位"),
}
_TERMS = {
    "结构": ("半刚性基层补强", "基层补强", "结构补强", "结构性修复", "补强"),
    "面层": ("铣刨加铺", "铣刨重铺", "面层铣刨加铺"),
    "预防": ("预防养护", "预防性养护", "预防处治"),
    "再生": ("热再生", "就地热再生", "就地再生", "冷再生", "就地冷再生"),
    "修复": ("中修", "大修", "表层修复", "薄层罩面"),
    "板块": ("板块更换", "更换面板", "换板"), "加铺": ("加铺",),
}
_GROUP = re.compile(r"(PCI|PQI|RQI)\s*(不低于|低于|≥|<)\s*(\d+(?:\.\d+)?)")
_TARGET = ("比较", "比选", "对比", "取舍", "排序", "选型", "矩阵", "选哪", "适用方案", "先后", "时序")
_LIFE = ("延寿", "等效寿命", "服务年限", "寿命差", "使用年限", "使用寿期", "剩余寿期", "剩余寿命", "寿期影响")
# Limit the Cartesian product, not the source records available to the other tools.
_MAX_METHODS = 24
_MAX_CELLS = 12000


def _has(text, words):
    return any(w in text for w in words)


@cache
def _vocabulary():
    # Taxonomy is only a source of names. Even approved concepts are not approvals.
    names = {term: kind for kind, terms in _TERMS.items() for term in terms}
    categories = {"structural_strengthening": "结构", "surface_rehabilitation": "修复",
                  "recycling": "再生", "surface_treatment": "预防"}
    try:
        extra = {}
        for entry in _rows("treatments"):
            if entry.get("review_status") == "approved":
                for name in (entry["standard_name"], *entry["aliases"]):
                    if isinstance(name, str) and len(name) >= 3:
                        extra[name] = categories.get(entry.get("category_code"), "待核")
        names = extra | names
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        # A missing/damaged optional glossary must not erase the user's own labels.
        pass
    return names


def _methods(text):
    names = _vocabulary().copy()
    # Allow user-declared methods outside the catalogue without borrowing a profile.
    declared = set()
    for listing in re.findall(r"候选(?:工法|工艺)(?:为|是|[：:])([^，。；\n]+)", text):
        for term in listing.split("、", _MAX_METHODS):
            if "、" in term:
                return None
            if re.fullmatch(r"[\w-]{2,20}", term.strip()):
                declared.add(term.strip())
        if len(declared) > _MAX_METHODS:
            return None
    for pair in re.findall(r"(?:比较|比选|对比)([\w-]{2,20}?)(?:与|和)([\w-]{2,20}?)两种(?:工艺|工法)", text):
        declared.update(pair)
        if len(declared) > _MAX_METHODS:
            return None
    for term in declared:
        names.setdefault(term, "待核")
    found = {}
    for name in sorted(names, key=len, reverse=True):
        if name in text and not any(name in other for other in found):
            found[name] = names[name]
            if len(found) > _MAX_METHODS:
                return None
    return dict(sorted(found.items(), key=lambda x: text.index(x[0])))


def _cut(text, warnings):
    for line in reversed(text.splitlines()):
        if not _has(line, ("分组", "两组", "划分", "分档")):
            continue
        pairs = {(key, float(v)) for key, _, v in _GROUP.findall(line)}
        if len(pairs) == 1 and 0 <= next(iter(pairs))[1] <= 100:
            return next(iter(pairs))
        if pairs:
            warnings.append("分组界线不唯一或超出分值范围，保留原分，未自动归组。")
            break
    return None


def _read(row, key):
    value = _text(row.get(key))
    return "" if value in {"未知", "未核", "待核", "未记录", "公式结果不可用"} else value


def _entry(row, name, kind, group, low):
    extra, check = _PROFILES[kind]
    fields = tuple(dict.fromkeys(("路面", "结构检测结论", *extra)))
    missing = [key for key in fields if not _read(row, key)]
    types = {_read(row, key) for key in ("现场核实病害", "现场病害类型", "病害类型", "损坏类型")} - {""}
    if not types:
        missing.append("病害类型")
    if len(types) > 1:
        missing.append("病害口径冲突待核")
    pavement, status = (_read(row, k) for k in ("路面", "结构检测结论"))
    weak = status in {"承载不足", "结构承载力不足", "结构不足", "承载力不足"}
    stable = status in {"承载充足", "结构稳定", "承载力满足要求", "承载力充足"}
    if not (weak or stable) and status:
        missing.append("结构结论判读")
    if kind == "板块" and "水泥" not in pavement:
        choice = "先核实水泥混凝土板所在层位，未定位前暂缓"
        missing.append("水泥板位置")
    elif kind == "再生" and ("水泥" in pavement or "沥青" not in pavement):
        choice = "先定位可再生的旧沥青层，未定位前暂缓"
        missing.append("旧沥青层位置")
    elif kind == "面层" and "水泥" in pavement:
        choice = "先查板体、接缝和加铺界面，另核铣刨对象"
        missing.append("板体与接缝核验")
    elif weak:
        choice = "优先核补强范围" if kind == "结构" else "先核结构处治，不能单靠表层恢复" if kind in {"面层","预防","再生"} else "先核能否处理结构问题"
    elif stable:
        choice = "补强必要性待证" if kind == "结构" else "可进一步核对病害层位和工艺条件"
    elif group == "低于界线" or not group and "PCI" in low:
        choice = "优先排查深层损伤" if kind == "结构" else "先排除深层损伤"
    elif not group and "PQI" in low:
        choice = "先分解综合低分，核对病害是否属于本工艺对象"
    else:
        choice = "保留对照，先核承载与层位"
    if "半刚性" in name and _read(row, "基层类型") in {"柔性基层", "刚性基层"}:
        choice = "现有基层类型与候选名称不一致，先核补强设计对象"
    return dict(候选=name, 条件判断=choice, 核验路径=check, 待补或复核="、".join(missing),
                病害原列="、".join(sorted(types)) or None, **{k: _read(row, k) or None for k in fields})


def _surface_options(row, kind):
    """Illustrative comparisons only. Never assign a design from a score."""
    pavement = _read(row, "路面")
    if "水泥" in pavement and "沥青" not in pavement:
        if kind == "结构":
            return "局部换板并处治板底", "核断板、错台及脱空范围，复查板底支承、接缝传荷和开放条件"
        return "接缝清理与重新密封", "先核接缝失效和渗水，排除断板、脱空及支承失稳"
    if "沥青" in pavement and "水泥" not in pavement:
        if kind == "结构":
            return "局部挖补基层后恢复面层", "核弯沉、钻芯、病害层位与排水，按实际损坏范围核开挖和分层恢复"
        return "面层铣刨加铺", "先核病害仅限面层、剩余层完整性、加铺后标高与黏结条件"
    return "待分清路面结构", "先核分界桩、复合铺装层位和实际处治对象，不套用单一路面工艺"


def _life_conditions(row, kind):
    if kind == "结构":
        effect = "若先失效的是承载层，补强须延后结构触界才可能延寿；表层先失效时仍须核功能恢复"
    else:
        effect = "若病害限于面层，核铣刨深度能否覆盖损伤及恢复平整度；深层变形未消除时有再发风险"
    return dict(寿期核验=effect, 车辙评分=_score(row, "RDI"),
                弯沉原列=_read(row, "弯沉原列") or None, 弯沉单位=_read(row,"弯沉单位") or None,
                轴载记录="有原列，核单位与时段" if _read(row,"轴载") else "未见有效原列",
                重车比例记录="有原列，核分母与时段" if _read(row,"重车比例") else "未见有效原列",
                延寿年数=None,估计状态="待核同口径处治后轨迹与失效判据")


def _matrix(text, rows, methods, out, notes, warnings, *, illustrate=False):
    if len(rows) * len(methods) > _MAX_CELLS:
        # Summarize every supplied row, without presenting a cropped sample as the full matrix.
        coverage = Counter()
        for row in rows:
            for key in ("路面", "结构检测结论", "病害深度"):
                coverage[key] += bool(_read(row, key))
        for name, kind in methods.items():
            out.append(dict(核查项="工法核验范围", 候选=name, 原始记录数=len(rows),
                            核验路径=_PROFILES[kind][1], **{k+"有值数": n for k,n in coverage.items()}))
        warnings.append(f"{len(rows)}条记录与{len(methods)}项工法的逐行对照超过{_MAX_CELLS}行。"
                        "仅列全量字段覆盖和候选核查条件，需按年份、方向或桩段拆分后逐行比选。")
        return
    compare_life = _has(text, _LIFE) and {"结构","面层"} <= set(methods.values())
    claims = reported_bases(text, rows, warnings) if "再生" in methods.values() else {}
    cut = _cut(text, warnings)
    counts = Counter()
    metrics = ("PCI", "PQI")
    ranks = [dict(低项=[], **{k: _score(row, k) for k in metrics}) for row in rows]
    _ranks(rows, metrics, ranks)
    for i, (row, rank) in enumerate(zip(rows, ranks), 1):
        site = {k: row[k] for k in ("行号", "资料号", "原表行号", "年份", *_ID, *_SPAN) if k in row}
        low = rank.pop("低项")
        site.update(rank, RQI=_score(row, "RQI"), 组内相对低项="、".join(low))
        group = ""
        if cut:
            metric, limit = cut
            value = site[metric]
            group = "缺测待分" if value is None else "低于界线" if value < limit else "不低于界线"
            site.update(委托分组=group, 指标=metric, 分界分=limit)
            counts[group] += 1
        for name, kind in methods.items():
            entry = _entry(row, name, kind, group, low)
            if illustrate:
                example, check = _surface_options(row,kind)
                entry.update(备选工艺示例=example,核验路径=check,候选依据="按原列路面举例，未核准适用")
            if compare_life and kind in {"结构", "面层"}:
                entry.update(_life_conditions(row,kind))
            if kind == "再生":
                entry.update(recycling(row, claims))
            out.append(dict(site, 核查项="分段工法对照", 输入序号=i, **entry))
    notes.append(f"按{len(rows)}条原始记录分别对照{'、'.join(methods)}，各年和方向独立保留。")
    if cut:
        notes.append(f"按委托的{cut[0]}界线{cut[1]:g}分，低于{counts['低于界线']}条，不低于{counts['不低于界线']}条，"
                     f"缺测待分{counts['缺测待分']}条。低分组先排查深层损伤，其余组仍需核承载。")
    elif any(r.get("组内相对低项") for r in out):
        notes.append("同年同向、同类路段按原口径分别排低值。PCI相对最低先查损伤深度，PQI单独偏低先查分项。")
    if illustrate:
        examples = list(dict.fromkeys(r["备选工艺示例"] for r in out if "备选工艺示例" in r))
        notes.append("按路面分列待核工艺示例，含"+"、".join(examples)+"。先按病害层位排除不相符的工艺，再核材料、保通和费用。")
    if compare_life:
        counts = Counter((_read(r,"年份"),_read(r,"方向")) for r in rows)
        groups = "、".join(f"{y or '未知'}年{d or '方向待核'}{n}条" for (y,d),n in sorted(counts.items())[:8])
        notes.append(f"按年、方向分列原行（{groups}）。在同一荷载情景下，结构和功能中先触及失效界限者决定剩余寿期。"
                     "承载不足先核补强能否推迟结构失效，只有面层受损时先核铣刨加铺的功能恢复。"
                     "弯沉要核单位和测试条件，车辙评分不能作车辙深度。")
        if _has(text,("重载","重车","轴载")):
            paired = sum(bool(_read(r,"重车比例") and _read(r,"轴载")) for r in rows)
            notes.append(f"重车比例与轴载原列同时有记录{paired}条，需同年同断面的分向交通分母与轴载谱，不能据评分或记录条数指定重载方向。")
    kinds = set(methods.values())
    if "结构" in kinds:
        notes.append("同桩承载不足时先核补强，承载稳定且损伤限于面层时优先比表层方案。PCI、PQI无法单独判定损伤深度。")
    if "再生" in kinds:
        notes.append("逐段核基层、承载和再生层位。半刚性基层查反射裂缝，柔性基层查永久变形。"
                     "沥青段先验旧料能否再用，水泥或交替段先按界面分段，定位沥青层后再比。")
    if "交替" in text:
        notes.append("口述交替范围须与原行、分界桩及层位配对，不能把整条路线都列为交叉可选。")
    if "预防" in kinds and "修复" in kinds:
        notes.append("若同址复合病害经核实且发展快，先核修复以控制等待风险。若病害浅且预防窗口将关闭，可前置预防。"
                     "PQI最低不能证明病害单一，病害种类、重叠范围和严重度要逐项核实。")
    if any(r.get("待补或复核") for r in out):
        warnings.append("工法条件缺项已分行列明，优先次序仅用于复核。")


def _joint(out, notes, warnings):
    for plan, condition, cash, cycle in (
        ("合并", "同址重合且后续补强会破坏新面层", "首期集中，按净量扣除重复面层和共用进场费",
         "先结构后面层，分别验收并留基线，功能复测与结构复查可同步安排"),
        ("分立", "范围错开或两项能独立交付，等待风险可控", "分年占资，另核重复导改、进场和临时防护费",
         "各自按完工期起算，先核结构段，待建段过渡复测，避免新面层返工"),
    ):
        out.append(dict(核查项="需求组织对照", 方案=plan, 优先条件=condition, 资金节奏=cash, 周期与工序=cycle,
                        待核="两类需求同桩范围、处治深度、封道窗口、逐年额度及工程量"))
        notes.append(f"{condition}时优先{plan}。{cycle}。{cash}。")
    warnings.append("先圈定交叠段再定组织方式。仅凭路线均值不能定位结构不足或判定项目升级。")


def _stages(worksheet, out, notes, warnings):
    options = [r for r in (worksheet or {}).get("rows", ()) if r.get("组合") and "+" not in r["组合"]]
    paths = {"集中": [], "分期": [], "延期": []}
    for row in options:
        label = row.get("工作", "")
        if _has(label, ("延后", "推迟", "暂缓")):
            path = "延期"
            check = "仅在结构风险可控且预防仍适用时保留，防止等待中错过修复窗口"
        elif _has(label, ("滚动", "分年", "跨年", "分期")):
            path = "分期"
            check = "优先完成高风险单元，等待段复测，核次年额度、重复进场和接缝"
        elif _has(label, ("一次", "集中", "年内")):
            path = "集中"
            check = "可缩短等待，但要核全量是否包含、人员峰值和连续通行窗口"
        else:
            path = ""
            check = "缺分年度工作内容，不能判定等待风险"
        item = {k: row.get(k) for k in ("来源", "工作", "资源", "资源单位", "余量", "负担", "负担单位", "核验")}
        eligible = row.get("核验") == "资源可行" and not any(row.get(k) for k in ("增费待核", "窗口待核", "实际额度待核"))
        out.append(dict(item, 核查项="分期条件对照", 方案=row["组合"], 等待与衔接=check,
                        取舍="进入工程条件复核" if eligible else "资源或约束待处理，暂不优选"))
        if eligible and len(options) <= 6:
            notes.append(f"{row['组合']}按工作单假设，{check}。")
        if eligible and path:
            paths[path].append(row["组合"])
    if paths["分期"]:
        notes.append("全量资金或通行窗口不足时，优先核分期方案" + "、".join(paths["分期"]) + "。")
    if paths["集中"]:
        notes.append("若集中报价确含全部工序且资金、人员和窗口均满足，等待风险优先时再选" + "、".join(paths["集中"]) + "。")
    notes.append("以风险变化点和可独立验收的作业面划界，"
                 "先核结构风险，分幅保通，临时封水并复查接缝。若变形或裂缝扩展，提前复核待建段。"
                 "次年复测后再接续表层处治，同桩不同检测年不拆成两份工程量。")
    warnings.append("逐期核净工程量、可用额度和工日。总量可行不能证明每年都可实施。")


_STATED_SCORE = re.compile(
    r"(?<![A-Za-z])(PCI|PQI|RQI)\s*(?:为|是|=|：|:)?\s*(\d{1,3}(?:\.\d{1,6})?)\s*分?(?=$|[，、,；;。)）\n])", re.I)


_STATED_LENGTH = re.compile(
    r"(?:全长|长度|长)\s*(?:为|是|=|：|:)?\s*(\d{1,9}(?:\.\d{1,6})?)\s*(公里|千米|km|米|m)(?![A-Za-z²\d])", re.I)


def declared_comparison(message, interval):
    """No survey fallback. Use only a self-contained, single-site user statement."""
    if not interval or original_only(message):
        return None
    if not _has(message, (*_TARGET, "比对","适配性","适用条件")):
        return None
    surfaces = [s for s in ("水泥","沥青") if s in message]
    if len(surfaces)!=1:
        return None
    pairs = _STATED_SCORE.findall(message.upper())
    scores = {metric:float(value) for metric,value in pairs}
    if (len(scores)<2 or len(scores)!=len(pairs) or max(scores.values())>100
            or len(re.findall(r"(?<![A-Z])(?:PCI|PQI|RQI)(?![A-Z])", message.upper()))!=len(pairs)):
        return None
    methods = _methods(message)
    if not methods or len(methods)<2:
        return None
    a,b = interval
    base = {"核查项":"委托情景工法对照","证据性质":"委托陈述，原表未配对","陈述路面":surfaces[0],
            "陈述起点m":a,"陈述终点m":b,"桩差米":b-a,"适用状态":"原始证据待核",
            **{"陈述"+key:v for key,v in scores.items()}}
    lengths = _STATED_LENGTH.findall(message)
    length_note = ""
    if len(lengths)==1:
        value, unit = lengths[0]
        length = round(float(value)*(1000 if unit.lower() in {"公里","千米","km"} else 1), 6)
        base["陈述长度m"] = length
        if length!=round(b-a,6):
            length_note = f"长度冲突，陈述为{length:g}米，桩差为{b-a:g}米。先核断链及计量范围。"
    elif lengths:
        length_note = "出现多处长度陈述，暂不绑定工程量。"
    out = []
    for name, kind in methods.items():
        entry = _entry({"路面":surfaces[0]}, name, kind, "", ())
        out.append(dict(base, **{k:entry[k] for k in ("候选","条件判断","核验路径","待补或复核")}))
    score_text = "、".join(f"{k} {v:g}" for k,v in scores.items())
    notes = [f"仅按本条委托陈述另列{surfaces[0]}路面情景，桩差{b-a:g}米，{score_text}。",
             "各方案的适用条件分列，不能由评分直接确认病害层位或申报类型。"]
    if length_note:
        notes.append(length_note)
    if {"板块","加铺"}.issubset(methods.values()):
        notes.append("若损伤集中于个别板，先核换板及板底处治范围。若旧板和支承稳定且需连续改善行驶质量，再比加铺。"
                     "若支承普遍不足，两案均须先核结构处治。")
    return _result(out, notes, ["陈述值未计入检测统计，不据此认定工程量或批准入库。"])


def analyze_alternatives(question, rows, *, followups=(), instructions="", worksheet=None):
    """Use the active request and verified local receipt only. Never execute attachment prose."""
    text = _replay(question, followups)
    out, notes, warnings = [], [], []
    joint = "合并" in text and _has(text, ("分立", "分开立项", "分别立项", "分别列入")) and _has(text, ("结构", "承载"))
    staged = _has(text, ("分期", "跨年", "分年度", "分年实施")) and _has(text, ("补强", "结构处治", "预防养护", "预防性养护")) and _has(text, ("衔接", "拆分", "等待", "工序"))
    selection = _has(text, (*_TARGET, "比对", "适配性")) and _has(text, ("工法", "工艺", "补强", "养护", "修复", "再生", "铣刨", "处治", "换板", "板块更换", "加铺"))
    targeted = "再生" in text and _has(text, ("筛选","重新筛","适合","适用","可选","可行"))
    methods = _methods(text) if selection or targeted else {}
    illustrate = False
    if methods is None:
        warnings.append(f"候选工法超过{_MAX_METHODS}项，请分批比选。未截取部分候选排序。")
        methods = {}
    elif not methods and _has(text, ("工艺选型", "工法选型", "工法矩阵", "工艺矩阵")):
        methods = {"表层恢复方向": "修复", "结构处治方向": "结构"}
        illustrate = True
        notes.append("未指定工艺清单，先比较两类调查方向。")
    matrix = len(methods) >= 2 or (targeted and "再生" in methods.values())
    if not (joint or staged or matrix):
        return _result([], [], warnings)
    if len({_read(r, k) for r in rows for k in ("项目ID", "project_id") if _read(r, k)}) > 1:
        return _result([], [], ["项目标识不一致，须分别比选。"])
    if joint:
        _joint(out, notes, warnings)
    if staged:
        _stages(worksheet, out, notes, warnings)
    if matrix:
        if rows:
            _matrix(text, rows, methods, out, notes, warnings, illustrate=illustrate)
        else:
            warnings.append("缺少可定位的原始记录，未绑定分段工法。")
        if _has(text, _LIFE):
            notes.append("同一评价期、同一失效界限下，累计各方案达标时长，再减同段无新增养护的达标时长比较延寿。"
                         "规划期只限定观察窗口，延后实施要计入等待期。")
            warnings.append("需逐方案配对恢复值、衰减轨迹、实施年和失效界限，不能用复核顺序代替延寿名次。")
    return _result(out, notes, warnings)
