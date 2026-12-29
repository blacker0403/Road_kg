"""Offline interactions with the actual ES modules and synthetic project records."""
from test_peer_workbench_ui import SHELL
from test_server_v6 import UI, run_panel


def test_new_session_defaults_and_explicit_legacy_keep_history_separate():
    run_panel(SHELL + """
        Element.prototype.focus = () => {};
        await start();
        assert.equal(select("#forecast-version").value, "");
        assert.equal(select("#decision-version").value, "");
        const create = async (id, forecast, decision, control) => {
          data.sessions = {...session, session_id:id, stack_profile:"research_v4",
            forecast_version:forecast, decision_version:decision, mode:"offline"};
          await select(control).events[control === "#new-session" ? "click" : "change"]();
          await flush();
          const request = requests.filter(([key]) => key === "sessions").at(-1)[1];
          assert.equal(request.forecast_version, forecast);
          assert.equal(request.decision_version, decision);
          assert.equal(select("#forecast-version").value, forecast);
          assert.equal(select("#decision-version").value, decision);
        };
        await create("s2", "v3_4", "v4_1", "#new-session");
        select("#forecast-version").value = "v3_3";
        await create("s3", "v3_3", "v4_1", "#forecast-version");
        select("#decision-version").value = "v4";
        await create("s4", "v3_3", "v4", "#decision-version");
        await create("s5", "v3_4", "v4_1", "#new-session");
        select("#session-select").value = session.session_id;
        await select("#session-select").events.change({target:select("#session-select")});
        assert.equal(select("#forecast-version").value, "");
        assert.equal(select("#decision-version").value, "");
    """, (UI / "index.html").read_text())


def test_actual_board_caps_and_review_status_do_not_depend_on_page_size():
    run_panel(r"""
        const yearly_panel = [10000000, 0, 7000000, null].map((cap_yuan,i) => ({year:2026+i,cap_yuan}));
        const rows = [
          {safety_recheck:false, l2_missing:["需安全专项复核"]},
          {yearly:[{year:2028,demand_class:"安全专项复核"}]},
          {safety_recheck:true},
          {baseline_sri:74.9,highway_grade:"expressway",pavement_type:"asphalt"},
          {baseline_sri:80, l2_missing:["规划期抗滑复核"]},
          {baseline_sri:82},
          {safety_recheck:false},
          {safety_status:"规划期抗滑待核", safety_recheck:false},
          {safety_status:"正常", yearly:[{l2_missing:["安全专项复核"]}]},
          {safety_status:"缺抗滑指标待核", demand_class:"安全专项复核"},
        ].map((r,i) => ({route_id:"G"+i,yearly:[],...r}));
        const receipt = {artifact_id:"a", artifact_kind:"plan",l2_rows:120, l2_preview:rows,
          metrics:{decision_version:"v4_1", horizon_years:4, as_of_year:2025, yearly_panel,
            total_budget_yuan:47000000, annual_caps_yuan:[10000000,0,7000000,null],
            safety_review_units:67,cement_isolated_units:0,special_structure_units:30,quarantined_units:4,
            include_ancillary_cost:false}};
        const snapshot = {panels:["plan_compare"],turns:[{turn:1,receipts:[receipt]}]};
        const column = (tableName, name) => {
          const grid = root.all().find(n=>n.tag==="table" && n.className.includes(tableName));
          const index = grid.all().filter(n=>n.tag==="th").findIndex(n=>n.text().includes(name));
          assert.ok(index >= 0, name);
          return grid.all().filter(n=>n.tag==="tr").slice(1).map(r=>r.children[index].verbatim());
        };
        renderPanel(root, "plan_compare", snapshot, {});
        assert.deepEqual(column("decision-schedule","安全复核"), [
          "需安全专项复核","需安全专项复核","需安全专项复核","需安全专项复核",
          "规划期抗滑待核","正常","缺抗滑指标待核","规划期抗滑待核","需安全专项复核","需安全专项复核"]);
        assert.deepEqual(column("decision-annual","年度上限"),["1,000","0","700","受总包约束"]);
        assert.doesNotMatch(root.text(), /未标记/);
        for (const text of ["规划期","2026–2029","总预算上限","4,700 万元","各年资金上限",
             "2027 年 0 万元","2028 年 700 万元","附加费未计入"]) assert.ok(root.text().includes(text), text);
        const counters = root.all().filter(n=>n.className==="kpi").map(n=>n.verbatim());
        assert.ok(counters.includes("安全复核67") && counters.includes("水泥路面单列0") &&
                  counters.includes("特殊构造物30") && counters.includes("质量隔离4"), counters);
        const historical = {yearly_panel:[{year:2026},{year:2027}],as_of_year:2025,
          total_budget_yuan:0, annual_caps_yuan:[0,null],metadata:{},unit_schedule:rows,total:120};
        renderPanel(root, "plan_compare", snapshot, {templateView:async()=>historical});
        await new Promise(resolve=>setImmediate(resolve));
        assert.deepEqual(column("decision-annual","年度上限"),["0","受总包约束"]);
    """)


