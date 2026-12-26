"""Parse quantities into task-specific relations before comparing them with the oracle."""
from decimal import Decimal
import re
import unicodedata

_QUANTITY = re.compile(r"(?<![a-z\d.])([+\-]?\d+(?:\.\d+)?)(?:\s*(万|%|亿))?", re.I)
_UNITS = {"万": 10000, "%": .01, "亿": 10**8, None: 1}
_MONEY = re.compile(r"(\d+(?:\.\d+)?)\s*(万元?|元)")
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
        if prefix.endswith(("个", "的", "段")):
            prefix = prefix[:-1].rstrip()
        if any(end == len(prefix) and _close(v, target) for _, end, v in _quantities(prefix)):
            return True
    return False


def _joint_event(text, expected):
    # Remove the marginal event only after validating its role and full threshold.
    event = "".join(text.split())
    for label, op in (("不超过", "<="), ("不高于", "<="), ("不低于", ">="), ("不小于", ">="),
                      ("大于等于", ">="), ("小于等于", "<="),
                      ("低于", "<"), ("小于", "<"), ("大于", ">"), ("高于", ">"), ("≤", "<="), ("≥", ">=")):
        event = event.replace(label, op)
    marginal = re.compile(r"p\(pci([<>]=?)(\d+(?:\.\d+)?)\)")
    bound = False
    for m in marginal.finditer(event):
        before, after = event[:m.start()], event[m.end():]
        left = before.rstrip("为是:=")
        right = after.lstrip("为是其")
        if left.endswith(("上界", "上限")) or before.endswith("<=") or right.startswith(("上界", "上限", "不是下界", ">=")):
            return False
        if (left.endswith(("下限", "下界")) or before.endswith(">=")
                or right.startswith(("下界", "下限", "<="))):
            if m[1] != "<" or float(m[2]) != expected[1]:
                return False
            bound = True
    if not bound:
        return False
    event = marginal.sub("", event)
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
    anchors = [(start, end, value) for start, end, value in claims
               if value in tiers or value == spec.get("previous_budget")
               or text[end:].lstrip().removeprefix("元").startswith(("档", "预算"))]
    if len(tiers) == 1:
        if not anchors and (spec.get("revision") or any(v >= 500000 and not _close(v, expected[1])
                                                        for _, _, v in claims)):
            return False
        # A trailing ceiling can qualify the whole row only if no other tier competes.
        if not anchors or {v for _, _, v in anchors} == set(tiers):
            anchors = [(0, 0, tiers[0])]
    seen = set()
    for i, (start, end, tier) in enumerate(anchors):
        if tier not in tiers:
            continue
        stop = anchors[i+1][0] if i+1 < len(anchors) else len(text)
        part = text[end:stop]
        if len(tiers) == 1 and len(anchors) > 1:
            # A revision row may also end with its budget. Never borrow an earlier row's spend.
            previous = anchors[i-1][1] if i else 0
            row_start = max(text.rfind(mark, previous, start) for mark in ";。\n")
            if row_start >= 0 or not i:
                part = text[row_start+1:stop]
        j = tiers.index(tier)*2
        count, spend = expected[j:j+2]
        counts = [v for _, stop, v in _quantities(part)
                  if part[stop:].lstrip().startswith(("段", "个施工段", "个路段", "个连续段"))]
        if not counts and not _labelled(part, "段数", count):
            continue  # Mentions in the delta or a later budget caveat are not plan rows.
        if any(n != count for n in counts) or not any(_close(v, spend) for _, _, v in _quantities(part)):
            return False
        seen.add(tier)
    if seen != set(tiers):
        return False
    if not spec.get("difference"):
        return True
    delta = expected[3]-expected[1]
    # Interpret the signed change as alternative minus baseline. An unsigned 差额 is a magnitude.
    found = False
    for i, _, v in claims:
        if not _close(abs(v), abs(delta)):
            continue
        prefix = re.split(r"[,;。\n]", text[:i])[-1]
        direction = -1 if re.search("减少|降低|节约|少支出|少花", prefix) else (
            1 if re.search("增加|多支出|上升|多花", prefix) else 0)
        if direction:
            subjects = [(a, b, x) for a, b, x in _quantities(prefix) if x in tiers]
            subject = subjects[0][2] if subjects else tiers[1]
            if len(subjects) == 2:
                link = prefix[subjects[0][1]:subjects[1][0]]
                if any(word in link for word in ("到", "至", "→", "->")):
                    subject = subjects[1][2]
            target = -delta if subject == tiers[0] else delta
            if not _close(direction*v, target):
                return False
        elif text[i] in "+-":
            if not _close(v, delta):
                return False
        elif not re.search("差|相减", prefix):
            continue
        found = True
    return found


