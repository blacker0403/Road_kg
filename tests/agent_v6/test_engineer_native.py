"""Qwen-compatible calls exercise the actual host filters and tool schemas with no network."""
import json
import pytest
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.subagents import _offline_specialist
from pavement_knowledge.agent_v6.transport import Endpoint, MODEL, qwen, wire_bytes
from tests.agent_v6.test_phase1_workbench import API, BASE, create_project, local, ok, receipt_of, session
from tests.agent_v6.test_s01_replay_loop import calls


@pytest.mark.parametrize("enable_skills", [False, True])
def test_original_workbench_can_resume_only_its_verbatim_phase_one_guidance(enable_skills):
    flag = FeatureFlags(default_forecast_version="v3_4", default_decision_version="v4_1",
                       prompt_variant="workbench", enable_skills=enable_skills)
    cm = ContextManager(flags=flag)
    original, catalog, suffix = cm.system["content"].partition("\n<skill_catalog>")
    phase_one, boundary, guidance = original.partition("\n\n## 养护工程核对")
    assert boundary and all(term in guidance for term in (
        "最新实测年", "里程加权", "mean_pqi_exact", "施工段", "minimum_verified", "标线", "同桩核对"))
    prior = phase_one + catalog + suffix
    assert ContextManager(flags=flag,saved_system_prompt=prior,saved_tools=cm.tools).system["content"] == prior
    assert ContextManager(flags=flag,saved_system_prompt="变化"+prior,saved_tools=cm.tools).system == cm.system
    corrupt = prior+"后缀变动"
    assert ContextManager(flags=flag,saved_system_prompt=corrupt,saved_tools=cm.tools).system["content"] != corrupt


@pytest.mark.parametrize("query, expected", [
    ("G80上行1车道K86+800到K87+200，2026年度养护项目库，优良率至少98%，平均PQI不低于95分。最低资金要多少？",
     dict(horizon_years=1, rate_cutoff=80, target_good_rate=98, target_pqi=95, funding_basis="minimum")),
    ("年度项目库按平均PQI至少92分单目标反求最低资金。",
     dict(horizon_years=1, target_pqi=92, target_good_rate=None, funding_basis="minimum")),
    ("请做五年梯度治差，2026至2030年重点治理PQI低于70的路段。",dict(horizon_years=5,gradient_pqi_cutoff=70)),
])
def test_native_planning_defaults_cannot_supersede_human_goals_or_omit_explicit_fees(local,monkeypatch,query,expected):
    observed = []
    def exchange(endpoint,body):
        request=json.loads(body)
        messages=request["messages"]
        if "delivery_reviewer" in messages[1]["content"]:
            reply=_offline_specialist(messages,request["tools"])
        elif messages[-1]["role"]=="tool":
            receipt,_=json.JSONDecoder().raw_decode(messages[-1]["content"])
            observed.append(receipt)
            if not receipt["ok"]:
                reply={"content":json.dumps(dict(answer="未获得结果。",deliverables=[],artifact_ids=[]))}
            else:
                m=receipt["metrics"]
                reply={"content":json.dumps(dict(answer="试算完成，金额按参考价估算，仍需现场复核。",
                    artifact_ids=[receipt["artifact_id"]],deliverables=["plan"],horizon_years=m["horizon_years"],
                    budget_yuan=m.get("budget_yuan"),plan_level=m["plan_level"]),ensure_ascii=False)}
        else:
            reply=calls(("p","generate_maintenance_plan",dict(library_years=5,budget_yuan=999999,
                annual_budget_yuan=999999, scope=({"route":"G777","lane":"9"} if "K86" in query else {}),
                target_good_rate=84, target_pqi=88, include_ancillary_cost=False)))
        reason="tool_calls" if "tool_calls" in reply else "stop"
        return 200,wire_bytes(dict(model=MODEL,choices=[dict(finish_reason=reason,message={"role":"assistant",**reply})]))

    monkeypatch.setattr(Endpoint,"load",lambda **kw: Endpoint("offline.invalid",443,"127.0.0.1","fixture-only"))
    monkeypatch.setattr(qwen,"_exchange",exchange)
    pid,_=create_project(local)
    sid=session(local,pid,mode="qwen",stack_profile="research_v4",**ok(local.get(API+"/health"))["ui_defaults"])["session_id"]
    turn=ok(local.post(f"{BASE}/{sid}/chat",json={"message":query,"include_ancillary_cost":True}))["turn"]
    assert observed and observed[0]["ok"]
    assert not set(observed[0]["metrics"]).intersection({"replay_inputs","route_mapping","route_summary","applied_prices"})
    assert all("source_locator" not in row for row in observed[0]["preview"])
    plan=receipt_of(turn,"plan")
    assert plan["ok"] and plan["artifact_id"] in turn["deliverables"]
    m=plan["artifact"]["key_metrics"]
    if "K86" in query:
        scope=plan["artifact"]["scope_summary"]
        assert plan["l2_rows"] == 1 and scope["route"]=="G80" and scope["lane"]=="1"
    assert m["include_ancillary_cost"] and all(m.get(k)==v for k,v in expected.items())
    public = observed[0]["metrics"]
    for field in ("total_treated_km", "unfunded_km", "unfunded_units"):
        assert public.get(field) == m[field]
    if expected.get("funding_basis")=="minimum":
        assert m["total_budget_yuan"] is None and m["annual_caps_yuan"]==[None]
        assert observed[0]["metrics"]["funding_status"]==m["funding_status"]
    else:
        assert m["policy_mode"]=="gradient_remediation" and m["total_budget_yuan"] is None

