from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

import pytest

from .support import API, HEADER, OTHER, ROW, Work, ok


def test_no_formal_changes_before_verified_confirmation_and_restart(tmp_path):
    with closing(Work(tmp_path)) as w:
        d = w.ready(ROW, ROW, OTHER)
        assert d["preview"]["summary"]["observed_added"] == 2
        assert d["preview"]["summary"]["source_only"] == 1
        assert w.boot()["projects"] == []
        assert w.boot()["drafts"][0]["draft_id"] == d["draft_id"]
        assert "confirmation" not in ok(w.c.get(w.path(d)))
        auth = w.auth(d)
        assert w.confirm(d, **auth, facts=[]).status_code == 422
        assert w.confirm(d, **(auth | {"project_id": "a" * 32})).status_code == 409
        assert w.confirm(d, **(auth | {"confirmation": "x" * 40})).status_code == 409
        assert w.boot()["projects"] == []
        receipt = ok(w.confirm(d, **auth))
        assert (receipt["base_version"], receipt["version"]) == (0, 1)
        assert receipt["changes"]["added"] == 2
        assert "facts" not in receipt and "confirmation" not in receipt
    with closing(Work(tmp_path)) as w:
        assert ok(w.confirm(d, **auth)) == ok(w.c.get(w.path(d) + "/receipt")) == receipt
        assert w.confirm(d).status_code == 409
        assert w.boot()["projects"] == [{"project_id": d["project_id"], "name": "演练", "head": 1}]
        assert not w.boot()["drafts"]
        other = w.ready(ROW)
        assert w.confirm(other, **(w.auth(other) | {"request_id": auth["request_id"]})).status_code == 409
        assert w.confirm(other, **auth).status_code == 409
        assert len(w.boot()["projects"]) == 1


def test_parallel_retry_and_parallel_append_are_serialized(work):
    w = work
    d = w.ready(ROW)
    auth = w.auth(d)
    with ThreadPoolExecutor(4) as pool:
        receipts = list(pool.map(lambda _: ok(w.confirm(d, **auth)), range(4)))
    assert all(r == receipts[0] for r in receipts)
    drafts = [w.ready(OTHER, project_id=d["project_id"]) for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(w.confirm, drafts))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert w.boot()["projects"][0]["head"] == 2


def test_cancel_expiry_and_edits_require_a_new_preview(work, monkeypatch):
    from pavement_knowledge.agent_s03 import store

    w = work
    d = w.ready(ROW)
    changed = ok(w.post(d, "edit", sheet_id=d["sheets"][0]["id"], edits={"locked": True}))
    assert changed["preview"] is None and changed["revision"] > d["revision"]
    assert w.confirm(d).status_code == w.post(d).status_code == 409
    newer = ok(w.post(changed))
    assert w.confirm(d).status_code == 409
    with monkeypatch.context() as m:
        m.setattr(store, "time", lambda: newer["expires_at"] + 1)
        assert w.confirm(newer).status_code == 409
    ok(w.post(newer, "cancel"))
    assert w.confirm(newer).status_code == w.post(newer).status_code == 409
    assert not w.boot()["projects"]


@pytest.mark.parametrize("line", [ROW.replace("沥青", "水泥"), ROW.replace("沥青", ""), ROW[:-2]])
def test_no_usable_observation_cannot_publish(work, line):
    d = work.ready(line)
    assert not d["preview"]["can_confirm"] and not d.get("confirmation")
    assert not work.boot()["projects"]


def test_changed_original_and_failed_transaction_leave_draft(work, tmp_path):
    w = work
    d = w.ready(ROW)
    with closing(sqlite3.connect(w.agent.path)) as db:
        db.execute("""CREATE TRIGGER fail_publish BEFORE INSERT ON versions
                    BEGIN SELECT RAISE(ABORT, 'private-content'); END""")
        response = w.confirm(d)
        assert response.status_code == 500 and "private-content" not in response.text
        assert not w.boot()["projects"]
        assert ok(w.c.get(w.path(d)))["status"] == "active"
        db.execute("DROP TRIGGER fail_publish")
    (original,) = tmp_path.rglob("*.csv")
    original.chmod(0o600)
    original.write_bytes(b"tampered")
    assert w.confirm(d).status_code == 409
    assert not w.boot()["projects"]


def test_unresolved_conflict_with_base_keeps_previous_value_and_sources(work):
    w = work
    base = ok(w.confirm(w.ready(ROW)))
    d = w.ready(ROW.replace(",88", ",70"), OTHER, project_id=base["project_id"])
    assert d["preview"]["summary"]["conflicts"] == 1
    fact = next(f for f in d["preview"]["facts"] if f["start_m"] == 12000)
    assert fact["pci"] == 88 and len(fact["sources"]) == 2
    assert d["preview"]["changes"]["updated"] == 0
    selected = next(s for s in fact["sources"] if s["value"] == 70)
    edited = ok(
        w.post(d, "edit", sheet_id=d["sheets"][0]["id"], edits={"resolutions": {fact["id"]: selected["id"]}})
    )
    checked = ok(w.post(edited))
    assert checked["preview"]["changes"]["updated"] == 1
    assert checked["preview"]["summary"]["conflicts"] == 0
    ok(w.confirm(checked))


