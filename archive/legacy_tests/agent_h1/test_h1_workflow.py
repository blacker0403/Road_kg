"""Real 2025 release regression. All checkpoints, exports and simulated replies stay in tmp."""

from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import date
import json

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel
import pytest

pytest.importorskip("langgraph.checkpoint.sqlite", reason="H1 uses environments/agent")
pytest.importorskip("catboost", reason="Local S1 requires the prediction extra")

from pavement_knowledge.agent import h1_report
from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.evidence_audit import audit
from pavement_knowledge.agent.h1 import build, local_session
from pavement_knowledge.agent.review import inspect, task_action
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.agent.workbook import verify_rows
from pavement_knowledge.prediction_v2 import ROOT
from pavement_knowledge.prediction_v2.decision_api import create_decision_app

ROUTES = ("G0422_XINBO", "G2518_YUNLUO", "G80_GUANGYUN", "S14_XINYANG_EAST",
          "S14_XINYANG_WEST", "S51_YUNLUO", "S6_HEHUIGUAN")
S51 = "S51_YUNLUO_DOWN_B_57200_57302"
XINBO = "G0422_XINBO_DOWN_B_859800_859900"


@pytest.fixture(scope="module")
def network(tmp_path_factory):
    db = tmp_path_factory.mktemp("h1") / "local.sqlite3"
    session = local_session(ROOT, "test-host", ROUTES, date(2026, 12, 12))
    with TestClient(create_decision_app()) as client:
        state = build(ROOT, client, session, db)
        yield session, state, db, client


def test_release_reconciliation(network):
    _, state, _, _ = network
    check, data = state["audit"], state["inventory"]
    assert check["dispositions"] == {"historical_variant": 8, "full_5": 8634, "pci_fallback": 5456,
                                      "quality_blocked": 654, "other_pavement": 80}
    assert data["pages"] == 285 and state["verification"]["verified_rows"] == 14090
    assert len(data["raw_files"]) == 21 and len(data["context_sources"]) == 1212
    assert sum(r["grid_units"] for r in data["routes"]) == 14824
    assert sum(r["grid_lane_m"] for r in data["routes"]) == 1482904
    assert {r["route_id"] for r in data["routes"] if r["scope_review"]} == {
        "G0422_XINBO", "S14_XINYANG_EAST", "S14_XINYANG_WEST"}
    assert len({u["segment_id"] for u in data["units"]}) == check["reconciled"] == 14832
    assert check["required"] == 34426 and check["fixed_groups"] == 82 and check["file_groups"] == 32
    assert len({t["ticket"]["ticket_id"] for t in state["tickets"].values()}) == 32


def test_file_groups_preserve_the_single_sri_gap(network):
    _, state, _, _ = network
    units = state["inventory"]["units"]
    missing = Counter(tuple(u["missing_components"]) for u in units if u["status"] == "pci_fallback")
    assert missing == {("rqi", "rdi", "pbi", "sri"): 5455, ("sri",): 1}
    rows = [r for r in state["groups"]["members"] if r["kind"] == "components"]
    only, = [r for r in rows if r["gaps"] == ("sri",)]
    assert only["subject_id"] == S51 and only["source_refs"] == ("SREC_029040",)
    g2518 = [r for r in rows if r["route_id"] == "G2518_YUNLUO"]
    assert len(g2518) == 1528 and len({r["task_id"] for r in g2518}) == 1
    assert len({r["fixed_group_id"] for r in g2518}) == 4
    assert len({r["source_refs"] for r in g2518}) == 1528


def test_disclosure_or_membership_loss_rejected_by_reference(network):
    _, state, _, _ = network
    data = state["inventory"]
    blocked = next(u for u in data["units"] if u["status"] == "quality_blocked")
    corrupted = dict(data, units=[dict(u, pci_standard=100) if u is blocked else u for u in data["units"]])
    with pytest.raises(Rejected, match="blocked_value_exposed"):
        audit(ROOT, corrupted, state["groups"])
    corrupted = dict(data, units=data["units"][:-1])
    with pytest.raises(Rejected, match="disposition_mismatch"):
        audit(ROOT, corrupted, state["groups"])


def _inspect(network, temp, sid, model=None, client=None):
    session, state, _, service = network
    data = state["inventory"]
    unit = next(u for u in data["units"] if u["segment_id"] == sid)
    route = next(r for r in data["routes"] if r["route_id"] == unit["route_id"])
    return inspect(ROOT, client if client is not None else service, session.a2, temp/"test.sqlite3",
                   session.revision, unit, route, data["snapshot"]["snapshot_id"], session.skill,
                   temp/"lookups", model=model)


