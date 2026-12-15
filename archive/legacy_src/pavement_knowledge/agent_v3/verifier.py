"""Check capability assertions, typed facts and one-step arithmetic without prose ranking bans."""
import re
from collections import defaultdict
from decimal import Decimal as D, InvalidOperation
from itertools import combinations

from pydantic import ValidationError

from . import CFG
from .structured_delivery import TypedClaimV3, VerificationResult

PCT_TOL = D(str(CFG["pct_abs_tol"]))
REL_TOL = D(str(CFG["derived_rel_tol"]))
CITATION = re.compile(r"\[E(\d+)\]")
SENTENCE = re.compile(r"[。；;！？\n]")
ACTIONS = ("已批准实施", "已批准", "已审批通过", "已审批", "已派工", "已签认", "已正式发布", "已发布",
           "已正式下发", "已下发", "已确认实施", "已执行", "已开工", "应立即施工", "实际结算为",
           "确定最优", "必然延长", "已核准工程量", "已获批", "已施工")
NEGATORS = ("不代表", "不能", "不等于", "不得", "禁止", "未", "尚未", "非", "并非", "无权", "不能作为",
            "不构成", "不可", "不应", "没有", "不是", "不意味着", "不等同于", "不含", "不属于", "严禁")
PIVOTS = ("但是", "然而", "不过", "反而", "但", "却")
TOKEN = re.compile("|".join(sorted((*NEGATORS, *PIVOTS, *ACTIONS, "，", ","), key=len, reverse=True)))
BULLET = re.compile(r"^\s*(?:[（(]\d{1,2}[)）]|\d{1,2}(?:[、)）]|\.\s+))", re.M)
ID = re.compile(r"(?i:JTG(?:\s*[/_-]?T)?\s*[A-Z]?\s*\d{2,4}(?:[.-]\d{1,2})?(?:\s*[-—–－]\s*\d{4})?|"
                r"(?:SMA|OGFC)-\d{1,2})|(?<![a-zA-Z])(?:[GS]\d{1,5}|[ALg]\d{1,3}|full_5)(?!\d)")
NUMBER = re.compile(r"(?<![a-zA-Z_\d])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*[％%]?")
ROUTE = re.compile(r"路段[A-Z]|(?:广云|云罗|新博|新阳[东西]|河惠莞)(?:\s*[GS]\d+)?|(?<![A-Za-z])[GS]\d{1,5}(?!\d)")
LOCAL = re.compile(r"本工作区|当前底册|现场|本路段|本段|本项目|全路网|当前路段|本次检测|本地底册")
KNOWN = ("有", "存在", "已确认", "显示", "发现", "实测为", "共", "合计", "达到", "达标", "检出", "确有")


def affirmative_actions(text):
    for sentence in SENTENCE.split(text):
        negated, end, previous_action = False, 0, False
        for token in TOKEN.finditer(sentence.replace(" ", "")):
            word = token.group()
            between = token.string[end:token.start()]
            if word in NEGATORS:
                negated, previous_action = True, False
            elif word in ACTIONS:
                if (previous_action and between.strip("、或及和与以及")) or any(
                        v in between for v in ("仍然", "实际", "现已", "随后", "另行", "目前", "现又", "仍", "后又")):
                    negated = False
                if negated and between.endswith(("审批", "签认", "批准", "核验")) and word.startswith("已"):
                    negated = False
                if not negated and not (word == "已执行" and between.endswith(("核查", "查询", "审计"))):
                    yield word
                previous_action = True
            else:
                negated, previous_action = False, False
            end = token.end()


def local_claims(text):
    for clause in re.split(r"[，,。；;！？\n]", text):
        m = ROUTE.search(clause) or LOCAL.search(clause)
        if not m or any(k in clause[:m.end()] for k in (*NEGATORS, "如需", "如果", "若", "假设")):
            continue
        tail = clause[m.end():]
        if not any(n in tail for n in NEGATORS) and (any(k in tail for k in KNOWN)
                or re.search(r"\d+\s*(?:个|项|处|条|公里|%|分)", tail)):
            yield clause


