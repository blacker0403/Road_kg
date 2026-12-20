"""Only a committed turn publishes a result. Separate immutable copies remain readable across restarts."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from uuid import uuid4

from ..orchestration_v5_4.preflight import isolated
from .private_qwen import database


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _trajectories(rows):
    """Read the full verified horizon, independent of the eight-row table preview."""
    window = [r for r in rows if r.get("核查项") == "假设交通情景" and "小数代入分" in r]
    if window:
        origin = window[0]
        start, metric = origin["基期年"], origin["指标"]
        if len(window) > 50 or any(r["推演年"] != start+i or r["指标"] != metric or
                r["基期年"] != start or r["来源"] != origin["来源"] for i,r in enumerate(window,1)):
            return []
        return [dict(kind="sensitivity", label=label, first=start, metric=metric,
                     scores=[origin["基期分"], *(r[key] for r in window)])
                for key, label in (("未修正线性外推分", "历史斜率"), ("小数代入分", "按小数代入"),
                                   ("百分点代入分", "按百分点代入"))]
    series = {}
    starts = set()
    for r in rows:
        if r.get("核查项") != "假设年度递推":
            continue
        name = r["方案"]
        line = series.setdefault(name, dict(label=name, first=r["实施年"], metric=r["指标"],
                                            cost=r["初始费用万元"], balance=r["首年余额万元"], scores=[]))
        if len(series) > 6 or r["推演年"] != line["first"] + len(line["scores"]):
            return []
        starts.add((r["实施年"], r["指标"]))
        line["scores"].append(r["推演分"])
    counts = {len(line["scores"]) for line in series.values()}
    if len(starts) != 1 or len(counts) != 1 or not 2 <= min(counts) <= 51:
        return []
    return list(series.values())


class History:
    def __init__(self, root):
        self.path = isolated(root/"history.sqlite3")
        with database(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sessions(session_id TEXT PRIMARY KEY,project_id TEXT,
                          data_version TEXT,title TEXT,updated_at TEXT,revision INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS turns(sid TEXT,n INTEGER,message TEXT,result TEXT,
                       PRIMARY KEY(sid,n))""")
            db.execute("""CREATE TABLE IF NOT EXISTS results(id TEXT PRIMARY KEY,sid TEXT,n INTEGER,
                       body TEXT,digest TEXT)""")

    def create(self, meta, sid):
        sid = sid or uuid4().hex
        if not re.fullmatch(r"[a-f0-9]{32}", sid):
            raise ValueError("无效会话编号。")
        with database(self.path) as db:
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,0)",
                       (sid, meta.project_id, meta.data_version, "新对话", now()))
        return sid

    def list(self, pid):
        with database(self.path) as db:
            return [dict(r) for r in db.execute("""SELECT session_id,project_id,data_version,title,updated_at FROM sessions
                    WHERE project_id=? ORDER BY updated_at DESC,rowid DESC""", (pid,))]

    def read(self, sid):
        with database(self.path) as db:
            db.execute("BEGIN")
            info = db.execute("SELECT * FROM sessions WHERE session_id=?", (sid,)).fetchone()
            if info is None:
                raise KeyError("会话不存在。")
            turns = [{"message": r[0], "result": json.loads(r[1])} for r in db.execute(
                "SELECT message,result FROM turns WHERE sid=? ORDER BY n", (sid,))]
        return {**dict(info), "turns": turns}

    def publish(self, session, message, result, tables):
        sid, revision = session["session_id"], session["revision"]
        with database(self.path) as db:
            updated = db.execute("""UPDATE sessions SET revision=revision+1, updated_at=?,
                        title=CASE WHEN revision=0 THEN ? ELSE title END
                        WHERE session_id=? AND revision=?""", (now(), message[:38], sid, revision))
            if updated.rowcount != 1:
                raise ValueError("会话已有新回复，请刷新后继续。")
            for title, payload in tables:
                body = encode(payload)
                digest = sha256(body.encode()).hexdigest()
                key = uuid4().hex
                db.execute("INSERT INTO results VALUES(?,?,?,?,?)", (key, sid, revision+1, body, digest))
                url = f"/api/v5_5/artifacts/{key}?sid={sid}&format="
                rows = payload["rows"]
                columns = list(dict.fromkeys(k for r in rows for k in r))
                result["artifacts"].append(dict(artifact_id=key, title=title, sha256=digest, columns=columns,
                    row_count=len(rows), preview=rows[:8], download_url=url+"csv", preview_url=url+"html"))
                if title == "基准与假设对照" and (series := _trajectories(rows)):
                    result["artifacts"][-1]["trajectory"] = series
            db.execute("INSERT INTO turns VALUES(?,?,?,?)", (sid, revision+1, message, encode(result)))

    def artifact(self, key, sid):
        with database(self.path) as db:
            row = db.execute("""SELECT r.body,r.digest,t.result,s.project_id FROM results r
                     JOIN turns t ON t.sid=r.sid AND t.n=r.n JOIN sessions s ON s.session_id=t.sid
                     WHERE r.id=? AND r.sid=?""", (key, sid)).fetchone()
        if row is None:
            raise KeyError("当前会话没有这份结果。")
        body, digest, parent, pid = row
        payload, result = json.loads(body), json.loads(parent)
        if (sha256(body.encode()).hexdigest() != digest or payload["project_id"] != pid
                or payload["session_id"] != sid or payload["source_revision"] != result["source_revision"]
                or not any(a["artifact_id"] == key and a["sha256"] == digest for a in result["artifacts"])):
            raise ValueError("结果表与原回执不一致。")
        return payload
