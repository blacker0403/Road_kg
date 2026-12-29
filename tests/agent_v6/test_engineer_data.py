"""Engineer regression, isolated workspaces. No upstream model or user account."""
from collections import Counter
from pathlib import Path


from pavement_knowledge.agent_v6 import batch_import as batch, supplemental_tables as tables
from pavement_knowledge.agent_v6.server_v6 import _ResearchOverrideAdapter
from tests.prediction_v3_4.test_v3_4_v6_integration import regional, REGION


def test_project_and_filter_denominators_cannot_be_confused(tmp_path):
    manager = regional(tmp_path)
    adapter = _ResearchOverrideAdapter(manager, REGION, manager.get_project(REGION).data_version,
                                       forecast_version="v3_4", decision_version="v4_1")
    result = adapter.execute("query_measured_records", {}, {"metric": "PQI"})
    assert {r["year"] for r in result.rows} == {2025}
    assert result.metrics["project_unit_count"] == 36 and result.metrics["effective_year"] == 2025
    assert result.metrics["available_years"] == [2022, 2023, 2024, 2025]
    history = adapter.execute("query_measured_records", {"group_by": ["year"]}, {"as_of_year": 2023})
    assert {r["year"] for r in history.rows} == {2022, 2023}
    assert history.metrics["available_years"] == [2022, 2023]
    for tool in ("query_measured_records", "inspect_project_inventory"):
        empty = adapter.execute(tool, {}, {"year": 2026})
        assert empty.metrics["record_count"] == 0 and empty.metrics["project_unit_count"] == 36
        assert empty.metrics["selection_status"] == "year_unavailable"
        assert "2025" in empty.issues[-1]["message"]
        empty = adapter.execute(tool, {}, {"route": "missing"})
        assert empty.metrics["selection_status"] == "no_match"
        assert empty.metrics["project_unit_count"] == 36 and "筛选" in empty.issues[-1]["message"]


def test_cement_grouped_maps_measures_never_enters_asphalt_diagnosis():
    source = next(Path("data/raw/广云").glob("*水泥*2024.xlsx"))
    raw = tables.Source(source.name, source.read_bytes())
    frame = tables.read_table(raw)
    audit = batch._describe(raw, frame)
    assert audit["recommended"] and audit["role"] == "distress_detail"
    measures = [k for k, v in audit["mapping"].items() if v.startswith("measured_value@CEMENT_")]
    assert {"破碎板重(㎡)", "板角断裂轻(㎡)", "唧泥(m)", "错台轻(m)", "接缝料损坏重(m)", "水泥块状修补(㎡)"} <= set(measures)
    parsed, _, _ = tables._normalize_table(source.name, "distress_detail", frame, audit["mapping"], {}, None)
    assert len(parsed) == int(frame[measures].notna().sum().sum())
    item = dict(tables.records(parsed.head(1))[0], table_id="t1")
    assert item["pavement_type"] == "cement"
    row = dict(segment_id="a", as_of_year=2024, start_m=item["start_m"], end_m=item["end_m"],
               direction_code=item["direction_code"], lane_code=item["lane_code"])
    events, matched = [], Counter()
    details = tables._observations("distress_detail", row | {"pavement_type": "cement"},
                                   [(2024, 1., item)], events, matched)
    assert matched["t1"] == 1 and not events and "distress_diagnosis" not in details
    assert "CEMENT_" in details["cement_distress_review"]
    for surface in ["asphalt", None]:
        assert not tables._observations("distress_detail", row | {"pavement_type": surface},
                                        [(2024, 1., item)], events, matched)
        assert events[-1]["code"] == "distress_pavement_type_conflict"


def test_batch_allows_127_and_tracks_server_totals(tmp_path):
    manager = batch.WorkspaceManager(tmp_path / "projects")
    files = [(f"sheet-{n}.csv", f"路线编码,评定年份,PCI\nG{n},2025,95".encode()) for n in range(127)]
    first = batch.stage_batch(manager, files[:96])
    last = batch.stage_batch(manager, files[96:], first["batch_token"])
    assert batch.MAX_FILES == 500 and last["staged_count"] == len(files)
    assert last["staged_bytes"] == sum(len(data) for _, data in files)


