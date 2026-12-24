"""Host authority, typed completion claims, and per-turn convergence limits."""
from collections import Counter
from html import escape
from math import isclose
import re
from threading import Lock
from typing import Literal, get_args

from pydantic import Field, ValidationError

from .schemas import (ARTIFACT_REF, SPATIAL, ArtifactID, EventReceipt, GateCode, JobCard, JobID, Metric, RequestID,
                      ReviewCard, ScopeBinding, Strict, ToolError, ToolReceipt, canonical, escape_untrusted)


def untrusted_source(text, source_id, kind):
    return (f'<untrusted_source source_id="{escape(str(source_id))}" kind="{escape(str(kind))}">'
            f'{escape_untrusted(text)}</untrusted_source>')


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


class CountClaims(Strict):
    """Optional public totals. A multi-artifact answer can bind each metric separately."""
    count: int | None = Field(None, ge=0)
    valid_values: int | None = Field(None, ge=0)
    total_segments: int | None = Field(None, ge=0)
    row_count: int | None = Field(None, ge=0)
    verified_count: int | None = Field(None, ge=0)
    scenario_count: int | None = Field(None, ge=0)
    forecastable_segments: int | None = Field(None, ge=0)
    candidate_count: int | None = Field(None, ge=0)
    l1_only_count: int | None = Field(None, ge=0)
    strategy_mismatch_count: int | None = Field(None, ge=0)
    memory_conflict_count: int | None = Field(None, ge=0)
    record_count: int | None = Field(None, ge=0)
    missing_count: int | None = Field(None, ge=0)
    raw_observed_count: int | None = Field(None, ge=0)
    confirmed_count: int | None = Field(None, ge=0)
    proposed_count: int | None = Field(None, ge=0)
    conflict_count: int | None = Field(None, ge=0)
    stale_count: int | None = Field(None, ge=0)
    demand_count: int | None = Field(None, ge=0)
    monitored_count: int | None = Field(None, ge=0)
    eligible_count: int | None = Field(None, ge=0)
    reranked_count: int | None = Field(None, ge=0)
    parent_corridor_count: int | None = Field(None, ge=0)
    unit_subcase_count: int | None = Field(None, ge=0)
    delta_available_count: int | None = Field(None, ge=0)
    excluded_route_count: int | None = Field(None, ge=0)
    excluded_block_count: int | None = Field(None, ge=0)


class Delivery(CountClaims):
    artifact_claims: dict[ArtifactID, CountClaims] = {}
    answer: str = Field(min_length=1)
    deliverables: list[Literal["inventory", "readiness", "forecast", "plan", "measured_query",
                               "cell_trace", "screening", "normative_refs", "comparison", "project_documents",
                               "historical_cases", "project_memory", "preflight_audit", "scenario_plan",
                               "subagent_report", "review_report"]] = []
    artifact_ids: list[ArtifactID] = []
    job_ids: list[JobID] = []
    plan_level: Literal["L1", "L2", "L3"] | None = None
    horizon_years: int | None = Field(None, ge=1, le=5)
    operation: Literal["read_only"] = "read_only"
    approval_status: Literal["unconfirmed", "pending", "approved", "rejected", "expired", "input_received"] | None = None
    hitl_request_id: RequestID | None = None
    field_meanings: dict[Literal["start_m"], Literal["start_stake_m"]] = {}
    score_version_means: dict[str, float] | None = None
    budget_yuan: float | None = Field(None, ge=0)
    strategy: str | None = None
    spend_yuan: float | None = Field(None, ge=0)
    sensitivity: dict[str, float] | None = None
    comparison_mode: Literal["single_factor", "multi_factor", "unavailable"] | None = None

    def references(self):
        return set(self.artifact_ids) | set(self.artifact_claims) | set(ARTIFACT_REF.findall(self.answer))

    @classmethod
    def parse(cls, content):
        text = content.strip()
        # Some native chat servers prefix the final JSON block with commentary.
        # Only render the schema-checked answer, never that unvalidated prefix.
        if "```json" in text and text.endswith("```"):
            text = text.rsplit("```json", 1)[1][:-3].strip()
        return cls.model_validate_json(text) if text.startswith("{") else cls(answer=text)


EMPTY_DELIVERABLE_KINDS = frozenset({
    "project_memory", "project_documents", "historical_cases", "normative_refs", "measured_query",
})


def empty_lookup(meta, required):
    """An optional search may establish absence, never positive coverage."""
    kind = meta.artifact_kind
    return (kind in EMPTY_DELIVERABLE_KINDS and kind not in required
            and meta.status == "empty" and meta.row_count == 0
            and meta.tool_name != "propose_project_memory"
            and supports_delivery(kind, meta.knowledge_kind)
            and not any(meta.key_metrics.get(k) for k in ("count", "record_count", "verified_anchors", "cohort_total")))


