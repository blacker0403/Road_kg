"""Exercise the existing offline 8788 call path, including follow-ups, empty results and export."""
from io import BytesIO

from openpyxl import load_workbook

from tests.agent_v6.test_phase1_workbench import (
    PROJECTS, chat, create_project, local, ok, receipt_of, save_request, ui_session,
)
from tests.agent_v6.test_server_v6 import run_panel


def test_strict_receipt_in_existing_offline_turn_and_followup(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    text = "2026年度，按可评车道公里，PQI大于90为优等路。优等路率需要高于88%，反求最低养护资金。"
    t = chat(local, sid, text)["turn"]
    result = receipt_of(t, "plan")
    assert len([r for r in t["receipts"] if r.get("artifact_kind") == "plan"]) == 1
    assert result["metrics"]["template_metadata"]["assessment"]["rule"] == "gt_gt"
    assert result["metrics"]["target_pqi"] is None
    follow = receipt_of(chat(local, sid, "按原目标改成五年规划，反求最低资金")["turn"], "plan")
    m = follow["metrics"]
    assert m["horizon_years"] == 5
    assert m["target_good_rate"] == 88 and m["target_pqi"] is None
    assert m["template_metadata"]["assessment"]["rule"] == "gt_gt"
    different = receipt_of(chat(local, sid, "改成2026年优等路率不低于88%，反求最低资金")["turn"], "plan")
    assert different["metrics"]["template_metadata"]["assessment"]["rule"] == "gt_ge"
    adjusted = receipt_of(chat(local, sid, "2026年优等路率高于89%，反求最低资金")["turn"], "plan")
    assert adjusted["metrics"]["assessment_rule"] == "gt_gt"
    assert adjusted["metrics"]["target_good_rate"] == 89
    explicit = receipt_of(chat(local, sid, "2026年PQI≥90为优等路，优等路率高于89%，反求最低资金")["turn"], "plan")
    assert explicit["metrics"]["assessment_rule"] == "ge_gt"


def test_real_panel_separates_reference_bill_unknowns_and_strict_commission():
    run_panel(r"""
      const m={decision_version:"v4_1",policy_mode:"target_inversion",origin:2025,horizon_years:1,
        yearly_panel:[{year:2026,rate_pct:98.23,evaluated_target_met:true,kpi_status:"undetermined"}],
        scheduled_sections:4,spend_yuan:75000,minimum_required_yuan:75000,funding_status:"minimum_verified",
        template_metadata:{assessment:{rule:"gt_gt", label:"PQI > 90，路率 > 88%", funding:{increment_yuan:0,
          base_yuan:75000,indicator_only_yuan:0},coverage:{partial_m:1010,quality_m:300,cement_m:700},
          years:[{year:2026,required_m:221,good_m:250,natural_good_m:241,evaluated_m:250,unknown_m:2010,
          rate_pct:100,natural_rate_pct:96.4,gross_lo_pct:11.062,gross_hi_pct:100}]}},
        funding_constraints:[{year:2026, measure:"rate",score_operator:">",rate_operator:">",target:88,
          cutoff:90,baseline:96.4,achieved:100,evaluated_m:250,required_m:221}]};
      const art={artifact_kind:"plan",artifact_id:"a",metrics:m,l2_preview:[],l2_rows:0};
      renderPanel(root,"plan_compare",{panels:["plan_compare"],turns:[{turn:1,receipts:[art]}]},{});
      for (const s of ["PQI > 90","路率 > 88%","路率增量","放宽路率","11.062","质量隔离"])
        assert.ok(root.text().includes(s),s);
      assert.ok(!root.text().includes("≥90 分路率"));
    """)


def strict_source(local):
    pid, _ = create_project(local)
    sid = ui_session(local, pid)["session_id"]
    phrase = "2026年至2030年五年规划，PQI大于90为优等路，优等路率高于88%，反求最低资金"
    plan = receipt_of(chat(local,sid,phrase)["turn"],"plan")
    m = plan["metrics"]
    root = f"{PROJECTS}/{pid}/libraries"
    assert m["scheduled_sections"] > 0 and m["assessment_rule"] == "gt_gt"
    request = save_request(sid, plan)
    original = ok(local.post(root+"/save_from_artifact",json=request))
    return root,original,dict(expected_data_version=request["expected_data_version"],
                              expected_parameter_version=request["expected_parameter_version"])


def test_save_revise_replay_and_export_strict_planning(local):
    root,original,expected = strict_source(local)
    path = root+"/"+original["library_id"]
    old = local.get(path+"/export.csv").content
    assert len(old)>50
    entry, = ok(local.get(root))["libraries"]
    assert entry["assessment_rule"] == "gt_gt" and entry["policy_mode"] == "target_inversion"
    controls = dict(**expected,lock_years=1, total_budget_yuan=40_000_000., annual_caps_yuan=[8_000_000.]*5)
    draft = ok(local.post(path+"/revise",json=controls))
    assert draft["summary"]["assessment_rule"]=="gt_gt" and draft["summary"]["target_good_rate"]==88
    assert draft["summary"]["funding_basis"]=="capped" and draft["summary"]["target_pqi"] is None
    assert draft["changes"]["annual"][0]["delta_yuan"]==0
    assert len(ok(local.get(root))["libraries"])==1
    saved = ok(local.post(path+"/save_revision",json=dict(**expected,draft_id=draft["draft_id"])))
    assert local.get(path+"/export.csv").content==old
    assert ok(local.get(path+"/changes/"+saved["library_id"])) == draft["changes"]
    assert local.get(saved["xlsx_url"]).content[:2]==b"PK"
    assert len(ok(local.get(root))["libraries"]) == 2
    assert local.post(path+"/revise",json=dict(controls,expected_data_version="old")).status_code==409


def test_project_opt_in_default_and_rollback_do_not_change_other_projects(local):
    pid,_=create_project(local)
    item = next(s for s in ok(local.get(PROJECTS))["projects"] if s["project_id"]==pid)
    ok(local.post(f"{PROJECTS}/{pid}/rename",json={"expected_version":item["management_version"],"display_name":"第一项目"}))
    peer,_=create_project(local,route="S6")
    endpoint=f"{PROJECTS}/{pid}/parameters"
    settings=ok(local.get(endpoint))
    initial=settings["parameters"]
    assert "inversion_profile" not in initial["planning"]
    initial["planning"]["inversion_profile"]="gd_strict_v1"
    ok(local.post(endpoint,json=dict(expected_version=settings["expected_version"],parameters=initial)))
    edited=ok(local.get(endpoint))
    assert edited["parameters"]["planning"]["inversion_profile"]=="gd_strict_v1"
    assert "inversion_profile" not in ok(local.get(f"{PROJECTS}/{peer}/parameters"))["parameters"]["planning"]
    def plan():
        sid=ui_session(local,pid)["session_id"]
        return receipt_of(chat(local,sid,"编制2026年规划，反求最低养护资金")["turn"],"plan")["metrics"]
    result = plan()
    assert result["assessment_rule"]=="gt_gt" and result["target_good_rate"]==88
    assert result["target_pqi"] is None and result["rate_cutoff"]==90
    initial["planning"].pop("inversion_profile")
    ok(local.post(endpoint,json=dict(expected_version=edited["expected_version"],parameters=initial)))
    assert not plan().get("assessment_rule")


def test_new_inspection_replaces_forecast_and_closes_elapsed_budget(local):
    root, original, old_versions = strict_source(local)
    path = root+"/"+original["library_id"]
    old_csv = local.get(path+"/export.csv").content
    tables = root.removesuffix("libraries")+"tables"
    data=["路线编码,单元编号,方向,车道,起点桩号,终点桩号,路面类型,检测年份,PCI,RQI,RDI,PBI,SRI,PQI"]
    for i in range(5):
        data.append(f"G80,U{i},上行,1,{86800+i*400},{87200+i*400},沥青,2026,72,84,82,91,{60 if i==0 else 93},78")
    raw=("\n".join(data)+"\n").encode("utf-8-sig")
    stage=ok(local.post(tables+"/upload",files={"file":("2026检测.csv",raw)}))
    assert stage["role"]=="inspection_append"
    update=dict(staging_token=stage["staging_token"],role=stage["role"],expected_version=stage["data_version"],
                mapping=stage["proposal"]["mapping"],unit_hints=stage["proposal"]["unit_hints"])
    ok(local.post(tables+"/confirm",json=update))
    previous,=ok(local.get(root))["historical_libraries"]
    refresh=previous["roll_forward"]
    assert refresh["origin"]==2026
    current={k:v for k,v in refresh.items() if k.startswith("expected_")}
    body=dict(**current,lock_years=0,annual_caps_yuan=[None]*5,total_budget_yuan=None)
    assert local.post(path+"/revise",json=body).status_code==409
    assert local.post(path+"/revise",json=dict(body|old_versions,rebase_to_latest=True)).status_code==409
    trial=ok(local.post(path+"/revise",json=dict(body,rebase_to_latest=True)))
    m=trial["summary"]
    assert m["origin"]==2026 and m["yearly_panel"][0]["year"]==2027 and m["yearly_panel"][-1]["year"]==2031
    assert m["data_version"]==current["expected_data_version"] and m["assessment_rule"]=="gt_gt"
    assert m["revision_mode"]=="new_inspection" and m["previous_origin"]==2025
    assert m["elapsed_planned_yuan"]==original["summary"]["yearly_panel"][0]["spend_yuan"]
    assert m["actual_execution_known"] is False
    assert trial["changes"]["annual"][0]["year"]==2027
    assert m["template_metadata"]["assessment"]["forecast"]["trained_through"]==2026
    assert local.get(path+"/export.csv").content==old_csv
    assert m["scheduled_sections"] > 0
    saved=ok(local.post(path+"/save_revision",json=dict(**current,draft_id=trial["draft_id"])))
    rows=ok(local.get(root+"/"+saved["library_id"]))["rows"]
    assert rows and all(r["baseline_pci"]==72. for r in rows)
    assert ok(local.get(path+"/changes/"+saved["library_id"]))==trial["changes"]
    assert local.get(path+"/export.csv").content==old_csv


def test_historical_rebase_button_uses_latest_version_and_blank_money():
    run_panel(r"""
      import {renderLibraryHistory} from './app/agent_v6/artifact_views.js';
      Element.prototype.checkValidity=()=>true;
      const item={id:"lib_"+"0".repeat(32),decision_version:"v4_1",policy_mode:"target_inversion",
        origin:2025,horizon:2,data_version:"prior",parameter_version:"params",yearly_panel:[{year:2026},{year:2027}],scheduled_sections:1,spend_yuan:5000,
        assessment_rule:"gt_gt",created_at:"2025-01-01",annual_caps_yuan:[5000,9000],total_budget_yuan:14000,
        roll_forward:{origin:2026,expected_data_version:"new",expected_parameter_version:"current"}};
      let sent;
      const api={libraries:async()=>({libraries:[],historical_libraries:[item]}),
        revision:async(path,body)=>{sent=body;throw Error("stop");}};
      await renderLibraryHistory(root,"here",api)();
      assert.ok(root.text().includes("按 2026 年新检测续编"),root.text());
      await root.all().find(e=>e.textContent==="试排并查看变更").events.click();
      assert.equal(sent.rebase_to_latest,true);
      assert.equal(sent.expected_data_version,"new");
      assert.equal(sent.lock_years,0);
      assert.deepEqual(sent.annual_caps_yuan,[null,null]);
      assert.equal(sent.total_budget_yuan,null);
    """)


def test_saved_planning_evidence_is_content_addressed_bound_and_verified(local,tmp_path):
    from hashlib import sha256
    import json
    root,source,_=strict_source(local)
    m=source["summary"]
    key=m["planning_evidence_sha256"]
    proof,=list((tmp_path/"projects").rglob("evidence-"+key+".json"))
    assert sha256(proof.read_bytes()).hexdigest()==key
    v=json.loads(proof.read_bytes())
    assert v["receipt"]["digest"]==m["template_metadata"]["assessment"]["digest"]
    assert v["receipt"]["rule"]=="gt_gt" and v["data_version"]==m["data_version"]
    assert v["schedule_sha256"]==sha256((proof.parent/"units.parquet").read_bytes()).hexdigest()
    assert not proof.stat().st_mode & 0o222
    proof.chmod(0o600)
    proof.write_text("{}")
    assert local.get(root+"/"+source["library_id"]+"/export.csv").status_code in (409,422)


def test_tool_schema_stays_frozen_without_host_flags():
    import json
    from hashlib import sha256
    from pavement_knowledge.agent_v6.tools import PlanV41
    public=json.dumps(PlanV41.model_json_schema(),ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
    assert b"assessment_rule" not in public
    assert sha256(public).hexdigest()=="a1ee24896482fa2bd26e892f0ea5b7a78a3e281b48c63a6b5fd6f9291da22a4e"


def test_missing_evidence_on_one_version_never_breaks_other_saved_libraries(local,tmp_path):
    import json
    root,first,expected = strict_source(local)
    key=first["library_id"]
    base=root+"/"+key
    body=dict(**expected,lock_years=1,annual_caps_yuan=[None]*5,total_budget_yuan=None)
    trial=ok(local.post(base+"/revise",json=body))
    second=ok(local.post(base+"/save_revision",json=dict(**expected,draft_id=trial["draft_id"])))
    file,=list((tmp_path/"projects").rglob(key+"/summary.json"))
    snapshot=json.loads(file.read_text())
    snapshot.pop("planning_evidence_sha256")
    file.write_text(json.dumps(snapshot))
    assert local.get(base+"/export.csv").status_code==409
    listing=ok(local.get(root))
    assert [row["id"] for row in listing["libraries"]]==[second["library_id"]]
    assert listing["evidence_review"]==[key]
    assert local.get(root+"/"+second["library_id"]+"/export.csv").status_code==200



def test_reference_price_lookup_uses_later_methods_with_the_original_scope(tmp_path):
    from pavement_knowledge.agent_v6 import material_prices
    from tests.agent_v6.test_engineer_materials import TABLE, add
    add(tmp_path, "here", TABLE, route="G1")
    add(tmp_path, "elsewhere", TABLE, route="G2")
    add(tmp_path, "later", TABLE, route="G1", year=2027)
    chosen = dict(method_id="b", method="HET-P", applied_yuan_m2=75., basis="参考上限价", units=1)
    row = dict(scheduled_method_id="a", route_id="G1", segment_id="u",
               interventions=[dict(scheduled_method_id="a"), dict(scheduled_method_id="b")])
    matches = material_prices.compare_prices(tmp_path, [chosen], [row], 2026)
    assert [(v["route"], v["document_method"], v["low"]) for v in matches] == [("G1", "HET-P", 70.)]