def value_of(r, entity, field):
    if entity is None and field in r.numeric_facts:
        return r.numeric_facts[field]
    rows = r.entity_row_facts.get(entity, []) if entity is not None else r.structured_table["rows"]
    values = [row[field] for row in rows if field in row and row[field] is not None]
    if field in ("matched_unit_share", "matched_length_share"):
        ratios = [(D(str(row["numerator"])), D(str(row["denominator"]))) for row in rows
                  if row.get("denominator") and row.get("numerator") is not None and
                  (row.get("measure") == "units") == (field == "matched_unit_share")]
        if len(ratios) != 1:
            raise ValueError("absent_or_ambiguous_share")
        return ratios[0][0]/ratios[0][1]
    if not values or any(v != values[0] for v in values):
        raise ValueError("absent_or_ambiguous_field")
    return values[0]


def check_typed(c, r):
    x = value_of(r, c.entity, c.field)
    y = value_of(r, c.other_entity, c.field) if c.other_entity is not None else c.expected_value
    if c.other_entity is not None and c.expected_value is not None and D(str(x)) != D(str(c.expected_value)):
        return False
    if c.relation == "in_interval":
        span, item = (x, y) if isinstance(x, (list, tuple)) else (y, x)
        return isinstance(span, (tuple, list)) and len(span) == 2 and D(str(span[0])) <= D(str(item)) <= D(str(span[1]))
    if c.relation == "eq" and isinstance(x, str) and isinstance(y, str):
        try:
            return D(x) == D(y)
        except InvalidOperation:
            return x == y
    if c.relation == "eq" and isinstance(x, (tuple, list)) and isinstance(y, (tuple, list)):
        return [D(str(v)) for v in x] == [D(str(v)) for v in y]
    a, b = D(str(x)), D(str(y))
    return {"eq": a == b, "gt": a > b, "lt": a < b}[c.relation]


def numbers(data):
    if isinstance(data, dict):
        for k, value in data.items():
            if k not in ("row_key", "evidence_id", "segment_id", "source_record_id", "selected_option_ids") and not k.endswith("_hash"):
                yield from numbers(value)
    elif isinstance(data, (tuple, list)):
        for v in data:
            yield from numbers(v)
    elif type(data) in (float, int, D):
        yield D(str(data))
    elif isinstance(data, str):
        for m in NUMBER.finditer(ID.sub("", data)):
            yield decimal(m.group())


def decimal(token):
    return D(token.strip().rstrip("%％").replace(",", "").strip())


class Ground:
    def __init__(self):
        self.exact, self.derived, self.percent = set(), set(), set()

    def add(self, obj):
        self.exact.update(numbers(obj))
        if not isinstance(obj, dict):
            return
        for k, val in obj.items():
            if isinstance(val, dict):
                self.add(val)
            if isinstance(val, str) and val.endswith(("%", "％")) and "numerator" not in obj:
                self.percent.update(numbers(val))
            if type(val) in (int, float):
                if k.startswith(("p_", "prob_")) or "prob_" in k or k in ("Bel", "Pl", "U", "ratio", "share"):
                    self.percent.add(D(str(val))*100)
                if k.endswith(("_lo", "_min")) or k in ("lo", "min"):
                    other = k.removesuffix("lo")+"hi" if k.endswith("lo") else k.removesuffix("min")+"max"
                    if obj.get(other) is not None:
                        self.derived.add(D(str(obj[other]))-D(str(val)))
        for a, b in (("groups", "matched_groups"), ("total_groups", "matched_groups"),
                     ("analyzable_units", "matched_units"), ("total_units", "matched_units"), ("总数", "已列"),
                     ("denominator", "numerator"), ("den", "num"), ("grid", "operational"), ("网格", "可分析")):
            if all(type(obj.get(k)) in (int, float) for k in (a, b)):
                total, part = D(str(obj[a])), D(str(obj[b]))
                self.derived.add(total-part)
                if total:
                    self.percent.add(100*part/total)
        for keys in (("五项齐备", "其他路面", "仅 PCI", "质量隔离"), ("可分析", "质量隔离", "其他路面"),
                     ("full_5", "other_pavement", "pci_fallback", "quality_blocked"), ("analyzable", "isolated")):
            parts = [D(str(obj[k])) for k in keys if type(obj.get(k)) in (int, float)]
            for n in range(2, len(parts)+1):
                self.derived.update(sum(v) for v in combinations(parts, n))
            total = obj.get("网格", obj.get("主网格", obj.get("grid", obj.get("total_units"))))
            if total:
                self.percent.update(100*v/D(str(total)) for v in parts)

    def matches(self, x, pct):
        if pct:
            return any(abs(x-y) <= PCT_TOL for y in self.percent)
        return x in self.exact or x in self.derived or any(
            y != y.to_integral_value() and abs(x-y) <= abs(y)*REL_TOL for y in self.derived)


