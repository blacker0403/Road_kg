"""Work through the loopback import contract. No production state, external files or LLM."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

from fastapi.testclient import TestClient
import openpyxl
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import server
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant

API = "/api/v5_5"
HEADER = "行号,年份,管理段,路线,方向,车道,起点m,终点m,长度m,路面,PCI,RQI"
DATA = HEADER + "\n摘1,2023,江北段,S888,上行,A,1000,1100,100,沥青,84,77\n"


@pytest.fixture
def agent(tmp_path):
    return Assistant(tmp_path / "work")


@pytest.fixture
def api(agent):
    with TestClient(server.create_app(agent), base_url="http://127.0.0.1:8785", client=("127.0.0.1", 40201)) as app:
        yield app


def book():
    wb = openpyxl.Workbook()
    wb.active.title = "封面"
    wb.active.append(["试验资料"])
    for year, score in [(2024, 80), (2025, 78)]:
        ws = wb.create_sheet(f"记录{year}")
        ws.append(["行号", "管理段", "线路代号", "方向", "车道", "起点km", "终点km", "长度m", "路面", "PCI", "RQI"])
        ws.append(["摘1", "江北段", "S888", "上行", "A", 1, 1.1, 100, "沥青", score, 80])
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def stage(api, name="甲.csv", data=DATA):
    r = api.post(API+"/imports", files={"file": (name, data.encode() if isinstance(data, str) else data)})
    assert r.status_code == 200, r.text
    return r.json()


def spec(p, sheet=0, **values):
    s = p["sheets"][sheet]
    return dict(upload_id=p["upload_id"], sheet_name=s["sheet_name"], stake_unit=s["stake_unit"] or "m",
                year=s["year"], mapping={}) | values


def commit(api, *sources, name="联合核验", project=None, code=200):
    target = {"display_name": name} if project is None else {"project_id": project["project_id"],
                                                             "expected_version": project["data_version"]}
    r = api.post(API+"/imports/commit", json=dict(sources=sources, **target))
    assert r.status_code == code, r.text
    return r.json()


def test_mixed_batch_manual_binding_and_source_trace(api, agent):
    assert api.get(API+"/health").json()["multi_source"] is True
    one, two = stage(api), stage(api, "甲.xlsx", book())
    assert not two["sheets"][0]["selectable"] and "江北段" not in json.dumps(two, ensure_ascii=False)
    project = commit(api, spec(one), *(spec(two, i, mapping={"线路代号":"route_id"}) for i in (1, 2)))
    assert project["years"] == [2023, 2024, 2025]
    assert len(project["sources"]) == project["unit_count"] == 3
    assert project["sources"][1]["sha256"] == project["sources"][2]["sha256"]
    pid = project["project_id"]
    assert len(agent.projects()) == 2
    rows = agent.read_rows(agent.metadata(pid))
    assert [r["PCI"] for r in rows] == [84, 80, 78]
    assert all(r["起点m"] == 1000 and r["终点m"] == 1100 for r in rows)
    assert len({r["行号"] for r in rows}) == 3
    sid = agent.create_session(pid)
    result = agent.chat("请按年份分别统计PCI均值，并逐段列出PCI。", session_id=sid)
    assert "84" in result["answer"] and "78" in result["answer"]
    receipt = agent.artifact(result["artifacts"][0]["artifact_id"], sid)
    assert len(receipt["detection_sources"]) == 3
    assert any("来源定位" in row for r in result["artifacts"] for row in r["preview"])
    query = agent.chat("只查S002-R2-Y2024的PCI明细。", session_id=agent.create_session(pid))
    assert query["artifacts"][0]["row_count"] == 1
    assert query["artifacts"][0]["preview"][0]["PCI"] == 80
    assert agent.projects()[-1] == project


@pytest.mark.parametrize("legacy", [True,False])
def test_append_preserves_materials_old_conversation_and_data_version(api,agent,legacy):
    old = (agent.import_project("甲.csv",DATA.encode(),"旧项目","m") if legacy
           else commit(api,spec(stage(api))))
    pid = old["project_id"]
    agent.add_material(pid,"备注.md","本地说明。".encode())
    sid = agent.create_session(pid)
    answer = agent.chat("逐行列出PCI。",session_id=sid)
    key = answer["artifacts"][0]["artifact_id"]
    original = agent.artifact(key, sid)
    addition = spec(stage(api,"乙.csv",DATA.replace("2023","2024").replace("84","81")))
    new = commit(api,addition,project=old)
    assert new["project_id"] == pid and new["data_version"] != old["data_version"]
    assert new["years"] == [2023,2024] and new["materials"] == [{"filename":"备注.md","kind":"other"}]
    reopened = Assistant(agent.root)
    assert reopened.projects()[-1] == new
    assert reopened.sessions(pid)[0]["data_version"] == old["data_version"]
    assert reopened.artifact(key,sid) == original
    with pytest.raises(ValueError,match="版本"):
        reopened.chat("继续",session_id=sid)
    assert len(reopened.session(sid)["turns"]) == 1
    assert len(reopened.read_rows(reopened.metadata(pid))) == 2
    extra = spec(stage(api,"丙.csv",DATA.replace("2023","2025")))
    commit(api, extra, project=old, code=409)
    newer = commit(api, extra, project=new)
    assert newer["years"] == [2023,2024,2025]


def test_failure_is_atomic_retryable_duplicate_and_identity_are_private(api,agent):
    first = spec(stage(api))
    second = spec(stage(api,"甲.xlsx",book()),1,mapping={"不存在":"route_id"})
    failed = commit(api,first,second,code=422)
    assert "第 2" in failed["detail"] and len(agent.projects()) == 1
    second["mapping"] = {"线路代号":"route_id"}
    project = commit(api,first,second)
    duplicate = spec(stage(api,"改名.csv"))
    assert "重复" in commit(api,duplicate,project=project,code=422)["detail"]
    assert agent.projects()[-1] == project
    def with_id(name,identity):
        return spec(stage(api,name,"project_id,"+DATA.replace("\n摘1",f"\n{identity},摘1")))
    a,b = with_id("A.csv","PRIVATE-A"),with_id("B.csv","PRIVATE-B")
    error = commit(api,a,b,name="独立项目",code=422)
    assert "项目标识" in error["detail"] and "PRIVATE-" not in str(error)
    assert len(agent.projects()) == 2


def test_conflict_and_duplicate_review_preserves_valid_scores(api,agent):
    batch = [spec(stage(api,n+".csv",body)) for n,body in (
        ("甲",DATA), ("乙",DATA.replace("摘1","摘3")), ("丙",DATA.replace("84","71")))]
    project = commit(api,*batch)
    assert project["unit_count"] == 1
    q = project["quality"]
    assert (q["input_rows"],q["duplicates"],q["conflicts"]) == (3,1,1)
    meta = agent.metadata(project["project_id"])
    row, = agent.read_rows(meta)
    assert row["PCI"] is None and row["RQI"] == 77 and row["来源数量"] == 3
    sid=agent.create_session(project["project_id"])
    answer=agent.chat("逐行列出 PCI 和 RQI。",session_id=sid)
    assert "冲突" in " ".join(answer["warnings"])
    audit=next(x for x in answer["artifacts"] if "归并复核" in x["title"])
    review=agent.artifact(audit["artifact_id"],sid)["rows"]
    assert {r["原值"] for r in review if r["处理类型"]=="冲突"}=={84,71}


def test_staging_discard_unknown_fields_and_file_tamper(api,agent):
    item=stage(api)
    assert api.post(API+"/imports/discard",json={"upload_ids":["../outside"]}).status_code==422
    assert api.post(API+"/imports/discard",json={"upload_ids":[item["upload_id"]]}).status_code==200
    commit(api,spec(item),code=422)
    p=spec(stage(api))
    commit(api,dict(p,path="/private/cannot-use"),code=422)
    item=commit(api,p)
    meta=agent.metadata(item["project_id"])
    path=next(agent.manager.project_dir(meta.project_id).rglob("*.csv"))
    path.chmod(0o600)
    path.write_text("invalid")
    with pytest.raises(ValueError):
        agent.chat("汇总PCI。",session_id=agent.create_session(meta.project_id))
    assert len(agent.projects())==2


def test_simultaneous_appends_publish_one_revision(api,agent):
    project=commit(api,spec(stage(api)))
    specs=[spec(stage(api,f"{y}.csv",DATA.replace("2023",str(y)))) for y in (2024,2025)]
    def append(s):
        return api.post(API+"/imports/commit",json=dict(project_id=project["project_id"],
                         expected_version=project["data_version"],sources=[s])).status_code
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(append,specs))==[200,409]
    assert agent.projects()[-1]["unit_count"]==2


def test_each_sheet_normalized_once_and_history_verified_without_reopening_workbooks(api,agent,monkeypatch):
    from pavement_knowledge.agent_v5 import data_onboarding as onboarding
    data=stage(api,"巡查.xlsx",book())
    calls=[]
    original=onboarding._read
    def read(path,sheet):
        calls.append(sheet)
        return original(path,sheet)
    monkeypatch.setattr(onboarding,"_read",read)
    project=commit(api,*(spec(data,i,mapping={"线路代号":"route_id"}) for i in (1,2)))
    assert calls==["记录2024","记录2025"]
    sid=agent.create_session(project["project_id"])
    r=agent.chat("盘点这个项目有哪些检测资料？",session_id=sid)
    assert len(calls)==2
    assert all("核查结果" in x for x in r["artifacts"][0]["preview"])
    assert "巡查.xlsx" in str(r["artifacts"][0]["preview"])
    assert len(list(agent.manager.project_dir(project["project_id"]).rglob("*.xlsx")))==1


def test_expiration_cancel_and_actual_bytes_are_bounded(api,agent,monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_5 import multi_source
    original=stage(api)
    uid=original["upload_id"]
    cache=agent.root/"incoming"/uid
    assert cache.exists()
    monkeypatch.setattr(multi_source,"time",lambda:10**11)
    stale=commit(api,spec(original),code=422)
    assert "过期" in stale["detail"] and not cache.exists()
    assert len(agent.projects())==1
    monkeypatch.setattr(server,"MIB",1024)
    large=api.post(API+"/imports",files={"file":("x.csv",b"a"*(100*1024+1))})
    assert large.status_code==413 and "100 MiB" in large.json()["detail"]
    unbound=api.post(API+"/imports",data={"unverified":"1"},files={"file":("x.csv",DATA.encode())})
    assert unbound.status_code==422
    assert api.post(API+"/imports",files={"file":("../bad.csv",DATA.encode())}).status_code==422


def test_tamper_before_confirm_or_on_disk_cache_never_reaches_chat(api,agent):
    upload=stage(api)
    raw=next((agent.root/"incoming"/upload["upload_id"]).iterdir())
    raw.chmod(0o600)
    raw.write_text(DATA+" ",encoding="utf-8")
    assert "变化" in commit(api,spec(upload),code=422)["detail"]
    project=commit(api,spec(stage(api)))
    sid=agent.create_session(project["project_id"])
    view=next(agent.manager.project_dir(project["project_id"]).rglob("rows.jsonl"))
    view.chmod(0o600)
    view.write_text('{"PCI":15}\n')
    with pytest.raises(ValueError):
        agent.chat("汇总PCI。",session_id=sid)
    assert not agent.session(sid)["turns"]


def test_postcommit_cleanup_failure_does_not_report_an_uncommitted_project(api,agent,monkeypatch):
    import sqlite3
    source=spec(stage(api))
    old=agent.imports._discard
    def fail_cleanup(ids=()):
        if ids:
            raise sqlite3.OperationalError("synthetic")
        old(ids)
    monkeypatch.setattr(agent.imports,"_discard",fail_cleanup)
    created=commit(api,source)
    assert agent.projects()[-1]==created


def test_repeated_multisource_query_has_no_spurious_removed_trace_columns(api, agent):
    project = commit(api, spec(stage(api)), spec(stage(api, "乙.csv", DATA.replace("2023","2024"))))
    sid = agent.create_session(project["project_id"])
    for _ in range(2):
        result = agent.chat("逐段列出PCI。", session_id=sid)
        assert result["artifacts"][0]["preview"][0]["来源定位"]
        assert "与上轮差异" not in {a["title"] for a in result["artifacts"]}
    narrow = agent.chat("只查s002-r2-y2024的PCI明细。", session_id=sid)
    assert narrow["artifacts"][0]["row_count"] == 1
    assert narrow["artifacts"][0]["preview"][0]["年份"] == 2024
    assert "与上轮差异" in {a["title"] for a in narrow["artifacts"]}


def test_ticket_database_failure_leaves_no_unregistered_upload(agent,monkeypatch):
    import sqlite3
    with sqlite3.connect(agent.imports.index) as db:
        db.execute("CREATE TRIGGER reject_new BEFORE INSERT ON tickets BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
    with pytest.raises(sqlite3.IntegrityError):
        agent.imports.stage("临时.csv",DATA.encode())
    assert not list((agent.root/"incoming").iterdir())
