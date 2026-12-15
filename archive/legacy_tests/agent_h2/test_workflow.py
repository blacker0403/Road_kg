"""Independent checks on the released network. Only temporary books and tickets are written."""

from collections import Counter
from copy import deepcopy
import csv
from datetime import date
import json

import duckdb
from fastapi.testclient import TestClient
import pytest

pytest.importorskip("langgraph.checkpoint.sqlite", reason="H2 uses environments/agent")
pytest.importorskip("catboost", reason="S1 requires the prediction extra")

from pavement_knowledge.agent import h1, h1_report, h2, h2_report
from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.diagnosis import explain
from pavement_knowledge.agent.preventive import forecast_item
from pavement_knowledge.agent.review import task_action
from pavement_knowledge.agent.s1 import _read
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2 import ROOT, CFG
from pavement_knowledge.prediction_v2.decision_api import create_decision_app

ACTOR = "test-host"


@pytest.fixture(scope="module")
def network(tmp_path_factory):
    out = tmp_path_factory.mktemp("h2")
    with pytest.MonkeyPatch.context() as patch, TestClient(create_decision_app()) as client:
        patch.setattr(h1_report, "REPORTS", out / "h1")
        patch.setattr(h2_report, "REPORTS", out / "h2")
        with duckdb.connect(str(ROOT / CFG["database"]), read_only=True) as db:
            routes = tuple(i for i, in db.execute("SELECT route_id FROM routes").fetchall())
        parent = h1.local_session(ROOT, ACTOR, routes, date(2026, 12, 12))
        h1_report.publish(ROOT, parent, h1.build(ROOT, client, parent, out / "h1.sqlite3"))
        binding = h2.bind(ROOT, parent.run_id, ACTOR, 1)
        db = out / "h2.sqlite3"
        state = h2.build(ROOT, client, binding, db)
        directory = h2_report.publish(ROOT, binding, state)
        yield binding, state, directory, db, client


def test_reconcile_and_isolate(network):
    bound, state, directory, _, _ = network
    a = state["audit"]
    assert (a["grid"], a["operational"], a["direction_rows"], a["checked_rows"]) == (14824, 14090, 1097, 14961)
    assert (a["forecast_pages"], a["prescreen_checks"], a["released"]) == (285, 46, 0)
    assert a["reference"] == {"yes": 388, "no": 8291, "unknown": 5410, "endpoint_review": 1}
    assert a["actions"]["repair_inspection"] == 1086 and a["actions"]["safety_recheck"] == 147
    assert a["actions"]["decline_review"] == 242 and a["actions"]["rehab_review"] == 1689
    assert a["observed_comparisons"] == 84540 and a["forecast_comparisons"] == 51804
    assert len(state["observed"]) == 14832
    assert len(state["tasks"]) == len(state["tickets"]) == 53
    assert state["tasks"][0]["kind"] == "safety_recheck"
    assert all(t["member_count"] == len(set(t["members"])) for t in state["tasks"])
    assert h2_report.publish(ROOT, bound, state) == directory
    assert h2_report.open_h2(ROOT, directory.name, ACTOR)[2]["audit"] == a
    for r in state["observed"]:
        pred = state["forecast"]["units"].get(r["segment_id"])
        if "need" not in r:
            assert pred is None and not {"observed_methods", "detail", "grades", "history"} & r.keys()
            continue
        assert not r["approved_options"] and not r["need"]["released"]
        assert r["need"]["decision_age"] == "date_needed" and r["need"]["design_age"] == "expired"
        assert r["need"]["time_trigger"]["status"] == "verified_event_needed"
        assert pred["knowledge_kind"] == "model_prediction"
        assert all(h["evaluation_year"] < 2025 for h in r["history"])
        if r["status"] == "pci_fallback":
            assert pred["methods"] == {} and list(pred["bands"]) == ["pci_standard"]
        else:
            assert len(pred["methods"]) == 6
    d = next(x for x in state["evidence"]["directions"] if x["inspection_id"] == "INSP_030089")
    assert "overlap_withheld" in d["hold"] and "mqi" not in d
    assert sum(not r["need"]["missing_history_years"] for r in state["observed"] if "need" in r) == 4210


