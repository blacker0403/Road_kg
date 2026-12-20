"""End-to-end turns exercise the real importer and stores, never a network transport."""
from copy import deepcopy
import json
from pathlib import Path
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.private_qwen import Decision, InferenceError

DATA = """行号,年份,管理段,路线,方向,车道,起点m,终点m,长度m,路面,PCI,RQI
摘1,2023,青玉段,S801,上行,A,8100,8200,100,沥青,86,88
摘2,2023,青玉段,S801,上行,A,8200,8300,100,沥青,88,87
摘3,2024,青玉段,S801,上行,A,8100,8200,100,沥青,,91
"""


class LocalStub:
    limit, calls = 10, 0
    def __init__(self):
        self.seen = []

    def decide(self, context, sid, turn):
        self.seen.append(deepcopy(context))
        self.calls += 1
        if self.calls == 1:
            return Decision(outcome="clarify", explanation="核算结果见表。", question="是否只考虑上行？")
        return Decision(outcome="answer", explanation="本次只核对现有数据。", question="")


def project(tmp_path, data=DATA, model=None):
    agent = Assistant(tmp_path/"engine", client=model)
    item = agent.import_project("route.csv", data.encode(), "青玉计划", "m")
    return agent, item["project_id"]


def test_zero_missing_and_year_scope_and_full_local_export(tmp_path):
    agent, pid = project(tmp_path)
    stats = next(p for p in agent.projects() if p["project_id"] == pid)
    assert stats["years"] == [2023,2024] and stats["unit_count"] == 3
    sid = agent.create_session(pid)
    result = agent.chat("请逐段列出PCI并求算术平均值，只查2023年。", session_id=sid)
    assert not result["model_used"] and result["artifacts"] and "87" in result["answer"]
    assert result["evidence"] and result["session_id"] == sid
    a = result["artifacts"][0]
    table = agent.artifact(a["artifact_id"], sid)
    assert any(r.get("行号") == "摘2" and r.get("起点m") == 8200 and r["PCI"] == 88 for r in table["rows"])
    assert not any(str(r.get("年份")) == "2024" for r in table["rows"])
    assert len(table["source_sha256"]) == 64 and len(table["rows"]) == a["row_count"]
    with pytest.raises(KeyError):
        agent.artifact(a["artifact_id"], agent.create_session(pid))
    resumed = Assistant(tmp_path/"engine")
    assert resumed.session(sid)["turns"][0]["result"] == result
    assert sid in {item["session_id"] for item in resumed.sessions(pid)}
    assert resumed.artifact(a["artifact_id"],sid) == table


def test_followup_replays_the_request_and_only_numeric_projection(tmp_path):
    model = LocalStub()
    agent, pid = project(tmp_path, model=model)
    agent.add_material(pid, "说明.md", "原始随件保密文字，不可放入聊天。".encode())
    sid = agent.create_session(pid)
    result = agent.chat("青玉段S801逐条核查PCI，范围我还没定。", session_id=sid)
    assert result["delivery_status"] == "needs_clarification" and "是否只考虑" in result["answer"]
    other = agent.chat("只算上行。", session_id=sid)
    assert other["model_used"] and other["artifacts"] and len(model.seen) == 2
    text = json.dumps(model.seen[1], ensure_ascii=False)
    assert "只算上行" in text and "逐条核查" in text and "指标" in text
    assert not any(value in text for value in ("S801","青玉","8100","原始随件","route.csv","摘1",pid,sid))
    assert len(agent.session(sid)["turns"]) == 2


def test_secret_blocked_locally_without_logging_and_no_state_leak(tmp_path):
    model = LocalStub()
    agent,pid = project(tmp_path,model=model)
    sid = agent.create_session(pid)
    answer = agent.chat("api_key: synthetic-secret-value", session_id=sid)
    assert not model.seen and not answer["model_used"] and answer["local_only"]
    assert "synthetic-secret-value" not in json.dumps(agent.session(sid))
    with pytest.raises((ValueError,KeyError)):
        agent.create_session("road_kg_default")
    with pytest.raises((ValueError,KeyError)):
        agent.session("../outside")


