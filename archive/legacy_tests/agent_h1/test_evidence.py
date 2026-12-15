from copy import deepcopy
import json

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

pytest.importorskip("langgraph.checkpoint.sqlite", reason="H1 requires the independent agent environment")

from pavement_knowledge.agent.evidence import group_requests, needs
from pavement_knowledge.agent.evidence_audit import verify_partition
from pavement_knowledge.agent.inventory import reconcile, summarize
from pavement_knowledge.agent.review import choose_action
from pavement_knowledge.agent.s1 import COMPONENTS
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.agent.workbook import _same


def base_row():
    return dict(route_id="R", segment_id="u", direction_code="UP", lane_code="A",
                start_stake_m=0, end_stake_m=100, segment_length_m=100, canonical=True,
                grid_variant_status="canonical_grid", matches=1, seg_insp_map_id="m1",
                coverage_ratio=1, confidence_status="verified_lane_unit", match_method="exact_lane_interval",
                inspection_id="i", source_record_id="ref", source_locator="example.xlsx#sheet=S!R2",
                transform_version="v", relative_path="example.xlsx", file_sha256="file1",
                sheet_name="S", row_number=2, pavement_type="asphalt", date_precision="year_only",
                inspection_date=None, available_time_status="unknown_retrospective", quality_flags="",
                pci_standard=0, rqi=91, rdi=92, pbi=93, sri=None, pwi=88, pqi=None)


def forecast(row):
    return dict(route_id="R", direction_code="UP", lane_code="A", source_record_id="ref",
                input_mode="pci_fallback", observed={k: row[k] for k in COMPONENTS},
                thickness_conflict=False, maintenance_conflict=False, structure_time_unknown=False)


def route(**updates):
    return {**dict(route_id="R", management_unit="owner", source_record_id="route-ref",
                   relative_path="route.xlsx", file_sha256="file-route", scope_review=False,
                   start_stake_m=0, end_stake_m=100, lane_count=1), **updates}


def test_observed_zero_and_pwi_do_not_fill_missing_sri():
    row = base_row()
    unit = reconcile(row, forecast(row), set())
    assert unit["pci_standard"] == 0 and unit["pwi"] == 88
    assert unit["sri"] is None and unit["pqi"] is None
    assert dict(needs(unit))["components"] == ("sri",)
    assert not _same(0, None) and not _same(True, 1)
    assert not unit["component_extents_verified"]


@pytest.mark.parametrize(("updates", "expected"), [
    ({"canonical": False}, "historical_variant"),
    ({"matches": 0}, "uncovered"),
    ({"matches": 2}, "source_conflict"),
    ({"coverage_ratio": 0.99}, "source_conflict"),
    ({"file_sha256": None}, "source_conflict"),
    ({"pavement_type": "cement"}, "other_pavement"),
    ({}, "outside_snapshot"),
])
def test_non_operational_units_cannot_release_scores(updates, expected):
    unit = reconcile({**base_row(), **updates}, None, set())
    assert unit["status"] == expected
    assert not (set(COMPONENTS) | {"pqi", "pwi", "missing_components"}) & unit.keys()


@pytest.mark.parametrize("change", [
    {"lane_code": "B"}, {"direction_code": "DOWN"}, {"source_record_id": "other"},
    {"route_id": "R2"}, {"input_mode": "full_5"},
])
def test_cross_lane_or_source_conflict_isolated(change):
    row = base_row()
    bad = reconcile(row, {**forecast(row), **change}, set())
    assert bad["status"] == "source_conflict" and "rqi" not in bad


def test_quarantine_overrules_visible_source():
    row = base_row()
    blocked = reconcile(row, None, {"u"})
    assert list(needs(blocked)) == [("quality_blocked", ("quality_blocked",))]
    with pytest.raises(Rejected, match="forbidden_snapshot_member"):
        reconcile(row, forecast(row), {"u"})


