"""A19–A24. Use a read-only H3 release, an isolated journal, and temporary H0 tickets."""

import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import getpass
import gzip
import json
from pathlib import Path
import re

import duckdb
import pytest

pytest.importorskip("langgraph.checkpoint.sqlite", reason="H4 uses environments/agent")
pytest.importorskip("catboost", reason="H4 reads the S1 release")

from langchain_core.language_models.fake_chat_models import FakeListChatModel

from pavement_knowledge.agent import h4_store as store
from pavement_knowledge.agent.annual_evidence import forecast, target_review
from pavement_knowledge.agent.annual_review import investigate, task_action
from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.plan_library import Change
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction_v2 import CFG, ROOT

H3 = "2e799c11c7cdaab49317d590"
HOST = getpass.getuser()


def table(path, name):
    with (path / (name+".csv")).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    if not (ROOT / "results/research/agent_h3" / H3 / "manifest.json").exists():
        pytest.skip("requires the locally bound seven-route H3 research package")
    base = tmp_path_factory.mktemp("a4")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store, "CHECKPOINTS", base / "h4.sqlite3")
        patch.setattr(store, "JOURNALS", base / "journal")
        patch.setattr(store, "REPORTS", base / "reports")
        path = store.create(ROOT, HOST, h3_id=H3)
        yield path, store.read_snapshot(path)


def test_full_package(release):
    path, d = release
    _, m, _ = store.open_plan(ROOT, path.name, HOST)
    assert m["audit"] == d["audit"]
    a = d["audit"]
    assert d["years"] == list(range(2027,2032))
    assert (a["grid"],a["historical_variants"],a["operational"],a["needs"]) == (14824,8,14090,388)
    assert (a["calendar"],a["repair_items"],a["candidate_m"]) == (2856,1215,38873)
    assert (a["direction_m"],a["unavailable_direction_m"]) == (707021,189743)
    assert (a["forecast_rows"],a["options"],a["resources"],a["materials"]) == (901760,1269,28,28)
    assert not a["confirmed_deferred"] and not d["enhanced"] and not d["feedback"]
    assert not a["released"] and not a["submissions"] and not m["cloud_calls"] and a["cost_yuan"] is None
    assert all(m["files"][str(f.relative_to(path))] == sha256(f) for f in path.rglob("*")
               if f.is_file() and f.name != "manifest.json")
    assert store.create(ROOT, HOST, h3_id=H3) == path


def test_offline_snapshot_csv_and_submissions(release):
    path, d = release
    html = (path / "workbench.html").read_text()
    payload, = re.findall(r'atob\("([a-zA-Z0-9+/=]+)"\)', html)
    assert gzip.decompress(base64.b64decode(payload)) == (path / "snapshot.json").read_bytes()
    assert sha256(path / "snapshot.json") in html and "fetch(" not in html and "default-src 'none'" in html
    project_ids = {p["project_id"] for p in d["projects"]}
    assert len(project_ids) == 388
    assert {u["project_id"] for u in d["units"] if u["project_id"]} == project_ids
    for name in ("appendix_e1", "preventive", "survey"):
        data = table(path, name)
        assert {r["项目ID"] for r in data} == project_ids and {r["版本"] for r in data} == {path.name}
        if name == "survey":
            assert len(data) == 388*len(d["survey"])
        else:
            assert len(data) == 388
    assert all(not any(r[k] for k in ("工程量（km）","资金（万元）","年份")) for r in table(path, "appendix_e1"))
    assert all(r["是否列入"] == "否" and not r["工程估算元"] for r in table(path, "preventive"))
    assert len(table(path,"follow_up")) == 14824+8
    assert len(table(path,"daily")) == 2856+1215
    assert len(table(path,"resources")) == 28 and len(table(path,"rolling")) == 35
    assert len(table(path,"materials")) == 28 and len(table(path,"deferred")) == 7
    assert all(r["状态"] == "缺资料" and not r["余额"] for r in table(path,"resources"))
    assert all(r["版本"] == path.name for name in ("daily","resources","rolling","directions","follow_up","targets",
                                                   "deferred","forecast","materials") for r in table(path,name))
    for r in d["routes"]:
        directory = path / "materials" / r["route_id"]
        assert len(list(directory.glob("*.md"))) == 4
        for file in directory.glob("*.md"):
            body = file.read_text()
            assert path.name in body and r["owner"] in body and "未报送" in body
            assert f"{r['rating']['valid_m']/1000:.3f} 方向公里" in body
            if file.stem in ("planning","annual"):
                assert set(re.findall("P-[0-9a-f]{20}",body)) == set(r["project_ids"])
            if file.stem == "rating":
                assert "外部成果待补" in body
            if file.stem == "execution":
                assert "执行资料待补" in body