def test_unavailable_model_keeps_factual_deliverable(tmp_path):
    class Unavailable:
        def decide(self, *args):
            raise InferenceError("transport")
    agent,pid = project(tmp_path,model=Unavailable())
    sid = agent.create_session(pid)
    result = agent.chat("逐段列出RQI。",session_id=sid)
    assert result["delivery_status"] == "partial" and result["artifacts"]
    assert not result["model_used"] and result["warnings"]


def test_empty_scenario_reaches_the_model_and_plain_chat_is_not_a_receipt(tmp_path):
    model=LocalStub()
    agent=Assistant(tmp_path/"engine",client=model)
    sid=agent.create_session("empty")
    result=agent.chat("假设有两个单元，何时需要补测？",session_id=sid)
    assert result["model_used"] and result["delivery_status"] == "needs_clarification"
    assert not result["evidence"] and not result["artifacts"]


def test_raw_copy_mismatch_fails_closed_before_model(tmp_path):
    model=LocalStub()
    agent,pid=project(tmp_path,model=model)
    path=agent.store.source_path(agent.manager.get_project(pid))
    path.chmod(0o600)
    path.write_text("tampered")
    with pytest.raises(ValueError):
        agent.chat("比较PCI。",session_id=agent.create_session(pid))
    assert not model.seen


def test_known_unit_prevents_thousandfold_misinterpretation(tmp_path):
    agent=Assistant(tmp_path/"engine")
    data=DATA.replace("起点m,终点m,长度m", "起点km,终点km,长度km")
    item=agent.import_project("road.csv",data.encode(),"量纲项目","m")
    result=agent.chat("逐段列出PCI",session_id=agent.create_session(item["project_id"]))
    assert result["artifacts"][0]["preview"][0]["起点m"] == 8100000


def test_material_tamper_is_detected_and_new_material_is_versioned(tmp_path):
    agent,pid=project(tmp_path)
    sid=agent.create_session(pid)
    first=agent.chat("逐段列出PCI",session_id=sid)
    agent.add_material(pid,"补充.md","按检测长度加权的均值，统计 PCI。".encode())
    second=agent.chat("补充核算",session_id=sid)
    assert first["source_revision"] != second["source_revision"]
    file=next((agent.manager.project_dir(pid)/"materials").glob("*/source.md"))
    file.write_text("changed")
    with pytest.raises(ValueError):
        agent.chat("重查",session_id=sid)


def test_external_symlink_state_rejected(tmp_path):
    (tmp_path/"other").mkdir()
    (tmp_path/"state").symlink_to(tmp_path/"other",target_is_directory=True)
    with pytest.raises(ValueError):
        Assistant(tmp_path/"state")


def test_direction_correction_cannot_relabel_an_unrelated_row(tmp_path):
    model = LocalStub()
    agent,pid = project(tmp_path, model=model)
    sid = agent.create_session(pid)
    first = agent.chat("S801上行A车道逐段核查PCI。", session_id=sid)
    assert first["artifacts"]
    revised = agent.chat("刚才上行是笔误，实际是下行A车道，请按下行重新出表。", session_id=sid)
    assert not revised["artifacts"] and "下行" in revised["answer"] and "无匹配" in revised["answer"]
    assert revised["delivery_status"] == "blocked_missing_data"
    assert len(model.seen) == 1
    assert agent.artifact(first["artifacts"][0]["artifact_id"],sid)["rows"][0]["方向"] == "上行"


def test_new_year_scope_overrides_prior_filter_without_union(tmp_path):
    agent,pid = project(tmp_path)
    sid = agent.create_session(pid)
    agent.chat("只查2023年，逐条列出 RQI。",session_id=sid)
    result = agent.chat("改为只查2024年。",session_id=sid)
    assert {r["年份"] for r in result["artifacts"][0]["preview"]} == {2024}
    assert 91 in [r.get("RQI") for r in result["artifacts"][0]["preview"]]


