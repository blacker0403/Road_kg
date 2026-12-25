import json
from shutil import copytree

import numpy as np
import pandas as pd
from PIL import Image
import pytest

from pavement_knowledge.agent_v5 import MOUNT, ROAD
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.context_manager import ContextManager, bounded_receipt
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter, RoadMount
from pavement_knowledge.agent_v6.schemas import DecisionV4Metrics
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.verifiers import _unsafe_message
from pavement_knowledge.core import manifests
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v4 import ROOT, load_config
from pavement_knowledge.decision_v4.ledgers_v4 import LEDGERS, TAGS
from pavement_knowledge.decision_v4.selector_v4 import RELEASE, load_snapshot, policy_summary
from scripts.decision_v4.run_decision_v4 import D4_LOCK

PLAN = "generate_maintenance_plan"
PREFIX = "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


def test_manifest_and_frozen_inputs():
    manifest = json.loads((RELEASE/"manifest.json").read_text())
    if manifests.LOCK == D4_LOCK:
        assert manifest["registered_mainline_release"] is True
        assert manifest["mainline_lock"] == D4_LOCK
        assert manifest["mainline_lock_sha256"] == manifest["inputs_sha256"][D4_LOCK] == manifests.LOCK_SHA256
        assert "| registered_mainline_release | true |" in (RELEASE/"decision_v4_report.md").read_text()
    for field in ("code_sha256", "config_sha256", "inputs_sha256", "outputs_sha256"):
        base = RELEASE if field == "outputs_sha256" else ROOT
        assert all(sha256(base/name) == expected for name, expected in manifest[field].items())
    assert sha256(RELEASE/"d1/provenance.json") == load_config()["d2"]["d1_provenance_sha256"]
    assert manifest["normative_review_status"] == "pending_review"
    assert all(line.startswith("|") for line in (RELEASE/"decision_v4_report.md").read_text().splitlines() if line)


def test_six_ledgers_reconcile_to_reference_plans_and_verbatim_rows():
    folder = RELEASE/"ledgers"
    assert sorted(p.name for p in folder.glob("*.csv")) == list(LEDGERS)
    tables = [pd.read_csv(folder/name) for name in LEDGERS]
    for frame in tables:
        assert len(frame) and all(frame[k].eq(v).all() for k, v in TAGS.items())
    schedule, safety, special, cement, voi, quality = tables
    assert set(schedule.horizon_years) == {1, 5}
    assert schedule.section_id.is_unique
    assert (schedule.var_cost_yuan+schedule.setup_yuan == schedule.total_cost_yuan).all()
    assert (schedule.length_exempt | (schedule.length_m >= schedule.min_length_m)).all()
    assert (schedule.backup_l1_treatment_id != schedule.primary_treatment_id).all()
    assert not set(schedule.segment_ids.map(json.loads).explode()) & set(special.segment_id)
    for plan in pd.read_csv(RELEASE/"d2/dynamic_frontier.csv").itertuples():
        selected = schedule[schedule.plan_id == plan.plan_id]
        if len(selected):
            assert len(selected) == plan.sections and selected.total_cost_yuan.sum() == plan.spend
            assert selected.carbon_t.sum()*1000 == pytest.approx(plan.carbon)
            assert selected.ruc_pv_yuan.sum() == pytest.approx(plan.ruc)
            assert selected.year.between(2026, 2025+plan.horizon).all()
    assert set(safety.plan_id) == set(schedule.plan_id) and safety.clause.str.contains("6.3.1", regex=False).all()
    assert set(special.special_kind) == {"bridge", "tunnel"}
    assert cement.source_record_id.nunique() == len(cement) == 80 and not cement.asphalt_model_applied.any()
    assert set(cement.route_id) == {"G80_GUANGYUN"}
    assert (voi.evsi_yuan <= voi.evpi_yuan).all() and np.allclose(voi.net_value_yuan, voi.evsi_yuan-voi.cost_yuan)
    assert set(quality.table) == {"5.2.2", "5.3.2", "5.4.2", "5.5.2"}
    lines = (ROOT/load_config()["local"]["standards"]["quality"]).read_text().splitlines()
    for row in quality.itertuples():
        assert lines[row.source_line-1] == row.verbatim and lines[row.anchor_line-1] == row.table_anchor


