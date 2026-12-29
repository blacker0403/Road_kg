from urllib.parse import unquote

from tests.agent_v6.test_phase1_workbench import (BASE, PROJECTS, chat, create_project, local, ok,
                                                 receipt_of, save_request, ui_session)


def test_project_period_constraints_and_version_in_download_names(local):
    pid,_ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    plan = receipt_of(chat(local, sid, "编五年规划，总预算5000万，每年1000万元")["turn"], "plan")
    saved = ok(local.post(f"{PROJECTS}/{pid}/libraries/save_from_artifact", json=save_request(sid, plan)))
    for base,key in [(f"{BASE}/{sid}/artifacts",plan["artifact_id"]), (f"{PROJECTS}/{pid}/libraries",saved["library_id"])]:
        for ext in ("xlsx","csv"):
            response = local.get(f"{base}/{key}/export.{ext}")
            header = unquote(response.headers["content-disposition"])
            assert "filename*=UTF-8''" in header
            assert all(v in header for v in ("本地试排","2026-2030","总5000万","年1000万",key[-8:]))
            assert header.endswith("."+ext)