DIALOG = r"""
    import {openFieldPicker, openParametersDialog, openTablesDialog} from "./app/agent_v6/project_dialogs.js";
    import {openBatchImportDialog} from "./app/agent_v6/batch_import_dialog.js";
    Object.assign(Element.prototype, {
      removeEventListener(key) { delete this.events[key]; },
      showModal() { this.open = true; }, close() { this.open = false; this.events.close?.(); },
      querySelector() { return root; }, click() { return this.events.click?.(); },
      remove() {}, focus() {}, scrollIntoView() {}, isConnected:true,
    });
    Object.defineProperties(Element.prototype, {
      childElementCount: { get() { return this.children.length; } },
      classList: { get() { return { add() {}, remove() {}, toggle() {} }; } },
    });
    const dialog = new Element("dialog");
    document.querySelector = () => dialog;
    const find = text => root.all().find(e => e.textContent === text);
    const controls = label => root.all().filter(e => e.attrs["aria-label"] === label);
    const change = (control, value, event="input") => {
      control.value = value;
      control.events[event]();
    };
    const submit = async () => root.all().find(e=>e.tag==="form").events.submit({preventDefault(){}});
    const inferred = {route_id:"G80", highway_grade:"expressway", grade_source:"route_inferred_l1"};
    const unknown = {route_id:"X03", highway_grade:null, grade_source:null};
    const posted = [];
    const ok = data => ({ok:true, json:async()=>data});
"""


def test_import_mapping_keeps_route_scope_edits_and_excludes_deselected_sheets():
    run_panel(DIALOG + r"""
        const proposal = (name, rows) => ({
          profile:{sheet_name:name,sheet_names:["甲","乙"],suggested_year:2025,highway_grades:rows},
          mapping:{},unmapped_columns:[]});
        globalThis.fetch = async (url, request) => {
          if (url.endsWith("preview_sheet")) return ok({proposal:proposal("乙",[inferred,unknown])});
          posted.push(JSON.parse(request.body));
          return ok({project_id:"p"});
        };
        const start = () => openFieldPicker({proposal:proposal("甲",[inferred]),field_options:[],
          staging_token:"staged"},"示例",()=>{});
        start();
        assert.match(root.text(), /按高速编号\/名称预填，可修改/);
        assert.match(root.text(), /待确认/);
        await submit();
        assert.deepEqual(posted[0].parameters.highway_grades,[inferred]);
        start();
        find("确认等级").click();
        change(controls("起点桩号（米）")[0],"0");
        await submit();
        assert.equal(posted.length,1);
        assert.match(root.text(), /起终点/);
        change(controls("终点桩号（米）")[0],"300");
        const selector = root.all().find(n=>n.tag==="select" && n.value==="甲");
        selector.value = "乙";
        await selector.events.change();
        assert.equal(controls("路线编码").length,2);
        change(controls("公路技术等级")[1],"class_2","change");
        const include = root.all().find(n=>n.type==="checkbox");
        include.checked = false; include.events.change();
        assert.equal(controls("路线编码").length,1);
        include.checked = true; include.events.change();
        await submit();
        assert.equal(posted[1].sheets.length,2);
        assert.deepEqual(posted[1].parameters.highway_grades,[
          {...inferred,start_m:0,end_m:300,grade_source:"engineer_confirmed"},
          {...unknown,highway_grade:"class_2",grade_source:"engineer_confirmed"}]);
    """)


