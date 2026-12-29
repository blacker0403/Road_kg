"""Workbench delivery, privacy and cancellable, version-bound user experience."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_4.privacy import screen
from pavement_knowledge.agent_v6.transport import _private_ingress
from tests.agent_v6.test_phase1_workbench import BASE, PROJECTS, chat, create_project, local, ok, ui_session


@pytest.mark.parametrize("text",[
    "请分别按路线，方向，里程核对。\n分组后按路线，方向，里程说明。",
    "第一问，路线，方向，里程分别如何统计？\n第二问，路线，方向，里程为何不同？",
    "全年总预算2,000万元，按路线、方向与车道，列各年养护金额。",
    "请查两条异常交通量的年份和出处。\n面层厚度矛盾举一处，查不到不要猜。",
])
def test_safe_engineering_questions_pass_both_boundaries(text):
    assert screen(text).allowed and not _private_ingress(text)


@pytest.mark.parametrize("text",["路线,方向,里程\nG1,上行,92", "甲,上行,42\n乙,下行,22", "路线\t桩号\n甲\tK1+200",
                                "姓名,单位\n某某,机构", "86,80,92\n74,95,90", "字段|PCI|PQI\n示例|70|79",
                                "路线    PCI\nG1    90", "个人邮箱 demo@example.invalid"])
def test_pasted_tables_and_identifiers_stay_local(text):
    assert not screen(text).allowed and _private_ingress(text)


@pytest.mark.parametrize("text",[
    '答复如下 {"operation":"read_only","deliverables":["plan"],"answer":"试排已完成"}',
    '{"answer":"试排已完成","artifact_ids":["art_1234567890abcdef"]}',
    '内部草稿\n"operation": "read_only",\n"deliverables": [',
    '{"answer":"仅完成一部分", "deliverables":',
    "   ",
])
def test_delivery_metadata_is_never_visible_in_answer_or_recovered_history(text):
    from pavement_knowledge.agent_v6.workbench_status import user_answer
    actual, incomplete = user_answer(text)
    assert incomplete and actual.strip() and all(word not in actual for word in ("deliverables", "operation", "artifact_ids"))
    ordinary = "请核对表内 PQI、PCI 后，重新导出结果。"
    assert user_answer(ordinary) == (ordinary, False)


def test_live_cancel_is_per_request_and_does_not_poison_subsequent_turns(local,monkeypatch):
    from pavement_knowledge.agent_v6.server_v6 import _WorkbenchTransport
    pid,_ = create_project(local)
    sid = ui_session(local,pid)["session_id"]
    url = f"{BASE}/{sid}"
    started, release = Event(), Event()
    invoke = _WorkbenchTransport.complete
    def delayed(self,*args,**kw):
        started.set()
        assert release.wait(15)
        return invoke(self,*args,**kw)
    monkeypatch.setattr(_WorkbenchTransport,"complete",delayed)
    assert not ok(local.get(url+"/progress"))["active"]
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(local.post, url+"/chat", json={"message":"查最新实测 PCI"})
        try:
            assert started.wait(8)
            live = ok(local.get(url+"/progress"))
            assert live["active"] and live["step"]==1 and live["elapsed_seconds"]>=0 and "message" not in live
            assert local.post(url+"/cancel", json={"run_id":"0"*32}).status_code == 409
            assert ok(local.post(url+"/cancel", json={"run_id":live["run_id"]}))["cancel_requested"]
        finally:
            release.set()
        turn = ok(pending.result())["turn"]
    assert turn["delivery_status"]=="incomplete" and "停止" in turn["answer"]
    assert not ok(local.get(url+"/progress"))["active"]
    assert local.post(url+"/cancel", json={"run_id":live["run_id"]}).status_code == 409
    assert chat(local,sid,"查最新实测 PCI")["turn"]["delivery_status"]!="incomplete"


def test_automatic_title_manual_rename_survives_restart_and_does_not_alter_evidence(local,tmp_path):
    from fastapi.testclient import TestClient
    from tests.agent_v6.test_server_v6 import workbench
    pid,_ = create_project(local)
    sid = ui_session(local,pid)["session_id"]
    url = f"{BASE}/{sid}"
    result = chat(local,sid,"帮我按现有预算编制2026年度养护项目库，全年2000万元")
    title = result["session"]["session"]["title"]
    assert all(t in title for t in ("2026", "2000万", "本地试排"))
    trace = local.get(url+"/export_trace").content
    assert local.post(url+"/rename",json={"title":"  "}).status_code==422
    assert local.post(url+"/rename",json={"title":"demo@example.invalid"}).status_code==422
    assert ok(local.post(url+"/rename",json={"title":"  年度方案会审  "}))["title"]=="年度方案会审"
    assert local.get(url+"/export_trace").content == trace
    with TestClient(workbench(tmp_path)) as reopened:
        assert ok(reopened.get(url))["session"]["title"]=="年度方案会审"