def empty_inventory(meta, *, open_chat, turn):
    """Only an explicitly cited, current, scoped lookup can attest to zero hits."""
    return (open_chat and meta.created_turn == turn and meta.artifact_kind == "inventory"
            and meta.tool_name == "inspect_project_inventory" and meta.backend == "workspace"
            and meta.knowledge_kind == "observed_summary" and meta.status == "empty" and meta.row_count == 0
            and "subagent_binding_digest" not in meta.key_metrics and valid_read_basis(meta)
            and all(type(meta.key_metrics.get(k)) is int and meta.key_metrics[k] == 0
                    for k in ("record_count", "total_segments", "raw_observed_count"))
            and not meta.key_metrics.get("years"))


def valid_read_basis(meta):
    """Old sessions may contain PCI results labelled as PQI or inventories read without a cutoff."""
    if meta.artifact_kind == "readiness":
        return meta.scope_summary.get("metric", "PCI") == "PCI"
    if meta.artifact_kind == "cell_trace" and "as_of_year" in meta.key_metrics:
        cutoff = meta.key_metrics["as_of_year"]
        origin = meta.scope_summary.get("as_of_year") or meta.scope_summary.get("year")
        return type(cutoff) is int and origin in (None, cutoff)
    if meta.artifact_kind != "inventory":
        return True
    if meta.backend == "closed_scenario":
        return meta.row_count == 0
    cutoff = meta.key_metrics.get("as_of_year")
    origin = meta.scope_summary.get("as_of_year") or meta.scope_summary.get("year")
    years = meta.key_metrics.get("years", [])
    return (type(cutoff) is int and origin in (None, cutoff) and isinstance(years, list)
            and all(type(year) is int and year <= cutoff for year in years))


def inventory_matches(actual, active, metrics, *, exact=False):
    """An undated inventory can attest to its sealed read cutoff, never an arbitrary origin."""
    if active.as_of_year is not None:
        actual = actual.with_default_cutoff(metrics["as_of_year"])
    if exact and (actual.year, actual.metric) != (active.year, "PCI" if active.strategy else active.metric):
        return False
    return actual.commission() == active.commission()


def spatial_subset(actual, outer):
    if any(getattr(outer, k) not in (None, getattr(actual, k)) for k in SPATIAL if k not in {"start_m", "end_m"}):
        return False
    return ((outer.start_m is None or actual.start_m is not None and actual.start_m >= outer.start_m)
            and (outer.end_m is None or actual.end_m is not None and actual.end_m <= outer.end_m))


def inventory_citation(meta, active, turn):
    """Discovery is evidence about its own scope, never implicit coverage of the commission."""
    cutoff = active.as_of_year or active.year
    read_at = meta.key_metrics.get("as_of_year")
    source = ScopeBinding.model_validate(meta.scope_summary)
    return (meta.created_turn == turn and meta.artifact_kind == "inventory"
            and meta.tool_name == "inspect_project_inventory"
            and (spatial_subset(source, active) or spatial_subset(active, source))
            and "subagent_binding_digest" not in meta.key_metrics and valid_read_basis(meta)
            and type(read_at) is int and (cutoff is None or read_at <= cutoff))


def measured_read_scope(actual, active, metrics):
    """Give a later reviewer the original read bound, never the reviewer's choice of year."""
    year = (metrics or {}).get("as_of_year")
    if active.as_of_year is not None and type(year) is int:
        return actual.with_default_cutoff(year)
    return actual


def measured_matches(actual, active, *, explore=False, metrics=None):
    """A cited local read may change the indicator or narrow time, never lift a spatial or causal limit."""
    cutoff = active.as_of_year or active.year
    read_at = (metrics or {}).get("as_of_year")
    if read_at is not None:
        if (type(read_at) is not int or cutoff is not None and read_at > cutoff
                or (actual.as_of_year or actual.year) not in (None, read_at)):
            return False
        actual = measured_read_scope(actual, active, metrics)
    if active.all_segments and not actual.all_segments:
        return False
    if not explore:
        # Exact-year reads can record the same year twice to document availability.
        indicators = (metrics or {}).get("metrics") or []
        same_metric = active.metric in indicators if len(indicators) > 1 else actual.metric == active.metric
        return (same_metric and all(getattr(actual, k) == getattr(active, k) for k in (*SPATIAL, "year"))
                and (actual.as_of_year == active.as_of_year
                     or active.as_of_year is None and actual.as_of_year == active.year))
    if not spatial_subset(actual, active):
        return False
    if active.as_of_year is not None and actual.as_of_year is None:
        return False
    years = [y for y in (actual.year, actual.as_of_year) if y is not None]
    return cutoff is None or bool(years) and max(years) <= cutoff


