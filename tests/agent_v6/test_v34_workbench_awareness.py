"""Verify Qwen4 workbench prompt, tool schema, skill, inventory readiness, and legacy resume for Plan B (v3.4)."""
from contextlib import contextmanager
from hashlib import sha256
import json

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_v6 import server_v6
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore, connect
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.schemas import ForecastReadinessSummary, SessionState, ToolReceipt
from pavement_knowledge.agent_v6.skills import SkillLoader, visible_skills
from pavement_knowledge.agent_v6.tools import Forecast, ForecastV34, ToolRegistry, export_mcp_tools, export_openai_tools
from pavement_knowledge.agent_v6.transport import (
    Endpoint,
    MODEL,
    OfflineMockTransport,
    STATUS_RECEIPT_BYTES,
    TOOL_CONTENT_BYTES,
    qwen,
    sanitize_receipt_for_egress,
    tool_content,
    wire_bytes,
)
from pavement_knowledge.agent_v6.verifiers import _unsafe_message
from tests.prediction_v3_4.test_v3_4_v6_integration import REGION, regional

DEFAULT_PREFIX = "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
SESSIONS = "/api/v6/sessions"
ANSWER = {"answer": "地区配对充分时，1 年预测按协变量和 IPCW 估计无养护自然衰减。", "deliverables": [], "artifact_ids": [], "operation": "read_only"}


@contextmanager
def _client(root):
    app = server_v6.create_agent_v6_app(root / "state", projects_root=root / "projects")
    with TestClient(app) as client:
        client.headers["X-V6-Host-Token"] = client.get("/api/v6/health").json()["host_token"]
        yield client


def test_v34_prompt_tool_schema_and_skill_preserve_legacy_contracts():
    # Legacy default / compact / non-v3.4 workbench prefixes remain completely unchanged.
    assert ContextManager().prefix_sha256 == DEFAULT_PREFIX
    assert FeatureFlags().flags_sha256 == "bdd2971a7a8a77408f8c18c38cf29ab33e57ea73b968c84a6180bd2608cd0047"
    assert len(ContextManager().tools) == 19
    legacy_wb = ContextManager(flags=FeatureFlags(prompt_variant="workbench"))
    assert "方案一通用自适应" not in legacy_wb.system["content"]

    v34_flags = FeatureFlags(prompt_variant="workbench", default_forecast_version="v3_4")
    v34_wb = ContextManager(flags=v34_flags)
    prompt = v34_wb.system["content"]
    for phrase in (
        "方案一通用自适应",
        "本地自适应三态分布",
        "无养护自然衰减", "协变量", "IPCW", "Copula", "CQR",
        "有效样本量", "隐性养护候选", "无养护与往年习惯均值差", "测量噪声",
        "大幅回升配对删失", "Markov", "实施年跃升", "新基线再衰减",
        "不能确认施工或证明因果净效应",
        "路龄锚定修正 S",
        "forecast_readiness",
        "默认省略 decay_model",
    ):
        assert phrase in prompt
    OfflineMockTransport(private=True).check_egress([v34_wb.system])

    old_mcp = {t["name"]: t for t in export_mcp_tools()}
    v34_mcp = {t["name"]: t for t in export_mcp_tools(v34_flags)}
    assert len(old_mcp) == len(v34_mcp) == 19
    assert old_mcp["run_performance_forecast"]["inputSchema"] == Forecast.model_json_schema()
    assert v34_mcp["run_performance_forecast"]["inputSchema"] == ForecastV34.model_json_schema()
    assert "piecewise" not in json.dumps(v34_mcp["run_performance_forecast"]["inputSchema"])
    assert "allow_zero_shot_transfer" in v34_mcp["run_performance_forecast"]["inputSchema"]["properties"]
    assert "默认省略 decay_model" in v34_mcp["run_performance_forecast"]["description"]

    skill_body = SkillLoader().load("five_year_deterioration_forecast")
    assert "方案一通用自适应预测引擎（v3.4）" in skill_body
    assert "decay_model=markov" in skill_body
    for phrase in ("协变量", "IPCW", "无养护自然衰减", "往年习惯", "测量噪声", "删失", "Markov"):
        assert phrase in skill_body
        assert phrase in v34_mcp["run_performance_forecast"]["description"]
    assert "实施年跃升" in skill_body and "新基线再衰减" in skill_body
    assert "IPCW" in ForecastV34.model_json_schema()["description"]


