"""Local dry runs and opt-in, schema-only field proposals. All fixtures are synthetic."""
from io import BytesIO
import json

from fastapi.testclient import TestClient
from openpyxl import Workbook
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q, server
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.workbench_tools import WorkbenchQwen

API = "/api/v5_5"
HEAD = "线路代号,调查所属年,方向,起点m,终点m,PCI,RQI,养护历史,项目ID,修补后PCI,PCI口径,内部备注"
ROW = "S812,2025,上行,1000,1100,88.769,0,私有备注,PRIVATE-ID,78,规范甲,秘密资料"
DATA = HEAD + "\n" + ROW + "\n"


@pytest.fixture
def app(tmp_path, monkeypatch):
    client = WorkbenchQwen(tmp_path/"usage.sqlite3",q.Endpoint("fake.invalid",443,"192.168.0.5","fake-secret"))
    agent = Assistant(tmp_path/"work",client=client)
    monkeypatch.setattr(q,"_exchange",lambda *a:pytest.fail("unexpected model request"))
    with TestClient(server.create_app(agent),base_url="http://127.0.0.1:8785",client=("127.0.0.1",40401)) as api:
        yield api, agent


def upload(api, text=DATA, *, book=False):
    body = text.encode()
    name = "不可外发.csv"
    if book:
        wb = Workbook()
        wb.active.title = "私有工作表"
        for line in text.splitlines():
            wb.active.append(line.split(","))
        buf = BytesIO()
        wb.save(buf)
        name, body = "不可外发.xlsx", buf.getvalue()
    r = api.post(API+"/imports",files={"file":(name,body)})
    assert r.status_code == 200, r.text
    return r.json()


def spec(data):
    return dict(upload_id=data["upload_id"],sheet_name=data["sheets"][0]["sheet_name"],stake_unit="m",
                mapping={"线路代号":"route_id","调查所属年":"as_of_year"})


def advice(data, cols=("线路代号","调查所属年")):
    return dict(upload_id=data["upload_id"],sheet_name=data["sheets"][0]["sheet_name"],columns=list(cols))


def reply(args, *, name="propose_import_mapping"):
    tool = dict(type="function",id="test123",function=dict(name=name,arguments=json.dumps(args)))
    msg = dict(role="assistant",content=None,reasoning_content="DO-NOT-STORE",tool_calls=[tool])
    return 200,json.dumps(dict(model=q.MODEL,choices=[dict(finish_reason="tool_calls",message=msg)],
              usage={"completion_tokens_details":{"reasoning_tokens":18}})).encode()


def test_preview_retains_tickets_shows_cleaning_and_never_publishes(app):
    api, agent = app
    first = upload(api)
    second = upload(api,DATA.replace("88.769","72"))
    before = agent.projects()
    request = dict(sources=[spec(first),spec(second)])
    for _ in range(2):
        r = api.post(API+"/imports/check",json=request)
        assert r.status_code == 200, r.text
        p = r.json()
        assert p["quality"] == dict(input_rows=2,output_rows=1,duplicates=0,merged_rows=1,conflicts=1,pending=0)
        assert p["matched"] == 1 and p["years"] == [2025] and p["comparisons"] == 0
        assert p["fields"]["PCI"]["冲突数"] == 1 and p["fields"]["PCI"]["有效数"] == 0
        assert p["fields"]["RQI"]["零值数"] == 1
        assert not any(w in r.text for w in ("S812","88.769","私有备注","不可外发","PRIVATE-ID","秘密资料"))
        assert agent.projects() == before and agent.client.calls == 0
        assert not list(agent.manager.projects_root.glob(".batch-*"))
    created = api.post(API+"/imports/commit",json=request|dict(display_name="已复核"))
    assert created.status_code == 200 and created.json()["quality"] == p["quality"]
    assert api.post(API+"/imports/check",json=request).status_code == 422
    assert api.post(API+"/imports/commit",json=request|dict(preview=True)).status_code == 422


