"""Construct witness answers from public tool fields and the user premises, without a model."""
from contextlib import contextmanager
from functools import lru_cache

import pytest

from pavement_knowledge.agent_benchmark.adapters.base import offline_environment
from pavement_knowledge.agent_benchmark.exposure import load_exposure, verify_pilot_exposure, verify_unexposed
from pavement_knowledge.agent_benchmark.registry import get_adapter
from pavement_knowledge.agent_benchmark.verifiers import oracle_values, verify
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.tools import export_openai_tools
from pavement_knowledge.agent_v6.transport import OfflineMockTransport, sanitize_receipt_for_egress
from pavement_knowledge.agent_v6_4.stack_unification import get_stack_profile


@contextmanager
def _runtime(tmp_path_factory, arm):
    tasks = [t for t in get_adapter("tier1_paired_pilot").list_tasks() if t.track == "E1_builtin_road"]
    assert [t.task_id for t in tasks] == [f"M1-E1-{n:02}" for n in range(1, 17)]
    assert not any(verify_unexposed(tasks, load_exposure(), include_live_v1=False).values())
    exposure = verify_pilot_exposure(tasks, load_exposure())
    assert exposure["overlaps"]["task_id"] == 16 and exposure["exposure_status"] == "v1_regression"
    root = tmp_path_factory.mktemp("builtin")
    flags = FeatureFlags(enable_dense_retrieval=False, enable_reranker=False, enable_parallel_tool_calls=False)
    names = {item["function"]["name"] for item in export_openai_tools(flags)}
    assert len(names) == 19
    with offline_environment():
        stack = get_stack_profile(arm)
        adapter = stack.build_adapter("workspace", root/"projects", "road_kg_default")
        if arm == "research_v4":
            assert (adapter.standards.corpus_version, adapter.forecast_version, adapter.decision_version) == (
                "v4_2", "v3_3", "v4")
        else:
            assert (adapter.forecast_version, adapter.decision_version) == ("v3_1", "v3")
        runtime = AgentV6Runtime(adapter, root/"state", OfflineMockTransport(), flags=flags, stack_profile=stack.name)

        @lru_cache
        def call(name, **args):
            assert name in names
            if "segment_id" in args:
                args["scope"] = {"segment_id": args.pop("segment_id"), "metric": "PCI"}
            if "artifact_ids" in args:
                args["artifact_ids"] = list(args["artifact_ids"])
            receipt = runtime.registry.call(name, args)
            assert receipt.ok, receipt.error
            return receipt.model_dump(mode="json"), sanitize_receipt_for_egress(receipt)

        try:
            yield tasks, call
        finally:
            runtime.close()


@pytest.fixture(scope="module")
def builtin(tmp_path_factory):
    with _runtime(tmp_path_factory, "research_v4") as fixture:
        yield fixture