def test_four_print_figures():
    audit = json.loads((RELEASE/"figure_validation.json").read_text())
    assert audit["png_dpi"] == 600 and len(audit["figures"]) == 4
    for stem, entry in audit["figures"].items():
        png, svg = (RELEASE/"figures"/f"{stem}.{ext}" for ext in ("png", "svg"))
        with Image.open(png) as image:
            assert list(image.size) == entry["pixels"] and min(image.size) > 1000
            assert image.info["dpi"] == pytest.approx((600, 600), abs=.01)
            image.verify()
        assert "<image" not in svg.read_text() and "<path" in svg.read_text()
        assert entry["labels_checked"] > 0 and entry["overlaps"] == entry["out_of_bounds"] == entry["embedded_bitmaps"] == 0


def test_selector_tamper_and_budget_rejection(tmp_path):
    clone = copytree(RELEASE, tmp_path/"snapshot")
    assert policy_summary(1, root=clone)["decision_release_version"] == "v4"
    with pytest.raises(ValueError, match="预算"):
        load_snapshot(1, 499999, root=clone)
    path = clone/"d2/dynamic_frontier.csv"
    path.write_bytes(path.read_bytes()+b"\n")
    with pytest.raises(ValueError, match="SHA-256"):
        load_snapshot(5, root=clone)


def test_default_v3_prefix_and_snapshot_scope(tmp_path):
    default = DomainAdapter("workspace", tmp_path/"projects", ROAD)
    explicit = DomainAdapter("workspace", tmp_path/"projects", ROAD, decision_version="v3")
    assert default.decision_version == "v3" and default.forecast_version == "v3_1"
    assert default._plan([], {}, {}, 2025) == explicit._plan([], {}, {}, 2025)
    assert "decision_version" not in default._plan([], {}, {}, 2025).metrics
    assert ContextManager().prefix_sha256 == PREFIX
    with pytest.raises(ValueError):
        DomainAdapter("workspace", tmp_path/"projects", ROAD, decision_version="v9")
    mounted = RoadMount(MOUNT["database"], MOUNT["h1"], tmp_path/"unused")
    with pytest.raises(ValueError, match="挂载"):
        DomainAdapter("workspace", tmp_path/"projects", ROAD, mount=mounted, decision_version="v4").execute(PLAN, {}, {})
    adapter = DomainAdapter("workspace", tmp_path/"projects", ROAD, decision_version="v4")
    for scope in ({"as_of_year": 2024}, {"route": "G0422_XINBO"}):
        with pytest.raises(ValueError):
            adapter.execute(PLAN, {}, scope)


@pytest.mark.parametrize("years,budget,n,spend", [(1, 5000000, 58, 4990756.25), (5, 20000000, 61, 6649256.25)])
def test_v4_receipt_and_field_pagination(tmp_path, years, budget, n, spend):
    adapter = DomainAdapter("workspace", tmp_path/"projects", ROAD, decision_version="v4")
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path/"state"), "d3")
    r = registry.call(PLAN, dict(library_years=years, budget_yuan=budget))
    assert r.ok and r.status == "complete", r.error
    m = DecisionV4Metrics.model_validate(r.metrics)
    assert m.decision_snapshot_sha256 == sha256(RELEASE/"manifest.json")
    assert (m.decision_version, m.plan_level, m.horizon_years) == ("v4", "L2", years)
    assert m.total_cost_yuan == spend and m.scheduled_sections == n and m.advisory_only
    assert m.robust_policy == "minimax_regret" and m.evpi_yuan > 0 and m.risk_reference_horizon_years == 5
    assert m.jtg5110_kpi_status == "undetermined"
    assert len(r.model_dump_json()) <= 2500 and r.pagination.next_args["offset"] == len(r.preview)
    assert r == sanitize_receipt_for_egress(r)
    part = bounded_receipt(r, total=n, field_offset=0)
    inspect = registry.call("inspect_artifact", dict(artifact_id=r.artifact_id, field_offset=0))
    assert inspect.ok and inspect.preview == part.preview
    assert part.preview[0]["field_slice"]["items"] == r.preview[0]["options"]
    assert part.pagination.next_args["offset"] == 1 and sanitize_receipt_for_egress(part) == part
    for msg in (r, part):
        assert not _unsafe_message(dict(role="tool", content=msg.model_dump_json()), ())
    with pytest.raises(ValueError):
        bounded_receipt(r, total=n, field_offset=len(r.preview[0]["options"]))
    forged = r.model_copy(deep=True)
    forged.summary = "private"
    forged.metrics.update(pci_standard_t=93.81, note="private")
    forged.preview[0]["options"][0].update(raw_value="private", pci=93.81)
    assert sanitize_receipt_for_egress(forged) == r
    forged.metrics["advisory_only"] = 1
    with pytest.raises(ValueError):
        sanitize_receipt_for_egress(forged)
    assert ContextManager().prefix_sha256 == PREFIX
