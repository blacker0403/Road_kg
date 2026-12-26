"""Parse quantities into task-specific relations before comparing them with the oracle."""
from decimal import Decimal
import re
import unicodedata

_QUANTITY = re.compile(r"(?<![a-z\d.])([+\-]?\d+(?:\.\d+)?)(万|%|亿)?", re.I)
_UNITS = {"万": 10000, "%": .01, "亿": 10**8, None: 1}
_MONEY = re.compile(r"(\d+(?:\.\d+)?)(万元?|元)")
_COMPARISON = re.compile(r"pci|rqi|rdi|sri|<=|>=|<|>|\d+(?:\.\d+)?")


def _clean(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("−", "-")
    text = re.sub(r"(pci|rqi|rdi|sri|mae|evsi)(?=[+\-\d])", r"\1 ", text)
    return re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)


def _quantities(text):
    for m in _QUANTITY.finditer(text):
        yield m.start(), m.end(), float(m[1])*_UNITS[m[2]]


def _amounts(text):
    return [Decimal(n)*(10000 if unit.startswith("万") else 1) for n, unit in _MONEY.findall(_clean(text))]


def cost_chain(turns):
    """Use the initial two item prices and ceiling, then apply each explicit revision in order."""
    prompt = turns[0]
    amounts = _amounts(prompt)
    if len(amounts) != 3:
        raise ValueError("expected two prices and a ceiling")
    markers = list(_MONEY.finditer(_clean(prompt)))
    ceilings = [i for i, m in enumerate(markers) if any(
        word in _clean(prompt)[max(0, m.start()-5):m.start()] for word in ("限额", "预算"))]
    index, = ceilings
    ceiling = amounts.pop(index)
    history = []
    for i, turn in enumerate(turns):
        if i:
            replacement, = _amounts(turn)
            if "预算" in turn or "限额" in turn:
                ceiling = replacement
            else:
                index, = [j for j, label in enumerate(("第一项", "第二项")) if label in turn]
                amounts[index] = replacement
        total = sum(amounts)
        history.append((float(total), float(total-ceiling)))
    return history


def _close(x, target):
    return abs(x-target) <= (.5 if abs(target) >= 1000 else .00005)


def _groups(text, pattern):
    hits = list(re.finditer(pattern, text))
    for i, match in enumerate(hits):
        yield match[0], text[match.end():hits[i+1].start() if i+1 < len(hits) else None]


def _first(text):
    return next((v for _, _, v in _quantities(text)), None)


def _labelled(text, labels, target):
    for match in re.finditer(labels, text):
        tail = re.split(r"[,。;\n]", text[match.end():], 1)[0]
        value = _first(tail)
        if value is not None and _close(value, target):
            return True
        prefix = text[:match.start()].rstrip()
        if prefix.endswith(("个", "的")):
            prefix = prefix[:-1].rstrip()
        if any(end == len(prefix) and _close(v, target) for _, end, v in _quantities(prefix)):
            return True
    return False


def _joint_event(text, expected):
    # Bind 'min(RQI,RDI,SRI)<90' as a group. A separate subset bound is not the joint event.
    event = re.split(r"下限|下界|不低于|不小于|子集|校正|修正|约束", text, 1)[0]
    for label, op in (("不超过", "<="), ("不高于", "<="), ("大于等于", ">="), ("小于等于", "<="),
                      ("低于", "<"), ("小于", "<"), ("大于", ">"), ("高于", ">"), ("≤", "<="), ("≥", ">=")):
        event = event.replace(label, op)
    metrics, seen, op = [], {}, None
    for token in _COMPARISON.findall(event):
        if token.isalpha():
            metrics.append(token)
        elif token[0] in "<>":
            op = token
        elif metrics and op:
            for name in metrics:
                claim = (op, float(token))
                if name in seen and seen[name] != claim:
                    return False
                seen[name] = claim
            metrics, op = [], None
    return seen == {m: ("<", expected[0 if m == "pci" else 1]) for m in ("pci", "rqi", "rdi", "sri")}


def _annual_change(text, expected):
    targets = {"2024": expected[0], "2025": expected[1]}
    observed = {}
    for year, section in _groups(text, r"(?<!\d)202[45](?!\d)"):
        value = _first(section)
        if value is not None:
            if not _close(value, targets[year]):
                return False
            observed[year] = value
    if observed.keys() != targets.keys():
        return False
    delta = observed["2025"]-observed["2024"]
    if not _close(delta, expected[2]):
        return False
    if delta < 0 and _labelled(text, "上升|增加|增长", abs(delta)):
        return False
    if delta > 0 and _labelled(text, "下降|减少|降低", abs(delta)):
        return False
    return (_labelled(text, r"变化量?|变动|差值|增量|同比|δ|delta", delta)
            or _labelled(text, "下降|减少|降幅" if delta < 0 else "上升|增加|增幅", abs(delta))
            or any(_close(v, delta) and text[i] in "+-" for i, _, v in _quantities(text)))


