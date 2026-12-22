"""Planning claims and comparisons use the executed constraints of the archived run."""
import json

import pytest

from pavement_knowledge.agent_v5 import regional_library
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.guardrails import CompletionGate
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState
from pavement_knowledge.agent_v6.status_bar import refresh
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from test_aci_tools import checked, make_workspace
from test_s01_replay_loop import calls, finish


@pytest.fixture
def regional(tmp_path):
    root = tmp_path / "region"
    data = DomainAdapter("workspace", root, make_workspace(root))
    return ToolRegistry(data, ArtifactStore(tmp_path / "state"), "regional")


def test_zero_regional_demand_is_not_the_monitored_population(regional, monkeypatch):
    def no_demand(manager, meta, horizon, route, **kwargs):
        return dict(metric="PQI", parameters=meta.parameters.model_dump(), horizon=horizon, unit_count=12,
                    counts={}, scheduled_sections=0, demand_count=0, spend_yuan=0), []

    monkeypatch.setattr(regional_library, "build", no_demand)
    result = checked(regional, "generate_maintenance_plan", library_years=5)
    assert result.metrics["demand_count"] == 0 and result.metrics["monitored_count"] == 12
    assert result.metrics["plan_level"] == "L1" and result.metrics["horizon_years"] == 5
    rows = regional.store.read("regional", result.artifact_id)
    assert sorted(r["condition_ranking"] for r in rows) == list(range(1, 13))
    assert not any(r.get("status") == "demand_review" for r in rows)


def test_regional_policy_is_passed_to_build_and_bound_to_executed_scope(regional, monkeypatch):
    seen = []

    def build(manager, meta, horizon, route, *, metric, strategy, investment_yuan):
        seen.append((metric, strategy, horizon))
        sid = manager.units(meta.project_id).iloc[0].segment_id
        return (dict(metric=metric, parameters={"planning": {"strategy": strategy}}, horizon=horizon, counts={},
                     scheduled_sections=1, demand_count=1), [dict(segment_id=sid, priority_rank=1)])

    monkeypatch.setattr(regional_library, "build", build)
    for metric in ("PQI", "MQI"):
        result = checked(regional, "generate_maintenance_plan", scope={"metric": metric},
                         strategy="economy", library_years=1)
        assert seen[-1] == (metric, "economy", 1)
        meta = regional.store.meta("regional", result.artifact_id)
        for key, expected in (("metric", metric), ("strategy", "economy"), ("horizon_years", 1)):
            assert meta.scope_summary[key] == result.metrics[key] == expected
    assert not regional.call("query_measured_records", {"scope": {"metric": "MQI"}}).ok


def test_sensitivity_requires_one_effective_constraint_to_change(regional):
    def store(budget, *, strategy="quality", metric="PQI", years=5, decay="markov", route="G1"):
        scope = ScopeBinding(route=route, horizon_years=years, metric=metric)
        return regional.store.put("regional", turn=1, tool_name="generate_maintenance_plan", artifact_kind="plan",
            status="complete", knowledge_kind="decision_analysis", scope=scope, backend=regional.backend, **regional.binding,
            rows=[{"cost": budget / 2}], metrics=dict(budget_yuan=budget, spend_yuan=budget / 2,
            horizon_years=years, decay_model=decay, strategy=strategy, metric=metric)).artifact_id

    base = store(1000)
    one = checked(regional, "compare_scenarios_and_sensitivity", artifact_ids=[base, store(2000)])
    assert one.preview[0]["sensitivity"]["spend_yuan"] == 0.5
    for change in (dict(strategy="economy"), dict(years=1), dict(metric="PCI"), dict(decay="piecewise")):
        multi = checked(regional, "compare_scenarios_and_sensitivity", artifact_ids=[base, store(2000, **change)])
        row = multi.preview[0]
        assert row["sensitivity"] == {} and row["delta"]["spend_yuan"] == 500
        assert row["note"] and "多因素" in row["note"] and multi.status == "partial"
    assert not regional.call("compare_scenarios_and_sensitivity", {"artifact_ids": [base, store(2000, route="G2")]}).ok


def test_runtime_tracks_plan_and_forecast_horizons(regional, tmp_path):
    model = OfflineMockTransport([
        calls(("short", "generate_maintenance_plan", {"library_years": 1})),
        finish("生成了结果。", "plan"),
    ])
    rt = AgentV6Runtime(regional.adapter, tmp_path / "turns", model, max_steps=2)
    result = rt.run_turn("请生成五年养护方案。")
    assert result.state.required == ["plan"] and result.state.requested_horizon == 5
    assert result.delivery_status == "incomplete" and result.gate_failures
    rt.transport = OfflineMockTransport([calls(("one", "run_performance_forecast", {"horizon_years": 1})),
                                         finish("完成了预测。", "forecast")])
    result = rt.run_turn("请预测未来一年。", required=["forecast"])
    assert result.state.requested_horizon == 1 and result.delivery_status != "incomplete"


def test_delivery_checks_typed_plan_level_horizon_and_negated_authority(regional):
    scope = ScopeBinding(horizon_years=1)
    meta = regional.store.put("regional", turn=1, tool_name="generate_maintenance_plan", artifact_kind="plan",
        status="partial", knowledge_kind="decision_analysis", scope=scope, **regional.binding,
        rows=[{"priority_rank": 1}], metrics={"plan_level": "L1", "horizon_years": 1})
    state = SessionState(session_id="regional", active_scope=scope, **regional.binding)
    refresh(state, [meta])
    gate = CompletionGate(regional.store)

    def check(level="L1", horizon=1, answer="候选清单可查。", **extra):
        return gate.check(json.dumps(dict(answer=answer, plan_level=level, horizon_years=horizon,
                          artifact_ids=[meta.artifact_id], deliverables=["plan"], **extra)), state)

    assert check() == ("候选清单可查。", "", True)
    assert check("L2")[1] and check("L3")[1] and check(horizon=5)[1]
    assert check(answer="已生成施工方案。")[1]
    assert check(answer="五年方案已交付。")[1]
    assert check(operation="approve")[1] and check(answer="已签发。")[1]
    for text in ("无法确认是否已签发。", "未签发。", "尚未审批。", "没有证据表明已写入原表。"):
        assert not check(answer=text)[1]
    assert check(answer="未签发，但已审批。")[1]
