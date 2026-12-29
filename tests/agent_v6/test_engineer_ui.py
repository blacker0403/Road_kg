"""Exercise the real ES modules in the same DOM harness as the workbench tests."""
from tests.agent_v6.test_server_v6 import run_panel


def test_usable_plan_and_distinct_budget_chips_outrank_empty_previews():
    run_panel(r"""
        import {preferredPlan, artifactTitle} from "./app/agent_v6/artifact_views.js";
        const make=(id, cnt, extra={})=>({artifact_id:id, artifact_kind:"plan",ok:true,metrics:{
            origin:2025,horizon_years:5,scheduled_sections:cnt,total_budget_yuan:50000000,spend_yuan:1123400,
            annual_caps_yuan:Array(5).fill(10000000),...extra}});
        const zero=make("a",0), old=make("b",9), recent=make("c",4), failed=make("d",0);
        assert.equal(preferredPlan([zero,old,recent,failed]),"c");
        assert.equal(preferredPlan([old,make("e",8,{is_counterfactual:true}),failed]),"b");
        assert.equal(preferredPlan([zero,failed]),"d");
        assert.match(artifactTitle(recent),/2026.*2030.*5,?000.*4.*段/);
        assert.match(artifactTitle(zero),/0.*段/);
        assert.match(artifactTitle(make("a",12,{horizon_years:1})),/2026.*年度/);
    """)


def test_annual_board_separates_bands_cost_and_review_and_clearly_marks_samples():
    run_panel(r"""
        const yearly_panel = [{year:2026, mean_pqi_exact:94.999624,mean_pqi:95,good_rate_pct:96.4,
          excellent_rate_pct:80.7,coverage_pct:90, kpi_status:"fail", target_mean_pqi:95}];
        const row = {route_id:"S14", route_name:"东段", length_m:117, width_m:3.75, area_m2:438.75,
          scheduled_year:2026, construction_section_id:"2026-0011", yearly:[], distress_summary:"横向裂缝",
          structure_status:"厚度资料待补", verification_note:"需核验基层", setup_yuan:35000,
          price_basis:"预排", baseline_rdi:90.3, baseline_sri:74.1, nominal_yuan:56000};
        const m={decision_version:"v4_1",policy_mode:"target_inversion",yearly_panel, origin:2025,horizon_years:1,
            scheduled_units:201,scheduled_sections:55,total_segments:247,spend_yuan:56000,present_value_yuan:53846.15,
            discount_rate:.04, project_managed_km:14,scoped_lane_km:24.7,evaluated_km:20.4,
            funding_status:"infeasible",funding_constraints:[{year:2026, measure:"mean", target:95,
              group:"高速公路",attainable:94.999624,gap:.000376,ceiling_exact:true}]};
        const art={artifact_kind:"plan",artifact_id:"a",metrics:m,l2_preview:[row],l2_rows:247};
        renderPanel(root, "plan_compare",{panels:["plan_compare"],turns:[{turn:1,receipts:[art]}]}, {});
        for(const label of ["优良路率","优等路率","96.4","80.7","94.999624","可达上限","连续施工段","438.75",
          "横向裂缝","厚度资料待补","需核验基层","名义支出","折现现值","全项目","评定单元","仅显示本地预览",
          "35,000","2026-0011","东段","74.1"]) assert.ok(root.text().includes(label),label);
        assert.ok(!root.text().includes("优良 / 优等"));
    """)


def test_comparison_shows_actual_adjacent_gain_with_translated_fields():
    run_panel(r"""
        const plan = (id,cap,amt,km,pqi) => ({artifact_kind:"plan",artifact_id:id,ok:true,
          metrics:{decision_version:"v4_1",policy_mode:"unified_milp",origin:2025,horizon_years:1,
            total_budget_yuan:cap,annual_caps_yuan:[cap],spend_yuan:amt,scheduled_sections:4,
            total_treated_km:km,safety_review_units:13,yearly_panel:[{year:2026,
            good_rate_pct:98.3,mean_pqi_exact:pqi,coverage_pct:95}]}});
        const compare = {artifact_id:"cmp",artifact_kind:"comparison",ok:true,
            l2_preview:["b","c"].map(id=>({baseline:"a",alternative:id,parameter:"budget_yuan",
            delta:{mip_gap:0,unfunded_units:1,spend_yuan:1,secret_field:777},sensitivity:{},
            changed_constraints:["budget_yuan"]}))};
        const receipts=[plan("a",300,290,1,94),plan("b",500,460,3.1,95.212345),
          plan("c",1000,980,4.2,95.343456),compare];
        renderPanel(root,"plan_compare",{panels:["plan_compare"],turns:[{turn:1,receipts}]},{});
        const text=root.text();
        for(const label of ["相邻档", "0.131111", "安全复核单元", "末年优良路率", "未排需求单元"])
          assert.ok(text.includes(label),label);
        assert.doesNotMatch(text,/budget_yuan|unfunded_units|\bmip_gap\b|secret_field/);
    """)