def test_independent_scope_and_forecast(release):
    path, d = release
    units = {u["segment_id"]:u for u in d["units"]}
    with duckdb.connect(str(ROOT / CFG["database"]),read_only=True) as db:
        rows = db.execute("""SELECT segment_id, route_id, direction_code,lane_code, start_stake_m, end_stake_m
            FROM segment_master WHERE is_canonical_non_overlapping_grid""").fetchall()
        assert len(rows) == len(units)
        for sid,*scope in rows:
            assert scope == [units[sid][k] for k in ("route_id","direction","lane","start_m","end_m")]
    for u in d["units"]:
        if u["status"] in ("quality_blocked","other_pavement"):
            assert "scores" not in u and "risk" not in u and u["project_id"] is None
        else:
            assert set(u["risk"]) == {"2027","2028","2029","2030"}
    assert len(d["forecasts"]["scenarios"]) == 448
    assert all(r["scenarios"] == 0 and r["pqi"] is None and r["warning"] is None for r in d["rolling"] if r["year"] == 2031)
    assert all(r["calendar"] == (409 if r["year"] == 2028 else 408) for r in d["rolling"])
    assert all(not r["window_start"] or r["window_start"].startswith("2027-") for r in d["daily"])
    assert Counter(u["route_id"] for u in units.values() if u["status"]=="quality_blocked") == {"G80_GUANGYUN":654}
    assert all(not u["project_id"] for u in d["variants"])
    assert {x["单元ID"] for x in table(path,"follow_up") if x["主网格"]=="是"} == units.keys()


def test_changed_files_and_operator_rejected(release):
    path, _ = release
    with pytest.raises(Rejected,match="invalid_plan_binding"):
        store.open_plan(ROOT,path.name,"other")
    with pytest.raises(Rejected,match="invalid_plan_id"):
        store.open_plan(ROOT,"../"+path.name,HOST)
    f = path/"rolling.csv"
    original = f.read_bytes()
    try:
        f.write_bytes(original+b"drift")
        with pytest.raises(Rejected,match="plan_file_changed"):
            store.open_plan(ROOT,path.name,HOST)
    finally:
        f.write_bytes(original)


def test_scope_and_context(release):
    path, d = release
    _, m, _ = store.open_plan(ROOT,path.name,HOST)
    b = store._rebind(ROOT,m["version"],HOST)
    ctx = b["ctx"]
    task = d["tasks"][0]
    for patch in (dict(role="A3"), dict(capabilities=()), dict(allowed_routes=("other",)), dict(time_mode="strict_as_of")):
        with pytest.raises(Rejected):
            task_action(ctx.model_copy(update=patch),ROOT/store.CHECKPOINTS,1,task)
    assert forecast(ROOT,ctx,[],[2027],None)["status"] == "unavailable"
    with pytest.raises(Rejected, match="outside_scope"):
        forecast(ROOT,ctx.model_copy(update={"allowed_routes":("other",)}),d["units"][:1],[2027],True)


def test_concurrent_revisions_resume_and_old_read(release):
    path, d = release
    tid = d["tasks"][0]["task_id"]
    ticket = store.review(ROOT,HOST,path.name,tid)["ticket"]
    assert store.review(ROOT,HOST,path.name)["counts"] == {"awaiting_review":28}
    reply = ReviewReply(ticket_id=ticket["ticket_id"],decision="return_for_check")
    receipt = store.review(ROOT,HOST,path.name,tid,reply)
    assert receipt["phase"] == "returned" and store.review(ROOT,HOST,path.name,tid,reply) == receipt
    pid = d["projects"][0]["project_id"]
    def attempt(c):
        try:
            return store.create(ROOT, HOST, parent=path.name, change=c)
        except Rejected as exc:
            return str(exc)
    edits = [Change(action_id=str(y),action="move",projects=(pid,),year=y,reason="受控调年",evidence=("example",))
             for y in (2028,2029)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt,edits))
    assert results.count("superseded_plan") == 1
    i = next(i for i, v in enumerate(results) if isinstance(v, Path))
    new = results[i]
    assert attempt(edits[i]) == new
    assert attempt(edits[i].model_copy(update={"year":2030})) == "conflicting_action_id"
    assert store.open_plan(ROOT,path.name,HOST)[2][-1]["plan_id"] == new.name
    with pytest.raises(Rejected,match="superseded_plan"):
        store.review(ROOT,HOST,path.name,tid,reply)
    revised = store.read_snapshot(new)
    assert len(revised["projects"]) == len(d["projects"]) and not revised["released"]
    assert revised["register"][pid]["proposed_year"] == edits[i].year and not d["register"][pid]["proposed_year"]
    assert [p for s in revised["rolling"] for p in s["proposed"]] == [pid]
    assert revised["delta"]["before"] == revised["delta"]["after"] == [pid]
    assert store.review(ROOT,HOST,new.name)["counts"] == {"awaiting_review":28}
    new_tid = revised["tasks"][0]["task_id"]
    with pytest.raises(Rejected):
        store.review(ROOT,HOST,new.name,new_tid,reply)
    assert store.review(ROOT,HOST,new.name,new_tid)["phase"] == "awaiting_review"


