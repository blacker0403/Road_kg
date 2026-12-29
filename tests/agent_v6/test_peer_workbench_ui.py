"""Exercise the 8788 ES modules locally with the shared in-memory DOM."""
from test_server_v6 import UI, run_panel


def test_turn_artifacts_prefer_producer_without_changing_the_audit_trail():
    run_panel("""
        import { turnArtifacts, matchSpanReceipts } from "./app/agent_v6/artifact_views.js";
        const page = {tool_name:"inspect_artifact", artifact_id:"a", artifact_kind:"plan", panel_id:"plan_compare"};
        const producer = {...page, tool_name:"generate_maintenance_plan", summary:"方案原件"};
        const other = {...producer, artifact_id:"b"};
        const old = {...producer, artifact_id:"old", artifact:{created_turn:1}};
        const receipts = [page, other, {...page}, producer, {...page}, old, {...producer, artifact_id:"bad", ok:false}];
        const original = structuredClone(receipts);
        const turn = {turn:2, receipts};
        assert.deepEqual(turnArtifacts(turn), [producer, other]);
        assert.deepEqual(turnArtifacts({...turn, deliverables:["old"]}), [producer, other, old]);
        assert.deepEqual(receipts, original);
        const spans = receipts.map(({artifact_id, tool_name}) => ({attributes:{artifact_id, tool_name}}));
        assert.deepEqual(matchSpanReceipts(spans, receipts), original);
        renderPanel(root, "plan_compare", {panels:["plan_compare"], turns:[turn]}, {});
        const picker = root.all().filter(n => n.className === "artifact-picker");
        assert.equal(picker.length, 1);
        assert.equal(picker[0].children.length, 2);
        assert.equal(root.all().filter(n => n.tag === "h3" && /^方案 [0-9]/.test(n.textContent)).length, 2);
    """)


# Add the application shell and event targets to the renderer's small DOM.
SHELL = r"""
    const html = JSON.parse(readFileSync(0, "utf8"));
    const elements = new Map([[".shell", new Element("main")]]);
    for (const [, tag, id] of html.matchAll(/<([\w-]+)[^>]*\bid="([^"]+)"/g)) {
      elements.set("#" + id, Object.assign(new Element(tag), {id}));
    }
    const select = id => elements.get(id);
    Object.assign(Element.prototype, {
      prepend(...items) { this.children.unshift(...items); },
      contains() { return false; },
      querySelector: select,
      showModal() { this.open = true; },
      close() { this.open = false; },
    });
    Object.defineProperties(Element.prototype, {
      childElementCount: {get() { return this.children.length; }},
      classList: {get() {
        const classes = new Set((this.className || "").split(" "));
        const sync = () => { this.className = [...classes].join(" "); };
        return {
          contains: key => classes.has(key),
          add: key => { classes.add(key); sync(); },
          remove: key => { classes.delete(key); sync(); },
          toggle: (key, on) => { on ? classes.add(key) : classes.delete(key); sync(); },
        };
      }},
    });
    Object.assign(document, {
      createElement: tag => Object.assign(new Element(tag), {dataset:{}}),
      createElementNS: (namespaceURI, tag) => Object.assign(new Element(tag), {namespaceURI}),
      querySelector: select, addEventListener() {},
      querySelectorAll: keys => keys.split(", ").map(select).filter(Boolean),
    });
    globalThis.window = {matchMedia: () => ({matches:false, addEventListener() {}}), confirm: () => true};
    globalThis.setInterval = () => {};
    const project = {project_id:"road_kg_default", seed_backed:true, has_overlay:false,
      display_name:"高速公路养护项目", years:[2024,2025], unit_count:2, management_version:"m1"};
    const session = {session_id:"s1", project_id:project.project_id, mode:"qwen", title:"养护方案"};
    const snapshot = {session, turns:[], hitl_requests:[], memory:{records:[]}, subagents:[], jobs:[]};
    const prefix = "projects/" + project.project_id;
    const data = {
      "health": {default_mode:"qwen", qwen_ready:true, llm_usage:{used:0, max_calls:null}},
      "projects": {projects:[project], trash:[]},
      ["sessions?project_id=" + project.project_id]: {sessions:[session]},
      "sessions/s1": snapshot,
      [prefix + "/knowledge_profile"]: {readiness:{inspection:true}},
      [prefix + "/forecast_model"]: {...project, data_version:"d1", data_maturity_tier:"L0_seed_frozen"},
    };
    const requests = [];
    globalThis.fetch = async (path, options) => {
      const key = path.slice("/api/v6/".length);
      requests.push([key, options.body && JSON.parse(options.body)]);
      const result = await data[key];
      return {ok:!!result, json:async () => result};
    };
    const flush = () => new Promise(resolve => setImmediate(resolve));
    const start = async () => { await import("./app/agent_v6/app.js"); await flush(); };
    const manage = () => {
      select("#manage-project").events.click();
      return select("#drawer-content").all().find(n => n.className === "action-row").children;
    };
"""


