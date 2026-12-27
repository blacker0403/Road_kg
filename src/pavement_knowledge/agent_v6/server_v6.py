"""Same-origin HTTP host for the sealed Agent V6 workspace runtime."""
from __future__ import annotations

import asyncio
import csv
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache, partial
from hashlib import file_digest, sha256
from html import unescape
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import secrets
from shutil import copyfile, rmtree
import sqlite3
import stat
from tempfile import TemporaryDirectory
from threading import RLock
from time import time
from types import SimpleNamespace
from typing import Literal
from urllib.parse import quote
from uuid import uuid4
from weakref import WeakValueDictionary, proxy

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from ..agent_v5 import library_store, project_management, project_parameters, quality_targets, regional_materials, server_uploads
from ..agent_v5.config_v5 import ROAD
from ..agent_v5.orchestration_v5_4.privacy import private_payload
from .unified_project import (UnifiedProjectManager, forecast_model_profile, knowledge_profile,
                              runtime_stack_binding, sectional_library, seed_identity)
from ..agent_v6_4.stack_unification import (STACK_PROFILES, ResearchDomainAdapter, get_stack_profile,
                                            load_research_stack_summary)
from . import document_pipeline, plan_summary, supplemental_tables, vision_summarizer
from .artifact_store import ArtifactStore, connect, state_path
from .async_jobs import AsyncJobManager
from .context_manager import ContextManager
from .domain_adapter import DomainAdapter
from .event_bus import thread_key
from .experience_bank import session_policy
from .feature_flags import FeatureFlags
from .guardrails import horizon_in
from .hitl_queue import HitlQueue
from .knowledge_index import _directory, _read_json, _write_material_json
from .loop import AgentV6Runtime
from .planning_text import _PlanConfirmation, _ROUTE_CODE, _planning_scope, budget_controls
from .project_memory import ProjectMemoryStore
from .schemas import ARTIFACT_REF, TEMPLATE_CONSTRAINTS, ScopeBinding, SessionState, Strict, real_request, split_handoff
from .session_store import SessionStore, verify_trace
from .skills import SkillLoader
from .subagents import SubagentManager
from .tools import _REGISTRY
from .transport import Endpoint, IntranetQwenTransport, OfflineMockTransport, _demo, wire_bytes

API = "/api/v6"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
HOST_COOKIE = "v6_host_token"
MAX_MATERIAL_BYTES = 100 * 1024 * 1024
UI_ROOT = Path(__file__).resolve().parents[3] / "app" / "agent_v6"
DEFAULT_STATE = Path.home() / "Library/Application Support/RoadAgent/V6_Workbench"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'self'")
SESSION_FIELDS = ("session_id", "project_id", "title", "mode", "created_at", "updated_at", "stack_profile",
                  "forecast_version", "decision_version")
PANEL_KINDS = {
    "inventory_measured": {"inventory", "measured_query", "cell_trace"},
    "normative_docs": {"normative_refs", "project_documents"},
    "historical_cases": {"historical_cases"},
    "screening_voi": {"readiness", "screening"},
    "forecast": {"forecast"},
    "plan_compare": {"plan", "comparison", "scenario_plan"},
    "governance_ops": {"hitl_request", "project_memory", "background_job"},
    "review_trace": {"subagent_report", "review_report"},
}
KIND_PANEL = {kind: panel for panel, kinds in PANEL_KINDS.items() for kind in kinds}
SKILL_PANEL = {
    "data_inventory_audit": "inventory_measured",
    "artifact_review_and_cell_trace": "inventory_measured",
    "normative_and_case_synthesis": "normative_docs",
    "normative_treatment_screening": "screening_voi",
    "five_year_deterioration_forecast": "forecast",
    "portfolio_plan_and_budget_tradeoff": "plan_compare",
    "async_hitl_workflow": "governance_ops",
    "multi_agent_review_and_delegation": "review_trace",
}
PRIORITY = ("plan_compare", "forecast", "screening_voi", "normative_docs", "historical_cases",
            "inventory_measured", "governance_ops", "review_trace")


class NewSession(Strict):
    project_id: str
    mode: Literal["qwen", "offline"] | None = None
    stack_profile: Literal["legacy", "research_v4"] = "legacy"
    forecast_version: Literal["v3_1", "v3_3", "v3_4"] | None = None
    decision_version: Literal["v3", "v4", "v4_1"] | None = None


class TrainForecast(Strict):
    expected_version: str = Field(min_length=1, max_length=128)
    origin: int | None = Field(None, ge=1900, le=2099)
    allow_zero_shot_transfer: bool = False


class ChatBody(Strict):
    message: str = Field(min_length=1, max_length=12000, pattern=r"\S")
    mode: Literal["qwen", "offline"] | None = None


class TraceCell(Strict):
    row_index: int = Field(ge=0)


class HitlDecision(Strict):
    action: Literal["approve", "reject", "input"]
    reviewer: str = Field(min_length=1, max_length=120, pattern=r"\S")
    option: str | None = Field(None, min_length=1, max_length=160)
    reason: str = Field("", max_length=240)
    idempotency_key: str | None = Field(None, min_length=1, max_length=160)


class MemoryDecision(HitlDecision):
    action: Literal["approve", "reject"]


class MemoryRollback(Strict):
    knowledge_version: str = Field(pattern=r"^kv_[0-9]{4,}$")


class SaveLibrary(Strict):
    session_id: str = Field(pattern=r"^wb_[0-9a-f]{32}$")
    artifact_id: str = Field(pattern=r"^art_[0-9a-f]{16}$")
    expected_data_version: str = Field(min_length=1, max_length=128)
    expected_parameter_version: str = Field(min_length=1, max_length=128)


class MaterialActive(Strict):
    active: bool


def _now():
    return datetime.now(timezone.utc).isoformat()


def _request_text(message):
    body = split_handoff(message["content"])[1]
    return unescape(body.removeprefix("<user_request>").partition("</user_request>")[0])


class _WorkbenchTransport(OfflineMockTransport):
    """The durable wire log already retains every turn. Discard mock request copies."""

    def complete(self, messages, tools):
        try:
            return super().complete(messages, tools)
        finally:
            self.requests.clear()


def _receipt_text(receipt, scope):
    """Use sealed counts and the query scope, never infer totals or years from a sample."""
    kind = receipt.get("artifact_kind")
    m = receipt.get("metrics", {})
    rows = receipt.get("l2_rows", (receipt.get("pagination") or {}).get("total_rows"))
    if not receipt.get("ok"):
        if (receipt.get("error") or {}).get("code") == "unsupported_strategy":
            return receipt["error"]["message"]
        return "有一项核查未取得结果，请在审校轨迹中查看原因。"
    if kind == "inventory":
        years = m.get("years", [])
        span = "、".join(map(str, years))
        if len(years) > 1 and years[-1] - years[0] + 1 == len(years):
            span = f"{years[0]}—{years[-1]}"
        period = f"{span} 年" if years else ""
        return f"{period}检测记录覆盖 {m['total_segments']:,} 个路段。"
    if kind == "measured_query":
        prefix = f"{scope['year']} 年 " if scope.get("year") is not None else ""
        metric = scope.get("metric") or next((r["metric"] for r in receipt.get("preview", []) if r.get("metric")), "")
        counts = m.get("state_counts", {})
        parts = [f"{prefix}{metric} 共 {m['record_count']:,} 条记录", f"有效 {m['count']:,} 条"]
        if m.get("mean") is not None:
            parts.append(f"均值 {m['mean']:.2f}")
        if m.get("missing") is not None:
            parts.append(f"缺测 {m['missing']:,} 条")
        for key, label in (("observed_zero", "实测零"), ("quality_blocked_excluded", "质量隔离"),
                           ("non_asphalt_excluded", "排除非沥青路面"), ("conflict", "冲突"),
                           ("not_available_at_origin", "起报年不可用")):
            if counts.get(key):
                parts.append(f"{label} {counts[key]:,} 条")
        if m.get("group_by") and rows is not None:
            parts.append(f"按选定字段汇总为 {rows:,} 组")
        return "，".join(parts) + "。"
    if kind == "normative_refs":
        return (f"查到 {rows} 条规范条款，其中 {m['verified_anchors']} 条已核验原文位置。可展开查看原文和表注。"
                if rows else "本次检索没有匹配的规范条款。")
    if kind == "project_documents":
        return f"查到 {rows} 条项目资料，供现场核对。" if rows else "当前项目未找到匹配的资料。"
    if kind == "historical_cases":
        if not m["cohort_total"]:
            return "本次检索没有匹配的历史案例。"
        return (f"匹配 {m['cohort_total']:,} 条历史记录，含 {m['parent_corridor_count']:,} 个走廊案例"
                f"和 {m['unit_subcase_count']:,} 个单元子案例，列出 {rows} 个代表案例。"
                "养护前后的 PCI 变化仅为观测结果，不能据此推断因果。")
    if kind == "readiness":
        return f"有 {m['baseline_segments']:,} 个路段具备基期数据，同址相邻年份可配对 {m['adjacent_pairs']:,} 组。"
    if kind == "screening":
        text = f"初筛得到 {m['candidate_count']:,} 个候选路段。"
        if m.get("spent_yuan") is not None:
            text += f"建议补测组合预计需 {m['spent_yuan']:,.2f} 元。"
        return text + "请按优先级核对各路段的必测项目。"
    if kind == "forecast":
        return (f"{m['total_segments']:,} 个路段中，{m['forecastable_segments']:,} 个可做 {m['horizon_years']} 年 {m.get('metric', 'PCI')} 预测，"
                f"共 {m['valid_values']:,} 个预测值。缺少基期数据的路段有 {m['missing_baseline_segments']:,} 个。")
    if kind == "plan":
        if not rows:
            return "本次试算没有返回可列入方案的路段。"
        horizon = m["horizon_years"]
        if m.get("decision_version") == "v4_1":
            mode = {"target_inversion": "目标反演", "gradient_remediation": "梯度治差",
                    "unified_milp": "多期连片优化"}[m["policy_mode"]]
            parts = [f"{horizon} 年期{mode}方案"]
            if m.get("effective_budget_yuan") is not None:
                parts.append(f"有效预算 {m['effective_budget_yuan']:,.2f} 元")
            if m["scheduled_sections"]:
                parts.append(f"拟安排 {m['scheduled_sections']:,} 个施工段，涉及 {m['scheduled_units']:,} 个单元")
            else:
                parts.append("本次未安排养护")
            parts.append(f"按参考单价估算支出 {m['spend_yuan']:,.2f} 元")
            panel = m["yearly_panel"]
            if all(y["kpi_status"] == "pass" for y in panel):
                outcome = "规划期各年目标均已达标。"
            elif any(y["kpi_status"] == "fail" for y in panel):
                outcome = "部分年度目标未达标，请核对年度看板中的路率、均值和资金缺口。"
            else:
                outcome = "部分年度目标待判定，请结合路况指标上下界复核。"
            return "，".join(parts) + "。" + outcome
        gap = f"本次仅覆盖 {horizon} 年，未覆盖所请求的 {m['requested_horizon']} 年。" if m.get("requested_horizon") else ""
        if m.get("plan_level") == "L1":
            if m.get("monitored_count"):
                return f"L1 初筛未发现养护需求，{m['monitored_count']:,} 个路段列入监测。" + gap
            return f"L1 需求初筛清单共 {rows:,} 条，L2 项目计价和 L3 施工条件待核。" + gap
        parts = [f"{horizon} 年期 {m['plan_level']} 方案"]
        if m.get("effective_budget_yuan") is not None:
            parts.append(f"有效预算 {m['effective_budget_yuan']:,.2f} 元")
        if m.get("scheduled_sections") is not None:
            parts.append(f"安排 {m['scheduled_sections']:,} 个施工段")
        if m.get("spend_yuan") is not None:
            parts.append(f"按参考单价估算支出 {m['spend_yuan']:,.2f} 元")
        return "，".join(parts) + "。" + gap
    if kind == "comparison":
        return f"已对比 {m['scenario_count']} 个情景，预算与支出差额见方案比较。" if rows else "暂无可比的情景差额。"
    if kind == "cell_trace":
        return f"已核验 {m['verified_count']} 个原始单元格，详见原格核验结果。"
    if kind == "project_memory":
        text = "工程备注已形成草稿，需经人工确认后生效。"
        if m.get("conflict_count"):
            text += f"项目记忆中有 {m['conflict_count']} 项未决冲突，需人工复核。"
        return text
    if kind == "hitl_request":
        return "请在确认卡中补充所需信息或提交复核决定。"
    if kind == "subagent_report":
        return ("证据核查已完成，核查依据见审校轨迹。" if m.get("status") == "completed"
                else "本次委托未完成全部核查，请在审校轨迹中查看缺口。")
    return ""