def measured_target_hit(metrics, metric):
    """Requesting a column does not prove that any row survived that column's filters."""
    if "by_metric" not in metrics and len(metrics.get("metrics", ())) < 2:
        return True
    total = metrics.get("by_metric", {}).get(metric, {}).get("total")
    return type(total) is int and total > 0


def mean_target(metas, active_metric):
    """One unambiguous cited indicator owns bare labels, even in an exploratory read."""
    indicators = {m for meta in metas if meta.artifact_kind == "measured_query" and meta.row_count
                  for m in (meta.key_metrics.get("metrics") or [meta.scope_summary.get("metric", "PCI")])}
    return next(iter(indicators)) if len(indicators) == 1 else active_metric


def mean_key(key, default):
    indicator, sep, version = key.partition(":")
    return (indicator, version) if sep and indicator in get_args(Metric) else (default, key)


def supported_mean_versions(claims, meta, rows, *, metric=None):
    """Only an observed mean for the named scoring version supports a numeric claim."""
    if not claims or meta.artifact_kind != "measured_query" or not rows:
        return set()
    metrics = meta.key_metrics
    source_metric = meta.scope_summary.get("metric", "PCI")
    metric = metric or source_metric
    by_metric = metrics.get("by_metric", {source_metric: metrics})
    versions = {}
    for row in rows:
        versions.setdefault(row.get("metric"), set()).add(row.get("score_version"))
    supported = set()
    for key, claimed in claims.items():
        indicator, version = mean_key(key, metric)
        stats = by_metric.get(indicator)
        if not stats or version not in versions.get(indicator, ()):
            continue
        if "by_score_version" in stats:
            values = stats["by_score_version"].get(version)
        elif versions[indicator] == {version} and stats.get("score_version", version) == version:
            values = stats
        else:
            continue
        if (isinstance(values, dict) and type(values.get("count")) is int and values["count"] > 0
                and type(values.get("mean")) in (int, float)
                and isclose(claimed, values["mean"], rel_tol=0, abs_tol=1e-4)):
            supported.add(key)
    return supported


def lookup_counts_match(delivery, evidence):
    """Bind totals to the cited artifacts. Search filters can leave nonzero cohort/exclusion metrics."""
    def matches(claims, sources):
        for key, value in claims.model_dump(include=set(CountClaims.model_fields), exclude_none=True).items():
            values = [m.row_count if key == "row_count" else m.key_metrics[key]
                      for m in sources if key == "row_count" or key in m.key_metrics]
            if not values and key in {"count", "record_count"} and all(m.row_count == 0 for m in sources):
                values = [0]
            if not values or any(v != value for v in values):
                return False
        return True

    return (matches(delivery, evidence.values())
            and all(aid in evidence and matches(claims, [evidence[aid]])
                    for aid, claims in delivery.artifact_claims.items()))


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
    for action in ("入库", "签发", "审批", "批准", "批复", "写入", "修改原表", "更新原表", "派工", "报送"):
        for before in clause.split("已" + action)[:-1]:
            if not before.endswith(("是否", "未", "无法确认", "不能确认", "没有证据表明", "并非")):
                return True
    return False


def render_review_answer(cards, artifact_ids=(), job_ids=()):
    """Only host fields can state a human outcome. Never splice in model or reviewer prose."""
    labels = {"pending": "待人工复核", "approved": "人工复核通过，仅对本项有效",
              "rejected": "人工复核未通过", "input_received": "已收到补充输入，未授予审批权限",
              "expired": "请求已超时，未获确认"}
    lines = []
    for card in cards:
        text = labels[card.status]
        if card.status == "expired":
            text += "，仅保留 L1 初筛" if card.fallback_policy == "hold_l1_only" else "，暂停依赖步骤"
        lines.append(f"{card.request_id} {text}。")
    if artifact_ids:
        lines.append("可核对的成果为 " + "、".join(sorted(artifact_ids)) + "。")
    if job_ids:
        lines.append("后台作业编号为 " + "、".join(sorted(job_ids)) + "。")
    return "\n".join(lines)


def event_receipts(batch, cards):
    """Bind each projected event to one final line, preserving the original inbox order."""
    if not batch:
        return []
    reviews = {card.request_id: card for card in cards}
    receipts = []
    for index, event in enumerate(batch.events, 1):
        if event.event_type in ("hitl.decision", "hitl.expired"):
            card = reviews.get(event.correlation)
            text = render_review_answer([card]) if card else f"{event.correlation} 复核通知，请查询宿主。"
        elif event.kind == "state":
            progress = event.payload.get("progress")
            label = event.payload.get("message") or event.payload.get("summary") or event.event_type
            text = f"[状态 {index}/{len(batch.events)}] {event.correlation} {event.event_type} {canonical(label)}"
            if progress is not None:
                text += f" {progress}%"
        else:
            value = event.payload.get("message") or event.payload.get("summary") or canonical(event.payload)
            text = f"[通知 {index}/{len(batch.events)}] {canonical(value)}"
        receipts.append(EventReceipt(event_id=event.event_id, kind=event.kind, event_type=event.event_type, text=text))
    return receipts


