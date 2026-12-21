"""Version-scoped B1 PCI reads, B4 cell checks and F1 durable, bounded history."""

from bisect import bisect_left
from collections import Counter, defaultdict
from itertools import accumulate
import json
from statistics import fmean

from ..agent_s02 import planner
from ..agent_s02.journal import Problem, encode, new_id, now
from .inventory import records
from .observations import _raw
from .review import page_of
from .store import snapshot


def _check_cells(data, paths, sources, return_row=False):
    """Re-read each requested physical row once, including non-primary evidence."""
    needed = defaultdict(lambda: defaultdict(list))
    for source in sources:
        needed[source["sheet_id"]][source["row"]].append(source)
    for sheet in data["sheets"]:
        rows = needed.get(sheet["id"])
        if not rows:
            continue
        for number, row in records(paths[sheet["file_id"]], sheet):
            for source in rows.pop(number, []):
                if (
                    source["file_id"] != sheet["file_id"]
                    or source["sha256"] != sheet["sha256"]
                    or source["header"] not in row
                    or _raw(row[source["header"]]) != source["raw_value"]
                ):
                    raise Problem(409, "原格与版本记录不符。")
                if return_row:
                    return {col: _raw(value) for col, value in row.items()}
            if not rows:
                break
    if any(needed.values()):
        raise Problem(409, "无法定位已发布的原始单元格。")


def _measured(f):
    return f["indicator"] == "pci_standard_t" and f["state"] == "observed" and f["pci"] is not None


def _match(fact, scope):
    return all(fact["id" if key == "fact_id" else key] == value for key, value in scope.items())


def _station(metres):
    if not float(metres).is_integer():
        return ""
    km, m = divmod(int(metres), 1000)
    return f"K{km}+{m:03}"


def _unit(f):
    return dict(
        id=f["id"],
        station=_station(f["start_m"]) + "至" + _station(f["end_m"]),
        direction=f["direction"] or "方向未分",
        lane=f["lane"] or "",
    )


def _period(row):
    return tuple(row[k] for k in ("section", "route", "year", "survey_date", "batch", "score_version"))


def _detail_only(rows):
    # An overlapping coarser score cannot be apportioned over the uncovered
    # metres. Keep it in version detail, outside this descriptive mean.
    segments = defaultdict(list)
    for row in rows:
        if not _measured(row):
            continue
        key = _period(row)
        interval = (row["start_m"], row["end_m"])
        if row["direction"]:
            segments[key, None].append(interval)
        if row["lane"]:
            segments[key, row["direction"]].append(interval)
    index = {}
    for key, intervals in segments.items():
        starts, ends = zip(*sorted(intervals))
        index[key] = starts, list(accumulate(ends, max))
    retained = []
    for row in rows:
        finer = index.get((_period(row), row["direction"]))
        if not row["lane"] and finer:
            starts, ends = finer
            n = bisect_left(starts, row["end_m"])
            if n and ends[n - 1] > row["start_m"]:
                continue
        retained.append(row)
    return retained


def _measure(rows):
    groups = defaultdict(list)
    for row in rows:
        if _measured(row):
            groups[row["score_version"]].append(row["pci"])
    means = [
        dict(score_version=key, count=len(values), mean=round(fmean(values), 6))
        for key, values in groups.items()
    ]
    return dict(
        total=len(rows),
        count=sum(m["count"] for m in means),
        state_counts=dict(Counter(f["state"] for f in rows)),
        mean=means[0]["mean"] if len(means) == 1 else None,
        means=means,
    )


def _rows(data, scope):
    candidates = [f for f in data["facts"] if f["indicator"] == "pci_standard_t" and _match(f, scope)]
    rows = _detail_only(candidates)
    return rows, len(candidates) - len(rows)


def _read(db, project, version, run_id=None):
    if run_id:
        row = db.execute(
            "SELECT doc FROM queries WHERE project=? AND version=? AND id=?", (project, version, run_id)
        ).fetchone()
        if not row:
            raise Problem(404, "该项目及版本没有这份查询记录。")
    else:
        row = db.execute(
            "SELECT doc FROM queries WHERE project=? AND version=? ORDER BY rowid DESC LIMIT 1",
            (project, version),
        ).fetchone()
    return json.loads(row[0]) if row else None


def _step(seq, target, action):
    return dict(seq=seq, time=now(), object_id=target, actor="本机", status="completed", stage=action)


