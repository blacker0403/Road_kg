"""Second review: causal evidence, material boundaries and multi-indicator lineage."""
from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.tools import ToolRegistry
from test_aci_tools import checked
from test_audit_facts import registry
from test_audit_network import mounted


def test_future_only_measurement_is_unavailable_in_historical_statistics(tmp_path):
    reg = registry(tmp_path, "标准PCI,资料实际可用时间\n"
                   "G1,上行,1,0,100,2024,沥青,94,2024\nG1,上行,1,0,100,2025,沥青,13,2026")
    past = checked(reg, "query_measured_records", scope={"as_of_year": 2025})
    assert past.metrics["count"] == 1 and past.metrics["mean"] == past.metrics["min"] == 94
    withheld, = [r for r in past.preview if r["year"] == 2025]
    assert withheld["value"] is None and withheld["state"] == "not_available_at_origin"
    assert "not_available_at_origin" in {i.code for i in past.issues}
    assert checked(reg, "run_performance_forecast").preview[0]["reason"] == "not_available_at_origin"
    assert checked(reg, "query_measured_records", scope={"as_of_year": 2026}).metrics["count"] == 2


def test_target_indicator_and_cutoff_precede_lane_override(tmp_path):
    reg = registry(tmp_path, "标准PCI,RQI,资料实际可用时间\n"
                   "G1,上行,全车道,0,100,2025,沥青,95,89,2025\n"
                   "G1,上行,1,0,100,2025,沥青,60,70,2026\n"
                   "G1,上行,全车道,100,200,2025,沥青,94,83,2025\n"
                   "G1,上行,1,100,200,2025,沥青,82,未检测,2025",
                   "RQI\nG1,上行,全车道,200,300,2025,沥青,99\nG1,上行,1,200,300,2025,沥青,79")
    for metric, expected in (("PCI", [82, 95]), ("RQI", [79, 83, 89])):
        result = checked(reg, "query_measured_records", scope={"metric": metric, "as_of_year": 2025})
        rows = reg.store.read("audit", result.artifact_id)
        assert sorted(r["value"] for r in rows if r["value"] is not None) == expected


def test_score_versions_have_separate_summaries_and_no_pooled_extrema(tmp_path):
    reg = registry(tmp_path, "标准PCI,评分版本\nG1,上行,1,0,100,2025,沥青,90,A\n"
                   "G1,上行,1,100,200,2025,沥青,60,B\nG1,上行,1,200,300,2025,沥青,80,A")
    for group in ([], ["year"]):
        result = checked(reg, "query_measured_records", group_by=group)
        assert {"mean", "min", "max"}.isdisjoint(result.metrics)
        versions = result.metrics["by_score_version"]
        assert versions["A"]["mean"] == 85 and versions["B"]["max"] == 60
        assert versions["A"]["count"] == 2 and versions["B"]["count"] == 1


def test_current_cement_conversion_excludes_older_asphalt_history(tmp_path):
    root, csv = tmp_path / "projects", tmp_path / "surface.csv"
    csv.write_text("路线编码,单元编号,年份,技术等级,路面类型,PCI\n"
                   "G1,a,2024,一级公路,沥青路面,93\nG1,a,2025,一级公路,水泥混凝土路面,90\n"
                   "G1,b,2024,一级公路,沥青路面,95\nG1,b,2025,一级公路,沥青路面,91")
    meta = confirm_and_ingest("surface", csv, propose_schema_mapping(csv), projects_root=root)
    reg = ToolRegistry(DomainAdapter("workspace", root, meta.project_id), ArtifactStore(tmp_path / "state"), "r")
    for tool in ("assess_planning_readiness", "run_performance_forecast", "screen_treatments_and_voi",
                 "generate_maintenance_plan"):
        result = checked(reg, tool)
        assert {r["segment_id"] for r in reg.store.read("r", result.artifact_id)} == {"b"}
        assert result.metrics["non_asphalt_excluded"] == 1
    past = checked(reg, "assess_planning_readiness", scope={"year": 2024})
    assert past.metrics["total_segments"] == 2


def test_inventory_and_measured_counts_share_h1_exclusions(mounted):
    inventory, query = [checked(mounted, tool, scope={"year": 2025}).metrics
                        for tool in ("inspect_project_inventory", "query_measured_records")]
    assert inventory["raw_observed_count"] == query["raw_observed_count"] == 2
    assert inventory["state_counts"] == query["state_counts"]
    assert inventory["state_counts"]["observed"] == inventory["state_counts"]["quality_blocked_excluded"] == 1


def test_screening_trace_includes_separate_and_conflicting_indicator_cells(tmp_path):
    reg = registry(tmp_path, "标准PCI,RDI\nG1,上行,1,0,100,2025,沥青,92,87",
                   "RQI\nG1,上行,1,0,100,2025,沥青,72", "RQI\nG1,上行,1,0,100,2025,沥青,82")
    screened = checked(reg, "screen_treatments_and_voi")
    row, = reg.store.read("audit", screened.artifact_id)
    assert len(row["fact_ids"]) == 2 and row["indicator_sources"]["RQI"]["state"] == "conflict"
    traced = checked(reg, "trace_source_cells", artifact_id=screened.artifact_id, row_indices=[0])
    cells = reg.store.read("audit", traced.artifact_id)
    assert sorted(r["metric"] for r in cells) == ["PCI", "RDI", "RQI", "RQI"]
    assert all(r["verified"] for r in cells) and {r["fact_id"] for r in cells} == set(row["fact_ids"])
