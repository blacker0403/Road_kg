"""Second review: distinguish executed decision constraints from nominal requests."""
import json

import pytest

from pavement_knowledge.agent_v5 import regional_library
from pavement_knowledge.agent_v6.guardrails import CompletionGate
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState
from pavement_knowledge.agent_v6.status_bar import refresh
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from test_aci_tools import checked
from test_audit_facts import registry
from test_audit_planning import regional
from test_s01_replay_loop import calls, finish

PLAN = "generate_maintenance_plan"
FORECAST = "run_performance_forecast"
COMPARE = "compare_scenarios_and_sensitivity"


@pytest.fixture
def policy(regional, monkeypatch):
    overrides = {}
    def build(manager, meta, horizon, route, *, metric, strategy, investment_yuan):
        total = investment_yuan if investment_yuan is not None else 500000
        sid = manager.units(meta.project_id).iloc[0].segment_id
        data = dict(metric=metric or "PQI", horizon=horizon, parameters={"planning": {"strategy": strategy or "quality"}},
                    total_yuan=total, spend_yuan=total * 0.6, demand_count=1, scheduled_sections=1, counts={},
                    selected_available=True, solver_status="optimal", issue=None, unit_count=12,
                    support={"projected_units": 12, "score_units": 12})
        return data | overrides, [dict(segment_id=sid, priority_rank=1, status="拟安排")]

    monkeypatch.setattr(regional_library, "build", build)
    return overrides


def execute(rt, tool, args, kind, *, text="继续", scope=None):
    rt.transport = OfflineMockTransport([calls(("c", tool, args)), finish("候选结果可查。", kind)])
    return rt.run_turn(text, required=[kind], scope=scope)


@pytest.mark.parametrize("reverse", [False, True])
def test_joint_delivery_matches_shared_origin_and_kind_specific_constraints(regional, policy, tmp_path, reverse):
    jobs = [("f", FORECAST, {"scope": {"metric": "PCI"}, "decay_model": "markov"}),
            ("p", PLAN, {"scope": {"metric": "PQI"}, "strategy": "economy", "budget_yuan": 500000})]
    if reverse:
        jobs.reverse()
    model = OfflineMockTransport([calls(jobs[0]), calls(jobs[1]), finish("已列出两份成果。", "forecast", "plan")])
    rt = AgentV6Runtime(regional.adapter, tmp_path / "joint", model)
    result = rt.run_turn("五年预测和养护方案", scope={"route": "G1", "as_of_year": 2025})
    assert result.delivery_status != "incomplete" and not result.state.missing_deliverables
    assert all(r.deliverable for r in result.state.artifact_ledger)
    assert not rt.gate.check(json.dumps(dict(answer="见附件", deliverables=["forecast", "plan"],
        artifact_ids=[r.artifact_id for r in result.receipts])), result.state)[1]
    rt.transport = OfflineMockTransport()
    combined = rt.run_turn("同时给出五年预测和养护方案。")
    assert {r.artifact_kind for r in combined.receipts} == {"forecast", "plan"}
    assert not combined.gate_failures and combined.delivery_status != "incomplete"


def test_budget_and_decay_supersede_only_their_own_delivery(regional, policy, tmp_path):
    rt = AgentV6Runtime(regional.adapter, tmp_path / "scenarios", OfflineMockTransport())
    for name, key, values, kind in [(PLAN, "budget_yuan", (500000, 600000), "plan"),
                                    (FORECAST, "decay_model", ("markov", "exponential"), "forecast")]:
        pair = [execute(rt, name, {key: v}, kind).receipts[0] for v in values]
        for r, v in zip(pair, values):
            assert rt.artifacts.meta("test", r.artifact_id).scope_summary[key] == v
        ledger = {e.artifact_id: e for e in rt.state.artifact_ledger}
        assert ledger[pair[0].artifact_id].status == "superseded" and not ledger[pair[0].artifact_id].deliverable
        assert ledger[pair[1].artifact_id].deliverable
        assert rt.gate.check(json.dumps(dict(answer="采用旧结果", artifact_ids=[pair[0].artifact_id],
                                              deliverables=[kind])), rt.state)[1]
        assert checked(rt.registry, "inspect_artifact", artifact_id=pair[0].artifact_id).ok
        assert checked(rt.registry, COMPARE, artifact_ids=[r.artifact_id for r in pair]).ok
    refresh(rt.state, rt.artifacts.list("test"))
    assert sorted(e.artifact_kind for e in rt.state.artifact_ledger if e.deliverable) == [
        "comparison", "comparison", "forecast", "plan"]