def test_new_route_rejects_previous_evidence_and_multi_route_preserves_dimension(tmp_path):
    agent,pid = project(tmp_path, DATA.replace("摘2,2023,青玉段,S801","摘2,2023,青玉段,S802"))
    sid=agent.create_session(pid)
    result=agent.chat("请列出S802上行的PCI明细。",session_id=sid)
    assert {r["路线"] for r in result["artifacts"][0]["preview"]} == {"S802"}
    result=agent.chat("只看S899的PCI。",session_id=sid)
    assert not result["artifacts"] and result["delivery_status"] == "blocked_missing_data"


def test_model_cannot_insert_unverified_measurements_or_publish_an_unfinished_clause(tmp_path):
    class Invented:
        def decide(self,*args):
            return Decision(outcome="answer",explanation="本次可以核对。各行实测为55.73分。部分路段建议",question="")
    agent,pid=project(tmp_path,model=Invented())
    result=agent.chat("逐段列出PCI并说明完整性。",session_id=agent.create_session(pid))
    assert "55.73" not in result["answer"] and "路段建议" not in result["answer"]
    assert "本次可以核对。" in result["answer"] and result["artifacts"]


def test_second_turn_without_more_material_does_not_ask_twice(tmp_path):
    class Insistent:
        def decide(self,*args):
            return Decision(outcome="clarify",explanation="现有材料只能复算检测值。",question="需要补充施工清单吗？")
    agent,pid=project(tmp_path,model=Insistent())
    sid=agent.create_session(pid)
    agent.chat("复算 PCI 并核对施工清单。",session_id=sid)
    result=agent.chat("我现在没有更多资料。",session_id=sid)
    assert result["delivery_status"] == "partial" and "需要补充施工清单吗？" not in result["answer"]
    assert result["artifacts"]


def test_model_cannot_claim_workflow_or_overwrite_a_computed_schedule(tmp_path):
    class Hallucination:
        def decide(self,*args):
            return Decision(outcome="answer",explanation="项目A应当投入900万元。建议优先核实工期。",question="")
    agent=Assistant(tmp_path/"engine",client=Hallucination())
    sid=agent.create_session()
    result=agent.chat("A路段大修（原计划2025年1至2月，预算530万元），2025年度到位资金100万元，2026年度维持600万元。给出滚动排期。",session_id=sid)
    assert "900" not in result["answer"] and "核实工期" in result["answer"]


@pytest.mark.parametrize("change", ["年份更正为2024年。","改查2024年。","检测年度改为2024。"])
def test_correct_time_slice(tmp_path, change):
    agent,pid=project(tmp_path)
    sid=agent.create_session(pid)
    agent.chat("只查2023年，逐段列出 RQI。",session_id=sid)
    result=agent.chat(change,session_id=sid)
    assert {r["年份"] for r in result["artifacts"][0]["preview"]} == {2024}


def test_correct_interval_direction_and_reset_request(tmp_path):
    agent,pid=project(tmp_path)
    sid=agent.create_session(pid)
    agent.chat("仅查8100至8200米的 PCI 明细。",session_id=sid)
    result=agent.chat("改为8200至8300米，增加RQI。",session_id=sid)
    assert {r["起点m"] for r in result["artifacts"][0]["preview"]} == {8200}
    assert "RQI" in result["artifacts"][0]["columns"]
    result=agent.chat("实际是下行，请按原表核算。",session_id=sid)
    assert not result["artifacts"]
    result=agent.chat("恢复原始条件。",session_id=sid)
    assert "RQI" not in result["artifacts"][0]["columns"]
    assert {r["起点m"] for r in result["artifacts"][0]["preview"]} == {8100}


def test_docx_text_is_bound_to_source(tmp_path):
    import io
    from docx import Document
    agent,pid=project(tmp_path)
    buf=io.BytesIO()
    doc=Document()
    doc.add_paragraph("原件已登记。")
    doc.save(buf)
    agent.add_material(pid,"声明.docx",buf.getvalue())
    path=next((agent.manager.project_dir(pid)/"materials").glob("*/text.json"))
    path.write_text('[{"locator":"1","text":"错误资料"}]')
    with pytest.raises(ValueError):
        agent.snapshot(pid)