def test_independent_raw_sql_replay(network):
    # Three-valued SQL against PQI and exact PCI spatial keys, without the H2 evaluator or paired ID.
    _, state, *_ = network
    def expression(op):
        return f"""(p.pci_standard>=90 AND p.rqi>=90 AND p.rdi>=80 AND p.sri<75)
          OR (p.pci_standard>=90 AND p.rqi>=85 AND p.rqi{op}90 AND p.rdi>=80 AND p.rdi{op}90)
          OR (p.pci_standard>=90 AND p.rqi>=85 AND p.rqi{op}90 AND p.rdi>=90 AND p.sri<75)
          OR (p.pci_standard>=85 AND p.pci_standard{op}90 AND p.rqi>=85 AND p.rdi>=80)"""
    sql = f"""
        SELECT b.segment_id, p.pwi, ({expression('<')}), ({expression('<=')}),
               i.source_record_id, coalesce(d.positive, 0), coalesce(d.patches, 0)
        FROM read_parquet(?) b JOIN inspections p ON b.source_record_id=p.source_record_id
        JOIN inspections i ON (i.route_id,i.direction_code,i.lane_code,i.start_stake_m,i.end_stake_m,i.evaluation_year)
            =(p.route_id,p.direction_code,p.lane_code,p.start_stake_m,p.end_stake_m,p.evaluation_year)
        LEFT JOIN (SELECT inspection_id, countif(NOT is_patch_trace AND measured_value>0) AS positive,
                   countif(is_patch_trace AND measured_value>0) AS patches FROM distress_records GROUP BY 1) d
            ON d.inspection_id=i.inspection_id
        WHERE p.source_table_type='PQI' AND p.evaluation_year=2025 AND i.source_table_type='asphalt_PCI'"""
    with duckdb.connect(str(ROOT / CFG["database"]), read_only=True) as db:
        raw = db.execute(sql, [str(ROOT / "data/prediction_v2/operational_2025_v2.parquet")]).fetchall()
    actual = {r["segment_id"]: r for r in state["observed"] if "need" in r}
    for sid, pwi, half_open, closed, ref, positive, patches in raw:
        assert pwi is None
        result = "endpoint_review" if half_open != closed else {True: "yes", False: "no", None: "unknown"}[closed]
        r = actual.pop(sid)
        assert r["need"]["preventive_reference"]["status"] == result
        assert (r["detail"]["source_record_id"], r["detail"]["distress_item_count"],
                r["detail"]["patch_trace_item_count"]) == (ref, positive, patches)
        assert ("repair_inspection" in r["need"]["actions"]) == (positive > 0)
    assert not actual


def test_sheet_totals_and_crossed_decisions(network):
    bound, state, directory, *_ = network
    def read(name):
        with (directory / name).open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    assert len(read("calendar.csv")) == 408 * 7
    repairs = read("repairs.csv")
    assert len(repairs) == 1215 and all(float(d["原检测数量"]) > 0 and not d["核定维修量"] for d in repairs)
    assert len({d["单元ID"] for d in repairs}) == 1086
    assert len(read("candidates.csv")) == 389 * 6
    assert len(read("review.csv")) == 53
    selected = [r for r in state["observed"] if "preventive_review" in r.get("need", {}).get("actions", [])]
    assert Counter(len(r["conditional_options"]) for r in selected) == {4: 191, 1: 120, 5: 77}
    assert sum("rehab_review" in r["need"]["actions"] for r in selected) == 264
    s51 = next(r for r in state["observed"] if r["segment_id"] == "S51_YUNLUO_DOWN_B_57200_57302")
    assert s51["need"]["observed"]["rqi"] == 95.42 and s51["need"]["observed"]["sri"] is None
    assert s51["need"]["preventive_reference"]["missing"] == ["sri_or_pwi"]
    special = next(r for r in selected if "safety_recheck" in r["need"]["actions"])
    assert explain(ROOT, special, bound["policy"])["investigation"]["first"] == "safety_recheck"


