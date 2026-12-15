"""Strict local-client commands and immutable table identities. No file or actor inputs."""

import json
import re
from hashlib import sha256
from typing import Annotated, Literal, TypedDict
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .model import Operation, Pause
from .workspace import LISTS, TOOLS

PAGE_SIZE = 12
STYLES = {"two_sentences": "两句话汇报", "checklist": "清单式汇报"}
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]


def uid():
    return uuid4().hex


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


class Problem(Exception):
    def __init__(self, message="当前记录不可用。", status=404):
        self.message, self.status = message, status
        super().__init__(message)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True)


class AnnualFilter(Strict):
    sheet: Key
    route: str = Field(default="", max_length=80)
    month: int = Field(default=0, ge=0, le=12)


class Selection(Strict):
    artifact_id: Key
    view_id: Key
    page: int = Field(default=1, ge=1, le=100000)
    display_ordinal: int | None = Field(default=None, ge=1, le=1000000)
    annual_filter: AnnualFilter | None = None


class CommandBase(Strict):
    request_id: Key
    expected_revision: int = Field(ge=0, le=2**31 - 1)
    plan: Key


class AmountChange(Strict):
    kind: Literal["set_pool_total", "reduce_pool_total"]
    pool_ref: Literal["example-1"]
    value: str = Field(pattern=r"^\d{1,12}(?:\.\d{1,6})?$")
    unit: Literal["CNY", "万元"]


class CostChange(Strict):
    kind: Literal["set_cost"]
    project: Literal["甲", "乙"]
    value: str = Field(pattern=r"^\d{1,12}(?:\.\d{1,6})?$")
    unit: Literal["CNY", "万元"]


class FindingChange(Strict):
    kind: Literal["finding"]
    project: Literal["甲", "乙"]
    value: Literal["new_measurement", "cause", "method", "price", "quantity", "budget", "window", "unchanged"]


class ExampleChange(Strict):
    kind: Literal["shift", "conflict", "remove_engineer", "restore_engineer"]


class ScenarioEdit(Strict):
    parent_scenario_ref: Key | None = None
    mode: Literal["hypothesis_only"] = "hypothesis_only"
    changes: list[
        Annotated[AmountChange | CostChange | FindingChange | ExampleChange, Field(discriminator="kind")]
    ] = Field(min_length=1, max_length=8)


class ScenarioRequest(CommandBase, ScenarioEdit):
    task_id: Key | None = None
    route: str | None = Field(default=None, max_length=500)


class RegisterEdit(Strict):
    parent: Key
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    operation: Literal["withdraw", "add", "merge", "split", "move", "carry", "method", "resurvey"]
    projects: list[Key] = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=240)
    year: int | None = None
    method: Key | None = None
    finding: (
        Literal["new_measurement", "cause", "method", "price", "quantity", "budget", "window", "unchanged"]
        | None
    ) = None


class Intake(Strict):
    format: Literal["csv", "xlsx"]
    content: str = Field(min_length=1, max_length=5_600_000)
    strict_history: Literal[True] = True


class TaskTurn(CommandBase):
    text: str = Field(default="", max_length=600)
    preview: str = Field(default="", max_length=900)
    action: str = ""
    query: Operation | None = None
    route: str | None = Field(default=None, max_length=500)
    ref: str | None = Field(default=None, max_length=150)
    limit: int = Field(default=0, ge=0, le=15000)
    budget: float | None = Field(default=None, ge=0, le=1e11)
    selection: Selection | None = None
    scenario: ScenarioEdit | None = None
    register_edit: RegisterEdit | None = None
    intake: Intake | None = None

    @model_validator(mode="after")
    def valid(self):
        if bool(self.action) == bool(self.text):
            raise ValueError("choose one input")
        if self.action and self.action not in {
            *TOOLS,
            "samples",
            "scenario",
            "baseline",
            "register_edit",
            "intake",
        }:
            raise ValueError("unregistered operation")
        if (self.action == "register_edit") != bool(self.register_edit) or (self.action == "intake") != bool(
            self.intake
        ):
            raise ValueError("explicit local payload required")
        if (self.register_edit or self.intake) and (self.selection or self.preview or self.ref):
            raise ValueError("local batches and drafts require their own source")
        if (self.action == "scenario") != bool(self.scenario):
            raise ValueError("explicit scenario changes required")
        if (self.action == "query") != bool(self.query) or (self.query and self.query.tool != "query"):
            raise ValueError("query requires exact arguments")
        if self.action == "samples" and not (self.selection and self.selection.display_ordinal):
            raise ValueError("select a group")
        if self.budget is not None and (self.action != "trial" or round(self.budget, 2) != self.budget):
            raise ValueError("only explicit trial budgets")
        if self.limit and self.action not in LISTS:
            raise ValueError("limits apply to local lists")
        return self

    def label(self):
        if self.text:
            return self.text
        if self.intake:
            return "新资料暂存与差异预检"
        if self.register_edit:
            return "项目库变更试验 · " + self.register_edit.reason
        if self.action == "baseline":
            return "回到登记研究稿"
        if self.scenario:
            return "假设试排 · " + (
                "沿用所选版本另试" if self.scenario.parent_scenario_ref else "新博两处候选"
            )
        name = "查看分组样本" if self.action == "samples" else TOOLS[self.action]
        if self.budget is not None:
            name += f" · 假设预算 {self.budget:g} 元"
        return name