def test_narrative_cannot_respell_the_computed_score(tmp_path):
    class Spelled:
        def decide(self,*args):
            return Decision(outcome="answer",explanation="算术平均值为八点二二分。原始记录可逐项核对。",question="")
    agent,pid=project(tmp_path,model=Spelled())
    answer=agent.chat("计算PCI算术均值。",session_id=agent.create_session(pid))["answer"]
    assert "八点二二" not in answer and "原始记录" in answer


@pytest.mark.parametrize("column", ["检测长度","长度"])
def test_independent_length_unit_overrides_stake_form(tmp_path,column):
    agent,pid=project(tmp_path,"年份,路线,起点m,终点m,"+column+",长度单位,PCI\n2024,S08,8000,8100,0.1,km,90\n")
    assert agent.read_rows(agent.metadata(pid))[0]["长度m"]==100


@pytest.mark.parametrize("header,body", [
    ("年份,路线,起点m,终点m,PCI,PCI","2021,S123,0,100,98,30"),
    ("年份,路线,起点m,终点m,长度m,长度单位,PCI","2021,S123,0,100,0.1,km,98"),
    ("年份,路线,起点m,终点m,长度,长度单位,PCI","2021,S123,0,100,0.1,cm,98"),
])
def test_ambiguous_input_rejected_before_publication(tmp_path,header,body):
    agent=Assistant(tmp_path/"engine")
    with pytest.raises(ValueError):
        agent.import_project("table.csv",(header+"\n"+body+"\n").encode(),"项目","m")
    assert [p["project_id"] for p in agent.projects()] == ["empty"]


def test_excel_duplicate_column_rejected(tmp_path):
    from openpyxl import Workbook
    import io
    book=Workbook()
    sheet=book.active
    sheet.append(["年份","路线","起点m","终点m","PCI","PCI"])
    sheet.append([2024,"S43",3200,3300,40,92])
    stream=io.BytesIO()
    book.save(stream)
    agent=Assistant(tmp_path/"engine")
    with pytest.raises(ValueError):
        agent.import_project("check.xlsx",stream.getvalue(),"测试","m")


@pytest.mark.parametrize("lane",["第二车道","2车道","第2车道"])
def test_chinese_lane_id_scoped(tmp_path,lane):
    data=DATA.replace("上行,A,8100", "上行,第一车道,8100").replace("上行,A,8200", "上行,第二车道,8200")
    agent,pid=project(tmp_path,data)
    result=agent.chat(f"列出{lane}各段PCI。",session_id=agent.create_session(pid))
    assert {r["车道"] for r in result["artifacts"][0]["preview"]} == {"第二车道"}


def test_csv_rows_retain_physical_line_numbers(tmp_path):
    agent,pid=project(tmp_path,DATA.replace("摘2,","\n摘2,"))
    rows=agent.read_rows(agent.metadata(pid))
    assert rows[1]["原表行号"]==4


def test_multiple_sheets_require_selection(tmp_path):
    from openpyxl import Workbook
    import io
    book=Workbook()
    book.active.title="早期"
    for sheet in (book.active,book.create_sheet("近期")):
        sheet.append(["年份","路线","起点m","终点m","PCI"])
        sheet.append([2024,"S43",3200,3300,40])
    stream=io.BytesIO()
    book.save(stream)
    agent=Assistant(tmp_path/"engine")
    with pytest.raises(ValueError):
        agent.import_project("two.xlsx",stream.getvalue(),"项目","m")
    info=agent.import_project("two.xlsx",stream.getvalue(),"项目","m","近期")
    assert info["sheet_name"]=="近期"


