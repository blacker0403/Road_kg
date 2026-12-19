"""Tables, codes and identities below are synthetic."""
from hashlib import sha256

import pandas as pd
import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_v5.data_onboarding import propose_schema_mapping
from pavement_knowledge.agent_v5.orchestration_v5_4.privacy import screen
from pavement_knowledge.agent_v5.orchestration_v5_4.sql_artifact import (
    ArtifactStore, TableQuery, query_project_table, attach_source, standard_query, ingest_attached,
)
from pavement_knowledge.agent_v5.orchestration_v5_4.tool_adapter import ToolAdapter, resolve_scope
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v5.capability_gate import CAPABILITIES
from pavement_knowledge.agent_v5.agentic_v5_3 import CAPABILITIES as PLANNING


@pytest.mark.parametrize("text", [
    "桩号 K12+345 至 K19+900；PCI/RQI 比值和元/㎡，依据 JTG/T 示例如何核查？",
    "工程编号：SYN-2030-X，按 km/h、元/m² 和 90:10 统计。",
    "请逐条说明为什么检测里程和去重里程可能不同。" * 50,
])
def test_safe_engineering_text_and_registered_alias(text):
    decision = screen(text+"演示线甲", {"演示线甲": "路线甲"})
    assert decision.allowed and "演示线甲" not in decision.text and "路线甲" in decision.text


@pytest.mark.parametrize("text,reason", [
    ("Authorization: Bearer synthetic-credential-12345", "credential"),
    ("api_key = deliberately_fake_value", "credential"),
    ("联系人手机 13800000000", "pii"), ("demo@example.invalid", "pii"),
    ("路线,PCI\n合成甲,81\n合成乙,87", "table"),
    ("方向\t里程\n东\t100", "table"),
    ("规范原文：第七条 " + "文本仅为合成占位条文，应核查适用范围。"*24, "normative_excerpt"),
])
def test_block_specific_egress(text, reason):
    result = screen(text)
    assert not result.allowed and result.text == "" and result.reason == reason


def sample(root):
    rows = [("合成甲", "东", "左", 0, 120, 90, "演示北"),
            ("合成甲", "东", "右", 60, 200, 0, "演示北"),
            ("合成甲", "西", "左", 0, 200, 70, "演示南"),
            ("合成乙", "西", None, 50, 90, None, "演示南"),
            ("合成乙", "西", "左", 90, 130, 65, "演示南")]
    frame = pd.DataFrame(rows, columns=["路线编码", "方向", "车道", "起点桩号", "终点桩号", "PCI", "政区名称"])
    frame["单元编号"] = [f"demo-{i}" for i in range(len(frame))]
    frame["检测年份"] = 2018
    future = frame.iloc[[0]].copy()
    future["检测年份"], future["PCI"] = 2029, 21
    source = root/"invented.csv"
    pd.concat([frame, future]).to_csv(source, index=False)
    proposal = propose_schema_mapping(source)
    mapping = {k:v for k,v in proposal.mapping.items() if v}
    mapping["政区名称"] = "region_name"
    manager = WorkspaceManager(root/"projects")
    store = ArtifactStore(root/"v54")
    meta = ingest_attached(manager,store,"synthetic",source,mapping)
    return manager, manager.get_project(meta.project_id), store, source


def test_two_views_spatial_union_nulls_and_exact_locators(tmp_path):
    manager, meta, store, source = sample(tmp_path)
    old = sha256(source.read_bytes()).hexdigest()
    raw = standard_query(2018, ["route_id","direction_code"], source="raw_attached_rows")
    result = query_project_table(manager, meta, raw, store)
    assert result["total_groups"] == 3 and result["record_count"] == 5 and result["pci_missing_count"] == 1
    assert result["metric_definition"]["null_policy"] and "lane_km" in result["metric_definition"]
    table = store.read(result["artifact_id"])
    east = next(r for r in table["rows"] if r["direction_code"] == "东")
    assert (east["record_count"],east["record_length_m"],east["unique_length_m"],east["lane_km"]) == (2,260,200,.26)
    assert east["pci_len_wmean"] == pytest.approx(90*120/260)
    assert any("!R5" in loc for row in table["rows"] for loc in row["source_locators"])
    assert all("source_locators" not in row for row in result["preview"])
    normalized = standard_query(2018, ["route_id","direction_code"])
    clean = query_project_table(manager, meta, normalized, store)
    assert clean["record_count"] == 4 and clean["pci_missing_count"] == 0
    assert old == sha256(source.read_bytes()).hexdigest() == meta.source_sha256
    assert clean["artifact_id"] != result["artifact_id"]
    assert b"record_length_m" in store.download(result["artifact_id"], "csv")
    file = store.root / result["artifact_id"] / "table.json"
    file.chmod(0o600)
    file.write_bytes(b"{}")
    with pytest.raises(ValueError, match="SHA"):
        store.read(result["artifact_id"])
    with pytest.raises(ValueError):
        store.read("../../invented")


