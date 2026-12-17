"""Short, typed DeepSeek requests. Private state is projected before any reservation."""
from contextlib import closing
from datetime import UTC, datetime
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from time import perf_counter
from unicodedata import normalize

import httpx
from pydantic import ValidationError

from .data_onboarding import GEOMETRY, L1_KEYS, RANK_FIELDS
from .model_projection import LLMBudgetExceeded, LLMError, PrivacyError, _decode, receipt_summary, validate_text
from .planning_inputs import ARCHIVE, COMPARE, FACTS, INSPECT, LCCA, LIBRARY, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI
from .decision_loop_v1 import AUDIT, REVIEW, TRACE, TOOLS as REVIEW_TOOLS
from .agentic_v5_3 import CAPABILITIES as REGIONAL_TOOLS, CANDIDATE_TOOLS, MAX_STEPS, MAX_CANDIDATES
from .agentic_v5_3.schemas import DELTA_UNITS, IMPACT_UNITS, AgentStepDecision, CandidateSummary
from .agentic_v5_3.skills import catalogue
from .registry import parameter_model
from ..config import load_llm_settings
from . import tracing_v5 as tracing
from .config_v5 import CONFIG, EMPTY, ROAD, ROOT, RuntimeCapabilities, local_db_path_v5
from .state_v5 import DirectRevision, DraftV5, TurnDecisionV5, claim_scalar
from .workspace_v5 import WorkspaceManagerV5, project_scope, scope_inputs

_USAGE = CONFIG["llm_usage"]
DEFAULT_LEDGER = ROOT/_USAGE["database"]
EVAL_LEDGER = ROOT/_USAGE["evaluation_database"]


class UnavailableTool(LLMError):
    """A model proposed an operation outside the registered advisory tools."""


def interactive_ledger_path(db_dir=None, ledger_path=None):
    path = local_db_path_v5(ledger_path or (Path(db_dir)/DEFAULT_LEDGER.name if db_dir else DEFAULT_LEDGER))
    if path == EVAL_LEDGER or path.name.casefold() in {EVAL_LEDGER.name, "checkpoints_v5.sqlite3",
                                                      "live_probe_ledger.sqlite3"}:
        raise ValueError("Evaluation, checkpoints and interactive usage must be isolated")
    return path


