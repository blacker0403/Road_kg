"""A pricing choice is local to a single workbench commission."""
import pytest
from tests.agent_v6.test_phase1_workbench import (
    BASE, PROJECTS, create_project, local, ok, receipt_of, save_request, ui_session,
)


def test_annual_fee_toggle_affects_the_same_work_only_once_and_survives_save(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    url = f"{BASE}/{sid}/chat"
    body = {"message": "请编制2026年一年期养护项目库，全年预算2000万元。"}
    for bad in ["false", 1, 0, []]:
        assert local.post(url, json=body | {"include_ancillary_cost":bad}).status_code == 422
    records = []
    for extra in [{}, {"include_ancillary_cost":True}, {}]:
        turn = ok(local.post(url, json=body | extra))["turn"]
        plan = receipt_of(turn, "plan")
        m = plan["artifact"]["key_metrics"]
        assert m["scheduled_units"] > 0 and m["include_ancillary_cost"] == bool(extra)
        price = m["cost_breakdown"]
        assert price["marking_yuan"] == (2 * m["area_m2"] if extra else 0)
        assert price["cleaning_yuan"] == (m["area_m2"] if extra else 0)
        assert price["pretreatment_yuan"] is None
        assert sum(price[k] for k in ("primary_yuan", "marking_yuan", "cleaning_yuan", "setup_yuan")) == pytest.approx(m["spend_yuan"], abs=.011)
        assert "进场" in turn["answer"] and "预处理" in turn["answer"] and "折现" in turn["answer"]
        if extra:
            saved = ok(local.post(f"{PROJECTS}/{pid}/libraries/save_from_artifact", json=save_request(sid, plan)))
            summary = ok(local.get(f"{PROJECTS}/{pid}/libraries"))["libraries"][0]
            assert summary["include_ancillary_cost"] is True and summary["id"] == saved["library_id"]
        records.append(m)
    assert records[1]["spend_yuan"] - records[0]["spend_yuan"] == pytest.approx(3 * records[1]["area_m2"])
    assert records[2]["spend_yuan"] == records[0]["spend_yuan"]