def test_v34_inventory_exposes_validated_forecast_readiness_on_private_wire(tmp_path):
    manager = regional(tmp_path, years=4)
    legacy_reg = ToolRegistry(
        DomainAdapter("workspace", manager, REGION, forecast_version="v3_1"),
        ArtifactStore(tmp_path / "state_legacy"),
        "legacy-inv",
    )
    v34_reg = ToolRegistry(
        DomainAdapter("workspace", manager, REGION, forecast_version="v3_4"),
        ArtifactStore(tmp_path / "state_v34"),
        "v34-inv",
        flags=FeatureFlags(prompt_variant="workbench", default_forecast_version="v3_4"),
    )
    try:
        legacy_receipt = legacy_reg.call("inspect_project_inventory", {})
        assert legacy_receipt.ok and "forecast_readiness" not in legacy_receipt.metrics

        receipt = v34_reg.call("inspect_project_inventory", {})
        assert receipt.ok, receipt.error
        readiness = ForecastReadinessSummary.model_validate(receipt.metrics["forecast_readiness"])
        assert readiness.data_maturity_tier == "L3_multi_year_adaptive"
        assert readiness.years_available == 4
        assert readiness.recommended_short_term == "regional_three_state_v3_4"
        assert readiness.recommended_long_term == "appendix_c_modified_s_age"
        assert readiness.cached_ready is False

        public = sanitize_receipt_for_egress(receipt)
        assert public.metrics["forecast_readiness"] == readiness.model_dump()
        assert len(tool_content(public, STATUS_RECEIPT_BYTES).encode()) <= STATUS_RECEIPT_BYTES
        state = SessionState(session_id="v34-inv", **v34_reg.binding)
        message, = ContextManager.observations([("inv", receipt)], state, private=True)
        assert len(message["content"].encode()) <= TOOL_CONTENT_BYTES
        OfflineMockTransport(private=True).check_egress([message])
        assert not _unsafe_message(message, ())
        wire, _ = json.JSONDecoder().raw_decode(message["content"])
        assert wire["metrics"]["forecast_readiness"] == readiness.model_dump()

        # Forged readiness fields must be dropped before egress.
        forged = ToolReceipt(
            ok=True,
            tool_name="inspect_project_inventory",
            artifact_kind="inventory",
            status="complete",
            summary="盘点",
            metrics={
                "forecast_readiness": {
                    "data_maturity_tier": "L3_multi_year_adaptive",
                    "years_available": 4,
                    "recommended_short_term": "private_local_model",
                    "recommended_long_term": "appendix_c_modified_s_age",
                    "cached_ready": True,
                }
            },
        )
        assert "forecast_readiness" not in sanitize_receipt_for_egress(forged).metrics
    finally:
        legacy_reg.jobs.close()
        v34_reg.jobs.close()