def test_seed_conflict_docket_and_cement_export(tmp_path):
    import csv
    from fastapi.testclient import TestClient
    from tests.agent_v6.test_server_v6 import PROJECTS, DEFAULT, workbench
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager, seed_data_conflicts_summary
    from pavement_knowledge.agent_v5 import mounted_database
    manager = UnifiedProjectManager(tmp_path / "projects")
    version = manager.get_project(DEFAULT).data_version
    with TestClient(workbench(tmp_path)) as client:
        base = f"{PROJECTS}/{DEFAULT}/tables"
        response = client.get(f"{base}/conflicts.csv", params={"data_version": version})
        assert response.status_code == 200, response.text[:110]
        rows = list(csv.DictReader(response.content.decode("utf-8-sig").splitlines()))
        assert len(rows) == seed_data_conflicts_summary(mounted_database())["total_count"]
        assert all(r["原表定位 A"] and r["路线编码"] and r["起点（米）"] and r["终点（米）"] for r in rows)
        pairs = [r for r in rows if r["核查事项"] == "同桩方向重复"]
        assert pairs and all(r["原表定位 A"] != r["原表定位 B"] and r["原表定位 B"] for r in pairs)
        assert all(r["原值或记录 A"] and r["对照值或依据 B"] for r in rows)
        assert client.get(f"{base}/conflicts.csv", params={"data_version": "stale"}).status_code == 409
        cement = client.get(f"{base}/cement.csv", params={"data_version": version})
        assert cement.status_code == 200
        rows = list(csv.DictReader(cement.content.decode("utf-8-sig").splitlines()))
        assert rows and any("板角断裂" in r["病害与修补量"] for r in rows)
        assert all(r["复核用途"] == "水泥路面独立核查，不参与沥青计价" for r in rows)


def test_weighted_survey_route_breakdown_and_empty_context():
    from pavement_knowledge.agent_v6.domain_adapter import _query
    from pavement_knowledge.agent_v6.server_v6 import _receipt_text
    items = [dict(year=2025, route="S14", route_name=name, direction="上行", lane="A",
                  start_m=i*500, end_m=i*500+n, segment_id=str(i), metric="PQI",
                  value=score, state="observed", score_version=None, fact_id=str(i))
             for i, (name, n, score) in enumerate([("新阳东", 100, 90), ("新阳东", 300, 81.25), ("新阳西", 100, 79)])]
    m = _query(items, {}).metrics
    assert m["weighted_mean"] == 82.55 and m["good_rate_pct"] == 80 and m["excellent_rate_pct"] == 20
    assert len(m["route_summary"]) == 2 and m["route_summary"][0]["weighted_mean"] == 83.4375
    assert m["route_summary"][0]["worst"]["value"] == 81.25
    text = _receipt_text(dict(artifact_kind="measured_query", ok=True, metrics=dict(record_count=0,
        selection_status="year_unavailable", effective_year=2026, available_years=[2024, 2025], project_unit_count=14824)), {})
    assert "2025" in text and "2026" in text and "14,824" in text and "0 个路段" not in text


def test_flattened_concrete_headers_keep_shared_names_and_source_row_balance():
    data = ("路线编码,起点桩号,终点桩号,评定年份,路面类型,破碎板_重(㎡),裂缝_轻(m),坑洞(㎡),条状修补(m),块状修补(㎡)\n"
            "S2,8600,8700,2025,水泥,,7,2,,0\n"
            "S2,8700,8800,2025,水泥,,,,,\n"
            "S2,8800,8900,2025,水泥,1,,,4,\n")
    src = tables.Source("combined.csv", data.encode("utf-8-sig"))
    frame = tables.read_table(src)
    audit = batch._describe(src, frame)
    assert audit["role"] == "distress_detail" and audit["recommended"]
    assert audit["mapping"].get("裂缝_轻(m)") == "measured_value@CEMENT_CRACK:light"
    addition = tables._prepare(src, "distress_detail", mapping=audit["mapping"])
    assert set(addition.frame.distress_code) == {"CEMENT_" + k for k in
            ("CRACK", "POTHOLE", "PATCH_STRIP", "PATCH_BLOCK", "SLAB_BREAK")}
    assert addition.item["source_data_rows"] == 3 and addition.item["rows_with_measurements"] == 2
    assert addition.item["row_count"] == 5
    assert (addition.frame.measured_value == 0).sum() == 1
    assert addition.frame.review_status.eq("pending_review").all()
    assert addition.frame.source_locator.str.contains("!R2C7", regex=False).any()


def test_shared_pothole_and_patch_names_use_the_observed_surface_without_relabelling_explicit_codes():
    data = ("路线编码,起点桩号,终点桩号,评定年份,路面类型,坑洞(㎡),条状修补(m),块状修补(㎡)\n"
            "G3,8600,8700,2025,水泥,2,3,0\n"
            "G3,8700,8800,2025,沥青,1,2,3\n")
    src = tables.Source("mixed.csv", data.encode("utf-8-sig"))
    parsed = tables._prepare(src,"distress_detail").frame
    for surface, block in parsed.groupby("pavement_type"):
        assert all(code.startswith(surface.upper()+"_") for code in block.distress_code)
    assert tables._distress_heading("沥青坑洞") is None
    # The two layouts are physically identical. A bulk suggestion cannot copy a
    # concrete-only mapping over asphalt just because field names coincide.
    def describe(raw):
        s = tables.Source("one.csv", raw.encode("utf-8-sig"))
        return batch._describe(s, tables.read_table(s))
    concrete = describe(data.replace("沥青", "水泥"))
    asphalt = describe(data.replace("水泥", "沥青"))
    assert concrete["layout_signature"] != asphalt["layout_signature"]
    assert concrete["mapping"]["坑洞(㎡)"].startswith("measured_value@CEMENT_")
    assert asphalt["mapping"]["坑洞(㎡)"].startswith("measured_value@ASPHALT_")
