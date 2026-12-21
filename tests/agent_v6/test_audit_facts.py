"""Independent Stage 1 review. Published S03 evidence and regional year/row keys."""
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_s03.store import Store
from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.tools import ToolRegistry
from test_aci_tools import checked, fingerprint, make_s03

HEADER = "路线,方向,车道,起点(m),终点(m),检测年,路面类型,"


def publish(root, *sheets, pid=None, restore=None):
    store = Store(root)
    draft = store.create(project_id=pid, restore_version=restore) if pid else store.create(name="合成评审")
    for i, sheet in enumerate(sheets):
        draft = store.upload(draft["draft_id"], draft["revision"], f"检测{i}.csv", (HEADER + sheet).encode())
    review = store.preflight(draft["draft_id"], draft["revision"])
    assert review["confirmation"], review["preview"]["reason"]
    return store.confirm(draft["draft_id"], draft["project_id"], review["confirmation"], uuid4().hex)["project_id"]


def registry(tmp_path, *sheets):
    root = tmp_path / "source"
    pid = publish(root, *sheets)
    return ToolRegistry(DomainAdapter("s03", root, pid), ArtifactStore(tmp_path / "work"), "audit")


def test_explicit_year_replaces_inherited_cutoff_and_rejects_conflicts(tmp_path):
    root = tmp_path / "input"
    reg = ToolRegistry(DomainAdapter("s03", root, make_s03(root)), ArtifactStore(tmp_path / "state"), "years")
    scope = ScopeBinding(as_of_year=2025, route="G1")
    past = reg.call("run_performance_forecast", {"scope": {"year": 2024}}, scope=scope)
    assert past.ok and past.metrics["as_of_year"] == 2024 and past.metrics["valid_values"] == 60
    back = scope.merge({"year": 2024})
    assert back.as_of_year is None and back.route == "G1"
    assert back.merge({"as_of_year": 2025}).year is None
    assert scope.merge(year=2024).as_of_year is None
    with pytest.raises(ValidationError, match="year"):
        scope.merge({"year": 2024, "as_of_year": 2025})
    bad = reg.call("assess_planning_readiness", {"scope": {"year": 2024, "as_of_year": 2025}})
    assert not bad.ok and "year" in bad.error.message


def test_unrelated_indicator_sheet_does_not_create_ambiguous_pci(tmp_path):
    reg = registry(tmp_path, "标准PCI\nG1,上行,1,0,100,2024,沥青,95\nG1,上行,1,0,100,2025,沥青,92",
                   "RQI\nG1,上行,1,0,100,2025,沥青,81")
    pci = checked(reg, "query_measured_records", scope={"metric": "PCI"})
    assert pci.metrics["record_count"] == 2
    assert checked(reg, "run_performance_forecast").metrics["valid_values"] == 5
    rqi = checked(reg, "query_measured_records", scope={"metric": "RQI"})
    assert [r["value"] for r in rqi.preview] == [81]
    screen = checked(reg, "screen_treatments_and_voi")
    assert "rqi" not in reg.store.read("audit", screen.artifact_id)[0]["missing_indicators"]


def test_secondary_indicator_consensus_is_independent_of_pci_source_order(tmp_path):
    sheets = ["标准PCI,RQI,RDI,SRI,PBI\nG1,上行,1,0,100,2025,沥青,92,85,未检测,82,0",
              "标准PCI,RQI,RDI,SRI,PBI\nG1,上行,1,0,100,2025,沥青,92,78,79,82,0"]
    for i, order in enumerate((sheets, sheets[::-1])):
        reg = registry(tmp_path / str(i), *order)
        for metric, state, value in (("RQI", "conflict", None), ("RDI", "observed", 79),
                                     ("SRI", "observed", 82), ("PBI", "observed_zero", 0),
                                     ("PCI", "observed", 92)):
            found = checked(reg, "query_measured_records", scope={"metric": metric})
            assert [(r["state"], r["value"]) for r in found.preview] == [(state, value)]
        result = checked(reg, "screen_treatments_and_voi")
        row, = reg.store.read("audit", result.artifact_id)
        assert row["missing_indicators"] == ["rqi"] and row["conflicting_indicators"] == ["rqi"]


def test_availability_precedes_annual_uniqueness_and_adjacent_pairs(tmp_path):
    reg = registry(tmp_path, "标准PCI,检测日期,资料实际可用时间\n"
                   "G1,上行,1,0,100,2024,沥青,94,2024-05-10,2024\n"
                   "G1,上行,1,0,100,2024,沥青,50,2024-06-30,2026\n"
                   "G1,上行,1,0,100,2025,沥青,91,2025-05-10,2025\n"
                   "G1,上行,1,0,100,2025,沥青,20,2025-06-30,2026")
    forecast = checked(reg, "run_performance_forecast", scope={"as_of_year": 2025})
    row, = forecast.preview
    assert row["baseline_pci"] == 91 and row["adjacent_pairs"] == 1
    assert [p["pci"] for p in row["yearly"]] == [88, 85, 82, 79, 76]


