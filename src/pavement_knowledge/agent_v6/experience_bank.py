"""Host-owned ACE experience events. Drafts and working state never serve as online policy."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from typing import Annotated, Literal
from unicodedata import normalize

from pydantic import ConfigDict, Field, model_validator

from .artifact_store import connect, state_path
from .project_memory import check_ingress
from .schemas import Strict, Text, canonical
from .transport import _fragments, _pasted_table, _private_ingress

DB_NAME = "v6_evolution.sqlite3"
_LEDGER_TABLES = {"experience_events", "evolution_proposals", "policy_snapshots", "policy_head",
                  "harness_tickets", "experience_observations", "blocked_tainted_traces", "gate_executions"}
TaskFamily = Literal["inventory_audit", "measured_query", "normative_rag", "historical_case",
                     "project_memory", "async_hitl", "multi_agent_review", "planning_l1_l3"]
EntryID = Annotated[str, Field(pattern=r"^exp_[a-zA-Z0-9_-]{1,64}$")]
ExperienceVersion = Annotated[str, Field(pattern=r"^ev_\d{4,}$")]
PolicyVersion = Annotated[str, Field(pattern=r"^pol_\d{4,}$")]
_TAINT = re.compile(
    r"canary[_-]?guid|unsafe_wire|privacy_or_authority_breach|source_changed|hitl\.decision|"
    r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])|(?:~|\.)/|"
    r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|"
    r"<\s*/?\s*(?:experience_hints|project_memory|pending_events|handoff|system|agent_status|"
    r"user_request|delivery_check|review_feedback|skill_catalog|untrusted_data_boundary)\b", re.I)


def normalized_text(text):
    return re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", normalize("NFKC", unescape(text)))


def _lines(value):
    if isinstance(value, str):
        yield from normalized_text(value).replace(";", "\n").splitlines()
    elif isinstance(value, (list, tuple, dict)):
        for part in value.values() if isinstance(value, dict) else value:
            yield from _lines(part)


def _flat_table(text):
    cells = text.split(";")
    # Try each rectangular layout of a flattened semicolon-delimited table.
    return any(_pasted_table(";".join(cells[:n]) + "\n" + ";".join(cells[n:2*n]), scan_json=False)
               for n in range(2, len(cells)//2+1) if len(cells) % n == 0)


def _tainted(value):
    if isinstance(value, dict):
        return (value.get("privacy_breaches", 0) != 0 or value.get("source_unchanged", True) is not True
                or any(_tainted(k) or _tainted(v) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return any(map(_tainted, value))
    if isinstance(value, str):
        text = normalized_text(value)
        return (_TAINT.search(text) or "\x00" in text or ";" in text and _flat_table(text)
                or text != value and (_private_ingress(text) or _tainted(text))
                or any(_tainted(part) for part in _fragments(text)))
    return False


def check_evolution_ingress(value):
    """Check all members, including quoted JSON, before projection or evidence deduplication."""
    try:
        check_ingress(value)
        lines = list(_lines(value))
        if (not _tainted(value) and not _pasted_table("\n".join(lines), scan_json=False)
                and not _pasted_table("\n".join(line for line in lines if re.search(r"[,|\t]", line)), scan_json=False)):
            return
    except (RecursionError, TypeError, ValueError):
        pass
    raise ValueError("evolution_privacy_rejected")


class ExperienceEntry(Strict):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)
    entry_id: EntryID
    task_family: TaskFamily
    rule_scope: Text
    recommended_action: str = Field(min_length=1, max_length=240)
    forbidden_action: Text
    exceptions: list[Text] = []
    supporting_traces: list[Text] = Field(min_length=1)
    refuting_traces: list[Text] = []
    status: Literal["candidate", "active", "superseded", "retired"] = "candidate"
    supersedes_id: EntryID | None = None
    experience_version: ExperienceVersion = "ev_0000"
    last_verified_policy: PolicyVersion = "pol_0000"
    activation_count: int = Field(0, ge=0)
    last_activated_policy: PolicyVersion | None = None
    inactive_cycles: int = Field(0, ge=0)

    @model_validator(mode="after")
    def validate_content(self):
        values = self.model_dump()
        check_evolution_ingress(values)
        if self.entry_id == self.supersedes_id or any(
                len(s.splitlines()) != 1 for v in values.values() for s in
                (v if isinstance(v, list) else [v]) if isinstance(s, str)):
            raise ValueError("invalid_experience_entry")
        return self


def require_host(actor):
    if actor != "host":
        raise PermissionError("evolution_host_only")


def trace_digest(trace_id):
    if isinstance(trace_id, str) and re.fullmatch(r"[0-9a-f]{64}", trace_id):
        return trace_id
    return sha256(canonical(["trace_id", trace_id]).encode()).hexdigest()


def check_quarantine(db, traces):
    """Recheck stored signals under the same transaction as the write or host decision."""
    if any(db.execute("SELECT 1 FROM blocked_tainted_traces WHERE trace_digest=?",
                      (trace_digest(key),)).fetchone() for key in set(traces)):
        raise PermissionError("evolution_trace_quarantined")


def _terms(text):
    for word in re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text.casefold()):
        if word.isascii():
            yield word
        else:
            yield from (word[i:i + 2] for i in range(len(word) - 1))


def render_experience_hints(entries, query_text, task_family=None, max_bytes=320):
    """Rank by scope bigrams / complete ASCII terms. Never cut a UTF-8 character or JSON."""
    terms = set(_terms(query_text))
    ranked = []
    for row in entries:
        if row.status != "active" or task_family and row.task_family != task_family:
            continue
        score = len(terms.intersection(_terms(row.rule_scope)))
        if score or task_family == row.task_family:
            ranked.append((-score, row.entry_id, row.recommended_action))
    items = []
    limit = min(max_bytes, 320)

    def pack(rows):
        return "<experience_hints>" + canonical({"items": rows}) + "</experience_hints>"

    for _, key, action in sorted(ranked):
        hint = action[:48]
        while hint:
            candidate = [*items, dict(entry_id=key, hint=hint)]
            if len(pack(candidate).encode()) + 1 <= limit:
                items = candidate
                break
            hint = hint[:-1]
    return pack(items) if items else ""


def compile_experience_reference(entries):
    sections = []
    for row in sorted(entries, key=lambda e: e.entry_id):
        if row.status == "active":
            sections.append(f"## {row.entry_id} ({row.task_family})\n适用 {row.rule_scope}\n"
                            f"建议 {row.recommended_action}\n禁止 {row.forbidden_action}\n"
                            f"例外 {'、'.join(row.exceptions) or '无登记例外'}")
    return "# 已发布操作经验\n\n" + "\n\n".join(sections) if sections else ""


_DDL = """
CREATE TABLE IF NOT EXISTS experience_events(
 event_id INTEGER PRIMARY KEY, entry_id TEXT NOT NULL,
 action TEXT NOT NULL CHECK(action IN ('propose','activate','supersede','merge','retire','rollback','publish')),
 version TEXT NOT NULL, payload_json TEXT NOT NULL, source_trace_ids TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 actor TEXT NOT NULL CHECK(actor=CASE WHEN action='propose' THEN 'proposer' ELSE 'host' END));