@pytest.mark.parametrize("change", [
    {"source_view":"read_csv('/secret')"}, {"group_by":["route_id;drop table x"]},
    {"filters":[{"field":"1=1", "op":"eq", "value":1}]},
    {"metrics":[{"op":"sum_length_m", "alias":"x); --"}]},
    {"metrics":[{"op":"count_rows","alias":"route_id"}]}, {"limit":True}, {"sql":"select 1"},
])
def test_dsl_injection_and_bad_types_rejected(change):
    with pytest.raises(ValidationError):
        TableQuery.model_validate(standard_query(2018,["route_id"]).model_dump() | change)


def test_filter_values_are_bound_and_preview_limit_is_not_aggregate_limit(tmp_path):
    mgr, meta, store, _ = sample(tmp_path)
    q = standard_query(2018, ["route_id", "direction_code"]).model_dump()
    q.update(limit=1, filters=[dict(field="route_id", op="in", value=["合成甲", "z' OR 1=1 --"])])
    result = query_project_table(mgr, meta, TableQuery.model_validate(q), store)
    assert result["total_groups"] == 2 and len(result["preview"]) == 1
    assert len(store.read(result["artifact_id"])["rows"]) == 2


def test_artifact_rejects_changed_source(tmp_path):
    _, meta, store, source = sample(tmp_path)
    source.write_bytes(b"unrelated")
    with pytest.raises(ValueError):
        attach_source(store, meta, source)


def test_dictionary_scope_and_registry_lazy_discovery(tmp_path):
    manager, meta, store, _ = sample(tmp_path)
    adapter = ToolAdapter(manager, store)
    assert set(CAPABILITIES) <= adapter.names
    assert set(PLANNING).isdisjoint(t["function"]["name"] for t in adapter.core_tools())
    assert len(adapter.discover("planning")["tools"]) == 14
    assert len(adapter.discover("planning")["skills"]) == 6
    for q in ("按每条路线和方向汇总", "逐条列出"):
        scope = resolve_scope(q, manager, meta)
        assert scope["scope_mode"] == "group_by" and not scope["filters"]
    assert resolve_scope("仅查合成甲",manager,meta)["filters"]["route_id"] == "合成甲"
    for name in adapter.names:
        description = adapter.definition(name)["function"]["description"]
        assert "R001" not in description and "示例" in description and "耗时" in description


def test_assessment_normalization_short_history_and_distinct_errors(tmp_path):
    manager, meta, store, _ = sample(tmp_path)
    adapter = ToolAdapter(manager, store)
    args = dict(as_of_year=2018, direction_code="东", region="演示北")
    out = adapter.execute("query_engineering_facts", args, meta)
    assert out["ok"] and out["effective_params"]["assessment"] and out["result"]["unit_count"] == 2
    assert "assessment" in out["normalized_fields"] and "assessment" not in args
    for name in ("predict_pavement_performance", "compute_smaa_ranking"):
        v = adapter.execute(name, {"as_of_year":2018}, meta)
        assert v["ok"] and v["result"]["forecast_status"] == "unavailable_insufficient_history"
        assert v["result"]["delivery_level"] == "L1_current_condition_only"
        assert v["result"]["rankings"][0]["pci_standard_t"] == 0
        assert all(r["as_of_year"] == 2018 for r in v["result"]["rankings"])
    a = adapter.execute("query_engineering_facts", {"limit":"many"}, meta)
    b = adapter.execute("query_engineering_facts", {"projects_root":"/tmp"}, meta)
    assert not a["ok"] and not b["ok"] and a["error"]["field_path"] == "limit"
    assert a["error"]["expected_hint"] != b["error"]["expected_hint"]



