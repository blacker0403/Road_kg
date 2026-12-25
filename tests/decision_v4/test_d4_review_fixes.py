"""D4 snapshot integration regressions for review-astra cx_my2vs6s2_7bc41c."""
import json
from shutil import copytree
import subprocess
import sys

import pytest

from pavement_knowledge.agent_v5 import ROAD
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.guardrails import CompletionGate
from pavement_knowledge.agent_v6.schemas import DecisionV4Metrics, ScopeBinding, SessionState, TurnResult
from pavement_knowledge.agent_v6.status_bar import refresh
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import _check_egress, sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.verifiers import ResponseFidelityVerifier, VerificationContext
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v4 import OUT, ROOT, load_config
from pavement_knowledge.decision_v4.dynamic_sectional_milp import D2, verify_d1
from pavement_knowledge.decision_v4.lcca_v4 import materialize
from pavement_knowledge.decision_v4.selector_v4 import FORECAST, RELEASE, load_snapshot
from scripts.decision_v4.run_decision_v4 import verify_d2

PLAN = "generate_maintenance_plan"


@pytest.fixture
def registry(tmp_path):
    adapter = DomainAdapter("workspace", tmp_path/"projects", ROAD, decision_version="v4")
    return ToolRegistry(adapter, ArtifactStore(tmp_path/"state"), "review")


def test_local_unit_veto_and_interval_cost(registry):
    view = load_snapshot(5)
    row = next(r for r in view.rows if (r["start_m"], r["end_m"]) == (836800, 837200))
    units = row["unit_allocations"]
    assert [u["segment_id"] for u in units] == row["segment_ids"]
    assert [u["allocated_yuan"] for u in units] == [20750, 14250, 14250, 14250]
    assert sum(u["allocated_yuan"] for r in view.rows for u in r["unit_allocations"]) == view.metrics["spend_yuan"]

    def confirm(scope, kind="rejected_treatment", **payload):
        event = registry.memory.propose_project_memory(
            source_session_id=registry.session_id, source_turn=1, scope_summary=scope, kind=kind,
            payload=payload or dict(treatment_id=row["method_id"], reason_code="review", engineering_reason="test"))
        registry.memory.confirm_memory(event.event_id, "fixture")
        return event.event_id

    interval = {k: units[1][k] for k in ("route", "direction", "lane", "start_m", "end_m")}
    confirm(interval | {"route": "S6_HEHUIGUAN"})
    confirm(interval | {"lane": "X"})
    confirm(interval | {"start_m": 837200, "end_m": 837300})
    assert not registry.memory.state().check_plan_against_memory(dict(allocations=[row]))
    assert not registry.call(PLAN, {}).issues
    hit = confirm({"segment_id": units[2]["segment_id"]})
    overlap = confirm(interval)
    budget = confirm(interval, "annual_budget_cap", budget_yuan=14249, fiscal_year=row["year"], horizon_years=1)
    hints = registry.memory.state().check_plan_against_memory(dict(allocations=view.rows))
    assert {h["event_id"] for h in hints if h["code"] == "rejected_treatment"} == {hit, overlap}
    assert [h["over_yuan"] for h in hints if h["event_id"] == budget] == [1]
    r = registry.call(PLAN, {})
    assert {i.code for i in r.issues} == {"rejected_treatment", "budget_exceeded"}


@pytest.mark.parametrize("years,budget", [(1, 5000000), (5, 20000000)])
def test_pending_review_is_separate_from_pricing(registry, years, budget):
    receipt = registry.call(PLAN, dict(library_years=years, budget_yuan=budget))
    public = sanitize_receipt_for_egress(receipt)
    assert public.ok and public.status == "complete" and public.metrics["advisory_only"]
    rows = registry.store.read(registry.session_id, receipt.artifact_id)
    assert len(rows) == public.metrics["scheduled_sections"]
    assert public.metrics["effective_budget_yuan"] == public.metrics["budget_yuan"] == budget
    assert public.metrics["pricing_level"] == public.metrics["plan_level"] == "L2"
    assert public.metrics["l2_missing"] == sorted({k for r in rows for k in r["l2_missing"]})
    for r in [public.metrics, *rows, *public.preview, *(o for r in public.preview for o in r["options"])]:
        assert r["l2_verified"] is False and r["l2_missing"] and r["normative_review_status"] == "pending_review"
    for k in ("route", "section", "lane", "direction", "start_m", "end_m", "segment_ids", "unit_allocations"):
        assert k in rows[0] and f'"{k}":' not in public.model_dump_json()
    assert rows[0]["segment_ids"][0] not in public.model_dump_json()
    for change in (dict(effective_budget_yuan=budget+1), dict(spend_yuan=1), dict(l2_verified=True),
                   dict(total_cost_yuan=budget+1, spend_yuan=budget+1), dict(forecast_backed=1)):
        with pytest.raises(ValueError):
            DecisionV4Metrics.model_validate(public.metrics | change)
    public.preview[0]["options"][0]["l2_missing"] = ["/private/tmp/secret"]
    with pytest.raises(ValueError):
        sanitize_receipt_for_egress(public)