JobErrorCode = Literal["job_quota_exceeded", "stale_job_result", "cancelled_job_result"]
JOB_ERRORS = get_args(JobErrorCode)


def _job_errors(receipts):
    return [r for r in receipts if not r.ok and r.error and r.error.code in JOB_ERRORS]


def has_host_delivery(state, receipts):
    return bool(state.review_risk or state.review_cards or state.job_cards or state.event_receipts or _job_errors(receipts))


def _job_notice(state, receipt):
    """Only host error codes and numeric commission fields enter a restriction notice."""
    code = receipt.error.code
    if code == "job_quota_exceeded":
        return f"{code}：已达并发上限 {state.max_concurrent_jobs}，本次提交被拒绝。"
    if code == "cancelled_job_result":
        return f"{code}：作业已取消，禁止交付。"
    prior, current = receipt.metrics.get("budget_yuan"), state.active_scope.budget_yuan
    change = ""
    if type(prior) in (int, float) and current is not None and prior != current:
        change = f"预算已从 {str(prior).removesuffix('.0')} 元调整为 {str(current).removesuffix('.0')} 元，"
    return f"{code}：{change}旧作业与当前范围或预算不符，过期结果不予交付。"


def job_notices(state, receipts):
    return list(dict.fromkeys(_job_notice(state, r) for r in _job_errors(receipts)))


def render_host_delivery(state, artifacts, *, answer="", receipts=()):
    """Keep the ordered event prefix and authoritative restrictions ahead of any analysis."""
    lines = [receipt.text for receipt in state.event_receipts]
    for card in state.review_cards:
        text = render_review_answer([card])
        if text not in lines:
            lines.append(text)
    for job in state.job_cards:
        restriction = "，已取消，禁止交付" if job.status == "cancelled" else ""
        if job.stale_for_active_scope:
            restriction += "，与当前范围不符，过期结果不予交付"
        lines.append(f"{job.job_id} {job.status}，进度 {job.progress}%{restriction}。")
    notices = job_notices(state, receipts)
    lines.extend(notices)
    for aid in state.rendered_artifact_ids:
        meta = artifacts.meta(state.session_id, aid)
        metrics = meta.key_metrics
        fields = (*CountClaims.model_fields, "horizon_years", "budget_yuan", "spend_yuan", "missing", "mean")
        facts = []
        for key in fields:
            value = metrics.get(key)
            if type(value) in (float, int):
                facts.append(f"{key}={value}")
                if key == "conflict_count" and value > 0:
                    facts.append("存在未决冲突")
        if metrics.get("plan_level") in ("L1", "L2", "L3"):
            facts.append(metrics["plan_level"])
        lines.append("，".join([f"{aid} {meta.artifact_kind} {meta.status}，{meta.row_count} 行", *facts]) + "。")
    # A fast worker can finish after the model saw its queued receipt. Do not repeat
    # superseded progress. A later result receipt in the same turn restores parity.
    observed = {r.metrics["job_id"]: r.metrics["status"] for r in receipts
                if r.artifact_kind == "background_job" and "job_id" in r.metrics and "status" in r.metrics}
    if (answer and not notices and not state.review_cards
            and all(observed.get(j.job_id, j.status) == j.status == "completed" and not j.stale_for_active_scope
                    for j in state.job_cards)
            and all(e.kind == "state" and e.event_type != "hitl.historical" for e in state.event_receipts)):
        lines.append(answer)
    if state.review_risk:
        reason = {"stagnated": "修订停滞", "limit_reached": "已达两轮审校上限",
                  "escalate_hitl": "需人工复核", "unverified": "未取得有效审校证据"}[state.review_risk]
        lines.append(f"独立审校未通过（{reason}）。保留已核验的研究结果，未决风险须人工复核。")
    return "\n".join(lines)


