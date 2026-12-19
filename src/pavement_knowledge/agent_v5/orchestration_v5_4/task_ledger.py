"""Session-scoped references, exact scenario arithmetic and local optimistic concurrency."""
from contextlib import closing, contextmanager
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import json
import re
import sqlite3
from unicodedata import normalize
import zlib

from ..agentic_v5_3.candidate_store import Candidate, CandidateStore
from ..agentic_v5_3.schemas import CandidateSummary, PlanningMission
from ..decision_loop_v1.review import signature
from .context_builder import encode
from .preflight import isolated
from .schemas import ConstraintRecord, PendingParameterWrite, TaskLedgerV5_4, TurnResult
from .tracing import digest


class VersionConflict(ValueError):
    """No retry against different project state or a superseded checkpoint."""


def classify_edit(fields, *, pruned=False):
    display = {"sort","order","page","page_size","display_granularity","display_threshold"}
    return "Reuse" if set(fields) <= display and not pruned else "Recompute"


def edit_target(expression):
    """Bind the operation to its nearest named budget field before doing arithmetic."""
    text = normalize("NFKC",expression)
    operation = re.search(r"下调|降低|减少|调低|削减|压减|上调|增加|提高",text)
    if not operation:
        return None
    totals = ("总额","总预算","总投资","总控")
    annual = ("年度预算","年度上限","逐年上限","年度投资","每年预算","各年上限")
    before,after = text[:operation.start()],text[operation.end():]
    fields = {**dict.fromkeys(totals,"total_yuan"),**dict.fromkeys(annual,"annual_yuan")}
    matches = [(before.rfind(label),field) for label,field in fields.items() if label in before]
    if matches:
        return max(matches)[1]
    matches = [(after.find(label),field) for label,field in fields.items() if label in after]
    return min(matches)[1] if matches else None


def _percent_number(value):
    """A bounded literal percentage. No implicit unit or amount conversion."""
    if value[0].isdecimal():
        return Decimal(value)
    digits = "零一二三四五六七八九"
    if "十" not in value:
        return Decimal(digits.index(value))
    tens,units = value.split("十")
    return Decimal(10*(digits.index(tens) if tens else 1)+(digits.index(units) if units else 0))


def relative_ratio(expression):
    text = normalize("NFKC",expression)
    numeral = r"[一二三四五六七八九]"
    matches = list(re.finditer(r"(下调|降低|减少|调低|削减|压减|上调|增加|提高)\s*了?\s*"
                              r"(?:(?:五年)?(?:总预算|总投资|总额|总控|年度上限|年度预算)\s*)?"
                              rf"(?:(\d+(?:\.\d+)?)\s*%|({numeral}|\d)\s*成|"
                              rf"百分之(\d+(?:\.\d+)?|{numeral}?十{numeral}?|{numeral}))"
                              rf"(?![.\d十百{numeral[1:-1]}])",text))
    if len(matches) != 1:
        raise ValueError("请明确一项相对变化的方向与比例")
    match = matches[0]
    fraction = _percent_number(match[3])/10 if match[3] else _percent_number(match[2] or match[4])/100
    ratio = Decimal(1) + (fraction if match[1] in {"上调","增加","提高"} else -fraction)
    if ratio <= 0 or fraction <= 0:
        raise ValueError("相对调整后总额必须为正")
    return ratio


