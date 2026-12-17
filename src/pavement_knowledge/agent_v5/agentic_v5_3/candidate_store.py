"""Bounded in-process previews. Checkpoints keep only reproducible, signed summaries."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import RLock

from ..decision_loop_v1.review import signature
from . import MAX_CANDIDATES
from .schemas import CandidateSummary, PlanningMission

_current = ContextVar("v5_3_candidates", default=None)


@dataclass(frozen=True)
class Candidate:
    card: CandidateSummary
    preview: tuple[dict, list]


class CandidateStore:
    def __init__(self, mission: PlanningMission):
        self.mission = mission
        self.entries: dict[str, Candidate] = {}
        # Solver matrices are transient, never serialized or shared with the UI.
        self.trials = {}

    @contextmanager
    def activate(self):
        token = _current.set(self)
        try:
            yield self
        finally:
            _current.reset(token)

    @classmethod
    def current(cls, meta):
        store = _current.get()
        if store is None:
            raise ValueError("请先绑定地区规划任务。")
        store.check(meta)
        return store

    def check(self, meta):
        m = self.mission
        if (m.project_id, m.data_version, m.parameter_version) != (
                meta.project_id, meta.data_version, meta.parameter_version):
            raise ValueError("候选与当前项目数据或参数版本不一致，请重新规划。")

    def __len__(self):
        return len(self.entries)

    def get(self, candidate_id):
        if candidate_id not in self.entries:
            raise KeyError("当前会话没有该候选。")
        return self.entries[candidate_id]

    def summaries(self):
        return [c.card.model_copy(deep=True) for c in self.entries.values()]

    def put(self, summary, rows, *, is_counterfactual=False, **fields):
        if (is_counterfactual is not False or summary.get("is_counterfactual")
                or summary.get("execution_mode") == "counterfactual"):
            raise ValueError("反事实试验不得加入候选池。")
        if len(self) >= MAX_CANDIDATES:
            raise ValueError("本任务已达到候选上限，请新建规划任务。")
        m = self.mission
        if (summary["project_id"], summary["data_version"], summary["parameter_version"]) != (
                m.project_id, m.data_version, m.parameter_version):
            raise ValueError("候选数据或参数版本不匹配。")
        cid = f"C{len(self)+1}"
        digest = signature(summary, rows)
        card = CandidateSummary(candidate_id=cid, parameter_version=m.parameter_version,
                                selection_digest=digest, **fields)
        self.entries[cid] = Candidate(card, (summary | dict(candidate_id=cid, selection_digest=digest), rows))
        return card


class CandidateCache:
    """Cache the two most recent missions. Eviction can only cause a checked local replay."""
    def __init__(self):
        self.lock = RLock()
        self.previews = OrderedDict()

    def remember(self, store):
        m = store.mission
        with self.lock:
            self.previews.pop(m.session_id, None)
            self.previews[m.session_id] = m.mission_id, store.entries.copy()
            if len(self.previews) > 2:
                self.previews.popitem(last=False)

    def open(self, session, manager, *, rebuild=True):
        from .tools import restore
        m = session.v5_3_mission
        if not m or m.session_id != session.session_id or m.project_id != session.project_id:
            raise KeyError("当前会话没有地区规划任务。")
        store = CandidateStore(m)
        store.check(manager.get_project(m.project_id))
        with self.lock:
            saved = self.previews.get(m.session_id)
            if saved and saved[0] == m.mission_id:
                store.entries = saved[1].copy()
        if store.summaries() != session.v5_3_candidates:
            if not rebuild:
                return None
            store.entries.clear()
            for card in session.v5_3_candidates:
                restore(store, manager, card)
        return store