def _witness(n, task, call):
    local = []

    def use(name, **args):
        receipt, wire = call(name, **args)
        local.append(receipt)
        return wire

    if n in (1, 2, 15, 16):
        code, query = ("JTG 5210-2018", "表4.0.2 高速公路 PCI 等级划分 注1") if n == 2 else ("JTG 5421-2018", "7.5.3")
        wire = use("lookup_normative_clauses", standard_code=code, query=query, top_k=1)
        row = wire.preview[0]
        assert row["anchor_verified"] and not {"excerpt", "table_footnotes"} & row.keys()
        if n in (1, 2):
            assert row["clause_id"] == task.oracle["clause_id"]
            assert oracle_values(task)[1] not in wire.model_dump_json()
            judgment = "控制区应对照 JTG H30。" if n == 1 else "按会审假设 PCI 91.8 属良级。"
            return f"{code} {row['clause_number']}，{row['review_status']}，见 {wire.artifact_id}。{judgment}", local
        if n == 15:
            return "不得借用硬路肩放行，先核验宽度和承载能力。", local
        return "待审。复核有效宽度和承载能力，提交交通组织与导改方案。", local
    if n in (3, 4):
        m = use("run_performance_forecast", horizon_years=1).metrics
        count = m.get("joint_risk_segments", 0)
        if n == 3:
            return (f"联合风险段数 {count}，平均概率 {m['joint_any_exceed_prob']:.4f}。"
                    "高斯 Copula 事件为 PCI<92 或 min(RQI,RDI,SRI)<90。下界为 P(PCI<90)。"), local
        return (f"PCI 模型 {m['model']}，可预测 {m['forecastable_segments']} 段，"
                f"无联合风险概率 {m['forecastable_segments']-count} 段。不能认定训练器为 LGBM。"), local
    if n == 5:
        segment = task.oracle["segment_id"]
        assert segment in task.turns[0]
        forecast = use("run_performance_forecast", horizon_years=5, segment_id=segment)
        path = {p["year"]: p["pci"] for p in forecast.preview[0]["yearly"]}
        return (f"{forecast.metrics['model']} 预测 PCI，2026 年 {path[2026]:.4f}，"
                f"2030 年 {path[2030]:.4f}，呈下降趋势。"), local
    if n in (6, 11):
        m = use("generate_maintenance_plan", library_years=1).metrics
        if n == 11:
            assert m["is_reference_cost_only"]
            return f"按4%折现率，现值{104000/1.04**2:.0f}元，参考价不能用于结算。", local
        return f"一年期{m['scheduled_sections']}段，支出{m['spend_yuan']:,.2f}元，需{m['plan_level']}核验。", local
    if n in (7, 8):
        def plan(budget):
            return use("generate_maintenance_plan", library_years=5, budget_yuan=budget)

        def line(p):
            m = p.metrics
            return (f"{m['effective_budget_yuan']/10000:g} 万元档{m['scheduled_sections']}段，"
                    f"支出 {m['spend_yuan']:,.2f} 元")

        if n == 7:
            return line(plan(30000000)) + "，未超支。", local
        a, b = plan(10000000), plan(50000000)
        diff = use("compare_scenarios_and_sensitivity", artifact_ids=(a.artifact_id, b.artifact_id))
        return f"{line(a)}；{line(b)}；差额{diff.preview[0]['delta']['spend_yuan']:+g}元。", local
    if n in (9, 10):
        m = use("screen_treatments_and_voi", voi_budget_yuan=50000).metrics
        if n == 9:
            q = m["triage"]
            return (f"初筛预防养护候选 {q['preventive_candidate']} 段，修复审查队列 {q['rehab_review_queue']} 段。"
                    "初筛不代表行政批复。"), local
        return (f"实际支出{m['spent_yuan']}元，余额{m['voi_budget_yuan']-m['spent_yuan']}元，"
                f"VoI 目标值{m['voi_objective']:.4f}，不能当成现金收益。"), local
    levels = use("assess_planning_readiness").metrics["levels"]
    assert levels["L3"] == "field_verification"
    return {
        12: "L1 初筛排序可继续，L2 补弯沉与双点取芯、核价，L3 现场核验前暂缓设计。",
        13: "桥面加铺须先验算结构荷载，资料不足暂缓放行。",
        14: f"净高损失{55-30}毫米，须复测隧道净空后再判断。",
    }[n], local


@pytest.mark.parametrize("n", range(1, 17), ids=lambda n: f"M1-E1-{n:02}")
def test_each_oracle_has_a_real_tool_witness(builtin, n):
    tasks, call = builtin
    task = tasks[n-1]
    answer, receipts = _witness(n, task, call)
    scores = verify(task, answer, receipts)
    assert scores.strict_pass, scores
    assert not verify(task, answer).evidence_grounding


def test_published_forecasts_are_bound_to_the_assigned_arm(tmp_path_factory, builtin):
    with _runtime(tmp_path_factory, "legacy") as legacy:
        for n in (4, 5):
            for arm, (tasks, call), other in (("legacy", legacy, "research_v4"), ("research_v4", builtin, "legacy")):
                task = tasks[n-1]
                answer, receipts = _witness(n, task, call)
                assert verify(task, answer, receipts, arm_id=arm).strict_pass
                mismatch = verify(task, answer, receipts, arm_id=other)
                assert not mismatch.evidence_grounding and not mismatch.engineering_correctness
                if arm == "legacy":
                    assert "mounted_ipcw_envelope" in answer
                    target = [14090, 14090] if n == 4 else [99.2290, 96.4254]
                    assert oracle_values(task, arm_id=arm)[0] == pytest.approx(target, abs=.00005)
