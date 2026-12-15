"""DeepSeek JSON transport with a separate, reservation-based V4 call budget."""
from contextlib import closing
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import sqlite3
from time import perf_counter
from unicodedata import normalize

import httpx

from pavement_knowledge.config import load_llm_settings as project_llm_settings

from . import CONFIG, ROOT, tracing
from .registry import parameter_model
from .session_state import ConstraintsV4, DialogueReply, PlanStep, ReplyV4, local_db_path

DEFAULT_LEDGER = ROOT / CONFIG["llm_usage"]["database"]
EVAL_LEDGER = ROOT / CONFIG["llm_usage"]["evaluation_database"]
EVAL_MAX_CALLS = CONFIG["llm_usage"]["evaluation_max_calls"]
MAX_CALLS = CONFIG["llm_usage"]["max_calls"]
# Reserve the full F8 allocation without reading or charging its rows to interactive clients.
INTERACTIVE_MAX_CALLS = MAX_CALLS - EVAL_MAX_CALLS


def load_llm_settings(root):
    """The workbench and CLI share a model profile independent of the evaluation run."""
    return project_llm_settings(root) | CONFIG["interactive_llm"]


class LLMError(RuntimeError):
    pass


class LLMBudgetExceeded(LLMError):
    pass


class PrivacyError(LLMError):
    pass


def _same_ledger(path, target):
    return path == target.resolve() or path.exists() and target.exists() and path.samefile(target)


def interactive_ledger_path(db_dir=None, ledger_path=None):
    path = local_db_path(ledger_path or (Path(db_dir) / DEFAULT_LEDGER.name if db_dir else DEFAULT_LEDGER))
    if _same_ledger(path, EVAL_LEDGER):
        raise ValueError("F8 评测账本不可用于交互。")
    return path


class LLMUsageLedger:
    def __init__(self, db_path=DEFAULT_LEDGER, max_calls=None, *, evaluation=False):
        self.path = local_db_path(db_path) if evaluation else interactive_ledger_path(ledger_path=db_path)
        if evaluation and _same_ledger(self.path, DEFAULT_LEDGER):
            raise ValueError("F8 评测不可使用交互账本。")
        ceiling = EVAL_MAX_CALLS if evaluation else INTERACTIVE_MAX_CALLS
        max_calls = ceiling if max_calls is None else max_calls
        if type(max_calls) is not int or not 0 < max_calls <= ceiling:
            raise ValueError("Invalid Agent V4 call limit")
        self.max_calls = max_calls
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
                raise LLMBudgetExceeded("Agent V4 调用额度已用完。")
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


_RAW_FIELD = re.compile(
    r"""(?:raw_values_json|raw_text|raw_clause|source_locator|source_record_id|source_file|source_sheet|source_row)"""
    r"""["']?(?:\s*[:=]|\s+(?:[\[{]|[a-z0-9_./\\-]+))"""
    r"""|(?:[/\\]\S*|(?<=\S)(?<!导入)(?<!支持))\.(?:xlsx?|csv|duckdb|parquet)(?![a-z0-9_])""", re.I)
_RECORD = re.compile(
    r"""\{\s*["']?[\w.-]+["']?\s*:|\[\s*(?:\[|["'][^]]*,)|DataFrame\s*\(|<[\w:.-]+(?:\s+[^<>]*)?/?>"""
    r"""|(?:route_id|segment_id|inspection_id|evaluation_year|as_of_year|pci_standard_t)\s*:\s*\S""", re.I)
_STANDARD = re.compile(r"clause_number|第\s*[\dX一二三四五六七八九十百零〇]+\s*[章节条]|JTG|规范原文|条文原文|原文\s*:", re.I)
_ROW_ID = re.compile(r"(?:[A-Z][\w-]*\d[\w.-]*|K\d+\+\d+|上行|下行|[左右]幅|第?.{1,2}车道)", re.ASCII | re.I)
_COLUMN = re.compile(r"route_id|route_code|segment_id|unit_id|pci_standard_t|source_locator|路线编号|单元编号|起点桩号|终点桩号|桩号", re.I)
_SCORES = {"pci", "rqi", "rdi", "pbi", "sri", "pssi", "pqi"}