def relative_change(total_yuan, expression):
    total = Decimal(str(total_yuan))
    if not total.is_finite() or total <= 0:
        raise ValueError("需要已确认的正数总额")
    return float((total * relative_ratio(expression)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def guard_form(initial, edits):
    """Keep the original mandate outside the mutually exclusive editor controls."""
    form = deepcopy(initial) | deepcopy(edits)
    for k in ("mandate","scope","route_id","project_id","baseline","base_candidate_id","comparison_basis"):
        if k in initial:
            form[k] = deepcopy(initial[k])
        else:
            form.pop(k, None)
    mode = form.get("mode")
    if mode not in {"annual","five_year"}:
        raise ValueError("请选择年度或五年预算")
    hidden = ("annual_yuan","total_yuan") if mode == "annual" else ("budget_yuan",)
    for k in hidden:
        form.pop(k,None)
    return form


def project_constraints(meta, *, confirmed=False):
    if meta.parameters is None:
        return []
    p = meta.parameters
    values = dict(total_yuan=p.planning.total_yuan, annual_yuan=p.planning.annual_yuan, budget_yuan=p.budget_yuan,
                  metric=p.planning.metric, strategy=p.planning.strategy, decay_model=p.planning.decay_model)
    return [ConstraintRecord(field=k,value=v,unit="元" if k.endswith("yuan") else None,source_version=meta.parameter_version,
              provenance="unknown" if not confirmed or v is None or isinstance(v,list) and all(x is None for x in v)
              else "project_confirmed") for k,v in values.items()]


def check_resume(ledger, meta, body):
    cp = ledger.checkpoint
    pending = ledger.pending_write
    if pending and pending.request_hash != digest(body.model_dump()):
        raise VersionConflict("已有参数请求待核实，请使用原确认卡、幂等键和参数")
    saved = pending is not None and meta.parameter_version == pending.target_version
    if pending and not saved and meta.parameter_version != body.expected_version:
        raise VersionConflict("参数写入结果待核实，当前版本既非原版本也非预期版本，请人工核对")
    if (not cp or cp.checkpoint_id != body.checkpoint_id or body.expected_version != cp.expected_version
            or (not saved and cp.expected_version != meta.parameter_version)
            or ledger.parameter_version not in (cp.expected_version, meta.parameter_version)
            or ledger.data_version != meta.data_version or ledger.project_id != meta.project_id):
        raise VersionConflict("项目参数或确认卡已更新，请重新核对")
    if body.choice not in cp.choices:
        raise ValueError("此确认卡不支持该操作")
    if (body.parameters is not None) != (body.choice == "confirm_parameters"):
        raise ValueError("只有参数确认可以保存项目参数")
    variant = body.choice=="solve_constrained_variant"
    if body.excluded_treatments and body.choice != "exclude_treatment" and not variant:
        raise ValueError("只在分支试算中选择排除工法")
    if (body.investment_yuan is not None or body.priority) and not variant:
        raise ValueError("资金及优先级只能用于明确提交的约束试算")
    if body.hold_spending_of and not (variant or body.choice=="hold_spending"):
        raise ValueError("本次操作不能附带支出限制")
    if variant and not (body.investment_yuan or body.priority or body.hold_spending_of or body.excluded_treatments):
        raise ValueError("请指定本次试算条件")
    if body.candidate_id is not None and body.candidate_id != cp.candidate_id:
        raise ValueError("候选与待确认方案不一致")
    return saved


class LedgerStore:
    def __init__(self, path):
        self.path = isolated(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS tasks(sid TEXT PRIMARY KEY, revision INTEGER, state TEXT, trajectory TEXT);
                CREATE TABLE IF NOT EXISTS receipts(sid TEXT, dedupe_key TEXT, request_hash TEXT, response TEXT,
                                                    PRIMARY KEY(sid,dedupe_key));
                CREATE TABLE IF NOT EXISTS history(sid TEXT, revision INTEGER, response TEXT, PRIMARY KEY(sid,revision));
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=60)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def load(self, sid, *, db=None):
        if db is None:
            with closing(sqlite3.connect(self.path)) as conn:
                return self.load(sid,db=conn)
        row = db.execute("SELECT state,trajectory FROM tasks WHERE sid=?",(sid,)).fetchone()
        return (TaskLedgerV5_4.model_validate_json(row[0]),json.loads(row[1])) if row else (None,None)

    def previous(self, db, sid, body):
        row = db.execute("SELECT request_hash,response FROM receipts WHERE sid=? AND dedupe_key=?",
                         (sid,body.dedupe_key)).fetchone()
        if row:
            if row[0] != digest(body.model_dump()):
                raise VersionConflict("幂等键已经绑定到另一项操作")
            return TurnResult.model_validate_json(row[1])

    def reserve_write(self, db, ledger, body, target_version):
        # No turn is delivered here. A separate durable transaction must precede the file effect.
        ledger.pending_write = PendingParameterWrite(request_hash=digest(body.model_dump()), target_version=target_version)
        row = db.execute("UPDATE tasks SET state=? WHERE sid=? AND revision=?",
                         (ledger.model_dump_json(), ledger.session_id, ledger.revision))
        if row.rowcount != 1:
            raise VersionConflict("登记参数请求时会话已更新")

    def commit(self, db, ledger, ctx, response, body=None):
        sid, expected = ledger.session_id, ledger.revision
        if body and body.choice == "confirm_parameters":
            pending = ledger.pending_write
            if (not pending or pending.request_hash != digest(body.model_dump())
                    or pending.target_version != response.parameter_version):
                raise VersionConflict("参数回执与已登记请求不匹配")
            ledger.pending_write = None
        ledger.revision = response.revision = expected+1
        state, trajectory = ledger.model_dump_json(), encode(ctx.export(handoff=True))
        if expected == 0:
            rows = db.execute("INSERT OR IGNORE INTO tasks VALUES(?,?,?,?)",(sid,1,state,trajectory))
        else:
            rows = db.execute("UPDATE tasks SET state=?,trajectory=?,revision=? WHERE sid=? AND revision=?",
                              (state,trajectory,expected+1,sid,expected))
        if rows.rowcount != 1:
            raise VersionConflict("会话已更新")
        db.execute("INSERT INTO history VALUES(?,?,?)",(sid,expected+1,response.model_dump_json()))
        if body:
            db.execute("INSERT INTO receipts VALUES(?,?,?,?)",
                       (sid,body.dedupe_key,digest(body.model_dump()),response.model_dump_json()))


class CandidateIndex:
    """V5.3 CandidateCache API backed by bounded per-mission, digest-checked disk previews.

    No solver matrices or executable serialization. A later sensitivity run can rebuild the
    transient trial by calling the existing V5.3 checked replay.
    """
    def __init__(self,path):
        self.path = isolated(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS previews(
                sid TEXT, project TEXT, data_version TEXT, parameter_version TEXT, mission TEXT,
                cid TEXT, checksum TEXT, body BLOB, PRIMARY KEY(sid,project,data_version,parameter_version,mission,cid))""")

    @staticmethod
    def _scope(m):
        return (m.session_id,m.project_id,m.data_version,m.parameter_version,m.mission_id)

    def remember(self,store):
        scope = self._scope(store.mission)
        with closing(sqlite3.connect(self.path,timeout=30)) as db, db:
            for cid,item in store.entries.items():
                if (item.card.is_counterfactual or item.preview[0].get("is_counterfactual")
                        or signature(*item.preview) != item.card.selection_digest):
                    raise ValueError("禁止存储未核验候选")
                body = zlib.compress(encode(dict(card=item.card.model_dump(), preview=item.preview)).encode())
                db.execute("INSERT OR IGNORE INTO previews VALUES(?,?,?,?,?,?,?,?)",(*scope,cid,digest(body),body))
                old = db.execute("""SELECT checksum FROM previews WHERE sid=? AND project=? AND data_version=?
                                    AND parameter_version=? AND mission=? AND cid=?""",(*scope,cid)).fetchone()
                if old != (digest(body),):
                    raise VersionConflict("候选编号已绑定到不同试算")

    def open(self,session,manager,*,rebuild=True):
        m = session.v5_3_mission
        if not m or session.session_id != m.session_id or m.project_id != session.project_id:
            raise VersionConflict("候选不属于当前任务")
        store = CandidateStore(m)
        store.check(manager.get_project(m.project_id))
        with closing(sqlite3.connect(self.path,timeout=30)) as db:
            for card in session.v5_3_candidates:
                row = db.execute("""SELECT checksum,body FROM previews WHERE sid=? AND project=? AND data_version=?
                                     AND parameter_version=? AND mission=? AND cid=?""",
                                 (*self._scope(m),card.candidate_id)).fetchone()
                if not row or digest(row[1]) != row[0]:
                    raise VersionConflict("候选缺失或摘要不一致")
                data = json.loads(zlib.decompress(row[1]))
                summary, rows = data["preview"]
                if (CandidateSummary.model_validate(data["card"]) != card or
                        card.selection_digest != signature(summary,rows) or summary.get("is_counterfactual")
                        or summary.get("candidate_id") != card.candidate_id
                        or (summary["project_id"],summary["data_version"],summary["parameter_version"]) !=
                           (m.project_id,m.data_version,m.parameter_version)):
                    raise VersionConflict("候选版本或选择摘要不符")
                store.entries[card.candidate_id] = Candidate(card,(summary,rows))
        return store


def remember_mission(ledger, session):
    ledger.mission = {"state":session.v5_3_mission.model_dump(mode="json"),
                      "candidates":[c.model_dump(mode="json") for c in session.v5_3_candidates]}


def restore_mission(ledger, session):
    if ledger.mission:
        session.v5_3_mission = PlanningMission.model_validate(ledger.mission["state"])
        session.v5_3_candidates = [CandidateSummary.model_validate(c) for c in ledger.mission["candidates"]]
    return session