def _demo_delivery(receipts, evidence=None):
    lines, ids, kinds = [], [], []
    delivery = {"artifact_ids": ids, "deliverables": kinds}
    for r in receipts:
        if r["tool_name"] == "load_skill":
            continue
        aid, kind = r.get("artifact_id"), r.get("artifact_kind")
        scope = {}
        if r.get("ok") and aid:
            if aid in ids:
                continue
            ids.append(aid)
            eligible = r.get("status") in ("complete", "partial")
            if evidence:
                eligible, meta = evidence(aid)
                scope = meta.scope_summary
                # Tool messages can contain a shortened preview. Read only the
                # sealed aggregate metrics, never derive totals from those rows.
                r = r | {"metrics": meta.key_metrics, "l2_rows": meta.row_count}
            # Auxiliary records (e.g. a single year) are validated by ID even
            # when the ledger does not consider them a whole-scope delivery.
            if eligible and kind not in kinds:
                kinds.append(kind)
            if eligible and kind == "plan":
                delivery["plan_level"] = r["metrics"]["plan_level"]
        if text := _receipt_text(r, scope):
            lines.append(text)
    delivery["answer"] = "\n".join(dict.fromkeys(lines)) or "本轮没有可展示的工程结果，请查看审校轨迹。"
    return {"content": wire_bytes(delivery).decode()}


def _offline_visible_answer(result, receipts):
    """Translate host and legacy demo summaries only in the offline chat projection."""
    state = result.state
    validated = set(state.validated_artifact_ids)
    sources = {r["artifact_id"]: r for r in receipts if r.get("artifact_id") in validated}
    events = {event.text for event in state.event_receipts}
    requests = {c.request_id for c in state.review_cards}
    jobs = {c.job_id: c.status for c in state.job_cards}
    labels = {"queued": "排队中", "running": "运行中", "completed": "已完成", "failed": "失败",
              "cancelled": "已取消", "interrupted_recoverable": "已中断，可恢复"}
    lines, summaries = [], set()
    for line in result.answer.splitlines():
        key, _, rest = line.partition(" ")
        if key in requests:
            line = rest
        elif key in jobs:
            line = f"后台作业 {key} {labels[jobs[key]]}" + rest.removeprefix(jobs[key])
        elif line not in events and "art_" in line:
            # A legacy _demo line can combine a skill name and several tool
            # summaries. Use only the artifacts the host validated for this turn.
            cited = [sources[aid] for aid in ARTIFACT_REF.findall(line) if aid in sources]
            if cited:
                for r in cited:
                    text = _receipt_text(r, r["artifact"]["scope_summary"]) or "可在右侧查阅已核验的成果。"
                    if text not in summaries:
                        summaries.add(text)
                        lines.append(text)
                continue
        # The host sometimes appends the original answer after its own summary.
        if line not in summaries:
            lines.append(line)
    return ARTIFACT_REF.sub("相关成果", "\n".join(lines))


_AMOUNT = re.compile(r"([¥￥]?)\s*([+-]?\d{1,3}(?:,\d{3})+(?!\d)|[+-]?\d+)(\.\d+)?\s*(亿元?|万元?|元|[Mm](?![a-zA-Z]))?")


def _d4_plan_args(request):
    """Read exact yuan amounts, including a shared trailing unit in a comparison."""
    years = horizon_in(request) or 1
    if years not in (1, 5) or re.search(r"(?<!\d)(?:[两六七八九十]|[6-9]|\d{2})\s*年", request):
        raise HTTPException(422, "D4 仅有一年和五年规划快照。")
    try:
        tiers = load_research_stack_summary()["decision"]["available_budgets_yuan"][str(years)]
    except (OSError, ValueError, KeyError):
        raise HTTPException(503, "研究快照缺失或 SHA-256 校验失败。") from None
    amounts, next_start, shared = [], len(request), None
    for match in reversed(list(_AMOUNT.finditer(request))):
        currency, number, fraction, unit = match.groups()
        if request[match.end():].startswith("年") or unit in ("m", "M") and not currency:
            continue
        if not unit and not currency and request[match.end():next_start].strip() in {"和", "与", "、", "，", ",", "及", "对比"}:
            unit = shared
        if not (unit or currency or re.search(r"预算\s*(?:为|是|约|调至|改为|[:：=])?\s*$", request[:match.start()])):
            continue
        value = Decimal(number.replace(",", "") + (fraction or ""))
        amount = value * {"万": 10000, "亿": 100000000, "M": 1000000}.get((unit or "")[:1].upper(), 1)
        if amount not in tiers:
            options = "、".join(f"{v / 10000:g}" for v in tiers)
            raise HTTPException(422, f"D4 {years} 年快照不支持该预算，请选择 {options} 万元。")
        amounts.append(int(amount))
        next_start, shared = match.start(), unit
    compare = any(w in request for w in ("比较", "对比", "敏感"))
    budgets = list(dict.fromkeys(reversed(amounts)))
    if not budgets and any(s in request for s in ("万元", "亿元", "¥", "￥")):
        raise HTTPException(422, "请用阿拉伯数字和金额单位指定 D4 预算档位。")
    if compare and len(budgets) == 1:
        raise HTTPException(422, "D4 预算比较需要至少两个不同的同年限预算档位。")
    if not budgets and not compare:
        return [{"library_years": years}]
    return [{"library_years": years, "budget_yuan": v} for v in budgets or tiers[:2]]


def _nonplanning_request(text):
    return any(s in text for s in ("后台", "异步", "作业", "补参", "补充输入", "缺失输入", "记忆", "备注", "前提",
                                    "审校", "委托", "筛查", "补测", "工法适用"))


def _d4_request(text):
    if _nonplanning_request(text):
        return False
    return (any(s in text for s in ("方案", "预算", "规划", "养护计划"))
            or any(s in text for s in ("比较", "对比", "敏感")) and any(s in text for s in ("元", "万", "¥", "￥")))


def _v41_request(text):
    if _nonplanning_request(text):
        return False
    return _d4_request(text) or any(word in text for word in (
        "项目库", "目标反演", "反推资金", "梯度治差", "梯度治理", "逐年治差", "分年治差",
        "融合决策", "养护决策", "连片优化", "统一优化", "目标优良率", "目标优等率"))


def _route_workbench(text, *, route_ids=None):
    """Extract a closed set of planning controls from a local, offline request."""
    if re.search("MQI", text, re.I):
        raise _PlanConfirmation("融合决策模板按 PQI 规划，不支持 MQI 目标，请确认评定口径。")
    text = re.sub(r"(国道|省道)\s*(?=\d{1,5}(?:线|公路|[^\d年]|$))",
                  lambda m: "G" if m[1] == "国道" else "S", text)
    scope = _planning_scope(text, route_ids)
    text = _ROUTE_CODE.sub(" ", text)
    text = re.sub(r"(?<=[0-9一二两三四五六七八九十])\s+年", "年", text)
    years = horizon_in(text, strict=True)
    args = {"library_years": years or 5}
    if scope:
        args["scope"] = scope
    gap = r"\s*(?:(?:目标|达到|不低于|至少|为|是|约|提高到|控制在|≥|>=|[=:：])\s*)*"
    for field, label in (("target_good_rate", r"(?:优良|优等)路?率"),
                         ("target_pqi", r"(?:平均\s*)?PQI(?:\s*(?:均值|平均值))?")):
        match = re.search(label + gap + r"([+-]?\d+(?:\.\d+)?)", text, re.I)
        if match:
            args[field] = float(match[1])
    args.update(budget_controls(text))
    if any(s in text for s in ("梯度", "逐年治差", "分年治差")):
        args["policy_mode"] = "gradient_remediation"
    elif any(s in text for s in ("统一优化", "连片优化", "统一排程")):
        args["policy_mode"] = "unified_milp"
    elif any(s in text for s in ("反演", "反推", "达标", "目标", "质量优先", "优良率", "优等率", "优良路率", "优等路率")):
        args["policy_mode"] = "target_inversion"
    elif "target_good_rate" not in args and "target_pqi" not in args:
        args["policy_mode"] = "unified_milp"
    from .tools import PlanV41
    PlanV41.model_validate(args)
    return args


def _workbench_demo(messages, tools, *, session_id="", budget=None, planning_total=None, voi_budget=None, evidence=None,
                    research_road=False, forecast_version=None, decision_version=None, seed_snapshot=False,
                    plan_route_ids=None):
    """Route this request only. Actual results and delivery checks come from V6."""
    start = max(i for i, msg in enumerate(messages) if real_request(msg))
    request = _request_text(messages[start])
    current = []
    for msg in messages[start + 1:]:
        if msg["role"] != "tool":
            continue
        try:
            item, _ = json.JSONDecoder().raw_decode(msg["content"])
        except (TypeError, ValueError):
            continue
        if isinstance(item, dict) and item.get("tool_name"):
            current.append(item)
    key = sha256(wire_bytes([session_id, start, messages[start]])).hexdigest()[:16]

    def call(*specs):
        return {"content": None, "tool_calls": [
            {"id": f"workbench_{key}_{len(current)}_{i}", "type": "function",
             "function": {"name": name, "arguments": wire_bytes(args).decode()}}
            for i, (name, args) in enumerate(specs)
        ]}

    def task(skill, *specs):
        return call(("load_skill", {"skill_id": skill}), *specs)

    def mentions(*words):
        return any(word in request for word in words)

    def forecast_scope():
        if research_road or forecast_version in ("v3_3", "v3_4"):
            metrics = "RQI|RDI|SRI|PQI|PCI" + ("|PBI" if forecast_version == "v3_4" else "")
            if metric := re.search(rf"(?<![A-Z])({metrics})(?![A-Z])", request.upper()):
                return {"scope": {"metric": metric[0]}}
        return {}

    def plan_budget(years):
        amount = planning_total if years == 5 and planning_total is not None else budget
        return 100000 if amount is None else amount

    if not current:
        if mentions("后台", "异步", "作业"):
            job_type = "multi_scenario_plan" if mentions("多情景", "多方案") else "full_forecast"
            years = horizon_in(request) or 5
            job = {"job_type": job_type, "horizon_years": years}
            if job_type == "multi_scenario_plan":
                job["budget_yuan"] = plan_budget(years)
            elif forecast_version == "v3_4":
                job.update(forecast_scope())
            return task("async_hitl_workflow", ("submit_background_job", job))
        if mentions("补参", "补充输入", "缺失输入"):
            return task("async_hitl_workflow", ("request_human_confirmation", {
                "kind": "request_missing_inputs", "question": "请补充本次核查的路段或检测年份。",
                "idempotency_key": f"input-{key}"}))
        if mentions("记忆", "备注", "前提"):
            return task("async_hitl_workflow", ("propose_project_memory", {
                "kind": "engineering_note", "payload": {"topic": "工程备注", "note": request[:240]}}))
        if mentions("审校", "委托"):
            return task("multi_agent_review_and_delegation", ("delegate_subagent", {
                "role": "evidence_auditor", "goal": "核对当前项目的证据覆盖"}))
        if mentions("筛查", "补测", "工法适用"):
            return task("normative_treatment_screening", ("screen_treatments_and_voi", {
                "voi_budget_yuan": 10000 if voi_budget is None else voi_budget}))
        if decision_version == "v4_1" and _v41_request(request):
            return task("portfolio_plan_and_budget_tradeoff", (
                "generate_maintenance_plan", _route_workbench(request, route_ids=plan_route_ids)))
        if (research_road and decision_version is None or seed_snapshot and decision_version == "v4") and _d4_request(request):
            args = _d4_plan_args(request)
            return task("portfolio_plan_and_budget_tradeoff", *(("generate_maintenance_plan", a) for a in args))
        if mentions("方案", "预算", "规划"):
            years = 5 if horizon_in(request) == 5 else 1
            amount = plan_budget(years)
            plans = [("generate_maintenance_plan", {"library_years": years, "budget_yuan": amount})]
            if mentions("比较", "对比", "敏感"):
                plans.append(("generate_maintenance_plan", {"library_years": years, "budget_yuan": 2 * amount}))
            return task("portfolio_plan_and_budget_tradeoff", *plans)
        if mentions("预测", "五年", "衰减"):
            args = {"horizon_years": horizon_in(request) or 5}
            args.update(forecast_scope())
            return task("five_year_deterioration_forecast", ("run_performance_forecast", args))
        if mentions("案例", "历史工程"):
            return call(("search_historical_cases", {"case_level": "all", "top_k": 5}))
        if mentions("项目资料", "项目文档"):
            return call(("search_project_documents", {"list_only": True, "include_unknown_availability": True}))
        if mentions("规范", "微表处", "条款"):
            query = "微表处" if "微表处" in request or request.strip() == "规范" else request[:160]
            return task("normative_and_case_synthesis", ("lookup_normative_clauses", {"query": query, "top_k": 5}))
        if mentions("实测", "缺测", "原表", "盘点"):
            calls = [("inspect_project_inventory", {})]
            if mentions("实测", "缺测", "原表"):
                year = re.search(r"(?<!\d)((?:19|20)\d{2})\s*年", request)
                metric = re.search(r"(?<![A-Za-z])(PQI|PCI|RQI|RDI|SRI|PBI|PWI|PSSI)(?![A-Za-z])", request.upper())
                scope = {"metric": metric[0] if metric else "PCI"}
                if year:
                    scope["year"] = int(year[1])
                query = {"scope": scope}
                if mentions("分组", "汇总", "按路线", "按方向", "按车道", "按年份"):
                    groups = {"路线": "route", "方向": "direction", "车道": "lane", "年份": "year",
                              "管理区段": "section", "状态": "state", "路段": "segment_id"}
                    query["group_by"] = [key for label, key in groups.items() if label in request] or ["route"]
                calls.append(("query_measured_records", query))
            return task("data_inventory_audit", *calls)
        return _demo(messages, tools)
    elif current[-1]["tool_name"] == "submit_background_job" and current[-1].get("ok"):
        job_id = current[-1].get("metrics", {}).get("job_id")
        if job_id:
            delivery = {"answer": f"后台作业已受理，编号 {job_id}。请在治理与作业中查看进度。",
                        "job_ids": [job_id], "artifact_ids": [], "deliverables": []}
            return {"content": wire_bytes(delivery).decode()}
    elif current[-1]["tool_name"] == "propose_project_memory" and current[-1].get("ok"):
        event_id = next((r.get("event_id") for r in current[-1].get("preview", []) if r.get("event_id")), None)
        if event_id:
            return call(("request_human_confirmation", {
                "kind": "confirm_memory_proposal", "question": "请确认是否保留本轮工程备注？",
                "memory_event_id": event_id, "idempotency_key": f"confirm-{event_id}"}))
    elif current[-1]["tool_name"] == "generate_maintenance_plan":
        ids = [r["artifact_id"] for r in current if r.get("artifact_kind") == "plan" and r.get("artifact_id")]
        if len(ids) > 1:
            return call(("compare_scenarios_and_sensitivity", {"artifact_ids": ids}))
    return _demo_delivery(current, evidence)