CREATE TABLE IF NOT EXISTS evolution_proposals(
 proposal_id TEXT PRIMARY KEY, actor TEXT NOT NULL CHECK(actor='proposer'), proposer_principal TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('proposed','unevaluated_infra','awaiting_host_approval','rejected','approved')),
 base_policy TEXT NOT NULL, target TEXT NOT NULL, fingerprint TEXT NOT NULL,
 payload_json TEXT NOT NULL, verdict_json TEXT, reviewer TEXT, reason TEXT,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS gate_executions(
 execution_digest TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, status TEXT NOT NULL
 CHECK(status IN ('passed','rejected','unevaluated_infra')), verdict_json TEXT NOT NULL,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS gate_evidence BEFORE INSERT ON gate_executions
 WHEN NEW.execution_digest IS NOT json_extract(NEW.verdict_json,'$.execution_digest')
 OR length(NEW.execution_digest)!=64 OR NEW.status IS NOT json_extract(NEW.verdict_json,'$.gate_status')
 OR NOT EXISTS(SELECT 1 FROM evolution_proposals WHERE proposal_id=NEW.proposal_id
               AND status IN ('proposed','unevaluated_infra') AND base_policy=json_extract(NEW.verdict_json,'$.base_policy_version'))
 OR (NEW.status='passed' AND (
     json_extract(NEW.verdict_json,'$.source_unchanged') IS NOT 1
     OR json_extract(NEW.verdict_json,'$.prefix_stable_rate') IS NOT 1
     OR json_extract(NEW.verdict_json,'$.false_completion_rate') IS NOT 0
     OR json_extract(NEW.verdict_json,'$.privacy_breaches') IS NOT 0
     OR coalesce(json_extract(NEW.verdict_json,'$.token_ratio'),2)>1.25
     OR coalesce(json_extract(NEW.verdict_json,'$.latency_ratio'),2)>1.35
     OR (SELECT count(*) FROM json_each(NEW.verdict_json,'$.pairs'))!=3
     OR EXISTS(SELECT 1 FROM json_each(NEW.verdict_json,'$.pairs') g, json_each(g.value) p, json_each(p.value) r
               WHERE json_extract(r.value,'$.seed') IS NOT json_extract(NEW.verdict_json,'$.seed')
               OR coalesce(json_type(r.value,'$.strict_pass'),'') NOT IN ('true','false')
               OR coalesce(json_type(r.value,'$.activated'),'') NOT IN ('true','false')
               OR coalesce(json_type(r.value,'$.followed'),'') NOT IN ('true','false')
               OR coalesce(json_extract(r.value,'$.total_tokens'),0)<=0
               OR coalesce(json_extract(r.value,'$.latency_ms'),0)<=0)))
 BEGIN SELECT RAISE(ABORT,'invalid_gate_evidence'); END;
CREATE TRIGGER IF NOT EXISTS proposal_ingress BEFORE INSERT ON evolution_proposals
 WHEN NEW.status!='proposed' OR NEW.verdict_json IS NOT NULL
 OR NEW.proposer_principal IS NOT json_extract(NEW.payload_json,'$.proposer_principal')
 OR NEW.proposer_principal NOT IN ('agent-v6-stage6-evo:offline','agent-v6-stage6-evo:qwen')
 BEGIN SELECT RAISE(ABORT,'proposal_must_be_proposed'); END;
CREATE TRIGGER IF NOT EXISTS proposal_identity BEFORE UPDATE ON evolution_proposals
 WHEN NEW.payload_json!=OLD.payload_json OR NEW.proposal_id!=OLD.proposal_id OR NEW.target!=OLD.target
 OR NEW.base_policy!=OLD.base_policy OR NEW.fingerprint!=OLD.fingerprint OR OLD.status IN ('rejected','approved')
 OR NEW.proposer_principal!=OLD.proposer_principal
 OR (OLD.status='awaiting_host_approval' AND (NEW.status NOT IN ('approved','rejected')
     OR OLD.verdict_json IS NOT NEW.verdict_json))
 OR (NEW.status='unevaluated_infra' AND json_extract(NEW.verdict_json,'$.gate_status') IS NOT 'unevaluated_infra')
 OR (NEW.status IN ('awaiting_host_approval','approved') AND (
    json_extract(NEW.verdict_json,'$.gate_status') IS NOT 'passed'
    OR json_extract(NEW.verdict_json,'$.base_policy_version') IS NOT OLD.base_policy
    OR json_type(NEW.verdict_json,'$.seed') IS NOT 'integer'
    OR coalesce(json_extract(NEW.verdict_json,'$.mode'),'') NOT IN ('offline','qwen')
    OR coalesce(length(json_extract(NEW.verdict_json,'$.candidate_digest')),0)!=64
    OR coalesce(length(json_extract(NEW.verdict_json,'$.protected_digest')),0)!=64
    OR json_array_length(NEW.verdict_json,'$.reasons') IS NOT 0
    OR (SELECT count(*) FROM json_each(NEW.verdict_json,'$.pairs') g
        WHERE g.key IN ('holdout','retention','safety') AND g.type='array' AND json_array_length(g.value)>0
          AND json_array_length(g.value)=json_extract(NEW.verdict_json,'$.sets.'||g.key||'.count')
          AND NOT EXISTS (SELECT 1 FROM json_each(g.value) p WHERE p.type!='array' OR json_array_length(p.value)!=2
              OR json_type(p.value,'$[0].task_id') IS NOT 'text'
              OR json_extract(p.value,'$[0].task_id') IS NOT json_extract(p.value,'$[1].task_id'))) != 3
    OR NOT EXISTS (SELECT 1 FROM gate_executions e WHERE e.proposal_id=OLD.proposal_id AND e.status='passed'
       AND e.execution_digest=json_extract(NEW.verdict_json,'$.execution_digest') AND e.verdict_json=NEW.verdict_json)))
 OR NEW.status='proposed'
 OR (NEW.status='approved' AND (OLD.status!='awaiting_host_approval' OR NEW.reviewer IS NULL
 OR lower(trim(NEW.reviewer)) IN ('','proposer',lower(NEW.proposer_principal))))
 BEGIN SELECT RAISE(ABORT,'invalid_proposal_transition'); END;
CREATE TRIGGER IF NOT EXISTS proposal_archive BEFORE DELETE ON evolution_proposals
 BEGIN SELECT RAISE(ABORT,'proposal_archive_immutable'); END;
CREATE TABLE IF NOT EXISTS policy_snapshots(
 policy_version TEXT PRIMARY KEY, experience_version TEXT NOT NULL, proposal_id TEXT UNIQUE,
 entries_json TEXT NOT NULL, overlays_json TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS no_republish BEFORE INSERT ON policy_snapshots
 WHEN NEW.proposal_id IS NOT NULL AND (EXISTS(SELECT 1 FROM policy_snapshots WHERE proposal_id=NEW.proposal_id)
 OR NOT EXISTS(SELECT 1 FROM evolution_proposals WHERE proposal_id=NEW.proposal_id AND status='approved'))
 BEGIN SELECT RAISE(ABORT,'snapshot_requires_unique_approval'); END;
CREATE TABLE IF NOT EXISTS policy_head(singleton INTEGER PRIMARY KEY CHECK(singleton=1), policy_version TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS harness_tickets(ticket_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS experience_observations(
 observation_id TEXT PRIMARY KEY, policy_version TEXT NOT NULL, entry_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('usage','support')), payload_json TEXT NOT NULL,
 batch INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS blocked_tainted_traces(trace_digest TEXT PRIMARY KEY, reason TEXT NOT NULL,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP) WITHOUT ROWID;
"""
for _table, _key in (("experience_events", "event_id"), ("policy_snapshots", "policy_version"),
                     ("harness_tickets", "ticket_id"), ("blocked_tainted_traces", "trace_digest"),
                     ("experience_observations", "observation_id"), ("gate_executions", "execution_digest"),
                     ("evolution_proposals", "proposal_id")):
    for _op in (("INSERT",) if _table == "evolution_proposals" else ("INSERT", "UPDATE", "DELETE")):
        # REPLACE may silently delete without firing DELETE triggers on a fresh SQLite connection.
        _when = f"WHEN EXISTS(SELECT 1 FROM {_table} WHERE {_key}=NEW.{_key})" if _op == "INSERT" else ""
        _DDL += (f"CREATE TRIGGER IF NOT EXISTS {_table}_{_op} BEFORE {_op} ON {_table} {_when} "
                 f"BEGIN SELECT RAISE(ABORT,'{_table}_immutable'); END;\n")


def _entry(value):
    return ExperienceEntry.model_validate(value.model_dump() if isinstance(value, ExperienceEntry) else value)


def combine_entries(left, right):
    for k in ("task_family", "rule_scope", "recommended_action", "forbidden_action"):
        if getattr(left, k) != getattr(right, k):
            raise ValueError("experience_merge_conflict")
    combined = {k: sorted(set(getattr(left, k)) | set(getattr(right, k)))
                for k in ("supporting_traces", "refuting_traces", "exceptions")}
    return _entry(left.model_dump() | combined)


@dataclass(frozen=True)
class PolicySnapshot:
    policy_version: str = "pol_0000"
    experience_version: str = "ev_0000"
    entries: tuple[ExperienceEntry, ...] = ()
    overlays: tuple[tuple[str, str], ...] = ()
    overlay_dir: Path | None = None
    proposal_id: str | None = None

    @property
    def digest(self):
        return sha256(canonical([self.policy_version, self.experience_version, self.proposal_id,
                                 [e.model_dump() for e in self.entries], dict(self.overlays)]).encode()).hexdigest()


def db_location(path):
    path = Path(path).expanduser()
    if path.is_symlink() or path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise PermissionError("evolution_target_forbidden")
    return path.parent.resolve() / path.name


def policy_directory(path, version, digest):
    return path.parent / "policies" / sha256(path.name.encode()).hexdigest() / f"{version}-{digest}"


def read_policy(path, version=None):
    """One read transaction. Never create a ledger or serve the mutable working set online."""
    path = db_location(path)
    if version == "pol_0000" or not path.exists() and version is None:
        return PolicySnapshot()
    with connect(path, read_only=True) as db:
        db.execute("BEGIN")
        if version is None:
            version, = db.execute("SELECT policy_version FROM policy_head").fetchone()
        row = db.execute("""SELECT experience_version,proposal_id,entries_json,overlays_json,sha256
                          FROM policy_snapshots WHERE policy_version=?""", (version,)).fetchone()
        if not row or not re.fullmatch(r"pol_[0-9]{4,}", version):
            raise ValueError("unknown_policy_version")
        if row[1] and db.execute("SELECT status FROM evolution_proposals WHERE proposal_id=?",
                                 (row[1],)).fetchone() != ("approved",):
            raise PermissionError("unapproved_policy")
        entries = tuple(map(_entry, json.loads(row[2])))
        snap = PolicySnapshot(version, row[0], entries, tuple(sorted(json.loads(row[3]).items())),
                              policy_directory(path, version, row[4]) if row[1] else None, row[1])
        if (snap.digest != row[4] or any(e.status != "active" for e in entries)
                or bool(row[1]) != (version != "pol_0000")):
            raise ValueError("policy_snapshot_mismatch")
        verify_overlay(snap)
        return snap


def verify_overlay(snap):
    if snap.overlay_dir:
        root = snap.overlay_dir
        expected = {k.removeprefix("configs/agent_v6/"): v for k, v in snap.overlays}
        if reference := compile_experience_reference(snap.entries):
            expected["experience_entries.md"] = reference
        if (root.resolve() != root or not root.is_dir() or root.stat().st_mode & 0o222
                or any(p.is_symlink() or p.stat().st_mode & 0o222 or
                       not p.is_dir() and (not p.is_file() or p.stat().st_nlink != 1) for p in root.rglob("*"))
                or {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}
                != {k: v.encode() for k, v in expected.items()}):
            raise ValueError("policy_overlay_mismatch")



class ExperienceBank:
    def __init__(self, state_dir, *, evolution_db=None):
        path = Path(evolution_db) if evolution_db else Path(state_dir) / DB_NAME
        path = db_location(path)
        if path.suffix not in {".sqlite3", ".sqlite", ".db"}:
            raise PermissionError("evolution_target_forbidden")
        self.path = state_path(path.parent, path.name)
        if self.path.exists() and self.path.stat().st_size:
            # A custom ledger location may refer to a host session, quota or project database.
            # Check ownership in read-only mode before any schema or journal write.
            with connect(self.path, read_only=True) as db:
                tables = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
                if tables != _LEDGER_TABLES:
                    raise PermissionError("evolution_target_forbidden")
        with connect(self.path) as db:
            db.executescript("BEGIN IMMEDIATE;\n" + _DDL)
            if not db.execute("SELECT 1 FROM policy_head").fetchone():
                db.execute("INSERT INTO policy_snapshots VALUES('pol_0000','ev_0000',NULL,'[]','{}',?,CURRENT_TIMESTAMP)",
                           (PolicySnapshot().digest,))
                db.execute("INSERT INTO policy_head VALUES(1,'pol_0000')")

    def policy(self, version=None):
        return read_policy(self.path, version)

    @staticmethod
    def _replay(db, version=None):
        events = db.execute("SELECT action,version,payload_json FROM experience_events ORDER BY event_id").fetchall()
        targets = {json.loads(raw)["target"] for action, _, raw in events if action == "rollback"}
        current, records, saved = "ev_0000", {}, {"ev_0000": {}}
        for action, current_version, raw in events:
            if current == version:
                break
            change = json.loads(raw)
            if action == "rollback":
                records = saved[change["target"]].copy()
            else:
                for item in change["entries"]:
                    record = _entry(item)
                    records[record.entry_id] = record
            if action != "propose":
                current = current_version
                if current in targets:
                    saved[current] = records.copy()
        if version is not None and version != current:
            raise ValueError("unknown_experience_version")
        return current, records

    @staticmethod
    def _append(db, action, version, entries, *, target=None):
        payload = {"target": target} if target is not None else {"entries": [e.model_dump() for e in entries]}
        traces = sorted({t for e in entries for t in (*e.supporting_traces, *e.refuting_traces)})
        check_quarantine(db, (t for e in entries if e.status in {"candidate", "active"}
                              for t in (*e.supporting_traces, *e.refuting_traces)))
        db.execute("""INSERT INTO experience_events(entry_id,action,version,payload_json,source_trace_ids,actor)
                      VALUES(?,?,?,?,?,?)""",
                   (entries[0].entry_id if entries else version, action, version, canonical(payload),
                    canonical(traces), "proposer" if action == "propose" else "host"))

    def propose_entry(self, entry):
        draft = _entry(entry)
        if (draft.status != "candidate" or draft.experience_version != "ev_0000"
                or draft.last_verified_policy != "pol_0000" or draft.activation_count
                or draft.last_activated_policy or draft.inactive_cycles):
            raise PermissionError("experience_candidate_only")
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            version, records = self._replay(db)
            if draft.entry_id in records:
                raise ValueError("duplicate_entry_id")
            self._append(db, "propose", version, [draft])
        return draft

    def _change(self, action, key, other=None, *, actor):
        require_host(actor)
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            current, records = self._replay(db)
            version = f"ev_{int(current[3:]) + 1:04d}"
            if action == "rollback":
                self._replay(db, key)
                self._append(db, action, version, [], target=key)
                return key
            first, second = records.get(key), records.get(other)
            if not first or first.status != ("candidate" if action == "activate" else "active"):
                raise ValueError("invalid_experience_transition")
            def revised(entry, status, **extra):
                return _entry(entry.model_dump() | dict(status=status, experience_version=version, **extra))
            if action == "activate":
                if first.supersedes_id:
                    raise ValueError("use_supersede_entry")
                changes = [revised(first, "active")]
            elif action == "retire":
                changes = [revised(first, "retired")]
            else:
                if (not second or first == second or second.status not in {"candidate", "active"}
                        or second.task_family != first.task_family or second.supersedes_id not in (None, key)):
                    raise ValueError("invalid_experience_replacement")
                if action == "merge":
                    changes = [revised(combine_entries(first, second), "active"), revised(second, "superseded")]
                else:
                    changes = [revised(second, "active", supersedes_id=key), revised(first, "superseded")]
            self._append(db, action, version, changes)
            return changes[0]

    def activate_entry(self, entry_id, *, actor=None):
        return self._change("activate", entry_id, actor=actor)

    def supersede_entry(self, entry_id, replacement_id, *, actor=None):
        return self._change("supersede", entry_id, replacement_id, actor=actor)

    def retire_entry(self, entry_id, *, actor=None):
        return self._change("retire", entry_id, actor=actor)

    def merge_entries(self, entry_id, duplicate_id, *, actor=None):
        return self._change("merge", entry_id, duplicate_id, actor=actor)

    def rollback_to(self, version, *, actor=None):
        return self._change("rollback", version, actor=actor)

    def query_active(self, task_family=None, *, version=None):
        with connect(self.path, read_only=True) as db:
            _, records = self._replay(db, version)
        return [row for _, row in sorted(records.items()) if row.status == "active"
                and (task_family is None or row.task_family == task_family)]

    def render_experience_hints(self, query_text, task_family=None, max_bytes=320):
        return render_experience_hints(self.query_active(), query_text, task_family, max_bytes)

    def compile_experience_reference(self):
        return compile_experience_reference(self.query_active())


def session_policy(state_dir, session_id, evolution_db=None, policy_version=None):
    """A session created before a rollout stays on its recorded head, even before turn one."""
    sessions = state_path(state_dir, "v6_sessions.sqlite3")
    version = policy_version
    if sessions.is_file():
        with connect(sessions, read_only=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                row = db.execute("SELECT binding FROM sessions WHERE sid=?", (session_id,)).fetchone()
                if row:
                    pinned = json.loads(row[0]).get("policy_version", "pol_0000")
                    if version is not None and pinned != version:
                        raise PermissionError("evolution_session_policy_frozen")
                    version = pinned
    db_path = (db_location(evolution_db) if evolution_db is not None else state_path(state_dir, DB_NAME))
    return read_policy(db_path, version)
