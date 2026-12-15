"""H1 → H2 → H3 against the released network. Only temporary packages and reviews are written."""

from collections import Counter
from copy import deepcopy
import csv
from datetime import date
from decimal import Decimal
import json
from xml.etree import ElementTree
from zipfile import ZipFile

import duckdb
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel
import pytest

pytest.importorskip("langgraph.checkpoint.sqlite", reason="H3 uses environments/agent")
pytest.importorskip("catboost", reason="upstream S1 needs the prediction extra")

from pavement_knowledge.agent import h1, h1_report, h2, h2_report, h3, h3_report, quantities
from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.investment_review import investigate, task_action
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2 import ROOT, CFG
from pavement_knowledge.prediction_v2.decision_api import create_decision_app

HOST = "h3-tests"


@pytest.fixture(scope="module")
def network(tmp_path_factory):
    out = tmp_path_factory.mktemp("a3")
    with pytest.MonkeyPatch.context() as patch:
        for report, prefix in ((h1_report, "h1"), (h2_report, "h2"), (h3_report, "h3")):
            patch.setattr(report, "REPORTS", out / prefix)
        with duckdb.connect(str(ROOT / CFG["database"]), read_only=True) as db:
            routes = tuple(r for r, in db.execute("SELECT route_id FROM routes").fetchall())
        with TestClient(create_decision_app()) as client:
            session = h1.local_session(ROOT, HOST, routes, date(2026, 12, 12))
            h1_report.publish(ROOT, session, h1.build(ROOT, client, session, out / "h1.sqlite3"))
            parent = h2.bind(ROOT, session.run_id, HOST, 1)
            upstream = h2_report.publish(ROOT, parent, h2.build(ROOT, client, parent, out / "h2.sqlite3"))
        bound = h3.bind(ROOT, upstream.name, HOST, 1)
        db = out / "h3.sqlite3"
        state = h3.build(ROOT, bound, db)
        folder = h3_report.publish(ROOT, bound, state)
        yield bound, state, folder, db


def test_network_and_lineage(network):
    bound, state, out, _ = network
    audit = state["audit"]
    assert (audit["projects"], audit["options"], audit["lane_m"]) == (388, 1269, 38873)
    assert (audit["checked_area_m2"], audit["roadbed_m2"], audit["eligible_roadbed"]) == (145773.75, 116523.75, 310)
    assert (audit["matched_prices"], audit["reference_trials"]) == (924, 724)
    assert audit["priced_choices"] == {"0": 78, "1": 103, "3": 207}
    assert (audit["traffic_sections_mapped"], audit["structure_boundaries"]) == (164, 46)
    assert audit["forecast_status"] == "ok" and audit["forecast_crossings"] == 929
    assert (audit["road_km"], audit["bridge_m"], audit["tunnel_m"]) == ("656.978", 199455, 40331)
    assert (audit["structure_rows"], audit["repair_items"], audit["calendar_windows"]) == (1175, 1215, 2856)
    assert len(state["tasks"]) == len(state["tickets"]) == 47
    assert not any(audit[k] for k in ("released", "ranked", "approved_costs", "benefit_estimates"))
    assert state["limitations"]["economics"]["pbi_benefit"] is None
    assert state["limitations"]["available_yuan"] is None
    with (out / "projects.jsonl").open() as stream:
        assert list(map(json.loads, stream)) == state["projects"]
    for p in state["projects"]:
        assert p["h2_tasks"] and p["h1_tasks"] and not p["released"] and p["mri"] is None
        assert p["measurement"]["area_locator"].endswith(str(p["measurement"]["source_locator"].split("!R")[-1]))
        assert "pbi_bump" in p["condition"] and "pbi_benefit" not in p["condition"]
        assert all(not o["released"] and o["approved_quantity"] is None for o in p["options"])
        if p["area_gaps"]:
            assert all(o["main_trial"] is None for o in p["options"])
    assert h3_report.publish(ROOT, bound, state) == out
    assert h3_report.open_h3(ROOT, out.name, HOST)[2]["audit"] == audit