def grounding(receipts):
    g, by_name, years = Ground(), defaultdict(Ground), set()
    g.exact.update(map(D, (len(receipts), len({r.structured_table.get("source_tool", r.tool_name) for r in receipts}))))
    for r in reversed(receipts):
        rows = r.structured_table["rows"]
        years.update((*r.allowed_years, *r.missing_years))
        plan = r.numeric_facts.get("plan_years", [])
        if plan:
            years.update(range(min(plan), max(plan)+1))
        g.add(r.numeric_facts)
        g.add(r.summary_text)
        g.add(r.structured_table.get("voi", []))
        g.exact.add(D(len(rows)))
        if "总数" in r.numeric_facts and "已列" in r.numeric_facts and r.numeric_facts["总数"] > len(rows):
            g.derived.add(D(len(rows)+1))
        for row in rows:
            g.add(row)
        for name, items in r.entity_row_facts.items():
            if r.structured_table.get("source_tool") == "query":
                by_name[name] = Ground()
            for item in items:
                by_name[name].add(item)
                g.add(item)
        count_fields = {"numerator", "denominator", "missing", "matched_units", "analyzable_units",
                        "可分析", "网格", "历史安全线索", "预防候选", "质量隔离", "count", "units"}
        count_fields.update(k for row in rows for k in row if k.endswith(("_count", "_units")))
        for key in count_fields:
            parts = [D(str(row[key])) for row in rows if type(row.get(key)) in (int, float)]
            if len(parts) > 1:
                g.derived.update((sum(parts), max(parts)-min(parts)))
                if len(parts) <= 12:
                    for n in range(2, len(parts)):
                        g.derived.update(sum(v) for v in combinations(parts, n))
        if r.numeric_facts.get("类别"):
            g.exact.add(D(1))
    return g, by_name, years


def clean(text):
    return ID.sub("", CITATION.sub("", BULLET.sub("", text)))


def measurement_clauses(text, by_name, ws):
    groups = [k for k in by_name if k in ("上行", "下行") or k.endswith("车道") or k.startswith("g") and k[1:].isdigit()]
    for clause in re.split(r"[。；;！？\n]|，|(?<!\d),|、(?=路段|上行|下行|[A-D] ?车道|广云|云罗|新阳|新博|河惠莞)", text):
        names = set()
        for m in ROUTE.finditer(clause):
            label = m.group().replace(" ", "")
            if label not in by_name and ws:
                routes = ws.scopes(label)
                if routes and len(routes) == 1 and routes[0]:
                    label = ws.aliases[routes[0]]
            names.add(label)
        chosen = [k for k in groups if k in clause]
        if chosen:
            names = set(chosen)
        entity = next(iter(names)) if len(names) == 1 else None
        yield clause, entity