def test_physical_grid_gaps_and_overlap_are_not_counted_as_coverage():
    u = dict(base_row(), status="pci_fallback")
    v = dict(u, segment_id="v", lane_code="C")
    result = summarize(route(lane_count=3), [u, v])
    assert result["grid_lane_m"] == 200 and result["scope_review"]
    assert summarize(route(end_stake_m=105), [u])["grid_has_gaps"]
    with pytest.raises(Rejected, match="invalid_grid_interval"):
        summarize(route(), [u, dict(u, segment_id="duplicate")])
    with pytest.raises(Rejected, match="invalid_grid_length"):
        summarize(route(), [dict(u, segment_length_m=99)])


def test_file_groups_split_routes_files_sheets_and_different_gaps():
    row = base_row()
    a = reconcile(row, forecast(row), set())
    b = dict(a, segment_id="v", lane_code="C", source_record_id="ref2")
    c = dict(b, segment_id="w", sheet_name="another-sheet")
    d = dict(b, segment_id="x", file_sha256="other-file")
    e = dict(b, segment_id="y", missing_components=["rqi", "sri"])
    f = dict(b, segment_id="z", route_id="R2")
    grouped = group_requests(dict(routes=[route(), route(route_id="R2")], units=[a,b,c,d,e,f]))
    components = [t for t in grouped["tasks"] if t["kind"] == "components"]
    assert len(components) == 5
    merged, = [t for t in components if t["member_count"] == 2]
    assert merged["source_count"] == 2 and "原行有 PWI" in merged["request"]
    assert len({m["fixed_group_id"] for m in grouped["members"] if m["task_id"] == merged["task_id"]}) == 2


def test_membership_loss_wrong_evidence_or_duplicate_fails():
    row = base_row()
    u = reconcile(row, forecast(row), set())
    groups = group_requests(dict(routes=[route()], units=[u]))
    required = {("R", "scope"): (("assessment_scope",), ("route-ref",)),
                ("u", "provenance"): (("component_extents","filing_date","inspection_date"), ("ref",)),
                ("u", "components"): (("sri",), ("ref",))}
    verify_partition(groups, required)
    for attr in ("members", "fixed_groups", "tasks"):
        broken = deepcopy(groups)
        broken[attr].pop()
        with pytest.raises(Rejected):
            verify_partition(broken, required)
    bad = {**required, ("u", "components"): (("sri",), ("another",))}
    with pytest.raises(Rejected, match="missing_or_extra_evidence"):
        verify_partition(groups, bad)


@pytest.mark.parametrize(("change", "expected"), [
    ({}, ("inspect_source", "model")),
    ({"option_id": "defer"}, ("defer", "model")),
    ({"evidence_refs": ["other"]}, ("defer", "unauthorized_proposal")),
    ({"option_id": "publish"}, ("defer", "unauthorized_proposal")),
    ({"route_id": "R"}, ("defer", "invalid_proposal")),
    ({"revision": True}, ("defer", "invalid_proposal")),
])
def test_skill_proposal_is_strict_and_uses_only_aliases(change, expected):
    response = dict(issue_id="Q1", revision=1, evidence_refs=["E1"], option_id="inspect_source")
    model = FakeListChatModel(responses=[json.dumps({**response, **change})])
    row = base_row()
    assert choose_action(model, "核对来源", reconcile(row, forecast(row), set())) == expected


def test_model_packet_excludes_source_and_falls_back_on_failure():
    class Offline:
        def invoke(self, messages):
            self.messages = messages
            raise TimeoutError("secret")

    row = base_row()
    unit = reconcile(row, forecast(row), set())
    model = Offline()
    assert choose_action(model, "核对来源", unit) == ("inspect_source", "model_unavailable")
    assert "example.xlsx" not in repr(model.messages)
    assert set(json.loads(model.messages[1][1])) == {
        "issue_id", "revision", "evidence_refs", "input_mode", "missing_components", "allowed"}