def test_delete_last_project_then_restore_and_train_from_sidebar():
    run_panel(SHELL + """
        select("#research-advanced").open = true;
        await start();
        assert.equal(select("#forecast-model-train").hidden, false);
        const active = manage();
        assert.deepEqual(active.map(n => n.textContent), ["改名", "移入回收站"]);
        const deleted = {...project, deleted_at:"2026-12-27", management_version:"m2", has_overlay:true};
        data[prefix + "/delete"] = deleted;
        data.projects = {projects:[], trash:[deleted]};
        requests.length = 0;
        await active[1].events.click();
        assert.deepEqual(requests, [[prefix + "/delete", {expected_version:"m1"}], ["projects", undefined]]);
        assert.equal(select("#feedback").hidden, true);
        assert.equal(select("#welcome-empty").hidden, false);
        assert.match(html, /id="welcome-empty"[^]*管理项目[^]*回收站[^]*导入新项目/);
        assert.equal(select("#welcome-project").hidden, true);
        assert.equal(select("#knowledge-profile").children.length, 0);
        assert.equal(select("#project-stats").children.length, 0);
        assert.equal(select("#forecast-model-train").hidden, true);
        assert.equal(select("#session-select").children[0].textContent, "暂无会话");
        for (const id of ["#manage-project", "#import-project"]) assert.equal(select(id).disabled, false);
        for (const id of ["#send","#message-input","#new-session","#project-parameters","#project-tables",
                          "#project-materials","#forecast-model-train","#mode-select","#session-select"]) {
          assert.equal(select(id).disabled, true, id);
        }
        const trash = manage();
        assert.deepEqual(trash.map(n => n.textContent), ["恢复"]);
        data[prefix + "/restore"] = {...project, has_overlay:true, management_version:"m3"};
        data.projects = {projects:[data[prefix + "/restore"]], trash:[]};
        data[prefix + "/forecast_model"] = {data_maturity_tier:"L3_multi_year_adaptive", data_version:"d1",
                                            seed_backed:true, has_overlay:true};
        await trash[0].events.click();
        await flush();
        assert.deepEqual(requests[2], [prefix + "/restore", {expected_version:"m2", display_name:project.display_name}]);
        assert.equal(select("#welcome-empty").hidden, true);
        assert.equal(select("#project-badge").textContent, project.display_name);
        assert.equal(select("#send").disabled, false);
        assert.equal(select("#forecast-model-train").hidden, false);
        data[prefix + "/forecast_model/train"] = {cache_hit:false};
        await select("#forecast-model-train").events.click();
        assert.deepEqual(requests.at(-2), [prefix + "/forecast_model/train", {expected_version:"d1"}]);
    """, (UI / "index.html").read_text())


def test_empty_start_keeps_import_and_management_available():
    run_panel(SHELL + """
        data.projects = {projects:[], trash:[]};
        await start();
        await select("#research-advanced").events.toggle();
        select("#message-input").value = "生成方案";
        select("#composer").events.submit({preventDefault() {}});
        assert.equal(select("#welcome-empty").hidden, false);
        assert.equal(select("#import-project").disabled, false);
        assert.equal(select("#manage-project").disabled, false);
        assert.equal(select("#feedback").hidden, true);
        assert.deepEqual(requests.map(([url]) => url), ["health", "projects"]);
    """, (UI / "index.html").read_text())


def test_first_qwen_session_refreshes_project_without_reopening_frozen_history():
    run_panel(SHELL + """
        select("#research-advanced").open = true;
        await start();
        const created = {...session, session_id:"s2", stack_profile:"research_v4"};
        data.sessions = created;
        data["sessions?project_id=" + project.project_id] = {sessions:[session, created]};
        data["sessions/s2"] = {...snapshot, session:created};
        const updated = {...project, has_overlay:true, parameter_version:"p1"};
        data.projects = {projects:[updated], trash:[]};
        data[prefix + "/knowledge_profile"] = {readiness:{inspection:true}, has_overlay:true};
        data[prefix + "/forecast_model"] = {...updated, data_maturity_tier:"L3_multi_year_adaptive",
                                            data_version:"d1"};
        requests.length = 0;
        await select("#new-session").events.click();
        await flush();
        assert.equal(select("#session-select").value, "s2");
        assert.equal(select("#send").disabled, false);
        assert.match(select("#forecast-model-status").textContent, /多年实测/);
        assert.doesNotMatch(select("#forecast-model-status").textContent, /L[0-3]/);
        assert.match(select("#project-stats").text(), /已叠加更新/);
        assert.ok(!requests.some(([url]) => url === "sessions/s1"));
    """, (UI / "index.html").read_text())


