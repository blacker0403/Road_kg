"""DeepSeek transport for reviewed, de-identified task cards and aggregate evidence."""

import asyncio
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from pavement_knowledge.config import load_llm_settings

from .specialists import SPECIALS
from .workspace import TOOLS

PROVIDER = "https://api.deepseek.com"
MODEL = "deepseek-v4-flash"
PROMPT = """你是道路养护决策业务的通用助理。理解目标、受众、限制和前文，自己制定简短的可见工作计划，按需组合工具，根据回执调整，直到解决任务。可做开放讨论、方案设计、提出反例、撰写简报、解释、比较、数据分析与多轮改稿。用户目标决定成果，避免套模板。最多400字，除非用户明确要长文。只按回执中的数值说明情况，不要心算或推定排名。禁止将总数当作密度；要比较比例和高低请用 query 并检查分母。标题和正文均不得写未经工具核对的最高、最多、最大、第几名。只给行动目的，不提供内部思维过程。
返回 JSON，二选一：
{"purpose":"本步的简短业务目的","actions":[{"tool":"工具名"}]} 每步可组合1至4个独立动作，等回执后再回答或补查。若依赖上一动作的结果，分步查。不可重复相同动作。
{"answer":"给用户的中文成稿或必要的澄清问题，换行写成转义序列"} 可直接回答一般问题。对依赖本地数据的任务，必须先查工具，最终按要求组织有针对性的答复，在具体事实旁引用本轮 [E1] 等回执。简单问题简答。改写可使用记忆中的事实但不要伪造本轮引用。不要输出表格代码、JSON 说明或思维链。
工具以当前范围为准。standards 查本项目使用的规范版本及条文定位，涉及条文必须先查此工具，只能提供回执支持的索引，不能把索引当作条文内容。overview 路网底册、需求概览；safety 历史安全线索清单；repair 局部维修复查单元；decline 衰减；blocked 质量隔离；projects 预防候选；detail 已选单元的病害、检测、来源、角色；methods 已选单元的工法缺项和本地费用；daily 日常日历；annual 年度列入与资源；rolling 多年预测；materials 补证清单；trial 明确要求时比较两个假设试排窗口。
query 自定义交叉筛选与分组统计，例 {"tool":"query","filters":["safety","projects"],"group":"route","sort":"ratio"}。filters 为同时满足的条件，可选 safety、projects、repair、decline、rehab、pci_only，可空。对用户要求的交集只需一次 query，不要把单项结果和交集混用。要求按占比比较时务必设置 sort 为 ratio。group 为 route、lane、direction 或 network，sort 为 count 或 ratio（符合条件数/该组全部可分析单元数），按值降序。可选 metric 为 pci_standard、pqi、sri、rqi、rdi、pbi，配合 lt 按用户明确提供的数值严格小于筛选。没有用户阈值不得自定。分组统计是研究描述，不等于工程优先级。
列表选择、桩号、金额、路段别名、条数和导出由本机处理。指定序号时优先 detail。若先找一项再追查，先查清单，下一步可用 {"tool":"detail","index":1} 或 methods 指定本轮清单序号。每个路段别名均写为完整的“路段A”形式，列举时不得省略“路段”。不要推测本地隐藏数值。无数据就说明，不能宣称做了未执行的动作。日期、预测与实测分开，历史安全线索要现场复核。预防候选需核量价、资源、签认，禁止批准、发布、编造阈值、条款、因果收益。涉及当前紧急隐患请用户直接联系现场责任人。不支持的操作说明边界，仍完成可做部分。"""


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: str
    filters: list[Literal["safety", "projects", "repair", "decline", "rehab", "pci_only"]] = Field(
        default_factory=list, max_length=6
    )
    group: Literal["route", "lane", "direction", "network"] = "route"
    sort: Literal["count", "ratio"] = "count"
    measure: Literal["units", "lane_km", "direction_km"] = "units"
    denominator: Literal["all_analyzable_units", "measured_units"] = "all_analyzable_units"
    metric: Literal["pci_standard", "pqi", "sri", "rqi", "rdi", "pbi"] | None = None
    lt: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    index: int | None = Field(default=None, ge=1, le=15000)

    @field_validator("tool")
    @classmethod
    def allow(cls, v):
        if v not in TOOLS:
            raise ValueError("unknown_tool")
        return v

    @model_validator(mode="after")
    def args(self):
        if (self.metric is None) != (self.lt is None):
            raise ValueError("missing_filter")
        if self.tool != "query" and self.model_fields_set & {
            "filters",
            "group",
            "sort",
            "metric",
            "lt",
            "measure",
            "denominator",
        }:
            raise ValueError("unexpected_filter")
        if self.denominator == "measured_units" and not self.metric:
            raise ValueError("measured_denominator_requires_metric")
        if len(self.filters) != len(set(self.filters)):
            raise ValueError("duplicate_filter")
        if (
            self.index
            and self.tool not in ("detail", "methods")
            and not SPECIALS.get(self.tool, (None, None, False))[2]
        ):
            raise ValueError("unexpected_index")
        return self


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["compare"] = "compare"
    source: str = Field(pattern=r"^E[1-9]\d?$")
    left: str = Field(pattern=r"^g[1-9]\d{0,3}$")
    right: str = Field(pattern=r"^g[1-9]\d{0,3}$")
    measure: Literal["matched_units", "matched_unit_share", "matched_length", "matched_length_share"]
    relation: Literal["gt", "eq", "lt"]
    denominator: Literal["all_analyzable_units", "measured_units"] = "all_analyzable_units"
    scope: Literal["selected_groups"] = "selected_groups"


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    actions: list[Operation] = Field(default_factory=list, max_length=4)
    purpose: str = Field(default="", max_length=180)
    answer: str = Field(default="", max_length=4000)
    claims: list[Comparison] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def complete(self):
        if bool(self.actions) == bool(self.answer.strip() or self.claims):
            raise ValueError("actions_or_answer")
        return self


