"""Independent checks on explicit user scenarios. Attachment prose cannot supply operands."""
from __future__ import annotations

from decimal import Decimal
import re

from .scenario_checks import _count, _result
from .worksheet import _fmt, _num, _replay

_N = r"\d+(?:\.\d+)?"
_C = r"(?:\d+|[一二两三四五六七八九十])"
_METRIC = r"(?<![A-Za-z])([A-Z]{2,8})(?![A-Za-z])"
_SET = r"(?:假设)?(?:调整为|更正为|改为|为|是|=|：|:)?"
_UNIT = r"(?:公里|千米|km|米|m)"
_TOTAL = re.compile(rf"([一-龥]{{1,10}}?)路面汇总(?:养护)?(?:里程|长度|值){_SET}({_N})({_UNIT})")
_DETAIL = re.compile(rf"明细(?:共|有)?(?:({_C})条)?[，,]?(?:分别|依次)?{_SET}([^；。\n]+)")
_LIMIT = re.compile(rf"(?:偏差|阈值|绝对值)[^；。\n]{{0,25}}?(不超过|不大于|小于|低于|≤|<=|<)({_N})({_UNIT})")
_SCORE = re.compile(rf"{_METRIC}(?:评分|得分)?(?:=|为|改为|调整为)({_N})")
_PENALTY = re.compile(rf"{_METRIC}(?:的)?扣(?:除|分)?{_SET}({_N})分")
_MEASURE = re.compile(rf"{_METRIC}(?:的|对应措施(?:为|是|改为)|采取|措施为)([一-龥]{{1,18}}?)(?=(?:和|及|与)?[A-Z]{{2,8}}|[，,、。；;\n]|$)")
_SERIES = re.compile(rf"(?:({_C})年)?{_METRIC}(?:年度|年)?(?:变化值|变化量|增减值|变化序列)(?:分别|依次)?(?:为|是|改为|调整为|[:：=])([正负+−\d-][^；。\n]*)")
_RUN = re.compile(rf"(?:连续({_C})年{_METRIC}|{_METRIC}连续({_C})年)(?:下降|下滑|降低)")
_SOURCE = "委托假设"
_LIFE = re.compile(r"(?P<name>预防性养护|预防养护|中修|大修|薄层罩面|铣刨加铺|翻修)[^。；\n]{0,45}?(?:初始投入|初始投资|投入|单价)(?:约|为|是)?(?:每公里|/公里)?(?P<cost>\d+(?:\.\d+)?)(?P<unit>万元|元)")
_DECAY = re.compile(
    r"(预防性养护|预防养护|中修|大修|薄层罩面|铣刨加铺|翻修)"
    r"[^。；\n]{0,55}?"
    r"(?:每年|年度)(\d+(?:\.\d+)?)\s*(?:个)?点"
)