@pytest.mark.parametrize("field", ["projected_units", "score_units"])
def test_nominal_five_year_plan_needs_real_projection_and_score_support(regional, policy, field, tmp_path):
    policy["support"] = dict({"projected_units": 12, "score_units": 12}, **{field: 0})
    r = checked(regional, PLAN)
    assert r.preview and r.status == "partial" and r.metrics["plan_level"] == "L1"
    assert r.metrics["support"][field] == 0 and any(field in i.code for i in r.issues)
    meta = regional.store.meta("regional", r.artifact_id)
    state = SessionState(session_id="regional", active_scope=ScopeBinding(**meta.scope_summary),
                         **regional.binding, required=["plan"], requested_horizon=5)
    refresh(state, [meta])
    gate = CompletionGate(regional.store)
    assert gate.check(json.dumps(dict(answer="五年方案已完成", deliverables=["plan"], horizon_years=5)), state)[1]
    assert not gate.check(json.dumps(dict(answer="仅有初筛清单", deliverables=["plan"], plan_level="L1")), state)[1]
    rt = AgentV6Runtime(regional.adapter, tmp_path / "partial", OfflineMockTransport())
    limited = rt.run_turn("请生成五年养护方案。")
    assert limited.delivery_status == "partial" and "L1" in limited.answer and not limited.gate_failures


def test_unavailable_solver_preserves_issue_without_fictitious_spend_or_slope(regional, policy):
    good = checked(regional, PLAN, budget_yuan=500000)
    policy.update(selected_available=False, issue="strategy_unavailable", solver_status="infeasible", spend_yuan=0)
    bad = checked(regional, PLAN, budget_yuan=600000)
    assert bad.metrics["selected_available"] is False and bad.metrics["issue"] == "strategy_unavailable"
    assert bad.status == "partial" and bad.metrics["solver_status"] == "infeasible" and bad.metrics["spend_yuan"] is None
    assert "strategy_unavailable" in {i.code for i in bad.issues}
    diff = checked(regional, COMPARE, artifact_ids=[good.artifact_id, bad.artifact_id])
    assert diff.status == "partial" and diff.preview[0]["sensitivity"] == {}
    assert "spend_yuan" not in diff.preview[0]["delta"] and "不可用" in diff.preview[0]["note"]


def test_sensitivity_uses_effective_project_funds_and_skips_budget_free_rankings(regional, policy, tmp_path):
    default = checked(regional, PLAN)
    changed = checked(regional, PLAN, budget_yuan=600000)
    assert default.metrics["requested_budget_yuan"] is None and default.metrics["effective_budget_yuan"] == 500000
    diff = checked(regional, COMPARE, artifact_ids=[default.artifact_id, changed.artifact_id]).preview[0]
    assert diff["delta_parameter"] == 100000 and diff["sensitivity"]["spend_yuan"] == pytest.approx(0.6)
    s03 = registry(tmp_path / "s03", "标准PCI\nG1,上行,1,0,100,2025,沥青,92")
    plans = [checked(s03, PLAN, budget_yuan=b) for b in (500000, 600000)]
    assert [r.metrics["requested_budget_yuan"] for r in plans] == [500000, 600000]
    assert all(r.metrics["effective_budget_yuan"] is None for r in plans)
    diff = checked(s03, COMPARE, artifact_ids=[r.artifact_id for r in plans]).preview[0]
    assert not diff["sensitivity"] and diff["delta_parameter"] is None


def test_budget_only_continuation_inherits_strategy_and_library_years(regional, policy, tmp_path):
    rt = AgentV6Runtime(regional.adapter, tmp_path / "resume", OfflineMockTransport())
    execute(rt, PLAN, {"strategy": "economy", "library_years": 1, "budget_yuan": 500000}, "plan")
    execute(rt, FORECAST, {"horizon_years": 5}, "forecast")
    rt = AgentV6Runtime(regional.adapter, tmp_path / "resume", OfflineMockTransport())
    result = execute(rt, PLAN, {"budget_yuan": 600000}, "plan")
    assert result.receipts[0].metrics["strategy"] == "economy" and result.receipts[0].metrics["horizon_years"] == 1
    result = execute(rt, PLAN, {"strategy": "quality", "library_years": 5}, "plan")
    assert result.receipts[0].metrics["strategy"] == "quality" and result.receipts[0].metrics["horizon_years"] == 5


@pytest.mark.parametrize("bound,executed", [("year", "as_of_year"), ("as_of_year", "year")])
def test_host_origin_aliases_match_without_widening_measured_queries(regional, policy, tmp_path, bound, executed):
    rt = AgentV6Runtime(regional.adapter, tmp_path / "aliases", OfflineMockTransport())
    for tool, kind in ((FORECAST, "forecast"), (PLAN, "plan"), ("screen_treatments_and_voi", "screening")):
        result = execute(rt, tool, {"scope": {executed: 2025}}, kind, scope={bound: 2025})
        assert not result.gate_failures and result.delivery_status != "incomplete"
    raw = checked(regional, "query_measured_records", scope={"year": 2025})
    assert raw.metrics["record_count"] == 12
    assert checked(regional, "query_measured_records", scope={"as_of_year": 2025}).metrics["record_count"] == 36


def test_scope_expansion_prefers_explicit_five_years_to_inherited_one(regional, tmp_path):
    rt = AgentV6Runtime(regional.adapter, tmp_path / "expand", OfflineMockTransport())
    execute(rt, FORECAST, {"horizon_years": 1}, "forecast", scope={"route": "G1"})
    rt.transport = OfflineMockTransport()
    result = rt.run_turn("将范围扩大到全部路段，改为五年")
    assert result.state.requested_horizon == 5 and result.state.active_scope.horizon_years == 5
    assert not result.gate_failures and result.delivery_status != "incomplete"