def test_append_preview_rechecks_version_original_and_mapping(app):
    api, agent = app
    project = api.post(API+"/imports/commit",json=dict(display_name="合成项目",sources=[spec(upload(api))])).json()
    pid = project["project_id"]
    item = upload(api,DATA.replace("2025","2024"))
    request = dict(project_id=pid,expected_version=project["data_version"],sources=[spec(item)])
    assert api.post(API+"/imports/check",json=request|{"expected_version":"old"}).status_code == 409
    p = api.post(API+"/imports/check",json=request).json()
    assert p["years"] == [2024,2025] and p["comparisons"] == 1
    assert agent.projects()[-1] == project
    request["sources"][0]["mapping"]["伪造列"] = "raw_section"
    assert api.post(API+"/imports/check",json=request).status_code == 422
    del request["sources"][0]["mapping"]["伪造列"]
    path,_ = agent.imports._ticket(item["upload_id"])
    path.chmod(0o600)
    path.write_bytes(b"modified")
    for action in ("check","commit","advice"):
        r = api.post(API+"/imports/"+action,json=advice(item) if action=="advice" else request)
        assert r.status_code == 422
    assert agent.projects()[-1] == project and agent.client.calls == 0


@pytest.mark.parametrize("book",[False,True])
def test_only_chosen_headings_types_and_schema_go_to_qwen(app,monkeypatch,book):
    api, agent = app
    item = upload(api,book=book)
    assert api.get(API+"/health").json()["import_agent"] is True
    candidates = item["sheets"][0]["candidates"]
    assert candidates["线路代号"] == "文本" and candidates["调查所属年"] == "年份"
    assert not ({"项目ID","修补后PCI","PCI口径","PCI","养护历史"} & candidates.keys())
    def exchange(endpoint, raw):
        wire = json.loads(raw)
        text = json.dumps(wire,ensure_ascii=False)
        assert all(k not in text for k in ("S812","88.769","秘密资料","私有备注","PRIVATE-ID","不可外发",
                                            "私有工作表","内部备注","规范甲",item["upload_id"],"2025"))
        assert "线路代号" in text and "调查所属年" in text
        assert wire["thinking"]["type"] == "enabled" and wire["tool_choice"] == "required"
        assert not wire["parallel_tool_calls"]
        fn, = [x["function"] for x in wire["tools"]]
        params = fn["parameters"]
        assert fn["strict"] and not params["additionalProperties"] and fn["name"]=="propose_import_mapping"
        assert "pci_standard_t" not in text
        assert "as_of_year" not in params["properties"]["c1"]["enum"]
        return reply(dict(c1="route_id",c2="as_of_year"))
    monkeypatch.setattr(q,"_exchange",exchange)
    r = api.post(API+"/imports/advice",json=advice(item))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["suggestions"] == spec(item)["mapping"] and data["model_calls"] == 1
    assert data["reasoning_tokens"] == 18 and agent.client.calls == 1
    assert b"DO-NOT-STORE" not in agent.client.path.read_bytes() and "DO-NOT-STORE" not in r.text
    assert agent.client.records()[0]["outcome"] == "ok" and len(agent.projects()) == 1
    # A proposal cannot mutate the ticket or supply unconfirmed mappings.
    assert api.post(API+"/imports/check",json={"sources":[spec(item)|{"mapping":{}}]}).status_code == 422
    assert api.post(API+"/imports/check",json={"sources":[spec(item)]}).status_code == 200
    assert agent.client.calls == 1


def test_user_cannot_supply_sample_cells_protected_headers_or_changed_sheet(app):
    api, agent = app
    item = upload(api,HEAD+",手机号13812345678,api_key,项目密钥,预测值,设计PCI,PCI修正,桩号单位,变量2024"+
                  "\n"+ROW+",A,B,C,D,90,90,m,10\n")
    for name in ("PCI","修补后PCI","项目ID","PCI口径","手机号13812345678","api_key","项目密钥","预测值",
                 "桩号单位","设计PCI","PCI修正","变量2024","虚构",""):
        assert api.post(API+"/imports/advice",json=advice(item,[name])).status_code == 422, name
    for amend in ({"sheet_name":"伪表"},{"columns":[]},{"columns":["线路代号"]*2},
                  {"columns":["线路代号"]*13},{"values":[1,2,3]},{"filename":"本地文件"}):
        assert api.post(API+"/imports/advice",json=advice(item)|amend).status_code == 422
    assert agent.client.calls == 0
    agent.client = None
    assert api.get(API+"/health").json()["import_agent"] is False
    assert api.post(API+"/imports/advice",json=advice(item)).status_code == 409
    assert api.post(API+"/imports/check",json={"sources":[spec(item)]}).status_code == 200


