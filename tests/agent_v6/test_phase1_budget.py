"""Workbench budget regressions. Synthetic surveys and every mutable store stay in tmp_path."""
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.schemas import ProjectParameters
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.decision_template import planning_inputs
from pavement_knowledge.agent_v6.guardrails import horizon_in
from pavement_knowledge.agent_v6.planning_text import _PlanConfirmation, _planning_scope, plan_controls
from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.tools import PlanV41, ToolRegistry
from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress
from tests.decision_v4_1.test_v4_1_agent_v6_integration import TOOL, bound, regional


@pytest.mark.parametrize("text", [
    "请编制2026年度养护项目库", "以2025年为基期，编2026年度养护计划", "做一年期养护计划",
    "仅排2026年，全年2000万", "全年2000万", "请排2026年养护项目库", "以2025年检测为基期，做2026年计划",
])
def test_single_target_year_is_not_a_survey_or_five_year_plan(text):
    assert _planning_scope(text, None, origin=2025).get("as_of_year", 2025) == 2025
    assert plan_controls(text, origin=2025)["library_years"] == 1
    assert horizon_in("2025年", origin=2025) is None


@pytest.mark.parametrize("text", [
    "以2025年为基期，做2026—2030年养护项目库，五年总额5000万，每年1000万",
    "五年共5,000万元，各年上限1,000万元", "五年合计5000万元、各年上限1000万元",
    "五年总额5000万+每年1000万", "五年每年1000万共5000万",
    "2026年至2030年，年度预算上限1000万元，全期合计5000万元",
])
def test_total_and_annual_are_independent(text):
    assert plan_controls(text, origin=2025) == {
        "library_years": 5, "budget_yuan": 50_000_000, "annual_budget_yuan": 10_000_000}


def test_dated_caps_preserve_zero_and_gaps():
    args = plan_controls("五年总额5000万元，2026年1000万，2027年0元，2029年700万", origin=2025)
    assert args["annual_caps_yuan"] == [10_000_000, 0, None, 7_000_000, None]
    assert args["budget_yuan"] == 50_000_000
    with pytest.raises(_PlanConfirmation):
        plan_controls("五年项目库，2026年10万，2026年0元", origin=2025)
    with pytest.raises(ValueError):
        plan_controls("2026—2030年，三年养护计划", origin=2025)


@pytest.mark.parametrize("bad", [
    {"total_budget_yuan": False}, {"annual_caps_yuan": [False]}, {"annual_caps_yuan": [-1]},
    {"annual_caps_yuan": [float("nan")]}, {"annual_caps_yuan": []}, {"include_ancillary_cost": 1},
    {"budget_yuan": 20, "total_budget_yuan": 12},
    {"annual_caps_yuan": [20, 0], "annual_budget_yuan": 20},
    {"annual_caps_yuan": [20, 0], "library_years": 1},
])
def test_host_aliases_are_strict_and_do_not_change_the_discovery_contract(bad):
    with pytest.raises(ValueError):
        PlanV41.model_validate(bad)
    assert not {"total_budget_yuan", "annual_caps_yuan", "include_ancillary_cost"}.intersection(
        PlanV41.model_json_schema()["properties"])


def test_single_year_allowance_expires_and_total_is_never_broadcast():
    project = ProjectParameters(budget_yuan=120000)
    assert planning_inputs({}, {}, 2025, 1, project)[1].annual_caps_yuan == [120000]
    for key in ("budget_yuan", "total_budget_yuan"):
        request = planning_inputs({key: 50_000_000}, {"horizon_years": 1, "annual_budget_yuan": 43}, 2025, 5, project)[1]
        assert request.annual_caps_yuan == [None] * 5
        assert request.total_budget_yuan == 50_000_000
        assert request.include_ancillary_cost is False