def _usage(path, max_calls):
    used = 0
    if path.is_file() and not path.is_symlink():
        try:
            with connect(path, read_only=True) as db:
                tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "calls" in tables:
                    used, = db.execute("SELECT count(*) FROM calls").fetchone()
                if "budget" in tables:
                    row = db.execute("SELECT cap FROM budget WHERE id=1").fetchone()
                    if row:
                        max_calls = row[0]
        except (OSError, sqlite3.Error):
            # The transport enforces the ledger atomically, independent of this display.
            used = None
    return {"used": used, "max_calls": max_calls}


def _receipt_panel(receipt):
    name = receipt.get("tool_name")
    kind = receipt.get("artifact_kind") or (_REGISTRY[name][1] if name in _REGISTRY else None)
    return KIND_PANEL.get(kind, "review_trace")


def resolve_turn_panels(turn, *, hitl_requests=(), jobs=(), subagent_reports=()):
    """Resolve only the selected turn's evidence plus actionable host work."""
    if hasattr(turn, "model_dump"):
        turn = turn.model_dump(mode="json")
    receipts = turn.get("receipts", [])
    skills = turn.get("loaded_skills", [])
    present = {_receipt_panel(r) for r in receipts if r.get("ok", True)}
    present.update(SKILL_PANEL.get(s) for s in skills)
    actionable = any(r.get("status", "pending") == "pending" and r.get("current", True) for r in hitl_requests)
    if actionable or jobs:
        present.add("governance_ops")
    if (receipts or skills or subagent_reports or turn.get("subagent_reports") or turn.get("reviewer_history")
            or any(s.get("run_type") == "tool" for s in turn.get("trace_steps", []))):
        present.add("review_trace")
    panels = [panel for panel in PANEL_KINDS if panel in present]
    hint = "governance_ops" if actionable else next((p for p in PRIORITY if p in present), None)
    return panels, hint


def _telemetry(path, session_id):
    events = {}
    digest = sha256(session_id.encode()).hexdigest()
    if not path.is_file() or path.is_symlink():
        return events
    with path.open("rb") as stream:
        for line in stream:
            try:
                item = json.loads(line)
            except (ValueError, UnicodeError):
                continue  # A concurrent append may not be complete yet.
            if not isinstance(item, dict) or type(item.get("turn")) is not int:
                continue
            # Sealed TurnRecorder emits session_hash. Older records may use explicit IDs.
            identifiers = [item[k] for k in ("session_id", "sid") if k in item]
            if identifiers and any(value != session_id for value in identifiers):
                continue
            if "session_hash" in item and item["session_hash"] != digest:
                continue
            if identifiers or item.get("session_hash") == digest:
                events[item["turn"]] = item
    return events


def _public_meta(meta):
    return meta.model_dump(mode="json", exclude={"storage_path"})


def _job_view(job):
    return {k: job[k] for k in ("job_id", "job_type", "turn", "status", "progress", "artifact_id",
                                "as_of_year", "created_at", "finished_at", "exit_reason") if k in job}


def _memory_view(state):
    versions = dict.fromkeys(["kv_0000", *(e["knowledge_version"] for e in state.events)])
    return {"knowledge_version": state.knowledge_version, "versions": list(versions),
            "records": [r.model_dump(mode="json") for r in state.records],
            "conflicts": [c.model_dump(mode="json") for c in state.detect_conflicts()]}


def _has_table(path, table):
    if not path.is_file():
        return False
    with connect(path, read_only=True) as db:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


class _ResearchOverrideAdapter(ResearchDomainAdapter):
    """Verify the sealed base as usual, and delegate only explicitly selected tools."""

    def __init__(self, manager, project_id, version, **overrides):
        options = self.stack_profile.adapter_options("workspace", project_id)
        super().__init__("workspace", manager, project_id, version, **options)
        self._overrides = overrides
        self._selected = DomainAdapter("workspace", manager, project_id, version, **(options | overrides))

    def execute(self, tool_name, args, scope, **kwargs):
        key = {"run_performance_forecast": "forecast_version", "generate_maintenance_plan": "decision_version"}
        if key.get(tool_name) in self._overrides:
            self.stack_profile.check_adapter(self)
            if (self._selected.current_versions() != (self.data_version, self.parameter_version)
                    or any(getattr(self._selected, k) != v for k, v in self._overrides.items())):
                raise ValueError("stale_version_conflict")
            return self._selected.execute(tool_name, args, scope, **kwargs)
        return super().execute(tool_name, args, scope, **kwargs)


def _session_flags(corpus, forecast, decision=None, prompt_variant="default"):
    return FeatureFlags(prompt_variant=prompt_variant, default_corpus_version=corpus,
                        default_forecast_version=forecast or "v3_1",
                        pin_forecast_version=forecast in ("v3_1", "v3_3"),
                        default_decision_version=decision or "v3", pin_decision_version=decision in ("v3", "v4"))


def _public_session(row):
    return {k: v for k, v in row.items() if k not in ("forecast_version", "decision_version") or v is not None}


class _SessionHistory(SessionStore):
    """Open the persisted prefix, never regenerate it from today's project or transport."""

    def __init__(self, root, row):
        self.path = state_path(root, "v6_sessions.sqlite3")
        self.sid = row["session_id"]
        with connect(self.path, read_only=True) as db:
            saved = db.execute("SELECT binding,prefix FROM sessions WHERE sid=?", (self.sid,)).fetchone()
        if not saved:
            raise HTTPException(404, "会话绑定不存在。")
        binding, prefix = json.loads(saved[0]), saved[1]
        self.backend = binding["backend"]
        profile = get_stack_profile(row["stack_profile"])
        corpus = "v4_3" if profile.name == "legacy" and binding.get("corpus_version") == "v4_3" else "v4_1"
        selectors = (corpus, row["forecast_version"], row["decision_version"])
        self.flags = _session_flags(*selectors)
        if row["mode"] == "qwen":
            # Older Qwen sessions keep their default prefix. Only an exact binding selects the new prompt.
            workbench = _session_flags(*selectors, prompt_variant="workbench")
            if binding.get("flags_sha256") == workbench.flags_sha256:
                self.flags = workbench
        self.stack = runtime_stack_binding(profile, self.backend, row["project_id"], self.flags,
                                           has_overlay=binding.get("has_overlay", False))
        if (self.backend != "workspace" or binding["project_id"] != row["project_id"]
                or binding.get("stack_profile", "legacy") != profile.name
                or binding.get("enable_universal_forecast_v3_4") != self.stack.get("enable_universal_forecast_v3_4")
                or binding.get("pin_forecast_version") != self.stack.get("pin_forecast_version")
                or binding.get("enable_template_decision_v4_1") != self.stack.get("enable_template_decision_v4_1")
                or binding.get("pin_decision_version") != self.stack.get("pin_decision_version")
                or binding.get("decision_version") != self.stack.get("decision_version")
                or binding.get("flags_sha256") != self.flags.flags_sha256
                or any(binding.get(k) != v for k, v in self.stack.items())
                or binding["offline"] != (row["mode"] == "offline")):
            raise HTTPException(409, "会话记录与项目绑定不符。")
        self.binding = binding
        self.tenant = self.backend, row["project_id"]
        self.thread = thread_key(*self.tenant, self.sid)
        self.versions = binding["data_version"], binding["parameter_version"]
        self.system_prompt = json.loads(prefix)[0]["content"]
        self.snapshot = dict(flags_sha256=binding["flags_sha256"],
                             prefix_sha256=sha256(prefix).hexdigest(),
                             prompt_sha256=sha256(self.system_prompt.encode()).hexdigest())

    def turns_and_inputs(self):
        with connect(self.path, read_only=True) as db:
            db.execute("BEGIN")
            results = self.replay(_db=db)
            rows = db.execute("SELECT turn,messages FROM turns WHERE sid=?", (self.sid,))
            inputs = {n: next((_request_text(m) for m in reversed(json.loads(messages)) if real_request(m)), "")
                      for n, messages in rows}
        return results, inputs


# The sealed managers' constructors also run migrations, acquire leases, expire
# requests or recover workers. History uses just their bound read projections.
class _MemoryHistory(ProjectMemoryStore):
    def __init__(self, history):
        self.path = state_path(history.path.parent, "project_memory.sqlite3")
        self.tenant, self.versions = history.tenant, history.versions

    def view(self):
        if not _has_table(self.path, "memory_events"):
            return {"knowledge_version": "kv_0000", "versions": ["kv_0000"], "records": [], "conflicts": []}
        return _memory_view(self.state())


class _HitlHistory(HitlQueue):
    def __init__(self, history, current_versions):
        self.path = state_path(history.path.parent, "v6_events.sqlite3")
        self.tenant, self.versions, self.thread = history.tenant, history.versions, history.thread
        self.current_versions = lambda: current_versions

    def view(self):
        if not _has_table(self.path, "hitl_requests"):
            return []
        with connect(self.path, read_only=True) as db:
            db.execute("BEGIN")
            ids = db.execute("SELECT request_id FROM hitl_requests WHERE thread=? ORDER BY rowid", (self.thread,))
            # A GET can display elapsed TTL but only a live queue may commit expiry events.
            records = [self._get(db, rid, 0) for rid, in ids]
        for record in records:
            if record["status"] == "pending" and record["expires_at"] <= time():
                record.update(status="expired", timeout=True)
            record["current"] = self.is_current(record)
        return records


class _JobHistory(AsyncJobManager):
    def __init__(self, history):
        self.path = state_path(history.path.parent, "v6_events.sqlite3")
        self.thread, self.binding = history.thread, history.binding

    def view(self):
        return [_job_view(job) for job in self.list()] if _has_table(self.path, "jobs") else []


class _SubagentHistory(SubagentManager):
    def __init__(self, history):
        self.path = state_path(history.path.parent, "v6_subagents.sqlite3")
        self.thread = history.thread

    def view(self):
        return self.list() if _has_table(self.path, "subagent_runs") else []


_SAFE_ERROR_ALLOWLIST = frozenset({"请上传非空 PDF、DOCX、TXT、Markdown 或图片文件。",
                                   supplemental_tables.FORMAT_ERROR})


def _safe_error(exc):
    # Never echo arbitrary exceptions, input values, Pydantic contexts or transport errors.
    msg = str(exc.args[0]) if exc.args else ""
    if isinstance(exc, (ValueError, KeyError)) and (
            msg in _SAFE_ERROR_ALLOWLIST or re.fullmatch(r"[\u3400-\u9fff，。？！、；：≤（）\s0-9]{1,160}", msg)):
        return msg
    return "操作未完成，请核对输入、项目版本和本地配置。"


async def _read_bounded_body(request: Request, limit: int) -> bytes:
    too_large = "上传文件超过大小上限（100 MB）。"
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise HTTPException(422, "上传请求长度无效。")
        length = length.lstrip("0") or "0"
        if len(length) > len(str(limit)) or int(length) > limit:
            raise HTTPException(413, too_large)
    body = BytesIO()
    async for chunk in request.stream():
        if body.tell() + len(chunk) > limit:
            raise HTTPException(413, too_large)
        body.write(chunk)
    return body.getvalue()


def _headers(response):
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "Referrer-Policy": "no-referrer", "Content-Security-Policy": CSP})
    return response