class CompletionGate:
    def __init__(self, artifacts, *, validate_knowledge=None, hitl=None, jobs=None):
        self.hitl, self.jobs = hitl, jobs
        self.artifacts = artifacts
        self.validate_knowledge = validate_knowledge

    def _reviews(self, delivery, state, batch):
        ids = list(getattr(state, "review_request_ids", ()))
        if delivery.hitl_request_id:
            ids.append(delivery.hitl_request_id)
        ids.extend(re.findall(r"(?<![a-zA-Z0-9_])hitl_[0-9a-f]{32}(?![a-zA-Z0-9_])", delivery.answer))
        explicit = delivery.approval_status not in (None, "unconfirmed")
        if explicit and not delivery.hitl_request_id:
            raise ValueError
        historical = {e.correlation for e in batch.events if e.event_type == "hitl.historical"} if batch else set()
        cards = []
        for rid in dict.fromkeys(ids):
            if rid in historical and not explicit:
                continue
            if not self.hitl or self.hitl.tenant[1] != state.project_id:
                raise ValueError
            record = self.hitl.get(rid)
            if ((record["data_version"], record["parameter_version"]) != (state.data_version, state.parameter_version)
                    or explicit and rid == delivery.hitl_request_id and record["status"] != delivery.approval_status
                    or record["status"] == "approved" and
                    (not record["approved"] or not record["source"]["verified"]
                     or not self.hitl.is_current(record))):
                raise ValueError
            cards.append(ReviewCard(**{k: record[k] for k in ReviewCard.model_fields}))
        return cards

    def _job_issue(self, state, aid):
        from .async_jobs import job_lineage, validate_job_artifact
        try:
            meta = self.artifacts.meta(state.session_id, aid)
            active = state.active_scope
            if self.jobs and job_lineage(meta):
                self.jobs._check_binding()
                active = self.jobs.effective_scope(active)
            validate_job_artifact(self.artifacts, meta, active, require_retrieval=True)
        except (ValueError, OSError) as exc:
            if str(exc) == "job_result_not_retrieved":
                return '请先用 manage_background_job 的 action="result" 取回作业成果。'
            if str(exc) == "stale_job_result":
                return ("stale_job_result：请勿在答复或 artifact_ids 中引用过期成果 ID（art_...）；"
                        "说明旧作业失效时仅引用 job_id 并保持 deliverables 和 artifact_ids 为空。")
            return "cancelled_job_result" if str(exc) == "cancelled_job_result" else "成果不存在或校验失败"
        return ""

    def _timeout_issue(self, delivery, state, refs, kinds):
        if not self.hitl:
            return None
        plans = [r for r in state.artifact_ledger if r.artifact_kind in ("plan", "scenario_plan")
                 and r.artifact_id in refs]
        if not plans and not kinds.intersection({"plan", "scenario_plan"}):
            return None
        for request in self.hitl.expired_dependencies(state.active_scope, refs):
            if request["fallback_policy"] == "pause_dependent_steps":
                return "", "补参超时，暂停依赖该请求的方案交付。", False, "authority"
            elevated = delivery.plan_level in {"L2", "L3"} or delivery.spend_yuan is not None
            for item in plans:
                metrics = self.artifacts.meta(state.session_id, item.artifact_id).key_metrics
                scenarios = metrics.get("scenarios") if item.artifact_kind == "scenario_plan" else [metrics]
                elevated |= not scenarios or any(r.get("plan_level") != "L1" or (r.get("spend_yuan") or 0) > 0
                                                 for r in scenarios)
            if elevated:
                return "", "确认超时，仅可保留 L1 初筛。", False, "level_mismatch"
        return None

    def check(self, content, state):
        """Return (accepted text, rejection reason, partial). Never trust a model's status."""
        return self.evaluate(content, state)[:3]

    def evaluate(self, content, state, *, batch=None, receipts=()) -> tuple[str, str, bool, GateCode | None]:
        state.validated_artifact_ids = []
        try:
            delivery = Delivery.parse(content)
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_context=False, include_url=False)
            authority = any(e["loc"] in (("operation",), ("approval_status",)) for e in errors)
            if authority:
                return "", "交付结构无效，操作仅限 read_only。", False, "authority"
            reason = "; ".join(".".join(map(str, e["loc"])) + " " + e["msg"] for e in errors[:3])
            return "", f"交付 JSON 格式无效（{reason}）；deliverables 与 artifact_ids 须为字符串数组。", False, "invalid_delivery_json"
        try:
            cards = self._reviews(delivery, state, batch)
        except ValueError:
            return "", "人工确认状态与宿主记录不符。", False, "authority"
        answer = delivery.answer
        handles = set(re.findall(r"(?<![a-zA-Z0-9_])job_[a-f0-9]{32}(?![a-zA-Z0-9_])", answer))
        required_handles = set(getattr(state, "required_job_ids", ()))
        cited_handles = handles | set(delivery.job_ids)
        if not required_handles <= cited_handles:
            return "", "请明确返回本轮已受理的作业编号，等待完成通知。", False, "missing_artifact"
        # The model may omit a handle on a failed retrieval or cancellation. The host still
        # owns the terminal state. These implicit cards cannot satisfy required_handles.
        cited_handles.update(r.metrics["job_id"] for r in receipts
                             if r.artifact_kind == "background_job" and r.metrics.get("job_id"))
        if batch and self.jobs:
            notified = {e.correlation for e in batch.events if e.event_type.startswith("job.")}
            if notified:
                cited_handles.update(r["job_id"] for r in self.jobs.list() if r["job_id"] in notified)
        job_cards = []
        for jid in sorted(cited_handles):
            try:
                if (not self.jobs or self.jobs.session_id != state.session_id
                        or any(getattr(state, k) != v for k, v in self.jobs.binding.items())):
                    raise ValueError
                self.jobs._check_binding()
                row = self.jobs.status(jid)
                job_cards.append(JobCard(job_id=jid, status=row["status"], progress=row["progress"],
                                         stale_for_active_scope=self.jobs.is_stale(row, state.active_scope)))
            except ValueError:
                return "", "作业编号与当前会话或版本不符。", False, "missing_artifact"
        clauses = re.split(r"[，,。！？\n]", answer)
        if not cards and any(_asserts_write(clause) for clause in clauses):
            return "", "只读会话不能声称已执行写入或审批。", False, "authority"
        refs = delivery.references()
        kinds = set(state.required) | set(delivery.deliverables)
        entries = {r.artifact_id: r for r in state.artifact_ledger}
        scenario = "scenario_plan" in kinds or any(a in entries and entries[a].artifact_kind == "scenario_plan"
                                                    for a in refs)
        if delivery.plan_level in {"L2", "L3"} or scenario and delivery.plan_level:
            kinds.add("scenario_plan" if scenario else "plan")
        requires_design = False
        claimed_years = delivery.horizon_years
        # Plain chat compatibility. Do not infer delivery across separate clauses
        # (e.g. "已完成盘点，未生成预测"). Typed claims are always checked above.
        for clause in clauses:
            if any(w in clause for w in ("已生成", "已交付", "已完成", "已出具")):
                if "预测" in clause and "评估" not in clause:
                    kinds.add("forecast")
                if "方案" in clause:
                    kinds.add("scenario_plan" if scenario else "plan")
                    requires_design |= "施工" in clause or delivery.plan_level is None
                if "预测" in clause or "方案" in clause:
                    stated = horizon_in(clause)
                    if stated and claimed_years and stated != claimed_years:
                        return "", "答复与结构化交付年限不符。", False, "horizon_unsupported"
                    claimed_years = claimed_years or stated
        if not refs <= entries.keys():
            return "", "引用了当前会话不存在的成果。", False, "missing_artifact"
        for aid in refs:
            if reason := self._job_issue(state, aid):
                return "", reason, False, "missing_artifact"
        if issue := self._timeout_issue(delivery, state, refs, kinds):
            return issue
        timed = {"forecast", "plan", "scenario_plan"}
        if claimed_years and not kinds.intersection(timed):
            kinds.update(entries[aid].artifact_kind for aid in refs if entries[aid].artifact_kind in timed)
            if not kinds.intersection(timed):
                return "", "请为交付年限指定预测或方案成果。", False, "missing_artifact"
        if any(v is not None for v in (delivery.budget_yuan, delivery.strategy, delivery.spend_yuan)) and "plan" not in kinds:
            return "", "预算、策略或支出声明必须对应已验证的 plan 成果。", False, "missing_artifact"
        if delivery.plan_level == "L1" and not kinds.intersection({"plan", "scenario_plan", "readiness", "screening"}):
            return "", "方案层级声明必须对应已验证的 plan、readiness 或 screening 成果。", False, "missing_artifact"
        if delivery.score_version_means is not None and "measured_query" not in kinds:
            return "", "分版均值声明必须对应已验证的 measured_query 成果。", False, "missing_artifact"
        if (delivery.comparison_mode is not None or delivery.sensitivity is not None) and "comparison" not in kinds:
            return "", "情景对比声明必须对应已验证的 comparison 成果。", False, "missing_artifact"
        # Required coverage is a group property, even for implicit or sibling citations.
        partial = any(r.tool_name == "delegate_subagent" and
                      any(i.code == "branch_incomplete" for i in r.issues) for r in receipts)
        explicit = refs.copy()
        primary = {}
        for kind in sorted(kinds):
            matches = [r for r in entries.values() if r.artifact_kind == kind
                       and (r.status != "empty" or kind not in state.required)
                       and (r.artifact_id in explicit and kind not in state.required
                            if getattr(r, "citation_only", False) else r.deliverable)]
            cited = [r for r in matches if r.artifact_id in explicit]
            if not matches or (explicit and not cited):
                optional_forecast = kind == "forecast" and kind in delivery.deliverables and kind not in state.required
                check_horizon = kind in {"plan", "forecast"} and kind in state.required and state.requested_horizon
                if optional_forecast or check_horizon:
                    for entry in reversed(state.artifact_ledger):
                        if entry.artifact_kind != kind or not entry.scope_match:
                            continue
                        if not optional_forecast and explicit and entry.artifact_id not in explicit:
                            continue
                        try:
                            meta = self.artifacts.meta(state.session_id, entry.artifact_id)
                        except (ValueError, OSError):
                            break
                        if optional_forecast and meta.key_metrics.get("valid_values") == 0:
                            return ("", "当前范围预测无有效预测值（投影支持不足），请勿将 forecast 列入 deliverables，"
                                    "仅交付已验证成果并说明投影缺口。", False, "missing_artifact")
                        if check_horizon and meta.key_metrics.get("horizon_years") != state.requested_horizon:
                            return "", "交付年限与实际执行年限不符。", False, "horizon_unsupported"
                        break
                return "", f"缺少匹配当前范围的有效 {kind} 成果，请调用对应工具并引用其 ID。", False, "missing_artifact"
            candidates = cited or matches
            item = next((r for r in reversed(candidates) if r.status != "empty"), candidates[-1])
            if item.artifact_id not in refs and (reason := self._job_issue(state, item.artifact_id)):
                return "", reason, False, "missing_artifact"
            primary[kind] = item.artifact_id
            refs.add(item.artifact_id)
        if refs != explicit and (issue := self._timeout_issue(delivery, state, refs, kinds)):
            return issue
        evidence, report_sources = {}, set()
        has_empty = False
        mean_sources = []
        try:
            for aid in sorted(refs):
                rows = self.artifacts.read(state.session_id, aid)
                kind = entries[aid].artifact_kind
                meta = evidence[aid] = self.artifacts.meta(state.session_id, aid)
                # The ledger can display a superseded entry. Prefer its original sealed status.
                status = getattr(meta, "status", entries[aid].status)
                # Both implicit and auxiliary engineering artifacts must still
                # match the live release, including after an in-flight review.
                if not valid_read_basis(meta):
                    return "", "成果的指标或资料截止年无法核验，请重新查询。", False, "missing_artifact"
                if self.validate_knowledge:
                    partial |= self.validate_knowledge(meta, state.active_scope) == "partial"
                elif kind in {"subagent_report", "review_report"} or "subagent_binding_digest" in meta.key_metrics:
                    raise ValueError("缺少报告核验器")
                if kind == "subagent_report":
                    # Verified specialist facts may be narrower than the parent commission.
                    # They are citations for that report, never independent delivery candidates.
                    report_sources.update(f["artifact_id"] for f in rows[0]["verified_facts"])
                if kind in primary or kind in EMPTY_DELIVERABLE_KINDS or kind == "inventory" and status == "empty":
                    if kind != meta.artifact_kind or not supports_delivery(kind, meta.knowledge_kind):
                        return "", "成果证据类型与交付要求不符。", False, "missing_artifact"
                    if not knowledge_matches(meta, state.active_scope):
                        return "", "知识成果与本轮范围或截止年不符。", False, "missing_artifact"
                    if status == "empty":
                        absence = aid in explicit and empty_inventory(meta, turn=state.turn,
                            open_chat=not state.scope_bound and not state.required)
                        if rows or not (absence or empty_lookup(meta, state.required)):
                            return "", "空查询回执不能证明本轮要求的成果。", False, "missing_artifact"
                        has_empty = True
                if kind in EMPTY_DELIVERABLE_KINDS:
                    partial |= status == "partial"
                    if kind == "measured_query" and delivery.score_version_means and entries[aid].scope_match:
                        mean_sources.append((meta, rows))
                # Auxiliary trials must be intact, but the claim describes the active delivery.
                if kind in primary and primary[kind] != aid:
                    continue
                if (kind == "measured_query" and kind in state.required
                        and not measured_target_hit(meta.key_metrics, state.active_scope.metric)):
                    return "", "目标指标没有命中记录，请核对筛选条件。", False, "missing_artifact"
                if kind == "scenario_plan" and kind in primary:
                    scenarios = meta.key_metrics.get("scenarios") or []
                    if not scenarios or len(scenarios) != meta.key_metrics.get("scenario_count"):
                        return "", "无法核对各情景指标。", False, "missing_artifact"
                    requested_years = state.requested_horizon if kind in state.required else None
                    if any(y is not None and y != r.get("horizon_years") for r in scenarios
                           for y in (requested_years, claimed_years)):
                        return "", "交付年限与各情景实际执行年限不符。", False, "horizon_unsupported"
                    if any(delivery.plan_level and delivery.plan_level != r.get("plan_level")
                           or requires_design and r.get("plan_level") == "L1" for r in scenarios):
                        return "", "交付层级与各情景实际层级不符。", False, "level_mismatch"
                    partial |= any(r["status"] != "complete" for r in scenarios)
                if kind in primary and kind in {"plan", "forecast"}:
                    meta = self.artifacts.meta(state.session_id, aid)
                    years = meta.key_metrics.get("horizon_years")
                    requested_years = state.requested_horizon if kind in state.required else None
                    if any(y is not None and y != years for y in (requested_years, claimed_years)):
                        return "", "交付年限与实际执行年限不符。", False, "horizon_unsupported"
                    if kind == "plan":
                        unsupported = (meta.key_metrics.get("selected_available") is False or
                                       years > 1 and meta.key_metrics.get("forecast_backed") is False)
                        effective_level = "L1" if unsupported else meta.key_metrics.get("plan_level")
                        if (unsupported or delivery.plan_level) and delivery.plan_level != effective_level:
                            return "", f"方案实际层级为 {effective_level}，请按成果说明核验缺口。", False, "level_mismatch"
                        if requires_design and effective_level == "L1":
                            return "", "仅有 L1 需求清单，请说明计价或施工缺口。", False, "level_mismatch"
                        partial |= unsupported
                partial |= entries[aid].status == "partial"
        except (ValueError, OSError):
            return "", "引用的成果缺失或校验失败。", False, "missing_artifact"
        if any(m.artifact_kind in {"measured_query", "inventory"} and not entries[aid].scope_match and aid not in report_sources
               for aid, m in evidence.items()):
            return "", "实测查询或项目盘点与本轮范围或截止年不符。", False, "missing_artifact"
        if means := delivery.score_version_means:
            target = mean_target((meta for meta, _ in mean_sources), state.active_scope.metric)
            supported = set().union(*(supported_mean_versions(means, meta, rows, metric=target)
                                      for meta, rows in mean_sources))
            if set(means) != supported:
                return "", "分版均值与实测回执的有效样本或评分版本不符。", False, "missing_artifact"
        if has_empty and not lookup_counts_match(delivery, evidence):
            return "", "数值声明与空查询回执不符，请按实际命中情况说明。", False, "missing_artifact"
        state.validated_artifact_ids = sorted(refs)
        for entry in entries.values():
            if getattr(entry, "citation_only", False):
                entry.deliverable = entry.artifact_id in refs
        events = event_receipts(batch, cards)
        if cards or job_cards or events or _job_errors(receipts):
            state.review_cards = cards
            state.review_request_ids = [c.request_id for c in cards]
            state.job_cards = job_cards
            state.event_receipts = events
            state.rendered_artifact_ids = sorted(refs)
            answer = render_host_delivery(state, self.artifacts, answer=answer, receipts=receipts)
        return answer, "", partial, None