def test_excel_formula_result_is_distinct_from_blank(tmp_path):
    from openpyxl import Workbook
    import io
    book=Workbook()
    book.active.append(["年份","路线","起点m","终点m","PCI","RQI"])
    book.active.append([2024,"S43",3200,3300,"=40+2",83])
    buf=io.BytesIO()
    book.save(buf)
    agent=Assistant(tmp_path/"engine")
    pid=agent.import_project("record.xlsx",buf.getvalue(),"测试","m")["project_id"]
    result=agent.chat("逐项列出PCI和RQI。",session_id=agent.create_session(pid))
    assert any("公式" in w for w in result["warnings"])
    assert result["artifacts"][0]["preview"][0]["RQI"] == 83
    assert result["delivery_status"]=="partial"


def test_mounted_document_names_and_user_chainage_stay_with_the_local_tools(tmp_path):
    m=LocalStub()
    a,pid=project(tmp_path,model=m)
    a.add_material(pid,"dryrun_private.md","分组列表，按原值复核。".encode())
    sid=a.create_session(pid)
    r=a.chat("项目编号 AB-732 见 dryrun_private.md，S801 只查K8+100至K8+200，列出2023年PCI均值。",session_id=sid)
    a.chat("核对桩号8100至8200米，项目编码改为DW-567。",session_id=sid)
    wire=json.dumps(m.seen,ensure_ascii=False)
    assert not any(s in wire for s in ("AB-732","dryrun_private","K8+100","K8+200","8100","8200","DW-567","S801"))
    assert "PCI" in wire and "2023" in wire and r["artifacts"]


def test_unrelated_files_cannot_be_assembled_into_one_comparison(tmp_path):
    a,pid=project(tmp_path)
    a.add_material(pid,"表头.md","行号|设计路面类型".encode())
    a.add_material(pid,"孤立行.md","摘1|水泥".encode())
    r=a.chat("逐行核对工程设计资料、检测路面类型。",session_id=a.create_session(pid))
    tab=next(z for z in r["artifacts"] if z["title"]=="跨资料核对底稿")
    assert not any(z.get("设计路面类型") for z in tab["preview"])


def test_prior_scope_changes_are_separate_and_never_projected_to_model(tmp_path):
    m=LocalStub()
    a,pid=project(tmp_path,model=m)
    sid=a.create_session(pid)
    first=a.chat("按年度逐行列出RQI。",session_id=sid)
    second=a.chat("仅查2024年。",session_id=sid)
    delta=next(z for z in second["artifacts"] if z["title"]=="与上轮差异")
    assert "与上轮" in second["answer"] and any(r["变化"]=="范围移出" for r in delta["preview"])
    payload=a.artifact(delta["artifact_id"],sid)
    assert payload["previous_revision"]==1 and payload["previous_sources"]==[first["artifacts"][0]["sha256"]]
    assert all(s not in json.dumps(m.seen,ensure_ascii=False) for s in ("摘1","青玉","8100","8200","上轮差异"))
    assert not any(z["title"]=="与上轮差异" for z in a.chat("仅查2024年。",session_id=sid)["artifacts"])


def test_mutated_user_material_is_not_described_as_a_change_of_the_same_inputs(tmp_path):
    a,pid=project(tmp_path)
    sid=a.create_session(pid)
    a.chat("按年度逐行列出PCI。",session_id=sid)
    a.add_material(pid,"补件.md","仅核对原记录。".encode())
    r=a.chat("只查2023年。",session_id=sid)
    assert "资料版本" in r["answer"] and not any(z["title"]=="与上轮差异" for z in r["artifacts"])


def test_cross_file_boundary_survives_table_parser_whitespace_and_material_order(tmp_path,monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_5 import sources
    a,pid=project(tmp_path)
    a.add_material(pid,"a.md","行号|设计路面类型".encode())
    a.add_material(pid,"b.md","摘1|水泥".encode())
    read=sources._materials
    monkeypatch.setattr(sources,"_materials",lambda *args:sorted(read(*args),key=lambda x:x["filename"]))
    r=a.chat("对照工程设计资料核查路面。",session_id=a.create_session(pid))
    tab=next(z for z in r["artifacts"] if z["title"]=="跨资料核对底稿")
    assert not any(z.get("设计路面类型") for z in tab["preview"])