@pytest.mark.parametrize("args", [
    dict(c1="route_id",c2="as_of_year",c3="segment_id"),dict(c1="route_id"),dict(c1="as_of_year",c2="route_id"),
    dict(c1="direction_code",c2="as_of_year"),dict(c1="delete",c2="as_of_year"),dict(c1="pci_standard_t",c2="as_of_year"),
    dict(c1="route_id",c2="route_id"),dict(c1=["route_id"],c2="as_of_year")])
def test_invalid_or_unbound_tool_output_is_never_applied_or_replayed(app,monkeypatch,args):
    api, agent = app
    item = upload(api)
    monkeypatch.setattr(q,"_exchange",lambda *a:reply(args))
    res = api.post(API+"/imports/advice",json=advice(item))
    assert res.status_code == 502 and "手动" in res.text and "DO-NOT-STORE" not in res.text
    assert agent.client.calls == 1 and len(agent.projects()) == 1
    assert api.post(API+"/imports/check",json=dict(sources=[spec(item)])).status_code == 200


def test_unknown_suggestions_and_quota_are_explicit(app,monkeypatch):
    api, agent = app
    item = upload(api)
    agent.client.limit = 1
    monkeypatch.setattr(q,"_exchange",lambda *a:reply(dict(c1="unresolved",c2="as_of_year")))
    p = api.post(API+"/imports/advice",json=advice(item)).json()
    assert p["suggestions"] == {"调查所属年":"as_of_year"} and p["unresolved"] == ["线路代号"]
    err = api.post(API+"/imports/advice",json=advice(item))
    assert err.status_code == 429 and agent.client.calls == 1
    assert api.post(API+"/imports/check",json={"sources":[spec(item)]}).status_code == 200


def test_named_score_cannot_be_relabelled_by_model(app,monkeypatch):
    api,agent = app
    item = upload(api,DATA.replace("内部备注","路况综合指数PQI").replace("秘密资料","84"))
    selected = advice(item, ["路况综合指数PQI"])
    def exchange(endpoint, raw):
        props = json.loads(raw)["tools"][0]["function"]["parameters"]["properties"]
        assert set(props["c1"]["enum"]) == {"unresolved","pqi_t"}
        return reply(dict(c1="mqi_t"))
    monkeypatch.setattr(q,"_exchange",exchange)
    assert api.post(API+"/imports/advice",json=selected).status_code == 502
    monkeypatch.setattr(q,"_exchange",lambda *a:reply(dict(c1="pqi_t")))
    assert api.post(API+"/imports/advice",json=selected).json()["suggestions"] == {"路况综合指数PQI":"pqi_t"}
    assert agent.client.calls == 2


def test_no_measurement_guesses_for_generic_numbers_or_multiple_score_names(app,monkeypatch):
    api,agent = app
    item = upload(api,DATA.replace("内部备注","指标甲,PQI和MQI").replace("秘密资料","86,88"))
    def exchange(endpoint, raw):
        props = json.loads(raw)["tools"][0]["function"]["parameters"]["properties"]
        assert all("pqi_t" not in p["enum"] and "mqi_t" not in p["enum"] for p in props.values())
        assert props["c2"]["enum"] == ["unresolved"]
        return reply(dict(c1="unresolved",c2="unresolved"))
    monkeypatch.setattr(q,"_exchange",exchange)
    assert api.post(API+"/imports/advice",json=advice(item,["指标甲","PQI和MQI"])).json()["suggestions"] == {}