def test_dictionary_is_published_only_with_its_project(work):
    w = work
    header = HEADER.replace("路线,", "路线代字,")
    d = w.upload(w.create(), ROW, header=header)
    d = ok(
        w.post(
            d,
            "edit",
            sheet_id=d["sheets"][0]["id"],
            edits={"mapping": {"路线代字": "route_id"}, "selected": True},
        )
    )
    receipt = ok(w.confirm(ok(w.post(d))))
    same = w.upload(w.create(project_id=receipt["project_id"]), OTHER, header=header)
    different = w.upload(w.create(), OTHER, header=header)
    assert same["sheets"][0]["mapping"]["路线代字"] == "route_id"
    assert "路线代字" not in different["sheets"][0]["mapping"]


def test_restore_is_a_new_confirmation_and_versions_are_immutable(work):
    w = work
    r = ok(w.confirm(w.ready(ROW)))
    project_id = r["project_id"]
    ok(w.confirm(w.ready(OTHER, project_id=project_id)))
    versions = API + f"/projects/{project_id}/versions"
    restore = w.create(project_id=project_id, restore_version=1)
    assert not restore.get("confirmation")
    d = ok(w.post(restore))
    assert d["preview"]["changes"]["removed"] == 1
    assert w.boot()["projects"][0]["head"] == 2
    assert ok(w.confirm(d))["version"] == 3
    assert [r["version"] for r in ok(w.c.get(versions))["versions"]] == [3, 2, 1]
    assert [len(ok(w.c.get(versions + f"/{v}"))["facts"]) for v in (1, 2, 3)] == [1, 2, 1]


def test_pending_base_conflict_remains_actionable_after_further_append(work):
    base = ok(work.confirm(work.ready(ROW)))
    conflict = work.ready(ROW.replace(",88", ",44"), project_id=base["project_id"])
    pending = ok(work.confirm(conflict))
    assert pending["changes"]["retained"] == 1
    extra = work.ready(OTHER, project_id=base["project_id"])
    assert extra["preview"]["summary"]["conflicts"] == 1
    issue = next(i for i in extra["preview"]["issues"] if i["code"] == "conflict")
    assert issue["sheet_id"] == extra["sheets"][0]["id"]
    prior = next(s for s in issue["sources"] if s["value"] == 88)
    corrected = ok(
        work.post(
            extra, "edit", sheet_id=issue["sheet_id"], edits={"resolutions": {issue["fact_id"]: prior["id"]}}
        )
    )
    checked = ok(work.post(corrected))
    assert checked["preview"]["summary"]["conflicts"] == 0
    assert not checked["preview"]["facts"][0].get("pending_conflict")


def test_preflight_rejects_snapshot_mutation_and_old_confirmation(work):
    d = work.ready(ROW)
    auth = work.auth(d)
    fresh = ok(work.post(d))
    assert work.confirm(d, **auth).status_code == 409
    with closing(sqlite3.connect(work.agent.path)) as db, db:
        db.execute("UPDATE drafts SET doc=json_set(doc,'$.preview.facts[0].pci',12)")
    assert work.confirm(fresh).status_code == 409
    assert not work.boot()["projects"]


def test_public_summaries_and_paged_details(work):
    rows = [ROW.replace("12000,12100", f"{n * 100},{n * 100 + 100}") for n in range(60)]
    d = work.ready(*rows)
    assert d["preview"]["fact_count"] == 60 and len(d["preview"]["facts"]) == 50
    page = ok(work.c.get(work.path(d), params={"page": 2}))
    assert len(page["preview"]["facts"]) == 10 and "confirmation" not in page
    r = ok(work.confirm(d))
    assert "facts" not in r and "coverage" not in r["summary"]
    p = API + f"/projects/{r['project_id']}/versions/1"
    data = ok(work.c.get(p, params={"size": 5, "page": 3}))
    assert data["fact_count"] == 60 and len(data["facts"]) == 5
    assert "dictionary" not in data and "sheets" not in data


def test_restore_reports_current_delta_instead_of_original_import_counts(work):
    original = ok(work.confirm(work.ready(ROW)))
    p = original["project_id"]
    ok(work.confirm(work.ready(OTHER, project_id=p)))
    d = ok(work.post(work.create(project_id=p, restore_version=1)))
    assert d["preview"]["summary"]["added"] == 0
    assert d["preview"]["summary"]["observed_added"] == 0
    assert d["preview"]["changes"]["removed"] == 1
    assert ok(work.confirm(d))["summary"]["added"] == 0