def test_human_receipt_does_not_approve_and_replay_is_idempotent(network):
    bound, st, _, db, _ = network
    task = st["tasks"][0]
    ctx = bound["ctx"]
    current = task_action(ctx, db, 1, task, "status")
    assert current.phase == "awaiting_review"
    reply = ReviewReply(ticket_id=current.ticket.ticket_id, decision="return_for_check")
    returned = task_action(ctx, db, 1, task, "resume", reply)
    assert returned.phase == "returned" and task_action(ctx, db, 1, task, "resume", reply) == returned
    with pytest.raises(Rejected):
        task_action(ctx, db, 1, dict(task, members=[]), "resume", reply)
    assert st["audit"]["released"] == 0


def test_stale_or_wrong_scope_cannot_review(network):
    _, _, directory, *_ = network
    with pytest.raises(Rejected):
        h2_report.open_h2(ROOT, directory.name, "not-owner")
    with pytest.raises(Rejected):
        h2_report.open_h2(ROOT, "../" + directory.name, ACTOR)
    sheet = directory / "review.csv"
    original = sheet.read_bytes()
    try:
        sheet.write_bytes(original + b"tamper")
        with pytest.raises(Rejected, match="h2_report_changed"):
            h2_report.open_h2(ROOT, directory.name, ACTOR)
    finally:
        sheet.write_bytes(original)


def test_bad_joint_band_cannot_use_marginal_or_observation(network):
    bound, _, _, _, client = network
    sid = "G0422_XINBO_DOWN_B_836598_836700"
    with (bound["directory"] / "units.jsonl").open() as f:
        unit = next(r for r in map(json.loads, f) if r["segment_id"] == sid)
    item = _read(client, "prediction/query", segment_id=sid, as_of_year=2025, limit=1,
                 evaluation_limit=0, maintenance_stage="preventive")["items"][0]
    for mutate in ("joint_lo", "joint_hi", "point"):
        other = deepcopy(item)
        other["model_predictions"]["sri"][mutate] = None
        with pytest.raises(Rejected, match="invalid_forecast_interval"):
            forecast_item(other, unit, bound["registry"], bound["scoped"])
    with pytest.raises(Rejected, match="forecast_binding_mismatch"):
        forecast_item(item, dict(unit, source_record_id="other"), bound["registry"], bound["scoped"])


def test_forecast_outage_keeps_measured_work_only(network, tmp_path):
    bound, st, *_ = network

    class Offline:
        def get(self, path):
            from httpx import Response
            return Response(503)

    offline = h2.build(ROOT, Offline(), bound, tmp_path / "offline.sqlite3")
    assert offline["forecast"] == dict(status="s1_unavailable", units={}, pages=0, api_checks=0)
    assert offline["observed"] == st["observed"] and offline["tasks"] == st["tasks"]
    assert offline["audit"]["forecast_comparisons"] == 0


def test_partial_or_contaminated_records_fail_before_ticketing(network):
    bound, st, *_ = network
    obs = st["observed"]
    with pytest.raises(Rejected, match="incomplete_h2_coverage"):
        h2.verify(obs[:-1], st["forecast"], st["evidence"], bound)
    lead = next(r for r in obs if "need" in r)
    held = next(r for r in obs if r["status"] == "quality_blocked")
    for row, field, code in ((held, {"need": {}}, "withheld_evidence_leak"),
                            (lead, {"approved_options": ["anything"]}, "unverified_release")):
        bad = [dict(r, **field) if r is row else r for r in obs]
        with pytest.raises(Rejected, match=code):
            h2.verify(bad, st["forecast"], st["evidence"], bound)


def test_screening_records_boundaries_independently_of_site_gaps(network):
    _, state, *_ = network
    methods = [v for f in state["forecast"]["units"].values() for v in f["methods"].values()]
    assert any(v["boundaries"] and v["gaps"] and v["status"] == "insufficient_data" for v in methods)
    assert all(not set(v["boundaries"]) & set(v["gaps"]) for v in methods)
    assert Counter(v["status"] for v in methods) == {"insufficient_data": 51797, "certain_trigger": 7}
    assert state["audit"]["measured_verdicts"] == {"insufficient_data": 79854, "certain_trigger": 4686}