def test_precheck_preserves_unavailable_cells_and_excludes_synthetic_values_from_chat(app):
    api,agent = app
    data = "线路代号,调查所属年,方向,起点m,终点m,PCI,RQI,knowledge_kind\n" + "\n".join([
        "S812,2023,上行,1000,1100,81,0,measured",
        "S812,2024,上行,1000,1100,82,123.5,measured",
        "S812,2025,上行,1000,1100,83,,measured",
        "S812,2026,上行,1000,1100,77,未检测,measured",
        "S812,2027,上行,1000,1100,99,96,插值",
        "S812,2028,上行,1000,1100,98,82,model_prediction",
    ])
    request = dict(sources=[spec(upload(api,data))])
    p = api.post(API+"/imports/check",json=request).json()
    assert p["matched"] == 4 and p["excluded"] == 2
    field = p["fields"]["RQI"]
    assert [field[k] for k in ("零值数","空白数","不可用数","缺测标记数")] == [1,1,1,1]
    item = api.post(API+"/imports/commit",json=request|dict(display_name="待复核")).json()
    agent.client = None
    r = agent.chat("逐段列出各年PCI明细。",session_id=agent.create_session(item["project_id"]))
    assert r["artifacts"][0]["row_count"] == 4
    assert "插值" in str(r["warnings"]) or "补值" in str(r["warnings"])


def test_precheck_gives_bounded_conflict_locations_without_values(app):
    api, _ = app
    def observations(score):
        lines = [f"S812,2025,上行,{k*100},{(k+1)*100},{score}" for k in range(8)]
        data = "线路代号,调查所属年,方向,起点m,终点m,PCI\n" + "\n".join(lines)
        return spec(upload(api,data))
    p = api.post(API+"/imports/check",json={"sources":[observations(89),observations(77)]}).json()
    assert p["quality"]["conflicts"] == 8 and len(p["conflict_examples"]) == 5
    assert p["conflict_examples"][0] == {"field":"PCI","locations":[["S001",2],["S002",2]]}
    assert "S812" not in str(p) and "不可外发" not in str(p)


def test_prediction_flags_and_missing_markers_survive_wide_and_simple_sheets(app):
    api,agent = app
    text="线路代号,调查所属年,方向,起点m,终点m,PCI,RQI\nS812,2025,上行,0,100,缺测,83\n"
    request = dict(sources=[spec(upload(api,text))])
    p = api.post(API+"/imports/check",json=request)
    assert p.status_code==200,p.text
    assert p.json()["fields"]["PCI"]["缺测标记数"] == 1 and p.json()["fields"]["RQI"]["有效数"] == 1


def test_default_analysis_sends_generic_vocabulary_and_types_only(app,monkeypatch):
    api,agent=app
    item=upload(api,DATA.replace("线路代号","内部私有线路代号").replace("内部备注","联系人张三"),book=True)
    assert api.get(API+"/health").json()["auto_analysis"] is True
    def inspect(endpoint,raw):
        wire=json.loads(raw)
        text=json.dumps(wire,ensure_ascii=False)
        for word in ("内部私有","内部备注","联系人","张三","秘密资料","S812","88.769","私有备注","PRIVATE-ID",
                     "2025","规范甲","不可外发","私有工作表",item["upload_id"]):
            assert word not in text
        assert "线路" in text and "代号" in text and "调查" in text and "PCI" in text
        schema=wire["tools"][0]["function"]["parameters"]
        assert set(schema["required"]) == {"role","review","c1","c2"}
        assert "survey" in schema["properties"]["role"]["enum"]
        return reply(dict(role="survey",review="score_basis",c1="route_id",c2="as_of_year"))
    monkeypatch.setattr(q,"_exchange",inspect)
    request = {k:v for k,v in advice(item).items() if k!="columns"}
    r=api.post(API+"/imports/analyze",json=request)
    assert r.status_code==200,r.text
    result=r.json()
    assert result["suggestions"]=={"内部私有线路代号":"route_id","调查所属年":"as_of_year"}
    assert "检测" in result["role"] and "口径" in result["review"]
    assert agent.client.calls==1 and len(agent.projects())==1
    assert "DO-NOT-STORE" not in str(result)
    for wrong in ({"columns":["调查所属年"]},{"sheet_name":"不存在"},{"role":"survey"},{"upload_id":"a"*32}):
        assert api.post(API+"/imports/analyze",json=request|wrong).status_code==422
    assert agent.client.calls==1