class Queries:
    def __init__(self, store):
        self.store = store

    def _version(self, project, version):
        with self.store.transaction() as db:
            data = snapshot(db, project, version)
        return data, self.store.verify(data["files"])

    def source(self, project, version, source_id):
        data, paths = self._version(project, version)
        for fact in data["facts"]:
            for source in fact["sources"]:
                if source["id"] == source_id:
                    row = _check_cells(data, paths, [source], return_row=True)
                    return dict(
                        project_id=project,
                        version=version,
                        fact_id=fact["id"],
                        source=source,
                        verified=True,
                        row=row,
                    )
        raise Problem(404, "该项目版本没有这一原格。")

    def history(self, project, version, page, size):
        with self.store.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM versions WHERE project=? AND version=?", (project, version)
            ).fetchone():
                raise Problem(404, "项目或版本不存在。")
            rows = db.execute(
                """SELECT doc FROM queries WHERE project=? AND version=?
                               ORDER BY rowid DESC LIMIT ? OFFSET ?""",
                (project, version, size, (page - 1) * size),
            )
            runs = [json.loads(row[0]) for row in rows]
            total = db.execute(
                "SELECT count(*) FROM queries WHERE project=? AND version=?", (project, version)
            ).fetchone()[0]
        return dict(runs=runs, total=total, page=page, size=size)

    def replay(self, project, version, run_id, page=1, size=50):
        with self.store.transaction() as db:
            run = _read(db, project, version, run_id)
        data, paths = self._version(project, version)
        rows, _ = _rows(data, run["scope"])
        selected = page_of(rows, page, size)
        _check_cells(data, paths, (s for f in selected for s in f["sources"]))
        return run | dict(rows=selected, page=page, size=size)

    def query(self, project, version, question, **scope):
        data, paths = self._version(project, version)
        with self.store.transaction() as db:
            prior = _read(db, project, version)
        available = [f for f in data["facts"] if f["indicator"] == "pci_standard_t"]
        if not available:
            raise Problem(422, "此版本没有已核实的标准 PCI 实测值。")
        years = sorted({f["year"] for f in available})
        if "fact_id" in scope:
            matched = next((f for f in available if f["id"] == scope["fact_id"]), None)
            if not matched:
                raise Problem(404, "所选实测不属于此项目版本。")
            scope.setdefault("year", matched["year"])
        units = [_unit(f) for f in available]
        context = dict(
            units=units,
            unit_id=scope.get("fact_id", "all"),
            has_fact=bool(prior),
            has_history=bool(prior),
            year=scope.get("year", years[-1]),
            years=years,
            as_of_year=years[-1],
            route=scope.get("route"),
            session_id=project + "/" + str(version),
        )
        plan = planner.plan(question, context=context, allowed=("B1", "B4", "F1"), model=self.store.model)
        if not plan["actions"] or plan["kind"] not in {"fact", "steps"}:
            raise Problem(422, plan["clarification"] or "请只查询 PCI、原格或已核验的工作步骤。")
        if "fact_id" in scope and scope["fact_id"] != plan["unit_id"]:
            raise Problem(422, "问题与选定实测单元不同，请核对范围。")
        if plan["unit_id"] != "all":
            scope["fact_id"] = plan["unit_id"]
        if plan["actions"][0] != "B1":
            if not prior or any(prior["scope"].get(k) != v for k, v in scope.items()):
                raise Problem(409, "请先查询当前版本及所选范围的 PCI。")
            return self.replay(project, version, prior["run_id"]) | {"actions": plan["actions"]}
        if "year" in scope and scope["year"] != plan["year"]:
            raise Problem(422, "问题与选定年份不同，请核对检测期。")
        scope["year"] = plan["year"]
        run_id = new_id()
        steps = [_step(1, run_id, "B1 绑定项目和不可变版本")]
        rows, excluded = _rows(data, scope)
        if not rows:
            raise Problem(422, "当前范围没有已核实的标准 PCI 实测值。")
        steps.append(_step(2, run_id, "B1 筛选标准 PCI 实测，剔除重叠汇总"))
        _check_cells(data, paths, (s for f in rows for s in f["sources"]))
        steps.append(_step(3, run_id, "B4 核对原件摘要、物理行与原值"))
        run = dict(
            run_id=run_id,
            project_id=project,
            version=version,
            time=now(),
            scope=scope,
            actions=plan["actions"],
            model_calls=plan["calls"],
            origin=plan["origin"],
            steps=steps,
            verified=True,
            summary_excluded=excluded,
            **_measure(rows),
        )
        with self.store.transaction(True) as db:
            db.execute("INSERT INTO queries VALUES(?,?,?,?)", (run_id, project, version, encode(run)))
        return run | dict(rows=rows[:50], page=1, size=50)