def _lifecycle(text, rows, out, notes, warnings):
    # Route identifiers such as S516 can become adjacent to the horizon after
    # whitespace normalization. Consume the identifier first so ``S5168年``
    # means an 8-year horizon rather than 168 years.
    horizon = re.search(r"(?:[A-Z]\d{2,4})?(\d{1,3})年(?:分析期|分析年|周期)", text)
    if not horizon or not re.search("费用效益|全寿命|生命周期|年均养护成本", text):
        return
    years = int(horizon[1]); prices = {}; decays = {}
    for m in _LIFE.finditer(text):
        prices[m["name"]] = Decimal(m["cost"]) * (10000 if m["unit"]=="万元" else 1)
    for m in _DECAY.finditer(text):
        decays[m[1]] = Decimal(m[2])
    aliases={"预防性养护":"预防性养护","预防养护":"预防性养护","中修":"中修","大修":"大修","薄层罩面":"薄层罩面","铣刨加铺":"铣刨加铺","翻修":"翻修"}
    choices=[]
    for key in prices:
        if aliases.get(key,key) not in choices: choices.append(aliases.get(key,key))
    if len(choices)<2: return
    observed=[]
    for r in rows:
        try:
            y=int(r.get("年份")); value=Decimal(str(r.get("PCI")))
            if 1900<=y<=2200 and 0<=value<=100: observed.append((y,value))
        except (TypeError,ValueError,ArithmeticError): pass
    base=max(observed,key=lambda x:x[0])[1] if observed else None
    length=sum((Decimal(str(r.get("长度m")))/1000 for r in rows if r.get("长度m") not in (None,"")),Decimal(0)) or Decimal(1)
    notes.append("仅按用户封闭假设计算全寿命年度轨迹，费用为初始单价×可计长度，不含折现、残值和后续复养。")
    for name in choices:
        key=next(k for k,v in aliases.items() if v==name and k in prices)
        cost=prices[key]*length; decay=decays.get(key) or decays.get(name)
        if decay is None: warnings.append(f"{name}缺明确PCI年衰减速率，不能给性能轨迹。")
        for year in range(years+1):
            score=max(Decimal(0),base-decay*year) if base is not None and decay is not None else None
            out.append(dict(核查项="封闭假设寿命费用",来源=_SOURCE,方案=name,分析年=year,基期PCI=base,年末PCI=score,年衰减点=decay,初始费用元=cost,年均费用元=cost/Decimal(years) if years else None,公式="max(0, 基期PCI−年衰减点×分析年)" if score is not None else "待核"))
    cap=re.search(r"(?:每年|年度)(?:可用|资金|预算|上限)[^。；\n]{0,12}?(\d+(?:\.\d+)?)万元",text)
    if cap:
        limit=Decimal(cap[1])*10000
        for name in choices:
            cost=next(r["初始费用元"] for r in out if r.get("方案")==name)
            notes.append(f"{name}初始费用{_fmt(cost/10000)}万元，{'不超过' if cost<=limit else '超过'}年度上限{cap[1]}万元。")
    notes.append("若方案后续复养或效果持续期另有规定，应另列年度现金流，当前表不能代替合同结算或工程寿命实测。")


def _km(value, unit):
    return _num(value) / (1000 if unit in ("米", "m") else 1)


def _list(body):
    """Allow commas between numeric entries, never turn an omitted entry into zero."""
    return re.split(r"[、，,]", re.split(r"[，,](?![正负+−\d-])", body)[0])