class Reply(CommandBase):
    question_id: Key
    choice: Key


class Preference(Strict):
    style: Literal["two_sentences", "checklist"]


class RunState(TypedDict, total=False):
    """Only opaque references enter the checkpointer. All content stays in the session store."""

    task_id: str
    revision: int
    receipts: list[str]
    question_id: str
    selected: str


def style_command(text):
    if re.fullmatch(
        r"(?:以后|今后|请记住[，,]?)(?:都|请)?(?:用|按)?(?:两句(?:话)?|2句(?:话)?)(?:来)?(?:汇报|回复|回答)[。！]?",
        text,
    ):
        return "two_sentences"
    if re.fullmatch(
        r"(?:以后|今后|请记住[，,]?)(?:都|请)?(?:用|按)?清单(?:式|形式)?(?:来)?(?:汇报|回复|回答)[。！]?",
        text,
    ):
        return "checklist"
    if re.fullmatch(r"(?:忘记|清除|删除)(?:我的)?汇报偏好[。！]?", text):
        return "delete"


def ordinal(text):
    match = re.search(
        r"第\s*(\d{1,7}|[零一二两三四五六七八九十百]+)\s*(?:个(?:单元|项目)?|处|项|条(?!款)|行|段)", text
    )
    if not match:
        return 1 if "首项" in text else None
    raw = match[1].replace("两", "二")
    if raw.isdecimal():
        return int(raw)
    if not re.fullmatch(
        r"(?:[一二三四五六七八九]百零?)?(?:[一二三四五六七八九]?十)?[零一二三四五六七八九]?", raw
    ):
        raise Pause("请用表中显示的数字指定行号。")
    value = digit = 0
    for ch in raw:
        if ch in "十百":
            value += (digit or 1) * (10 if ch == "十" else 100)
            digit = 0
        else:
            digit = "零一二三四五六七八九".index(ch)
    return value + digit


def identify_rows(ws, result, context, operation):
    """Derive the business key before pagination. Homonymous segments never share a key."""
    tool = result["tool"]
    names = {r["name"]: k for k, r in ws.routes.items()}
    used = set()
    for row in result["rows"]:
        kind, key = row.pop("_identity", (tool, row["cells"]))
        if tool == "query":
            group = operation["group"]
            label = row["cells"][0]
            kind, key = group + "_group", names[label] if group == "route" else label
        elif tool == "overview":
            kind, key = "route_group", row["route"]
        elif row.get("ref"):
            unit = ws.units[row["ref"]]
            if tool == "projects":
                kind, key = "project", unit["project_id"]
            else:
                kind, key = "unit", row["ref"]
        key = digest([kind, key, context.get("ref") if tool in ("methods", "detail") else None])
        if key in used:
            raise Pause("表中存在无法唯一识别的行，已停止发布该表。")
        used.add(key)
        row.update(row_key=key, row_kind=kind)


def make_artifact(ws, result, context, operation, revision, parent=None):
    from .evidence import bind_evidence

    identify_rows(ws, result, context, operation)
    view_id = uid()
    root = parent["root_view_id"] if parent and result["tool"] == "query" else view_id
    artifact = dict(
        **result,
        schema_version=1,
        artifact_id=result.get("scenario_id") if result["tool"] == "scenario" else uid(),
        view_id=view_id,
        revision=revision,
        root_view_id=root,
        parent_view_id=parent["view_id"] if parent else None,
        plan=ws.folder.name,
        cutoff=ws.s["fact_cutoff"],
        year=ws.year,
        scope=context["route"],
        ref=context["ref"],
        operation=operation,
        row_count=len(result["rows"]),
        page_size=PAGE_SIZE,
        ordered_keys_hash=digest([row["row_key"] for row in result["rows"]]),
    )
    bind_evidence(ws, artifact, context)
    return artifact


def header(artifact):
    return {
        k: v
        for k, v in artifact.items()
        if k
        not in {
            "rows",
            "scenario",
            "sheets",
            "register",
            "investigations",
            "partial_evidence",
            "register_meta",
        }
    }


def from_page(artifact, page, number=None, relative=False):
    start = (page - 1) * PAGE_SIZE
    if start and start >= len(artifact["rows"]):
        raise Problem("页码超出原表范围。", 422)
    if number is None:
        return {
            **{k: v for k, v in artifact.items() if k not in {"sheets", "register", "partial_evidence"}},
            "page": page,
            "rows": artifact["rows"][start : start + PAGE_SIZE],
        }
    index = number + (start if relative else 0)
    if number < 1 or index > len(artifact["rows"]) or (relative and number > PAGE_SIZE):
        raise Pause("序号超出这张表的显示范围，请按表中行号选择。")
    row = artifact["rows"][index - 1]
    citation = {k: artifact[k] for k in ("artifact_id", "view_id", "title", "revision")}
    citation.update(
        display_ordinal=index,
        page=(index - 1) // PAGE_SIZE + 1,
        row_key=row["row_key"],
        row_kind=row["row_kind"],
    )
    return row, citation