def test_research_override_v34_inventory_and_pre_upgrade_session_resume(tmp_path, monkeypatch):
    requests = []

    def exchange(endpoint, body):
        requests.append(json.loads(body))
        message = {"role": "assistant", "content": wire_bytes(ANSWER).decode()}
        return 200, wire_bytes({"model": MODEL, "choices": [{"finish_reason": "stop", "message": message}]})

    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("offline.invalid", 443, "127.0.0.1", "fixture-only"))
    monkeypatch.setattr(qwen, "_exchange", exchange)

    with _client(tmp_path) as client:
        # 1. New Qwen session on research_v4 + v3_4 + v4_1 receives v3.4 guidance and ForecastV34 tool schema.
        res = client.post(
            SESSIONS,
            json={
                "project_id": server_v6.ROAD,
                "mode": "qwen",
                "stack_profile": "research_v4",
                "forecast_version": "v3_4",
                "decision_version": "v4_1",
            },
        )
        assert res.status_code == 200, res.text
        sid = res.json()["session_id"]
        reply = client.post(f"{SESSIONS}/{sid}/chat", json={"message": "预测一年的性能衰减用的模型是什么？"})
        assert reply.status_code == 200, reply.text
        for phrase in ("本地自适应三态分布", "无养护自然衰减", "IPCW", "往年习惯", "新基线再衰减"):
            assert phrase in requests[0]["messages"][0]["content"]
        forecast_tool = next(t["function"] for t in requests[0]["tools"] if t["function"]["name"] == "run_performance_forecast")
        assert "piecewise" not in json.dumps(forecast_tool["parameters"])
        assert "默认省略 decay_model" in forecast_tool["description"]

        # 2. Simulate an existing pre-upgrade Qwen v3_4 session whose frozen prefix had V6.5 workbench prompt & old Forecast tool.
        res_old = client.post(
            SESSIONS,
            json={
                "project_id": server_v6.ROAD,
                "mode": "qwen",
                "stack_profile": "research_v4",
                "forecast_version": "v3_4",
                "decision_version": "v4_1",
            },
        )
        old_sid = res_old.json()["session_id"]
        plan_a_sid = client.post(SESSIONS, json={
            "project_id": server_v6.ROAD, "mode": "qwen", "stack_profile": "research_v4",
            "forecast_version": "v3_4", "decision_version": "v4_1",
        }).json()["session_id"]

    legacy_flags = FeatureFlags(
        prompt_variant="workbench",
        default_corpus_version="v4_1",
        default_forecast_version="v3_1",
        default_decision_version="v4_1",
    )
    legacy_cm = ContextManager(flags=legacy_flags)
    pre_plan_b = _pre_plan_b_prefix(ContextManager(flags=legacy_flags.model_copy(
        update={"default_forecast_version": "v3_4"})))
    with connect(tmp_path / "state/v6_sessions.sqlite3") as db:
        db.execute("UPDATE sessions SET prefix=? WHERE sid=?", (legacy_cm.prefix_bytes, old_sid))
        db.execute("UPDATE sessions SET prefix=? WHERE sid=?", (pre_plan_b, plan_a_sid))

    with _client(tmp_path) as restarted:
        for saved_sid, expected in [(old_sid, legacy_cm.prefix_bytes), (plan_a_sid, pre_plan_b)]:
            followup = restarted.post(f"{SESSIONS}/{saved_sid}/chat", json={"message": "继续追问"})
            assert followup.status_code == 200, followup.text
            assert wire_bytes([requests[-1]["messages"][0], requests[-1]["tools"]]) == expected

    # 3. Direct check that _ResearchOverrideAdapter attaches forecast_readiness on inventory.
    manager = regional(tmp_path, years=4)
    adapter = server_v6._ResearchOverrideAdapter(manager, REGION, manager.get_project(REGION).data_version, forecast_version="v3_4")
    inv = adapter.execute("inspect_project_inventory", {}, {})
    assert inv.metrics["forecast_readiness"]["data_maturity_tier"] == "L3_multi_year_adaptive"



# Exact public overlay and two schema strings from the preceding v3.4 release.
# Keep this independent of the production digest allowlist and of any saved user sessions.
_OLD_GUIDANCE = (
    "## 当前预测引擎（方案一通用自适应 v3.4）\n"
    "本会话已切换至方案一通用自适应预测引擎（支持 PCI、RQI、RDI、SRI、PBI、PQI，1–5 年预测）：\n"
    "- 短期（1 年）预测：对自建/地区项目按数据成熟度自动本地训练并路由——"
    "L3 多年自适应（≥3 年实测）采用本地自适应三态分布模型（含极端跌落尾部建模、多指标联合超限风险与非对称分簇区间校准）；"
    "L2 双年本地采用本地轻量三态分布模型（空间块校准）；"
    "L1 单年冷启动默认持平初筛（仅在显式启用跨路网冷启动参考时借用先验并加宽不确定性区间）；"
    "内置 7 条高速示范路网未追加本地数据时走 L0 冻结年度观测预警快照。\n"
    "- 长期（2–5 年）预测：采用路龄锚定修正 S 曲线（按本项目相邻年配对在线标定参数，并与 JTG 5421-2018 附录 C 对照）；"
    "若部分或全部路段缺少路龄，自动分层退化为混龄分层或本地马尔可夫链 / 负指数衰减。\n"
    "- 回答模型原理或默认选用什么模型时，直接按以上双轨自适应机制用工程语言作答，不再把 1 年默认说成马尔可夫；"
    "如需核实当前项目处于哪一成熟度档位（L0/L1/L2/L3）及缓存是否就绪，先调用 inspect_project_inventory 读取 forecast_readiness 汇总。\n"
    "- 调用 run_performance_forecast 时默认省略 decay_model，让引擎自动路由，不要在未要求时擅自传入 markov。"
)
_OLD_DESCRIPTION = (
    'when_to_use 方案一通用自适应预测（v3.4）：按起报年计算逐段逐年 PCI/RQI/RDI/SRI/PBI/PQI 及未算原因。'
    '默认省略 decay_model 由引擎按项目数据成熟度自动路由：1 年短期自动选本地自适应三态分布（L3 多年 / L2 双年轻量，内置路网走冻结年度观测预警），'
    '2–5 年长期自动选路龄修正 S 曲线（缺路龄时退化为本地马尔可夫或负指数）。仅需强制覆盖时才填 decay_model。'
    'when_not_to_use 打开已有表，或在默认自适应路由时擅自强填 decay_model=markov。'
    'example {"horizon_years":5,"scope":{"as_of_year":2025}}'
)