def test_missing_columns_are_actionable_and_writing_solver_is_not_autonomous(tmp_path):
    manager, meta, store, _ = sample(tmp_path)
    adapter = ToolAdapter(manager,store)
    masked = meta.model_copy(update={"columns":[col for col in meta.columns if col!="region_name"]})
    miss = adapter.execute("query_engineering_facts",{"region":"演示北"},masked)
    assert not miss["ok"] and miss["error"]["field_path"]=="region"
    assert "route_id" in miss["error"]["available_columns"] and "region_name" not in miss["error"]["available_columns"]
    write = adapter.execute("solve_sectional_portfolio",{"budget_yuan":1000},meta)
    assert not write["ok"] and write["error"]["stage"]=="permission"
    assert not manager.plans_dir(meta.project_id).exists()


def test_stale_project_bound_to_tool_and_no_hidden_inner_failure(tmp_path,monkeypatch):
    manager, meta, store, _ = sample(tmp_path)
    adapter = ToolAdapter(manager,store)
    expired = meta.model_copy(update={"parameter_version":"stale"})
    response = adapter.execute("predict_pavement_performance",{"as_of_year":2018},expired)
    assert not response["ok"] and response["error"]["stage"]=="version_conflict"
    original = adapter.registry.execute
    def nested(name,args):
        receipt = original(name,args)
        return receipt.model_copy(update={"result":{"result":{"status":"timeout"},"ok":True}})
    monkeypatch.setattr(adapter.registry,"execute",nested)
    r = adapter.execute("query_engineering_facts",{"as_of_year":2018,"assessment":True},meta)
    assert not r["ok"] and r["error"]["code"]=="timeout"


def test_metric_alias_cannot_relabel_length_as_a_count():
    q = standard_query(2018,["route_id"]).model_dump()
    with pytest.raises(ValidationError):
        TableQuery.model_validate(q | {"metrics":[{"op":"count_rows","alias":"unique_length_m"}]})


def test_strict_tools_are_closed_but_can_discover_unrestricted_local_contracts(tmp_path):
    manager, _, store, _ = sample(tmp_path)
    adapter = ToolAdapter(manager,store)
    def walk(value):
        if isinstance(value,dict):
            if value.get("type")=="object":
                assert value.get("additionalProperties") is False
            assert not set(value)&{"$defs","$ref","oneOf","unevaluatedProperties"}
            for nested in value.values():
                walk(nested)
        elif isinstance(value,list):
            for nested in value:
                walk(nested)
    for name in adapter.names:
        definition = adapter.definition(name)["function"]
        if definition.get("strict"):
            walk(definition["parameters"])


def test_only_true_group_filters_and_longest_registered_alias(tmp_path):
    manager,meta,_,_=sample(tmp_path)
    assert resolve_scope("按方向分别列出",manager,meta)["scope_mode"]=="group_by"
    assert resolve_scope("仅查不存在的线路",manager,meta)["scope_mode"]=="ambiguous"
    assert resolve_scope("列出合成甲的东向数据",manager,meta)["filters"]=={"route_id":"合成甲","direction_code":"东"}
    assert resolve_scope("统计东西方向",manager,meta)["scope_mode"]=="ambiguous"