def create_agent_v6_app(state_dir=None, *, default_mode="qwen", surge=False, max_calls=120,
                        evolution_db=None, policy_version=None, projects_root=None):
    if default_mode not in {"qwen", "offline"}:
        raise ValueError("default_mode 必须是 qwen 或 offline")
    if max_calls is not None and (type(max_calls) is not int or not 1 <= max_calls <= 500):
        raise ValueError("内网调用额度应为 1 至 500，或设为 None 表示无上限")
    state_root = Path(state_dir or DEFAULT_STATE).expanduser().resolve()
    manager = UnifiedProjectManager(projects_root)
    # Validate both roots before creating state, even when every project is in the trash.
    if state_root.is_relative_to(manager.projects_root) or manager.projects_root.is_relative_to(state_root):
        raise ValueError("会话状态和工程项目须使用相互独立的目录。")
    registry_path = state_path(state_root, "workbench_sessions.sqlite3")
    ledger = state_path(state_root, "v6_qwen_unlimited.sqlite3" if max_calls is None else "v6_qwen.sqlite3")
    artifacts = ArtifactStore(state_root)
    host_token = secrets.token_hex(32)
    lock = RLock()
    # An immediate restore must not revive an in-flight write. Renames leave this version alone.
    last_deletion: dict[str, str] = {}
    runtimes: dict[str, AgentV6Runtime] = {}
    runtime_locks = WeakValueDictionary()
    with connect(registry_path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS workbench_sessions(
            session_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
            mode TEXT NOT NULL CHECK(mode IN ('qwen','offline')), created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            stack_profile TEXT NOT NULL DEFAULT 'legacy' CHECK(stack_profile IN ('legacy','research_v4')))""")
        if "stack_profile" not in {r[1] for r in db.execute("PRAGMA table_info(workbench_sessions)")}:
            db.execute("""ALTER TABLE workbench_sessions ADD COLUMN stack_profile TEXT NOT NULL DEFAULT 'legacy'
                          CHECK(stack_profile IN ('legacy','research_v4'))""")
        if "forecast_version" not in {r[1] for r in db.execute("PRAGMA table_info(workbench_sessions)")}:
            db.execute("""ALTER TABLE workbench_sessions ADD COLUMN forecast_version TEXT DEFAULT NULL
                          CHECK(forecast_version IN ('v3_1','v3_3','v3_4'))""")
        if "decision_version" not in {r[1] for r in db.execute("PRAGMA table_info(workbench_sessions)")}:
            db.execute("""ALTER TABLE workbench_sessions ADD COLUMN decision_version TEXT DEFAULT NULL
                          CHECK(decision_version IN ('v3','v4','v4_1'))""")
        db.execute("""CREATE TABLE IF NOT EXISTS workbench_bindings(
            session_id TEXT PRIMARY KEY, data_version TEXT NOT NULL, parameter_version TEXT NOT NULL,
            policy_version TEXT NOT NULL, experience_version TEXT NOT NULL, project_json TEXT NOT NULL)""")

    def clean_project_id(project_id):
        if (not re.fullmatch(r"[\w-][\w.-]{0,95}", project_id)
                or project_id.casefold() in {"empty", "_staging"}
                or project_id.casefold() == ROAD and project_id != ROAD):
            raise HTTPException(422, "项目标识无效。")
        return project_id

    def project_meta(project_id):
        with lock:
            try:
                return manager.get_project(clean_project_id(project_id))
            except (KeyError, ValueError) as exc:
                if isinstance(exc, ValueError) and str(exc) != f"Unknown project: {project_id}":
                    raise
                raise HTTPException(404, "项目不存在或已移至回收站。") from None

    def project_view(meta):
        if meta.data_source == "read_only_mount":
            meta = seed_identity(meta)
        data = meta.model_dump(mode="json")
        return dict(data, seed_backed=manager.seed_backed(meta.project_id), has_overlay=manager.has_overlay(meta.project_id))

    def project_inventory():
        with lock:
            projects, trash = [], []
            for meta in manager.project_identities():
                if meta.deleted_at:
                    trash.append(meta)
                elif meta.data_source == "read_only_mount":
                    projects.append(meta)
                else:
                    projects.append(project_parameters.effective_metadata(manager.project_dir(meta.project_id), meta))
            return {"projects": [project_view(m) for m in projects], "trash": [project_view(m) for m in trash]}

    def registry_row(session_id):
        with connect(registry_path, read_only=True) as db:
            row = db.execute("SELECT * FROM workbench_sessions WHERE session_id=?", (session_id,)).fetchone()
        if not row:
            raise HTTPException(404, "会话不存在。")
        return dict(zip(SESSION_FIELDS, row))

    def _session_lock(session_id):
        if not re.fullmatch(r"wb_[0-9a-f]{32}", session_id):
            raise HTTPException(404, "会话不存在。")
        with lock:
            return runtime_locks.setdefault(session_id, RLock())

    def _session_adapter(row, version):
        profile = get_stack_profile(row["stack_profile"])
        options = {k: row[k] for k in ("forecast_version", "decision_version") if row[k] is not None}
        try:
            if options:
                if profile.name == "research_v4":
                    return _ResearchOverrideAdapter(manager, row["project_id"], version, **options)
                base = profile.adapter_options("workspace", row["project_id"])
                return DomainAdapter("workspace", manager, row["project_id"], version, **(base | options))
            return profile.build_adapter("workspace", manager, row["project_id"], version)
        except (OSError, ValueError, KeyError) as exc:
            if profile.name == "research_v4" and (not isinstance(exc, ValueError) or "SHA-256" in str(exc)):
                raise HTTPException(503, "研究快照缺失或 SHA-256 校验失败。") from None
            raise

    def _freeze(session_id, meta, mode, stack_profile, forecast_version, decision_version):
        # Mirror the sealed runtime's prefix and binding without opening any model transport.
        # Its base policy is implicit in SessionStore. The workbench records all four versions.
        flags = _session_flags("v4_3" if stack_profile == "legacy" else "v4_1", forecast_version, decision_version,
                               prompt_variant="workbench" if mode == "qwen" else "default")
        policy = session_policy(state_root, session_id, evolution_db, policy_version)
        skills = SkillLoader(overlay_dir=policy.overlay_dir, enable_experience=flags.enable_experience_bank,
                             enable_patches=flags.enable_evolution_overlay)
        context = ContextManager(skills=skills, flags=flags, overlay_dir=policy.overlay_dir)
        binding = dict(project_id=meta.project_id, data_version=meta.data_version,
                       parameter_version=meta.parameter_version or "not_provided", backend="workspace",
                       offline=mode == "offline", **runtime_stack_binding(
                           get_stack_profile(stack_profile), "workspace", meta.project_id, flags,
                           has_overlay=manager.has_overlay(meta.project_id)))
        if policy.overlay_dir:
            binding.update(policy_version=policy.policy_version, experience_version=policy.experience_version,
                           policy_digest=policy.digest, enable_experience_bank=flags.enable_experience_bank,
                           enable_evolution_overlay=flags.enable_evolution_overlay)
        SessionStore(state_root, session_id, binding, context.prefix_bytes, flags=flags)
        return (session_id, binding["data_version"], binding["parameter_version"], policy.policy_version,
                policy.experience_version, meta.model_dump_json())

    def _project_status(history):
        with connect(registry_path, read_only=True) as db:
            saved = db.execute("""SELECT data_version,parameter_version,policy_version,experience_version,project_json
                                  FROM workbench_bindings WHERE session_id=?""", (history.sid,)).fetchone()
        pinned = (history.binding.get("policy_version", "pol_0000"), history.binding.get("experience_version", "ev_0000"))
        if saved and saved[:4] != (*history.versions, *pinned):
            raise HTTPException(409, "会话版本记录不一致。")
        try:
            meta = project_meta(history.tenant[1])
        except (HTTPException, ValueError, OSError):
            meta = None
        current = (meta.data_version, meta.parameter_version or "not_provided") if meta else None
        reason = ""
        if current != history.versions:
            reason = "项目数据或参数已更新，本会话仅供查阅。请新建会话继续分析。"
        elif policy_version is not None and policy_version != pinned[0]:
            reason = "当前策略版本已变更，本会话仅供查阅。请新建会话继续分析。"
        project = meta or {"project_id": history.tenant[1]}
        if reason and saved:
            project = json.loads(saved[4])
            if meta:
                project["display_name"] = meta.display_name
        return project, current, reason

    def _runtime(row, meta, history):
        # Called only under the per-session lock. Never hold the project lock across inference.
        session_id = row["session_id"]
        flags = history.flags
        with lock:
            cached = runtimes.get(session_id)
        if cached:
            return cached
        adapter = _session_adapter(row, meta.data_version)
        adapter.check_output(state_root)
        if row["mode"] == "offline":
            routes = tuple(meta.route_ids)
            if row["decision_version"] == "v4_1":
                routes += tuple(manager.imported_names(meta)[0])
            script = partial(_workbench_demo, session_id=session_id,
                             forecast_version=row["forecast_version"], decision_version=row["decision_version"],
                             research_road=row["stack_profile"] == "research_v4" and adapter.uses_seed_snapshot,
                             seed_snapshot=adapter.uses_seed_snapshot, plan_route_ids=routes,
                             budget=getattr(meta.parameters, "budget_yuan", None),
                             planning_total=meta.parameters.planning.total_yuan if meta.parameters else None,
                             voi_budget=getattr(meta.parameters, "voi_budget_yuan", None))
            transport = _WorkbenchTransport(script=script, flags=flags)
            transport.plan_routes = routes
        else:
            try:
                transport = IntranetQwenTransport(state_root, session_id=session_id, max_calls=max_calls,
                                                  surge=surge, flags=flags, ledger_scope="agent-v6-workbench")
            except (ValueError, OSError):
                raise HTTPException(503, "内网 Qwen4 配置或额度不可用，请检查配置或新建离线会话。") from None
        runtime = AgentV6Runtime(adapter, state_root, transport, session_id=session_id, flags=flags,
                                 saved_system_prompt=history.system_prompt,
                                 evolution_db=evolution_db, policy_version=policy_version, stack_profile=row["stack_profile"])
        if isinstance(transport, _WorkbenchTransport):
            live = proxy(runtime)

            def evidence(aid):
                eligible = any(entry.artifact_id == aid and entry.deliverable for entry in live.state.artifact_ledger)
                return eligible, artifacts.meta(session_id, aid)

            transport.script = partial(transport.script, evidence=evidence)
        with lock:
            runtimes[session_id] = runtime
        return runtime

    def _release_idle(session_id):
        # A cancelled job can still be unwinding. Its durable status alone is not a
        # safe reason to join its pool on a request thread.
        with lock:
            runtime = runtimes.get(session_id)
        if not runtime:
            return
        jobs = runtime.registry.jobs
        if jobs:
            with jobs._lock:
                if any(not future.done() for _, future in jobs._tasks.values()):
                    return
        if runtime.registry.subagents and runtime.registry.subagents.list(active_only=True):
            return
        try:
            runtime.close()
        finally:
            with lock:
                runtimes.pop(session_id, None)

    def _reap_workers():
        with lock:
            sessions = list(runtimes)
        for sid in sessions:
            session_lock = _session_lock(sid)
            if session_lock.acquire(blocking=False):
                try:
                    _release_idle(sid)
                finally:
                    session_lock.release()

    @contextmanager
    def _chat_runtime(row):
        history = _SessionHistory(state_root, row)
        try:
            # Serialize the version check and initialization with local parameter edits.
            # The expensive run_turn happens after releasing the project lock.
            with lock:
                meta, _, reason = _project_status(history)
                if reason:
                    raise HTTPException(409, reason)
                runtime = _runtime(row, meta, history)
                if runtime.registry.adapter.current_versions() != history.versions:
                    raise HTTPException(409, "项目数据或参数已更新，请新建会话。")
            yield runtime
        finally:
            _release_idle(history.sid)

    @lru_cache(maxsize=128)
    def preview(session_id, aid, kind, stamp):
        # Only small previews are retained. Each new revision is verified by ArtifactStore.read.
        rows = artifacts.read(session_id, aid)
        extra = {}
        if kind == "forecast":
            extra["missing_reasons"] = dict(Counter(r["reason"] for r in rows if r.get("reason")))
        if kind == "screening":
            selected = [p for r in rows for p in r.get("selected_packages", [])]
            extra["selected_packages"] = selected[:50]
            extra["selected_package_count"] = len(selected)
        if kind == "scenario_plan":
            extra["scenario_names"] = list(dict.fromkeys(r["scenario"] for r in rows if r.get("scenario")))
        return [dict(r, artifact_row_index=i) for i, r in enumerate(rows[:15])], extra

    def _serialize_receipt(session_id, data):
        data["panel_id"] = _receipt_panel(data)
        aid = data.get("artifact_id")
        if not aid:
            return data
        meta = artifacts.meta(session_id, aid)
        stat = (state_root / "artifacts" / session_id / (aid + ".json")).lstat()
        rows, extra = preview(session_id, aid, meta.artifact_kind,
                              (stat.st_mtime_ns, stat.st_size, stat.st_ino, meta.content_sha256))
        data.update(artifact=_public_meta(meta), artifact_kind=meta.artifact_kind, metrics=meta.key_metrics,
                    panel_id=KIND_PANEL.get(meta.artifact_kind, "review_trace"), l2_preview=rows,
                    l2_rows=meta.row_count, **extra)
        if data.get("background"):
            data["status"] = meta.status
        return data

    def snapshot(session_id, *, focus_turn=None):
        row = registry_row(session_id)
        history = _SessionHistory(state_root, row)
        project, current, reason = _project_status(history)
        turns = []
        results, user_texts = history.turns_and_inputs()
        telemetry = _telemetry(state_root / "telemetry.jsonl", session_id)
        hitl = _HitlHistory(history, current).view()
        jobs = _JobHistory(history).view()
        subagents = _SubagentHistory(history).view()
        for result in results:
            n = result.state.turn
            receipts = [_serialize_receipt(session_id, r.model_dump(mode="json")) for r in result.receipts]
            turn_jobs = [j for j in jobs if j["turn"] == n]
            for job in turn_jobs:
                if job["status"] == "completed" and job["artifact_id"] and not any(
                        r.get("artifact_id") == job["artifact_id"] for r in receipts):
                    # A background result is viewable locally. This does not grant delivery authority.
                    receipts.append(_serialize_receipt(session_id, {
                        "tool_name": "submit_background_job", "artifact_id": job["artifact_id"],
                        "summary": "后台成果", "ok": True, "background": True}))
            reports = []
            for run in subagents:
                if run["turn"] != n:
                    continue
                packet = {}
                if run["report_artifact_id"]:
                    packet, = artifacts.read(session_id, run["report_artifact_id"])
                reports.append(packet | run)
            skills = list(dict.fromkeys(r["metrics"]["skill_id"] for r in receipts
                                        if r["ok"] and r["tool_name"] == "load_skill" and r["metrics"].get("skill_id")))
            event = telemetry.get(n, {})
            steps = event.get("spans", [])
            request_ids = [r["metrics"]["request_id"] for r in receipts
                           if r.get("artifact_kind") == "hitl_request" and r["metrics"].get("request_id")]
            pending = [h for h in hitl if h["request_id"] in result.state.review_request_ids]
            panels, hint = resolve_turn_panels({"receipts": receipts, "loaded_skills": skills, "trace_steps": steps},
                                                hitl_requests=pending, jobs=turn_jobs, subagent_reports=reports)
            level = next((r["metrics"]["plan_level"] for r in receipts if r["metrics"].get("plan_level")), None)
            warnings = list(result.gate_failures)
            warnings.extend(i["message"] for r in receipts for i in r.get("issues", []) if i.get("message"))
            blocked = bool({"privacy", "context_budget", "prefix_drift"}.intersection(result.gate_failures))
            answer = _offline_visible_answer(result, receipts) if row["mode"] == "offline" else result.answer
            turns.append(dict(turn=n, user_text="本轮输入未保存" if blocked else user_texts.get(n, ""), answer=answer,
                              delivery_status=result.delivery_status, deliverables=result.state.validated_artifact_ids,
                              plan_level=level, warnings=warnings, failure_reason=next(iter(result.gate_failures), None),
                              receipts=receipts, loaded_skills=skills, panels=panels, active_panel_hint=hint,
                              trace_steps=steps, subagent_reports=reports, telemetry=event, request_ids=request_ids))
        selected = next((t for t in turns if t["turn"] == focus_turn), None) if focus_turn else (turns[-1] if turns else None)
        if focus_turn and selected is None:
            raise HTTPException(404, "该会话没有这一轮。")
        latest = results[-1].state if results else SessionState(
            session_id=session_id, project_id=row["project_id"], data_version=history.versions[0],
            parameter_version=history.versions[1], policy_version=history.binding.get("policy_version", "pol_0000"),
            experience_version=history.binding.get("experience_version", "ev_0000"))
        state = latest.model_dump(mode="json", include={
            "data_version", "parameter_version", "policy_version", "experience_version",
            "activated_experience_ids", "active_scope"})
        state.update(history.stack)
        state.setdefault("corpus_version", history.flags.default_corpus_version)
        state.setdefault("enable_pcst_subgraph", history.flags.enable_pcst_subgraph)
        if hasattr(project, "model_dump"):
            project = project_view(project)
        return {"session": _public_session(row), "project": project, "turns": turns, "read_only": bool(reason), "read_only_reason": reason,
                "hitl_requests": hitl, "memory": _MemoryHistory(history).view(), "jobs": jobs, "subagents": subagents,
                "state": state, "llm_usage": _usage(ledger, max_calls), "panels": selected["panels"] if selected else [],
                "active_panel_hint": selected["active_panel_hint"] if selected else None,
                "selected_turn": selected["turn"] if selected else None}

    @asynccontextmanager
    async def lifespan(_app):
        stop = asyncio.Event()

        async def reap():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except TimeoutError:
                    if runtimes:
                        await run_in_threadpool(_reap_workers)

        worker = asyncio.create_task(reap())
        try:
            yield
        finally:
            stop.set()
            await worker
            # AsyncJobManager.close waits for its pool and releases its worker lease.
            for runtime in list(runtimes.values()):
                await run_in_threadpool(runtime.close)
            runtimes.clear()
            preview.cache_clear()

    app = FastAPI(title="公路养护决策助手 V6", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtimes = runtimes
    app.state.state_dir = state_root

    @app.middleware("http")
    async def security(request: Request, call_next):
        client = request.client.host if request.client else None
        # Check the actual peer and the HTTP authority before issuing a cookie or a token.
        if (client not in LOOPBACK | {"testclient"}
                or not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\]|testserver)(?::[0-9]{1,5})?",
                                    request.headers.get("host", ""), re.I)
                or request.url.hostname == "testserver" and client != "testclient"):
            return _headers(JSONResponse({"detail": "仅允许本机访问工作台。"}, status_code=403))
        if request.method in {"POST", "DELETE"}:
            origin = request.headers.get("origin")
            site = request.headers.get("sec-fetch-site")
            token = request.headers.get("x-v6-host-token", request.cookies.get(HOST_COOKIE, ""))
            if ((origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
                    or site not in (None, "same-origin", "none")
                    or not token.isascii() or not secrets.compare_digest(token, host_token)):
                return _headers(JSONResponse({"detail": "请从当前工作台提交，或刷新页面后重试。"}, status_code=403))
        try:
            response = await call_next(request)
        except (ValueError, KeyError) as exc:
            status = 409 if isinstance(exc, project_management.ProjectConflict) else 404 if isinstance(exc, KeyError) else 422
            response = JSONResponse({"detail": _safe_error(exc)}, status_code=status)
        except Exception:
            response = JSONResponse({"detail": "本地操作未完成，请检查服务状态并重试。"}, status_code=500)
        if (request.method == "GET" and response.status_code == 200
                and request.url.path in ("/agent_v6/", API + "/health")):
            response.set_cookie(HOST_COOKIE, host_token, httponly=True, samesite="strict", path=API)
        return _headers(response)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _exc):
        return JSONResponse({"detail": "请求字段或取值无效，请核对后重试。"}, status_code=422)

    @app.get("/")
    def home():
        return RedirectResponse("/agent_v6/")

    @app.get(API + "/health")
    def health():
        try:
            Endpoint.load(surge=surge)
            qwen_ready = True
        except (ValueError, OSError):
            qwen_ready = False
        return {"status": "ok", "agent_version": "6.0", "default_mode": default_mode, "surge": surge,
                "stack_profile": "legacy", "stack_profiles": list(STACK_PROFILES),
                "qwen_ready": qwen_ready, "llm_usage": _usage(ledger, max_calls),
                "project_count": len(project_inventory()["projects"]), "skills": SkillLoader().catalog(),
                "tools_count": len(_REGISTRY), "host_token": host_token}

    @app.get(API + "/research_stack/summary")
    def research_summary():
        try:
            return load_research_stack_summary()
        except (OSError, ValueError, KeyError):
            raise HTTPException(503, "研究快照缺失或 SHA-256 校验失败。") from None

    @app.get(API + "/projects")
    def projects():
        return project_inventory()

    def stage(name, content=None):
        with lock:
            return server_uploads.stage(manager, name, content)

    @app.post(API + "/projects/upload")
    async def upload(request: Request):
        mime = request.headers.get("content-type", "")
        kind = mime.partition(";")[0].strip().lower()
        if kind == "application/json":
            body = await request.json()
            name = body.get("file_path") if isinstance(body, dict) and len(body) == 1 else None
            if not isinstance(name, str) or ".." in Path(name).parts or "\\" in name or "\x00" in name:
                raise HTTPException(422, "请指定有效的本地文件。")
            source = Path(name).expanduser()
            if source.is_symlink() or not source.is_file() or source.resolve().is_relative_to(state_root):
                raise HTTPException(422, "请选择工作区以外的本地文件。")
            return await run_in_threadpool(stage, source)
        if kind != "multipart/form-data":
            raise HTTPException(422, "请选择本地数据文件。")
        name, content = await run_in_threadpool(server_uploads.multipart_file, mime, await request.body())
        if not name or name.startswith("~") or any(c in name for c in "/\\\x00\r\n") or not content:
            raise HTTPException(422, "请上传非空文件，文件名不可包含路径。")
        return await run_in_threadpool(stage, name, content)

    @app.post(API + "/projects/preview_sheet")
    def preview_sheet(body: server_uploads.SheetPreview):
        with lock:
            return server_uploads.preview_sheet(manager, body)

    def confirm_import(project_id, body):
        # V5 removes the staging directory on success. Keep a separate, same-volume
        # copy so a rejected mapping can be retried and only verified bytes are published.
        with lock:
            # The V5 importer reopens its own manager and cannot see V6 seed identities.
            project_management.available_name(manager, getattr(body, "display_name", None) or project_id)
            source = server_uploads.staged_file(manager, body)
            with TemporaryDirectory(dir=source.parent.parent) as temp:
                saved = copyfile(source, Path(temp) / source.name)
                with saved.open("rb") as stream:
                    digest = file_digest(stream, "sha256").hexdigest()
                saved.chmod(0o444)
                meta = server_uploads.confirm(manager, project_id, body)
                if meta.source_file != saved.name or meta.source_sha256 and meta.source_sha256 != digest:
                    raise HTTPException(409, "原件与导入记录不符，无法核验。")
                originals = manager.project_dir(project_id) / "originals"
                originals.mkdir(mode=0o700)
                saved.rename(originals / saved.name)
                return meta

    @app.post(API + "/projects/confirm_mapping")
    def named_import(body: server_uploads.NamedImport):
        return confirm_import("p_" + uuid4().hex, body)

    def imported_id(project_id):
        if manager.seed_backed(clean_project_id(project_id)):
            raise HTTPException(422, "不能替换项目的原始数据源。")
        return project_id

    def editable_meta(project_id):
        meta = project_meta(project_id)
        return manager.read_meta(project_id) if meta.data_source == "read_only_mount" else meta

    @app.get(API + "/projects/{project_id}/knowledge_profile")
    def profile(project_id: str):
        meta = project_meta(project_id)
        return knowledge_profile(manager.project_dir(project_id), meta)

    @app.get(API + "/projects/{project_id}/forecast_model")
    def forecast_model(project_id: str):
        return forecast_model_profile(manager, project_meta(project_id))

    @app.post(API + "/projects/{project_id}/forecast_model/train")
    def train_forecast_model(project_id: str, body: TrainForecast, request: Request):
        from ..prediction_v3_4.model_cache import load_cached_forecast
        from ..prediction_v3_4.universal_selector import run_universal_forecast

        meta, deletion = begin_material_write(project_id, request)
        if not request.headers.get("origin"):
            raise HTTPException(403, "请从当前工作台提交训练请求。")
        if body.expected_version != meta.data_version:
            raise HTTPException(409, "项目数据版本已变化，请刷新后重新核对。")
        origin = body.origin if body.origin is not None else max(meta.years)
        if origin not in meta.years:
            raise HTTPException(422, "起报年须有项目实测记录。")
        with table_publication(meta, deletion):
            meta = manager.ensure_overlay(project_id)
        maturity = forecast_model_profile(manager, meta, origin=origin)
        if not maturity["eligible_origin_units"]:
            raise HTTPException(422, "起报年没有可用于建模的实测单元。")
        if maturity["years_available"] == 1 and not body.allow_zero_shot_transfer:
            raise HTTPException(422, "本地训练需要多年有效观测。单年项目须显式启用跨路网参考。")
        with table_publication(meta, deletion), supplemental_tables.publish_lock():
            panel = manager.units(project_id, history=True)
        binding = dict(project_dir=manager.project_dir(project_id), project_id=project_id,
                       data_version=meta.data_version, origin=origin, allow_zero_shot_transfer=body.allow_zero_shot_transfer)
        # Fit outside the project lock. Both arms use the same versioned cache as interactive and async tools.
        selected, _ = run_universal_forecast(panel, metric="PCI", horizon_years=1, by_identity=True, **binding)
        with table_publication(meta, deletion):
            cached = load_cached_forecast(**binding, strict=True)
            if cached.model_cache_sha256 != selected["model_cache_sha256"]:
                raise HTTPException(409, "模型缓存已变化，请刷新后重新核对。")
        summary = {k: selected.get(k) for k in ("selected_model", "data_maturity_tier", "feature_tier",
                   "calibration_mode", "model_cache_sha256", "cache_hit", "year1_coupling_gap")}
        return dict(summary, fitted_parameters=cached.metadata.get("fitted_parameters", {}))

    @app.post(API + "/projects/{project_id}/confirm_mapping")
    def confirm_mapping(project_id: str, body: server_uploads.Confirmation):
        return confirm_import(imported_id(project_id), body)

    @app.post(API + "/projects/{project_id}/rename")
    def rename(project_id: str, body: project_management.Rename):
        with lock:
            meta = editable_meta(project_id)
            if body.expected_version != meta.management_version:
                raise project_management.ProjectConflict("项目状态已变化，请重新核对。")
            project_management.available_name(manager, body.display_name, exclude=project_id)
            manager.ensure_overlay(project_id)
            return project_management.change(manager, project_id, "rename", body)

    @app.post(API + "/projects/{project_id}/delete")
    def delete(project_id: str, body: project_management.Change):
        with lock:
            meta = editable_meta(project_id)
            if body.expected_version != meta.management_version:
                raise project_management.ProjectConflict("项目状态已变化，请重新核对。")
            manager.ensure_overlay(project_id)
            deleted = project_management.change(manager, project_id, "delete", body)
            last_deletion[project_id] = deleted.management_version
            return deleted

    @app.post(API + "/projects/{project_id}/restore")
    def restore(project_id: str, body: project_management.Rename):
        with lock:
            return project_management.change(manager, clean_project_id(project_id), "restore", body)

    @app.get(API + "/project_parameters")
    def parameter_catalog():
        with lock:
            return {"catalog": project_parameters.catalogue(), "planning_defaults": quality_targets.defaults()}

    @app.get(API + "/projects/{project_id}/parameters")
    def get_parameters(project_id: str):
        with lock:
            meta = editable_meta(project_id)
            return {"catalog": project_parameters.catalogue(meta), "parameters": meta.parameters,
                    "planning_defaults": quality_targets.defaults(), "expected_version": meta.parameter_version}

    @app.post(API + "/projects/{project_id}/parameters")
    def set_parameters(project_id: str, body: project_parameters.ParameterChange):
        with lock:
            meta = editable_meta(project_id)
            if meta.parameter_version != body.expected_version:
                raise HTTPException(409, "项目参数已变更，请刷新后重新核对。")
            return project_parameters.save_parameters(manager, manager.ensure_overlay(project_id), body)

    def withdrawal_flag(folder):
        flag = folder / "withdrawn"
        if flag.is_symlink():
            raise ValueError("资料状态标记必须位于项目内。")
        return flag

    def begin_material_write(project_id, request):
        # The security middleware verifies the header value and origin. A cookie alone is insufficient here.
        if "x-v6-host-token" not in request.headers:
            raise HTTPException(403, "请从当前工作台提交，或刷新页面后重试。")
        with lock:
            return editable_meta(project_id), last_deletion.get(project_id)

    def recheck_material_write(project_id, deletion_version):
        with lock:
            meta = editable_meta(project_id)
            if last_deletion.get(project_id) != deletion_version:
                raise HTTPException(404, "项目不存在或已移至回收站。")
            return meta

    @contextmanager
    def table_publication(meta, deletion_version):
        # Parsing, joins, hashing and Parquet writes are complete before taking this lock.
        with lock:
            current = recheck_material_write(meta.project_id, deletion_version)
            if current.data_version != meta.data_version:
                raise HTTPException(409, "项目数据版本已变化，请刷新后重新核对。")
            yield

    @app.get(API + "/projects/{project_id}/tables")
    def tables(project_id: str):
        meta = editable_meta(project_id)
        return supplemental_tables.list_tables(manager, meta)

    @app.post(API + "/projects/{project_id}/tables/upload")
    async def upload_table(project_id: str, request: Request, role: supplemental_tables.Role | None = None):
        meta, deletion = await run_in_threadpool(begin_material_write, project_id, request)
        mime = request.headers.get("content-type", "")
        if mime.partition(";")[0].strip().lower() != "multipart/form-data":
            raise HTTPException(422, "请选择需要上传的地区表格。")
        raw = await _read_bounded_body(request, MAX_MATERIAL_BYTES)
        name, content = await run_in_threadpool(server_uploads.multipart_file, mime, raw)
        del raw
        source = supplemental_tables.Source(name, content)
        return await run_in_threadpool(supplemental_tables.stage_table, manager, meta, source, role,
                                       prepare_project=manager.ensure_overlay,
                                       publish_guard=partial(table_publication, meta, deletion))

    @app.delete(API + "/projects/{project_id}/tables/staging/{staging_token}")
    def discard_table_upload(project_id: str, staging_token: str, request: Request):
        meta, deletion = begin_material_write(project_id, request)
        discarded = supplemental_tables.discard_staged(manager, meta, staging_token,
                                                       publish_guard=partial(table_publication, meta, deletion))
        return {"discarded": discarded}

    @app.post(API + "/projects/{project_id}/tables/preview_sheet")
    def preview_table_sheet(project_id: str, body: supplemental_tables.TableSheet, request: Request):
        meta, deletion = begin_material_write(project_id, request)
        source = supplemental_tables.staged_source(manager, meta, body.staging_token)
        preview = supplemental_tables.sheet_preview(source, body.role, body.sheet_name)
        with table_publication(meta, deletion):
            return preview | dict(staging_token=body.staging_token, data_version=meta.data_version)

    def selected_table(project_id, body, request):
        meta, deletion = begin_material_write(project_id, request)
        if body.expected_version is not None and body.expected_version != meta.data_version:
            raise HTTPException(409, "项目数据版本已变化，请刷新后重新核对。")
        source = supplemental_tables.staged_source(manager, meta, body.staging_token)
        options = body.model_dump(exclude={"staging_token", "expected_version"})
        return meta, deletion, source, options

    @app.post(API + "/projects/{project_id}/tables/preview_join")
    def preview_table_join(project_id: str, body: supplemental_tables.TableSelection, request: Request):
        meta, deletion, source, options = selected_table(project_id, body, request)
        preview = supplemental_tables.preview_join(manager, meta, source, **options)
        with table_publication(meta, deletion):
            return preview | dict(data_version=meta.data_version)

    @app.post(API + "/projects/{project_id}/tables/confirm")
    def confirm_table(project_id: str, body: supplemental_tables.TableSelection, request: Request):
        meta, deletion, source, options = selected_table(project_id, body, request)
        return supplemental_tables.commit_table(manager, meta, source, **options, staging_token=body.staging_token,
                                                 publish_guard=partial(table_publication, meta, deletion))

    @app.get(API + "/projects/{project_id}/tables/{table_id}")
    def download_table(project_id: str, table_id: str):
        meta = editable_meta(project_id)
        item, content = supplemental_tables.table_file(manager, meta, table_id)
        # Serve the exact bytes verified, without reopening a mutable path.
        disposition = "attachment; filename*=UTF-8''" + quote(item["filename"], safe="")
        return Response(content, media_type="application/octet-stream", headers={"Content-Disposition": disposition})

    @app.post(API + "/projects/{project_id}/tables/{table_id}/active")
    def set_table_active(project_id: str, table_id: str, body: MaterialActive, request: Request):
        meta, deletion = begin_material_write(project_id, request)
        return supplemental_tables.set_table_active(manager, meta, table_id, body.active,
                                                    publish_guard=partial(table_publication, meta, deletion))

    def verified_material_file(meta, key):
        try:
            info, source = regional_materials.material_file(manager, meta, key)
            if source.absolute() != source.resolve():
                raise KeyError("找不到资料原件。")
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info_stat = os.fstat(fd)
                if not stat.S_ISREG(info_stat.st_mode) or info_stat.st_nlink != 1:
                    raise KeyError("找不到资料原件。")
                digest = file_digest(stream, "sha256").hexdigest()
        except FileNotFoundError:
            raise HTTPException(404, "找不到资料原件。") from None
        if digest != info.get("sha256"):
            raise HTTPException(409, "资料原件校验不一致，无法确认与登记版本一致。")
        return info, source

    def material_details(folder, item, stats):
        result = vision_summarizer.load_vision_summary(folder, item.get("sha256"))
        summary = None
        if result and result.summary:
            summary = result.summary.model_dump(include={"summary_zh", "scene_type", "epistemic_note"})
        data = stats.get(item["id"]) if item.get("active", True) else None
        if data is None:
            data = dict(chunk_count=document_pipeline.material_chunk_count(folder), vector_indexed=False)
        status = result.status if result else "not_requested"
        attempt = (result.last_attempt_status or status) if result else status
        return dict(data, vision_status=status, vision_last_attempt_status=attempt, vision_summary=summary)

    def enrich_material(meta, deletion_version, item, source, content, *, vision_requested):
        """Run OCR-derived chunking, model calls and embedding without the workbench lock."""
        project = manager.project_dir(meta.project_id)
        folder = source.parent
        result = None
        if vision_requested:
            try:
                result = vision_summarizer.summarize_image(content, state_dir=state_root, surge=surge)
            except Exception:
                # A model, decoder or ledger failure cannot invalidate an already accepted upload.
                result = vision_summarizer.VisionSummaryResult(status="endpoint_error", image_sha256=item["sha256"])
        try:
            chunks = document_pipeline.prepare_chunks(source, content, result)
        except Exception:
            # V5 can retain an unreadable/encrypted document with its user's description.
            chunks = None
        with lock:
            recheck_material_write(meta.project_id, deletion_version)
            if withdrawal_flag(folder).exists():
                raise HTTPException(409, "资料已撤回。")
            current = regional_materials._entry(folder)
            if current.get("sha256") != item["sha256"]:
                raise HTTPException(409, "资料原件已变化。")
            # Read the last good observation at publication time. Concurrent failed
            # attempts must not replace a successful refresh with OCR-only chunks.
            previous = vision_summarizer.load_vision_summary(folder, item["sha256"]) if result else None
            retained = bool(previous and previous.summary and not result.summary)
            if retained:
                result = previous.model_copy(update={"last_attempt_status": result.status})
                chunks = None
            if chunks:
                _write_material_json(folder, "chunks_v2.json", chunks)
            if result:
                vision_summarizer.save_vision_summary(folder, result)
        stats = document_pipeline.index_stats(project) if retained else document_pipeline.sync_local_index(project)
        return material_details(folder, item, stats)

    @app.get(API + "/projects/{project_id}/materials")
    def materials(project_id: str, q: str = Query("", max_length=160)):
        meta = editable_meta(project_id)
        items = regional_materials.materials(manager, meta, q)
        project = manager.project_dir(meta.project_id)
        root = project / "materials"
        stats = document_pipeline.index_stats(project)
        for item in items:
            folder = root / item["id"]
            withdrawal_flag(folder)
            item.update(material_details(folder, item, stats))
        _, choices = manager.imported_names(meta)
        return {"items": items, "routes": list(meta.route_ids), "regions": choices.get("region_name", []),
                "directions": choices.get("direction_code", []),
                "topics": {k: v[0] for k, v in regional_materials.TOPICS.items()}}

    def register_first_material(meta, filename, content, spec):
        # Use V5's complete validation and extraction before committing a project
        # version. The staging directory is on the same volume as the final upload.
        manager.projects_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=manager.projects_root) as staging:
            draft = SimpleNamespace(project_dir=lambda _: Path(staging), units=manager.units)
            item = document_pipeline.register_material(draft, meta, filename, content, spec)
            root = regional_materials._folder(manager, meta)
            destination = root / item["id"]
            if destination.exists() or destination.is_symlink():
                raise ValueError("相同资料和适用范围已登记。")
            published = manager.ensure_overlay(meta.project_id)
            with lock:
                root = regional_materials._folder(manager, published)
                root.mkdir(mode=0o700, exist_ok=True)
                if destination.exists() or destination.is_symlink():
                    raise ValueError("相同资料和适用范围已登记。")
                (Path(staging) / "materials" / item["id"]).rename(destination)
            return published, item

    def publish_material(project_id, deletion_version, filename, content, spec, allow_vision):
        # Keep extraction and its publication check on one worker, with no project lock during OCR.
        meta = recheck_material_write(project_id, deletion_version)
        try:
            if manager.seed_backed(project_id) and not manager.has_overlay(project_id):
                meta, item = register_first_material(meta, filename, content, spec)
            else:
                item = document_pipeline.register_material(manager, meta, filename, content, spec)
        except ValueError as exc:
            if str(exc).startswith("相同资料和适用范围已登记"):
                raise HTTPException(409, str(exc)) from None
            raise
        with lock:
            try:
                recheck_material_write(project_id, deletion_version)
            except HTTPException as exc:
                if exc.status_code == 404:
                    # Only undo the directory atomically published by this successful add.
                    root = regional_materials._folder(manager, meta)
                    folder = root / item["id"]
                    if (re.fullmatch(r"[0-9a-f]{64}", item["id"]) and folder.parent == root
                            and not folder.is_symlink() and folder.is_dir()):
                        rmtree(folder)
                raise
        suffix = Path(filename).suffix.lower()
        source = manager.project_dir(meta.project_id) / "materials" / item["id"] / ("source" + suffix)
        details = enrich_material(meta, deletion_version, item, source, content,
                                  vision_requested=allow_vision and default_mode == "qwen" and suffix in regional_materials.IMAGES)
        return item | {"active": True} | details

    @app.post(API + "/projects/{project_id}/materials")
    async def add_material(project_id: str, request: Request, allow_vision: bool = False):
        _, deletion_version = await run_in_threadpool(begin_material_write, project_id, request)
        mime = request.headers.get("content-type", "")
        if mime.partition(";")[0].strip().lower() != "multipart/form-data":
            raise HTTPException(422, "请选择需要上传的地区资料。")
        raw_body = await _read_bounded_body(request, MAX_MATERIAL_BYTES)
        filename, content, spec = await run_in_threadpool(server_uploads.multipart_file, mime, raw_body, with_scope=True)
        del raw_body
        return await run_in_threadpool(publish_material, project_id, deletion_version, filename, content, spec, allow_vision)

    @app.get(API + "/projects/{project_id}/materials/{key}")
    def material_file(project_id: str, key: str):
        meta = editable_meta(project_id)
        info, source = verified_material_file(meta, key)
        return FileResponse(source, filename=info["filename"], media_type="application/octet-stream",
                            content_disposition_type="attachment")

    @app.post(API + "/projects/{project_id}/materials/{key}/summarize_vision")
    def summarize_vision(project_id: str, key: str, request: Request):
        # The middleware rejects remote clients, wrong origins and invalid tokens.
        meta, deletion = begin_material_write(project_id, request)
        if not request.headers.get("origin"):
            raise HTTPException(403, "请从当前工作台提交。")
        if default_mode != "qwen":
            raise HTTPException(409, "离线工作台不调用视觉服务。")
        info, source = verified_material_file(meta, key)
        if source.suffix not in regional_materials.IMAGES:
            raise HTTPException(422, "请选择图片资料。")
        if withdrawal_flag(source.parent).exists():
            raise HTTPException(409, "资料已撤回。")
        content = document_pipeline._source_bytes(source)
        if sha256(content).hexdigest() != info["sha256"]:
            raise HTTPException(409, "资料原件已变化。")
        recheck_material_write(project_id, deletion)
        meta = manager.ensure_overlay(project_id)
        details = enrich_material(meta, deletion, info, source, content, vision_requested=True)
        return {"id": key, **details}

    @app.post(API + "/projects/{project_id}/materials/{key}/active")
    def set_material_active(project_id: str, key: str, body: MaterialActive, request: Request):
        with lock:
            meta, deletion_version = begin_material_write(project_id, request)
            if not body.active:
                if not re.fullmatch(r"[0-9a-f]{64}", key):
                    raise KeyError("无效的资料编号。")
                folder = regional_materials._folder(manager, meta) / key
                info = regional_materials._entry(folder)
                manager.ensure_overlay(project_id)
                withdrawal_flag(folder).touch(exist_ok=True)
        if body.active:
            info, source = verified_material_file(meta, key)
            with lock:
                recheck_material_write(project_id, deletion_version)
                manager.ensure_overlay(project_id)
                withdrawal_flag(source.parent).unlink(missing_ok=True)
        document_pipeline.sync_local_index(manager.project_dir(meta.project_id))
        return {"id": info["id"], "active": body.active}

    @app.get(API + "/sessions")
    def sessions(project_id: str | None = None):
        query = "SELECT * FROM workbench_sessions"
        args = []
        if project_id is not None:
            query += " WHERE project_id=?"
            args.append(clean_project_id(project_id))
        with connect(registry_path, read_only=True) as db:
            rows = db.execute(query + " ORDER BY updated_at DESC", args)
            return {"sessions": [_public_session(dict(zip(SESSION_FIELDS, row))) for row in rows]}

    @app.post(API + "/sessions")
    def new_session(body: NewSession):
        with lock:
            meta = project_meta(body.project_id)
            sid = "wb_" + uuid4().hex
            mode = body.mode or default_mode
            if (mode == "qwen" and body.decision_version != "v4" and manager.seed_backed(body.project_id)
                    and not manager.has_overlay(body.project_id)):
                meta = manager.ensure_overlay(body.project_id)
            frozen = _freeze(sid, meta, mode, body.stack_profile, body.forecast_version, body.decision_version)
            now = _now()
            with connect(registry_path) as db:
                db.execute("INSERT INTO workbench_sessions VALUES(?,?,?,?,?,?,?,?,?)",
                           (sid, body.project_id, "新会话", mode, now, now, body.stack_profile, body.forecast_version,
                            body.decision_version))
                db.execute("INSERT INTO workbench_bindings VALUES(?,?,?,?,?,?)", frozen)
            return _public_session(registry_row(sid))

    @app.get(API + "/sessions/{session_id}")
    def get_session(session_id: str, turn: int | None = Query(None, ge=1)):
        return snapshot(session_id, focus_turn=turn)

    def run_chat(session_id, body):
        # Acquire and release RLock on the same worker, never on the shared event loop.
        with _session_lock(session_id):
            row = registry_row(session_id)
            if body.mode is not None and body.mode != row["mode"]:
                raise HTTPException(409, "当前会话已绑定另一种模式，切换模式请新建会话。")
            if private_payload(body.message):
                raise HTTPException(422, "请移除凭据、个人信息、文件路径或原始表格后再提交。")
            with _chat_runtime(row) as runtime:
                # Open dialogue has no host-mandated deliverable. The gate still checks every claim.
                if row["mode"] == "qwen":
                    result = runtime.run_turn(body.message, required=[])
                elif row["decision_version"] == "v4_1" and _v41_request(body.message):
                    try:
                        adapter = runtime.registry.adapter
                        args = _route_workbench(body.message, route_ids=runtime.transport.plan_routes)
                        scope = dict(args.get("scope", {}))
                        if (origin := scope.get("as_of_year")) is not None:
                            available = adapter.meta.years
                            if adapter.uses_seed_snapshot:
                                from ..decision_v4_1 import load_config
                                available = (load_config()["seed_network"]["as_of_year"],)
                            if origin not in available:
                                raise _PlanConfirmation("所选基期没有可用的规划数据，请确认项目检测年份。")
                    except _PlanConfirmation as exc:
                        raise HTTPException(422, str(exc)) from None
                    except ValueError:
                        raise HTTPException(422, "请核对规划年限（1 至 30 年）、非负预算和 0 至 100 的目标值。") from None
                    scope.update({k: args[k] for k in TEMPLATE_CONSTRAINTS if args.get(k) is not None})
                    result = runtime.run_turn(body.message, scope=scope or None, required=["plan"],
                                              requested_horizon=args["library_years"])
                elif ((row["decision_version"] == "v4" or row["stack_profile"] == "research_v4"
                       and row["decision_version"] is None) and runtime.registry.adapter.uses_seed_snapshot
                      and _d4_request(body.message)):
                    plans = _d4_plan_args(body.message)
                    # Reject an unsupported tier before opening a turn. Bind single-plan ceilings at the host.
                    scope = ({"budget_yuan": plans[0]["budget_yuan"]}
                             if len(plans) == 1 and "budget_yuan" in plans[0] else None)
                    result = runtime.run_turn(body.message, scope=scope)
                else:
                    result = runtime.run_turn(body.message)
            with connect(registry_path) as db:
                db.execute("""UPDATE workbench_sessions SET title=CASE WHEN title='新会话' THEN ? ELSE title END,
                              updated_at=? WHERE session_id=?""",
                           ("本轮输入未保存" if "privacy" in result.gate_failures else body.message.strip()[:48],
                            _now(), session_id))
            live = snapshot(session_id, focus_turn=result.state.turn)
            return {"turn": live["turns"][-1], "session": live}

    @app.post(API + "/sessions/{session_id}/chat")
    async def chat(session_id: str, body: ChatBody):
        return await run_in_threadpool(run_chat, session_id, body)

    def checked_artifact(session_id, artifact_id):
        row = registry_row(session_id)
        try:
            meta = artifacts.meta(session_id, artifact_id)
        except ValueError:
            raise HTTPException(404, "当前会话没有该成果。") from None
        if meta.backend != "workspace" or meta.project_id != row["project_id"]:
            raise HTTPException(404, "成果归属不符。")
        return meta

    def committed_plan(session_id, artifact_id):
        meta = checked_artifact(session_id, artifact_id)
        history = _SessionHistory(state_root, registry_row(session_id))
        if (meta.artifact_kind != "plan" or meta.tool_name != "generate_maintenance_plan"
                or meta.knowledge_kind != "decision_analysis" or meta.status not in {"complete", "partial"}
                or history.versions != (meta.data_version, meta.parameter_version)):
            raise HTTPException(422, "仅支持本会话已提交的养护规划预览。")
        with connect(history.path, read_only=True) as db:
            turn = db.execute("SELECT result FROM turns WHERE sid=? AND turn=?",
                              (session_id, meta.created_turn)).fetchone()
        if not turn or not any(r.get("ok") and r.get("artifact_id") == artifact_id
                               and r.get("tool_name") == meta.tool_name for r in json.loads(turn[0])["receipts"]):
            raise HTTPException(422, "该预览没有已提交的会话回执。")
        return meta, artifacts.read(session_id, artifact_id)

    def csv_response(content, stem):
        return Response(content, media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="{stem}.csv"'})

    def committed_template(session_id, artifact_id):
        from .decision_template import template_from_artifact
        meta, rows = committed_plan(session_id, artifact_id)
        return template_from_artifact(rows, meta.key_metrics)

    @app.get(API + "/sessions/{session_id}/artifacts/{artifact_id}/template_view")
    def template_view(session_id: str, artifact_id: str, offset: int = Query(0, ge=0),
                      limit: int = Query(15, ge=1, le=200), treated_only: bool = False,
                      route: str | None = Query(None, min_length=1, max_length=160),
                      year: int | None = Query(None, ge=1901, le=2230)):
        # The two control tables describe the entire committed run. Pagination
        # and filters affect the project library only, never the KPI denominator.
        library = committed_template(session_id, artifact_id)
        if year is not None and year not in library["years"]:
            raise HTTPException(422, "实施年份不在本次规划期内。")
        selected = [r for r in library["unit_schedule"]
                    if (not treated_only or r["scheduled_year"] is not None)
                    and (route is None or r["route_id"] == route)
                    and (year is None or r["scheduled_year"] == year)]
        total = len(selected)
        library.update(unit_schedule=selected[offset:offset+limit], total=total, total_rows=total,
                       offset=offset, limit=limit, next_offset=offset+limit if offset+limit < total else None)
        return library

    @app.get(API + "/sessions/{session_id}/artifacts/{artifact_id}/export.xlsx")
    def export_decision_template(session_id: str, artifact_id: str):
        from ..decision_v4_1.template_exporter import export_template_xlsx
        library = committed_template(session_id, artifact_id)
        content = export_template_xlsx(library)
        name = f"decision-template-{library['years'][0]}-{library['years'][-1]}.xlsx"
        stream = BytesIO(content)
        return StreamingResponse(iter(lambda: stream.read(65536), b""),
                                 media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"',
                                          "Content-Length": str(len(content))})

    @app.get(API + "/sessions/{session_id}/artifacts/{artifact_id}/export.csv")
    def export_preview(session_id: str, artifact_id: str):
        meta, rows = committed_plan(session_id, artifact_id)
        if meta.key_metrics.get("decision_version") == "v4_1":
            from ..decision_v4_1.template_exporter import export_template_csv
            from .decision_template import template_from_artifact
            return csv_response(export_template_csv(template_from_artifact(rows, meta.key_metrics)), "decision-template")
        columns = dict(segment_id="单元编号", route="路线", direction="方向", lane="车道", start_m="起点桩号（米）",
                       end_m="终点桩号（米）", construction_section="施工段", baseline_pci="基期 PCI",
                       year="列示年份", demand_year="首次需求年")
        columns.update({k: v for k, v in library_store.COLUMNS.items() if any(k in row for row in rows)})
        stream = StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(columns.values())
        for row in rows:
            writer.writerow(library_store.csv_cell(row.get(k)) for k in columns)
        return csv_response(stream.getvalue().encode("utf-8-sig"), "plan-preview")

    def saved_library(meta, key, *, summary_only=False):
        """Read an immutable library by project and ID, retaining its original data version."""
        if meta.data_source == "read_only_mount" or not re.fullmatch(r"lib_[a-f0-9]{32}", key):
            raise KeyError("未找到该项目库。")
        root = library_store._directory(manager, meta)
        try:
            with _directory(root) as base, _directory(key, base) as folder:
                summary = _read_json(folder, "summary.json")
                if (summary.get("project_id") != meta.project_id or summary.get("id") != key
                        or not summary.get("data_version")):
                    raise ValueError("项目库与当前项目绑定不符。")
                fd = os.open("units.parquet", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("项目库明细文件无效。")
                    if summary_only:
                        return summary
                    import pandas as pd
                    return summary, pd.read_parquet(stream)
        except OSError:
            raise KeyError("未找到该项目库。") from None

    @app.get(API + "/projects/{project_id}/libraries")
    def libraries(project_id: str):
        current, historical = [], []
        with lock:
            meta = project_meta(project_id)
            if meta.data_source != "read_only_mount":
                root = library_store._directory(manager, meta)
                keys = ("id", "created_at", "horizon", "origin", "metric", "demand_count", "scheduled_sections",
                        "route_id", "parameter_version", "spend_yuan", "strategy", "decay_model", "data_version")
                for folder in root.glob("lib_*"):
                    if not re.fullmatch(r"lib_[a-f0-9]{32}", folder.name):
                        continue
                    summary = saved_library(meta, folder.name, summary_only=True)
                    group = current if summary["data_version"] == meta.data_version else historical
                    group.append({key: summary.get(key) for key in keys})
        for group in (current, historical):
            group.sort(key=lambda item: item["created_at"], reverse=True)
        return dict(libraries=current, saved_libraries=len(current), historical_libraries=historical)

    @app.get(API + "/projects/{project_id}/libraries/{library_id}")
    def library_page(project_id: str, library_id: str, year: int | None = None,
                     status: str | None = Query(None, max_length=32),
                     offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
        with lock:
            summary, frame = saved_library(project_meta(project_id), library_id)
            return library_store._page(summary, frame, year=year, status=status, offset=offset, limit=limit)

    @app.get(API + "/projects/{project_id}/libraries/{library_id}/export.csv")
    def export_library(project_id: str, library_id: str):
        with lock:
            summary, frame = saved_library(project_meta(project_id), library_id)
        return csv_response(library_store.export(summary, frame), summary["id"])

    @app.post(API + "/projects/{project_id}/libraries/save_from_artifact")
    def save_library(project_id: str, body: SaveLibrary, request: Request):
        project, deletion = begin_material_write(project_id, request)
        # The shared middleware rejects foreign origins but also accepts originless CLI requests.
        if not request.headers.get("origin"):
            raise HTTPException(403, "请从当前工作台确认保存项目库。")
        meta, rows = committed_plan(body.session_id, body.artifact_id)
        if meta.project_id != project_id:
            raise HTTPException(422, "该会话不属于所选项目。")
        m = meta.key_metrics
        expected = body.expected_data_version, body.expected_parameter_version
        sectional = m.get("model") == "SectionalMILP"
        # A mounted snapshot has no project parameters. Only its own replay may
        # cross the one-time transition to the new overlay's default parameters.
        source = project_meta(project_id)
        if (expected != (meta.data_version, meta.parameter_version)
                or expected != (source.data_version, source.parameter_version or "not_provided")
                or sectional != (source.data_source == "read_only_mount")):
            raise HTTPException(409, "项目数据或参数版本已更新，请新建会话重新试排。")
        publication = (project.data_version, project.parameter_version) if sectional else expected

        def check_versions(current):
            if publication != (current.data_version, current.parameter_version):
                raise HTTPException(409, "项目数据或参数版本已更新，请新建会话重新试排。")

        check_versions(project)
        scope = ScopeBinding.model_validate(meta.scope_summary)
        if (scope.digest != meta.scope_digest or scope.commission()["origin"] != m.get("origin")
                or any(m.get(k) != value for k, value in scope.constraints("plan").items())
                or m.get("plan_level") != "L2" or (m.get("scheduled_sections") or 0) <= 0
                or m.get("selected_available") is False or m.get("is_counterfactual")
                or m.get("execution_mode") == "counterfactual"
                or m.get("model") not in ("regional_library_v2", "SectionalMILP")
                or sectional and m.get("horizon_years") != 1
                or m.get("origin") != max(project.years) or m.get("horizon_years") not in (1, 5)
                or m.get("horizon_years") == 5 and not m.get("forecast_backed")):
            raise HTTPException(422, "仅能保存有拟安排施工段的 L2 养护规划，初筛、反事实或无解预览不可落库。")
        requested = m.get("requested_horizon", m["horizon_years"]) if sectional else m["horizon_years"]
        args = dict(library_years=requested, metric=m["metric"], strategy=m["strategy"],
                    decay_model=m.get("decay_model"), budget_yuan=m.get("requested_budget_yuan"))
        # Never hold the host lock while forecasting or solving. Recheck deletion and both
        # versions even when the underlying files changed mid-read.
        try:
            adapter = _session_adapter(registry_row(body.session_id), meta.data_version)
            if sectional:
                if not adapter.uses_seed_snapshot:
                    raise HTTPException(409, "项目版本已更新，请新建会话重新试排。")
                replay = adapter.execute(meta.tool_name, args, meta.scope_summary)
                if replay.rows != rows or replay.metrics != m:
                    raise HTTPException(422, "复算范围、金额或明细与预览不一致，请重新试排。")
                data, demands = sectional_library(project, scope, m, rows, _now())
            else:
                data, demands, projected = adapter.regional_preview(meta.scope_summary, args)
                if (data["project_id"] != project_id or data["route_id"] != scope.route
                        or data["horizon"] != scope.horizon_years or data["total_yuan"] != scope.budget_yuan
                        or any(data.get(k) != m.get(k) for k in ("scope_sha256", "spend_yuan", "scheduled_sections",
                               "demand_count", "strategy", "metric", "decay_model", "selected_available"))
                        or any(m.get(k) != value for k, value in plan_summary.summary(data).items())
                        or projected != rows):
                    raise HTTPException(422, "复算范围、金额或明细与预览不一致，请重新试排。")
        except (KeyError, ValueError, OSError):
            check_versions(recheck_material_write(project_id, deletion))
            raise HTTPException(422, "无法按原范围复算，请核对项目资料后重新试排。") from None
        check_versions(recheck_material_write(project_id, deletion))
        data["preview_scope"] = meta.scope_summary
        check_versions(manager.ensure_overlay(project_id))
        store = library_store.Libraries(manager)
        draft = store._stage(project_id, data, demands)["summary"]["id"]
        with lock:
            check_versions(recheck_material_write(project_id, deletion))
            saved = store.save(project_id, draft)["summary"]
        key = saved["id"]
        return dict(library_id=key, summary=saved,
                    export_url=f"{API}/projects/{quote(project_id)}/libraries/{key}/export.csv")

    @app.get(API + "/sessions/{session_id}/artifacts/{artifact_id}")
    def artifact_page(session_id: str, artifact_id: str, offset: int = Query(0, ge=0),
                      limit: int = Query(15, ge=1, le=200), sort_by: str | None = Query(None, max_length=100),
                      descending: bool = False, q: str = Query("", max_length=240),
                      scenario: str | None = Query(None, min_length=1, max_length=80)):
        meta = checked_artifact(session_id, artifact_id)
        if not q and scenario is None:
            page, total = artifacts.page(session_id, artifact_id, offset=offset, limit=limit, indexed=True,
                                         sort_by=sort_by, descending=descending)
        else:
            # Keep the sealed index, never the index within sorted or filtered results.
            rows = artifacts.read(session_id, artifact_id)
            needle = q.casefold()
            found = [dict(r, artifact_row_index=i) for i, r in enumerate(rows)
                     if (scenario is None or r.get("scenario") == scenario)
                     and (not needle or needle in json.dumps(r, ensure_ascii=False).casefold())]
            if sort_by:
                if found and not any(sort_by in r for r in found):
                    raise HTTPException(422, "不存在该排序列。")

                def key(row):
                    value = row[sort_by]
                    return (0, value) if type(value) in (int, float) else (1, str(value))

                present = [r for r in found if r.get(sort_by) is not None]
                found = sorted(present, key=key, reverse=descending) + [r for r in found if r.get(sort_by) is None]
            total = len(found)
            page = found[offset:offset + limit]
        return {"artifact": _public_meta(meta), "rows": page, "offset": offset, "limit": limit, "total": total,
                "next_offset": offset + limit if offset + limit < total else None}

    @app.post(API + "/sessions/{session_id}/artifacts/{artifact_id}/trace_cell")
    def trace_cell(session_id: str, artifact_id: str, body: TraceCell):
        meta = checked_artifact(session_id, artifact_id)
        rows, _ = artifacts.page(session_id, artifact_id, offset=body.row_index, limit=1)
        if not rows:
            raise HTTPException(404, "成果行不存在。")
        item = rows[0]
        source = item.get("fact_id") or item.get("row_key")
        if not source or meta.artifact_kind not in {"measured_query", "forecast", "screening", "cell_trace", "plan"}:
            return {"verified": False, "rows": [], "status": "unavailable", "reason": "该成果行没有原格来源标识。"}
        adapter = _session_adapter(registry_row(session_id), meta.data_version)
        scope = meta.scope_summary | {"metric": item.get("metric") or meta.scope_summary.get("metric") or "PCI"}
        locator = "fact_id" if item.get("fact_id") else "row_key"
        result = adapter.execute("trace_source_cells", {locator: source}, scope)
        return {"verified": bool(result.rows and result.rows[0].get("verified")), "rows": result.rows,
                "metrics": result.metrics, "issues": result.issues}

    def _governance(session_id):
        history = _SessionHistory(state_root, registry_row(session_id))
        meta, _, reason = _project_status(history)
        if reason:
            raise HTTPException(422, reason)
        adapter = _session_adapter(registry_row(session_id), meta.data_version)
        binding = dict(backend="workspace", project_id=meta.project_id, data_version=history.versions[0],
                       parameter_version=history.versions[1], artifacts=artifacts)
        memory = ProjectMemoryStore(state_root, **binding)
        return HitlQueue(state_root, session_id=session_id, memory=memory, current_versions=adapter.current_versions,
                         latest_year=adapter.latest_year, **binding)

    @app.post(API + "/sessions/{session_id}/hitl/{request_id}/decide")
    def hitl_decide(session_id: str, request_id: str, body: HitlDecision):
        with _session_lock(session_id):
            queue = _governance(session_id)
            if not any(h["thread"] == queue.thread and h["request_id"] == request_id for h in queue.list()):
                raise HTTPException(404, "当前会话没有该确认请求。")
            fields = body.model_dump()
            fields["idempotency_key"] = body.idempotency_key or f"{body.action}-{request_id}"
            result = queue.decide(request_id, **fields)
            return {"decision": result, "session": snapshot(session_id)}

    @app.post(API + "/sessions/{session_id}/memory/{event_id}/decide")
    def memory_decide(session_id: str, event_id: str, body: MemoryDecision):
        with _session_lock(session_id):
            result = _governance(session_id).govern_memory(event_id, **body.model_dump())
            return {"decision": result, "session": snapshot(session_id)}

    @app.post(API + "/sessions/{session_id}/memory/rollback")
    def memory_rollback(session_id: str, body: MemoryRollback):
        with _session_lock(session_id):
            _governance(session_id).memory.rollback_memory_version(body.knowledge_version)
            live = snapshot(session_id)
            return {"memory": live["memory"], "session": live}

    @app.post(API + "/sessions/{session_id}/jobs/{job_id}/cancel")
    def cancel_job(session_id: str, job_id: str):
        with _session_lock(session_id):
            history = _SessionHistory(state_root, registry_row(session_id))
            if not any(j["job_id"] == job_id for j in _JobHistory(history).view()):
                raise HTTPException(404, "当前会话没有该作业。")
            with lock:
                runtime = runtimes.get(session_id)
            if runtime:
                job = runtime.registry.jobs.cancel(job_id)
            else:
                adapter = _session_adapter(registry_row(session_id), history.versions[0])
                with AsyncJobManager(state_root, adapter, session_id=session_id, artifacts=artifacts) as jobs:
                    job = jobs.cancel(job_id)
            return {"job": _job_view(job), "session": snapshot(session_id)}

    @app.post(API + "/sessions/{session_id}/subagents/{subagent_id}/cancel")
    def cancel_subagent(session_id: str, subagent_id: str):
        # The chat thread is waiting for this very worker. Never queue behind its turn lock.
        row = registry_row(session_id)
        with lock:
            runtime = runtimes.get(session_id)
        agents = runtime.registry.subagents if runtime else SubagentManager(
            state_root, backend="workspace", project_id=row["project_id"], session_id=session_id)
        if not any(s["subagent_id"] == subagent_id for s in agents.list()):
            raise HTTPException(404, "当前会话没有该委托。")
        return {"subagent": agents.cancel(subagent_id), "session": snapshot(session_id)}

    @app.get(API + "/sessions/{session_id}/export_trace")
    def export_trace(session_id: str):
        trace = _SessionHistory(state_root, registry_row(session_id)).trace()
        verify_trace(trace)
        return Response(content=json.dumps(trace, ensure_ascii=False, allow_nan=False, indent=2),
                        media_type="application/json")

    app.mount("/agent_v6", StaticFiles(directory=UI_ROOT, html=True), name="agent_v6")
    return app