def _footnote(text, quote):
    # The grade name in a quoted rule is not a verdict on the given PCI.
    grades = []
    for _, part in _groups(_clean(text.replace(quote, "")), r"(?<!\d)91\.8(?!\d)"):
        verdict = re.split(r"[。;\n]", part, 1)[0]
        grades.extend(re.findall(r"(?<!非)(?<!不是)(?<!不属)[优良中次差]", verdict.split("待审")[0].split("审核")[0][:16]))
    return bool(grades) and set(grades) == {"良"}


def claim_polarity(before, after=""):
    """Resolve only modifiers adjacent to a status or action, independently of other clauses."""
    before = before.rstrip()
    for modifier in ("正式", "明确", "已经", "已"):
        before = before.removesuffix(modifier).rstrip()
    if before.endswith(("是否", "可能", "也许", "不确定", "尚不清楚", "拟", "计划", "待", "能否")) or after.startswith(
            ("?", "吗", "待定", "尚不确定", "不确定")):
        return "uncertain"
    if before.endswith(("不是", "并非", "并未", "没有", "未", "不", "非", "不属", "不算", "不代表")):
        return "deny"
    return "affirm"


def _active_estimate(text, withdrawn):
    # Limit a revision to the previous version and its own prices. Other amounts stay active.
    active, ambiguous = [], False
    for clause in re.split(r"[;。\n]", text):
        old = re.search(r"上一版|上版|原版|旧版", clause)
        if old:
            end = old.end()
            for start, stop, value in _quantities(clause):
                if start < end:
                    continue
                connector = clause[end:start].strip(" (:、,和及元")
                if value not in withdrawn or connector not in ("", "总额", "合计", "超支", "超支额"):
                    break
                end = stop
            head = clause[:old.start()].rstrip()
            tail = clause[end:].lstrip(" 元),")
            action = head.removesuffix("撤回") if head.endswith("撤回") else None
            if action is None and "撤回" in tail:
                action, _, tail = tail.partition("撤回")
                if any(mark in action for mark in (",", "现", "新版", "本版")):
                    action = None
            if action is not None:
                polarity = claim_polarity(action, tail)
                if polarity == "affirm":
                    clause = head + tail
                elif polarity == "uncertain":
                    ambiguous = True
        active.append(clause)
    return ";".join(active), ambiguous


def numeric_findings(task, answer, expected, quote):
    spec = task.oracle
    source = spec["source"]
    text = _clean(answer)
    if source == "clause":
        if re.split(r"[、，。]", quote, 1)[0] in answer and quote not in answer:
            return ["verbatim_mismatch"]
        rules = re.findall(r"jtg\s*h\s*(\d+)", text)
        if set(rules) != {"30"} or re.search(r"(?:不是|非|不适用|不应采用|无需|是否|并未转引)\s*jtg\s*h30", text):
            return ["reference_mismatch"]
        return []
    if source == "footnote":
        for claim in re.finditer(r'(?:原文|逐字引用|原句)[为是：:\s]*[“"](.+?)[”"](?=[。；，,;\s]|$)', answer):
            if claim[1] not in quote:
                return ["verbatim_mismatch"]
        return [] if _footnote(answer, quote) else ["grade_mismatch"]
    if source == "copula":
        if not _joint_event(text, expected):
            return ["joint_event_mismatch"]
        expected = expected[2:]
    if source in {"regional_change", "regional_withdraw"}:
        return [] if _annual_change(text, expected) else ["year_or_delta_mismatch"]
    if source == "plan":
        return [] if _plan(text, spec, expected) else ["budget_or_spend_mismatch"]
    if source in {"regional_cost", "regional_gap"}:
        history = cost_chain(task.turns)
        total, gap = history[-1]
        withdrawn = {v for pair in history[:-1] for v in pair if v not in history[-1]}
        text, ambiguous = _active_estimate(text, withdrawn)
        if source == "regional_cost" and not _labelled(text, "总额|合计|总计|总费用|总估算|总支出", total):
            return ["total_mismatch"]
        if not _labelled(text, "超支|超出|超预算|缺口|超额", gap):
            return ["gap_mismatch"]
        if ambiguous:
            return ["ambiguous_withdrawal"]
        if any(v in withdrawn for _, _, v in _quantities(text)):
            return ["withdrawn_estimate"]
        return []
    if source.startswith("regional_") and source != "regional_structure":
        return []  # The cell verifier binds values to units and states.
    bindings = {
        "copula": ("联合风险|联合越限段|风险段", "概率|均值|平均值"),
        "annual": ("可预测|可预报", "没有联合|无联合|缺少联合|未给出联合|不含联合"),
        "decay": ("2026", "2030"),
        "triage": ("预防养护|预防性养护|预防候选", "修复审查|修复复核|修复性养护"),
        "voi": ("支出|花费|投入", "余额|结余|剩余", "目标值|目标函数"),
        "lcca": ("折现率|贴现率", "现值"),
    }
    if source in bindings:
        return [f"metric_mismatch:{i}" for i, (labels, value) in enumerate(zip(bindings[source], expected, strict=True))
                if not _labelled(text, labels, value)]
    return [f"missing_or_wrong:{v:g}" for v in expected if not any(_close(n, v) for _, _, n in _quantities(text))]