def test_table_verification_rejects_wrong_weight_and_zero_as_missing(tmp_path,monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_4 import sql_artifact as sql
    manager,meta,store,_=sample(tmp_path)
    original=sql._expression
    def wrong(metric):
        if metric.alias=="pci_len_wmean":
            return 'AVG(NULLIF(pci_standard_t,0)) AS "pci_len_wmean"'
        return original(metric)
    monkeypatch.setattr(sql,"_expression",wrong)
    with pytest.raises(ValueError,match="metric"):
        query_project_table(manager,meta,standard_query(2018,["route_id","direction_code"]),store)



def test_raw_only_all_missing_and_recorded_zero_are_distinguishable(tmp_path):
    manager=WorkspaceManager(tmp_path/"projects")
    store=ArtifactStore(tmp_path/"artifacts")
    file=tmp_path/"raw-only.csv"
    rows=[dict(路线编码="样例北",检测年份=2031,单元编号=f"item-{i}",起点桩号=100*i,终点桩号=100*(i+1),
               方向="向甲",PCI=v) for i,v in enumerate(["未检测",None,"—"])]
    pd.DataFrame(rows).to_csv(file,index=False)
    meta=ingest_attached(manager,store,"raw-only",file,propose_schema_mapping(file))
    assert meta.unit_count==0 and meta.completeness_tier=="empty"
    raw=query_project_table(manager,meta,standard_query(2031,["route_id"],source="raw_attached_rows"),store)
    assert raw["record_count"]==raw["pci_missing_count"]==3
    assert raw["preview"][0]["record_length_m"]==300 and raw["preview"][0]["pci_len_wmean"] is None
    assert raw["preview"][0]["lane_km"] is None
    assert raw["pci_observation_counts"]=={"uninspected":1,"blank":1,"missing_marker":1}
    clean=query_project_table(manager,meta,standard_query(2031,["route_id"]),store)
    assert clean["record_count"]==0 and clean["preview"]==[]


def test_raw_retains_route_and_year_absent_from_standard_view(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_4.privacy import project_aliases
    manager=WorkspaceManager(tmp_path/"projects")
    store=ArtifactStore(tmp_path/"artifacts")
    file=tmp_path/"last-missing.csv"
    pd.DataFrame([dict(路线编码="模拟甲",检测年份=2030,单元编号="obs-a",起点桩号=0,终点桩号=400,PCI=0),
                  dict(路线编码="模拟乙",检测年份=2031,单元编号="obs-b",起点桩号=0,终点桩号=500,PCI=None)]
                 ).to_csv(file,index=False)
    meta=ingest_attached(manager,store,"raw-only-year",file,propose_schema_mapping(file))
    text="仅查模拟乙单元 obs-b 的原表里程"
    assert resolve_scope(text,manager,meta)["filters"]=={"route_id":"模拟乙","segment_id":"obs-b"}
    masks=project_aliases(manager,meta,text)
    assert "模拟乙" not in screen(text,masks).text and "obs-b" not in screen(text,masks).text
    assert meta.years==[2030] and meta.history_coverage["raw_attached"]["years"]==[2030,2031]
    recorded=query_project_table(manager,meta,standard_query(2030,["route_id"],source="raw_attached_rows"),store)
    assert recorded["pci_observation_counts"]=={"measured":1} and recorded["preview"][0]["pci_len_wmean"]==0


def test_multisheet_locator_csv_guard_and_empty_filter(tmp_path):
    manager=WorkspaceManager(tmp_path/"projects")
    store=ArtifactStore(tmp_path/"artifacts")
    file=tmp_path/"synthetic.xlsx"
    with pd.ExcelWriter(file,engine="openpyxl") as writer:
        for i,name in enumerate(["面板甲","面板乙"]):
            pd.DataFrame([dict(路线编码="示例一路",单元编号=f"row-{i}",起点桩号=50*i,终点桩号=120+50*i,
                              方向="同向",车道="普通",PCI=None if i else 83)]).to_excel(writer,sheet_name=name,index=False)
    sheets=[dict(sheet_name=name,as_of_year=2031,mapping=propose_schema_mapping(file,name).mapping)
            for name in ["面板甲","面板乙"]]
    meta=ingest_attached(manager,store,"sheets",file,{},sheets=sheets)
    result=query_project_table(manager,meta,standard_query(2031,[],source="raw_attached_rows"),store)
    group=store.read(result["artifact_id"])["rows"][0]
    assert group["record_count"]==2 and group["unique_length_m"]==170
    assert group["lane_km"]==pytest.approx(.17) and group["pci_missing_count"]==1
    assert all(any(name in loc for loc in group["source_locators"]) for name in ("面板甲","面板乙"))
    assert {m["sheet"] for m in store.read(result["artifact_id"])["metadata"]["source_bindings"]}=={"面板甲","面板乙"}
    empty=standard_query(2031,[],source="raw_attached_rows",filters=[dict(field="start_m",op="gt",value=900)])
    assert query_project_table(manager,meta,empty,store)["record_count"]==0
    h=store.put([{"source":"=SYNTHETIC_TEXT()"}],meta=meta)
    assert "'=SYNTHETIC_TEXT()" in store.download(h.artifact_id,"csv").decode("utf-8-sig")



def test_false_verbatim_anchor_and_failed_solver_cannot_appear_successful(tmp_path,monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_4.tool_adapter import inner_failure
    manager,meta,store,_=sample(tmp_path)
    adapter=ToolAdapter(manager,store)
    receipt=adapter.registry.execute("query_engineering_facts",dict(project_id=meta.project_id,assessment=True,
                                                                      as_of_year=2018))
    monkeypatch.setattr(adapter.registry,"execute",lambda *args: receipt.model_copy(update={
        "tool_name":"search_domain_knowledge","result":{"cards":[{"source_locator":"not-a-source",
        "anchor_verified":True,"text":"示例中的无效锚点"}]}}))
    output=adapter.execute("search_domain_knowledge",{"query":"合成核查"},meta)
    assert not output["ok"] and output["error"]["stage"]=="verification"
    assert inner_failure({"ok":True,"payload":{"solver_status":"solver_failed"}})=="solver_failed"
    assert inner_failure({"ok":True,"operation":{"op_status":"failed"}})=="failed"
    for name in ["preview_maintenance_library","adapt_maintenance_program"]:
        rejected=adapter.execute(name,{},meta)
        assert not rejected["ok"] and rejected["error"]["stage"]=="permission"


def test_filtered_short_history_ranking_retains_l1_direction_and_segment(tmp_path):
    manager,meta,store,_=sample(tmp_path)
    adapter=ToolAdapter(manager,store)
    result=adapter.execute("compute_smaa_ranking",{"as_of_year":2018,"region":"演示北","direction_code":"东",
                                                   "segment_ids":["demo-1"]},meta)
    assert result["ok"],result
    assert result["result"]["unit_count"]==1
    assert result["result"]["rankings"][0]["pci_standard_t"]==0
    assert result["result"]["history_years"]==[2018]


def test_unpublished_import_cannot_shadow_an_existing_project_or_select_repository_state(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_4.preflight import isolated
    from pavement_knowledge.agent_v5.config_v5 import DB_ROOT
    mgr,meta,store,path=sample(tmp_path)
    with pytest.raises(ValueError):
        ingest_attached(mgr,store,meta.project_id,path,propose_schema_mapping(path))
    with pytest.raises(ValueError):
        isolated(DB_ROOT/"prohibited-test-path")
    with pytest.raises(ValueError):
        isolated(tmp_path/"databases"/"agent_v5"/"checkpoints_v5.sqlite3")



def test_temporal_validation_checks_source_and_observation_years_but_allows_target_years(tmp_path,monkeypatch):
    manager,meta,store,_=sample(tmp_path)
    adapter=ToolAdapter(manager,store)
    name="query_engineering_facts"
    receipt=adapter.registry.execute(name,dict(project_id=meta.project_id,as_of_year=2018))
    for layer,year_field in (("historical_metrics","evaluation_year"),("traffic","traffic_year"),
                             ("maintenance_records","reported_year"),("maintenance_records","source_eval_year")):
        for year in (2018,2029):
            data={layer:[{year_field:year,"target_year":2035}]}
            monkeypatch.setattr(adapter.registry,"execute",lambda *_,data=data: receipt.model_copy(update={"result":data}))
            out=adapter.execute(name,{"as_of_year":2018},meta)
            assert out["ok"] == (year==2018)
            if year>2018:
                assert out["error"]["code"]=="future_leakage"


def test_history_receipt_does_not_publish_future_coverage_as_contemporaneous(tmp_path):
    manager,meta,store,_=sample(tmp_path)
    adapter=ToolAdapter(manager,store)
    for option in ("assessment","readiness"):
        out=adapter.execute("query_engineering_facts",{"as_of_year":2018,option:True},meta)
        assert out["ok"] and out["result"]["available_years"]==[2018]


@pytest.mark.parametrize("secret", [
    "我的api_key=synthetic_private_value", "注意：token：synthetic_private_value",
    "示意文字后接sk-abcde1234567abcde", "联系人：138 0000 0000",
    "姓名,联系方式\n合成甲,未公开\n合成乙,未提供",
])
def test_chinese_adjacent_secrets_and_text_only_rows_are_screened(secret):
    assert not screen(secret).allowed


def test_mounted_direction_uses_read_only_stats_and_exact_single_unit_mapping(tmp_path,monkeypatch):
    """Exercise the mounted contract using a separate, fully invented in-memory-sized network."""
    import duckdb
    from pavement_knowledge.agent_v5 import ROAD
    from pavement_knowledge.agent_v5.schemas import ProjectMetadata
    from pavement_knowledge.agent_v5.orchestration_v5_4 import privacy, sql_artifact

    db_path = tmp_path/"fixture.duckdb"
    with duckdb.connect(str(db_path)) as db:
        db.execute("CREATE TABLE routes AS SELECT 'fake-alpha' AS route_id, 'fake-code' AS route_code, '演示环线' AS raw_route_name")
        db.execute("""CREATE TABLE inspections AS
            SELECT key AS inspection_id, 'fake-alpha' AS route_id, dir AS direction_code, 'A' AS lane_code,
                   0 AS start_stake_m, 100 AS end_stake_m, 100 AS segment_length_m, 2030 AS evaluation_year,
                   80 AS pci_standard, 'fake-sheet' || key AS source_locator, 'asphalt' AS pavement_type,
                   'synthetic' AS pci_domain,
                   82 AS pqi, 80 AS rqi, 81 AS rdi, 84 AS sri, 86 AS mqi
            FROM (VALUES ('x','上行'),('y','下行')) AS source(key,dir)""")
        db.execute("""CREATE TABLE segment_inspection_mapping AS
            SELECT * FROM (VALUES ('x','demo-unit','exact_lane_interval'),('x','neighbour','partial_overlap'),
                                  ('y','demo-other','exact_lane_interval')) AS m(inspection_id,segment_id,match_method)""")
    original = sha256(db_path.read_bytes()).hexdigest()
    for mod in (privacy,sql_artifact):
        monkeypatch.setattr(mod,"mounted_database",lambda:db_path)
    meta = ProjectMetadata(project_id=ROAD,data_source="read_only_mount",data_version="demo-only",
                           completeness_tier="no_fwd",route_ids=["fake-alpha"],years=[2030],unit_count=2)
    manager=WorkspaceManager(tmp_path/"projects")
    store=ArtifactStore(tmp_path/"results")
    adapter=ToolAdapter(manager,store)
    monkeypatch.setattr(manager,"get_project",lambda _:meta)
    monkeypatch.setattr(adapter.gate.manager,"get_project",lambda _:meta)
    monkeypatch.setattr(privacy,"_segments",lambda *_:("demo-unit","demo-other"))
    assert resolve_scope("核对演示环线上行",manager,meta)["filters"]=={"direction_code":"上行","route_id":"fake-alpha"}
    answer=adapter.execute("query_engineering_facts",{"direction_code":"上行"},meta)
    assert answer["ok"] and answer["result"]["record_count"]==1 and answer["effective_params"]["assessment"]
    assert store.read(answer["result"]["artifact_id"])["rows"][0]["direction_code"]=="上行"
    missing=adapter.execute("query_engineering_facts",{"region":"示例片区"},meta)
    assert not missing["ok"] and missing["error"]["code"]=="missing_column"
    assert "direction_code" in missing["error"]["available_columns"]
    by_unit=query_project_table(manager,meta,standard_query(2030,["segment_id"]),store)
    assert {r["segment_id"] for r in by_unit["preview"]} == {"demo-unit","demo-other"}
    assert by_unit["record_count"]==2 and sha256(db_path.read_bytes()).hexdigest()==original


def test_mixed_pci_domains_keep_lengths_and_only_report_separate_means(tmp_path):
    manager,store=WorkspaceManager(tmp_path/"p"),ArtifactStore(tmp_path/"a")
    source=tmp_path/"two-surfaces.csv"
    pd.DataFrame([dict(路线编码="混合试验线",单元编号=f"surface-{i}",路面类型=surface,检测年份=2034,
                       起点桩号=i*100,终点桩号=(i+1)*100,PCI=score)
                  for i,(surface,score) in enumerate([("沥青",80),("水泥",60)])]).to_csv(source,index=False)
    meta=ingest_attached(manager,store,"mixed",source,propose_schema_mapping(source))
    combined=query_project_table(manager,meta,standard_query(2034,["route_id"]),store)
    row=combined["preview"][0]
    assert row["record_length_m"]==200 and row["pci_len_wmean"] is None
    assert combined["mixed_pci_groups"]==1 and combined["metric_definition"]["pci_basis"]
    separated=query_project_table(manager,meta,standard_query(2034,["route_id","pavement_type"]),store)
    assert {r["pci_len_wmean"] for r in separated["preview"]}=={60,80}
    assert not separated["mixed_pci_groups"]


def test_assumption_and_knowledge_kind_are_independent_and_never_upgrade_bad_labels(tmp_path,monkeypatch):
    manager,meta,store,_=sample(tmp_path)
    adapter=ToolAdapter(manager,store)
    base=adapter.registry.execute("query_engineering_facts",dict(project_id=meta.project_id,assessment=True))
    for name,kind,wrong in (
            ("predict_pavement_performance","model_prediction","observed"),
            ("analyze_treatment_lcca","reference_price","settlement")):
        def execute(_,params):
            return base.model_copy(update={"tool_name":name,"result":values,"params":params,"is_counterfactual":counter})
        monkeypatch.setattr(adapter.registry,"execute",execute)
        for counter in (False,True):
            values={"knowledge_kind":kind}
            out=adapter.execute(name,{},meta)
            assert out["ok"] and out["result"]["knowledge_kind"]==kind
            assert out["result"]["label"]==("counterfactual" if counter else kind)
            assert out["result"]["adoptable"] is False
            values["label"]=wrong
            rejected=adapter.execute(name,{},meta)
            assert not rejected["ok"] and rejected["error"]["stage"]=="verification"
        counter=False
        values={"is_counterfactual":True}
        rejected=adapter.execute(name,{},meta)
        assert not rejected["ok"] and rejected["error"]["stage"]=="verification"


def test_effective_params_include_actual_registry_defaults_without_overwriting_input(tmp_path):
    manager,meta,store,_=sample(tmp_path)
    args={"direction_code":"东","as_of_year":2018}
    out=ToolAdapter(manager,store).execute("query_engineering_facts",args,meta)
    assert out["ok"] and out["effective_params"]["limit"]>0
    assert {"limit","assessment"}<=set(out["normalized_fields"])
    assert "project_id" not in out["effective_params"] and "assessment" not in args


@pytest.mark.parametrize("nested", [
    {"history_support":{"observed_years":[2028,2031]}},
    {"training":{"trained_through":2031}},
    {"forecast":[{"target_year":2036,"traffic_year":2031}]},
    {"annual_observations":[{"as_of_year":2031}]},
])
def test_forecast_cannot_hide_future_observations_in_nested_evidence(tmp_path,monkeypatch,nested):
    manager,meta,store,_=sample(tmp_path)
    adapter=ToolAdapter(manager,store)
    receipt=adapter.registry.execute("query_engineering_facts",{"project_id":meta.project_id,"assessment":True})
    def execute(name,params):
        return receipt.model_copy(update={"tool_name":name,"params":params,
                   "result":{"knowledge_kind":"model_prediction","target_year":2036,"as_of_year":2029,**nested}})
    monkeypatch.setattr(adapter.registry,"execute",execute)
    result=adapter.execute("predict_pavement_performance",{"as_of_year":2029},meta)
    assert not result["ok"] and result["error"]["code"]=="future_leakage"


def test_missing_aggregate_column_identifies_exact_requested_slot_and_allowed_columns(tmp_path):
    manager,meta,store,_=sample(tmp_path)
    adapter=ToolAdapter(manager,store)
    q=standard_query(2018,["route_id"]).model_dump()
    q["metrics"].append({"op":"mean","field":"sri_t","alias":"mean_sri"})
    out=adapter.execute("query_project_table",q,meta)
    error=out["error"]
    assert not out["ok"] and error["code"]=="missing_column"
    assert error["field_path"]=="metrics.7.field" and "sri_t" not in error["available_columns"]
    assert "pci_standard_t" in error["available_columns"]


def test_explicit_unknown_route_is_not_satisfied_by_an_unrelated_direction_hit(tmp_path):
    manager,meta,_,_=sample(tmp_path)
    case=resolve_scope("指定路线为未登记线，查东向的统计",manager,meta)
    assert case["scope_mode"]=="ambiguous"


def test_all_aci_examples_validate_and_omit_bound_fields(tmp_path):
    import json
    manager, _, store, _ = sample(tmp_path)
    adapter = ToolAdapter(manager, store)
    for name in sorted(adapter.names | {"load_skill"}):
        fn = adapter.definition(name)["function"]
        assert all(word in fn["description"] for word in ("时机", "边界", "参数", "返回", "耗时", "示例"))
        example = json.loads(fn["description"].split("合成示例 ")[1])
        schema = fn["parameters"]
        assert set(schema["required"]) <= example.keys() <= schema["properties"].keys()
        adapter.model(name).model_validate(example)


def test_public_binding_echo_shows_resolved_defaults_and_withholds_raw_filters():
    from pavement_knowledge.agent_v5.orchestration_v5_4.tool_adapter import public_binding
    observed = public_binding(dict(effective_params={"as_of_year": 2030, "route_id": "合成甲", "readiness": True,
                                   "filters": [{"value": "合成乙"}]}, normalized_fields=["as_of_year"]))
    assert observed["effective_params"] == {"as_of_year": 2030, "readiness": True}
    assert observed["normalized_fields"] == ["as_of_year"]
    assert observed["withheld_fields"] == ["filters", "route_id"] and "合成" not in str(observed)


def test_only_verified_copies_are_parsed_and_original_edits_abort_publication(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_4 import sql_artifact as sql
    manager, meta, store, source = sample(tmp_path)
    original_read = sql.onboarding._read
    snapshots = []

    def edited_during_parse(path, *a, **kw):
        assert path != source and not path.samefile(source)
        assert path.stat().st_mode & 0o222 == 0 and path.name == source.name
        snapshots.append(path.read_bytes())
        source.write_bytes(source.read_bytes() + b"\n")
        return original_read(path, *a, **kw)

    monkeypatch.setattr(sql.onboarding, "_read", edited_during_parse)
    with pytest.raises(ValueError, match="原件"):
        ingest_attached(manager, store, "second", source, meta.mapping)
    assert snapshots and not manager.project_dir("second").exists()
    assert sha256(store.source_path(meta).read_bytes()).hexdigest() == meta.source_sha256


def test_sql_and_bindings_are_recoverable_locally_and_definitions_follow_requested_metrics(tmp_path):
    manager, meta, store, _ = sample(tmp_path)
    q = dict(source_view="raw_attached_rows", as_of_year=2018, group_by=["direction_code"],
             filters=[dict(field="route_id", op="eq", value="合成甲")],
             metrics=[dict(alias="my_average", op="mean", field="pci_standard_t")], limit=1)
    result = query_project_table(manager, meta, q, store)
    assert "算术平均值" in result["metric_definition"]["my_average"]
    assert "lane_km" not in result["metric_definition"] and "execution" not in result
    assert result["preview_truncated"] and result["preview_count"] == 1 < result["total_groups"]
    saved = store.read(result["artifact_id"])["metadata"]["execution"]
    assert "合成甲" not in saved["sql"] and saved["parameters"] == [2018, "合成甲"]
    assert saved["sql"].count("?") == 2
    q["filters"][0]["value"] = " 合成甲 "
    assert query_project_table(manager, meta, q, store)["record_count"] == 0
