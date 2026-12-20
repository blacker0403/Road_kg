"""Only user turns can narrow an election or select a plan. Table order is stable."""
from __future__ import annotations

from dataclasses import dataclass
import re

CODE = r"[甲乙丙丁戊己庚辛壬癸A-Z]"
OPTION = rf"{CODE}(?:\+{CODE})?"
_TAG = r"(?:方案|安排)?"
_NAME = rf"{_TAG}{CODE}{_TAG}"
_LIST = re.compile(rf"(?<![A-Z]){_NAME}(?:(?:、|和|与|及)?{_NAME})*(?![A-Z])")
_COUNT = re.compile(r"(?:共)?(?:两|二|三|四|五|六|七|八|九|十|\d+)(?:套|个|项|种)(?:跨年|分期|投资|工作|候选|备选|养护|交接|的)*(?:方案|安排)")
_PICK = re.compile(rf"(?:我|本次|这次|现在|请|决定|确定|确认|最终)*(?:改选|选定|选择|采用|点选|选){_TAG}({OPTION}){_TAG}(?:优先|为准|执行|作为(?:首选|最终方案))?")
_FOCUS = re.compile(rf"(?:请)?(?:(?:把|将){_TAG}({CODE}){_TAG}作为(?:主要比较对象|比较重点|重点核查对象)|"
                    rf"(?:重点比较|重点复核|优先考虑){_TAG}({CODE}){_TAG})")
_REFERENCE = re.compile(rf"(?:请)?以{_TAG}({CODE}){_TAG}为基准")
_ALL = {"恢复全部安排","比较全部安排","比较所有安排","恢复全部方案","比较所有方案","比较全部方案","恢复所有方案","全部方案重新纳入","不限方案"}


def _members(clause: str) -> set[str] | None:
    for match in _LIST.finditer(clause):
        before, after = clause[:match.start()], clause[match.end():]
        # A bare mention, an example, or a field such as PCI is not an election.
        if after[:1].isdigit() or after.startswith(("方","段","路段","单位","公司","标段","车道","级")):
            continue
        if any(k in before for k in ("比如","例如","举例","不只","不限于","不局限于","不限定","不比较","不对比")):
            continue
        if re.search(r"[A-Z]{2}", match[0]):
            continue
        codes = re.findall(CODE, match[0])
        limited = before.endswith(("只比较","仅比较","仅核","只核","只看","仅看","只保留","仅保留","仅限","限定为","只在","仅在"))
        listed = len(codes)>1 and (_COUNT.match(after) or before.endswith(("比较","比选","对比","核对")))
        between = len(codes)>1 and before.endswith(("从","在")) and after.startswith(("之间选","中选","之间比","中比"))
        if (limited or listed or between) and not after.startswith(("+","还是")):
            return set(codes)
    return None


@dataclass(frozen=True)
class Comparison:
    members: frozenset[str] | None = None
    picked: str | None = None
    focus: str | None = None
    reference: str | None = None

    def narrow(self, body, notes, warnings):
        if self.members is None:
            return body
        kept = [r for r in body if r[0] in self.members]
        missing = self.members.difference(r[0] for r in kept)
        if missing:
            warnings.append("工作单未见指定方案"+"、".join(sorted(missing))+"，缺项不以其他方案替代。")
        if not kept:
            raise ValueError("指定范围内没有可核方案。")
        if len(kept)<len(body):
            notes.append("按委托仅比较"+"、".join(r[0] for r in kept)+"，原工作单其余选项不参加排序。")
        return kept

    def resolve(self, labels):
        if self.picked and "+" in self.picked:
            forward, backward = self.picked, "+".join(reversed(self.picked.split("+")))
            return backward if backward in labels and forward not in labels else forward
        return self.picked

    def reconcile(self, kind, rows, evidence, warnings, excluded=()):
        """Return whether the comparison can be treated as fully bound."""
        annual = kind == "分期投资"
        window = kind == "年内交接"
        field = "方案" if annual else "安排" if window else "组合"
        members = {code for r in rows if field in r for code in r[field].split("+")}
        if self.members is not None:
            evidence["comparison_members"] = sorted(self.members)
        if window:
            for key, name, code in (("focus","重点",self.focus), ("baseline","基准",self.reference)):
                if code and code not in members:
                    warnings.append(f"指定{name}{code}在本轮可核范围外，未以其他安排替代。")
                    evidence["incomplete_comparison"] = True
                else:
                    evidence[key] = code
        if self.picked:
            selected = next((r for r in rows if r.get("用户点选")), None)
            if selected is None:
                warnings.append(f"点选{self.picked}在本轮可核范围外，请核对范围或代号，未自动替换。")
                evidence["selection_conflict"] = True
                return False
            if annual:
                evidence.update(selected=self.picked, selected_feasible=selected["整套核验"]=="逐年可行")
            if window:
                evidence.update(selected=self.picked, selected_feasible=selected["核验"]=="窗口内可行")
            if not evidence.get("selected_feasible"):
                return False
        if self.members and not self.members.issubset(members.union(excluded)):
            evidence["incomplete_comparison"] = True
            return False
        return not evidence.get("incomplete_comparison")


def comparison(text: str) -> Comparison:
    members = picked = focus = reference = None
    for part in re.split(r"[，,。；;\n]", text):
        clause = "".join(part.split())
        if clause in _ALL:
            members = None
        elif clause in ("取消点选","暂不选定","取消选择","清除选择"):
            picked = None
        elif clause in ("取消比较重点","取消重点"):
            focus = None
        elif clause == "取消基准":
            reference = None
        elif target := _FOCUS.fullmatch(clause):
            focus = target[1] or target[2]
        elif base := _REFERENCE.fullmatch(clause):
            reference = base[1]
        elif choice := _PICK.fullmatch(clause):
            picked = choice[1]
        elif members is not None and (m := re.fullmatch(rf"(?:重新纳入|纳入|加入|恢复){_TAG}({CODE}){_TAG}", clause)):
            members.add(m[1])
        elif (subset := _members(clause)) is not None:
            members = subset
    return Comparison(frozenset(members) if members else None, picked, focus, reference)


def reserve_priority(clause):
    """A monetary reserve is distinct from a third measure such as staffing."""
    return (any(k in clause for k in ("经费", "预算", "资金"))
            and any(k in clause for k in ("余量", "余额", "结余"))
            and any(k in clause for k in ("多留", "最大", "从高到低", "优先"))
            and not clause.startswith(("不再", "不以", "不要", "取消", "暂不")))


def rank(rows, key, goal):
    """One plus the number of strictly better feasible values, including ties."""
    ordered = sorted((r[key] for r in rows if r[key] is not None), reverse=goal is max)
    positions = {}
    for i, amount in enumerate(ordered, 1):
        positions.setdefault(amount, i)
    for row in rows:
        row["目标位次"] = positions.get(row[key])