def _mileage(text, out, notes, warnings):
    totals = list(_TOTAL.finditer(text))
    if not totals or "明细" not in text:
        return
    limits = _LIMIT.findall(text)
    limit = _km(*limits[-1][1:]) if limits else None
    inclusive = limits[-1][0] in {"不超过", "不大于", "≤", "<="} if limits else None
    checked, conflicts = {}, {}
    previous = {}
    for index, found in enumerate(totals):
        kind, value, unit = found.groups()
        kind = re.split(r"假设|其中|分别|如下|模拟", kind)[-1]
        end = totals[index+1].start() if index+1 < len(totals) else len(text)
        section = re.split(r"[；。\n]", text[found.end():end])[0]
        detail = _DETAIL.search(section)
        parts = _list(detail[2]) if detail else []
        count = _count(detail[1]) if detail and detail[1] else None
        claim = re.search(rf"(?:累加|合计)(?:值)?(?:应|声称|声明)?为({_N})({_UNIT})", section)
        reported = _km(*claim.groups()) if claim else None
        updated = (_km(value, unit), parts, count, reported)
        if kind in checked:
            prior = checked[kind]
            if "\n" not in text[previous[kind]:found.start()] and prior != updated:
                conflicts.setdefault(kind, [prior]).append(updated)
            elif not detail and re.search("改为|更正为|调整为", found[0]):
                updated = (updated[0], *prior[1:])
        checked[kind] = updated
        previous[kind] = found.end()
    notes.append("按汇总减逐条重算值取差，以绝对偏差判定。")
    if limit is None:
        warnings.append("未给明确允许偏差及等号归属，仅列差值。")
    else:
        notes.append(f"允许绝对偏差{'不超过' if inclusive else '小于'}{_fmt(limit)}公里。")
    for kind, (total, parts, count, reported) in checked.items():
        if kind in conflicts:
            for stated, values, expected, _ in conflicts[kind]:
                out.append(dict(核查项="分类型里程校验", 来源=_SOURCE, 路面类型=kind, 汇总公里=stated,
                                声明条数=expected, 明细原列="、".join(values), 超标=None, 状态="同类多版本"))
            warnings.append(f"{kind}路面同一轮有多个明细或汇总版本，先核对范围及版本。")
            continue
        matches = [re.fullmatch(rf"({_N})({_UNIT})?", x) for x in parts]
        named_units = {m[2] for m in matches if m and m[2]}
        shared = next(iter(named_units)) if len(named_units) == 1 and matches[-1] and matches[-1][2] else None
        entries = [_km(m[1], m[2] or shared) for m in matches if m and (m[2] or shared)]
        valid = bool(entries) and len(entries) == len(parts) and count in (None, len(entries))
        subtotal = sum(entries, Decimal(0)) if entries else None
        actual = subtotal if valid else None
        diff = total - actual if valid else None
        agrees = actual == reported if reported is not None and valid else None
        over = None if not valid or limit is None else (abs(diff) > limit if inclusive else abs(diff) >= limit)
        item = dict(核查项="分类型里程校验", 来源=_SOURCE, 路面类型=kind, 汇总公里=total,
                    声明条数=count, 有效条数=len(entries), 明细原列="、".join(parts), 已列小计公里=subtotal,
                    明细合计公里=actual, 声明累加公里=reported, 声明累加一致=agrees, 汇总减明细公里=diff,
                    绝对偏差公里=abs(diff) if valid else None, 允许偏差公里=limit, 边界允许相等=inclusive, 超标=over)
        out.append(item)
        if not valid:
            warnings.append(f"{kind}明细条数、数值或单位不全，已列小计不作完整合计。")
            continue
        status = "待判" if over is None else "超标" if over else "未超标"
        notes.append(f"{kind}路面{_fmt(total)}−{_fmt(actual)}={_fmt(diff)}公里，{status}。")
        if agrees is False:
            warnings.append(f"{kind}声明累加值{_fmt(reported)}公里与逐条重算不符。")


def _deductions(text, out, notes, warnings):
    if not _PENALTY.search(text) or "措施" not in text:
        return
    scores, deductions, measures = {}, {}, {}
    for turn in text.splitlines():
        for target, pattern in ((scores, _SCORE), (deductions, _PENALTY)):
            seen = set()
            for metric, value in pattern.findall(turn):
                number = _num(value)
                if (metric in seen and number != target[metric]) or number > 100:
                    number = None
                target[metric] = number
                seen.add(metric)
        for metric, work in _MEASURE.findall(turn):
            if not work.startswith(("扣分", "评分", "措施", "对应", "分值")):
                measures[metric] = work
        for metric in re.findall(rf"(?:未给|未列出|未列|未为|遗漏){_METRIC}", turn):
            measures[metric] = None
    exhaustive = bool(re.search(r"(?:仅|只)(?:列|有|给出|包括|包含)", text))
    high = max((n for n in deductions.values() if n is not None), default=None)
    for metric in dict.fromkeys([*scores, *deductions]):
        score, loss, work = scores.get(metric), deductions.get(metric), measures.get(metric)
        missing = False if work or loss == 0 else True if loss and (exhaustive or metric in measures) else None
        out.append(dict(核查项="扣分与措施", 来源=_SOURCE, 指标=metric, 评分=score, 扣分=loss,
                        最高扣分=loss == high if loss is not None else None, 对应措施=work, 是否遗漏=missing))
        if score is None or loss is None:
            warnings.append(f"{metric}评分或扣分缺失、冲突或越界。")
        if missing is None:
            warnings.append("未列全措施清单，未配对项仅记待核。")
    detail = [r for r in out if r["核查项"] == "扣分与措施"]
    if high is not None:
        top = "、".join(r["指标"] for r in detail if r["最高扣分"])
        notes.append(f"已知扣分最高为{top}，扣{_fmt(high)}分。")
    missing = "、".join(r["指标"] for r in detail if r["是否遗漏"])
    if missing:
        notes.append(f"已列措施遗漏{missing}，需逐项补核处治依据。")
    notes.append("评分、给定扣分和已列措施分别登记，不推定其他工法或总分。")