class LLMUsageLedgerV5:
    """Reserve each call before transport and settle it once, including failed requests."""

    def __init__(self, db_path=DEFAULT_LEDGER, max_calls=None):
        self.path = interactive_ledger_path(ledger_path=db_path)
        self._initialize(max_calls, _USAGE["max_calls"])

    def _initialize(self, max_calls, limit):
        self.max_calls = limit if max_calls is None else max_calls
        if type(self.max_calls) is not int or not 0 < self.max_calls <= limit:
            raise ValueError("Invalid Agent V5 call limit")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                seq INTEGER PRIMARY KEY, started_at TEXT, purpose TEXT, model TEXT,
                prompt_tokens INTEGER, completion_tokens INTEGER, total_tokens INTEGER,
                latency_ms REAL, outcome TEXT, session_id TEXT, turn_idx INTEGER)""")

    @property
    def calls(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT count(*) FROM calls").fetchone()[0]

    def reserve(self, purpose, model, session_id, turn_idx):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM calls").fetchone()[0] >= self.max_calls:
                raise LLMBudgetExceeded("Agent V5 调用额度已用完。")
            return db.execute("""INSERT INTO calls(started_at,purpose,model,outcome,session_id,turn_idx)
                                 VALUES(?,?,?,'reserved',?,?)""",
                              (datetime.now(UTC).isoformat(), purpose, model, session_id, turn_idx)).lastrowid

    def complete(self, seq, *, outcome, latency_ms, usage=None):
        tokens = {k: (usage or {}).get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
        if tokens["total_tokens"] is None and all(type(v) is int for v in list(tokens.values())[:2]):
            tokens["total_tokens"] = tokens["prompt_tokens"] + tokens["completion_tokens"]
        event = dict(seq=seq, outcome=outcome, latency_ms=latency_ms, **tokens)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            if not db.execute("""UPDATE calls SET prompt_tokens=:prompt_tokens,completion_tokens=:completion_tokens,
                    total_tokens=:total_tokens,latency_ms=:latency_ms,outcome=:outcome
                    WHERE seq=:seq AND outcome='reserved'""", event).rowcount:
                raise ValueError("Unknown or completed reservation")
        return event


_INDEX = r"(?:PCI|RQI|RDI|PBI|SRI|PQI|PWI|PSSI|MQI)"
_NOTATION = re.compile(
    rf"(?:(?<![\w./-])(?:{_INDEX}(?:\s*/\s*{_INDEX})+|JTG/T)"
    r"|(?<![a-z_./-])万?元\s*/\s*(?:平方米|平米|米|公里|年|m2|km|m))"
    r"(?![\w./-])", re.I | re.ASCII)
_PRIVATE = re.compile(
    r"(?:file:|https?:|[A-Z]:[\\/]|[\\]|(?:~|\.\.?)?/[\w.-]+/|(?<![a-z0-9])/(?:[\w.-]+))"
    r"|\.env(?![a-z0-9_])|[\w.-]+/[\w.-]+\.[a-z0-9]+"
    r"|[\w.-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)|(?:sk-|lsv2_|bearer\s|api[_-]?key\s*[:=])"
    r"|</?think\b|(?:规范|条文)原文\s*[:：]|(?:^|\n)\s*(?:user|assistant|system|用户|助手)\s*[:：]", re.I)
_PRIVATE_KEYS = {"text", "raw", "rows", "messages", "path", "file_path", "raw_text", "raw_clause", "raw_values_json",
                 "reasoning_content", "api_key", "source_file", "source_row", "source_sheet", "source_locator",
                 "source_record_id", "screening_inputs", "original_text", "maintenance_history_raw"}


def sanitize_message(message):
    text = validate_text(message)
    view = _NOTATION.sub(" ", normalize("NFKC", text))
    if len(text) > 600 or _PRIVATE.search(view):
        raise PrivacyError("仅可传输脱敏短问句，请将原始资料留在本地。")
    return text


_GENERATED_ID = re.compile(r"(?<![\w./-])([\w-]+)/[\w-]+/[\w-]+/\d+(?:\.\d+)?/\d+(?:\.\d+)?(?![\w./-])",
                           re.ASCII)


def _alias(sid):
    return "unit_" + sha256(sid.encode()).hexdigest()[:16]


def local_message(message, meta, manager):
    """Only an exact, registered unit may occupy the path-shaped slot in a local question."""
    if meta.source_file and meta.data_source == "project_parquet":
        message = message.replace(meta.source_file, "当前项目")
    if "/" not in message or meta.data_source != "project_parquet":
        return sanitize_message(message)
    index = manager.segment_routes(meta.project_id)
    masked = _GENERATED_ID.sub(lambda m: _alias(m[0]) if index.get(m[0]) == m[1] else m[0], message)
    sanitize_message(masked)
    return validate_text(message)


def _model_message(message):
    return sanitize_message(_GENERATED_ID.sub(lambda m: _alias(m[0]), message))


def _compact(value):
    if isinstance(value, str):
        return sanitize_message(value)
    if isinstance(value, list):
        return [_compact(v) for v in value[:32]]
    if isinstance(value, dict):
        if any(not isinstance(k, str) or k.casefold() in _PRIVATE_KEYS for k in value):
            raise PrivacyError("原始字段不进入模型上下文。")
        result = {}
        for k, v in value.items():
            if k in {"segment_id", "last_leading_segment", "ranked_segment"} and isinstance(v, str) and _GENERATED_ID.fullmatch(v):
                v = _alias(v)
            if k == "segment_ids" and isinstance(v, list):
                v = [_alias(s) if isinstance(s, str) and _GENERATED_ID.fullmatch(s) else s for s in v]
            result[sanitize_message(k)] = _compact(v)
        return result
    if value is not None and type(value) not in (int, float, bool):
        raise PrivacyError("只可传输结构化摘要。")
    return value


def memory_summary(text):
    try:
        return sanitize_message(text)[:300]
    except PrivacyError:
        return "（原始资料仅在本地处理）"


def _claim_paths(data, prefix=""):
    for key, value in (data.items() if isinstance(data, dict) else enumerate(data)):
        path = f"{prefix}{key}"
        if isinstance(value, (dict, list)):
            yield from _claim_paths(value, path + ".")
        elif claim_scalar(key, value):
            yield path


def compact_receipt(receipt):
    card = receipt_summary(receipt)
    if receipt.tool_name == SEARCH:
        card["result"]["evidence_status"] = receipt.result["evidence_status"]
    boundaries = {
        "level_2_pending": receipt.uncertainty.get("L2_verification_pending") or receipt.result.get("partial_l1"),
        "availability_unknown": receipt.uncertainty.get("causal_availability"),
        "missing_history_unknown": receipt.uncertainty.get("missing_history_is_unknown"),
        "scenario_costs": receipt.uncertainty.get("costs_and_pass_probabilities") == "research_scenario",
    }
    card["boundaries"] = {k: True for k, v in boundaries.items() if v}
    card["claim_paths"] = list(_claim_paths(card["result"]))
    return _compact(card)


def _candidate_projection(candidate):
    visible = {"candidate_id", "kind", "base_candidate_id", "selected_available", "strategy", "priority",
               "hold_spending_of", "excluded_treatments", "investment_yuan", "demand_count", "pending_count",
               "funded_units", "probe_treatments"}
    measured = {"spend_yuan", "pv_yuan", "shortfall_km_year", "passed_km_year", "mean_gap_score_km_year",
                "score_km_year", "improvement_per_wan", *IMPACT_UNITS}
    card = CandidateSummary.model_validate(candidate)
    values = card.model_dump(include=visible | measured)
    if not card.selected_available:
        values.update(dict.fromkeys(measured))
    return values | {"metric_units": IMPACT_UNITS}


def _planning_observation(receipt):
    """Positive projection. A new field in a local receipt never expands model access."""
    data = receipt.result
    allowed = ("unit_count", "projected_units", "latest_count", "anchor_count", "sample_count", "tested_units",
               "budget_available", "key_parameters_confirmed", "static_comparison", "available", "unassessed",
               "min_gap_km_year", "min_mean_gap_score_km_year", "gain_drop_fraction", "reselection_count",
               "original_gain", "fixed_gain", "spend_yuan", "pending_count", "selected_available")
    facts = {k: data[k] for k in allowed if type(data.get(k)) in (int, float, bool)}
    if receipt.tool_name in CANDIDATE_TOOLS:
        facts.update(_candidate_projection(data))
    for key in ("candidate_id","base_candidate_id"):
        if re.fullmatch(r"C[1-9][0-9]*", str(data.get(key))):
            facts[key] = data[key]
    if data.get("selected") in ("markov", "modified_s", "exponential", "piecewise"):
        facts["selected_model"] = data["selected"]
    for k in ("missing_price", "survey_gap"):
        if isinstance(data.get(k), list):
            facts[k + "_units"] = [r["units"] for r in data[k][:3] if type(r.get("units")) is int]
    for section, keys in (("parameters", ("budget_yuan", "target_percent", "width_m", "voi_budget_yuan")),
                          ("readiness", ("ranking", "pricing", "estimated_area_count")),
                          ("budget_counterfactual", ("identified", "gap_reduction_km_year"))):
        nested = data.get(section) or {}
        facts.update({k: nested[k] for k in keys if type(nested.get(k)) in (int, float, bool)})
    if "comparisons" in data:
        facts["candidates"] = [_candidate_projection(c) for c in data["candidates"]]
        facts["metric_units"] = DELTA_UNITS
        facts["changes"] = [{k: row[k] for k in ("changed_units", "changed_group_years", "spend_delta_yuan",
                                                 "passed_delta_km_year", "efficiency_delta", "score_delta_km_year",
                                                 *DELTA_UNITS)
                            if k in row and (row[k] is None or type(row[k]) in (int, float))} for row in data["comparisons"]]
        for row, change in zip(data["comparisons"], facts["changes"]):
            if re.fullmatch(r"C[1-9][0-9]*", str(row.get("candidate_id"))):
                change["candidate_id"] = row["candidate_id"]
    return dict(receipt_id=receipt.receipt_id, tool=receipt.tool_name,
                is_counterfactual=receipt.is_counterfactual, facts=facts)


def _spec(schema):
    if "anyOf" in schema:
        return "|".join(_spec(s) for s in schema["anyOf"] if s.get("type") != "null")
    if "enum" in schema:
        return "|".join(map(str, schema["enum"]))
    if schema.get("type") == "array":
        return _spec(schema["items"]) + "[]"
    kind = {"integer": "int", "number": "num", "string": "str", "object": "map"}.get(schema.get("type"), "value")
    for field, sign in (("exclusiveMinimum", ">"), ("minimum", ">="), ("maximum", "<=")):
        if field in schema:
            kind += sign + str(schema[field])
    return kind


@cache
def _contract(fn):
    schema = parameter_model(fn).model_json_schema()
    fields = {}
    for key, spec in schema["properties"].items():
        kind = _spec(spec)
        if key in schema.get("required", ()):
            kind += "!"
        elif spec.get("default") is not None:
            kind += " default=" + json.dumps(spec["default"], ensure_ascii=False)
        fields[key] = kind
    return fields


def compact_tool_contracts(registry, meta):
    # Mission tools have a separate, parameter-pinned planner and local candidate pool.
    available = set(registry.tools) - REGIONAL_TOOLS.keys()
    if meta.data_source != "project_parquet":
        available.difference_update((LIBRARY, *REVIEW_TOOLS))
    if meta.project_id == EMPTY or meta.completeness_tier == "empty":
        available &= {SEARCH}
    elif meta.project_id != ROAD:
        available.discard(ARCHIVE)
        missing = set(meta.missing_fields)
        coverage = meta.input_coverage
        if not coverage.get("l1", not missing.intersection(L1_KEYS)):
            available.discard(VOI)
        if not coverage.get("ranking", not missing.intersection(RANK_FIELDS)):
            available.discard(SMAA)
        if not coverage.get("pricing", not missing.intersection(GEOMETRY)):
            available -= {LCCA, SOLVE}
    return {name: _contract(fn) for name, fn in registry.tools.items() if name in available}


def scoped_tool_contracts(registry, session, meta, turn):
    """The model and the visible catalog must see the same query and active plan scopes."""
    state = session.query_state()
    scope = {}
    if meta.data_source == "project_parquet":
        manager = WorkspaceManagerV5(registry.projects_root)
        scope = project_scope(turn.message, meta, manager)
        selected = scope_inputs(meta, manager, scope.get("route_ids", state.route_ids),
                                            scope.get("segment_ids", state.segment_ids))
    else:
        selected = meta
    tools = compact_tool_contracts(registry, selected)
    if meta.data_source == "project_parquet" and session.query_context and "route_ids" not in scope:
        active = scope_inputs(meta, manager, session.route_ids, session.segment_ids)
        tools.pop(SOLVE, None)
        if SOLVE in (plan_tools := compact_tool_contracts(registry, active)):
            tools[SOLVE] = plan_tools[SOLVE]
    return selected, tools


def identity_reply(profile):
    caps = RuntimeCapabilities(profile)
    name = "我是公路养护决策助手 V5.3。"
    if caps.mode == "offline":
        return name + "当前为本地模式（离线），不调用外部对话模型。"
    spec = caps.profiles[profile]
    effort = spec.get("reasoning_effort")
    return name + f"当前对话模型为 {spec['model']}（{profile}）" + (f"，思考强度为 {effort}。" if effort else "。")


def _context(session, meta, turn):
    state = session.engineering_state
    plans = {pid: state.plan_registry[pid].params.get("gap_mode")
             for pid in (state.latest_plan_id, state.previous_plan_id) if pid in state.plan_registry}
    context = {} if meta.completeness_tier == "empty" else {
        k: v for k, v in state.constraints().items() if v not in ([], None)}
    return _compact(dict(
        runtime_capabilities=RuntimeCapabilities(turn.profile).public(),
        **session.memory.model_dump(mode="json"),
        engineering_state=dict(constraints=context, latest_plan_id=state.latest_plan_id,
                               previous_plan_id=state.previous_plan_id, gap_modes=plans),
        query_scope=(session.query_context.model_dump(include={"route_ids", "segment_ids", "as_of_year", "horizon_years"})
                     if session.query_context else None),
        project=dict(routes=meta.route_ids, completeness_tier=meta.completeness_tier, missing_fields=meta.missing_fields),
        receipts=[compact_receipt(r) for r in turn.receipts],
    ))


TOOL_GUIDANCE = {
    SEARCH: "说明病害、工法或规范主题，检索条文及适用范围。",
    FACTS: "查询历年检测与养护记录。对导入项目，检查数据是否齐全、能否建库时用 readiness=true，评价路况或地区养护需求时用 assessment=true。两种查询互斥，均统计指定年份和范围的全部单元。",
    SCREEN: "给出路线、单元或候选工法，筛查适用性并列出待补测项。",
    VOI: "给出补测预算，在资料齐全的单元中优化补测组合。补测预算独立于施工预算。",
    ARCHIVE: "指定目标年与交通增长情景，查归档预测和单元降幅排名。scenario 仅表示交通增长。",
    PREDICT: "按观测或假设预测次年路况。导入项目有相邻年记录时，可用 horizon_years 指定二至五年 PCI 规划预测。",
    SMAA: "按指定范围和权重偏好，用 SMAA 比较养护优先级与排序稳定性。",
    LCCA: "指定工法与分析范围，比较全寿命周期费用。",
    SOLVE: "给出施工预算与约束，试排连续施工方案或修改已有方案。",
    INSPECT: "指定已有方案版本和台账，核对施工区段与费用等明细。",
    COMPARE: "指定两个已保存的方案版本，比较单元增减与费用变化。",
    LIBRARY: "预览当前地区项目的年度或五年养护项目库，按项目资金和 PQI 或 MQI 目标试排，不保存。",
    AUDIT: "自主决策时，按同口径实测配对回看各衰减模型，选择规划情景。",
    REVIEW: "自主决策时，诊断目标缺口、尝试调整工法和年度并复核预算，保留采纳或放弃的依据。",
    TRACE: "从本轮分析定位待核单元，查验同年候选工法、原表位置和已审核的规范证据。",
}
_DECIDE = """你是公路养护助手。以本轮 message 为准，仅在追问时承接历史。只返回一个符合 schema 的 JSON 对象。
direct_reply 填 direct_answer。直接回答交流、方法讨论与写作，不编造工程结论或引用。
用户询问思路、操作示例、工具或参数时不执行。需要规划时，在 direct_answer 解释取舍和依赖，
在 workflow 按顺序给出各步可用 tool 和面向用户的简短 purpose，避免重复列步骤。仅描述建议，不声称已经执行。
自我介绍和工具帮助用 capabilities 路由。capability_topics 只选本轮明确询问的主题：
identity 模型身份，profiles 档位对比，overview 业务能力，tools 完整目录，usage 用法，parameters 参数，clock 当前北京时间。
讨论单个工具填 help_tool，按 tools、referents.last_catalog 的展示顺序和 last_help_tool 解析追问。
重点说明适用场景、参数如何影响结果和使用建议。系统自动附上注册表里的参数类型、约束、默认值，或所问的目录、配置、时间。
不要在解释里重复这些表格或猜测具体数值。需要说明默认值时用字段名=默认值。配置以 runtime_capabilities 为准。
clarify 只填 clarify_question，仅在歧义影响执行时问一个问题。
execute_tools 只填非空 actions，每项为 {"tool":"工具名","params":{}}。程序自动核验并成稿，无需为回答、解释或核验再规划。
若用户要求先排序再追溯首位（含确认执行上轮计划），在同一次决策中依次列出排序工具和 query_engineering_facts，
设置 needs_followup=true，省略 segment_id。
程序会分批执行，并从本轮排序结果绑定首位单元。仅在本轮要求实际执行时使用 actions。
地区项目需要综合权衡、检验缺口并调整方案时，若工具可用，可用 decision_review 路由，仅提出一项 adapt_maintenance_program。
只建议主要目标 strategy、高速优先 priority 或原支出封顶 hold_spending。范围、模型、预算由本地从用户要求绑定。
程序先展示可修改的任务计划，确认后自行选择回看及追查工具。不要直接指定回看结果或待核单元。
项目计算以可用 tools 为准，能完成部分工作就先取证，不能用口头猜测代替。独立动作同批执行，试排须明确授权。只传明确变更，其余继承 engineering_state 中的方案，query_scope 仅供查询。求解后无需后续规划。
! 为必填。仅传必填和用户明确指定的参数，省略空值、默认项和本地绑定的项目、范围与约束。"""
_DRAFT = """返回中文 JSON。程序将另附已核验的数值、依据和条文。简洁解释结论、局限与下一步，不重复罗列结果。
区分观测、预测、情景与推断，遵守各回执的 boundaries。缺项保留可做的初筛和补测需求，不推定因果或批准。
每个事实就近标注 [E编号]。无需数值时省略 claims。确需数值时在 answer 用 {{0}} 等零起始槽位，
claims 依次选本轮 receipt_id、该回执 claim_paths 中的原样 result_path 和简短 label，程序填值、单位和来源。"""
_REPAIR = """只返回修订 fragment 的 JSON，删除无依据的断言，不重写其他段落。标明本轮 [E编号]。
确需数值时用 {{0}} 等槽位和 claims，result_path 只从对应回执的 claim_paths 选择。"""


@cache
def _response_contract(schema):
    spec = schema.model_json_schema()
    if schema is not TurnDecisionV5:
        return spec
    # Only expose fields applicable to each branch. Local authorization derives edits from the user.
    variants = []
    for kind, field in (("direct_reply", "direct_answer"), ("clarify", "clarify_question"),
                        ("execute_tools", "actions")):
        props = {"action_kind": {"const": kind}}
        if field == "actions":
            props["actions"] = spec["properties"]["actions"] | {"minItems": 1}
            props["needs_followup"] = {"type": "boolean", "default": False,
                                       "description": "仅当另一个工具的必需输入须从本批结果取得时为 true。"}
        else:
            props[field] = {"type": "string", "minLength": 1}
            if kind == "direct_reply":
                for key in ("capability_topics", "help_tool", "workflow"):
                    props[key] = spec["properties"][key]
        variants.append({"properties": props, "required": [field]})
    return {"title": spec["title"], "type": "object", "$defs": spec["$defs"], "required": spec["required"],
            "properties": {"route_kind": {"enum": sorted(tracing.ROUTES)}}, "oneOf": variants,
            "unevaluatedProperties": False}


def _tool_guidance(tools):
    guidance = {k: TOOL_GUIDANCE[k] for k in tools if k in TOOL_GUIDANCE}
    if SEARCH in guidance:
        guidance[SEARCH] += ("top_k 限制初始检索候选数，扩展和筛选后条数可变。"
                             "char_budget 是证据字符总预算，超额的整条证据会跳过，不逐条截断。")
    return guidance


class DeepSeekClientV5:
    def __init__(self, root=ROOT, *, mode="offline", profile=None, ledger_path=None, ledger=None, transport=None,
                 max_calls=None):
        if mode not in ("offline", "live"):
            raise ValueError("Expected offline or live mode")
        configured = RuntimeCapabilities(profile or CONFIG["interactive_profile"])
        self.profile = "offline" if mode == "offline" else configured.profile
        self.mode = RuntimeCapabilities(self.profile).mode
        self.settings = load_llm_settings(Path(root)) if self.mode == "live" else {}
        self.settings.update(configured.profiles[self.profile])
        if ledger is not None and not isinstance(ledger, LLMUsageLedgerV5):
            raise ValueError("Expected an isolated Agent V5 ledger")
        self.ledger_path = ledger.path if ledger is not None else interactive_ledger_path(ledger_path=ledger_path)
        self.transport, self.ledger, self.max_calls = transport, ledger, max_calls

    def identity_reply(self, profile=None):
        return identity_reply(profile or self.profile)

    def decide_v5_3_step(self, mission, turn, registry, candidates, *, human_branch=None):
        """Transmit only a typed goal, public skill cards and aggregate observations."""
        pinned = {"route_id", "library_years", "metric", "decay_model", "as_of_year", "voi_budget_yuan", "investment_yuan"}
        def argument(spec):
            if "|" not in spec:
                return spec
            return dict(choices=spec.removesuffix("!").split("|"), required=spec.endswith("!"))
        tools = {k: {field: argument(spec) for field, spec in _contract(registry.tools[k]).items() if field not in pinned}
                 for k in REGIONAL_TOOLS}
        cards = {k: v.model_dump() if k in mission.active_skills else
                 v.model_dump(include={"name", "stage", "trigger_summary"}) for k, v in catalogue().items()}
        if mission.goal.strategy != "quality":
            tools["compute_gap_lower_bound"].pop("include_budget_counterfactual", None)
        card = dict(goal=mission.goal.model_dump(exclude={"route_id"}), single_route=bool(mission.goal.route_id),
                    focus=mission.focus, selected_model=mission.selected_model, confirmed=mission.confirmed,
                    remaining_steps=MAX_STEPS-len(turn.thinking_trace), max_candidates=MAX_CANDIDATES,
                    active_skills=mission.active_skills, skills=cards, tools=tools,
                    human_branch=human_branch, candidates=[_candidate_projection(c) for c in candidates],
                    observations=[_planning_observation(r) for r in turn.receipts])
        prompt = """你是地区养护规划调度员。只返回符合 schema 的下一步 JSON，不输出推理过程。
