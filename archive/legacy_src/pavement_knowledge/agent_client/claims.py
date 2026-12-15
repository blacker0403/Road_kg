"""Render verifiable comparisons from typed values, never from rounded display text."""

import re
from collections import Counter
from decimal import Decimal

from .evidence import display_ratio, ratio, value_text
from .task_state import digest


def binding(table):
    return {k: table[k] for k in ("artifact_id", "view_id", "revision", "title", "plan")} | {
        "claim_id": table["claim"]["id"],
        "evidence_id": table["evidence"]["evidence_id"],
        "scope": table["scope"],
        "cutoff": table["cutoff"],
    }


# Only a predicate directly governed by a negator (or its coordinated continuation) is exempt.
NEGATION = re.compile(
    r"(?:(?:不含|不包含|不包括)(?:现场)?|不能|不可|不得|不应|无需|不等于|不等同于|并非|不是|尚未|还未|"
    r"没有|无权|禁止|严禁|不代表|不构成|切勿|勿|未|非|不)"
    r"(?:(?:(?:把|将)[^，。；！？、：:\n]{1,12})?(?:视为|视作|当作|看作|认作|算作|作为)\s*)?"
    r"\s*(?:已(?:正式)?(?:批准实施|派工|发布|下发|报送|审批通过|签认完成)\s*(?:或|及|和|与)\s*)?"
    r"(?:直接|已(?:正式)?)?\s*$"
)
QUANTITY = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[％%]|万元|元|㎡|公里|处|次|个|项|条|分|米|吨|年)")
JTG_CODE = r"(?i:JTG(?:\s*[/_-]?T)?\s*[A-Z]?\s*\d{2,4}(?:[.-]\d{1,2}(?!\d))?)"
JTG_YEAR = re.compile(JTG_CODE + r"\s*[-—–－]\s*(\d{4})(?!\d)")
STANDARD_ID = re.compile(JTG_YEAR.pattern + "|" + JTG_CODE + r"(?!\d)|(?i:SMA|OGFC)-\d{1,2}(?!\d)")
ROUTE = re.compile(
    r"路段[A-Z]|(?:广云|云罗|新博|新阳[东西]?|河惠莞)(?:\s*[GS]\d{1,5})?|(?<![A-Za-z])[GS]\d{1,5}(?!\d)"
)
APPROVAL = r"(?:获批|获准|通过审批|已生效|已立项)"
NUMBER = re.compile(r"\d+(?:\.\d+)?")
METADATA = re.compile(
    r"(?<![A-Za-z])(?:A[1-4]|[Eg][1-9]\d?)(?!\d)|(?<![A-Za-z0-9_])full_5(?![A-Za-z0-9_])"
)
ROUTE_RANGE = re.compile(r"路段[A-G]\s*[～~\-－至到]\s*(?:路段)?[A-G]")


def _has_affirmative(prose, pattern):
    # A greedy match in a negated clause must not consume a later affirmative one.
    for match in re.finditer(f"(?={pattern})", prose):
        before = prose[max(0, match.start() - 20) : match.start()]
        if not NEGATION.search(re.split(r"[，。；！？、：:\n]", before)[-1]):
            return True
    return False