def test_real_skill_source_persistence_and_replay(network, tmp_path):
    choice = json.dumps(dict(issue_id="Q1", revision=1, evidence_refs=["E1"], option_id="inspect_source"))
    result = _inspect(network, tmp_path, S51, model=FakeListChatModel(responses=[choice]))
    assert result["phase"] == "completed" and result["selection"] == "model"
    verified = result["verified_source"]
    assert verified["source_record_id"] == "SREC_029040" and verified["inspection_id"] == "INSP_029040"
    assert verified["cells"]["sri"] == {"cell": "Y2839", "value": None}
    assert [verified["cells"][k]["value"] for k in ("rqi", "rdi", "pbi")] == [95.42, 96.8, 100]
    assert verified["forecast_limit"] == "pci_trend_only"
    assert _inspect(network, tmp_path, S51, client=object())["receipt"] == result["receipt"]
    detail, = (tmp_path / "lookups").glob("*.json")
    detail.write_text("{}")
    with pytest.raises(Rejected, match="lookup_conflict"):
        _inspect(network, tmp_path, S51, client=object())


def test_five_component_lookup_does_not_prescreen(network, tmp_path):
    result = _inspect(network, tmp_path, XINBO)
    verified = result["verified_source"]
    assert verified["forecast_limit"] == "full_5_not_prescreened"
    assert verified["source_record_id"] == "SREC_074621" and verified["missing_components"] == []
    assert verified["inspection_date"] is None and not verified["component_extents_verified"]


def test_denied_source_and_model_cannot_create_probe(network, tmp_path):
    _, state, _, _ = network
    for status in ("other_pavement", "quality_blocked", "historical_variant"):
        row = next(u for u in state["inventory"]["units"] if u["status"] == status)
        assert _inspect(network, tmp_path, row["segment_id"], client=object()) == {
            "phase": "blocked", "reason": status}
    bad = FakeListChatModel(responses=['{"option_id":"approve"}'])
    outcome = _inspect(network, tmp_path, S51, model=bad, client=object())
    assert outcome["phase"] == "deferred" and outcome["reason"] == "invalid_proposal"
    assert not list(tmp_path.iterdir())


def test_workbook_value_changed_or_mapped_twice(network):
    data = network[1]["inventory"]
    s51 = next(u for u in data["units"] if u["segment_id"] == S51)
    for rows, code in [([dict(s51, sri=0)], "workbook_value_conflict"),
                       ([s51, s51], "duplicate_source_row"),
                       ([dict(s51, file_sha256="0"*64)], "source_hash_mismatch")]:
        with pytest.raises(Rejected, match=code):
            verify_rows(ROOT, rows, data["routes"])


def test_task_status_and_resume_in_an_isolated_db(network, tmp_path):
    session, state, _, _ = network
    task = next(t for t in state["groups"]["tasks"] if t["gaps"] == ("sri",))
    original = deepcopy(task)
    db = tmp_path / "tickets.sqlite3"
    pending = task_action(session.a2, db, 1, task)
    reply = ReviewReply(ticket_id=pending.ticket.ticket_id, decision="acknowledge_gap")
    reviewed = task_action(session.a2, db, 1, task, "resume", reply)
    assert reviewed.phase == "acknowledged" and reviewed.receipt.result.gaps == ("sri",)
    assert task_action(session.a2, db, 1, task, "resume", reply) == reviewed
    assert task == original
    with pytest.raises(Rejected, match="stale_binding"):
        task_action(session.a2, db, 1, dict(task, source_count=2), "resume", reply)
    task_action(session.a2, db, 2, task)
    assert task_action(session.a2, db, 1, task, "status").phase == "superseded"
    with pytest.raises(Rejected, match="superseded_issue"):
        task_action(session.a2, db, 1, task, "resume", reply)


def test_scoped_export_reopening_hash_and_identity(network, tmp_path, monkeypatch):
    session, state, _, _ = network
    monkeypatch.setattr(h1_report, "REPORTS", tmp_path / "export")
    out = h1_report.publish(ROOT, session, state)
    assert h1_report.publish(ROOT, session, state) == out
    _, same, manifest = h1_report.open_run(ROOT, session.run_id, "test-host")
    assert same == session and manifest["audit"] == state["audit"]
    with pytest.raises(Rejected, match="stale_run"):
        h1_report.open_run(ROOT, session.run_id, "someone-else")
    (out / "members.csv").write_text("tamper")
    with pytest.raises(Rejected, match="report_hash_mismatch"):
        h1_report.open_run(ROOT, session.run_id, "test-host")
    with pytest.raises(Rejected, match="existing_run_differs"):
        h1_report.publish(ROOT, session, state)


def test_cross_role_scope_break_fails_before_query(network, tmp_path):
    session = network[0]
    altered = replace(session, a2=session.a2.model_copy(update={"allowed_routes": ("unauthorized",)}))
    with pytest.raises(Rejected, match="handoff_scope_mismatch"):
        build(ROOT, object(), altered, tmp_path / "blocked.sqlite3")
    assert not list(tmp_path.iterdir())