每步只填一个动作所需字段。load_skill 指定 skill_id。call_tools 的 tool_calls 是至多四个 {tool,params}。
按回执决定下一步，范围和已确认参数由本机绑定，不得猜测金额。先核查数据、回看选模，再试排基准和局部调整。
对照达标里程、支出与效率，按需要检验缺口、追查样例或对一个有区间依据的工法做恢复下限检验。
需人工选择时 request_human_checkpoint 指定 mid_course_branch。反事实不得推荐。
沿用人工选择的约束。仅有需求清单时不计算节约额。复用上轮候选时先用 compare_candidate_plans，
单个用 candidate_id 复核，多个用 candidate_ids 对照。保留最后一步 submit_recommendation，
指定已有的 recommended_candidate_id 和本轮 reason_receipt_ids。
本机将逐项绑定实际值、复核版本并等待人工选择，不能保存或签发。"""
        return self._request("decide_v5_3_step", prompt, AgentStepDecision, _compact(card), turn)

    def decide_turn(self, session, meta, turn, registry):
        state = session.query_state()
        selected, tools = scoped_tool_contracts(registry, session, meta, turn)
        card = _context(session, selected, turn)
        card.update(message=_model_message(turn.message), tools=tools)
        card["tool_guidance"] = _tool_guidance(tools)
        decision = self._request("decide_turn", _DECIDE, TurnDecisionV5, card, turn)
        ids = [*state.segment_ids, *session.segment_ids, *(m[0] for m in _GENERATED_ID.finditer(turn.message))]
        aliases = {_alias(s): s for s in ids if _GENERATED_ID.fullmatch(s)}
        for action in decision.actions:
            args = action.params
            if isinstance(args.get("segment_id"), str):
                args["segment_id"] = aliases.get(args["segment_id"], args["segment_id"])
            if isinstance(args.get("segment_ids"), list):
                args["segment_ids"] = [aliases.get(s, s) if isinstance(s, str) else s for s in args["segment_ids"]]
        return decision

    def synthesize(self, session, meta, turn):
        # A draft may cite only this turn's evidence. Older conversation and default constraints
        # belong to planning, where a reference can be resolved before any tool runs.
        card = dict(message=_model_message(turn.message), completeness_tier=meta.completeness_tier,
                    receipts=[compact_receipt(r) for r in turn.receipts])
        if turn.route_kind == "trace":
            card["ranked_segment"] = next((r.params["segment_id"] for r in turn.receipts
                                            if r.params.get("segment_id")), None)
        return self._request("synthesize", _DRAFT, DraftV5, _compact(card), turn)

    def repair_claims(self, turn, fragment, codes):
        card = _compact(dict(fragment=fragment, errors=tracing.rejection_codes(codes),
                             receipts=[compact_receipt(r) for r in turn.receipts]))
        return self._request("repair_claims", _REPAIR, DraftV5, card, turn)

    def repair_direct(self, turn, tools):
        # Regenerate from public contracts only. A rejected draft may contain private text.
        prompt = ("重新回答用户的工具或方法问题，只返回含 answer 的 JSON。解释如何选择、调整和衔接工具。"
                  "程序会另附参数表或目录，请用一小段话说明关键取舍，勿重列工具清单、具体数值、编号、工程结论或引用，勿声称已执行。")
        card = dict(message=_model_message(turn.message), errors=tracing.rejection_codes(turn.draft_rejections),
                    tools=tools, tool_guidance=_tool_guidance(tools))
        return self._request("repair_direct", prompt, DirectRevision, card, turn).answer

    def _request(self, purpose, prompt, schema, card, turn):
        if self.mode != "live" or not all(self.settings.get(k) for k in ("base_url", "api_key")):
            raise LLMError("对话模型不可用。")
        try:
            endpoint = httpx.URL(self.settings["base_url"])
        except httpx.InvalidURL:
            raise LLMError("无效的服务地址。") from None
        if endpoint.scheme != "https" or not endpoint.host or endpoint.userinfo or endpoint.query or endpoint.fragment:
            raise LLMError("无效的服务地址。")
        url = str(endpoint).rstrip("/") + ("" if endpoint.path.strip("/") else "/v1") + "/chat/completions"
        spec = CONFIG["profiles"][self.profile]
        model, effort = spec["model"], spec["reasoning_effort"]
        content = json.dumps(card | {"schema": _response_contract(schema)}, ensure_ascii=False,
                             allow_nan=False, separators=(",", ":"))
        payload = dict(model=model, stream=False, max_tokens=spec["max_tokens"], response_format={"type": "json_object"},
                       messages=[dict(role="system", content=prompt), dict(role="user", content=content)])
        if effort:
            payload.update(thinking={"type": "enabled"}, reasoning_effort=effort)
        else:
            payload["temperature"] = 0
        if self.ledger is None:
            self.ledger = LLMUsageLedgerV5(self.ledger_path, self.max_calls)
        seq = self.ledger.reserve(purpose, model, turn.session_id, turn.turn_idx)
        with tracing.span(purpose, "llm", parent=tracing.current.get()) as metrics:
            started, outcome, usage = perf_counter(), "invalid_response", {}
            issue = "response_envelope"
            try:
                with httpx.Client(transport=self.transport, trust_env=False, follow_redirects=False,
                                  timeout=httpx.Timeout(180 if effort else 45, connect=10)) as client:
                    response = client.post(url, json=payload, headers={"Authorization": "Bearer " + self.settings["api_key"]})
                response.raise_for_status()
                data = response.json()
                usage = {k: v for k, v in (data.get("usage") or {}).items() if type(v) is int and v >= 0}
                details = (data.get("usage") or {}).get("completion_tokens_details")
                if isinstance(details, dict) and type(n := details.get("reasoning_tokens")) is int and n >= 0:
                    metrics["reasoning_tokens"] = n
                choice = data["choices"][0]
                if choice.get("finish_reason") == "length":
                    outcome = "length"
                    raise LLMError("输出达到长度上限。")
                raw = choice["message"]["content"]
                issue = "json_decode"
                decoded = _decode(raw)
                issue = "schema_validation"
                reply = schema.model_validate(decoded)
                if "<think" in reply.model_dump_json().lower():
                    issue = "reasoning_content"
                    raise ValueError("Unexpected reasoning content")
                if isinstance(reply, TurnDecisionV5):
                    metrics.update(needs_followup=reply.needs_followup, actions=len(reply.actions))
                outcome = "ok"
                return reply
            except httpx.HTTPStatusError as exc:
                outcome = f"http_{exc.response.status_code}"
                raise LLMError("模型请求失败。") from None
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                outcome = "timeout" if isinstance(exc, httpx.TimeoutException) else "transport_error"
                raise LLMError("模型连接失败。") from None
            except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                metrics["response_issue"] = issue
                if (schema is TurnDecisionV5 and isinstance(exc, ValidationError)
                        and any(e["loc"][:1] == ("actions",) and e["loc"][-1] == "tool"
                                and e["type"] == "value_error" for e in exc.errors(include_input=False))):
                    raise UnavailableTool("模型提出了未注册的工具。") from None
                raise LLMError("模型输出结构无效。") from None
            finally:
                event = self.ledger.complete(seq, latency_ms=(perf_counter()-started)*1000, outcome=outcome, usage=usage)
                turn.llm_usage.append(dict(purpose=purpose, model=model, **event))
                metrics.update(outcome=outcome, latency_ms=event["latency_ms"])
                counts = {"input_tokens": event["prompt_tokens"], "output_tokens": event["completion_tokens"],
                          "total_tokens": event["total_tokens"]}
                if any(v is not None for v in counts.values()):
                    metrics["usage_metadata"] = {k: v for k, v in counts.items() if v is not None}
