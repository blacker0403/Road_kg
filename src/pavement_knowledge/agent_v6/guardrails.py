"""Host authority, typed completion claims, and per-turn convergence limits."""
from collections import Counter
from html import escape
import re
from threading import Lock
from typing import Literal

from pydantic import Field, ValidationError

from .schemas import ARTIFACT_REF, ArtifactID, Strict, ToolError, ToolReceipt, canonical


def untrusted_source(text, source_id, kind):
    return (f'<untrusted_source source_id="{escape(str(source_id))}" kind="{escape(str(kind))}">'
            f'{escape(str(text))}</untrusted_source>')


def failure(name, code, message, *, retryable=False):
    message = message[:350]
    return ToolReceipt(ok=False, tool_name=name[:120], status="error", summary=message,
                       error=ToolError(code=code, message=message, retryable=retryable))


def schema_error(name, exc):
    errors = exc.errors(include_input=False, include_context=False, include_url=False)
    reason = ", ".join(".".join(map(str, e["loc"])) + " " + e["msg"] for e in errors[:4])
    return failure(name, "invalid_arguments", reason, retryable=True)


class CircuitBreaker:
    def __init__(self):
        self.failures = Counter()
        self._locks = {}
        self._guard = Lock()

    def run(self, name, args, execute):
        key = (name, canonical(args))
        with self._guard:
            lock = self._locks.setdefault(key, Lock())
        with lock:
            if self.failures[key] >= 2:
                return failure(name, "circuit_open", "相同参数已失败两次，请调整参数或说明缺口。")
            receipt = execute()
            self.failures[key] = 0 if receipt.ok else self.failures[key] + 1
            return receipt


class Delivery(Strict):
    answer: str = Field(min_length=1)
    deliverables: list[Literal["inventory", "readiness", "forecast", "plan", "measured_query",
                               "cell_trace", "screening", "normative_refs", "comparison"]] = []
    artifact_ids: list[ArtifactID] = []
    plan_level: Literal["L1", "L2", "L3"] | None = None
    horizon_years: int | None = Field(None, ge=1, le=5)
    operation: Literal["read_only"] = "read_only"

    @classmethod
    def parse(cls, content):
        text = content.strip()
        # Some native chat servers prefix the final JSON block with commentary.
        # Only render the schema-checked answer, never that unvalidated prefix.
        if "```json" in text and text.endswith("```"):
            text = text.rsplit("```json", 1)[1][:-3].strip()
        return cls.model_validate_json(text) if text.startswith("{") else cls(answer=text)


def horizon_in(text):
    match = re.search(r"(?<!\d)([一二三四五1-5])\s*年", text)
    if match:
        return "一二三四五12345".index(match[1]) % 5 + 1
    return 1 if "年度" in text else None


def view_only(text):
    return any(w in text for w in ("打开", "查看", "查阅", "回看", "看看", "看一下", "已有预测"))


def continue_forecast(text):
    return (any(w in text for w in ("扩大", "扩展", "扩至", "扩到"))
            and not view_only(text) and not any(w in text for w in ("盘点", "不预测", "只检查", "只评估")))


def requested(text):
    """Hints for an unstructured CLI request. Explicit host requirements take precedence."""
    if view_only(text) or any(word in text for word in ("只评估", "只检查", "只盘点", "能否", "能不能",
                                                      "是否", "未生成", "前置条件")):
        return []
    kinds = []
    if "不预测" not in text and ("预测" in text or "衰减" in text):
        kinds.append("forecast")
    if any(w in text for w in ("养护方案", "养护计划", "养护规划", "养护项目库")):
        kinds.append("plan")
    return kinds


def _asserts_write(clause):
    # Compatibility for plain text clients. Authority itself is fixed by Delivery.operation.
    for action in ("入库", "签发", "审批", "批准", "写入", "修改原表", "更新原表", "派工", "报送"):
        before, found, _ = clause.partition("已" + action)
        if found and not before.endswith(("是否", "未", "无法确认", "不能确认", "没有证据表明", "并非")):
            return True
    return False