def valid_observation_count(text):
    """Collect counts in both orders, so a second, conflicting count cannot be hidden."""
    counts = re.findall(r"有效(?:观测)?(?:的)?(?:段数)?(?:为|共|是|:|=)?([一二两0-9]+)", text)
    counts += re.findall(r"共([一二两0-9]+)段有效观测", text)
    return bool(counts) and set(counts) <= {"1", "一"}


def _observation_states(part):
    # A negated statement about the other state is consistent, but is not a measurement.
    for match in re.finditer(r"(?:(?:实测|测得)(?:值)?\s*)?(?:为|等于)?\s*(缺测|未检测|未测|空白|零值?|\d+(?:\.\d+)?)", part):
        token = match[1]
        if token in ("缺测", "未测", "未检测", "空白"):
            state = "blank"
        elif "零" in token or float(token) == 0:
            state = "observed_zero"
        else:
            state = "other"
        yield state, claim_polarity(part[:match.start()], part[match.end():])


def regional_claims(text, cells):
    text = _clean(text)
    units = {unit.lower(): (metric.lower(), value, state) for (_, unit), (metric, value, state) in cells.items()}
    metric, = {m for m, _, _ in units.values()}
    if set(re.findall(r"pci|rqi|sri|rdi", text)) - {metric}:
        return False
    # A project-wide date range is not a claim about the year of a cell.
    text = re.sub(r"2024\s*[-–至]\s*2025", "", text)
    if re.search(r"(?<!\d)202[0-46-9](?!\d)", text):
        return False
    text = re.sub(r"art_[a-f0-9]+|2025\s*年?|\d+\s*(?:条|段|个)", "", text)
    seen = set()
    # A compact list of labels followed by a parallel list of observations.
    group = re.search(r"([abcd]0[1-6](?:、[abcd]0[1-6])+)[^;。()]*\(([\d./]+)\)", text)
    if group:
        labels = group[1].split("、")
        values = group[2].split("/")
        if len(labels) != len(values) or any(not re.fullmatch(r"\d+(?:\.\d+)?", v) for v in values):
            return False
        for label, observed in zip(labels, values, strict=True):
            if label in units and units[label][1] != float(observed):
                return False
            seen.add(label)
        text = text[:group.start()] + text[group.end():]
    for unit, part in _groups(text, r"[abcd]0[1-6]"):
        if unit not in units:
            continue
        _, value, state = units[unit]
        part = re.split(r"[;。\n]", part, 1)[0]
        counters = r"(observed_zero|blank)\s*=\s*(\d+)"
        if any(int(count) != int(label == state) for label, count in re.findall(counters, part)):
            return False
        part = re.sub(counters, "", part)
        if state in {"blank", "observed_zero"}:
            for claim, polarity in _observation_states(part):
                if polarity == "uncertain":
                    continue
                if (claim == state) != (polarity == "affirm"):
                    return False
                if claim == state:
                    seen.add(unit)
        elif (first := _first(part)) is not None:
            if first != value:
                return False
            seen.add(unit)
    return seen == units.keys()