def _numbers(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _numbers(item)
    elif isinstance(value, list):
        for item in value:
            yield from _numbers(item)
    elif type(value) in (int, float, Decimal):
        yield Decimal(str(value))
    elif isinstance(value, str):
        # Query display cells carry formatted counts, lengths and percentages.
        if re.fullmatch(r"\d+(?:\.\d+)?[％%]?", value):
            yield Decimal(value.rstrip("%％"))
        yield from map(int, JTG_YEAR.findall(value))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            yield int(value[:4])


def _missing_years(facts):
    return {int(year) for f in facts for year in f.get("缺预测年份", [])}


def _grounded_numbers(facts, tools):
    numbers = set(_numbers(facts))
    keys = {k for f in facts for k in f}
    for fact in facts:
        if "按路段" in fact:
            routes = fact["按路段"]
            numbers.add(len(routes))
            if fact["tool"] == "overview":
                totals = Counter()
                for row in routes.values():
                    totals.update({k: v for k, v in row.items() if type(v) is int})
                numbers.update(totals.values())
    cutoff_tools = {"overview", "inventory_check", "detail", "trace_source", "query"}
    plan_tools = {"annual", "daily", "rolling", "assemble_draft", "compare_schedule", "materials", "trial"}
    if tools & cutoff_tools or keys & {"cutoff", "fact_cutoff", "截止年", "数据截止", "检测年份"}:
        numbers.add(2025)
    if tools & plan_tools or keys & {"规划期", "缺预测年份", "计划年度", "plan_year", "year", "years"}:
        numbers.update(range(2027, 2032))
    return numbers - _missing_years(facts)


def _row_numbers(facts):
    rows = {}
    for fact in facts:
        if fact["tool"] == "overview":
            for name, values in fact.get("按路段", {}).items():
                rows.setdefault(name, []).append(set(_numbers(values)))
        elif fact["tool"] == "query":
            aliases = fact.get("行别名", [])
            for i, (name, *values) in enumerate(fact.get("各组_符合_可分析_占比_缺测", [])):
                numbers = set(_numbers(values))
                rows.setdefault(name, []).append(numbers)
                if i < len(aliases):
                    rows.setdefault(f"[{aliases[i]}]", []).append(numbers)
    return rows


def _unbound_numbers(prose, facts, tools, ws, prior_facts=None):
    # Document and mix designators, list markers and exact metadata counts are not measurements.
    prose = STANDARD_ID.sub(" ", prose)
    prose = re.sub(r"(?m)^[ \t]*(?:[（(]\d{1,2}[)）]|\d{1,2}(?:[、)）]|\.\s+))", "", prose)
    prose = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", prose)
    prose = re.sub(rf"(?<![\d.])(?:{len(facts)}\s*项回执|{len(tools)}\s*个工具)", "", prose)
    if "query" in tools:
        # _unbound_comparison has already verified the strict filter against the query.
        prose = re.sub(r"(?i)[a-z]+(?:_standard)?\s*(?:严格)?(?:小于|低于|<)\s*\d+(?:\.\d+)?", "", prose)
    selected = {f["核验列入"] for f in facts if f["tool"] == "annual" and "核验列入" in f}
    if selected and any(
        Decimal(value) not in selected
        for value in re.findall(r"核验列入\s*(?:为|共|了|[：:])?\s*(\d+(?:\.\d+)?)", prose)
    ):
        return True
    grounded = _grounded_numbers(facts, tools)
    rows = _row_numbers(facts)
    if prior_facts:
        prior_tools = {f["tool"] for f in prior_facts}
        grounded.update(_grounded_numbers(prior_facts, prior_tools))
        grounded.difference_update(_missing_years(facts))
        for name, previous in _row_numbers(prior_facts).items():
            rows.setdefault(name, []).extend(previous)
    if 2025 in grounded:
        prose = re.sub(r"(?<!\d)2025-12-31(?!\d)", " ", prose)
    check_rows = bool(rows or tools & {"query", "overview"})
    for sentence in re.split(r"[。；;！？\n]", prose):
        subject = None
        for clause in re.split(r"[,，]", sentence):
            names = set(ROUTE.findall(clause))
            if names and ws:
                # Resolve real names locally. Never merge ambiguous management sections.
                for name in names.copy():
                    matches = ws.scopes(name)
                    if matches and len(matches) == 1:
                        names.remove(name)
                        names.add(ws.aliases[matches[0]])
            labels = set(re.findall(r"\[g\d+\]", clause))
            if labels - rows.keys():
                return True
            if check_rows and names - rows.keys():
                return True
            if ROUTE_RANGE.search(clause) or re.search(r"全路网|全网|路网底册", clause):
                subject = None
            elif names or labels:
                subject = names | labels
            elif re.match(r"\s*(?:整体|合计|总计)", clause):
                subject = None
            values = METADATA.sub(" ", ROUTE.sub(" ", clause))
            numbers = set(map(Decimal, NUMBER.findall(values)))
            if not numbers <= grounded:
                return True
            if numbers and subject and check_rows:
                matched = [row for key in subject for row in rows[key]]
                if len(subject) == 1:
                    if not any(numbers <= row for row in matched):
                        return True
                elif not numbers <= set().union(*matched):
                    return True
    return False


def _unbound_comparison(prose, facts):
    prose = re.sub(
        r"(?<!相对)(?<!明显)(?<!显著)(?:存在|仍有|还有|含有|包含|普遍|缺测|缺失|缺口|漏测)较[多少](?![^，,。；;！？\n]{0,4}[比于])",
        " ", prose,
    )
    if re.search(
        r"(?:更|最|偏|较|略|远|相对|明显|显著|还|反而)[高低多少大小]|多于|少于|超过|并列|"
        r"领先|居首|占优|位居|位列|名列|排[名第]|第[一二三四五六七八九十1-9]+名|[≥≤]|"
        r"(?<![占对类正反等配])比(?!例|率|重|值)[^，,。；;！？\n]{1,24}[多少高低]|先施工|优先实施",
        prose,
    ):
        return True
    filters = {
        (q["metric"].removesuffix("_standard"), Decimal(str(q["lt"])))
        for fact in facts or []
        if fact["tool"] == "query" and (q := fact.get("查询")) and q.get("metric") and q.get("lt") is not None
    }
    for match in re.finditer(r"高于|低于|大于|小于|(?<!不)等于|[<>]", prose):
        metric = re.search(
            r"(?<![a-z_])([a-z]+)(?:_standard)?(?:\s*(?:标准分|标准值|标准|指标值?|得分|指数|值))?\s*(?:严格)?$",
            prose[: match.start()], re.I,
        )
        value = re.match(r"\s*(\d+(?:\.\d+)?)", prose[match.end() :])
        if not (
            match[0] in ("低于", "小于", "<")
            and metric
            and value
            and (metric[1].lower(), Decimal(value[1])) in filters
        ):
            return True
    return False


def unsupported(text, tools, facts=None, *, ws=None, prior_facts=None):
    prose = re.sub(r"\[E\d+\]", "", text)
    if "trial" in tools and _has_affirmative(
        prose, rf"(?:真实|实际|批复|核定|已列入|已开工|已批准|{APPROVAL})"
    ):
        return "hypothesis_only"
    if _has_affirmative(
        prose,
        rf"(?:批准实施|已签认|应立即施工|确定最优|必然延长|已消除隐患|已排除风险|实际结算为|确认病因|已核准工程量|{APPROVAL})",
    ):
        return "unsupported_engineering_conclusion"
    if "standards" in tools and _has_affirmative(
        prose,
        rf"(?:条文|规范|标准|条款|{JTG_YEAR.pattern}|{JTG_CODE}).{{0,24}}"
        r"(?:明确|规定|要求|强制|必须|阈值|判定|允许|禁止|翻修|采用|实施)",
    ):
        return "index_only"
    if "rolling" in tools:
        if _has_affirmative(prose, r"(?:实测|已检测|现场证实|因果|实际收益|养护使)"):
            return "forecast_only"
        for year in _missing_years(facts or []):
            # The missing year is valid only as a gap, never as evidence of forecast coverage.
            gap = (
                rf"{year}\s*年?\s*(?:尚未|还未|未|暂无|没有|无|缺少|缺失|缺)(?:完整)?预测|"
                rf"(?:缺预测年份|缺少预测的年份|无预测年份)(?:为|是|[：:])?\s*{year}\s*年?"
            )
            if any(
                str(year) in sentence
                and _has_affirmative(re.sub(gap, "预测缺口", sentence), r"(?:已有|完整预测|预测覆盖|已预测)")
                for sentence in re.split(r"[。；;！？\n]", prose)
            ):
                return "forecast_only"
            prose = re.sub(gap, "预测缺口", prose)
    if "query" in tools and _unbound_comparison(prose, facts):
        return "unbound_comparison"
    if tools and facts is None and QUANTITY.search(prose):
        return "unbound_quantity"
    if tools and facts is not None and _unbound_numbers(prose, facts, tools, ws, prior_facts):
        return "unbound_quantity"
    if not tools:
        for clause in re.split(r"[。；;！？\n]", prose):
            clause = re.sub(r"(?:^|(?<=[，,]))\s*(?:如需|若需|如果需|如要|若要|如针对|若针对)[^，,]*", "", clause)
            if (
                re.search(r"路段[A-Z]", clause)
                or _has_affirmative(clause, rf"(?:{ROUTE.pattern}).{{0,24}}(?:\d|有|已|共|达标|发现|显示|存在|确认|实测)")
                or _has_affirmative(
                    clause,
                    r"(?:本项目|全路网|本路段|本工作区|当前底册|本次检测|本系统|现场|实测|规范原文)[^。；！？\n]{0,18}"
                    r"(?:存在|已|有|合计|共|规定|要求|达标|不达标|发现|显示|确认|处于|属于|含有|包含)",
                )
            ):
                return "missing_local_evidence"
    return None


def compare(proposal, tables):
    record = {"proposal": proposal.model_dump(), "verified": False}
    index = int(proposal.source[1:]) - 1
    if index >= len(tables) or tables[index]["tool"] != "query" or proposal.left == proposal.right:
        return {**record, "error": "unknown_reference"}
    table = tables[index]
    try:
        a, b = (table["rows"][int(k[1:]) - 1] for k in (proposal.left, proposal.right))
        l, r = a["metrics"], b["metrics"]
    except (IndexError, KeyError):
        return {**record, "error": "unknown_row"}
    is_length = proposal.measure.startswith("matched_length")
    is_ratio = proposal.measure.endswith("_share")
    if (
        l["measure"] != r["measure"]
        or (l["measure"] != "units") != is_length
        or any(m["denominator_policy"] != proposal.denominator for m in (l, r))
    ):
        return {**record, "error": "incompatible_measure"}
    x, y = (ratio(m) if is_ratio else m["numerator"] for m in (l, r))
    if x is None or y is None:
        return {**record, "error": "insufficient_coverage"}
    actual = "gt" if x > y else "lt" if x < y else "eq"
    relationship = {"gt": "高于", "lt": "低于", "eq": "等于"}[actual]
    label = "占比" if is_ratio else "命中长度" if is_length else "命中数"

    def display(m):
        return display_ratio(m) if is_ratio else value_text(m["numerator"], m["measure"]) + m["unit"]

    text = f"{a['cells'][0]}的{label}为 {display(l)}，{relationship}{b['cells'][0]}的 {display(r)}。"
    record.update(
        actual=actual,
        verified=actual == proposal.relation,
        text=text,
        support=[a.get("claim_id"), b.get("claim_id")],
        evidence_id=l.get("evidence_id"),
    )
    record["claim_id"] = digest(record)
    if actual != proposal.relation:
        record["error"] = "reversed_relation"
    return record


def extreme(table, share):
    rows = table["rows"]
    if not table["population"]["complete"] or len(rows) != table["population"]["groups"]:
        return "仅有局部表，无法核对全范围排名"
    pairs = [(ratio(r["metrics"]) if share else r["metrics"]["numerator"], r) for r in rows]
    if not pairs or any(x is None for x, _ in pairs):
        return "存在不可计算的分组，暂不排列全范围名次"
    largest = max(x for x, _ in pairs)
    leaders = [r for x, r in pairs if x == largest]
    names = "、".join(r["cells"][0] for r in leaders)
    m = leaders[0]["metrics"]
    if share:
        desc = (
            f"占比最高的是{names}（{value_text(m['numerator'], m['measure'])} / {value_text(m['denominator'], m['measure'])}，{display_ratio(m)}）"
            if len(leaders) == 1
            else f"{names}占比并列最高（{display_ratio(m)}）"
        )
    else:
        label = "命中数最多" if m["measure"] == "units" else "命中区间最长"
        desc = (
            f"{label}的是{names}（{value_text(m['numerator'], m['measure'])} {m['unit']}）"
            if len(leaders) == 1
            else f"{names}并列第一（{value_text(m['numerator'], m['measure'])} {m['unit']}）"
        )
    return desc


def brief(table):
    if table.get("professional") or table.get("batch"):
        return table["answer"]
    if table.get("scenario_id"):
        return "假设试排，未发布。" + table["answer"]
    if table["tool"] == "query" and "population" in table:
        pop = table["population"]
        scope = pop["scope_label"]
        denominator = pop["denominator"] + (
            {"lane_km": "的车道区间并集长度", "direction_km": "的方向区间并集长度"}.get(pop["measure"], "")
        )
        if len(table["rows"]) == 1:
            row = table["rows"][0]
            return describe_row(table, row, 1)
        return (
            f"{scope}内有 {pop['matched_groups']} 组命中，共 {pop['matched_units']:,} 个单元，"
            f"{extreme(table, False)}，{extreme(table, True)}。"
            f"占比分母取各组{denominator}，统计结果不能直接确定施工先后。"
        )
    return (
        table["answer"].rstrip("。")
        + "。"
        + (table.get("evidence", {}).get("limit") or table["note"] or "请核对原始依据").rstrip("。")
        + "。"
    )


def describe_row(table, row, ordinal):
    label, hit, total, share, missing = row["cells"]
    m = row.get("metrics")
    order = "占比" if table["operation"]["sort"] == "ratio" else "数量"
    head = f"按{order}排序的第 {ordinal} 行是{label}。"
    if m and m["measure"] != "units":
        head = f"按{('占比' if order == '占比' else '长度')}排序的第 {ordinal} 行是{label}。"
        body = (
            f"命中与分母分别为 {hit} / {total} {m['unit']}，占比{share}，共命中 {m['matched_units']} 个单元"
        )
    else:
        body = f"符合条件的单元有 {int(hit):,} 个，分母为 {int(total):,} 个单元，占比 {share}，指标缺测 {missing} 个"
    matches = m["matched_units"] if m else int(hit)
    count = len(row.get("examples", []))
    if count < matches:
        body += f"，其中只展示 {count} 个样本供追溯"
    return head + body + "。"