def _pre_plan_b_prefix(current):
    prompt, tools = json.loads(current.prefix_bytes)
    base, marker, catalog = prompt["content"].partition("\n<skill_catalog>")
    old_prompt = base.partition("## 当前预测引擎")[0] + _OLD_GUIDANCE + marker + catalog
    forecast = next(t["function"] for t in tools if t["function"]["name"] == "run_performance_forecast")
    forecast["description"] = _OLD_DESCRIPTION
    forecast["parameters"]["description"] = (
        "Opt-in Plan 1 universal adaptive forecast. Keep the legacy Forecast discovery schema immutable.")
    return wire_bytes([dict(role="system", content=old_prompt), tools])


@pytest.mark.parametrize("skills,expected", [
    (True, "8a4f8a47f766432a21a9a415b7bfde6be48e07fed8879c86e847d8cd745b5a7c"),
    (False, "47b4d2e762505f386e87b543a1456e2a306be1471c9d05876fa5433344fbb053"),
])
def test_pre_plan_b_v34_saved_prefix_is_reproduced_byte_for_byte_and_tampering_fails(skills, expected):
    flags = FeatureFlags(prompt_variant="workbench", default_forecast_version="v3_4",
                         default_decision_version="v4_1", enable_skills=skills)
    current = ContextManager(flags=flags)
    saved = _pre_plan_b_prefix(current)
    prompt, tools = json.loads(saved)
    old_prompt = prompt["content"]
    forecast = next(t["function"] for t in tools if t["function"]["name"] == "run_performance_forecast")
    assert sha256(saved).hexdigest() == expected != current.prefix_sha256
    resumed = ContextManager(flags=flags, saved_system_prompt=old_prompt, saved_tools=tools)
    assert resumed.prefix_bytes == saved
    assert ContextManager(flags=flags, saved_system_prompt="edited " + old_prompt,
                          saved_tools=tools).prefix_bytes != saved
    forecast["description"] += " forged"
    rejected = ContextManager(flags=flags, saved_system_prompt=old_prompt, saved_tools=tools)
    assert rejected.tools == current.tools and rejected.prefix_bytes != saved


def test_saved_v34_skill_requires_the_exact_bundled_body_and_matching_overlay():
    loader = SkillLoader()
    name = "five_year_deterioration_forecast"
    args = {"skill_id": name}
    body, marker, references = loader.load(name).partition("\n\n用 load_skill")
    old = body.partition("\n4. 若启用")[0] + (
        "\n4. 若本会话启用方案一通用自适应预测引擎（v3.4），支持 1–5 年及 PCI/RQI/RDI/SRI/PBI/PQI："
        "调用 run_performance_forecast 时默认省略 decay_model，由引擎按项目成熟度（L0/L1/L2/L3）自动路由"
        "（1 年短期走本地自适应三态分布/冻结年度预警，2–5 年长期走路龄修正 S 曲线或分层退化），"
        "切勿在未要求时擅自填入 decay_model=markov。"
    ) + marker + references
    call = dict(id="skill", function=dict(name="load_skill", arguments=json.dumps(args)))

    def replay(text):
        receipt = ToolReceipt(ok=True, tool_name="load_skill", summary=name, status="complete",
                              metrics=args, preview=[{"text": text}])
        wire = [dict(role="assistant", tool_calls=[call]),
                dict(role="tool", tool_call_id="skill", content=receipt.model_dump_json())]
        return list(visible_skills(wire, loader))

    assert replay(old) == replay(loader.load(name)) == [args]
    with pytest.raises(ValueError, match="unapproved_skill_overlay"):
        replay(old + " edited")
    loader.patches[name] = "补充说明"
    with pytest.raises(ValueError, match="unapproved_skill_overlay"):
        replay(old)
