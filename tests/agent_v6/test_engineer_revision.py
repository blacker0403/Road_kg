"""Engineering changes must reconcile to the two versioned source schedules."""
import csv
from io import StringIO
import pytest


def _row(lo, hi, year, amount, *, method="薄层", **extra):
    return dict(segment_id=str(lo), route_id="S14", route_name="东段", direction="上行", lane="1",
        start_m=lo, end_m=hi, length_m=hi-lo, scheduled_method_name=method, scheduled_year=year,
        total_spend_yuan=amount, construction_section_id=str(year), **extra)


def test_changes_reconcile_splits_methods_and_crossing_years():
    from pavement_knowledge.agent_v6.rolling_revision import compare, changes_csv
    before = [_row(0, 300, 2026, 100.01), _row(300, 400, 2028, 40), _row(400, 500, 2027, 60)]
    after = [_row(0, 100, 2026, 33.34), _row(100, 200, 2027, 50), _row(300, 400, 2026, 41),
             _row(400, 500, 2027, 52, method="铣刨"), _row(500, 600, 2028, 70)]
    diff = compare(before, after)
    assert diff["spend_change_yuan"] == 46.33
    assert round(sum(row["delta_yuan"] for row in diff["rows"]), 2) == 46.33
    assert {r["change"] for r in diff["rows"]} >= {"延后", "前移", "转入储备", "新增安排", "工法变更"}
    assert [(item["year"], item["delta_yuan"]) for item in diff["annual"]] == [(2026,-25.67),(2027,42),(2028,30)]
    assert sum(item["length_m"] for item in diff["rows"] if item["change"] == "转入储备") == 100
    exported = list(csv.reader(StringIO(changes_csv(diff).decode("utf-8-sig"))))
    assert len(exported) == len(diff["rows"])+1 and len(exported[0]) == len(set(exported[0]))


def test_changes_never_join_different_management_sections_or_duplicate_geometry():
    from pavement_knowledge.agent_v6.rolling_revision import compare, changes_csv
    a, b = _row(0, 100, 2027, 100), _row(0, 100, 2028, 100)
    b["route_name"] = "=1+1"
    diff = compare([a], [b])
    assert {r["change"] for r in diff["rows"]} == {"转入储备", "新增安排"}
    assert "'=1+1" in changes_csv(diff).decode("utf-8-sig")
    with pytest.raises(ValueError, match="重叠"):
        compare([a,a], [b])


from tests.agent_v6.test_phase1_workbench import (PROJECTS, chat, create_project, local, ok,
                                                 receipt_of, save_request, ui_session)


def _save_base(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    plan = receipt_of(chat(local, sid, "编五年规划，总预算5000万，每年1000万元")["turn"], "plan")
    root = f"{PROJECTS}/{pid}/libraries"
    save = save_request(sid, plan)
    src = ok(local.post(root+"/save_from_artifact", json=save))
    body = dict(expected_data_version=save["expected_data_version"], expected_parameter_version=save["expected_parameter_version"],
                lock_years=1, total_budget_yuan=40500000, annual_caps_yuan=[10000000, 500000, 10000000, 10000000, 10000000])
    return root, src["library_id"], body


def test_rolling_revision_is_bound_manual_replayable_and_read_only_until_save(local):
    root, original, body = _save_base(local)
    base = root+"/"+original
    old = local.get(base+"/export.csv").content
    trial = ok(local.post(base+"/revise", json=body))
    draft = trial["draft_id"]
    assert draft.startswith("draft_") and trial["summary"]["locked_through_year"] == 2026
    assert trial["summary"]["yearly_panel"][1]["cap_yuan"] == 500000
    assert trial["summary"]["effective_budget_yuan"] == 40500000
    assert len(ok(local.get(root))["libraries"]) == 1
    assert trial["changes"]["annual"][0]["delta_yuan"] == 0
    post = {k: v for k,v in body.items() if k.startswith("expected_")} | dict(draft_id=draft)
    assert local.post(base+"/save_revision", json=post | {"expected_data_version": "old"}).status_code == 409
    assert local.post(base+"/save_revision", json=post | {"rows": []}).status_code == 422
    assert local.get(base+f"/changes/{draft}.csv").content.startswith(b"\xef\xbb\xbf")
    result = ok(local.post(base+"/save_revision", json=post))
    revised = result["library_id"]
    assert revised != original and result["summary"]["parent_library_id"] == original
    assert local.post(base+"/save_revision", json=post).status_code == 404
    assert local.get(base+"/export.csv").content == old
    assert len(ok(local.get(root))["libraries"]) == 2
    assert local.get(result["xlsx_url"]).content.startswith(b"PK")
    assert ok(local.get(base+f"/changes/{revised}")) == trial["changes"]
    # A browser can dispatch the CSV fetch just before save and reach the server after it.
    response = local.get(base+f"/changes/{draft}.csv")
    assert response.status_code == 200
    assert response.content == local.get(base+f"/changes/{revised}.csv").content
    assert local.get(root+"/"+revised+f"/changes/{draft}.csv").status_code in (404,409)


def test_lock_impossible_budget_and_stale_or_injected_revision_blocked(local):
    root, original, body = _save_base(local)
    path = root+"/"+original+"/revise"
    assert local.post(path, json=body | {"rows": []}).status_code == 422
    assert local.post(path, json=body | {"lock_years": 5}).status_code == 422
    assert local.post(path, json=body | {"expected_parameter_version":"old"}).status_code == 409
    assert local.post(path, json=body | {"annual_caps_yuan":[100]}).status_code == 422
    assert local.post(path, json=body | {"annual_caps_yuan":[0]*5}).status_code == 422
    free = ok(local.post(path, json=body | {"lock_years":0, "annual_caps_yuan":[0]+[10000000]*4}))
    assert free["summary"]["locked_through_year"] is None
    assert free["summary"]["yearly_panel"][0]["spend_yuan"] == 0
    assert free["changes"]["count"] > 0
