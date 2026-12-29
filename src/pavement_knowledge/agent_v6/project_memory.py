"""Versioned, tenant-bound premises. Only host governance can change effective knowledge."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from html import escape
from itertools import combinations
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from .artifact_store import connect, new_reference, session_key, state_path
from .domain_adapter import DomainResult
from .guardrails import untrusted_source
from .schemas import ArtifactID, SPATIAL, Strict, Text, canonical
from .transport import _private_ingress, public_knowledge_value


Kind = Literal["custom_unit_price", "annual_budget_cap", "performance_target",
               "confirmed_field_definition", "rejected_treatment", "engineering_note"]
Status = Literal["proposed", "confirmed", "rejected", "superseded", "archived"]
Year = Annotated[int, Field(ge=1900, le=2200)]


class _Frozen(Strict):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)


class UnitPrice(_Frozen):
    treatment_id: Text
    unit_price_yuan_m2: float = Field(ge=0)
    price_basis: Text


class Budget(_Frozen):
    budget_yuan: float = Field(ge=0)
    horizon_years: int = Field(ge=1, le=5)
    fiscal_year: Year
    # A local confirmation can bind the complete calendar in one atomic review.
    # Keep the historical tool schema and serialized single-year drafts unchanged.
    annual_caps_yuan: SkipJsonSchema[list[Annotated[float, Field(ge=0)] | None] | None] = Field(
        None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def check_calendar(self):
        if self.annual_caps_yuan is not None and (
                len(self.annual_caps_yuan) != self.horizon_years or self.fiscal_year + self.horizon_years - 1 > 2200):
            raise ValueError("分年资金上限与预算年度范围不一致")
        return self


class Target(_Frozen):
    metric: Literal["PCI", "PQI", "RQI", "RDI", "SRI"]
    min_score: float = Field(ge=0, le=100)
    highway_grade: Text


class Definition(_Frozen):
    field_name: Text
    canonical_meaning: Text
    score_version: Text
    unit: Text


class Rejection(_Frozen):
    treatment_id: Text
    reason_code: Text
    engineering_reason: Text


class Note(_Frozen):
    topic: Text
    note: str = Field(min_length=1, max_length=240)


GRADE_FIELDS = {"highway_grade", "公路技术等级", "公路等级"}


def premise_grade(payload):
    """Only an explicit grade field and a single recognised value can affect planning."""
    if isinstance(payload, Definition) and payload.field_name in GRADE_FIELDS:
        value = payload.canonical_meaning
    elif isinstance(payload, Note) and payload.topic in GRADE_FIELDS:
        value = payload.note
    else:
        return None
    from ..decision_v4_1.rolling_unified_planner import normalize_grade_code
    grade = normalize_grade_code(value)
    return grade if grade in {"expressway", "class_1", "class_2", "class_3", "class_4"} else None


class MemoryScope(_Frozen):
    route: Text | None = None
    section: Text | None = None
    direction: Text | None = None
    lane: Text | None = None
    segment_id: Text | None = None
    start_m: float | None = None
    end_m: float | None = None

    @model_validator(mode="after")
    def bounds(self):
        if self.start_m is not None and self.end_m is not None and self.start_m >= self.end_m:
            raise ValueError("记忆桩号范围为空")
        return self


_PAYLOADS = {"custom_unit_price": UnitPrice, "annual_budget_cap": Budget, "performance_target": Target,
             "confirmed_field_definition": Definition, "rejected_treatment": Rejection, "engineering_note": Note}
_SLOTS = {UnitPrice: ("treatment_id",), Budget: ("fiscal_year",), Target: ("metric", "highway_grade"),
          Definition: ("field_name",), Rejection: ("treatment_id",), Note: ("topic",)}


class MemoryProposal(_Frozen):
    kind: Kind
    payload: UnitPrice | Budget | Target | Definition | Rejection | Note
    scope_summary: MemoryScope = Field(default_factory=MemoryScope)
    valid_from_year: Year | None = None
    valid_until_year: Year | None = None
    source_artifact_ids: list[ArtifactID] = Field(default_factory=list, max_length=15)

    @model_validator(mode="after")
    def validate_premise(self):
        if not isinstance(self.payload, _PAYLOADS[self.kind]):
            raise ValueError("项目记忆类型与字段不匹配")
        if (self.valid_from_year or 0) > (self.valid_until_year or 9999):
            raise ValueError("有效期为空")
        return self


class MemoryQuery(Strict):
    query: str = Field("", max_length=160)
    kind: Kind | None = None
    status: Status | Literal["all"] = "confirmed"
    as_of_year: Year | None = None
    include_stale: bool = False
    top_k: int = Field(5, ge=1, le=15)


class MemoryEvent(MemoryProposal):
    event_id: str
    backend: str
    project_id: str
    data_version: str
    parameter_version: str
    epistemic_tier: Literal["project_memory"] = "project_memory"
    source_session_id: str
    source_turn: int = Field(ge=1)
    status: Status = "proposed"
    knowledge_version: str
    supersedes_id: str | None = None

    def slot(self):
        if self.backend == "workspace":
            if isinstance(self.payload, Budget):
                # A fiscal-year ceiling and a multi-year envelope may start together.
                return self.kind, self.payload.fiscal_year, self.payload.horizon_years
            if premise_grade(self.payload):
                return ("highway_grade",)
            if isinstance(self.payload, Note):
                # Two free-form observations do not assert opposite values of a field.
                return self.kind, self.payload.topic, self.payload.note
        return self.kind, *(getattr(self.payload, k) for k in _SLOTS[type(self.payload)])

    def valid(self, year):
        return (self.valid_from_year or 0) <= year <= (self.valid_until_year or 9999)


class MemoryConflict(_Frozen):
    kind: Kind
    event_ids: tuple[str, str]


class StalenessAlert(_Frozen):
    event_id: str
    data_changed: bool
    parameters_changed: bool


def _overlap(left, right):
    for k in SPATIAL:
        if k not in ("start_m", "end_m") and left.get(k) is not None and right.get(k) is not None and left[k] != right[k]:
            return False
    for a, b in ((left, right), (right, left)):
        if a.get("end_m") is not None and b.get("start_m") is not None and a["end_m"] <= b["start_m"]:
            return False
    return True


def _independent_bindings(a, b):
    if a.backend != "workspace":
        return False
    if (a.data_version, a.parameter_version) != (b.data_version, b.parameter_version):
        return True  # stale records remain auditable, but cannot govern this version
    if a.slot() != ("highway_grade",):
        return False
    # A route can refine a project default and an interval can refine a route.
    # Different values at the same level still require review when they overlap.
    left, right = a.scope_summary, b.scope_summary
    return (premise_grade(a.payload) == premise_grade(b.payload)
            or (left.route is None) != (right.route is None)
            or (left.start_m is None) != (right.start_m is None))


def _conflicts(records):
    return [MemoryConflict(kind=a.kind, event_ids=(a.event_id, b.event_id))
            for a, b in combinations(records, 2) if a.slot() == b.slot() and a.payload != b.payload
            and not _independent_bindings(a, b)
            and max(a.valid_from_year or 0, b.valid_from_year or 0) <= min(a.valid_until_year or 9999, b.valid_until_year or 9999)
            and _overlap(a.scope_summary.model_dump(), b.scope_summary.model_dump())]


def _same_premise(a, b):
    """An edit replaces the same binding only. Partial overlaps still need review."""
    return (a.backend == b.backend == "workspace"
            and (a.data_version, a.parameter_version) == (b.data_version, b.parameter_version)
            and a.slot() == b.slot() and a.scope_summary == b.scope_summary
            and (a.valid_from_year, a.valid_until_year) == (b.valid_from_year, b.valid_until_year))


def _annual_overruns(event, spend):
    rule = event.payload
    for year, cap in enumerate(rule.annual_caps_yuan or (), start=rule.fiscal_year):
        if cap is None or not event.valid(year):
            continue
        actual = spend.get(year, spend.get(str(year)))
        if actual is not None and round(actual - cap, 2) > 0:
            yield dict(code="budget_exceeded", event_id=event.event_id,
                       fiscal_year=year, over_yuan=round(actual - cap, 2))


def _atomic_export(path, text):
    path = Path(path)
    if path.suffix.lower() != ".md":
        raise ValueError("请选择独立的 Markdown 路径")
    out = state_path(path.parent, path.name)
    with NamedTemporaryFile(dir=out.parent, mode="w", encoding="utf-8", delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            pending.replace(out)
        finally:
            pending.unlink(missing_ok=True)
    return out


@dataclass(frozen=True)
class ProjectState:
    knowledge_version: str
    records: tuple[MemoryEvent, ...]
    events: tuple[dict, ...]
    data_version: str
    parameter_version: str

    def effective_premises(self, scope=None, as_of_year=None):
        year = as_of_year or date.today().year
        if hasattr(scope, "model_dump"):
            scope = scope.model_dump()
        return [e for e in self.records if e.status == "confirmed" and e.valid(year)
                and _overlap(e.scope_summary.model_dump(), scope or {})]

    def detect_conflicts(self):
        return _conflicts([e for e in self.records if e.status == "confirmed"])

    def staleness_alerts(self, current_data_version, current_parameter_version):
        return [StalenessAlert(event_id=e.event_id, data_changed=e.data_version != current_data_version,
                               parameters_changed=e.parameter_version != current_parameter_version)
                for e in self.records if e.status == "confirmed" and
                (e.data_version != current_data_version or e.parameter_version != current_parameter_version)]

    def check_plan_against_memory(self, plan_metrics):
        plan = plan_metrics
        year = plan.get("fiscal_year", plan.get("year"))
        hints = []
        for event in self.records:
            if (event.status != "confirmed" or (event.data_version, event.parameter_version) != (
                    self.data_version, self.parameter_version)):
                continue
            rule = event.payload
            scope = event.scope_summary.model_dump(exclude_none=True)
            if not isinstance(rule, (Budget, Rejection)) or not _overlap(scope, plan.get("scope", plan)):
                continue
            if "allocations" in plan:
                # Compare only funded rows in the premise's own years and spatial extent.
                fallback_year = year or plan.get("as_of_year") or date.today().year
                rows = []
                # A V4 construction section contains several independently scoped charges.
                charges = (u for row in plan["allocations"] for u in row.get("unit_allocations", (row,)))
                for r in charges:
                    r_year = r.get("year") or fallback_year
                    cost = r.get("allocated_yuan")
                    if cost is None:
                        cost = r.get("total_cost_yuan")
                    if r_year and event.valid(r_year) and _overlap(scope, r) and cost is not None:
                        rows.append((r, r_year, cost))
                if isinstance(rule, Budget):
                    if rule.annual_caps_yuan:
                        by_year = {}
                        for _, r_year, cost in rows:
                            by_year[r_year] = by_year.get(r_year, 0) + cost
                        hints.extend(_annual_overruns(event, by_year))
                    amount = round(sum(cost for _, r_year, cost in rows
                                       if rule.fiscal_year <= r_year < rule.fiscal_year + rule.horizon_years), 2)
                    if amount > rule.budget_yuan:
                        hints.append(dict(code="budget_exceeded", event_id=event.event_id,
                                          over_yuan=round(amount - rule.budget_yuan, 2)))
                elif any((r.get("treatment_id") or r.get("method_id") or r.get("primary_treatment_id")) == rule.treatment_id
                         for r, _, _ in rows):
                    hints.append(dict(code="rejected_treatment", event_id=event.event_id, treatment_id=rule.treatment_id))
                continue
            if not event.valid(year or plan.get("as_of_year") or date.today().year):
                continue
            if isinstance(rule, Budget):
                # A horizon total must not be compared to one year's ceiling.
                by_year = plan.get("annual_spend_yuan", {})
                hints.extend(_annual_overruns(event, by_year))
                amount = (by_year.get(rule.fiscal_year, by_year.get(str(rule.fiscal_year)))
                          if rule.horizon_years == 1 else None)
                if (amount is None and (year is None or year == rule.fiscal_year)
                        and plan.get("horizon_years", 1) == rule.horizon_years):
                    amount = plan.get("spend_yuan")
                if amount is not None and amount > rule.budget_yuan:
                    hints.append(dict(code="budget_exceeded", event_id=event.event_id, over_yuan=amount-rule.budget_yuan))
            elif isinstance(rule, Rejection) and (rule.treatment_id in plan.get("treatment_ids", [])
                                                   or rule.treatment_id == plan.get("treatment_id")):
                hints.append(dict(code="rejected_treatment", event_id=event.event_id, treatment_id=rule.treatment_id))
        return hints

    def _summary(self, scope=None, as_of_year=None):
        year = as_of_year or date.today().year
        selected = [e for e in self.records if e.valid(year) and _overlap(e.scope_summary.model_dump(), scope or {})]
        confirmed = [e for e in selected if e.status == "confirmed"]
        stale = {e.event_id for e in confirmed if (e.data_version, e.parameter_version) != (
            self.data_version, self.parameter_version)}
        conflicts = _conflicts(confirmed)
        metrics = dict(knowledge_version=self.knowledge_version, confirmed_count=len(confirmed),
                       proposed_count=sum(e.status == "proposed" for e in selected),
                       conflict_count=len(conflicts), stale_count=len(stale))
        return metrics, selected, stale, conflicts

    def render_l0_card(self, max_bytes=320, *, scope=None, as_of_year=None):
        metrics = self._summary(scope, as_of_year)[0]
        card = "<project_memory>" + canonical(metrics) + "</project_memory>"
        if len(card.encode()) > min(320, max_bytes):
            raise ValueError("记忆卡预算过小")
        return card

    def export_markdown(self, path):
        lines = ["# 项目记忆", "", "## L0 摘要", "", self.knowledge_version, "",
                 "## L1 已确认前提与冲突", "", "| 提案 | 类型 | 范围 | 有效年份 | 内容 |", "|---|---|---|---|---|"]
        for e in self.records:
            if e.status != "confirmed":
                continue
            fields = [e.event_id, e.kind, canonical(e.scope_summary.model_dump(exclude_none=True)),
                      f"{e.valid_from_year or '不限'}–{e.valid_until_year or '不限'}", canonical(e.payload.model_dump())]
            lines.append("| " + " | ".join(escape(v, quote=False).replace("|", "&#124;") for v in fields) + " |")
        lines.extend(["", *["- 冲突 " + " / ".join(c.event_ids) for c in self.detect_conflicts()],
                      "", "## L2 事件与证据", ""])
        # Four-space Markdown code blocks also neutralize embedded HTML and closing fences.
        lines.extend("    " + canonical(event) for event in self.events)
        return _atomic_export(path, "\n".join(lines) + "\n")


def check_ingress(value):
    try:
        if not _private_ingress(value):
            return
    except RecursionError:
        pass
    raise ValueError("privacy_rejected")


def _terms(text):
    for word in re.findall(r"[a-zA-Z0-9_]+|[\u3400-\u9fff]+", text.casefold()):
        yield word
        if not word.isascii():
            yield from word
            yield from (word[i:i+2] for i in range(len(word)-1))


def _replay(events, version, data_version, parameter_version):
    """A version names the state immediately after its host decision, excluding later drafts."""
    current = "kv_0000"
    records = {}
    checkpoints = {"kv_0000": {}}
    targets = {e["target_version"] for e in events if e["operation"] == "rollback"}
    history = []
    for event in events:
        if current == version:
            break
        history.append(event)
        action = event["operation"]
        if action == "propose":
            record = MemoryEvent.model_validate(event["record"])
            records[record.event_id] = record
            continue
        current = event["knowledge_version"]
        if action == "rollback":
            records = checkpoints[event["target_version"]].copy()
        else:
            for key, changes in event["changes"].items():
                records[key] = records[key].model_copy(update=changes | {"knowledge_version": current})
        if current in targets:
            checkpoints[current] = records.copy()
    if version is not None and version != current:
        raise ValueError("项目记忆版本不存在")
    return ProjectState(current, tuple(records.values()), tuple(history), data_version, parameter_version)


class ProjectMemoryStore:
    def __init__(self, state_dir, *, backend, project_id, data_version, parameter_version, artifacts=None):
        self.path = state_path(state_dir, "project_memory.sqlite3")
        self.tenant = (backend, project_id)
        self.versions = (data_version, parameter_version)
        self.artifacts = artifacts
        self.current_versions = None
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS memory_events (
                seq INTEGER PRIMARY KEY, backend TEXT NOT NULL, project_id TEXT NOT NULL,
                event_id TEXT NOT NULL UNIQUE, event_json TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS memory_tenant ON memory_events(backend,project_id,seq)")
            for action in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS memory_no_{action} BEFORE {action} ON memory_events
                            BEGIN SELECT RAISE(ABORT, 'append-only memory log'); END""")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (self._fts_table(self.tenant),)).fetchone():
                self._rebuild_all(db)

    @staticmethod
    def _fts_table(tenant):
        return "memory_fts_" + sha256(canonical(list(tenant)).encode()).hexdigest()[:16]

    def _load(self, db, version=None):
        events = [json.loads(r[0]) for r in db.execute(
            "SELECT event_json FROM memory_events WHERE backend=? AND project_id=? ORDER BY seq", self.tenant)]
        return _replay(events, version, *self.versions)

    def state(self, knowledge_version=None):
        with connect(self.path, read_only=True) as db:
            return self._load(db, knowledge_version)

    @classmethod
    def _index(cls, db, tenant, state):
        table = cls._fts_table(tenant)
        db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5(event_id UNINDEXED, terms)")
        db.execute(f"DELETE FROM {table}")
        db.executemany(f"INSERT INTO {table}(event_id,terms) VALUES (?,?)",
            [(e.event_id, " ".join(_terms(e.kind + " " + canonical(e.payload.model_dump()) + " " +
                                          canonical(e.scope_summary.model_dump(exclude_none=True)))))
             for e in state.records])

    def _rebuild_all(self, db):
        db.execute("DROP TABLE IF EXISTS memory_fts")
        tenants = set(db.execute("SELECT DISTINCT backend,project_id FROM memory_events").fetchall()) | {self.tenant}
        for tenant in sorted(tenants):
            events = [json.loads(r[0]) for r in db.execute(
                "SELECT event_json FROM memory_events WHERE backend=? AND project_id=? ORDER BY seq", tenant)]
            self._index(db, tenant, _replay(events, None, *self.versions))

    def _markdown(self, db, state):
        # A shared state directory must never merge two project snapshots in the same export.
        owner = db.execute("SELECT backend,project_id FROM memory_events ORDER BY seq LIMIT 1").fetchone()
        folder = self.path.parent
        if owner and owner != self.tenant:
            folder = folder / sha256(canonical(self.tenant).encode()).hexdigest()
            if folder.is_symlink():
                raise ValueError("禁止重定向记忆目录")
        state.export_markdown(folder / "project_memory.md")

    def rebuild_index(self):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            self._rebuild_all(db)
            self._markdown(db, self._load(db))

    def _append(self, db, event, *, export=True):
        db.execute("INSERT INTO memory_events(backend,project_id,event_id,event_json) VALUES(?,?,?,?)",
                   (*self.tenant, event["event_id"], canonical(event)))
        state = self._load(db)
        self._index(db, self.tenant, state)
        if export:
            self._markdown(db, state)
        return state

    def propose_project_memory(self, *, source_session_id, source_turn, **fields):
        check_ingress(fields)
        proposal = MemoryProposal.model_validate(fields)
        sid = session_key(source_session_id)
        for aid in proposal.source_artifact_ids:
            if not self.artifacts:
                raise ValueError("找不到证据库")
            meta = self.artifacts.meta(sid, aid)
            if (meta.backend not in (None, self.tenant[0])
                    or (meta.project_id, meta.data_version, meta.parameter_version) != (self.tenant[1], *self.versions)
                    or meta.created_turn > source_turn):
                raise ValueError("证据与当前项目、版本或轮次不符")
            self.artifacts.read(sid, aid)
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load(db)
            version = state.knowledge_version
            record = MemoryEvent(**proposal.model_dump(), event_id=new_reference("mem"),
                                 backend=self.tenant[0], project_id=self.tenant[1], data_version=self.versions[0],
                                 parameter_version=self.versions[1], source_session_id=sid, source_turn=source_turn,
                                 knowledge_version=version)
            for prior in reversed(state.records):
                pending_here = prior.status == "proposed" and prior.source_session_id == sid
                if ((prior.status == "confirmed" or pending_here) and _same_premise(prior, record)
                        and (prior.payload == record.payload or (
                            premise_grade(record.payload) and premise_grade(prior.payload) == premise_grade(record.payload)))
                        and set(record.source_artifact_ids) <= set(prior.source_artifact_ids)):
                    return prior
            self._append(db, dict(operation="propose", event_id=record.event_id, knowledge_version=version,
                                  record=record.model_dump()))
            return record

    def _govern(self, operation, *, target=None, replacement=None, target_version=None, _db=None, **audit):
        check_ingress(audit)
        if any(not isinstance(v, str) or not v.strip() or len(v) > 240 for v in audit.values()):
            raise ValueError("请提供有效的审核信息")
        with (connect(self.path) if _db is None else nullcontext(_db)) as db:
            if _db is None:
                db.execute("BEGIN IMMEDIATE")
                # A card creator needs this same memory lock. Check for the event store under
                # the lock, then let the shared host transaction re-read both ledgers.
                if operation in ("confirm", "reject") and state_path(self.path.parent, "v6_events.sqlite3").is_file():
                    db.rollback()
                    from .hitl_queue import HitlQueue
                    queue = HitlQueue(self.path.parent, backend=self.tenant[0], project_id=self.tenant[1],
                        data_version=self.versions[0], parameter_version=self.versions[1], memory=self,
                        current_versions=self.current_versions)
                    decision = queue.govern_memory(target, action="approve" if operation == "confirm" else "reject",
                        reviewer=audit.get("reviewer", "host"), reason=audit.get("reason", ""))
                    if decision and decision["timeout"]:
                        raise ValueError("关联确认请求已过期")
                    return self.state()
            state = self._load(db)
            records = {e.event_id: e for e in state.records}

            def require(key, status):
                if key not in records or records[key].status != status:
                    raise ValueError("本项目无此状态的记忆条目")
                return records[key]

            changes = {}
            if operation in ("confirm", "reject"):
                draft = require(target, "proposed")
                changes[target] = {"status": "confirmed" if operation == "confirm" else "rejected"}
                if operation == "confirm" and (isinstance(draft.payload, Budget) or premise_grade(draft.payload)):
                    for old in state.records:
                        if old.status == "confirmed" and _same_premise(old, draft):
                            changes[old.event_id] = {"status": "superseded"}
                            changes[target]["supersedes_id"] = old.event_id
            elif operation == "supersede":
                old, new = require(target, "confirmed"), require(replacement, "confirmed")
                if (target == replacement or new.supersedes_id or old.slot() != new.slot() or
                        not _overlap(old.scope_summary.model_dump(), new.scope_summary.model_dump())):
                    raise ValueError("替代条目须属于同一槽位且范围相交")
                changes[target] = {"status": "superseded"}
                changes[replacement] = {"supersedes_id": target}
            elif operation == "consolidate":
                def fingerprint(e):
                    return canonical([e.kind, e.payload.model_dump(), e.scope_summary.model_dump(), e.valid_from_year,
                                      e.valid_until_year, e.data_version, e.parameter_version, sorted(e.source_artifact_ids)])
                seen = {fingerprint(e) for e in state.records if e.status == "confirmed"}
                for e in state.records:
                    if e.status != "proposed":
                        continue
                    key = fingerprint(e)
                    if key in seen or (e.valid_until_year and e.valid_until_year < date.today().year):
                        changes[e.event_id] = {"status": "archived"}
                    seen.add(key)
            elif operation == "rollback":
                if not target_version:
                    raise ValueError("请指定目标版本")
                self._load(db, target_version)
            else:
                raise ValueError("未知治理操作")
            version = f"kv_{int(state.knowledge_version[3:])+1:04d}"
            event = dict(operation=operation, event_id="gov_" + uuid4().hex, backend=self.tenant[0],
                         project_id=self.tenant[1], changes=changes, knowledge_version=version, **audit)
            if target_version:
                event["target_version"] = target_version
            return self._append(db, event, export=_db is None)

    def confirm_memory(self, event_id, reviewer, *, _db=None):
        return self._govern("confirm", target=event_id, reviewer=reviewer, _db=_db)

    def reject_memory(self, event_id, reason, *, _db=None):
        return self._govern("reject", target=event_id, reason=reason, _db=_db)

    def supersede_memory(self, old_id, new_id):
        return self._govern("supersede", target=old_id, replacement=new_id)

    def consolidate_memory(self):
        return self._govern("consolidate")

    def rollback_memory_version(self, target_version):
        return self._govern("rollback", target_version=target_version)

    def search_project_memory(self, *, scope=None, **options):
        query = MemoryQuery.model_validate(options)
        with connect(self.path, read_only=True) as db:
            db.execute("BEGIN")
            state = self._load(db)
            metrics, selected, stale, conflicts = state._summary(scope, query.as_of_year)
            metrics["as_of_year"] = query.as_of_year
            if query.query.strip():
                words = list(dict.fromkeys(_terms(query.query)))
                expr = " OR ".join(f'"{word}"*' for word in words)
                table = self._fts_table(self.tenant)
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone()
                hits = [r[0] for r in db.execute(
                    f"SELECT event_id FROM {table} WHERE {table} MATCH ? ORDER BY rank, rowid DESC", (expr,)
                )] if expr and exists else []
                by_id = {e.event_id: e for e in selected}
                selected = [by_id[k] for k in hits if k in by_id]
            else:
                selected.reverse()
        rows = []
        for e in selected:
            if (query.kind and query.kind != e.kind or query.status not in ("all", e.status)
                    or not query.include_stale and e.event_id in stale):
                continue
            rows.append(self.view(e, e.event_id in stale, any(e.event_id in c.event_ids for c in conflicts)))
            if len(rows) >= query.top_k:
                break
        issues = []
        if stale:
            issues.append(dict(code="stale_project_memory", message="数据或参数已升版，相关前提需复核。"))
        if conflicts:
            issues.append(dict(code="memory_conflict", message="存在相互冲突的已确认前提，请明确采用口径。"))
        return DomainResult(rows, metrics, knowledge_kind="project_memory", issues=issues)

    @staticmethod
    def view(event, stale=False, conflict=False):
        data = event.payload.model_dump()
        # A note or a reason is only shown as escaped local text. Numeric premises stay executable.
        public = {k: data[k] for k in ("unit_price_yuan_m2", "budget_yuan", "horizon_years", "fiscal_year",
                                       "metric", "min_score") if k in data}
        for key in ("treatment_id", "canonical_meaning", "score_version", "unit", "highway_grade", "reason_code"):
            if key in data and public_knowledge_value(key, data[key]):
                public[key] = data[key]
        return dict(event_id=event.event_id, status=event.status, kind=event.kind, knowledge_kind="project_memory",
                    knowledge_version=event.knowledge_version, valid_from_year=event.valid_from_year,
                    valid_until_year=event.valid_until_year, stale=stale, conflict=conflict,
                    premise=public, text=untrusted_source(canonical(data), event.event_id, "project_memory"),
                    scope_summary=event.scope_summary.model_dump(exclude_none=True),
                    source_session_id=event.source_session_id, source_turn=event.source_turn,
                    source_artifact_ids=event.source_artifact_ids)