def _trends(text, out, notes, warnings):
    series = {metric: (count, body) for count, metric, body in _SERIES.findall(text)}
    if not series:
        return
    runs = {a or b: _count(left or right) for left, a, b, right in _RUN.findall(text)}
    for metric, (count, body) in series.items():
        parts = _list(body)
        required = runs.get(metric)
        item = dict(核查项="假设变化序列", 来源=_SOURCE, 指标=metric, 输入变化序列="、".join(parts),
                    连续下降判据年数=required, 曾满足判据=None, 期末满足判据=None)
        out.append(item)
        changes = []
        for part in parts:
            match = re.fullmatch(rf"([正负+−-]?)({_N})分?", part)
            if not match or _num(match[2]) > 100:
                break
            changes.append(_num(match[2]) * (-1 if match[1] in ("负", "-", "−") else 1))
        if not changes or len(changes) != len(parts) or count and _count(count) != len(changes):
            warnings.append(f"{metric}变化值条数、正负号或单位待核，不能跳过缺失项判断连续性。")
            continue
        longest = current = 0
        for change in changes:
            current = current + 1 if change < 0 else 0
            longest = max(longest, current)
        total = sum(changes)
        item.update(变化项数=len(changes), 累计变化分=total, 最长连续下降年数=longest, 末尾连续下降年数=current)
        notes.append(f"{metric}假设变化累计{_fmt(total)}分，最长连续下降{longest}年，末尾连续下降{current}年。")
        if not required or len(changes) < required:
            warnings.append(f"{metric}连续下降判据未给或年数不足，暂不定性。")
            continue
        item.update(曾满足判据=longest >= required, 期末满足判据=current >= required)
        notes.append(f"按连续{required}年变化均小于零判定，期末{'满足' if current >= required else '不满足'}趋势恶化判据。")
    notes.append("假设序列单列，不指派给附件路段。单年低值不能证明持续下降或平稳，需同一单元连续年度观测。")


def analyze_closed_scenarios(question, rows, *, followups=(), instructions=""):
    """Bind figures only from user turns, never from observations or source instructions."""
    text = re.sub(r"[ \t　]", "", _replay(question, followups)).replace("＝", "=")
    out, notes, warnings = [], [], []
    scenario_signal = re.search("假设|情景|模拟|试算", text)
    # A fully specified life-cycle request is itself a closed scenario even
    # when the user omits the word ``假设``. Require both a life-cycle intent
    # and explicit numeric scenario inputs so attachment-only requests remain
    # non-applicable.
    lifecycle_signal = (
        re.search("全寿命|生命周期|费用效益|年均养护成本", text)
        and re.search("分析期|初始投入|初始投资|衰减速率|每年\\d", text)
    )
    if scenario_signal or lifecycle_signal:
        for check in (_mileage, _deductions, _trends):
            try:
                check(text, out, notes, warnings)
            except (ValueError, ArithmeticError):
                warnings.append("委托数值或计量单位待核，相关项未完成。")
        try:
            _lifecycle(text, rows, out, notes, warnings)
        except (ValueError, ArithmeticError):
            warnings.append("寿命费用假设的年限、单价或衰减率待核，未强行合计。")
    if out:
        notes.insert(0, "仅按委托假设核算。")
    return _result(out, notes, warnings)