def test_heterogeneous_caps_and_controlled_tool_turn(tmp_path):
    manager = regional(tmp_path, years=1, parameters={"budget_yuan": 120000})
    registry = ToolRegistry(bound(manager), ArtifactStore(tmp_path / "state"), "budget_turn")
    caps = [0, 7_000_000, None, 8_000_000, 0]
    with registry.jobs:
        registry.bind_plan_controls({"library_years": 5, "total_budget_yuan": 50_000_000, "annual_caps_yuan": caps})
        model_args = {"library_years": 1, "annual_budget_yuan": 50_000_000, "budget_yuan": 100}
        before = deepcopy(model_args)
        result = registry.call(TOOL, model_args, turn=1)
        assert result.ok, result.error
        assert model_args == before
        actual = registry._meta(result.artifact_id).key_metrics
        assert actual["total_budget_yuan"] == result.metrics["total_budget_yuan"] == 50_000_000
        assert actual["annual_caps_yuan"] == result.metrics["annual_caps_yuan"] == caps
        assert result.metrics["include_ancillary_cost"] is False
        assert actual["annual_budget_yuan"] is None
        assert actual["horizon_years"] == 5
        assert [row["cap_yuan"] for row in actual["yearly_panel"]] == caps
        assert all(p["cap_yuan"] is None or p["spend_yuan"] <= p["cap_yuan"] for p in actual["yearly_panel"])
        assert sanitize_receipt_for_egress(result) == result
        assert actual["annual_cap_sources"] == ["request", "request", None, "request", "request"]
        registry.bind_plan_controls(None)
        old = ScopeBinding(metric="PQI", strategy="unified_milp", inherited_from_turn=1, horizon_years=1,
                           annual_budget_yuan=10, budget_yuan=10)
        total = registry.call(TOOL, {"library_years": 5, "budget_yuan": 50_000_000}, scope=old, turn=2)
        assert total.ok, total.error
        assert total.metrics["annual_caps_yuan"] == [None] * 5
        assert total.metrics["total_budget_yuan"] == 50_000_000
        registry.bind_plan_controls(plan_controls("2026年度计划，全年2000万", origin=2025))
        single = registry.call(TOOL, {"library_years": 5, "annual_budget_yuan": 50_000_000}, turn=3)
        assert single.ok, single.error
        assert single.metrics["horizon_years"] == 1 and single.metrics["total_budget_yuan"] == 20_000_000
        assert single.metrics["annual_caps_yuan"] == [20_000_000]
        registry.bind_plan_controls(None)
        explicit = registry.call(TOOL, {"library_years": 1, "annual_caps_yuan": [0],
                                        "total_budget_yuan": 100000, "include_ancillary_cost": True}, turn=4)
        assert explicit.ok, explicit.error
        assert explicit.metrics["annual_caps_yuan"] == [0]
        assert explicit.metrics["total_budget_yuan"] == 100000 and explicit.metrics["effective_budget_yuan"] == 0
        assert explicit.metrics["include_ancillary_cost"] is True and explicit.metrics["spend_yuan"] == 0


@pytest.mark.parametrize("text,years,total,annual", [
    ("按性能优先试编2026年全网年度养护项目库。全年合计2000万元，统筹预防与修复，按参考上限价列出能安排的方向、车道。",
     1, 20_000_000, 20_000_000),
    ("我说的是2026年度，只编一年，画面怎么是执行5年？请改为一年期，从2026年1月至12月，全网全年2000万元，性能优先。",
     1, 20_000_000, 20_000_000),
    ("请现在按确认过的试算条件实际重排2026年一年期库，全网2000万元，性能优先、参考上限价。请核实高速公路等级有没有真正用上。",
     1, 20_000_000, None),
    ("请只重排2026年一年期项目库，全网2000万元，性能优先。告诉我实际排入多少施工段，等级还缺不缺？",
     1, 20_000_000, None),
    ("只编全网2026至2030年五年期滚动项目库及分年计划，五年合计5000万元，每年不超过1000万元，"
     "按PQI和修正S形、现有参考上限价。只适用2026年的试算备注不能延用到后四年。",
     5, 50_000_000, 10_000_000),
])
def test_engineer_replay_annual_and_rolling_prompts(text, years, total, annual):
    from pavement_knowledge.agent_v6.server_v6 import _route_workbench
    args = _route_workbench(text, origin=2025)
    assert args["library_years"] == years and args["scope"]["all_segments"] is True
    assert args["budget_yuan"] == total and args.get("annual_budget_yuan") == annual


def test_parallel_amounts_keep_their_calendar_positions():
    text = ("这版五年计划看板上年度上限为什么是横线？明确把2026年、2027年、2028年、2029年、2030年"
            "上限分别定为1000万元、0元、700万元、800万元、1500万元，五年总上限5000万元。")
    assert plan_controls(text, origin=2025) == {
        "library_years": 5, "budget_yuan": 50_000_000,
        "annual_caps_yuan": [10_000_000, 0, 7_000_000, 8_000_000, 15_000_000]}
    with pytest.raises(_PlanConfirmation):
        plan_controls(text.replace("、700万元", ""), origin=2025)