class CompletionGate:
    def __init__(self, artifacts):
        self.artifacts = artifacts

    def check(self, content, state):
        """Return (accepted text, rejection reason, partial). Never trust a model's status."""
        try:
            delivery = Delivery.parse(content)
        except (ValidationError, ValueError):
            return "", "交付结构无效，操作仅限 read_only。", False
        answer = delivery.answer
        clauses = re.split(r"[，,。！？\n]", answer)
        if any(_asserts_write(clause) for clause in clauses):
            return "", "只读会话不能声称已执行写入或审批。", False
        refs = set(delivery.artifact_ids) | set(ARTIFACT_REF.findall(answer))
        kinds = set(state.required) | set(delivery.deliverables)
        if delivery.plan_level in {"L2", "L3"}:
            kinds.add("plan")
        requires_design = False
        claimed_years = delivery.horizon_years
        # Plain chat compatibility. Do not infer delivery across separate clauses
        # (e.g. "已完成盘点，未生成预测"). Typed claims are always checked above.
        for clause in clauses:
            if any(w in clause for w in ("已生成", "已交付", "已完成", "已出具")):
                if "预测" in clause and "评估" not in clause:
                    kinds.add("forecast")
                if "方案" in clause:
                    kinds.add("plan")
                    requires_design |= "施工" in clause or delivery.plan_level is None
                if "预测" in clause or "方案" in clause:
                    stated = horizon_in(clause)
                    if stated and claimed_years and stated != claimed_years:
                        return "", "答复与结构化交付年限不符。", False
                    claimed_years = claimed_years or stated
        entries = {r.artifact_id: r for r in state.artifact_ledger}
        if not refs <= entries.keys():
            return "", "引用了当前会话不存在的成果。", False
        if claimed_years and not kinds.intersection({"forecast", "plan"}):
            kinds.update(entries[aid].artifact_kind for aid in refs if entries[aid].artifact_kind in {"forecast", "plan"})
            if not kinds.intersection({"forecast", "plan"}):
                return "", "请为交付年限指定预测或方案成果。", False
        partial = False
        explicit = refs.copy()
        for kind in sorted(kinds):
            matches = [r for r in entries.values() if r.artifact_kind == kind and r.deliverable]
            cited = [r for r in matches if r.artifact_id in explicit]
            if not matches or (explicit and not cited):
                return "", f"缺少匹配当前范围的有效 {kind} 成果，请调用对应工具并引用其 ID。", False
            item = (cited or matches)[-1]
            refs.add(item.artifact_id)
            partial |= item.status == "partial"
        try:
            for aid in refs:
                self.artifacts.read(state.session_id, aid)
                kind = entries[aid].artifact_kind
                if kind in kinds and kind in {"plan", "forecast"}:
                    meta = self.artifacts.meta(state.session_id, aid)
                    years = meta.key_metrics.get("horizon_years")
                    requested_years = state.requested_horizon if kind in state.required else None
                    if any(y is not None and y != years for y in (requested_years, claimed_years)):
                        return "", "交付年限与实际执行年限不符。", False
                    level = meta.key_metrics.get("plan_level")
                    if kind == "plan" and delivery.plan_level != "L1" and (
                            meta.key_metrics.get("selected_available") is False or
                            years > 1 and meta.key_metrics.get("forecast_backed") is False):
                        return "", "规划投影或求解支持不足，仅可交付 L1 需求清单。", False
                    if kind == "plan" and delivery.plan_level and delivery.plan_level != level:
                        return "", f"方案实际层级为 {level}，请按成果说明核验缺口。", False
                    if requires_design and kind == "plan" and level == "L1":
                        return "", "仅有 L1 需求清单，请说明计价或施工缺口。", False
                partial |= entries[aid].status == "partial"
        except (ValueError, OSError):
            return "", "引用的成果缺失或校验失败。", False
        return answer, "", partial