def test_first_training_refreshes_project_metadata_and_read_only_history():
    run_panel(SHELL + """
        select("#research-advanced").open = true;
        await start();
        assert.equal(select("#forecast-model-train").hidden, false);
        data[prefix + "/forecast_model/train"] = {cache_hit:false};
        const updated = {...project, has_overlay:true};
        data.projects = {projects:[updated], trash:[]};
        data[prefix + "/knowledge_profile"] = {readiness:{inspection:true}, has_overlay:true};
        data[prefix + "/forecast_model"] = {...updated, data_maturity_tier:"L3_multi_year_adaptive",
                                            data_version:"d1", cached_ready:true};
        data["sessions/s1"] = {...snapshot, read_only:true, read_only_reason:"请新建会话"};
        requests.length = 0;
        await select("#forecast-model-train").events.click();
        await flush();
        assert.deepEqual(requests[0], [prefix + "/forecast_model/train", {expected_version:"d1"}]);
        assert.match(select("#forecast-model-status").textContent, /缓存就绪/);
        assert.match(select("#project-stats").text(), /已叠加更新/);
        assert.equal(select("#history-banner").hidden, false);
        assert.equal(select("#send").disabled, true);
        assert.equal(select("#new-session").disabled, false);
    """, (UI / "index.html").read_text())


def test_late_model_and_knowledge_responses_cannot_repopulate_deleted_project():
    run_panel(SHELL + """
        select("#research-advanced").open = true;
        let finishProfile, finishModel;
        data[prefix + "/knowledge_profile"] = new Promise(resolve => { finishProfile = resolve; });
        data[prefix + "/forecast_model"] = new Promise(resolve => { finishModel = resolve; });
        await start();
        const active = manage();
        const deleted = {...project, deleted_at:"2026-12-27", management_version:"m2", has_overlay:true};
        data[prefix + "/delete"] = deleted;
        data.projects = {projects:[], trash:[deleted]};
        await active[1].events.click();
        finishProfile({readiness:{inspection:true}, has_overlay:true});
        finishModel({data_maturity_tier:"L3_multi_year_adaptive", data_version:"d1"});
        await flush();
        assert.equal(select("#knowledge-profile").children.length, 0);
        assert.equal(select("#forecast-model-train").hidden, true);
        assert.equal(select("#welcome-empty").hidden, false);
        assert.ok(!requests.some(([url]) => url.includes("null")));
    """, (UI / "index.html").read_text())


def test_one_produced_plan_and_three_inspections_render_one_chip_panel_and_plan():
    run_panel(SHELL + """
        const page = {tool_name:"inspect_artifact", artifact_id:"planA", artifact_kind:"plan",
                      panel_id:"plan_compare", summary:"分页"};
        const producer = {...page, tool_name:"generate_maintenance_plan", summary:"完整方案"};
        const receipts = [page, producer, {...page}, {...page}];
        snapshot.turns = [{turn:1, user_text:"养护试排", answer:"试排完成", delivery_status:"complete",
                           panels:["plan_compare"], request_ids:[], receipts}];
        data["sessions/s1/artifacts/planA/template_view?offset=0&limit=15&treated_only=false"] =
          {years:[2026], yearly_panel:[], unit_schedule:[]};
        await start();
        assert.equal(select("#feedback").hidden, true);
        const chips = select("#feed").all().filter(n => n.className === "artifact-chip");
        assert.equal(chips.length, 1);
        assert.match(chips[0].title, /完整方案/);
        assert.equal(select("#panel-count").textContent, "1");
        const nodes = select("#workspace-body").all();
        assert.equal(nodes.filter(n => n.className === "artifact-picker").length, 0);
        assert.equal(nodes.filter(n => n.textContent === "方案概览").length, 1);
        assert.equal(requests.filter(([url]) => url.includes("/template_view?")).length, 1);
        assert.equal(receipts.length, 4);
    """, (UI / "index.html").read_text())