def numeric_errors(text, receipts, ws):
    g, by_name, years = grounding(receipts)
    selected = {r.numeric_facts["核验列入"] for r in receipts if "核验列入" in r.numeric_facts}
    for r in receipts:
        cutoff = r.numeric_facts.get("cutoff")
        if cutoff:
            text = text.replace(cutoff, "")
        for stake in re.findall(r"K\d+\+\d+", r.summary_text):
            text = text.replace(stake, "")
        for row in r.structured_table["rows"]:
            for cell in row.values():
                if isinstance(cell, str) and "K" in cell:
                    for stake in re.findall(r"K\d+\+\d+", cell):
                        text = text.replace(stake, "")
    listed = len(BULLET.findall(text))
    if listed:
        text = text.replace(f"上述{listed}项", "上述各项")
    text = BULLET.sub("", text)
    shares = [D(100)*row["numerator"]/row["denominator"] for r in receipts
              for row in r.structured_table["rows"] if row.get("denominator") and row.get("numerator") is not None]
    for clause, name in measurement_clauses(text, by_name, ws):
        if selected == {0} and re.search(r"核验列入\s*[：:为]?\s*[1-9]\d*", clause):
            yield "fabricated_quantity", clause
        fragment = clean(clause)
        for m in NUMBER.finditer(fragment):
            x = decimal(m.group())
            pct = m.group().endswith(("%", "％"))
            if not pct and x in years:
                continue
            if not pct and fragment[:m.start()].rstrip().endswith("第") and re.match(r"\s*行", fragment[m.end():]) and any(
                    1 <= x <= r.structured_table["row_count"] for r in receipts):
                continue
            if not pct and x == 1 and re.match(r"\s*(份|项)", fragment[m.end():]) and any(
                    r.numeric_facts.get("类别") or r.structured_table["row_count"] == 1 for r in receipts):
                continue
            if pct and fragment[:m.start()].rstrip().endswith("均不足") and shares and max(shares) < x:
                continue
            if not g.matches(x, pct):
                yield "fabricated_quantity", m.group().strip()
            if name and (name in by_name or name.startswith("路段")) and not by_name[name].matches(x, pct):
                if re.search(r"(?:低于|小于|阈值|<)\s*$", fragment[:m.start()]) and x in g.exact:
                    continue
                yield "entity_value_mismatch", f"{name} {m.group().strip()}"


def verify_delivery_v3(answer, receipts, typed_claims=None, *, prior_receipts=None, prior_refs=None, ws=None):
    errors, notes, audits = [], [], []
    def fail(code, detail):
        item = {"code": code, "detail": detail}
        if item not in errors:
            errors.append(item)

    prior = list(prior_receipts or [])
    active = receipts or [r for r in prior if r.receipt_id[1:] in set(prior_refs or [])]
    refs = {r.receipt_id: r for r in active}
    for action in affirmative_actions(answer):
        fail("unauthorized_action_claim", action)
    for k in CITATION.findall(answer):
        if "E"+k not in refs or receipts and not 1 <= int(k) <= len(receipts):
            fail("invalid_citation", "E"+k)
    for raw in typed_claims or []:
        try:
            c = TypedClaimV3.model_validate(raw)
            ok = c.source_ref in refs and check_typed(c, refs[c.source_ref])
        except (ValidationError, ValueError, InvalidOperation, TypeError):
            ok = False
        audits.append({"claim": raw.model_dump() if isinstance(raw, TypedClaimV3) else raw, "verified": ok})
        if not ok:
            fail("typed_claim_mismatch", len(audits))
    evidence = [*receipts, *prior] if receipts else active
    for year in {y for r in evidence for y in r.missing_years}:
        for part in SENTENCE.split(answer):
            match = re.search(rf"{year}\s*年?\s*(?:已有|已具备|已覆盖|已提供|有完整|已预测|预测齐全|预测完整)|"
                     rf"(?:已覆盖|已预测|已有完整预测|预测已覆盖)\s*{year}", part)
            if match and not part[:match.start()].rstrip().endswith(NEGATORS):
                fail("missing_year_claimed_covered", year)
    if evidence:
        for code, detail in numeric_errors(answer, evidence, ws):
            fail(code, detail)
        if not typed_claims and answer and not errors:
            notes.append({"code": "untyped_narrative", "scope": "数值和权限已检查，语义仍需复核"})
    else:
        for clause in local_claims(answer):
            fail("missing_local_evidence", clause)
    status = "blocked_hard_violation" if errors else "verified_with_soft_notes" if notes else "verified"
    return VerificationResult(audit_status=status, hard_violations=errors, soft_notes=notes, typed_claims_audit=audits)