def test_forecast_support_depends_on_pinned_prediction(tmp_path):
    root = copytree(RELEASE, tmp_path/"copy")
    path = root/"manifest.json"
    doc = json.loads(path.read_text())
    del doc["inputs_sha256"][FORECAST]
    path.write_text(json.dumps(doc))
    view = load_snapshot(5, 10000000, root=root)
    assert view.rows and view.metrics["forecast_backed"] is False
    assert view.metrics["effective_budget_yuan"] == 10000000
    assert all(r["l2_missing"] for r in view.rows)


def test_five_year_gate_and_response_fidelity(registry, tmp_path):
    r = registry.call(PLAN, dict(library_years=5, decay_model="modified_s", budget_yuan=20000000))
    assert r.ok and r.metrics["forecast_backed"] is True and r.metrics["decay_model"] == "modified_s"
    sid, store = registry.session_id, registry.store
    meta = store.meta(sid, r.artifact_id)
    state = refresh(SessionState(session_id=sid, turn=1, step=1, active_scope=ScopeBinding(**meta.scope_summary),
                                 requested_horizon=5, required=["plan"], **registry.binding), [meta])
    gate = CompletionGate(store)
    claim = dict(answer="五年试排，预算2000万元，待核验。", deliverables=["plan"], artifact_ids=[r.artifact_id],
                 plan_level="L2", horizon_years=5, decay_model="modified_s", strategy="performance",
                 budget_yuan=20000000, spend_yuan=r.metrics["spend_yuan"])
    assert gate.check(json.dumps(claim), state) == (claim["answer"], "", False)
    assert gate.check(json.dumps(claim | dict(decay_model="markov")), state)[1]
    turn = TurnResult(answer=claim["answer"], state=state, receipts=[r], delivery_status="complete")
    wire = dict(turn=1, step=1, kind="response", body={})
    trace = dict(session_id=sid, turns=[turn.model_dump()], wire=[wire])
    ctx = VerificationContext(store, trace, {}, tmp_path, {}, {1: dict(kind="plan", plan_claim=True)})

    def failures(**changes):
        wire["body"]["content"] = json.dumps(claim | changes)
        return {f.code for f in ResponseFidelityVerifier().verify(ctx)}

    assert not failures()
    assert "false_completion" in failures(decay_model="exponential")
    assert "unsupported_claim" in failures(budget_yuan=5000000)


def test_filtered_sorted_plan_cursor(registry):
    r = registry.call(PLAN, {})
    args = dict(artifact_id=r.artifact_id, filters={"year": 2026}, sort_by="section_index", descending=True, limit=1)
    first = sanitize_receipt_for_egress(registry.call("inspect_artifact", args))
    assert first.pagination.total_rows == 39 and first.pagination.truncated
    assert first.pagination.next_args == args | dict(offset=1)
    second = registry.call("inspect_artifact", first.pagination.next_args)
    assert second.ok and second.preview[0]["section_index"] == first.preview[0]["section_index"] - 1
    assert second.pagination.next_args == args | dict(offset=2)
    assert sanitize_receipt_for_egress(second) == second
    _check_egress([dict(role="tool", content=second.model_dump_json())])
    assert not registry.call("inspect_artifact", args | dict(filters={"route": "S6_HEHUIGUAN"})).ok
    cursor = first.pagination.next_args
    first.pagination.next_args = cursor | dict(field="options", field_offset=0, field_limit=1, section_index=39)
    assert sanitize_receipt_for_egress(first) == first
    for change in (dict(filters={"start_m": 836800}), dict(filters={"method_id": "private"}),
                   dict(filters={"year": True}), dict(sort_by="segment_id"), dict(field="unit_allocations"),
                   dict(artifact_id="art_0000000000000000"), dict(offset=-1), dict(descending=1),
                   dict(limit=16), dict(row_char_offset=0)):
        first.pagination.next_args = cursor | change
        with pytest.raises(ValueError, match="cursor"):
            sanitize_receipt_for_egress(first)


def test_standalone_replay_is_isolated_and_bit_exact(tmp_path):
    command = [sys.executable, "-B", "-m", "pavement_knowledge.decision_v4.lcca_v4"]
    sealed = {p: (sha256(p), p.stat().st_mtime_ns) for folder in (OUT, D2) for p in folder.iterdir() if p.is_file()}
    refused = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert refused.returncode and "--output-dir" in refused.stderr
    alias = tmp_path/"alias"
    alias.symlink_to(OUT, target_is_directory=True)
    for target in (None, OUT, alias, alias/"extra", D2):
        with pytest.raises(ValueError, match="isolated"):
            materialize(target)
    isolated = tmp_path/"replay"
    subprocess.run([*command, "--output-dir", str(isolated)], cwd=ROOT, check=True)
    cfg = load_config()
    d1 = verify_d1(cfg)
    verify_d2(cfg, d1)
    actual = json.loads((isolated/"provenance.json").read_text())
    assert actual["code_sha256"].keys() == d1["code_sha256"].keys()
    assert all(sha256(ROOT/name) == digest for name, digest in actual["code_sha256"].items())
    assert actual["outputs_sha256"] == d1["outputs_sha256"]
    assert all(sha256(isolated/name) == digest for name, digest in d1["outputs_sha256"].items())
    assert all((sha256(p), p.stat().st_mtime_ns) == before for p, before in sealed.items())