def test_batch_grade_edits_invalidate_preview_and_commit_only_reviewed_rows():
    run_panel(DIALOG + r"""
        let completed = null;
        const item = {file_id:"1", filename:"检测.csv", sheet_name:"甲", recommended:true,
          role:"inspection",row_count:1,detected_years:[2025],suggested_year:2025,
          mapping:{路:"route_id",起:"start_m",止:"end_m",指数:"pci_standard_t"},
          columns:["路","起","止","指数"],unit_hints:{},highway_grades:[inferred,unknown]};
        globalThis.fetch = async (url, opts) => {
          if (url.endsWith("/stage")) return ok({batch_token:"abc",roles:{inspection:"主检测表"},
            role_field_options:{inspection:[]},skipped_files:[],items:[item,{...item,file_id:"2"}]});
          const body = JSON.parse(opts.body);
          posted.push(body);
          if (url.endsWith("/precheck")) return ok({years:[2025],routes:["G80","X03"],unit_count:2,
            panel_rows:2,summary:{conflict_count:0,ambiguous_count:0},warnings:[],table_results:[],
            highway_grades:[...body.parameters.highway_grades,unknown]});
          assert.ok(url.endsWith("/commit"));
          return ok({project_id:"p"});
        };
        openBatchImportDialog(dialog, id=>{completed=id});
        const fileInput = root.all().find(e=>e.type==="file");
        fileInput.files = [new File(["fake"],"检测.csv")];
        fileInput.events.change();
        await find("上传并识别").click();
        assert.equal(controls("路线编码").length,2);
        await find("试算预检").click();
        assert.deepEqual(posted[0].parameters.highway_grades,[inferred]);
        assert.equal(find("一键创建项目").disabled,false);
        find("确认等级").click();
        assert.equal(find("一键创建项目").disabled,true);
        assert.doesNotMatch(root.text(), /预检未写入项目/);
        change(controls("起点桩号（米）")[0],"0");
        change(controls("终点桩号（米）")[0],"500");
        change(controls("公路技术等级")[1],"class_2","change");
        await find("试算预检").click();
        assert.match(root.text(),/工程师已确认 2 条/);
        assert.match(root.text(),/G80 · 0–500 米 · 高速公路/);
        assert.equal(controls("路线编码").length,2);
        await find("一键创建项目").click();
        assert.equal(completed,"p");
        assert.deepEqual(posted[1],posted[2]);
        assert.deepEqual(posted[2].parameters.highway_grades,[
          {...inferred,start_m:0,end_m:500,grade_source:"engineer_confirmed"},
          {...unknown,highway_grade:"class_2",grade_source:"engineer_confirmed"}]);
    """)


def test_grade_editors_save_versioned_parameters_without_overwriting_unrelated_fields():
    run_panel(DIALOG + r"""
        const data = {expected_version:"v1", parameters:{width_m:3.25, rates:{},
          planning:{annual_yuan:[0,12,null,null,null],total_yuan:32},
          highway_grades:[inferred]}, catalog:{},highway_grades:[inferred,unknown]};
        globalThis.fetch = async (url, opts) => {
          if (url.endsWith("/tables")) return ok({data_version:"d",summary:{},items:[]});
          assert.ok(url.endsWith("/parameters"));
          if (opts.body) posted.push(JSON.parse(opts.body));
          return ok(data);
        };
        let saved = 0;
        await openParametersDialog(dialog,"demo",()=>{ saved++; });
        assert.equal(controls("路线编码").length,2);
        find("添加路线或区间").click();
        change(controls("路线编码")[2],"S14");
        assert.equal(controls("公路技术等级")[2].value,"expressway");
        change(controls("起点桩号（米）")[2],"100");
        change(controls("终点桩号（米）")[2],"500");
        change(controls("公路技术等级")[2],"class_1","change");
        await submit();
        assert.equal(saved,1);
        assert.deepEqual(posted[0],{expected_version:"v1",parameters:{...data.parameters,highway_grades:[
          inferred,{route_id:"S14",start_m:100,end_m:500,highway_grade:"class_1",grade_source:"engineer_confirmed"}]}});
        await openTablesDialog(dialog,"demo",()=>{ saved++; });
        const panel = root.all().find(e=>e.className?.includes("table-grade-panel"));
        panel.open = true;
        await panel.events.toggle();
        find("确认等级").click();
        await panel.all().find(e=>e.tag==="form").events.submit({preventDefault(){}});
        assert.equal(saved,2);
        assert.deepEqual(posted[1],{expected_version:"v1",parameters:{...data.parameters,highway_grades:[
          {...inferred,grade_source:"engineer_confirmed"}]}});
    """)