def test_independent_sql_and_original_docx(network):
    bound, state, out, _ = network
    # Rebuild the geometry directly from raw, direction-level intervals, without the mapping table.
    sql = """
      SELECT s.segment_id, cast(json_extract_string(r.raw_values_json,'面积(㎡)') AS DECIMAL(18,2)),
             count(p.structure_id), bool_and(p.structure_category='subgrade' AND NOT p.has_thickness_conflict
              AND p.start_stake_m <= s.start_stake_m AND p.end_stake_m >= s.end_stake_m
              AND p.structure_layer_type=json_extract_string(r.raw_values_json,'结构层类型'))
      FROM segment_master s JOIN inspections i ON (i.route_id,i.direction_code,i.lane_code,i.start_stake_m,i.end_stake_m)
           =(s.route_id,s.direction_code,s.lane_code,s.start_stake_m,s.end_stake_m)
      JOIN source_records r ON r.source_record_id=i.source_record_id
      JOIN pavement_structures p ON p.route_id=s.route_id AND p.direction_code=s.direction_code
           AND p.start_stake_m<s.end_stake_m AND p.end_stake_m>s.start_stake_m
      WHERE i.evaluation_year=2025 AND i.source_table_type='asphalt_PCI' AND s.segment_id IN (SELECT unnest(?))
      GROUP BY 1,2"""
    projects = {p["segment_id"]: p for p in state["projects"]}
    with duckdb.connect(str(ROOT / CFG["database"]), read_only=True) as db:
        data = db.execute(sql, [list(projects)]).fetchall()
    assert len(data) == len(projects)
    for sid, area, n, road in data:
        p = projects[sid]
        assert Decimal(str(p["measurement"]["area_m2"])) == area
        assert (not p["area_gaps"]) == (n == 1 and road)
        for o in p["options"]:
            ref = o["cost_ref_id"]
            if o["main_trial"]:
                assert ref in ("CREF_009", "CREF_011", "CREF_017")
                lo, hi = {"CREF_009": (85, 85), "CREF_011": (50, 90), "CREF_017": (65, 70)}[ref]
                assert Decimal(o["main_trial"]["low_yuan"]) == area*lo
                assert Decimal(o["main_trial"]["high_yuan"]) == area*hi
    with ZipFile(ROOT / bound["policy"]["price_source"]["path"]) as z:
        tables = ElementTree.fromstring(z.read("word/document.xml")).findall(".//{*}tbl")
    for table, col, text in ((0, 2, "沥青路面加铺：1.0cm的85元/m2"), (0, 4, "50~90元/m2"), (2, 2, "2cm的65-70元/m2")):
        cell = tables[table].findall("./{*}tr")[5].findall("./{*}tc")[col]
        assert text in "".join(cell.itertext())
    totals = json.loads((out / "prices.json").read_text())["by_method"]
    assert totals["TRT_HOT_IN_PLACE_RECYCLING"]["high_yuan"] == "10487137.50"
    assert totals["TRT_HIGH_TOUGHNESS_ULTRA_THIN"]["low_yuan"] == "6598125.00"
    assert totals["TRT_NOVACHIP"]["low_yuan"] == "5045625.00"
    assert totals["TRT_MICRO_SURFACING"]["low_yuan"] is totals["TRT_OGFC_10"]["high_yuan"] is None
    shared = json.loads((out / "prices.json").read_text())["common_scope"]
    assert len(shared) == 3 and {r["trials"] for r in shared.values()} == {207}
    assert {r["area_m2"] for r in shared.values()} == {77625}
    assert shared["TRT_HOT_IN_PLACE_RECYCLING"]["low_yuan"] == "3881250.00"
    assert shared["TRT_HOT_IN_PLACE_RECYCLING"]["high_yuan"] == "6986250.00"


def test_exported_sheets_and_special_interval(network):
    _, state, out, _ = network
    def read(name):
        with (out / name).open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    assert len(read("projects.csv")) == 388 and len(read("options.csv")) == 1269
    assert all(r["核准金额元"] == "" for r in read("fees.csv"))
    assert Counter(r["主体参考价顺序"] for r in read("sensitivity.csv")) == {"可能翻转": 414, "区间分离": 207}
    assert len(read("adjacent.csv")) == 29 and state["audit"]["adjacent_members"] == 79
    assert not quantities.contiguous(state["projects"])
    p = next(r for r in state["projects"] if r["segment_id"] == "G2518_YUNLUO_DOWN_B_345800_345928")
    assert p["lane_m"] == 128 and p["measurement"]["area_m2"] == 480
    assert p["options"][0]["main_trial"] == dict(low_yuan="24000.00", high_yuan="43200.00")