class Pause(Exception):
    """A user-safe, local explanation. Provider bodies never leave this module."""


def available(status):
    return status["ready"] and (status["limit"] is None or status["used"] < status["limit"])


class DeepSeek:
    def __init__(self, root, *, limit=None, local_only=False):
        self.path = root / "databases/agent_client/usage.sqlite3"
        self.limit, self.local_only = limit, local_only
        self.path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.settings = load_llm_settings(root)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                seq INTEGER PRIMARY KEY, started TEXT, sha TEXT, outcome TEXT,
                tool TEXT, model TEXT, usage TEXT)""")

    def status(self):
        cfg = self.settings
        ready = bool(
            not self.local_only
            and (cfg["base_url"] or "").rstrip("/") in (PROVIDER, PROVIDER + "/v1")
            and cfg["api_key"]
            and cfg["model"] == MODEL
        )
        with closing(sqlite3.connect(self.path)) as db:
            (used,) = db.execute("SELECT count(*) FROM calls").fetchone()
        return {
            "ready": ready,
            "used": used,
            "limit": self.limit,
            "model": MODEL,
            "local_only": self.local_only,
        }

    def reserve(self, payload):
        hashed = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if (
                self.limit is not None
                and db.execute("SELECT count(*) FROM calls").fetchone()[0] >= self.limit
            ):
                raise Pause("本次试验的请求上限已到。仍可直接使用本地业务工具。")
            return db.execute(
                "INSERT INTO calls(started,sha,outcome) VALUES(?,?,'reserved')",
                (datetime.now(UTC).isoformat(), hashed),
            ).lastrowid

    async def choose(self, card, *, on_reserved=None):
        if self.local_only:
            raise Pause("本次启动仅使用本地工具，模型调用已停用。")
        if not self.status()["ready"]:
            raise Pause("请检查项目的 DeepSeek 配置。可以先用本地业务工具查询。")
        payload = request_payload(card)
        seq = self.reserve(payload)
        outcome, tool, actual, usage = "cancelled", None, None, {}
        try:
            if on_reserved:
                on_reserved(seq)
            data = await post_payload(payload, self.settings["api_key"])
            actual, usage = response_usage(data)
            choice = decode_response(data, card)
            outcome = "ok"
            tool = (
                (",".join(a.tool for a in choice.actions) or "answer")
                if isinstance(choice, Choice)
                else choice.kind
            )
            return choice
        except asyncio.CancelledError:
            raise
        except json.JSONDecodeError:
            outcome = "JSONDecodeError"
            if card.get("protocol") == "maintenance-v3":
                raise ValueError("invalid_json") from None
            raise Pause("模型回复不是有效的 JSON，未执行。") from None
        except ValidationError:
            outcome = "ValidationError"
            if card.get("protocol") == "maintenance-v3":
                # The controller maps validation errors to fixed, safe correction messages.
                raise
            raise Pause("动作校验未通过，未执行。") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            outcome = type(exc).__name__
            raise Pause("DeepSeek 请求或动作校验未成功，已停止且没有自动重试。可改用本地业务工具。") from None
        finally:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "UPDATE calls SET outcome=?,tool=?,model=?,usage=? WHERE seq=?",
                    (outcome, tool, actual, json.dumps(usage), seq),
                )


def request_payload(card):
    system = PROMPT
    adaptive = card.get("protocol") == "maintenance-v3"
    if adaptive:
        from .orchestration import PROTOCOL

        system = PROTOCOL
    return {
        "model": MODEL,
        "temperature": 0,
        "max_tokens": 2000,
        "stream": False,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(card, ensure_ascii=False)},
        ],
    }


async def post_payload(payload, api_key):
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(45, connect=10),
        trust_env=False,
        transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False),
        follow_redirects=False,
    ) as client:
        res = await client.post(
            PROVIDER + "/v1/chat/completions",
            json=payload,
            headers={"Authorization": "Bearer " + api_key},
        )
        res.raise_for_status()
        return res.json()


def response_usage(data):
    actual = data.get("model")
    usage = {k: v for k, v in (data.get("usage") or {}).items() if type(v) is int and k.endswith("tokens")}
    return actual, usage


def decode_response(data, card):
    raw = data["choices"][0]["message"]["content"]
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
    # JSON-mode replies can contain literal newlines inside the answer string.
    decoded = json.loads(raw, strict=False)
    if card.get("protocol") == "maintenance-v3" and isinstance(decoded, dict) and "kind" in decoded:
        from .orchestration import parse_proposal

        return parse_proposal(decoded)
    return Choice.model_validate(decoded)
