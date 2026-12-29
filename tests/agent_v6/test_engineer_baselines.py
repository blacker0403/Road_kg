"""Read-only checks across two committed project artifacts, with no new planning call."""
import pytest

from tests.agent_v6.test_phase1_workbench import BASE, PROJECTS, chat, create_project, local, ok, receipt_of, ui_session


def test_same_unit_join_keeps_missing_values_distinct_from_zero_and_never_uses_post_treatment():
    from pavement_knowledge.agent_v6.baseline_review import reconcile
    key=dict(segment_id="s0",route="G1",lane="A",direction="上行",start_m=1000,end_m=1117)
    f=dict(key,baseline_pci=100,yearly=[dict(year=2026,pci=0), dict(year=2027,pci=94.543)])
    p=dict(key, scheduled_year=2026,baseline_sri=68, safety_status="需安全专项复核",safety_review_years=[2026],
           yearly=[dict(year=2026,natural_pci=0,post_pci=99,natural_sri=67),
                   dict(year=2027,natural_pci=None,post_pci=98,natural_sri=66)])
    result=reconcile([f],[p],"PCI",{})
    assert result["scope_count"]==result["paired"]==1
    first,last=result["annual"]
    assert first["comparable"]==1 and first["max_gap"]==0 and first["length_m"]==117
    assert last["comparable"]==0 and last["max_gap"] is None and last["unpaired"]==1
    assert not result["fully_matched"]
    assert result["unit"]["baseline_sri"]==68 and first["post"]==99
    moved=dict(p,start_m=1100)
    assert not reconcile([f],[moved],"PCI",{})["paired"]
    assert not reconcile([f],[p,p],"PCI",{})["paired"]
    p["yearly"][1]["natural_pci"]=94.545
    result=reconcile([f],[p],"PCI",{})
    assert not result["fully_matched"] and result["annual"][-1]["max_gap"]==pytest.approx(.002)


def test_local_review_of_two_sessions_is_bound_to_project_versions_and_committed_receipts(local,tmp_path):
    pid,_=create_project(local)
    other="road_kg_default"
    fs=ui_session(local,pid)["session_id"]
    ps=ui_session(local,pid)["session_id"]
    f=receipt_of(chat(local,fs,"查2026年PCI预测")["turn"],"forecast")
    p=receipt_of(chat(local,ps,"编制2026年度养护项目库，全年2000万元")["turn"],"plan")
    url=f"{PROJECTS}/{pid}/baseline_checks"
    ids=[f["artifact_id"],p["artifact_id"]]
    available=ok(local.get(url))["sources"]
    assert {s["artifact_id"] for s in available}==set(ids)
    assert all("rows" not in item and "storage_path" not in item for item in available)
    traces=[local.get(f"{BASE}/{s}/export_trace").content for s in (fs,ps)]
    inputs=dict(artifact_ids=ids[::-1],location="G80上行1车道K86+800至K87+200")
    a=ok(local.post(url,json=inputs))
    assert a["scope_count"]==a["paired"]==1 and a["unit"]["start_m"]==86800
    assert a["metric"]=="PCI" and a["annual"][0]["year"]==2026
    assert ok(local.post(url,json=dict(artifact_ids=ids)))["paired"]==5
    assert [local.get(f"{BASE}/{s}/export_trace").content for s in (fs,ps)]==traces
    assert local.post(f"{PROJECTS}/{other}/baseline_checks",json=inputs).status_code==404
    assert local.post(url,json=inputs|dict(location="demo@example.invalid")).status_code==422
    assert local.post(url,json=inputs|dict(artifact_ids=ids[:1]*2)).status_code==422
    assert local.post(url,json=inputs|dict(artifact_ids=[ids[0],"art_"+"0"*16])).status_code==404
    assert local.post(url,json=inputs|dict(location="G80上行1车道K99+100至K99+200")).status_code==422
    path=tmp_path/"state"/"artifacts"/fs/(ids[0]+".json")
    contents=path.read_bytes()
    path.write_bytes(contents+b" ")
    assert local.post(url,json=inputs).status_code==422
    path.write_bytes(contents)
    import sqlite3
    with sqlite3.connect(tmp_path/"state"/"v6_sessions.sqlite3") as db:
        db.execute("DELETE FROM turns WHERE sid=?",(fs,))
    assert local.post(url,json=inputs).status_code in (404,422)



def test_station_reconciliation_on_existing_plan_opens_a_read_only_picker_even_before_ids():
    from tests.agent_v6.test_server_v6 import run_node
    run_node(r"""
      import assert from "node:assert/strict";
      import {baselineQuestion} from "./app/agent_v6/baseline_dialog.js";
      const text="只核新博上行A道K836+800至K836+900。分线预测是93，刚存的五年项目库中PCI基线却是100。请核为什么？";
      assert.deepEqual(baselineQuestion(text),[]);
      assert.equal(baselineQuestion("请按预测给新博K836+800至K836+900制定年度养护项目库"),null);
      assert.equal(baselineQuestion("请做五年项目库及预测基线"),null);
      assert.deepEqual(baselineQuestion(text+" art_123456789abcdef0 和 art_223456789abcdef0"),
        ["art_123456789abcdef0","art_223456789abcdef0"]);
    """)