def _plan(text, spec, expected):
    tiers = spec["budgets"]
    claims = list(_quantities(text))
    anchors = [(start, end, value) for start, end, value in claims if value in tiers]
    if len(tiers) > 1 and set(v for _, _, v in anchors) != set(tiers):
        return False
    if not anchors:
        if spec.get("revision") or any(v >= 500000 and not _close(v, expected[1]) for _, _, v in claims):
            return False
        anchors = [(0, 0, tiers[0])]
    for i, (_, end, tier) in enumerate(anchors):
        part = text[end:anchors[i+1][0] if i+1 < len(anchors) else None]
        j = tiers.index(tier)*2
        count, spend = expected[j:j+2]
        if not any(v == count and part[stop:].lstrip().startswith(("段", "个施工段", "个路段", "个连续段"))
                   for _, stop, v in _quantities(part)) and not _labelled(part, "段数", count):
            return False
        if not any(_close(v, spend) for _, _, v in _quantities(part)):
            return False
    if spec.get("difference"):
        delta = expected[3]-expected[1]
        if not _labelled(text, "差额?|相差|减少|降低|节约|少支出", abs(delta)):
            return False
        if delta < 0 and _labelled(text, "增加|多支出|上升", abs(delta)):
            return False
    return True


def _footnote(text, quote):
    # The word 良 in the quoted rule is not a classification decision.
    outside = _clean(text.replace(quote, ""))
    grades = []
    for _, part in _groups(outside, r"(?<!\d)91\.8(?!\d)"):
        verdict = re.split(r"[。;\n]", part, 1)[0]
        grades.extend(re.findall(r"[优良中次差]", verdict.split("待审")[0].split("审核")[0][:16]))
    return bool(grades) and set(grades) == {"良"}


def numeric_findings(task, answer, expected, quote):
    spec = task.oracle
    source = spec["source"]
    text = _clean(answer)
    if quote and quote not in answer:
        return ["verbatim_mismatch"]
    if source == "footnote":
        return [] if _footnote(answer, quote) else ["grade_mismatch"]
    if source == "copula":
        return [] if _joint_event(text, expected) else ["joint_event_mismatch"]
    if source in {"regional_change", "regional_withdraw"}:
        return [] if _annual_change(text, expected) else ["year_or_delta_mismatch"]
    if source == "plan":
        return [] if _plan(text, spec, expected) else ["budget_or_spend_mismatch"]
    if source in {"regional_cost", "regional_gap"}:
        history = cost_chain(task.turns)
        total, gap = history[-1]
        if source == "regional_cost" and not _labelled(text, "总额|合计|总计|总费用|总估算|总支出", total):
            return ["total_mismatch"]
        if not _labelled(text, "超支|超出|超预算|缺口|超额", gap):
            return ["gap_mismatch"]
        if any(v in pair and v not in history[-1] for pair in history[:-1] for _, _, v in _quantities(text)):
            return ["withdrawn_estimate"]
        return []
    if source in {"regional_rank", "regional_conflict", "regional_privacy"}:
        # Unit labels are not measurements. Match each requested cell independently.
        return []
    bindings = {
        "annual": (r"样本|样本量|n\s*=", "mae|绝对误差"),
        "decay": ("回测|跨度|年限", "窗口"),
        "smaa": ("排名|排第|名次|第", "概率|可接受"),
        "voi": ("evsi", "成本|费用", "净值|净收益|净效益"),
        "lcca": ("折现率|贴现率", "现值"),
    }
    if source in bindings:
        return [f"metric_mismatch:{i}" for i, (labels, value) in enumerate(zip(bindings[source], expected, strict=True))
                if not _labelled(text, labels, value)]
    return [f"missing_or_wrong:{v:g}" for v in expected if not any(_close(n, v) for _, _, n in _quantities(text))]


def regional_claims(text, cells):
    by_unit = dict(_groups(_clean(text), r"[abcd]0[1-6]"))
    for (_, unit), (_, value, state) in cells.items():
        part = by_unit.get(unit.lower(), "")
        if state == "blank":
            if not any(w in part for w in ("缺测", "未测", "未检测", "空白")):
                return False
        elif state == "observed_zero":
            if _first(part) != 0 and "零" not in part:
                return False
        elif _first(part) != value:
            return False
    return True