def test_forged_data_and_scope_fail_closed(network):
    bound, state, out, _ = network
    with pytest.raises(Rejected, match="invalid_run_id"):
        h3_report.open_h3(ROOT, "../", HOST)
    with pytest.raises(Rejected):
        h3_report.open_h3(ROOT, out.name, "wrong-principal")
    with pytest.raises(Rejected, match="invalid_revision"):
        h3.bind(ROOT, bound["version"]["h2_id"], HOST, False)
    path = out / "options.csv"
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"altered")
        with pytest.raises(Rejected, match="h3_report_changed"):
            h3_report.open_h3(ROOT, out.name, HOST)
        with pytest.raises(Rejected, match="existing_report_differs"):
            h3_report.publish(ROOT, bound, state)
    finally:
        path.write_bytes(original)
    patch = deepcopy(bound)
    patch["ctx"] = patch["ctx"].model_copy(update=dict(allowed_routes=("G0422_XINBO",)))
    with pytest.raises(Rejected, match="outside_scope"):
        quantities.candidates(patch)
    modified = deepcopy(state["projects"])
    modified[0]["options"][0]["approved_cost_yuan"] = 1
    with pytest.raises(Rejected, match="unverified_price_release"):
        h3.reconcile(modified, state["daily"]["accounts"], state["adjacent"], bound)


@pytest.mark.parametrize("patch", [dict(pavement_type="cement"), dict(review_status="pending_review"),
                                    dict(normalized_unit_status="unknown"), dict(price_min=0), dict(file_sha256="x")])
def test_no_price_substitution(network, patch):
    bound, state, *_ = network
    data = deepcopy(list(state["prices"].values()))
    data[0].update(patch)
    with pytest.raises(Rejected, match="price_reference_mismatch"):
        quantities.price_index(bound["policy"]["price_source"], data)


def test_isolated_review_restore_and_explicit_ack(network):
    bound, state, _, db = network
    task, ctx = state["tasks"][0], bound["ctx"]
    pending = task_action(ctx, db, 1, task, "status")
    assert pending.phase == "awaiting_review"
    wrong = ReviewReply(ticket_id="0"*64, decision="acknowledge_gap")
    with pytest.raises(Rejected, match="wrong_ticket"):
        task_action(ctx, db, 1, task, "resume", wrong)
    reply = ReviewReply(ticket_id=pending.ticket.ticket_id, decision="return_for_check")
    first = task_action(ctx, db, 1, task, "resume", reply)
    assert first.phase == "returned" and task_action(ctx, db, 1, task, "resume", reply) == first
    with pytest.raises(Rejected, match="permission_denied"):
        task_action(ctx.model_copy(update=dict(role="A2")), db, 1, task)
    assert not any(r["released"] for r in state["projects"])


def test_forecast_is_not_a_source_of_quantities(network):
    bound, state, *_ = network
    p = deepcopy(state["projects"][0])
    assert p["forecast"]["knowledge_kind"] == "model_prediction"
    h3._link_forecasts({**bound, "audit": {"forecast_status": "s1_unavailable"}}, [p])
    assert p["forecast"] is None and p["options"] == state["projects"][0]["options"]
    p["score_source"] = "mismatched"
    with pytest.raises(Rejected, match="wrong_forecast_source"):
        h3._link_forecasts(bound, [p])


def test_bounded_llm_cannot_price_or_approve(network):
    projects = network[1]["projects"]
    safe = next(p for p in projects if "safety_recheck" in p["actions"])
    simple = next(p for p in projects if "rehab_review" not in p["actions"] and not p["area_gaps"])
    def model(**kw):
        data = dict(issue_id="Q1", revision=1, evidence_refs=["E1"], option_id="C2")
        return FakeListChatModel(responses=[json.dumps({**data, **kw})])
    assert investigate(ROOT, safe, model())["first"] == "h2_safety_recheck"
    assert investigate(ROOT, simple, model()) == dict(first="price", reason="model")
    assert investigate(ROOT, simple, model(option_id="approve"))["reason"] == "unauthorized_proposal"
    assert investigate(ROOT, simple, model(evidence_refs=["E2"]))["first"] == "defer"
    assert investigate(ROOT, simple, model(price=50))["reason"] == "invalid_proposal"
    assert not any(p["released"] for p in projects)