def test_lengths_not_row_counts_and_one_exception():
    route = dict(route_id="R",start_stake_m=0,end_stake_m=1000)
    goals = dict(mqi=91,pqi=93,mqi_excellent_pct=90,pqi_excellent_pct=91,below_good=0)
    good = dict(route_id="R",direction_code="UP",start_stake_m=0,end_stake_m=950,segment_length_m=950,
                hold=[],mqi=100,pqi=100,raw_mqi_grade="优",pqi_comparison="优",result="no_observed_exception")
    bad = dict(good,start_stake_m=950,end_stake_m=1000,segment_length_m=50,mqi=75,raw_mqi_grade="中",
               result="below_good",inspection_id="review1")
    result = target_review([good,bad],route,goals)
    assert result["values"]["mqi_excellent_pct"] == 95 and result["values"]["mqi"] == 98.75
    assert result["official_status"] == "known_exception" and result["gap"]["below_good"] == 1
    assert result["official_m"] is None and result["unavailable_m"] == 1000
    empty = target_review([dict(good,hold=["withheld"])],route,goals)
    assert empty["valid_m"] == 0 and all(v is None for v in empty["values"].values())
    with pytest.raises(Rejected,match="overlapping"):
        target_review([good,good],route,goals)


@pytest.mark.parametrize("patch,expected", [({},"execution"),({"revision":2},"defer"),({"option_id":"sign"},"defer"),
                                            ({"evidence_refs":[]},"defer"),({"issue_id":"Q2"},"defer"),
                                            ({"approved":True},"defer")])
def test_optional_model_restricted(patch,expected):
    data = dict(issue_id="Q1",revision=1,option_id="C4",evidence_refs=["E1"])
    model = FakeListChatModel(responses=[json.dumps({**data,**patch})])
    assert investigate(ROOT,1,model=model)["first"] == expected
    assert investigate(ROOT,1,safety=True,model=model)["first"] == "safety_recheck"
    assert investigate(ROOT,1,changed="A2",model=model)["first"] == "A2"
    assert investigate(ROOT,1)["first"] == "execution"

def test_isolated_project_lifecycle_and_daily_receipt(tmp_path, monkeypatch):
    """Exercise the actual seven-route exports without editing or signing the operator's plan."""
    h3_path = ROOT / "results/research/agent_h3" / H3
    if not (h3_path / "manifest.json").exists():
        pytest.skip("requires the locally bound seven-route H3 research package")
    for key, name in (("REPORTS","reports"),("JOURNALS","journal"),("CHECKPOINTS","tickets.sqlite3")):
        monkeypatch.setattr(store,key,tmp_path / name)
    first = store.create(ROOT,HOST,h3_id=H3)
    current = first
    members = table(h3_path,"adjacent")[0]["草案ID"].split("、")
    original = store.read_snapshot(first)
    expected = {a["need_id"] for a in original["atoms"].values()}

    def step(op, ids, **fields):
        nonlocal current
        request = dict(action=op, action_id="synthetic_"+op, reason="隔离测试", evidence=["example"],
                       projects=ids, **fields)
        current = store.create(ROOT,HOST,parent=current.name,change=Change.model_validate_json(json.dumps(request)))
        d = store.read_snapshot(current)
        assert d["audit"]["needs"] == len(expected)
        assert Counter(n for p in d["projects"] for n in p["need_ids"]) == Counter(expected)
        assert all(not p["selected"] and not p["released"] and not p["cost_yuan"] for p in d["projects"])
        assert set(r["项目ID"] for r in table(current,"appendix_e1")) == set(d["register"])
        return d

    merged = step("merge", members)
    group, = merged["delta"]["after"]
    assert merged["audit"]["projects"] == len(expected)-len(members)+1
    assert set(merged["register"][group]["members"]) == set(members)
    assert {u["segment_id"] for u in merged["units"] if u["project_id"]==group} == {
        original["atoms"][m]["segment_id"] for m in members}
    split = step("split",[group])
    assert split["register"] == original["register"]
    pid = members[0]
    withdrawn = step("withdraw",[pid])
    assert withdrawn["audit"]["active"] == len(expected)-1
    assert pid not in {r["项目ID"] for r in table(current,"survey")}
    assert all(pid not in r["project_ids"] for r in withdrawn["routes"])
    restored = step("add",[pid])
    assert restored["register"] == original["register"]
    changed = step("resurvey",[pid],finding="price")
    assert changed["register"][pid]["pending_findings"] == ["price"]
    receipt = step("feedback",[],feedback=dict(kind="routine",record_id="synthetic_receipt",
                   observed_on="2026-06-01",route_id=original["routes"][0]["route_id"],
                   work_id="external_example",measurement="example_measure",assessment="example_assessment"))
    assert receipt["audit"] == original["audit"] and len(receipt["feedback"]) == 1
    assert receipt["register"][pid]["pending_findings"] == ["price"]
    assert receipt["feedback"][0]["next_role"] == "A1" and not receipt["feedback"][0]["released"]
    assert store.read_snapshot(first) == original
    assert store.review(ROOT,HOST,current.name)["counts"] == {"awaiting_review":28}
    assert [r["action"] for r in store.open_plan(ROOT,first.name,HOST)[2]] == [
        "build","merge","split","withdraw","add","resurvey","feedback"]
    with pytest.raises(Rejected,match="incompatible_roll"):
        store.create(ROOT,HOST,h3_id=H3,parent=current.name,refresh_reason="unchanged")