def test_v41_save_uses_sealed_versions_and_protects_history_and_zero_sections():
    run_panel(r"""
        const m = {decision_version:"v4_1",horizon_years:1,plan_level:"L1",scheduled_sections:1,
          yearly_panel:[{year:2026,cap_yuan:0}],include_ancillary_cost:false};
        const art = {artifact_id:"a",artifact_kind:"plan",l2_rows:0,l2_preview:[],
          artifact:{key_metrics:m,data_version:"d",parameter_version:"v"}};
        const snapshot = {session:{project_id:"p",session_id:"s"},panels:["plan_compare"],turns:[{turn:1,receipts:[art]}]};
        let saved = [];
        const draw = () => {
          renderPanel(root,"plan_compare", snapshot, {libraries:async(pid, body)=>{
            saved.push([pid,body]); return {library_id:"lib1"};
          }});
          return root.all().find(n=>n.textContent==="保存为项目库版本");
        };
        const save = draw();
        assert.ok(save && !save.disabled);
        await save.events.click();
        assert.deepEqual(saved, [["p",{session_id:"s",artifact_id:"a",expected_data_version:"d",expected_parameter_version:"v"}]]);
        assert.match(root.text(),/已保存 lib1/);
        snapshot.read_only = true;
        assert.equal(draw().disabled,true);
        snapshot.read_only = false;
        m.scheduled_sections = 0;
        assert.equal(draw().disabled,true);
        m.scheduled_sections = 2;
        m.is_counterfactual = true;
        assert.equal(draw().disabled,true);
        assert.ok(root.all().some(n=>n.href?.endsWith("/export.xlsx")));
    """)


def test_memory_scope_and_effective_state_not_inferred_from_approval():
    run_panel(r"""
        import {memoryDescription, memoryGuidance} from "./app/agent_v6/artifact_views.js";
        const grade={kind:"confirmed_field_definition", payload:{field_name:"highway_grade",
          canonical_meaning:"class_1",unit:"grade",score_version:"v1"},scope_summary:{route:"S14",start_m:0,end_m:300},
          planning_application:"下一次规划采用核定等级",status:"confirmed",valid_from_year:2026,valid_until_year:2028};
        assert.match(memoryDescription(grade),/S14.*0–300 米.*一级公路.*2026–2028/);
        assert.equal(memoryGuidance(grade),grade.planning_application);
        const budget={kind:"annual_budget_cap",payload:{budget_yuan:50000000,fiscal_year:2026,horizon_years:5}};
        assert.match(memoryDescription(budget),/2026–2030 年总预算上限 5,000 万元/);
        const limits = {...budget, payload:{...budget.payload, annual_caps_yuan:[10000000,0,null,10000000,10000000]}};
        assert.match(memoryDescription(limits), /2026 年 1,000 万元、2027 年 0 万元、2028 年 受总包约束/);
        budget.payload.horizon_years=1; budget.payload.budget_yuan=0;
        assert.match(memoryDescription(budget),/2026 年资金上限 0 万元/);
        const plain={kind:"engineering_note",status:"confirmed",payload:{note:"全线高速"}};
        assert.match(memoryGuidance(plain),/项目参数与预算/);
        assert.doesNotMatch(memoryGuidance(plain),/已采用/);
    """)
