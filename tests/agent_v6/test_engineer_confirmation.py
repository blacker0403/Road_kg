"""Review cards, field notes and a saved parameter revision have separate authority."""
from types import SimpleNamespace

import pytest

from pavement_knowledge.agent_v5.schemas import ProjectParameters
from pavement_knowledge.agent_v6 import planning_premises, workbench_status
from tests.agent_v6.test_phase1_workbench import (BASE, PROJECTS, approve, chat, create_project, local, memory, ok,
                                                  propose, ui_session)


def test_note_retries_share_one_review_but_never_turn_into_a_parameter(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    for _ in range(2):
        view = chat(local,sid,"登记工程备注：下一次现场先测抗滑")["session"]
    assert len(view["memory"]["records"]) == len(view["hitl_requests"]) == 1
    event = view["memory"]["records"][0]
    approve(local, sid, view["hitl_requests"][0])
    after = chat(local,sid,"登记工程备注：下一次现场先测抗滑")["session"]
    assert len(after["memory"]["records"]) == len(after["hitl_requests"]) == 1
    assert "备注" in after["turns"][-1]["answer"]
    assert local.get(f"{BASE}/{sid}/memory/{event['event_id']}/parameter_preview").status_code == 422


def test_approved_budget_bridges_to_normal_parameter_editor_without_a_write(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    path = f"{PROJECTS}/{pid}/parameters"
    before = ok(local.get(path))
    view = chat(local,sid,"登记预算前提：2026至2030年五年合计5000万元，每年1000万元")["session"]
    event = view["memory"]["records"][0]
    link = f"{BASE}/{sid}/memory/{event['event_id']}/parameter_preview"
    assert local.get(link).status_code == 422
    approve(local, sid, view["hitl_requests"][0])
    preview = ok(local.get(link))
    assert ok(local.get(path)) == before
    assert preview["expected_version"] == before["expected_version"]
    assert preview["parameters"]["planning"]["annual_yuan"] == [10000000]*5
    assert preview["parameters"]["planning"]["total_yuan"] == 50000000
    ok(local.post(path,json=preview))
    assert ok(local.get(path))["expected_version"] != before["expected_version"]
    assert local.get(link).status_code in (409,422)
    assert ok(local.get(f"{BASE}/{sid}"))["read_only"]


def test_price_defaults_are_explicit_bound_and_no_note_can_rewrite_a_unit_price(tmp_path):
    store = memory(tmp_path)
    key = "TRT_MICRO_SURFACING"
    meta=SimpleNamespace(project_id="north", data_version="2025",parameter_version="p1",years=[2025],route_ids=["G80"],
                         parameters=ProjectParameters(width_m=4.1))
    event=propose(store,"custom_unit_price",dict(treatment_id=key,unit_price_yuan_m2=42,price_basis="本地查价"))
    store.confirm_memory(event.event_id,reviewer="复核员")
    catalog={key:dict(price_hi=35,price_lo=32,price_mid=33,setup_yuan=6000)}
    prepared=planning_premises.parameter_preview(meta,store.state(),event.event_id,catalog)
    assert not meta.parameters.rates and prepared.width_m==4.1
    assert prepared.rates[key].price_hi == prepared.rates[key].price_lo == 42
    assert prepared.rates[key].setup_yuan == 6000
    scoped=propose(store,"custom_unit_price",dict(treatment_id="local",unit_price_yuan_m2=42,price_basis="区域价"),
                   scope_summary=dict(route="G80"))
    store.confirm_memory(scoped.event_id,reviewer="复核员")
    with pytest.raises(ValueError):
        planning_premises.parameter_preview(meta,store.state(),scoped.event_id,{"local":catalog[key]})


def test_workbench_warning_vocabulary_does_not_consume_business_identifiers():
    raw="metric_mismatch，score_units_gap，projected_units_gap。路段 S14_XINYANG_EAST，PCI 仍须复核。"
    answer, failed=workbench_status.user_answer(raw)
    assert not failed and "S14_XINYANG_EAST" in answer
    assert "_gap" not in answer and "mismatch" not in answer and "预测" in answer and "实测" in answer
    assert workbench_status.warning_text("user_cancelled") == "已按请求停止本轮。"
    assert "_" not in workbench_status.warning_text("future_issue_code")