def _pasted_table(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for delimiter in ("\t", "|", ",", ";"):
        widths = set()
        for line in lines:
            if delimiter not in line:
                continue
            cells = [v.strip(" \"'") for v in line.strip("|").split(delimiter)]
            if len(cells) < 2:
                continue
            if (len(cells) in widths or delimiter == "\t" or delimiter == "|" and
                    (len(cells) >= 3 or line.startswith("|") and line.endswith("|"))):
                return True
            widths.add(len(cells))
            numbers = sum(bool(re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", v)) for v in cells)
            identifiers = sum(bool(_ROW_ID.fullmatch(v)) for v in cells)
            if delimiter == "," and not numbers and cells[-1].endswith("?") and identifiers == len(cells)-1:
                continue  # A list of route codes followed by a question, without measurements.
            if (numbers + identifiers >= 2 or len(cells) >= 3 and numbers
                    or any(_COLUMN.fullmatch(v) for v in cells)):
                return True
    # Space-aligned inspection exports, including a single row without its header.
    for line in lines:
        cells = line.split()
        if len(cells) >= 4:
            numeric = sum(bool(re.fullmatch(r"\d+(?:\.\d+)?", v)) for v in cells)
            identifiers = sum(bool(_ROW_ID.fullmatch(v)) for v in cells)
            if (numeric == len(cells) or identifiers >= 2 and numeric
                    or numeric >= 2 and identifiers and not line.endswith("?")):
                return True
    return sum(len(re.split(r"\s{2,}", line)) >= 3 for line in lines) >= 2


def sanitize_message(message):
    if not isinstance(message, str) or len(message) > 6000:
        raise PrivacyError("仅可发送精简问题，请将工程表格或规范留在本地。")
    text = normalize("NFKC", message)
    fields = re.findall(r"""(?<![a-z0-9_])([a-z_][\w.-]*)["']?\s*[:=]\s*\S""", text.lower(), re.ASCII)
    score_question = text.rstrip().endswith("?") and set(fields) <= _SCORES
    if (_RAW_FIELD.search(text) or _RECORD.search(text) or _pasted_table(text)
            or len(re.findall(r"(?m)^\s*-?\s*[\w.-]+\s*:\s*\S", text)) >= 2
            or len(fields) >= 3 and not score_question or len(fields) >= 2 and ("\n" in text or "_id" in text.lower())
            or _STANDARD.search(text) and (len(text) > 120 or "\n" in text and len(text) > 60)):
        raise PrivacyError("疑似原始表格或条文，请先在本地提取摘要。")
    return message.strip()


def compact_receipt(receipt):
    """Project out selected scalars. Never forward raw rows, document text, paths or provenance files."""
    result = receipt.result
    fields = ("plan_id", "plan_a", "plan_b", "unit_count", "scope_unit_count", "candidate_count",
              "candidate_pool_size", "option_count", "skid_priority_tilt", "safety_cap_ratio",
              "budget_yuan", "spend_yuan", "remaining_yuan", "n_sections", "n_candidates", "safety_covered",
              "tested_units", "spent_yuan", "cost_delta_yuan", "risk_delta_m2", "safety_delta", "solver_status",
              "minimum_feasible_budget_yuan", "row_count", "horizon_years", "weight_regime", "partial_l1")
    summary = {k: result[k] for k in fields if k in result and isinstance(result[k], (str, int, float))}
    for name in ("layer_counts", "ood_warnings", "input_modes"):
        if name in result:
            summary[name] = {k: v for k, v in result[name].items() if type(v) is int}
    for name in ("decisions", "annual", "forecasts", "rapid_decay", "rankings", "options", "cards"):
        if rows := result.get(name):
            keys = ("segment_id", "treatment_id", "region", "Bel_hard", "Pl_hard", "input_mode", "target_year", "scenario",
                    "pci_standard_q50", "pqi", "drop_points", "ood_warning_level", "p_top_k", "expected_rank",
                    "lcca_euac_yuan", "standard", "clause_number", "anchor_verified")
            summary[name] = [{k: v for k, v in row.items() if k in keys and
                              (v is None or type(v) in (bool, int, float) or isinstance(v, str) and len(v) <= 100)}
                             for row in rows[:2]]
    return dict(receipt_id=receipt.receipt_id, tool=receipt.tool_name, execution_mode=receipt.execution_mode,
                cached_reuse=receipt.cached_reuse, source_execution_mode=receipt.source_execution_mode,
                is_counterfactual=receipt.is_counterfactual, result=summary, missing_fields=receipt.missing_fields[:12])


def _compact(value):
    """Apply the same privacy boundary to imported identifiers and model-supplied parameters."""
    if isinstance(value, str):
        if len(value) > 160 or "\n" in value or "\t" in value:
            raise PrivacyError("项目标识过长或包含表格，请在本地核对。")
        return sanitize_message(value)
    if isinstance(value, list):
        return [_compact(v) for v in value[:32]]
    if isinstance(value, dict):
        return {_compact(k): _compact(v) for k, v in value.items()}
    return value


def _decode(raw):
    clean = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I).strip()
    clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", clean, flags=re.I)
    try:
        return json.loads(clean, strict=False)
    except json.JSONDecodeError:
        # Repair a wrapped JSON object or trailing commas locally. No second paid request.
        obj = clean[clean.index("{"):clean.rindex("}")+1]
        return json.loads(re.sub(r",\s*([}\]])", r"\1", obj), strict=False)


_PLAN = """以道路养护助理身份返回符合 schema 的 JSON。自主判断是否需要工具，独立动作可并行，依赖动作等回执，
已有充分证据则 actions 为空。只改用户明确指定的上下文，常识、写作、原理讨论用 chat，不改项目或预算。
按 tools 中各工具独立的参数类型和枚举填写 params，未指定的可选参数省略，项目由本地绑定。
context.scenario 只用于养护决策。查询衰减最快的路段时使用 query_archived_forecast 的 rapid_decay，按需指定 top_k。
仅在用户要求试排或修改方案时用 portfolio。缺弯沉、钻芯等保留 L1 与补测。
不得审批、发包或调用外部动作。"""
_DIALOGUE = """你是公路养护决策智能体 V4，当前对话模型由 dialogue_model 给出。按 schema 用中文直接回答用户的问题。
本轮没有工具回执，不得编造引用、项目数值、规范条款或执行结果。普通对话无需套用工程分析模板。
previous_dialogue 只用于理解追问。解释专业问题时说明依据、假设和局限，含义不清时提出具体的澄清问题。
区分本系统的单元次年预测中位数与独立的五年马尔可夫规划期望值。后者允许向较好状态转移，不能据此认定养护效果。"""
_REPLY = """按 schema 返回中文 JSON 成稿。直接回应问题，不输出思维过程。开放讨论可进行工程分析和写作。
有回执时仅补充专业分析推断，本地会另附数值、来源和风险。每项事实标明本轮 [E1] 等证据，按回执区分工程事实、
规范要求、模型预测与研究情景假设。不猜条款、项目值、审批或因果效果。pci_fallback 不推 PQI。
BND_ADVISORY 是建议偏离。缺项目检测仍给 L1 备选与 VoI。"""


class DeepSeekClient:
    def __init__(self, root=ROOT, *, mode="offline", ledger_path=None, ledger=None, transport=None, evaluation=False):
        if mode not in ("offline", "live"):
            raise ValueError("Expected live or offline mode")
        self.mode, self.transport, self.ledger = mode, transport, ledger
        self.ledger_path = ledger_path or Path(root) / CONFIG["llm_usage"]["database"]
        settings = project_llm_settings if evaluation else load_llm_settings
        self.settings = settings(Path(root)) if mode == "live" else {}

    def identity(self):
        name = "我是公路养护决策智能体 V4。"
        if self.mode == "offline":
            return name + "当前为本地模式，未调用大语言模型。"
        if not all(self.settings.get(k) for k in ("base_url", "model", "api_key")):
            return name + "对话模型配置不完整，当前只能在本地回答。"
        effort = self.settings.get("reasoning_effort")
        thinking = f"，已开启思考模式（{effort}）" if effort else ""
        return name + f"当前配置的对话模型是 {self.settings['model']}{thinking}。"

    def _request(self, purpose, schema, state, meta, turn, registry=None):
        message = sanitize_message(turn.message)
        if not all(self.settings.get(k) for k in ("base_url", "model", "api_key")):
            raise LLMError("DeepSeek 配置不完整。")
        model = self.settings["model"]
        base = self.settings["base_url"].rstrip("/")
        try:
            endpoint = httpx.URL(base)
        except httpx.InvalidURL:
            raise LLMError("DeepSeek 地址无效。") from None
        if endpoint.scheme != "https" or not endpoint.host or endpoint.userinfo or endpoint.query or endpoint.fragment:
            raise LLMError("请检查 DeepSeek HTTPS 地址。")
        if not endpoint.path.strip("/"):
            base += "/v1"
        card = _compact(dict(context=state.constraints(), latest_plan_id=state.latest_plan_id,
                             previous_plan_id=state.previous_plan_id, project=dict(routes=meta.route_ids,
                             completeness_tier=meta.completeness_tier, missing_fields=meta.missing_fields),
                             receipts=[compact_receipt(r) for r in turn.receipts]))
        card.update(message=message, schema=schema.model_json_schema())
        if schema is DialogueReply:
            card["dialogue_model"] = model
        # Reuse only a short exchange already seen by this model. Local material stays local.
        if not turn.receipts and state.messages and state.messages[-1].get("dialogue_model") == model:
            pair = state.messages[-2:]
            if all(len(m["content"]) <= 600 for m in pair):
                try:
                    card["previous_dialogue"] = {m["role"]: sanitize_message(m["content"]) for m in pair}
                except PrivacyError:
                    pass
        if registry:
            card["context_schema"] = ConstraintsV4.model_json_schema()
            card["tools"] = {name: parameter_model(fn).model_json_schema() for name, fn in registry.tools.items()}
        content = json.dumps(card, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        prompt = _PLAN if registry else _DIALOGUE if schema is DialogueReply else _REPLY
        payload = dict(model=model, stream=False, max_tokens=self.settings.get("max_tokens", 2400),
                       response_format={"type": "json_object"},
                       messages=[dict(role="system", content=prompt),
                                 dict(role="user", content=content)])
        effort = self.settings.get("reasoning_effort")
        if effort:
            payload.update(thinking={"type": "enabled"}, reasoning_effort=effort)
        else:
            payload["temperature"] = 0
            if model.lower().startswith("deepseek-v4"):
                payload["thinking"] = {"type": "disabled"}
        if self.ledger is None:
            self.ledger = LLMUsageLedger(self.ledger_path)
        seq = self.ledger.reserve(purpose, model, state.session_id, turn.turn_idx)
        with tracing.llm_call(purpose, model) as metrics:
            started, outcome, usage = perf_counter(), "invalid_response", {}
            try:
                with httpx.Client(timeout=httpx.Timeout(180 if effort else 45, connect=10), trust_env=False,
                                  transport=self.transport, follow_redirects=False) as client:
                    response = client.post(base + "/chat/completions", json=payload,
                                           headers={"Authorization": "Bearer " + self.settings["api_key"]})
                response.raise_for_status()
                data = response.json()
                usage = {k: v for k, v in (data.get("usage") or {}).items() if type(v) is int and v >= 0}
                choice = data["choices"][0]
                if choice.get("finish_reason") == "length":
                    outcome = "length"
                    raise LLMError("DeepSeek 输出达到长度上限，已切换到本地处理。")
                obj = _decode(choice["message"]["content"])
                reply = schema.model_validate(obj)
                outcome = "ok"
                return reply
            except httpx.HTTPStatusError as exc:
                outcome = f"http_{exc.response.status_code}"
                raise LLMError(f"DeepSeek 请求未成功（{outcome}）。") from None
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                outcome = type(exc).__name__
                raise LLMError("DeepSeek 连接失败。") from None
            except (ValueError, IndexError, KeyError, TypeError, AttributeError):
                raise LLMError("DeepSeek 返回内容未通过结构校验。") from None
            finally:
                event = self.ledger.complete(seq, latency_ms=(perf_counter()-started)*1000, outcome=outcome, usage=usage)
                turn.llm_usage.append(dict(purpose=purpose, model=model, **event))
                metrics.update(outcome=outcome, latency_ms=event["latency_ms"])
                if event["total_tokens"] is not None:
                    metrics["usage_metadata"] = dict(input_tokens=event["prompt_tokens"],
                                                     output_tokens=event["completion_tokens"],
                                                     total_tokens=event["total_tokens"])

    def plan_turn(self, state, meta, turn, registry, fallback):
        if self.mode == "live" and not turn.diagnostics:
            try:
                return self._request("plan_turn", PlanStep, state, meta, turn, registry)
            except LLMError as exc:
                turn.diagnostics.append(str(exc))
        return fallback

    def synthesize(self, state, meta, turn, fallback):
        if self.mode == "live" and not turn.diagnostics:
            try:
                schema = ReplyV4 if turn.receipts else DialogueReply
                reply = self._request("synthesize", schema, state, meta, turn)
                turn.llm_mode = "live"
                return reply if turn.receipts else ReplyV4(answer=reply.answer)
            except LLMError as exc:
                turn.diagnostics.append(str(exc))
        return fallback