@pytest.mark.parametrize("role,review,expected",[
    ("survey","locations",200),("delete","locations",502),("survey","execute",502),
    ("survey","score_basis",200),("unknown","missing",200),
])
def test_automatic_analysis_even_for_recognized_schema_is_not_a_publish_tool(app,monkeypatch,role,review,expected):
    api,agent=app
    item=upload(api,"路线,年份,方向,起点m,终点m,PCI\nG1,2025,上行,0,100,88\n")
    assert not item["sheets"][0]["candidates"]
    monkeypatch.setattr(q,"_exchange",lambda *a:reply(dict(role=role,review=review)))
    request=dict(upload_id=item["upload_id"],sheet_name=None)
    r=api.post(API+"/imports/analyze",json=request)
    assert r.status_code==expected,r.text
    assert len(agent.projects())==1 and agent.client.calls==1
    assert api.post(API+"/imports/check",json={"sources":[request|dict(stake_unit="m")]}).status_code==200
    agent.client=None
    assert api.post(API+"/imports/analyze",json=request).status_code==409


def test_default_protocol_screens_service_credentials_and_forbids_hidden_sheets(app,monkeypatch):
    api,agent=app
    item=upload(api,"路线,年份,单元编号,PCI,非公开,访问令牌,api_key,项目名称,编号甲,手机号13812345678\n"
                    "S18,2025,001,23.4,SECRET,SECRET,SECRET,SECRET,1,123\n")
    def inspect(endpoint,raw):
        wire=json.loads(raw)
        text=json.dumps(wire,ensure_ascii=False)
        assert all(x not in text for x in ("SECRET","非公开","令牌","api_key","项目名称","编号甲","手机号","13812345678"))
        props=wire["tools"][0]["function"]["parameters"]["properties"]
        return reply({k:"unresolved" for k in props if k.startswith("c")}|dict(role="survey",review="missing"))
    monkeypatch.setattr(q,"_exchange",inspect)
    assert api.post(API+"/imports/analyze",json={"upload_id":item["upload_id"]}).status_code==200
    assert agent.client.calls==1


@pytest.mark.parametrize("source,value",[
    ("车道数",4),("车道数量",6),("基层类型","无机料"),("面层厚度（cm）",9),("基层厚度（cm）",24),
    ("通车时间",2012),("路线长度",5000),("设计年限",15)])
def test_unrelated_reference_fields_do_not_become_observation_bindings(app,source,value):
    api,agent=app
    item=upload(api,DATA.replace("内部备注",source).replace("秘密资料",str(value)))
    assert source not in item["sheets"][0]["candidates"]
    assert api.post(API+"/imports/advice",json=advice(item,[source])).status_code==422
    assert agent.client.calls==0


def test_non_survey_model_roles_do_not_get_observation_mapping_buttons(app,monkeypatch):
    api,agent=app
    item=upload(api)
    monkeypatch.setattr(q,"_exchange",lambda *a:reply(dict(role="structure",review="scope",c1="route_id",c2="as_of_year")))
    res=api.post(API+"/imports/analyze",json={"upload_id":item["upload_id"]})
    assert res.status_code==200 and res.json()["suggestions"]=={}
    assert res.json()["role"]=="路面结构资料" and agent.client.calls==1


def test_connection_failure_is_distinct_from_an_invalid_single_format(app,monkeypatch):
    api,agent = app
    item = upload(api)
    def fail(*_):
        raise OSError("confidential endpoint detail")
    monkeypatch.setattr(q,"_exchange",fail)
    res = api.post(API+"/imports/analyze",json={"upload_id":item["upload_id"]})
    assert res.status_code==503 and "confidential" not in res.text and "本机" in res.text
    assert agent.client.calls==1
    assert api.post(API+"/imports/check",json=dict(sources=[spec(item)])).status_code==200
