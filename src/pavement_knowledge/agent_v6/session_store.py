"""Durable, append-only request/response log and turn checkpoints for lossless resume."""
from hashlib import sha256
import json

from .artifact_store import connect, session_key, state_path
from .schemas import TurnResult, canonical
from .transport import wire_bytes


def _trace_digests(trace):
    """Bind ordered request/response digests to the exact delivered turn and host binding."""
    sid, backend, turns = trace["session_id"], trace["backend"], trace["turns"]
    bound = {}
    last = (0, 0, 0)
    for item in trace["wire"]:
        turn, step, kind = item["turn"], item["step"], item["kind"]
        digest = sha256(wire_bytes(item["body"])).hexdigest()
        order = (turn, step, {"request": 0, "response": 1}[kind])
        if (type(turn) is not int or type(step) is not int or turn < 1
                or step < 1 or order <= last or digest != item["sha256"]
                or kind == "response" and last != (turn, step, 0)):
            raise ValueError("回放消息顺序或摘要不符")
        bound.setdefault(turn, []).append([step, kind, digest])
        last = order
    digests = []
    previous = 0
    for item in turns:
        result = TurnResult.model_validate(item)
        turn = result.state.turn
        records = bound.pop(turn, [])
        if (result.state.session_id != sid or turn <= previous
                or not records and result.delivery_status != "incomplete"):
            raise ValueError("回放成果与会话不符")
        previous = turn
        digests.append(sha256(wire_bytes([sid, backend, item, records])).hexdigest())
    # Uncommitted requests are retained for audit only. They cannot claim a delivered turn.
    interrupted = trace.get("interrupted_turns", [])
    if (any(type(t) is not int for t in interrupted) or interrupted != sorted(bound)
            or max(previous, max(bound, default=0)) != len(turns) + len(bound)):
        raise ValueError("回放的中断轮次与消息不符")
    result = dict(turns_sha256=sha256(wire_bytes(turns)).hexdigest(), turn_wire_sha256=digests)
    if bound or "interrupted_wire_sha256" in trace:
        result["interrupted_wire_sha256"] = sha256(wire_bytes([sid, backend, list(bound.items())])).hexdigest()
    return result


def verify_trace(trace):
    try:
        expected = _trace_digests(trace)
        if any(trace[k] != v for k, v in expected.items()):
            raise ValueError("摘要不符")
    except (KeyError, TypeError, ValueError, IndexError, RecursionError):
        raise ValueError("回放成果、消息或逐轮绑定摘要不符") from None


class SessionStore:
    def __init__(self, state_dir, session_id, binding, prefix):
        self.path = state_path(state_dir, "v6_sessions.sqlite3")
        self.sid = session_key(session_id)
        self.backend = binding["backend"]
        with connect(self.path) as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY,binding TEXT,prefix BLOB);
              CREATE TABLE IF NOT EXISTS wire(seq INTEGER PRIMARY KEY,sid TEXT,turn INTEGER,step INTEGER,
                                               kind TEXT,body BLOB,digest TEXT);
              CREATE TABLE IF NOT EXISTS turns(sid TEXT,turn INTEGER,result BLOB,messages BLOB,
                                               PRIMARY KEY(sid,turn));
            """)
            db.execute("INSERT OR IGNORE INTO sessions VALUES(?,?,?)", (self.sid, canonical(binding), prefix))
            saved = db.execute("SELECT binding,prefix FROM sessions WHERE sid=?", (self.sid,)).fetchone()
            if saved != (canonical(binding), prefix):
                raise ValueError("会话项目、版本或冻结前缀不匹配，请使用独立会话")

    def append(self, turn, step, kind, body):
        blob = wire_bytes(body)
        with connect(self.path) as db:
            db.execute("INSERT INTO wire(sid,turn,step,kind,body,digest) VALUES(?,?,?,?,?,?)",
                       (self.sid, turn, step, kind, blob, sha256(blob).hexdigest()))

    def checkpoint(self, result, messages):
        with connect(self.path) as db:
            db.execute("INSERT INTO turns VALUES(?,?,?,?)",
                       (self.sid, result.state.turn, wire_bytes(result.model_dump(mode="json")), wire_bytes(messages)))

    def latest(self):
        with connect(self.path, read_only=True) as db:
            row = db.execute("SELECT result,messages FROM turns WHERE sid=? ORDER BY turn DESC LIMIT 1",
                             (self.sid,)).fetchone()
        return (TurnResult.model_validate_json(row[0]), json.loads(row[1])) if row else (None, None)

    def interrupted_turns(self):
        with connect(self.path, read_only=True) as db:
            return [turn for turn, in db.execute(
                "SELECT turn FROM wire WHERE sid=? EXCEPT SELECT turn FROM turns WHERE sid=? ORDER BY turn",
                (self.sid, self.sid))]

    def replay(self):
        with connect(self.path, read_only=True) as db:
            return [TurnResult.model_validate_json(result) for result, in db.execute(
                "SELECT result FROM turns WHERE sid=? ORDER BY turn", (self.sid,))]

    def wire(self):
        with connect(self.path, read_only=True) as db:
            for turn, step, kind, body, digest in db.execute(
                    "SELECT turn,step,kind,body,digest FROM wire WHERE sid=? ORDER BY seq", (self.sid,)):
                if sha256(body).hexdigest() != digest:
                    raise ValueError("消息摘要不符")
                yield turn, step, kind, body

    def trace(self):
        trace = {"session_id": self.sid, "backend": self.backend,
                 "interrupted_turns": self.interrupted_turns(),
                 "turns": [r.model_dump(mode="json") for r in self.replay()],
                 "wire": [dict(turn=t, step=s, kind=k, sha256=sha256(b).hexdigest(), body=json.loads(b))
                          for t, s, k, b in self.wire()]}
        return trace | _trace_digests(trace)