def test_wide_missing_markers_are_keyed_by_detection_year(tmp_path):
    path = tmp_path / "wide.csv"
    path.write_text("路线编码,单元编号,2024年PCI,2025年PCI,2024年RQI,2025年RQI\n"
                    "G1,a,95,92,未检测,未提供\nG1,b,83,81,85,83\n", encoding="utf-8")
    root = tmp_path / "projects"
    meta = confirm_and_ingest("wide", path, propose_schema_mapping(path), projects_root=root)
    reg = ToolRegistry(DomainAdapter("workspace", root, meta.project_id), ArtifactStore(tmp_path / "work"), "wide")
    result = checked(reg, "query_measured_records", scope={"metric": "RQI", "segment_id": "a"})
    assert {r["year"]: r["state"] for r in result.preview} == {2024: "missing_not_tested", 2025: "not_provided"}


def test_non_asphalt_count_follows_published_append_and_restore_lineage(tmp_path):
    root = tmp_path / "published"
    pid = publish(root, "标准PCI\nG1,上行,1,0,100,2023,沥青,94\nG1,上行,1,100,200,2023,水泥,70")
    publish(root, "标准PCI\nG1,上行,1,0,100,2024,沥青,93\nG1,上行,1,100,200,2024,水泥,75", pid=pid)
    publish(root, "标准PCI\nG1,上行,1,0,100,2025,沥青,91", pid=pid)
    publish(root, pid=pid, restore=1)
    before = fingerprint(root)
    for version, expected in enumerate((1, 2, 2, 1), 1):
        data = DomainAdapter("s03", root, pid, str(version))
        result = data.execute("inspect_project_inventory", {}, {})
        assert result.metrics["state_counts"]["non_asphalt_excluded"] == expected
    assert fingerprint(root) == before


def test_broken_publication_lineage_keeps_inventory_with_unknown_exclusions(tmp_path):
    root = tmp_path / "published"
    pid = publish(root, "标准PCI\nG1,上行,1,0,100,2024,沥青,94\nG1,上行,1,100,200,2024,水泥,70")
    publish(root, "标准PCI\nG1,上行,1,0,100,2025,沥青,91", pid=pid)
    with Store(root).transaction(write=True) as db:
        db.execute("UPDATE versions SET receipt=? WHERE version=2", (json.dumps({"base_version": 0}),))
    data = DomainAdapter("s03", root, pid)
    result = data.execute("inspect_project_inventory", {}, {})
    assert result.status == "partial" and result.metrics["record_count"] == 2
    assert result.metrics["state_counts"]["non_asphalt_excluded"] is None
    assert result.issues[0]["code"] == "lineage_unavailable"


def test_grouped_trace_expands_unique_ids_in_order_with_source_cap(tmp_path):
    lines = [f"G1,上行,1,{i*100},{i*100+100},{year},沥青,89"
             for year in range(2023, 2026) for i in range(20)]
    reg = registry(tmp_path, "标准PCI\n" + "\n".join(lines))
    query = checked(reg, "query_measured_records", group_by=["year"])
    groups = reg.store.read("audit", query.artifact_id)
    result = checked(reg, "trace_source_cells", artifact_id=query.artifact_id, row_indices=[1, 0, 1])
    trace = reg.store.read("audit", result.artifact_id)
    assert [r["fact_id"] for r in trace] == groups[1]["fact_ids"] + groups[0]["fact_ids"]
    assert result.metrics["verified_count"] == 40
    bad = reg.call("trace_source_cells", dict(artifact_id=query.artifact_id, row_indices=[0, 1, 2]))
    assert not bad.ok and "50" in bad.error.message


def test_exact_standard_and_clause_lookup_requires_approved_verified_edition(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v5 import domain_search
    from pavement_knowledge.agent_v5.evidence_selector import _codes

    reg = registry(tmp_path, "标准PCI\nG1,上行,1,0,100,2025,沥青,94")
    for query, maximum in (("JTG 5142-2019", 3), ("JTG 5142-2019 第8.4.7条", 1), ("8.4.7", 2)):
        result = checked(reg, "lookup_normative_clauses", query=query, top_k=maximum)
        rows = reg.store.read("audit", result.artifact_id)
        assert 0 < len(rows) <= maximum and result.metrics["verified_anchors"] == len(rows)
        for row in rows:
            assert row["anchor_verified"] and row["review_status"] == "approved"
            if query.startswith("JTG"):
                assert "JTG5142-2019" in _codes(row["standard"])
            if "8.4.7" in query:
                assert row["clause_number"] == "8.4.7"
    missing = checked(reg, "lookup_normative_clauses", query="JTG 5142-2099")
    assert missing.status == "empty"
    monkeypatch.setattr(domain_search, "check_span", lambda *a: False)
    failed = checked(reg, "lookup_normative_clauses", query="JTG 5142-2019 第8.4.7条")
    assert not failed.preview and failed.metrics["verified_anchors"] == 0