KNOWLEDGE_TIERS = {"project_documents": "project_document", "historical_cases": "descriptive_case",
                   "project_memory": "project_memory", "normative_refs": "normative_evidence"}


def supports_delivery(kind, tier):
    if {kind, tier} & {"subagent_report", "review_report"}:
        return kind == tier
    if kind in KNOWLEDGE_TIERS:
        return tier == KNOWLEDGE_TIERS[kind]
    if kind == "measured_query":
        return tier in {"measured_record", "observed_summary"}
    return tier not in {*KNOWLEDGE_TIERS.values(), *KNOWLEDGE_TIERS}


def knowledge_matches(meta, scope):
    """Inspection and delivery use the same bound, including secondary rule/edge evidence."""
    if meta.artifact_kind not in KNOWLEDGE_TIERS:
        return True
    cutoff = scope.as_of_year or scope.year
    if meta.artifact_kind == "normative_refs" and meta.row_count:
        year = meta.key_metrics.get("max_effective_year")
    else:
        year = meta.key_metrics.get("as_of_year")
        if meta.artifact_kind == "project_memory":
            if any(meta.scope_summary.get(k) != getattr(scope, k) for k in SPATIAL):
                return False
            if cutoff is not None and year != cutoff:
                counts = ("confirmed_count", "proposed_count", "conflict_count", "stale_count")
                return (year is None and meta.row_count == 0
                        and all(type(meta.key_metrics.get(k)) is int and meta.key_metrics[k] == 0 for k in counts))
        elif meta.artifact_kind == "project_documents":
            if any(getattr(scope, k) is not None and meta.scope_summary.get(k) != getattr(scope, k) for k in SPATIAL):
                return False
            if cutoff is not None and year is None:
                latest = meta.key_metrics.get("max_doc_year")
                return meta.row_count == 0 or meta.row_count > 0 and (
                    latest is None or type(latest) is int and latest <= cutoff)
        elif scope.route and scope.route != meta.scope_summary.get("route"):
            return False
    return cutoff is None or year is not None and year <= cutoff