def test_bounded_wire_keeps_30_distinct_caps_and_gate_rejects_drift(tmp_path):
    from pavement_knowledge.agent_v6.guardrails import valid_template_years
    from pavement_knowledge.agent_v6.transport import STATUS_RECEIPT_BYTES
    registry = ToolRegistry(bound(regional(tmp_path, years=1)), ArtifactStore(tmp_path / "state"), "long_caps")
    caps = [10_000_000 + i / 100 for i in range(30)]
    with registry.jobs:
        result = registry.call(TOOL, dict(library_years=30, total_budget_yuan=50_000_000, annual_caps_yuan=caps,
                                          policy_mode="gradient_remediation", target_good_rate=99, target_pqi=97))
        assert result.ok, result.error
        assert len(result.model_dump_json().encode()) <= STATUS_RECEIPT_BYTES
        assert result.metrics["annual_caps_yuan"] == caps
        assert sanitize_receipt_for_egress(result) == result
        sealed = registry._meta(result.artifact_id).key_metrics
        assert valid_template_years(sealed, 30)
        sealed["yearly_panel"][1]["cap_yuan"] = 0
        assert not valid_template_years(sealed, 30)


def test_workbench_cross_turn_replay_and_expiry(tmp_path):
    from fastapi.testclient import TestClient
    from tests.decision_v4_1.test_v4_1_agent_v6_integration import authorize, create, plan_turn, workbench
    regional(tmp_path, years=1, parameters={"budget_yuan": 120000})
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, decision_version="v4_1")["session_id"]

        def trial(text):
            return plan_turn(client, sid, text)["metrics"]

        single = trial("2026年度项目库，全年合计2000万元，按参考上限价列出方向。")
        assert single["annual_caps_yuan"] == [20_000_000]
        rolling = trial("五年项目库，总额5000万元。")
        assert rolling["annual_caps_yuan"] == [None] * 5
        assert rolling["total_budget_yuan"] == 50_000_000
        custom = trial("五年项目库，2026年1000万元，2027年0元，2028年1000万元，2029年500万元，2030年700万元，总额5000万元。")
        assert custom["annual_caps_yuan"] == [10_000_000, 0, 10_000_000, 5_000_000, 7_000_000]
        assert custom["budget_yuan"] == custom["total_budget_yuan"] == 50_000_000
        assert custom["effective_budget_yuan"] == 32_000_000
        repeated = trial("仍按原条件重排五年项目库。")
        assert repeated["annual_caps_yuan"] == custom["annual_caps_yuan"]
        assert repeated["annual_cap_sources"] == ["inherited"] * 5
        assert repeated["total_budget_yuan"] == custom["total_budget_yuan"]
        yearly = trial("2026年项目库，按项目参数。")
        assert yearly["horizon_years"] == 1 and yearly["annual_caps_yuan"] == [120000]
        assert yearly["total_budget_yuan"] == 120000


def test_confirmed_budget_reuse_is_visible_and_does_not_open_a_new_draft(tmp_path):
    registry = ToolRegistry(bound(regional(tmp_path, years=1)), ArtifactStore(tmp_path / "state"), "repeat")
    with registry.jobs:
        assert registry.adapter.planning_memory is registry.memory
        args = dict(kind="annual_budget_cap", payload=dict(budget_yuan=180000, fiscal_year=2026, horizon_years=1))
        first = registry.call("propose_project_memory", args)
        assert first.ok and first.preview[0]["status"] == "proposed"
        registry.memory.confirm_memory(first.preview[0]["event_id"], reviewer="offline")
        second = registry.call("propose_project_memory", args, turn=2)
        assert second.ok and second.preview[0]["status"] == "confirmed"
        assert second.preview[0]["event_id"] == first.preview[0]["event_id"]
        assert second.metrics["proposed_count"] == 0 and "无需再次申请" in second.summary
        assert "无需再次申请" in sanitize_receipt_for_egress(second).summary
        assert not registry.hitl.list(pending_only=True)
        result = registry.call(TOOL, {"library_years": 5}, turn=3)
        assert result.ok and result.metrics["annual_caps_yuan"] == [180000, None, None, None, None]
